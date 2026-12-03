import json
import logging
import os
from datetime import date

from sentinelle.core.database import get_connection

logger = logging.getLogger(__name__)

MODULE = "apod"


def _norm_date(apod_date: str | None) -> str:
    """Normalise '2025-05-06' (la NASA fournit déjà ce format ISO court)."""
    return (apod_date or "").strip()


# ── Anti-doublon sur la BDD SQLite (table apod_history, migration 003) ──

def already_sent_db(apod_date: str | None) -> bool:
    """Vrai si l'APOD de cette date a déjà été envoyée (table apod_history)."""
    if not apod_date:
        return False
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM apod_history WHERE apod_date = ?", (apod_date,)
    ).fetchone()
    conn.close()
    return row is not None


def mark_as_sent_db(apod_date: str | None, url: str | None = None) -> None:
    """Marque cette date comme envoyée dans apod_history (idempotent)."""
    apod_date = _norm_date(apod_date)
    if not apod_date:
        return
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO apod_history (apod_date, url, sent_at)
        VALUES (?, ?, ?)
        ON CONFLICT(apod_date) DO NOTHING
        """,
        (apod_date, url, date.today().isoformat()),
    )
    conn.commit()
    conn.close()
    logger.info(f"APOD du {apod_date} marqué comme envoyé (BDD)")


# ── Compat : historique JSON hérité (reprise des dates déjà envoyées) ──

HISTORY_FILE = os.path.join(os.path.dirname(__file__), "sent_history.json")


def _load_json_history() -> list:
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("sent_dates", [])
    except (json.JSONDecodeError, OSError):
        return []


# Compat : anciens noms conservés
already_sent = already_sent_db
mark_as_sent = mark_as_sent_db


def import_json_history() -> int:
    """
    Reprise des dates du fichier sent_history.json hérité vers apod_history
    (idempotent). Retourne le nombre de dates réellement importées.
    """
    imported = 0
    for apod_date in _load_json_history():
        if not already_sent_db(apod_date):
            mark_as_sent_db(apod_date)
            imported += 1
    if imported:
        logger.info(f"{imported} date(s) importée(s) de sent_history.json")
    return imported
