"""Continuité des messages Discord après rotation d'un webhook (G02-B3).

Un message publié par un webhook n'appartient qu'à ce webhook : les routes
`PATCH`/`DELETE /webhooks/{id}/{token}/messages/{id}` sont réservées au
« même token » (documentation officielle). Après remplacement d'un webhook,
un message antérieur répond donc `404`, exactement comme un message
supprimé. **Confondre les deux fait perdre le suivi ou republie en double.**

Ce module distingue quatre situations, avec UNE seule abstraction partagée
par tous les appelants :

- `ABSENT` : le message n'existe plus (prouvé) ;
- `ANCIEN_PROPRIETAIRE` : le message existe, mais il appartient à un
  webhook remplacé — aucune édition ni suppression par le webhook actuel
  n'est possible ;
- `PERMISSION` : le webhook ou le bot n'a pas les droits ;
- `TEMPORAIRE` : 429, 5xx, réseau, réponse ambiguë — réessayer plus tard ;
- `INDETERMINE` : l'existence n'a pas pu être vérifiée (pas de
  `DISCORD_TOKEN`, réseau coupé) — **ne rien détruire**, réessayer.

La vérification d'existence utilise le token de bot déjà présent sur la VM
(`GET /channels/{id}/messages/{id}`), en lecture seule. Elle n'est faite
qu'APRÈS un 404 : aucun appel supplémentaire sur le chemin nominal.

Aucune URL de webhook ni aucun token n'est journalisé : les caches sont
indexés par empreinte SHA-256 tronquée.
"""

from __future__ import annotations

import hashlib
import json
import logging

import aiohttp

logger = logging.getLogger(__name__)

#: Résultats possibles d'une tentative d'édition ou de suppression.
EDITE = "edite"
ABSENT = "absent"
ANCIEN_PROPRIETAIRE = "ancien_proprietaire"
PERMISSION = "permission"
TEMPORAIRE = "temporaire"
INDETERMINE = "indetermine"

#: Durée courte : cette vérification ne doit jamais retarder un cycle.
TIMEOUT_S = 10

#: webhook (empreinte) -> channel_id. Le salon ne change pas pendant la vie
#: du processus ; une rotation change l'URL donc l'entrée, sans fuite.
_SALONS: dict[str, str] = {}


def _cle(url: str) -> str:
    return hashlib.sha256((url or "").encode("utf-8")).hexdigest()[:24]


def lien_message(
    guild_id, channel_id, message_id
) -> str | None:
    """Lien de saut Discord, quand les trois identifiants sont connus."""
    if not (guild_id and channel_id and message_id):
        return None
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def qualifier(statut: int | None, code, existe: bool | None) -> str:
    """Qualifie un échec d'édition/suppression — fonction PURE, testable.

    `existe` n'est consulté que pour un 404 : c'est la seule situation où
    un message absent et un message d'un ancien webhook se confondent.
    """
    if statut in (200, 201, 204):
        return EDITE
    if statut in (401, 403):
        return PERMISSION
    if statut == 404:
        # 10015 = webhook inconnu : notre URL est morte (configuration),
        # pas le message. Aucune vérification d'existence n'a de sens.
        if code == 10015:
            return PERMISSION
        if existe is True:
            return ANCIEN_PROPRIETAIRE
        if existe is False:
            return ABSENT
        return INDETERMINE
    # 429, 5xx, timeout, réponse illisible : jamais définitif.
    return TEMPORAIRE


def _token_bot() -> str:
    """Token de bot, lu à l'appel (monkeypatchable dans les tests)."""
    try:
        from sentinelle.core.config import config

        return str(getattr(config, "DISCORD_TOKEN", "") or "")
    except Exception:  # configuration incomplète : on dégrade
        return ""


async def _json(session, url: str, *, bot: bool = False):
    entetes = {"User-Agent": "SentinelleSpaciale/1.0 (continuite)"}
    jeton = _token_bot() if bot else ""
    if bot:
        if not jeton:
            return None, None
        entetes["Authorization"] = f"Bot {jeton}"
    try:
        async with session.get(url, headers=entetes, timeout=TIMEOUT_S) as rep:
            corps = await rep.text()
            try:
                donnees = json.loads(corps) if corps else None
            except Exception:
                donnees = None
            return rep.status, donnees
    except Exception as exc:  # réseau, DNS, timeout
        logger.debug("Continuité Discord : lecture impossible (%s)", type(exc).__name__)
        return None, None


async def salon_du_webhook(webhook_url: str, *, session=None) -> str | None:
    """Identifiant du salon d'un webhook, via ses métadonnées (sans bot)."""
    if not webhook_url:
        return None
    cle = _cle(webhook_url)
    if cle in _SALONS:
        return _SALONS[cle]
    morceaux = [m for m in webhook_url.split("/") if m]
    if len(morceaux) < 2:
        return None
    webhook_id, jeton = morceaux[-2], morceaux[-1]
    if not webhook_id.isdigit():
        return None
    fermer = session is None
    session = session or aiohttp.ClientSession()
    try:
        statut, meta = await _json(
            session,
            f"https://discord.com/api/v10/webhooks/{webhook_id}/{jeton}",
        )
    finally:
        if fermer:
            await session.close()
    if statut != 200 or not isinstance(meta, dict) or not meta.get("channel_id"):
        return None
    _SALONS[cle] = str(meta["channel_id"])
    return _SALONS[cle]


async def message_existe(
    message_id: str,
    webhook_url: str = "",
    *,
    channel_id: str | None = None,
    session=None,
) -> bool | None:
    """Le message existe-t-il encore ? `None` = impossible à vérifier.

    Le bot ne lit que l'identifiant demandé (aucun historique, aucun
    contenu) : `200` = présent, `404` = absent, tout le reste = inconnu.
    """
    if not message_id:
        return None
    salon = str(channel_id or "") or await salon_du_webhook(
        webhook_url, session=session
    )
    if not salon or not _token_bot():
        return None
    fermer = session is None
    session = session or aiohttp.ClientSession()
    try:
        statut, _ = await _json(
            session,
            "https://discord.com/api/v10/channels/"
            f"{salon}/messages/{message_id}",
            bot=True,
        )
    finally:
        if fermer:
            await session.close()
    if statut == 200:
        return True
    if statut == 404:
        return False
    return None


async def qualifier_echec(
    message_id: str,
    webhook_url: str = "",
    *,
    statut: int | None,
    code=None,
    channel_id: str | None = None,
    session=None,
) -> str:
    """Qualifie un échec, en vérifiant l'existence UNIQUEMENT sur un 404."""
    if statut != 404 or code == 10015:
        return qualifier(statut, code, None)
    existe = await message_existe(
        message_id, webhook_url, channel_id=channel_id, session=session
    )
    return qualifier(statut, code, existe)


async def lire_message(
    message_id: str, webhook_url: str = "", *, session=None
) -> dict | None:
    """Relit un message déjà publié : webhook propriétaire, puis bot.

    Sert notamment au rejeu APOD des dates antérieures à l'archivage de
    `summary_fr` : après une rotation, le webhook courant ne peut plus lire
    l'ancien message, mais le bot le peut encore (lecture seule).
    """
    if not message_id:
        return None
    morceaux = [m for m in (webhook_url or "").split("/") if m]
    if len(morceaux) >= 2 and morceaux[-2].isdigit():
        fermer = session is None
        session = session or aiohttp.ClientSession()
        try:
            statut, donnees = await _json(
                session,
                "https://discord.com/api/v10/webhooks/"
                f"{morceaux[-2]}/{morceaux[-1]}/messages/{message_id}",
            )
            if statut == 200 and isinstance(donnees, dict):
                return donnees
            salon = await salon_du_webhook(webhook_url, session=session)
            if not salon or not _token_bot():
                return None
            statut, donnees = await _json(
                session,
                f"https://discord.com/api/v10/channels/{salon}/messages/{message_id}",
                bot=True,
            )
            if statut == 200 and isinstance(donnees, dict):
                return donnees
            return None
        finally:
            if fermer:
                await session.close()
    # Sans webhook exploitable : le bot seul peut suffire.
    salon = await salon_du_webhook(webhook_url, session=session)
    if not salon:
        return None
    fermer = session is None
    session = session or aiohttp.ClientSession()
    try:
        statut, donnees = await _json(
            session,
            f"https://discord.com/api/v10/channels/{salon}/messages/{message_id}",
            bot=True,
        )
        return donnees if statut == 200 and isinstance(donnees, dict) else None
    finally:
        if fermer:
            await session.close()


def reinitialiser_cache() -> None:
    """Vide le cache des salons (tests, ou changement de webhook)."""
    _SALONS.clear()
