"""Sélection de la saison suivante dans #admin, sans repost.

Le message est DURABLE : le bot retrouve son ID (state
`saisons_selection_message`, sinon historique), l'édite en place et ne le
recrée que s'il a réellement disparu. Il apparaît sept jours avant la fin
de la saison active, avec trois boutons (une candidate IA chacun).

Au basculement, le même message est édité en « Sélection verrouillée » et
la saison retenue est ouverte par `saisons_selection.activer_saison_suivante`.
Une annonce publique est ensuite déposée une seule fois dans #niveaux via
le webhook public. La boucle quotidienne tourne à **00:02 Paris**, après
le cycle des quêtes de 00:00:05.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
from discord.ext import tasks

from sentinelle.core import database as db
from sentinelle.core import niveaux_public
from sentinelle.core import saisons
from sentinelle.core import saisons_selection
from sentinelle.core import salons_staff
from sentinelle.core.boutons_persistants import BoutonPersistant
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN

logger = logging.getLogger(__name__)

TZ_PARIS = ZoneInfo("Europe/Paris")
ETAT_SELECTION = "saisons_selection_message"
VERSION_SELECTION = 1
MARQUEUR = "**Saison suivante ·"
HEURE_CYCLE = time(hour=0, minute=2, second=0, tzinfo=TZ_PARIS)

_boucle = None


def _date_fr(valeur) -> str:
    if isinstance(valeur, datetime):
        return valeur.astimezone(TZ_PARIS).strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(str(valeur)).strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        return str(valeur or "—")


def _date_heure_fr(valeur) -> str:
    if isinstance(valeur, datetime):
        return valeur.astimezone(TZ_PARIS).strftime("%d/%m/%Y à %H:%M")
    return _date_fr(valeur)


def _fin_periode(periode: str) -> str:
    try:
        return (
            date.fromisoformat(str(periode))
            + timedelta(days=saisons_selection.DUREE_SAISON_JOURS)
        ).isoformat()
    except (TypeError, ValueError):
        return str(periode or "")


def _salon_admin(client):
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    salon_id = salons_staff.identifiant_salon(salons_staff.NOM_ADMIN)
    if not public_id or not salon_id:
        return None
    guilde = client.get_guild(public_id)
    if guilde is None:
        return None
    return guilde.get_channel(salon_id)


def _role_admin(client):
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return None
    guilde = client.get_guild(public_id)
    if guilde is None:
        return None
    return discord.utils.get(
        getattr(guilde, "roles", []) or [], name=ROLE_ADMIN
    )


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


def _etat_state() -> dict:
    etat = db.charger_state(ETAT_SELECTION) or {}
    return dict(etat.get("donnees_etat") or {})


def _sauver_state(periode: str, message, salon, *, finalisee: bool) -> None:
    db.sauvegarder_state(
        module=ETAT_SELECTION,
        dernier_id_traite=str(getattr(message, "id", "") or ""),
        donnees_etat={
            "periode": str(periode),
            "message_id": str(getattr(message, "id", "") or ""),
            "salon_id": str(getattr(salon, "id", "") or ""),
            "finalisee": bool(finalisee),
            "version": VERSION_SELECTION,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
    )


async def _trouver_message(client, salon, etat: dict):
    identifiant = str(etat.get("message_id") or "").strip()
    if identifiant.isdigit():
        try:
            return await salon.fetch_message(int(identifiant))
        except discord.NotFound:
            logger.warning(
                "Saisons : message de sélection %s introuvable — recherche "
                "d'un message existant",
                identifiant,
            )
        except Exception:
            logger.warning(
                "Saisons : lecture du message %s impossible",
                identifiant, exc_info=True,
            )

    auteur_bot = getattr(getattr(client, "user", None), "id", None)
    if auteur_bot is None:
        return None
    try:
        async for message in salon.history(limit=50):
            if getattr(getattr(message, "author", None), "id", None) != auteur_bot:
                continue
            if MARQUEUR in str(getattr(message, "content", "") or ""):
                return message
    except Exception:
        logger.exception("Saisons : historique #admin illisible")
    return None


def _contenu(
    paquet: dict,
    *,
    role_mention: str | None = None,
    final: bool = False,
) -> str:
    periode = str(paquet.get("periode") or "")
    debut = str(paquet.get("debut") or periode)
    fin = str(paquet.get("fin") or _fin_periode(debut))
    echeance = paquet.get("echeance")
    selection = paquet.get("selection") or {}
    catalogue = tuple(paquet.get("catalogue") or ())
    active = paquet.get("active") or {}

    prefixe = role_mention or "👑 Admin"
    titre = (
        f"**Saison suivante · {_date_fr(debut)} → {_date_fr(fin)}**"
    )
    lignes = [f"{prefixe} — {titre}"]

    if final:
        if selection:
            candidat = selection.get("candidat") or {}
            nom = candidat.get("nom") or "la saison retenue"
            if selection.get("source") == saisons_selection.SOURCE_ADMIN:
                qui = selection.get("choisie_par") or "l'équipe"
                lignes.append(
                    f"🔒 **Sélection verrouillée** : **{nom}** "
                    f"(choix de **{qui}**)."
                )
            else:
                lignes.append(
                    f"🔒 **Sélection verrouillée** : **{nom}** "
                    "(rotation automatique)."
                )
            multi = float(candidat.get("multiplicateur") or 1.0)
            lignes.append(
                f"La saison est active du **{_date_fr(debut)}** au "
                f"**{_date_fr(fin)}** · multiplicateur **×{multi:g}**."
            )
        else:
            lignes.append("🔒 **Sélection verrouillée.**")
        return "\n".join(lignes)

    if active:
        lignes.append(
            f"La saison **{active.get('nom')}** s'achève le "
            f"**{_date_fr(active.get('date_fin'))}**. Choisissez celle qui "
            "lui succédera."
        )
    else:
        lignes.append("Choisissez la saison qui va s'ouvrir.")
    lignes.append(
        "La sélection reste modifiable jusqu'au "
        f"**{_date_heure_fr(echeance)}** (Paris)."
    )
    lignes.append("")

    if selection and selection.get("source") == saisons_selection.SOURCE_ADMIN:
        candidat = selection.get("candidat") or {}
        qui = selection.get("choisie_par") or "l'équipe"
        lignes.append(
            f"✅ **{candidat.get('nom') or 'Saison choisie'}** choisie par "
            f"**{qui}**."
        )
        lignes.append(
            "Clique sur un autre candidat pour changer avant l'échéance."
        )
        lignes.append("")

    if not catalogue:
        catalogue = tuple(selection.get("catalogue") or ())
    for candidat in catalogue:
        lignes.append(
            f"**{int(candidat.get('slot', 0)) + 1}. "
            f"{candidat.get('nom')}** — {candidat.get('theme')}"
        )
        lignes.append(
            f"{candidat.get('badge_emoji') or '🌌'} "
            f"**Badge : {candidat.get('badge_nom')}** · multiplicateur "
            f"**×{float(candidat.get('multiplicateur') or 1.0):g}**"
        )
    if catalogue:
        premier = catalogue[0]
        lignes.append("")
        lignes.append(
            "Sans choix avant l'échéance, la rotation appliquera "
            f"**{premier.get('nom')}** (proposition la plus accessible)."
        )
    lignes.append(
        "Paliers communs : **100 / 300 / 600 XP** → "
        "**20 / 40 / 75 XP + 10 / 25 / 50 ✨**, badge au dernier palier."
    )
    return "\n".join(lignes)


def _candidats_placeholder() -> tuple[dict, ...]:
    return tuple(
        {
            "id": candidat_id,
            "slot": index,
            "nom": f"Candidat {index + 1}",
            "theme": "",
            "badge_nom": "",
            "badge_emoji": "🌌",
            "multiplicateur": 1.0,
        }
        for index, candidat_id in enumerate(saisons_selection.CANDIDAT_IDS)
    )


class BoutonSaisonCandidat(BoutonPersistant):
    """Bouton d'une candidate ; réservé au rôle Admin."""

    def __init__(
        self,
        candidat: dict,
        *,
        selected: bool = False,
        row: int = 0,
    ):
        label = (
            f"{int(candidat.get('slot', 0)) + 1} · "
            f"{str(candidat.get('nom') or 'Saison')[:70]}"
        )[:80]
        super().__init__(
            label=label,
            custom_id=f"saison_choisir:{candidat['id']}",
            style=(
                discord.ButtonStyle.success
                if selected
                else discord.ButtonStyle.secondary
            ),
            row=row,
        )
        self.candidat_id = str(candidat["id"])
        self.candidat = dict(candidat)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not _est_admin(interaction):
            await interaction.followup.send(
                "⛔ Cette sélection est réservée au rôle **👑 Admin**.",
                ephemeral=True,
            )
            return

        etat_public = _etat_state()
        message_id = str(
            getattr(getattr(interaction, "message", None), "id", "") or ""
        )
        if not message_id or message_id != str(etat_public.get("message_id") or ""):
            await interaction.followup.send(
                "⛔ Cette sélection n'est plus active.", ephemeral=True
            )
            return

        paquet = saisons_selection.etat_selection()
        if paquet.get("statut") != "ouverte":
            await interaction.followup.send(
                "⛔ La sélection est terminée pour cette période.",
                ephemeral=True,
            )
            return
        if str(etat_public.get("periode")) != str(paquet.get("periode")):
            await interaction.followup.send(
                "⛔ Cette sélection n'est plus active.", ephemeral=True
            )
            return

        nom = (
            getattr(interaction.user, "display_name", None)
            or getattr(interaction.user, "name", None)
            or "l'équipe"
        )
        resultat = saisons_selection.choisir(
            paquet["periode"], self.candidat_id, nom
        )
        if not resultat.get("ok"):
            await interaction.followup.send(
                f"❌ {resultat.get('erreur', 'Sélection impossible.')}",
                ephemeral=True,
            )
            return

        selection = resultat["selection"]
        catalogue = selection.get("catalogue") or ()
        role = _role_admin(interaction.client)
        contenu = _contenu(
            {
                **paquet,
                "selection": selection,
                "catalogue": catalogue,
                "source_catalogue": selection.get("source_catalogue"),
            },
            role_mention=getattr(role, "mention", None),
        )
        try:
            await interaction.message.edit(
                content=contenu,
                view=VueSelectionSaison(
                    catalogue, selection=self.candidat_id
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logger.exception(
                "Saisons : message de sélection non mis à jour après le choix"
            )

        candidat = selection.get("candidat") or self.candidat
        await interaction.followup.send(
            f"✅ **{candidat.get('nom')}** programmée pour la saison du "
            f"{_date_fr(paquet['debut'])} au {_date_fr(paquet['fin'])}.",
            ephemeral=True,
        )


class VueSelectionSaison(discord.ui.View):
    """Vue persistante : trois boutons stables, routés par `on_interaction`.

    `vues_persistantes()` l'instancie sans catalogue pour enregistrer les
    trois `custom_id` ; chaque message réel reçoit les vrais libellés.
    """

    def __init__(
        self,
        catalogue=None,
        *,
        selection: str | None = None,
    ):
        super().__init__(timeout=None)
        candidats = tuple(catalogue) if catalogue else _candidats_placeholder()
        for candidat in candidats:
            self.add_item(
                BoutonSaisonCandidat(
                    candidat,
                    selected=str(selection or "") == str(candidat["id"]),
                )
            )


async def publier_selection(client, paquet: dict) -> dict:
    """Publie ou met à jour le message interactif de sélection dans #admin."""
    salon = _salon_admin(client)
    if salon is None or not hasattr(salon, "send"):
        return {"ok": False, "erreur": "salon #admin introuvable"}

    periode = str(paquet["periode"])
    etat = _etat_state()
    message = await _trouver_message(client, salon, etat)
    catalogue = tuple(paquet.get("catalogue") or ())
    selection = paquet.get("selection") or {}
    candidat_id = selection.get("candidat_id")
    role = _role_admin(client)
    contenu = _contenu(paquet, role_mention=getattr(role, "mention", None))
    vue = VueSelectionSaison(catalogue, selection=candidat_id)
    nouveau = message is None or str(etat.get("periode")) != periode
    mentions = (
        discord.AllowedMentions(roles=[role])
        if role is not None and nouveau
        else discord.AllowedMentions.none()
    )

    cree = edite = False
    try:
        if message is None:
            message = await salon.send(
                content=contenu, view=vue, allowed_mentions=mentions
            )
            cree = True
            logger.info(
                "✅ Saisons : message de sélection publié (%s)", message.id
            )
        else:
            try:
                await message.edit(
                    content=contenu, view=vue, allowed_mentions=mentions
                )
                edite = True
                logger.info(
                    "✅ Saisons : message de sélection mis à jour (%s)",
                    message.id,
                )
            except discord.NotFound:
                message = await salon.send(
                    content=contenu, view=vue, allowed_mentions=mentions
                )
                cree = True
                logger.info(
                    "✅ Saisons : message de sélection recréé (%s)",
                    message.id,
                )
    except Exception as exc:
        logger.exception("Saisons : publication du message de sélection impossible")
        return {"ok": False, "erreur": str(exc)}

    _sauver_state(periode, message, salon, finalisee=False)
    return {
        "ok": True,
        "message_id": str(getattr(message, "id", "") or ""),
        "cree": cree,
        "edite": edite,
    }


async def finaliser_selection(client, selection: dict) -> dict:
    """Édite le message en état verrouillé, sans bouton ni nouveau message."""
    salon = _salon_admin(client)
    if salon is None or not hasattr(salon, "send"):
        return {"ok": False, "erreur": "salon #admin introuvable"}

    etat = _etat_state()
    if str(etat.get("periode")) != str(selection["periode"]):
        return {"ok": True, "ignore": "aucun message pour cette période"}
    if etat.get("finalisee"):
        return {"ok": True, "ignore": "message déjà finalisé"}

    identifiant = str(etat.get("message_id") or "").strip()
    message = None
    introuvable = False
    if identifiant.isdigit():
        try:
            message = await salon.fetch_message(int(identifiant))
        except discord.NotFound:
            introuvable = True
        except Exception:
            logger.warning(
                "Saisons : message de sélection %s illisible",
                identifiant, exc_info=True,
            )
            return {"ok": False, "erreur": "message de sélection illisible"}
    if message is None:
        # Message supprimé : rien à éditer. On garde la trace de la période
        # pour ne pas reposter un verrou que personne n'a vu.
        _sauver_state(
            selection["periode"],
            SimpleNamespace(id=identifiant),
            salon,
            finalisee=True,
        )
        return {
            "ok": True,
            "ignore": "message introuvable" if introuvable else "message absent",
        }

    saison = selection.get("saison") or {}
    paquet = {
        "periode": selection["periode"],
        "debut": saison.get("date_debut") or selection["periode"],
        "fin": saison.get("date_fin") or _fin_periode(selection["periode"]),
        "selection": selection,
        "catalogue": selection.get("catalogue") or (),
    }
    role = _role_admin(client)
    contenu = _contenu(
        paquet,
        role_mention=getattr(role, "mention", None),
        final=True,
    )
    try:
        await message.edit(
            content=contenu,
            view=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        logger.info(
            "🔒 Saisons : message de sélection verrouillé (%s)", message.id
        )
    except Exception as exc:
        logger.exception(
            "Saisons : verrouillage du message de sélection impossible"
        )
        return {"ok": False, "erreur": str(exc)}

    _sauver_state(selection["periode"], message, salon, finalisee=True)
    return {"ok": True, "message_id": str(getattr(message, "id", "") or "")}


async def annoncer_saisons() -> dict:
    """Droppe une seule fois l'annonce publique de chaque saison ouverte."""
    elements = saisons_selection.selections_a_annoncer("prod")
    publiees = 0
    for element in elements:
        try:
            ok = await asyncio.to_thread(
                niveaux_public.annoncer_saison, element["saison"]
            )
        except Exception:
            logger.exception(
                "Saisons : annonce publique de « %s » en échec",
                element["saison"].get("nom"),
            )
            ok = False
        if not ok:
            logger.warning(
                "Saisons : annonce publique de « %s » non délivrée — "
                "nouvelle tentative au prochain cycle",
                element["saison"].get("nom"),
            )
            continue
        try:
            saisons_selection.marquer_annonce(element["selection"]["id"])
        except Exception:
            logger.exception(
                "Saisons : annonce publique de « %s » non marquée",
                element["saison"].get("nom"),
            )
        logger.info(
            "✅ Saisons : annonce publique de « %s » publiée dans #niveaux",
            element["saison"].get("nom"),
        )
        publiees += 1
    return {"ok": publiees == len(elements), "publiees": publiees}


async def traiter_cycle(client, *, maintenant=None) -> dict:
    """Clôt, verrouille, ouvre la suivante, publie le menu et annonce."""
    now = maintenant or datetime.now(TZ_PARIS)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ_PARIS)
    jour = now.astimezone(TZ_PARIS).date().isoformat()
    resultat: dict = {"clotures": 0, "verrouillees": 0, "activation": None}

    try:
        clotures = await asyncio.to_thread(
            saisons.cloturer_expirees, "prod", jour=jour
        )
        resultat["clotures"] = len(clotures)
    except Exception:
        logger.exception("Saisons : clôture des saisons expirées impossible")
        resultat["clotures"] = 0

    try:
        verrouillees = await asyncio.to_thread(
            saisons_selection.verrouiller_echeances,
            environnement="prod",
            maintenant=now,
        )
        resultat["verrouillees"] = len(verrouillees)
    except Exception:
        logger.exception("Saisons : verrouillage des échéances impossible")
        verrouillees = []

    try:
        activation = await asyncio.to_thread(
            saisons_selection.activer_saison_suivante,
            jour=jour,
            environnement="prod",
            creer_sans_selection=True,
        )
    except Exception:
        logger.exception("Saisons : ouverture de la saison suivante impossible")
        activation = {"ok": False, "creee": False, "saison": None}
    resultat["activation"] = activation
    if activation.get("ok") and activation.get("creee"):
        saison = activation.get("saison") or {}
        logger.info(
            "🌌 Saisons : « %s » ouverte (%s → %s)",
            saison.get("nom"), saison.get("date_debut"), saison.get("date_fin"),
        )
    elif not activation.get("ok"):
        logger.error(
            "Saisons : ouverture impossible — %s",
            activation.get("erreur"),
        )

    paquet = {}
    try:
        paquet = await asyncio.to_thread(
            saisons_selection.preparer_selection,
            environnement="prod",
            maintenant=now,
        )
    except Exception:
        logger.exception("Saisons : préparation de la sélection impossible")

    menu = None
    if paquet.get("statut") == "ouverte":
        menu = await publier_selection(client, paquet)
        resultat["menu"] = menu
    else:
        resultat["menu"] = None

    final = None
    try:
        selection = await asyncio.to_thread(
            saisons_selection.derniere_selection_a_finaliser,
            environnement="prod",
            jour=jour,
        )
    except Exception:
        logger.exception("Saisons : lecture de la sélection à finaliser impossible")
        selection = None
    if selection is not None:
        final = await finaliser_selection(client, selection)
        resultat["final"] = final
    else:
        resultat["final"] = None

    try:
        annonce = await annoncer_saisons()
    except Exception:
        logger.exception("Saisons : annonce publique impossible")
        annonce = {"ok": False, "publiees": 0}
    resultat["annonce"] = annonce

    resultat["ok"] = bool(
        (menu is None or menu.get("ok"))
        and (final is None or final.get("ok"))
        and activation.get("ok")
        and annonce.get("ok")
    )
    return resultat


async def installer(client) -> dict:
    """Traite le cycle au boot, puis planifie la boucle quotidienne."""
    try:
        resultat = await traiter_cycle(client)
    except Exception as exc:
        logger.exception("Saisons : cycle de boot en échec")
        resultat = {"ok": False, "erreur": f"échec du boot : {exc}"}
    demarrer_boucle(client)
    return resultat


def demarrer_boucle(client) -> bool:
    """Démarre le cycle quotidien à 00:02 Paris (idempotent)."""
    global _boucle
    if _boucle is not None and _boucle.is_running():
        return False

    @tasks.loop(time=HEURE_CYCLE)
    async def _tache():
        try:
            resultat = await traiter_cycle(client)
            if not resultat.get("ok"):
                logger.warning(
                    "Saisons : cycle quotidien incomplet — menu=%s final=%s "
                    "activation=%s annonce=%s",
                    resultat.get("menu"),
                    resultat.get("final"),
                    resultat.get("activation"),
                    resultat.get("annonce"),
                )
        except Exception:
            logger.exception("Saisons : boucle quotidienne")

    _boucle = _tache
    _boucle.start()
    logger.info(
        "🕒 Saisons : sélection, verrouillage et ouverture quotidienne "
        "à 00:02 Paris"
    )
    return True
