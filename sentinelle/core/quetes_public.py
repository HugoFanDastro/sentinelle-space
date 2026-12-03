"""Panneau public des quêtes, rafraîchi en place et sans repost.

Le message « Quêtes du moment » de #niveaux est un panneau DURABLE : le bot
retrouve son ID (state `panneau_quetes`, sinon historique par titre), édite
le message existant et ne le recrée que s'il a réellement disparu.

La source de vérité est `quetes.etat_quetes`, la même fonction que `/quetes` :
aucune liste de quêtes n'est recopiée ici. Le panneau est rafraîchi au boot,
chaque jour à **00:00:05** (Europe/Paris) par la boucle de la gateway, et à
la demande par `/quetes_staff rafraichir`.

Ce même cycle ouvre la sélection le dernier jour (dimanche 00:00 pour
l'hebdo, dernier jour du mois à 00:00 pour le mensuel) : il publie dans
#admin UN message interactif (mention 👑 Admin + trois boutons), puis le
verrouille au basculement en éditant le même message. Le panneau public
est mis à jour séparément, et une annonce publique est droppée dans #niveaux
au basculement (une seule fois par période, sans mention).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import discord
from discord.ext import tasks

from sentinelle.core import database as db
from sentinelle.core import journal_suppressions
from sentinelle.core import niveaux
from sentinelle.core import niveaux_public
from sentinelle.core import quetes
from sentinelle.core import salons_staff
from sentinelle.core.boutons_persistants import BoutonPersistant
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN

logger = logging.getLogger(__name__)

ETAT_PANNEAU = "panneau_quetes"
TITRE_PANNEAU = "🎯 Quêtes du moment"
VERSION_PANNEAU = 3
ETAT_SELECTION = "quetes_selection_message"
VERSION_SELECTION = 1
#: Marqueur d'idempotence de l'annonce publique : {portee: periode}.
ETAT_ANNONCES = "quetes_annonces_publiques"
#: Fenêtre d'annonce après le début d'une période. 48 h (et non 24 h) pour
#: qu'un webhook refusé le lundi à 00:00:05 soit retenté le mardi à 00:00:05.
FENETRE_ANNONCE_PUBLIQUE = timedelta(hours=48)
#: Titres des anciens messages de sélection (verrou expiré du 22/11 et
#: rappel texte) : supprimés au premier passage du message interactif.
ANCIENS_TITRES = frozenset({
    "🔒 Quêtes — sélection verrouillée",
    "🎯 Quêtes — dernier jour pour choisir",
})
# 5 secondes après minuit : le basculement de période est déjà effectif, sans
# dépendre de la seconde exacte où APScheduler réveille la boucle.
HEURE_RAFRAICHISSEMENT = time(
    hour=0, minute=0, second=5, tzinfo=ZoneInfo("Europe/Paris")
)

_boucle = None


def construire_embed(jour: str | None = None) -> discord.Embed:
    """Construit le panneau depuis la sélection active (admin ou rotation)."""
    etat = quetes.etat_quetes(
        "0", environnement="prod", jour=jour
    )
    return quetes.embed_panneau_public(etat)


def _resume_embed(embed: discord.Embed | None) -> tuple:
    """Contenu comparable d'un embed, sans les métadonnées Discord variables."""
    if embed is None:
        return ()
    return (
        getattr(embed, "title", None),
        getattr(embed, "description", None),
        getattr(getattr(embed, "footer", None), "text", None),
        tuple(
            (getattr(champ, "name", ""), getattr(champ, "value", ""))
            for champ in (getattr(embed, "fields", []) or [])
        ),
    )


async def _trouver_message(salon, donnees: dict):
    """Retourne `(message, source)` sans jamais créer de doublon.

    Priorité au state, puis à l'historique du salon (le panneau publié
    manuellement avant l'introduction du state est ainsi adopté en place).
    """
    identifiant = str(donnees.get("message_id") or "").strip()
    if identifiant.isdigit():
        try:
            return await salon.fetch_message(int(identifiant)), "state"
        except discord.NotFound:
            logger.warning(
                "Tableau des quêtes : message %s introuvable — recherche "
                "d'un panneau existant avant toute republication",
                identifiant,
            )
        except Exception:
            logger.warning(
                "Tableau des quêtes : lecture du message %s impossible",
                identifiant, exc_info=True,
            )

    try:
        async for message in salon.history(limit=50):
            if any(
                getattr(embed, "title", None) == TITRE_PANNEAU
                for embed in (getattr(message, "embeds", []) or [])
            ):
                return message, "historique"
    except Exception:
        logger.exception("Tableau des quêtes : historique du salon illisible")
    return None, ""


def _sauvegarder(message, salon, etat: dict, source: str) -> None:
    try:
        db.sauvegarder_state(
            module=ETAT_PANNEAU,
            dernier_id_traite=str(getattr(message, "id", "") or ""),
            donnees_etat={
                "message_id": str(getattr(message, "id", "") or ""),
                "salon_id": str(getattr(salon, "id", "") or ""),
                "semaine": etat.get("semaine"),
                "mois": etat.get("mois"),
                "source": source,
                "version": VERSION_PANNEAU,
                "date_maj": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )
    except Exception:
        logger.exception("Tableau des quêtes : état non sauvegardé")


async def rafraichir(client, *, jour: str | None = None) -> dict:
    """Édite le panneau existant, ou le recrée proprement s'il a disparu.

    Retourne un résultat factuel : `message_id`, `cree`, `edite`, `semaine`,
    `mois`, `source`. Aucune exception Discord n'est masquée : un échec de
    permission est retourné avec `ok=False` et journalisé.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    salon_id = int(getattr(config, "SALON_NIVEAUX", 0) or 0)
    if not public_id or not salon_id:
        return {"ok": False, "erreur": "serveur public ou #niveaux non configuré"}
    guilde = client.get_guild(public_id)
    if guilde is None:
        return {"ok": False, "erreur": f"serveur public {public_id} introuvable"}
    salon = guilde.get_channel(salon_id)
    if salon is None or not hasattr(salon, "send"):
        return {"ok": False, "erreur": f"salon #niveaux {salon_id} introuvable"}

    etat = quetes.etat_quetes("0", environnement="prod", jour=jour)
    embed = quetes.embed_panneau_public(etat)
    donnees = (db.charger_state(ETAT_PANNEAU) or {}).get("donnees_etat") or {}
    message, source = await _trouver_message(salon, donnees)
    cree = False
    edite = False
    motif_creation = None

    try:
        if message is None:
            message = await salon.send(embed=embed)
            cree = True
            source = "cree"
            motif_creation = "creation_panneau_absent"
            logger.info(
                "✅ Tableau des quêtes publié (aucun panneau existant) : %s",
                getattr(message, "id", "?"),
            )
        else:
            actuel = _resume_embed(
                (getattr(message, "embeds", []) or [None])[0]
            )
            if actuel == _resume_embed(embed):
                logger.info(
                    "✅ Tableau des quêtes déjà à jour (message %s, %s/%s)",
                    getattr(message, "id", "?"), etat["semaine"], etat["mois"],
                )
            else:
                try:
                    await message.edit(embed=embed)
                    edite = True
                    logger.info(
                        "✅ Tableau des quêtes mis à jour EN PLACE "
                        "(message %s, %s/%s)",
                        getattr(message, "id", "?"), etat["semaine"], etat["mois"],
                    )
                except discord.NotFound:
                    logger.warning(
                        "Tableau des quêtes : message %s supprimé pendant "
                        "l'édition — republication propre",
                        getattr(message, "id", "?"),
                    )
                    message = await salon.send(embed=embed)
                    cree = True
                    source = "recree"
                    motif_creation = "recreation_panneau_absent"
                    logger.info(
                        "✅ Tableau des quêtes recréé après suppression : %s",
                        getattr(message, "id", "?"),
                    )
    except discord.Forbidden:
        logger.error(
            "Tableau des quêtes : permission d'éditer/envoyer dans #%s "
            "manquante", getattr(salon, "name", salon_id)
        )
        return {"ok": False, "erreur": "permission Discord insuffisante"}
    except discord.HTTPException as exc:
        logger.exception("Tableau des quêtes : échec Discord (%s)", exc)
        return {"ok": False, "erreur": f"échec Discord : {exc}"}

    _sauvegarder(message, salon, etat, source)
    if motif_creation:
        journal_suppressions.enregistrer(
            message_id=getattr(message, "id", ""),
            salon_id=getattr(salon, "id", None),
            guild_id=getattr(guilde, "id", None),
            type_message="panneau_quetes_public",
            periode=f"{etat['semaine']}/{etat['mois']}",
            origine=journal_suppressions.ORIGINE_SENTINELLE,
            motif=motif_creation,
            resultat=(
                journal_suppressions.RESULTAT_RECREE
                if source == "recree"
                else journal_suppressions.RESULTAT_CREE
            ),
        )
    return {
        "ok": True,
        "message_id": str(getattr(message, "id", "") or ""),
        "cree": cree,
        "edite": edite,
        "semaine": etat["semaine"],
        "mois": etat["mois"],
        "source": source,
    }


def _salon_admin(client):
    """Salon privé #admin, ou None (l'annonce est alors réessayée au boot)."""
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    salon_id = salons_staff.identifiant_salon(salons_staff.NOM_ADMIN)
    if not public_id or not salon_id:
        return None
    guilde = client.get_guild(public_id)
    if guilde is None:
        return None
    return guilde.get_channel(salon_id)


def _catalogue(portee: str, periode: str | None = None) -> tuple:
    """Catalogue de la période affichée (généré, sinon legacy)."""
    if periode is None:
        periode = quetes.periode_suivante(portee)["periode"]
    return quetes.catalogue_pour(portee, periode, environnement="prod")


def _portee_libelle(portee: str) -> str:
    return "hebdomadaire" if portee == "hebdo" else "mensuelle"


def _role_admin(client):
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return None
    guilde = client.get_guild(public_id)
    if guilde is None:
        return None
    return discord.utils.get(getattr(guilde, "roles", []) or [], name=ROLE_ADMIN)


def _etat_selection() -> dict:
    etat = db.charger_state(ETAT_SELECTION) or {}
    return dict(etat.get("donnees_etat") or {})


def _sauver_selection(portee: str, periode: str, message, salon) -> None:
    donnees = _etat_selection()
    donnees[portee] = {
        "periode": str(periode),
        "message_id": str(getattr(message, "id", "") or ""),
        "salon_id": str(getattr(salon, "id", "") or ""),
        "version": VERSION_SELECTION,
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    db.sauvegarder_state(
        module=ETAT_SELECTION,
        dernier_id_traite=str(getattr(message, "id", "") or ""),
        donnees_etat=donnees,
    )


def _annonce_publique_faite(portee: str, periode: str) -> bool:
    """Vrai si cette période a déjà reçu son annonce publique."""
    etat = db.charger_state(ETAT_ANNONCES) or {}
    donnees = dict(etat.get("donnees_etat") or {})
    return str(donnees.get(portee) or "") == str(periode)


def _marquer_annonce_publique(portee: str, periode: str) -> None:
    """Grave la période annoncée, en FUSIONNANT avec l'existant.

    `sauvegarder_state` remplace tout `donnees_etat` : écrire un dict d'une
    seule portée effacerait le marqueur de l'autre. C'est le piège qui a
    déjà remis à zéro la mémoire des anecdotes (02/10).
    """
    etat = db.charger_state(ETAT_ANNONCES) or {}
    donnees = dict(etat.get("donnees_etat") or {})
    donnees[str(portee)] = str(periode)
    db.sauvegarder_state(
        module=ETAT_ANNONCES,
        dernier_id_traite=str(periode),
        donnees_etat=donnees,
    )


def nouvelles_quetes(maintenant: datetime | None = None) -> list[dict]:
    """Périodes commencées récemment et pas encore annoncées publiquement."""
    now = maintenant or datetime.now(quetes.TZ_PARIS)
    if now.tzinfo is None:
        now = now.replace(tzinfo=quetes.TZ_PARIS)
    now = now.astimezone(quetes.TZ_PARIS)
    resultat = []
    for portee in quetes.PORTEES:
        paquet = quetes.periode_courante(portee, now)
        if now >= paquet["debut"] + FENETRE_ANNONCE_PUBLIQUE:
            continue
        if _annonce_publique_faite(portee, paquet["periode"]):
            continue
        choix = quetes.selection_pour(portee, paquet["periode"])
        resultat.append({
            "portee": portee,
            "periode": paquet["periode"],
            "quete": choix["quete"],
        })
    return resultat


def _maintenant() -> datetime:
    """Horloge de sélection, isolée pour les tests."""
    return datetime.now(quetes.TZ_PARIS)


def _est_admin(interaction) -> bool:
    user = getattr(interaction, "user", None)
    if any(
        getattr(role, "name", None) == ROLE_ADMIN
        for role in (getattr(user, "roles", []) or [])
    ):
        return True
    return bool(
        getattr(getattr(user, "guild_permissions", None), "administrator", False)
    )


def _contenu_selection(
    portee: str,
    paquet: dict,
    *,
    selection: dict | None = None,
    choisie_par: str | None = None,
    role_mention: str | None = None,
    final: bool = False,
) -> str:
    libelle = quetes.libelle_cle_periode(portee, paquet["periode"])
    titre = f"**Quête {_portee_libelle(portee)} · {libelle}**"
    if final:
        if selection is not None:
            if selection.get("source") == quetes.SOURCE_ADMIN:
                qui = selection.get("choisie_par") or "l’équipe"
                etat = (
                    f"🔒 **Sélection verrouillée** : "
                    f"**{quetes.titre_avec_difficulte(selection['quete'])}** "
                    f"(choix de **{qui}**)."
                )
            else:
                etat = (
                    f"🔒 **Sélection verrouillée** : "
                    f"**{quetes.titre_avec_difficulte(selection['quete'])}** "
                    "(rotation automatique)."
                )
        else:
            etat = "🔒 **Sélection verrouillée.**"
        prefixe = role_mention or "👑 Admin"
        return (
            f"{prefixe} — {titre}\n{etat}\n"
            "La quête est active pour la période qui commence."
        )

    mention = f"{role_mention} — " if role_mention else ""
    lignes = [f"{mention}{titre}"]
    if selection is not None and selection.get("source") == quetes.SOURCE_ADMIN:
        qui = choisie_par or selection.get("choisie_par") or "l’équipe"
        lignes.append(
            f"✅ **{quetes.titre_avec_difficulte(selection['quete'])}** "
            f"choisie par **{qui}**."
        )
        lignes.append(
            f"Encore modifiable jusqu'au **{quetes.echeance_libelle(paquet['echeance'])}** — "
            "clique sur une autre quête pour changer."
        )
    else:
        lignes.append(
            "Choisissez la quête de la période suivante. La sélection reste "
            f"modifiable jusqu'au **{quetes.echeance_libelle(paquet['echeance'])}**."
        )
    rotation = quetes.rotation_pour(portee, paquet["periode"])
    lignes.append(
        "Sans choix avant l'échéance, la rotation automatique s'appliquera : "
        f"**{quetes.titre_avec_difficulte(rotation)}**."
    )
    lignes.append("")
    catalogue = _catalogue(portee, paquet["periode"])
    if any(quete.get("difficulte") for quete in catalogue):
        lignes.append(
            "Chaque bouton est une difficulté : "
            "🟢 Facile · 🟠 Moyen · 🔴 Difficile.\n"
        )
    for quete in catalogue:
        if quete.get("difficulte"):
            lignes.append(
                f"{quetes.badge_difficulte(quete)} "
                f"**{quetes.libelle_difficulte(quete)} · {quete['titre']}** — "
                f"{quetes.description_avec_objectif(quete)} · "
                f"🎁 **{quete['xp']} XP + {quete['eclats']} ✨**"
            )
        else:
            lignes.append(
                f"• **{quete['titre']}** — "
                f"{quetes.description_avec_objectif(quete)}"
            )
    return "\n".join(lignes)


class BoutonQuete(BoutonPersistant):
    """Bouton de sélection d'une quête ; réservé au rôle Admin."""

    def __init__(
        self,
        portee: str,
        quete: dict,
        *,
        selection: str | None = None,
        row: int = 0,
    ):
        super().__init__(
            label=quetes.titre_avec_difficulte(quete),
            custom_id=f"quete:{portee}:{quete['id']}",
            style=(
                discord.ButtonStyle.success
                if str(selection or "") == str(quete["id"])
                else discord.ButtonStyle.secondary
            ),
            row=row,
        )
        self.portee = portee
        self.quete_id = quete["id"]

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not _est_admin(interaction):
            await interaction.followup.send(
                "⛔ Cette sélection est réservée au rôle **👑 Admin**.",
                ephemeral=True,
            )
            return

        now = _maintenant()
        etat = _etat_selection().get(self.portee) or {}
        message_id = str(
            getattr(getattr(interaction, "message", None), "id", "") or ""
        )
        if not message_id or message_id != str(etat.get("message_id") or ""):
            await interaction.followup.send(
                "⛔ Cette sélection n'est plus active.", ephemeral=True
            )
            return

        cible = quetes.periode_suivante(self.portee, now)
        if etat.get("periode") != cible["periode"] or now >= cible["echeance"]:
            await interaction.followup.send(
                "⛔ La sélection est terminée pour cette période.",
                ephemeral=True,
            )
            return

        nom = (
            getattr(interaction.user, "display_name", None)
            or getattr(interaction.user, "name", None)
            or "l’équipe"
        )
        resultat = quetes.choisir(
            self.portee,
            self.quete_id,
            choisie_par=nom,
            maintenant=now,
        )
        if not resultat.get("ok"):
            await interaction.followup.send(
                f"❌ {resultat.get('erreur', 'Sélection impossible.')}",
                ephemeral=True,
            )
            return

        choix = quetes.selection_pour(self.portee, cible["periode"])
        role = _role_admin(interaction.client)
        contenu = _contenu_selection(
            self.portee,
            cible,
            selection=choix,
            choisie_par=choix.get("choisie_par"),
            role_mention=getattr(role, "mention", None),
        )
        try:
            await interaction.message.edit(
                content=contenu,
                view=VueSelectionQuetes(
                    self.portee,
                    selection=self.quete_id,
                    periode=cible["periode"],
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logger.exception(
                "Quêtes : message de sélection non mis à jour après le choix"
            )
        await interaction.followup.send(
            f"✅ **{resultat['quete']['titre']}** programmée pour "
            f"{quetes.libelle_cle_periode(self.portee, cible['periode'])}.",
            ephemeral=True,
        )


class VueSelectionQuetes(discord.ui.View):
    """Vue persistante : trois boutons par portée (hebdo / mensuel).

    Le registre de `commandes.vues_persistantes()` instancie la vue sans
    portée pour router les six `custom_id` ; chaque message n'affiche que
    les trois boutons de sa portée.
    """

    def __init__(
        self,
        portee: str | None = None,
        selection: str | None = None,
        periode: str | None = None,
    ):
        super().__init__(timeout=None)
        portees = (portee,) if portee in quetes.PORTEES else quetes.PORTEES
        for index, p in enumerate(portees):
            periode_catalogue = periode or quetes.periode_suivante(p)["periode"]
            for quete in _catalogue(p, periode_catalogue):
                self.add_item(
                    BoutonQuete(
                        p,
                        quete,
                        selection=selection if p == portee else None,
                        row=index,
                    )
                )


async def _supprimer_anciens_messages(
    client, salon, portee: str, garder_id: str | None = None,
    periode: str | None = None,
) -> int:
    """Supprime les anciens messages de sélection de quêtes dans #admin.

    Les deux messages du 22/11 (verrou expiré et rappel texte) sont ainsi
    nettoyés au premier passage du nouveau message interactif. Le marqueur
    de contenu est propre à la portée : publier l'hebdo ne doit jamais
    supprimer le message mensuel déjà en place.
    """
    marqueur = (
        "**Quête hebdomadaire ·" if portee == "hebdo"
        else "**Quête mensuelle ·"
    )
    auteur_bot = getattr(getattr(client, "user", None), "id", None)
    if auteur_bot is None:
        return 0
    supprimes = 0
    salon_id = getattr(salon, "id", None)
    try:
        async for message in salon.history(limit=50):
            identifiant = str(getattr(message, "id", "") or "")
            if garder_id and identifiant == str(garder_id):
                continue
            if getattr(getattr(message, "author", None), "id", None) != auteur_bot:
                continue
            titres = {
                getattr(embed, "title", None)
                for embed in (getattr(message, "embeds", []) or [])
            }
            contenu = str(getattr(message, "content", "") or "")
            if titres & ANCIENS_TITRES or marqueur in contenu:
                try:
                    await message.delete()
                    supprimes += 1
                    logger.info(
                        "🧹 Quêtes : ancien message de sélection supprimé (%s)",
                        identifiant,
                    )
                    journal_suppressions.enregistrer(
                        message_id=identifiant,
                        salon_id=salon_id,
                        type_message="selection_quetes_admin",
                        periode=periode,
                        origine=journal_suppressions.ORIGINE_SENTINELLE,
                        motif="nettoyage_ancienne_selection",
                        resultat=journal_suppressions.RESULTAT_SUPPRIME,
                    )
                except Exception:
                    logger.warning(
                        "Quêtes : ancien message %s non supprimé", identifiant
                    )
                    journal_suppressions.enregistrer(
                        message_id=identifiant,
                        salon_id=salon_id,
                        type_message="selection_quetes_admin",
                        periode=periode,
                        origine=journal_suppressions.ORIGINE_SENTINELLE,
                        motif="nettoyage_ancienne_selection",
                        resultat=journal_suppressions.RESULTAT_ECHEC,
                    )
    except Exception:
        logger.exception("Quêtes : historique #admin illisible pour le nettoyage")
    return supprimes


async def publier_selection(client, rappel: dict) -> dict:
    """Publie ou met à jour le message interactif de sélection dans #admin."""
    salon = _salon_admin(client)
    if salon is None or not hasattr(salon, "send"):
        return {"ok": False, "erreur": "salon #admin introuvable"}

    portee = rappel["portee"]
    periode = rappel["periode"]
    etat = _etat_selection().get(portee) or {}
    message = None
    if etat.get("message_id"):
        try:
            message = await salon.fetch_message(int(etat["message_id"]))
        except discord.NotFound:
            message = None
        except Exception:
            logger.warning(
                "Quêtes : message de sélection %s illisible",
                etat.get("message_id"), exc_info=True,
            )
            message = None

    choix = quetes.selection_pour(portee, periode)
    selection = choix if choix.get("source") == quetes.SOURCE_ADMIN else None
    role = _role_admin(client)
    role_mention = getattr(role, "mention", None)
    contenu = _contenu_selection(
        portee,
        rappel,
        selection=selection,
        choisie_par=choix.get("choisie_par"),
        role_mention=role_mention,
    )
    vue = VueSelectionQuetes(
        portee,
        selection=selection["quete"]["id"] if selection else None,
        periode=periode,
    )
    nouveau = message is None or etat.get("periode") != periode
    mentions = (
        discord.AllowedMentions(roles=[role])
        if role is not None and nouveau
        else discord.AllowedMentions.none()
    )

    try:
        if message is None:
            message = await salon.send(
                content=contenu, view=vue, allowed_mentions=mentions
            )
            cree, edite = True, False
            logger.info(
                "✅ Quêtes : message de sélection publié (%s)", message.id
            )
        else:
            try:
                await message.edit(
                    content=contenu, view=vue, allowed_mentions=mentions
                )
                cree, edite = False, True
                logger.info(
                    "✅ Quêtes : message de sélection mis à jour (%s)",
                    message.id,
                )
            except discord.NotFound:
                message = await salon.send(
                    content=contenu, view=vue, allowed_mentions=mentions
                )
                cree, edite = True, False
                logger.info(
                    "✅ Quêtes : message de sélection recréé (%s)", message.id
                )
        # Le nouveau message est en place : nettoyer seulement maintenant,
        # pour ne jamais perdre l'ancien si l'envoi échoue.
        await _supprimer_anciens_messages(
            client, salon, portee, garder_id=message.id, periode=periode
        )
    except Exception as exc:
        logger.exception(
            "Quêtes : publication du message de sélection impossible"
        )
        return {"ok": False, "erreur": str(exc)}

    _sauver_selection(portee, periode, message, salon)
    return {
        "ok": True,
        "message_id": str(getattr(message, "id", "") or ""),
        "cree": cree,
        "edite": edite,
    }


async def annoncer_rappels(client, rappels: list[dict], *, maintenant=None) -> dict:
    """Publie ou met à jour le message interactif de sélection dans #admin.

    Le message est idempotent : il est édité en place à chaque démarrage
    pendant la fenêtre, jamais reposté. Les anciens messages de quêtes
    (verrou expiré, rappel texte) sont supprimés au passage.
    """
    if not rappels:
        return {"ok": True, "annonces": 0}

    annonces = 0
    for rappel in rappels:
        try:
            resultat = await publier_selection(client, rappel)
        except Exception:
            logger.exception("Quêtes : publication de la sélection impossible")
            resultat = {"ok": False}
        if not resultat.get("ok"):
            logger.warning(
                "Quêtes : message de sélection %s/%s non publié — %s",
                rappel["portee"],
                rappel["periode"],
                resultat.get("erreur"),
            )
            continue
        try:
            quetes.marquer_rappelee(
                rappel["portee"],
                rappel["periode"],
                environnement="prod",
                maintenant=maintenant,
            )
        except Exception:
            logger.exception(
                "Quêtes : rappel %s/%s non marqué comme annoncé",
                rappel["portee"],
                rappel["periode"],
            )
        annonces += 1
    return {"ok": annonces == len(rappels), "annonces": annonces}


async def finaliser_selection(client, echeance: dict) -> dict:
    """Édite le message de sélection en état verrouillé, sans nouveau message."""
    salon = _salon_admin(client)
    if salon is None or not hasattr(salon, "send"):
        return {"ok": False, "erreur": "salon #admin introuvable"}

    portee = echeance["portee"]
    periode = echeance["periode"]
    etat = _etat_selection().get(portee) or {}
    message = None
    if etat.get("message_id") and str(etat.get("periode")) == str(periode):
        try:
            message = await salon.fetch_message(int(etat["message_id"]))
        except discord.NotFound:
            message = None
        except Exception:
            logger.warning(
                "Quêtes : message de sélection %s illisible",
                etat.get("message_id"),
                exc_info=True,
            )
            message = None

    role = _role_admin(client)
    contenu = _contenu_selection(
        portee,
        echeance,
        selection=echeance,
        role_mention=getattr(role, "mention", None),
        final=True,
    )
    try:
        if message is None:
            message = await salon.send(
                content=contenu,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            logger.info(
                "✅ Quêtes : sélection verrouillée publiée (%s)", message.id
            )
        else:
            await message.edit(
                content=contenu,
                view=None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            logger.info(
                "✅ Quêtes : message de sélection verrouillé (%s)", message.id
            )
        await _supprimer_anciens_messages(
            client, salon, portee, garder_id=message.id, periode=periode
        )
    except Exception as exc:
        logger.exception(
            "Quêtes : verrouillage du message de sélection impossible"
        )
        return {"ok": False, "erreur": str(exc)}

    _sauver_selection(portee, periode, message, salon)
    return {"ok": True, "message_id": str(getattr(message, "id", "") or "")}


async def annoncer_echeances(
    client, echeances: list[dict], *, maintenant=None
) -> dict:
    """Verrouille les messages de sélection au basculement, une seule fois."""
    if not echeances:
        return {"ok": True, "annoncees": 0}

    annoncees = 0
    for echeance in echeances:
        try:
            resultat = await finaliser_selection(client, echeance)
        except Exception:
            logger.exception("Quêtes : finalisation de la sélection impossible")
            resultat = {"ok": False}
        if not resultat.get("ok"):
            continue
        try:
            quetes.marquer_annoncee(
                echeance["portee"],
                echeance["periode"],
                environnement="prod",
                maintenant=maintenant,
            )
        except Exception:
            logger.exception(
                "Quêtes : échéance %s/%s non marquée comme annoncée",
                echeance["portee"],
                echeance["periode"],
            )
        annoncees += 1
    return {"ok": annoncees == len(echeances), "annoncees": annoncees}


async def annoncer_nouvelles_quetes(maintenant: datetime | None = None) -> dict:
    """Droppe l'annonce publique des quêtes qui viennent de commencer.

    Idempotent par (portée, période) : un redémarrage ou un second cycle ne
    reposte rien. Un webhook refusé n'est PAS marqué, donc retenté au cycle
    suivant dans la fenêtre de 48 h. Le bonus extrême, s'il tombe cette
    semaine, est inclus dans la MÊME annonce.
    """
    elements = nouvelles_quetes(maintenant)
    publiees = 0
    for element in elements:
        extreme = None
        if element["portee"] == "hebdo":
            extreme = quetes.quete_extreme_pour("hebdo", element["periode"])
        try:
            ok = await asyncio.to_thread(
                niveaux_public.annoncer_nouvelle_quete,
                element["portee"],
                element["periode"],
                element["quete"],
                extreme,
            )
        except Exception:
            logger.exception(
                "Quêtes : annonce publique %s/%s en échec",
                element["portee"], element["periode"],
            )
            ok = False
        if not ok:
            logger.warning(
                "Quêtes : annonce publique %s/%s non délivrée — "
                "nouvelle tentative au prochain cycle",
                element["portee"], element["periode"],
            )
            continue
        try:
            _marquer_annonce_publique(element["portee"], element["periode"])
        except Exception:
            logger.exception(
                "Quêtes : annonce publique %s/%s non marquée",
                element["portee"], element["periode"],
            )
        logger.info(
            "✅ Quêtes : annonce publique %s/%s publiée dans #niveaux",
            element["portee"], element["periode"],
        )
        publiees += 1
    return {"ok": publiees == len(elements), "publiees": publiees}


async def traiter_cycle(client, *, maintenant=None) -> dict:
    """Génère les catalogues, rappelle, verrouille au basculement, rafraîchit."""
    catalogues = {}
    try:
        # Gemini est synchrone : le thread séparé évite de bloquer la boucle
        # Discord pendant que le catalogue de la période suivante se prépare.
        catalogues = await asyncio.to_thread(
            quetes.generer_catalogues_si_besoin, maintenant=maintenant
        )
    except Exception:
        logger.exception("Quêtes : génération des catalogues impossible")

    rappels = []
    try:
        rappels = quetes.preparer_rappels(maintenant=maintenant)
    except Exception:
        logger.exception("Quêtes : préparation des rappels impossible")
    annonce_rappels = await annoncer_rappels(
        client, rappels, maintenant=maintenant
    )

    echeances = []
    try:
        echeances = quetes.verrouiller_echeances(maintenant=maintenant)
    except Exception:
        logger.exception("Quêtes : verrouillage des échéances impossible")
    annonce = await annoncer_echeances(
        client, echeances, maintenant=maintenant
    )
    panneau = await rafraichir(client, jour=niveaux.jour_paris(maintenant))
    annonce_publique = await annoncer_nouvelles_quetes(maintenant=maintenant)
    return {
        "catalogues": catalogues,
        "rappels": len(rappels),
        "annonce_rappels": annonce_rappels,
        "echeances_verrouillees": len(echeances),
        "annonce": annonce,
        "panneau": panneau,
        "annonce_publique": annonce_publique,
    }


async def installer(client) -> dict:
    """Rappelle/verrouille une fois au boot puis planifie le cycle quotidien.

    Le boot est explicite : `tasks.loop(time=...)` attend la prochaine
    occurrence de 00:00:05 et ne s'exécute pas immédiatement.
    """
    try:
        resultat = await traiter_cycle(client)
        panneau = resultat.get("panneau") or {}
        panneau["rappels"] = resultat.get("rappels", 0)
        panneau["annonce_rappels"] = resultat.get("annonce_rappels")
        panneau["echeances_verrouillees"] = resultat["echeances_verrouillees"]
        panneau["annonce"] = resultat["annonce"]
        panneau["catalogues"] = resultat.get("catalogues", {})
        panneau["annonce_publique"] = resultat.get("annonce_publique")
        resultat = panneau
    except Exception as exc:
        logger.exception("Tableau des quêtes : cycle de boot en échec")
        resultat = {"ok": False, "erreur": f"échec du boot : {exc}"}
    demarrer_boucle(client)
    return resultat


def demarrer_boucle(client) -> bool:
    """Démarre le rappel/verrouillage + rafraîchissement quotidien à 00:00:05.

    Idempotent : un second appel sur une boucle déjà active ne crée pas de
    tâche concurrente. Le boot est couvert séparément par `installer`.
    """
    global _boucle
    if _boucle is not None and _boucle.is_running():
        return False

    @tasks.loop(time=HEURE_RAFRAICHISSEMENT)
    async def _tache():
        try:
            resultat = await traiter_cycle(client)
            panneau = resultat.get("panneau") or {}
            if not panneau.get("ok"):
                logger.error(
                    "Tableau des quêtes : rafraîchissement en échec — %s",
                    panneau.get("erreur"),
                )
            if not (resultat.get("annonce_rappels") or {}).get("ok"):
                logger.warning("Quêtes : rappel du dernier jour non délivré")
            if not (resultat.get("annonce") or {}).get("ok"):
                logger.warning("Quêtes : annonce des échéances non délivrée")
        except Exception:
            logger.exception("Tableau des quêtes : boucle de rafraîchissement")

    _boucle = _tache
    _boucle.start()
    logger.info(
        "🕒 Tableau des quêtes : rappel du dernier jour + verrouillage + "
        "rafraîchissement quotidien à 00:00:05 Paris"
    )
    return True