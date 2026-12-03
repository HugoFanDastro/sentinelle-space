"""XP gagnée par l'activité réelle sur le serveur public.

Deux sources, avec anti-spam :
  - un message : +2 XP, au plus une fois toutes les 60 s par membre ;
  - une interaction (commande, bouton) : +5 XP, au plus une fois toutes
    les 5 min par membre.

Aucun contenu de message n'est lu : on ne regarde que l'auteur, le serveur
et le salon. Les messages du salon `🏅-niveaux` sont exclus pour ne pas
récompenser le spam devant les annonces du bot.
"""

import asyncio
import logging
import time

from sentinelle.core import annonces_niveaux
from sentinelle.core import evenements
from sentinelle.core import niveaux
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import roles_publics
from sentinelle.core import salons_staff
from sentinelle.core.config import config

logger = logging.getLogger(__name__)

COOLDOWN_MESSAGE_S = 60
COOLDOWN_INTERACTION_S = 300
XP_REACTION = 1
XP_VOCAL = 1
MAX_REACTION_JOUR = 10
MAX_VOCAL_JOUR = 30

_derniers_gains: dict[tuple[str, str], float] = {}
_vocal_task = None
_dernier_slot_vocal = -1


def _nom(membre) -> str:
    return (
        getattr(membre, "display_name", None)
        or getattr(membre, "name", None)
        or "Membre"
    )


def _sur_serveur_public(guilde) -> bool:
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    return bool(public_id) and int(getattr(guilde, "id", 0) or 0) == public_id


def _cooldown_ok(user_id: str | int, source: str, secondes: float,
                 maintenant: float | None = None) -> bool:
    instant = time.monotonic() if maintenant is None else maintenant
    cle = (str(user_id), source)
    dernier = _derniers_gains.get(cle)
    if dernier is not None and (instant - dernier) < secondes:
        return False
    _derniers_gains[cle] = instant
    return True


def reinitialiser_cooldowns() -> None:
    """Vide l'anti-spam mémoire (tests ou redémarrage)."""
    _derniers_gains.clear()


async def _membre_a_jour(membre, guilde):
    """Relit les rôles réels quand l'objet peut être périmé.

    Trois attributions du même rôle « ☄️ COMÈTES » ont été observées en
    trois secondes le 30/11/2026 (P09-C1 §2.1) : les chemins message,
    quête et événement tenaient chacun une copie du membre antérieure au
    PATCH, donc `avait_role` était faux partout. Une relecture bornée
    évite de conclure « le rôle manque » depuis un cache périmé. En cas
    d'échec (réseau, permissions), on garde l'objet reçu : jamais bloquant.
    """
    identifiant = int(getattr(membre, "id", 0) or 0)
    chercheur = getattr(guilde, "fetch_member", None)
    if not identifiant or not callable(chercheur):
        return membre
    try:
        return await chercheur(identifiant)
    except Exception:
        logger.debug(
            "Palier : membre %s non relu, cache conservé", identifiant,
            exc_info=True,
        )
        return membre


async def _annoncer_palier(
    membre, guilde, etat: dict, environnement: str = "prod"
) -> None:
    """Annonce un palier et attribue le rôle, sans bloquer.

    Deux cas doivent parler : une VRAIE montée de niveau, et la PREMIÈRE
    attribution du rôle courant au niveau 1. Le niveau 1 est le niveau de
    départ : sans ce second cas, un nouvel arrivant reçoit son rôle en
    silence (retour 15/11 : « je n'ai pas été averti de mon passage au
    niveau 1 ni de mon nouveau rôle »). Un membre qui a déjà le rôle ne
    reçoit pas de message à chaque XP.

    Une réparation de rôle manquant au-delà du niveau 1 est SILENCIEUSE :
    ce n'est pas une montée, et le marqueur persistant
    `annonces_niveaux` empêche qu'une course entre deux événements
    produise deux annonces (P10-B).

    Seul le serveur public porte les rôles de niveau et `#niveaux` : une
    activité sur un autre serveur (quiz ou commande joués sur le privé)
    n'annonce RIEN. Le 25/11 à 23:10, le privé a envoyé une félicitation
    sans rôle, puis le public une seconde avec le rôle — deux messages
    pour un seul palier.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if public_id and int(getattr(guilde, "id", 0) or 0) != public_id:
        logger.debug(
            "Palier niveau %s non annoncé hors serveur public (serveur %s)",
            etat.get("niveau"), getattr(guilde, "id", "?"),
        )
        return
    niveau = int(etat["niveau"])
    avant = int(etat.get("niveau_avant") or niveau)
    monte = niveau > avant
    role_nom = roles_publics.role_pour_niveau(niveau)
    if not monte:
        # Une attribution idempotente n'est PAS une nouvelle attribution :
        # sans relecture, un cache périmé fait reparler le bot pour un
        # palier déjà annoncé (double annonce du niveau 5, 30/11/2026).
        membre = await _membre_a_jour(membre, guilde)
    avait_role = bool(role_nom) and any(
        getattr(r, "name", None) == role_nom
        for r in getattr(membre, "roles", [])
    )
    if not monte and (not role_nom or avait_role):
        return

    nom, ok = None, False
    try:
        nom, ok = await roles_publics.attribuer_role_niveau(membre, guilde, niveau)
        if not ok and nom:
            logger.warning(
                "Rôle de niveau « %s » non attribué à %s (permissions/position)",
                nom, getattr(membre, "id", "?"),
            )
    except Exception:
        logger.exception("Rôle de niveau non attribué (non bloquant)")

    # Une montée de niveau parle toujours. Une réparation silencieuse ne
    # parle que pour la toute première attribution du niveau 1 : c'est le
    # seul cas où le message apprend quelque chose de neuf (arrivée).
    if not monte and (niveau != 1 or not ok):
        return

    identifiant = str(getattr(membre, "id", etat.get("user_id")))
    decision, bail = await asyncio.to_thread(
        annonces_niveaux.reserver_avec_bail, environnement, identifiant, niveau
    )
    if decision != annonces_niveaux.ANNONCER:
        logger.debug(
            "Annonce de niveau %s pour %s non envoyée (marqueur : %s)",
            niveau, identifiant, decision,
        )
        return
    try:
        resultat = await asyncio.to_thread(
            niveaux_public.annoncer_niveau_statut,
            getattr(membre, "id", etat.get("user_id")),
            getattr(membre, "display_name", None),
            niveau,
            etat["titre"],
            role=nom if ok else None,
            role_change=not avait_role,
        )
        if len(resultat) == 3:
            statut, message_id, retry_apres = resultat
        else:  # compatibilité avec un appelant qui ne renvoie que 2 valeurs
            statut, message_id = resultat
            retry_apres = None
    except Exception:
        logger.exception("Annonce de niveau non envoyée (non bloquant)")
        statut, message_id, retry_apres = (
            niveaux_public.ENVOI_INCERTAINE, None, None,
        )
    await asyncio.to_thread(
        annonces_niveaux.finaliser,
        environnement, identifiant, niveau, statut,
        message_id=message_id, bail=bail, retry_apres=retry_apres,
    )


async def _verifier_evenements(membre, guilde, environnement: str) -> list[dict]:
    """Vérifie l'événement actif après un gain et applique le rôle éventuel."""
    try:
        recompenses = await asyncio.to_thread(
            evenements.verifier_et_recompenser,
            getattr(membre, "id", 0),
            _nom(membre),
            environnement=environnement,
        )
    except Exception:
        logger.exception("Événement non vérifié (non bloquant)")
        return []
    for recompense in recompenses:
        if environnement == "prod":
            # Une réparation (crédit présent, réclamation manquante) n'a pas
            # d'état de niveau : elle réattribue le rôle, sans annonce.
            await evenements.attribuer_role(membre, guilde, recompense)
            if recompense.get("etat"):
                await _annoncer_palier(
                    membre, guilde, recompense["etat"], environnement
                )
    return recompenses


async def _verifier_quetes(membre, guilde, environnement: str) -> list[dict]:
    """Vérifie les quêtes après un gain, sans jamais bloquer l'activité.

    Les récompenses de quête sont exemptées du plafond ; si elles font
    monter de niveau, on réutilise l'annonce et l'attribution de rôle
    habituelles. En mode test, on crédite mais on n'annonce rien.
    """
    try:
        recompenses = await asyncio.to_thread(
            quetes.verifier_et_recompenser,
            getattr(membre, "id", 0),
            _nom(membre),
            environnement=environnement,
        )
    except Exception:
        logger.exception("Quêtes non vérifiées (non bloquant)")
        return []
    if environnement == "prod":
        for recompense in recompenses:
            await _annoncer_palier(
                membre, guilde, recompense["etat"], environnement
            )
        if recompenses:
            try:
                await asyncio.to_thread(
                    niveaux_public.annoncer_quete,
                    getattr(membre, "id", 0),
                    _nom(membre),
                    recompenses,
                )
            except Exception:
                logger.exception(
                    "Quête : annonce publique non délivrée (non bloquant)"
                )
    return recompenses


def _salon_id(message) -> int:
    return int(getattr(getattr(message, "channel", None), "id", 0) or 0)


async def recompenser_message(message) -> dict | None:
    """Ajoute l'XP d'un message éligible, ou None si ignoré.

    #tests écrit dans l'environnement de test (aucune annonce, aucun rôle) ;
    #admin et #niveaux ne rapportent rien.
    """
    auteur = getattr(message, "author", None)
    guilde = getattr(message, "guild", None)
    if auteur is None or guilde is None or getattr(auteur, "bot", False):
        return None
    if not _sur_serveur_public(guilde):
        return None
    salon_id = _salon_id(message)
    if salon_id and salon_id == int(getattr(config, "SALON_NIVEAUX", 0) or 0):
        return None
    if getattr(message, "webhook_id", None):
        return None

    environnement = salons_staff.environnement_pour_salon(salon_id)
    if salons_staff.est_salon_staff(salon_id) and environnement != "test":
        return None
    source = "test_message" if environnement == "test" else "message"
    if not _cooldown_ok(
        getattr(auteur, "id", 0), source, COOLDOWN_MESSAGE_S
    ):
        return None

    reference = None
    if getattr(message, "id", None):
        reference = f"message:{getattr(message, 'id')}"
    canal = getattr(message, "channel", None)
    fil_id = None
    if canal is not None and getattr(canal, "parent_id", None) is not None:
        fil_id = str(getattr(canal, "id", 0) or 0) or None
    try:
        etat = niveaux.ajouter_xp(
            getattr(auteur, "id", 0),
            _nom(auteur),
            niveaux.XP_MESSAGE,
            source=source,
            reference=reference,
            environnement=environnement,
            fil_id=fil_id,
        )
    except Exception:
        logger.exception("XP message non enregistrée (non bloquant)")
        return None
    if environnement == "prod":
        await _annoncer_palier(auteur, guilde, etat, environnement)
    await _verifier_quetes(auteur, guilde, environnement)
    await _verifier_evenements(auteur, guilde, environnement)
    return etat


async def recompenser_interaction(interaction) -> dict | None:
    """Ajoute l'XP d'une interaction publique, ou None si ignorée."""
    utilisateur = getattr(interaction, "user", None)
    guilde = getattr(interaction, "guild", None)
    if utilisateur is None or guilde is None or getattr(utilisateur, "bot", False):
        return None
    if not _sur_serveur_public(guilde):
        return None
    # /test_reset ne doit pas se récompenser lui-même : la tâche d'XP est
    # planifiée AVANT le callback et pouvait recréer 5 XP de test après
    # l'effacement, selon l'ordre d'exécution (retour 15/11).
    if (getattr(interaction, "data", None) or {}).get("name") == "test_reset":
        return None
    salon_id = int(
        getattr(interaction, "channel_id", None)
        or getattr(getattr(interaction, "channel", None), "id", 0)
        or 0
    )
    environnement = salons_staff.environnement_pour_salon(salon_id)
    if salons_staff.est_salon_staff(salon_id) and environnement != "test":
        return None
    source = "test_interaction" if environnement == "test" else "interaction"
    if not _cooldown_ok(
        getattr(utilisateur, "id", 0), source, COOLDOWN_INTERACTION_S
    ):
        return None

    reference = None
    if getattr(interaction, "id", None):
        reference = f"interaction:{getattr(interaction, 'id')}"
    try:
        etat = niveaux.ajouter_xp(
            getattr(utilisateur, "id", 0),
            _nom(utilisateur),
            niveaux.XP_INTERACTION,
            source=source,
            reference=reference,
            environnement=environnement,
        )
    except Exception:
        logger.exception("XP interaction non enregistrée (non bloquant)")
        return None
    if environnement == "prod":
        await _annoncer_palier(utilisateur, guilde, etat, environnement)
    await _verifier_quetes(utilisateur, guilde, environnement)
    await _verifier_evenements(utilisateur, guilde, environnement)
    return etat


async def recompenser_reaction(client, payload) -> dict | None:
    """+1 XP à l'AUTEUR quand une personne unique réagit à son message.

    - 1 XP par personne qui réagit et par jour (la 2e réaction de la même
      personne le même jour ne rapporte plus rien) ;
    - plafond de 10 XP/jour pour l'auteur ;
    - aucune récompense pour un bot, pour soi-même, dans #niveaux ou #admin.

    Il faut lire l'auteur du message : `fetch_message` est le seul appel
    réseau, borné par les événements de réaction (pas de polling).
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id or int(getattr(payload, "guild_id", 0) or 0) != public_id:
        return None
    guilde = client.get_guild(public_id)
    if guilde is None:
        return None
    salon_id = int(getattr(payload, "channel_id", 0) or 0)
    if salon_id and salon_id == int(getattr(config, "SALON_NIVEAUX", 0) or 0):
        return None
    environnement = salons_staff.environnement_pour_salon(salon_id)
    if salons_staff.est_salon_staff(salon_id) and environnement != "test":
        return None
    reactionnaire = getattr(payload, "member", None) or guilde.get_member(
        int(getattr(payload, "user_id", 0) or 0)
    )
    if reactionnaire is None or getattr(reactionnaire, "bot", False):
        return None

    canal = guilde.get_channel(salon_id)
    if canal is None:
        try:
            canal = await guilde.fetch_channel(salon_id)
        except Exception:
            return None
    try:
        message = await canal.fetch_message(int(getattr(payload, "message_id", 0) or 0))
    except Exception:
        return None
    auteur = getattr(message, "author", None)
    if auteur is None or getattr(auteur, "bot", False):
        return None
    if int(getattr(auteur, "id", 0) or 0) == int(getattr(payload, "user_id", 0) or 0):
        return None

    source = "test_reaction" if environnement == "test" else "reaction"
    if niveaux.xp_jour_source(
        getattr(auteur, "id", 0), source, environnement
    ) >= MAX_REACTION_JOUR:
        return None
    # Une personne ne peut donner qu'UN XP par auteur et par jour. Elle
    # peut en revanche récompenser plusieurs auteurs différents (plafond
    # de 10 XP/jour côté auteur).
    reference = (
        f"reaction:{getattr(payload, 'user_id', 0)}:"
        f"{getattr(auteur, 'id', 0)}:{niveaux.jour_paris()}:{environnement}"
    )
    try:
        etat = niveaux.ajouter_xp(
            getattr(auteur, "id", 0),
            _nom(auteur),
            XP_REACTION,
            source=source,
            reference=reference,
            environnement=environnement,
        )
    except Exception:
        logger.exception("XP réaction non enregistrée (non bloquant)")
        return None
    if not etat.get("gagne") or etat.get("doublon"):
        return None
    if environnement == "prod":
        membre = guilde.get_member(int(auteur.id)) or auteur
        await _annoncer_palier(membre, guilde, etat, environnement)
    membre_reaction = (
        guilde.get_member(int(auteur.id)) or auteur
        if environnement == "prod" else auteur
    )
    await _verifier_quetes(membre_reaction, guilde, environnement)
    await _verifier_evenements(membre_reaction, guilde, environnement)
    return etat


async def _distribuer_vocal(client) -> None:
    """Un tick de 5 min : +1 XP par humain, si au moins 2 humains.

    Le salon AFK est exclu. Les bots ne comptent ni comme membres présents
    ni comme bénéficiaires. Le plafond de 30 XP/jour est lu dans le journal,
    donc il survit au redémarrage.
    """
    global _dernier_slot_vocal
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return
    guilde = client.get_guild(public_id)
    if guilde is None:
        return
    slot = int(time.time() // 300)
    if slot == _dernier_slot_vocal:
        return
    _dernier_slot_vocal = slot
    afk = getattr(guilde, "afk_channel", None)
    for salon in getattr(guilde, "voice_channels", []) or []:
        if afk is not None and getattr(salon, "id", None) == getattr(afk, "id", None):
            continue
        humains = [
            membre for membre in getattr(salon, "members", []) or []
            if not getattr(membre, "bot", False)
        ]
        if len(humains) < 2:
            continue
        for membre in humains:
            if niveaux.xp_jour_source(
                getattr(membre, "id", 0), "vocal", "prod"
            ) >= MAX_VOCAL_JOUR:
                continue
            reference = (
                f"vocal:{getattr(membre, 'id', 0)}:{niveaux.jour_paris()}:{slot}"
            )
            try:
                etat = niveaux.ajouter_xp(
                    getattr(membre, "id", 0),
                    _nom(membre),
                    XP_VOCAL,
                    source="vocal",
                    reference=reference,
                )
            except Exception:
                logger.exception("XP vocal non enregistrée (non bloquant)")
                continue
            if etat.get("gagne") and not etat.get("doublon"):
                await _annoncer_palier(membre, guilde, etat, "prod")
                await _verifier_quetes(membre, guilde, "prod")
                await _verifier_evenements(membre, guilde, "prod")


async def _boucle_vocale(client) -> None:
    while not client.is_closed():
        await asyncio.sleep(60)
        try:
            await _distribuer_vocal(client)
        except Exception:
            logger.exception("Boucle vocale : erreur ignorée")


def demarrer_boucle_vocale(client) -> None:
    """Démarre la boucle unique de récompense vocale (15/11)."""
    global _vocal_task
    if _vocal_task is not None and not _vocal_task.done():
        return
    _vocal_task = asyncio.create_task(_boucle_vocale(client))
