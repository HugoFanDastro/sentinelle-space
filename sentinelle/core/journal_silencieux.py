"""
🔇 SENTINELLE SPATIALE — Notifications silencieuses vers #logs

Demande utilisateur (29/09/2026) : tous les "mouvements discrets" —
créations SANS message Discord (éclipses, transit de Mercure…),
mises à jour de données, détections en attente — laissent une trace
DISCRÈTE dans #logs-sentinel : l'utilisateur voit que la Sentinelle
travaille sans que les salons publics soient pollués.

Anti-flood : les créations par lot (20 éclipses d'un coup) sont
REGROUPÉES en UN SEUL message résumé (flush automatique à la fin du
cycle via `flush()`, appelé par les cycles concernés).

Le message lui-même est sobre : un embed gris "Silence radio" qui dit
ce qui a été enregistré et QUAND le premier message public arrivera
(premier palier). Pas d'alerte rouge — ce n'est PAS une erreur.
"""

import logging
from datetime import datetime, timezone

from sentinelle.core.config import config

logger = logging.getLogger(__name__)

# Regroupement : un message #logs par (module, catégorie) et par cycle
_lot_en_cours: dict[str, list[str]] = {}

EMOJI_CATEGORIES = {
    "eclipses": "🌑",
    "transits": "🛸",
    "meteores": "🌠",
    "cometes": "☄️",
    "geocroisseurs": "🪨",
    "lancements": "🚀",
    "exoplanetes": "🪐",
    "cosmos_violent": "💥",
    "missions": "🛰️",
    # Ajouts du 02/10 avec le journal de cycle : sans emoji, les lignes
    # de ces modules sortaient prefixees par un vilain point.
    "apod": "🖼️",
    "actus": "📰",
    "anecdotes": "🗝️",
    "aurores": "🌌",
    "ciel_du_jour": "🔭",
    "veille": "💓",
}


def _webhook_logs_disponible() -> str | None:
    try:
        return config.get_webhook("logs")
    except Exception:
        return None


def noter_mouvement_discret(module: str, texte: str, categorie: str | None = None) -> None:
    """Enregistre un mouvement discret (création BDD sans message public).

    Regroupé par module : le message part au `flush()` de fin de cycle.
    Jamais d'exception : les logs Discord ne doivent jamais casser un cycle.
    """
    cle = module
    emoji = EMOJI_CATEGORIES.get(categorie or module, "•")
    _lot_en_cours.setdefault(cle, []).append(f"{emoji} {texte}" if texte else emoji)
    logger.info("🔇 [silencieux] %s", texte)


def flush(module: str, categorie: str = "logs", dry_run: bool = False) -> bool:
    """Poste le résumé regroupé des mouvements discrets du cycle.

    Retourne True si un message a été envoyé. Vide le lot quoi qu'il arrive
    (un lot non envoyé ne doit pas s'accumuler à l'infini).
    """
    lignes = _lot_en_cours.pop(module, [])
    if not lignes:
        return False

    if dry_run:
        logger.info("[DRY-RUN] %d mouvement(s) discret(s) (%s)", len(lignes), module)
        return False

    webhook = _webhook_logs_disponible()
    if not webhook:
        return False

    corps = "\n".join(lignes[:25])  # garde-fou taille
    if len(lignes) > 25:
        corps += f"\n… et {len(lignes) - 25} autres"
    corps += (
        f"\n\n🕐 Premier message public : au premier palier d'alerte "
        f"(les rappels sont déjà programmés en base)."
    )

    embed = {
        "title": "🔇 SILENCE RADIO — MOUVEMENTS ENREGISTRÉS",
        "description": f"__Mouvements discrets du cycle `{module}`__\n\n{corps}",
        "color": 0x2F4F4F,  # gris ardoise : info, PAS une erreur (pas de rouge)
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "SENTINELLE SPATIALE · Journal silencieux"},
    }

    payload = {
        "embeds": [embed],
        "username": "⚙️ Radar silencieux",
    }
    try:
        import requests

        reponse = requests.post(webhook, json=payload, timeout=10)
        if reponse.status_code in (200, 204):
            logger.info("Journal silencieux envoyé : %d ligne(s) (%s)", len(lignes), module)
            return True
        logger.error("Journal silencieux refusé (HTTP %s)", reponse.status_code)
    except Exception as exc:
        logger.error("Journal silencieux impossible : %s", exc)
    return False


def notifier_et_flush(module: str, texte: str, categorie: str | None = None,
                      dry_run: bool = False) -> bool:
    """Raccourci une-ligne : noter un mouvement puis vider le lot."""
    noter_mouvement_discret(module, texte, categorie)
    return flush(module, categorie=categorie or "logs", dry_run=dry_run)
