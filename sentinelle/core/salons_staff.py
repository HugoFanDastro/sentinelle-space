"""Salons privés du staff : #admin et #tests (15/11/2026).

Le serveur public n'avait aucun endroit réservé au staff. `#admin` centralise
les décisions (quêtes, events, boutique) et `#tests` permet d'essayer les
commandes sans polluer les salons publics.

Les deux salons sont PRIVÉS : `@everyone` ne les voit pas. Le rôle
`👑 Admin` et le bot y ont accès. L'installateur est idempotent : il retrouve
un salon existant par son nom (ou par l'ID de `.env`) et ne recrée rien.

Le mode test est isolé dans `niveaux` : une activité dans #tests écrit dans
`xp_test` / `eclats_test` et `xp_journal.environnement='test'`, jamais dans
les totaux de production.
"""

import logging

import discord

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.roles_publics import ROLE_ADMIN

logger = logging.getLogger(__name__)

ETAT_SALONS_STAFF = "salons_staff"
NOM_ADMIN = "admin"
NOM_TESTS = "tests"

_TOPICS = {
    NOM_ADMIN: (
        "🛠️ Espace staff — préparation des quêtes, événements et boutiques. "
        "Privé : Admin + bot uniquement."
    ),
    NOM_TESTS: (
        "🧪 Tests isolés — l'XP et les Éclats gagnés ici ne comptent PAS "
        "dans le serveur. /test_reset efface la session."
    ),
}

_cache: dict[str, int] = {}


def _cache_salon(nom: str) -> int:
    """ID mémorisé, avec priorité au `.env` (utile en dépannage)."""
    force = int(getattr(config, "SALON_ADMIN" if nom == NOM_ADMIN else "SALON_TESTS", 0) or 0)
    if force:
        return force
    if nom in _cache:
        return _cache[nom]
    etat = db.charger_state(ETAT_SALONS_STAFF) or {}
    identifiant = int((etat.get("donnees_etat") or {}).get(nom) or 0)
    if identifiant:
        _cache[nom] = identifiant
    return identifiant


def identifiant_salon(nom: str) -> int:
    """ID de #admin ou #tests (0 si l'installateur n'a pas encore tourné)."""
    return _cache_salon(nom)


def environnement_pour_salon(channel_id: int | str | None) -> str:
    """`'test'` dans #tests, sinon `'prod'`.

    #admin est un salon de travail : il ne crédite rien du tout, comme tous
    les salons hors serveur public. Les appelants testent `salon_staff`.
    """
    try:
        identifiant = int(channel_id or 0)
    except (TypeError, ValueError):
        return "prod"
    return "test" if identifiant and identifiant == _cache_salon(NOM_TESTS) else "prod"


def est_salon_staff(channel_id: int | str | None) -> bool:
    """Vrai pour #tests et #admin : aucun XP de production n'y est gagné."""
    try:
        identifiant = int(channel_id or 0)
    except (TypeError, ValueError):
        return False
    if not identifiant:
        return False
    return identifiant in (_cache_salon(NOM_TESTS), _cache_salon(NOM_ADMIN))


def _trouver_salon(guilde, nom: str):
    force = int(getattr(config, "SALON_ADMIN" if nom == NOM_ADMIN else "SALON_TESTS", 0) or 0)
    if force:
        salon = guilde.get_channel(force)
        if salon is not None:
            return salon
    return discord.utils.get(getattr(guilde, "text_channels", []) or [], name=nom)


def _overwrites(guilde, role_admin, bot, salon=None) -> dict:
    """Permissions minimales, en conservant les overwrites existants."""
    overwrites = dict(getattr(salon, "overwrites", {}) or {})
    everyone = getattr(guilde, "default_role", None)
    if everyone is not None:
        overwrites[everyone] = discord.PermissionOverwrite(view_channel=False)
    if role_admin is not None:
        overwrites[role_admin] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
        )
    if bot is not None:
        overwrites[bot] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
            manage_channels=True,
        )
    return overwrites


async def installer(client) -> dict[str, str]:
    """Crée ou répare #admin et #tests. Retourne `{nom: id}`.

    Jamais bloquant pour le boot : une erreur est journalisée et les autres
    salons continuent d'être traités.
    """
    public_id = int(getattr(config, "PUBLIC_GUILD_ID", 0) or 0)
    if not public_id:
        return {}
    guilde = client.get_guild(public_id)
    if guilde is None:
        logger.warning("Salons staff : serveur public %s introuvable", public_id)
        return {}

    role_admin = discord.utils.get(getattr(guilde, "roles", []) or [], name=ROLE_ADMIN)
    bot = getattr(guilde, "me", None)
    resultat: dict[str, str] = {}

    for nom in (NOM_ADMIN, NOM_TESTS):
        try:
            salon = _trouver_salon(guilde, nom)
            overwrites = _overwrites(guilde, role_admin, bot, salon)
            if salon is None:
                salon = await guilde.create_text_channel(
                    name=nom,
                    topic=_TOPICS[nom],
                    overwrites=overwrites,
                    reason="Sentinelle Spatiale — salons privés du staff",
                )
                logger.info("✅ Salon privé #%s créé (%s)", nom, getattr(salon, "id", "?"))
            else:
                await salon.edit(
                    overwrites=overwrites,
                    reason="Sentinelle Spatiale — permissions staff",
                )
                logger.info("🔒 Salon #%s vérifié (%s)", nom, getattr(salon, "id", "?"))
            identifiant = int(getattr(salon, "id", 0) or 0)
            if identifiant:
                _cache[nom] = identifiant
                resultat[nom] = str(identifiant)
        except discord.Forbidden:
            logger.warning(
                "Salon #%s : permission « Gérer les salons » manquante", nom
            )
        except Exception:
            logger.exception("Salon #%s : installation impossible", nom)

    if resultat:
        donnees = dict((db.charger_state(ETAT_SALONS_STAFF) or {}).get("donnees_etat") or {})
        donnees.update(resultat)
        db.sauvegarder_state(ETAT_SALONS_STAFF, donnees_etat=donnees)
    return resultat


def reinitialiser_cache() -> None:
    """Vide le cache d'IDs (tests ou après un changement de serveur)."""
    _cache.clear()
