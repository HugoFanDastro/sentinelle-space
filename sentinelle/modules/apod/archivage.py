"""
🖼️ Archivage des médias APOD en BDD (demande 01/10 : « les images APOD
sont-elles sauvegardées ? » — non, seule l'URL l'était, dans apod_history).

Chaque image envoyée est TÉLÉCHARGÉE puis son fichier référencé dans
apod_media (migration 005) avec les métadonnées : titre, type, taille,
URL d'origine. Objectif : si NASA déplace/efface une image, l'historique
reste consultable localement (fichiers images/ + table apod_media).

Robustesse : un échec de téléchargement n'empêche JAMAIS l'envoi
Discord (l'archivage est un bonus, pas une dépendance) — simple log.
Les vidéos (YouTube) ne sont pas téléchargées : seules leurs
métadonnées sont gravées.
"""

import logging
import os
from datetime import datetime, timezone

import requests

from sentinelle.core.database import get_connection

logger = logging.getLogger(__name__)

# dossier des images archivées, à côté de la BDD
DOSSIER_MEDIA = os.path.join("images", "apod")
TIMEOUT_DL = 60          # les HD NASA font parfois 5-10 Mo
MAX_OCTETS = 30 * 1024 * 1024   # garde-fou (30 Mo)


def _norm_date(apod_date: str | None) -> str:
    return (apod_date or "").strip()


def archiver_media(apod_data: dict) -> str | None:
    """Télécharge l'image APOD et grave la ligne apod_media.

    apod_data : réponse NASA (date, url, hdurl, title, media_type…).
    Retourne le nom du fichier téléchargé, ou None (échec, vidéo, déjà là).
    Idempotent : la date est la clé primaire — déjà archivée = no-op.
    """
    apod_date = _norm_date(apod_data.get("date"))
    if not apod_date:
        return None

    conn = get_connection()
    deja = conn.execute(
        "SELECT 1 FROM apod_media WHERE apod_date = ?", (apod_date,)
    ).fetchone()
    conn.close()
    if deja:
        return None

    media_type = apod_data.get("media_type") or "image"
    url_media = apod_data.get("hdurl") or apod_data.get("url") or ""
    nom_fichier = None
    octets = 0

    if media_type == "image" and url_media.startswith("http"):
        try:
            resp = requests.get(url_media, timeout=TIMEOUT_DL, stream=True)
            resp.raise_for_status()
            contenu = resp.raw.read(MAX_OCTETS + 1, decode_content=True)
            if len(contenu) > MAX_OCTETS:
                logger.warning("APOD %s : image > 30 Mo, archivage abandonné", apod_date)
            else:
                extension = os.path.splitext(
                    requests.utils.unquote(url_media.split("?")[0])
                )[1].lower() or ".jpg"
                os.makedirs(DOSSIER_MEDIA, exist_ok=True)
                nom_fichier = f"apod-{apod_date}{extension}"
                chemin = os.path.join(DOSSIER_MEDIA, nom_fichier)
                with open(chemin, "wb") as f:
                    f.write(contenu)
                octets = len(contenu)
                logger.info(
                    "🖼️ APOD %s archivé (images/apod/%s, %.1f Mo)",
                    apod_date, nom_fichier, octets / 1_000_000,
                )
        except requests.RequestException as exc:
            # Jamais bloquant : l'envoi Discord a déjà réussi à ce stade.
            logger.warning("APOD %s : archivage impossible (%s)", apod_date, exc)

    conn = get_connection()
    conn.execute(
        """
        INSERT INTO apod_media (
            apod_date, url, hd_url, titre, media_type, fichier, octets,
            telecharge_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(apod_date) DO NOTHING
        """,
        (
            apod_date,
            apod_data.get("url"),
            apod_data.get("hdurl"),
            apod_data.get("title"),
            media_type,
            nom_fichier,
            octets,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    conn.commit()
    conn.close()
    return nom_fichier


def historique_media(limite: int = 50) -> list[dict]:
    """Les médias archivés, du plus récent (pour un futur /export)."""
    conn = get_connection()
    conn.row_factory = __import__("sqlite3").Row
    rows = conn.execute(
        """
        SELECT apod_date, url, hd_url, titre, media_type, fichier, octets
        FROM apod_media ORDER BY apod_date DESC LIMIT ?
        """,
        (limite,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def exporter_vers_json(chemin: str = "apod_archive.json") -> int:
    """Export complet de l'archive (métadonnées) en JSON — retourne le nb."""
    import json

    medias = historique_media(limite=10_000)
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(medias, f, ensure_ascii=False, indent=1)
    logger.info("📦 Archive APOD exportée : %s (%d entrée(s))", chemin, len(medias))
    return len(medias)
