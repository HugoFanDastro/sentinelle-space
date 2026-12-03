"""Provisionnement idempotent des salons du serveur communautaire.

Le bot dépend de plusieurs salons pour publier : le guide XP (#niveaux),
les panneaux d'accueil (#rules/#roles), les tickets (#suggestions-retours)
et les salons de diffusion (lancements, éclipses, météores, etc.).
Jusqu'ici seuls #admin et #tests étaient créés au boot ; ce module comble
ce trou.

Règles :
  - un salon déjà présent est RÉUTILISÉ, même si son nom Discord porte un
    emoji ou un accent (`🏅-niveaux` avec `niveaux`) ;
  - un ID explicitement configuré (`.env`) est prioritaire s'il pointe
    vers un salon texte existant ;
  - les IDs résolus sont réinjectés dans `config` (SALON_NIVEAUX,
    SALON_ABONNEMENTS, ...), donc les modules suivants n'ont plus besoin
    de variable d'environnement ;
  - #logs reste privé (Admin + bot), comme #admin/#tests ;
  - un échec de création/permission est journalisé et conservé dans
    `source_state["salons_publics"]`, jamais ignoré en silence.

Le module ne touche pas aux webhooks : les salons configurés ici sont
ceux que les webhooks existants alimentent déjà. Un webhook absent est
donc un problème de configuration distinct, signalé par les modules de
diffusion.
"""

from __future__ import annotations

import logging
import unicodedata

import discord

from sentinelle.core import database as db
from sentinelle.core.config import SALONS_PUBLICS, config
from sentinelle.core.roles_publics import ROLE_ADMIN, ROLE_MEMBRE, ROLE_REGLES

logger = logging.getLogger(__name__)

ETAT_SALONS_PUBLICS = "salons_publics"
VERSION_ETAT = 1

#: Salons dont un module lit l'ID via `config.SALON_*`.
_SALONS_FIXES = (
    {
        "cle": "niveaux",
        "attribut": "SALON_NIVEAUX",
        "alias": ("niveaux",),
        "nom": "🏅-niveaux",
        "topic": (
            "🏅 Progression des membres — guide XP et annonces de niveaux. "
            "Lecture seule."
        ),
        "prive": False,
    },
    {
        "cle": "roles",
        "attribut": "SALON_ABONNEMENTS",
        "alias": ("roles",),
        "nom": "🎭-roles",
        "topic": (
            "🎭 Choisis les thèmes qui t'intéressent : boutons d'abonnement. "
            "Lecture seule."
        ),
        "prive": False,
    },
    {
        "cle": "rules",
        "attribut": "SALON_REGLES",
        "alias": ("rules", "regles"),
        "nom": "📜-rules",
        "topic": "📜 Règles du serveur et acceptation. Lecture seule.",
        "prive": False,
    },
    {
        "cle": "suggestions",
        "attribut": "SALON_SUGGESTIONS",
        "alias": ("suggestions-retours", "suggestions", "suggestionsretours"),
        "nom": "💡-suggestions-retours",
        "topic": (
            "💡 Suggestions et retours — ouvre un ticket privé avec l'équipe. "
            "Lecture seule."
        ),
        "prive": False,
    },
    {
        "cle": "bienvenue",
        "attribut": "SALON_BIENVENUE",
        "alias": ("landing-pad", "bienvenue", "accueil"),
        "nom": "🛬-landing-pad",
        "topic": "🛬 Bienvenue aux nouveaux membres. Lecture seule.",
        "prive": False,
    },
)

_EMOJIS_PUBLICS = {
    "lancements": "🚀",
    "eclipses": "🌒",
    "meteores": "🌠",
    "cometes": "☄️",
    "missions": "🛰️",
    "apod": "🖼️",
    "anecdotes": "✨",
    "recap": "🗞️",
    "alertes": "🚨",
    "detections": "🪨",
    "logs": "🧾",
}

#: Le salon des récaps s'appelle historiquement `recaps` (avec un s).
_NOMS_PUBLICS = {"recap": "recaps"}

#: `logs` est visible uniquement du rôle Admin et du bot.
_SALONS_PRIVES = {"logs"}


def _canon(nom: str) -> str:
    """Forme de comparaison : sans accents, emojis, tirets ni casse."""
    decompose = unicodedata.normalize("NFKD", str(nom or ""))
    sans_accents = "".join(
        caractere for caractere in decompose
        if not unicodedata.combining(caractere)
    )
    return "".join(
        caractere for caractere in sans_accents.casefold()
        if caractere.isalnum()
    )


def _definitions() -> list[dict]:
    """Tous les salons à garantir, fixes d'abord puis diffusion."""
    definitions = [dict(definition) for definition in _SALONS_FIXES]
    for nom in SALONS_PUBLICS:
        emoji = _EMOJIS_PUBLICS.get(nom, "📡")
        nom_discord = _NOMS_PUBLICS.get(nom, nom)
        definitions.append({
            "cle": nom,
            "attribut": None,
            "alias": (nom, nom_discord),
            "nom": f"{emoji}-{nom_discord}",
            "topic": (
                f"{emoji} Diffusion automatique Sentinelle Spatiale — "
                + ("journal réservé à l'équipe." if nom in _SALONS_PRIVES
                   else "lecture seule.")
            ),
            "prive": nom in _SALONS_PRIVES,
        })
    return definitions


def _est_salon_texte(salon) -> bool:
    """Vrai pour un salon texte/annonce (les faux de test n'ont pas de type)."""
    type_salon = getattr(salon, "type", discord.ChannelType.text)
    return type_salon in (discord.ChannelType.text, discord.ChannelType.news)


def _trouver_salon(guilde, definition: dict):
    """Retourne `(salon, source)` ; source vaut `id`, `nom` ou une chaîne vide."""
    attribut = definition.get("attribut")
    force = int(getattr(config, attribut, 0) or 0) if attribut else 0
    if force:
        try:
            salon = guilde.get_channel(force)
        except Exception:
            salon = None
        if salon is not None and _est_salon_texte(salon):
            return salon, "id"
        if salon is not None:
            logger.warning(
                "Salon #%s : l'ID configuré %s n'est pas un salon texte",
                definition["cle"], force,
            )

    aliases = {_canon(alias) for alias in definition.get("alias", ())}
    candidats = [
        salon for salon in (getattr(guilde, "text_channels", []) or [])
        if _canon(getattr(salon, "name", "")) in aliases
    ]
    if not candidats:
        return None, ""

    # Le nom exact est préféré ; sinon on garde un ordre stable pour ne pas
    # changer de salon d'un redémarrage à l'autre.
    candidats.sort(key=lambda salon: (
        str(getattr(salon, "name", "")) != definition["nom"],
        int(getattr(salon, "position", 0) or 0),
        str(getattr(salon, "id", "")),
    ))
    if len(candidats) > 1:
        logger.warning(
            "Salon #%s : %d salons portent un nom équivalent (%s) — "
            "réutilisation de %s, aucun doublon créé",
            definition["cle"], len(candidats),
            ", ".join(str(getattr(s, "id", "?")) for s in candidats),
            getattr(candidats[0], "id", "?"),
        )
    return candidats[0], "nom"


def _overwrites(guilde, role_admin, bot, salon, prive: bool) -> dict:
    """Permissions minimales en conservant les overwrites existants."""
    overwrites = dict(getattr(salon, "overwrites", {}) or {})
    everyone = getattr(guilde, "default_role", None)
    if everyone is not None:
        overwrites[everyone] = discord.PermissionOverwrite(
            view_channel=not prive,
            send_messages=False,
            read_message_history=not prive,
            add_reactions=not prive,
        )
    if role_admin is not None:
        overwrites[role_admin] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
            manage_channels=True,
            manage_webhooks=True,
        )
    if bot is not None:
        overwrites[bot] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
            manage_channels=True,
            manage_webhooks=True,
        )
    return overwrites


async def _salon_apres_regles(guilde, cle: str, identifiant: int, vocal: bool):
    """Applique le verrou d'un salon réservé aux membres validés.

    Le salon reste visible des rôles d'acceptation (`✅ Membre` et
    `📜 Règles acceptées`) et du staff, mais plus de `@everyone`. On
    conserve les autres permissions existantes (parler, envoyer, etc.).
    """
    role_membre = discord.utils.get(getattr(guilde, "roles", []) or [], name=ROLE_MEMBRE)
    role_regles = discord.utils.get(getattr(guilde, "roles", []) or [], name=ROLE_REGLES)
    autorises = [role for role in (role_membre, role_regles) if role is not None]
    if not autorises:
        raise RuntimeError(
            "aucun rôle d'acceptation (✅ Membre / 📜 Règles acceptées)"
        )

    salon = guilde.get_channel(int(identifiant))
    if salon is None:
        raise LookupError(f"salon introuvable (ID {identifiant})")

    overwrites = dict(getattr(salon, "overwrites", {}) or {})
    everyone = getattr(guilde, "default_role", None)
    if everyone is None:
        raise RuntimeError("rôle @everyone introuvable")

    vue_everyone = overwrites.get(everyone) or discord.PermissionOverwrite()
    vue_everyone.view_channel = False
    if vocal:
        vue_everyone.connect = False
    overwrites[everyone] = vue_everyone

    for role in autorises:
        vue_role = overwrites.get(role) or discord.PermissionOverwrite()
        vue_role.view_channel = True
        if vocal:
            vue_role.connect = True
        overwrites[role] = vue_role

    await salon.edit(
        overwrites=overwrites,
        reason="Sentinelle Spatiale — accès après acceptation des règles",
    )
    logger.info(
        "✅ Salon #%s verrouillé jusqu'à l'acceptation des règles (%s)",
        cle, getattr(salon, "name", identifiant),
    )
    return salon


def _sauvegarder(details: dict, erreurs: dict) -> None:
    try:
        db.sauvegarder_state(
            module=ETAT_SALONS_PUBLICS,
            donnees_etat={
                "version": VERSION_ETAT,
                "salons": details,
                "erreurs": erreurs,
            },
        )
    except Exception:
        logger.exception("Salons publics : état non sauvegardé")


async def installer(client) -> dict:
    """Crée/répare les salons communautaires, sans jamais créer de doublon.

    Retourne `{"salons": {cle: details}, "erreurs": {cle: message}}`.
    Une erreur sur un salon n'empêche pas les autres d'être traités.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return {"salons": {}, "erreurs": {}}
    guilde = client.get_guild(public_id)
    if guilde is None:
        logger.warning(
            "Salons publics : serveur communautaire %s introuvable", public_id
        )
        return {"salons": {}, "erreurs": {"serveur": "serveur introuvable"}}

    role_admin = discord.utils.get(
        getattr(guilde, "roles", []) or [], name=ROLE_ADMIN
    )
    if role_admin is None:
        logger.warning(
            "Salons publics : rôle « %s » absent — les salons privés "
            "ne seront visibles que du bot", ROLE_ADMIN,
        )
    bot = getattr(guilde, "me", None)

    details: dict[str, dict] = {}
    erreurs: dict[str, str] = {}
    crees = 0
    for definition in _definitions():
        cle = definition["cle"]
        try:
            salon, source = _trouver_salon(guilde, definition)
            if salon is None:
                overwrites = _overwrites(
                    guilde, role_admin, bot, None, definition["prive"]
                )
                salon = await guilde.create_text_channel(
                    name=definition["nom"],
                    topic=definition["topic"],
                    overwrites=overwrites,
                    reason="Sentinelle Spatiale — salons communautaires",
                )
                source = "cree"
                crees += 1
                logger.info(
                    "✅ Salon #%s créé (%s)", cle, getattr(salon, "id", "?")
                )
            else:
                overwrites = _overwrites(
                    guilde, role_admin, bot, salon, definition["prive"]
                )
                logger.info(
                    "🔁 Salon #%s réutilisé (%s, source %s)",
                    cle, getattr(salon, "id", "?"), source,
                )
                try:
                    await salon.edit(
                        topic=definition["topic"],
                        overwrites=overwrites,
                        reason="Sentinelle Spatiale — permissions communautaires",
                    )
                except discord.Forbidden:
                    erreurs[cle] = (
                        "salon existant mais permissions non réparées "
                        "(« Gérer les salons » manquante)"
                    )
                    logger.warning(
                        "Salon #%s : permission « Gérer les salons » manquante "
                        "pour réparer ses permissions (ID conservé)", cle,
                    )
                except Exception:
                    erreurs[cle] = "salon existant mais édition des permissions impossible"
                    logger.exception(
                        "Salon #%s : édition des permissions impossible", cle
                    )

            identifiant = int(getattr(salon, "id", 0) or 0)
            if not identifiant:
                raise RuntimeError("salon sans identifiant")
            details[cle] = {
                "id": str(identifiant),
                "nom": str(getattr(salon, "name", definition["nom"])),
                "source": source,
                "prive": bool(definition["prive"]),
            }
            attribut = definition.get("attribut")
            if attribut:
                setattr(config, attribut, identifiant)
            ids_publics = dict(getattr(config, "SALONS_PUBLICS_IDS", {}) or {})
            ids_publics[cle] = str(identifiant)
            config.SALONS_PUBLICS_IDS = ids_publics
        except discord.Forbidden:
            message = (
                f"salon #{cle} NON créé : permission « Gérer les salons » "
                "manquante"
            )
            erreurs[cle] = message
            logger.error("❌ %s", message)
        except Exception as exc:
            erreurs[cle] = f"salon #{cle} NON créé : {type(exc).__name__}: {exc}"
            logger.exception("❌ Salon #%s : installation impossible", cle)

    _sauvegarder(details, erreurs)
    if erreurs:
        logger.error(
            "⚠️ Salons communautaires : %d vérifié(s), %d créé(s), %d erreur(s) : %s",
            len(details), crees, len(erreurs), "; ".join(erreurs.values()),
        )
    else:
        logger.info(
            "✅ Salons communautaires : %d vérifié(s), %d créé(s), aucun doublon",
            len(details), crees,
        )
    return {"salons": details, "erreurs": erreurs, "crees": crees}


async def installer_acces_apres_regles(client) -> dict:
    """Rend `#sondages` et le vocal invisibles avant l'acceptation.

    Demande du 17/11/2026 : les deux salons créés par l'utilisateur ne
    doivent apparaître qu'une fois les règles acceptées. Discord ne sait
    pas filtrer sur `pending` : on utilise donc les rôles d'acceptation
    (`✅ Membre`, `📜 Règles acceptées`) et on retire `Voir le salon` à
    `@everyone`. Pour le vocal, `Se connecter` est retiré aussi.

    Les IDs viennent du `.env` (`DISCORD_SALON_SONDAGES`, `DISCORD_SALON_VOCAL`).
    Un ID absent est ignoré, pour ne jamais casser une instance sans ces
    salons. Appelé après la création des rôles et des salons au boot.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return {"salons": {}, "erreurs": {}}
    guilde = client.get_guild(public_id)
    if guilde is None:
        return {"salons": {}, "erreurs": {"serveur": "serveur introuvable"}}

    cibles = (
        ("sondages", int(getattr(config, "SALON_SONDAGES", 0) or 0), False),
        ("vocal", int(getattr(config, "SALON_VOCAL", 0) or 0), True),
    )
    if not any(identifiant for _, identifiant, _ in cibles):
        logger.info(
            "Accès après règles : DISCORD_SALON_SONDAGES/DISCORD_SALON_VOCAL absents"
        )
        return {"salons": {}, "erreurs": {}}

    details: dict[str, dict] = {}
    erreurs: dict[str, str] = {}
    for cle, identifiant, vocal in cibles:
        if not identifiant:
            logger.info("Accès après règles : salon #%s non configuré", cle)
            continue
        try:
            salon = await _salon_apres_regles(guilde, cle, identifiant, vocal)
            details[cle] = {
                "id": str(getattr(salon, "id", identifiant)),
                "nom": str(getattr(salon, "name", cle)),
                "vocal": vocal,
            }
        except discord.Forbidden:
            erreurs[cle] = (
                "permission « Gérer les salons » manquante pour verrouiller "
                "ce salon"
            )
            logger.warning("Accès après règles : %s", erreurs[cle])
        except Exception as exc:
            erreurs[cle] = f"{type(exc).__name__}: {exc}"
            logger.exception("Accès après règles : #%s impossible", cle)

    if erreurs:
        logger.error(
            "⚠️ Accès après règles : %d verrouillé(s), %d erreur(s) : %s",
            len(details), len(erreurs), "; ".join(erreurs.values()),
        )
    else:
        logger.info(
            "✅ Accès après règles : %d salon(s) réservé(s) aux membres validés",
            len(details),
        )
    return {"salons": details, "erreurs": erreurs}


def identifiant(cle: str) -> str | None:
    """ID mémorisé d'un salon (utile aux diagnostics et aux tests)."""
    etat = (db.charger_state(ETAT_SALONS_PUBLICS) or {}).get("donnees_etat") or {}
    salon = (etat.get("salons") or {}).get(cle) or {}
    return salon.get("id")