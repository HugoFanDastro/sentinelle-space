"""
Sentinelle Spatiale · Archivage des médias APOD (demande 01/10)

« Est-ce que les images APOD sont sauvegardées dans la BDD ? » — NON
(seulement leurs URLs dans apod_history). Désormais : téléchargement +
table apod_media (migration 005), export JSON. Jamais bloquant.
"""

import json
from unittest.mock import patch

from sentinelle.modules.apod import archivage as ar


def _apod_data(**sur) -> dict:
    return {
        "date": "2026-10-01",
        "url": "https://apod.nasa.gov/apod/image/2601/img.jpg",
        "hdurl": "https://apod.nasa.gov/apod/image/2601/img_full.jpg",
        "title": "Une nebuleuse",
        "media_type": "image",
        **sur,
    }


def _telechargement_factice(contenu: bytes):
    class _Raw:
        def read(self, n, decode_content=False):
            return contenu

    class _Resp:
        raw = _Raw()

        def raise_for_status(self):
            return None

    return _Resp()


def test_migration_apod_media_existe():
    from sentinelle.core.database import get_connection

    conn = get_connection()
    tables = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    conn.close()
    assert "apod_media" in tables


def test_image_telechargee_et_gravee(tmp_path, monkeypatch):
    """L'image est téléchargée dans images/apod/ et référencée en BDD."""
    contenu = b"\xff\xd8fakejpeg" * 10
    monkeypatch.setattr(ar, "DOSSIER_MEDIA", str(tmp_path / "apod"))
    with patch.object(ar.requests, "get",
                      return_value=_telechargement_factice(contenu)):
        nom = ar.archiver_media(_apod_data())

    assert nom == "apod-2026-10-01.jpg"
    assert (tmp_path / "apod" / nom).read_bytes() == contenu

    from sentinelle.core.database import get_connection

    conn = get_connection()
    conn.row_factory = None
    row = conn.execute(
        "SELECT fichier, octets, titre, hd_url FROM apod_media"
        " WHERE apod_date='2026-10-01'"
    ).fetchone()
    conn.close()
    assert row[0] == nom
    assert row[1] == len(contenu)
    assert row[2] == "Une nebuleuse"
    assert row[3].endswith("_full.jpg")


def test_idempotent_pas_de_double_telechargement(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DOSSIER_MEDIA", str(tmp_path / "apod"))
    with patch.object(ar.requests, "get",
                      return_value=_telechargement_factice(b"x")) as mock:
        ar.archiver_media(_apod_data())
        nom2 = ar.archiver_media(_apod_data())
    assert nom2 is None
    assert mock.call_count == 1


def test_video_pas_telechargee_mais_gravee(tmp_path, monkeypatch):
    """Les vidéos YouTube ne se téléchargent pas : métadonnées seulement."""
    monkeypatch.setattr(ar, "DOSSIER_MEDIA", str(tmp_path / "apod"))
    with patch.object(ar.requests, "get") as mock:
        nom = ar.archiver_media(
            _apod_data(media_type="video", url="https://youtube.com/watch?v=x",
                       hdurl=None)
        )
    assert nom is None and mock.call_count == 0

    from sentinelle.core.database import get_connection

    conn = get_connection()
    n = conn.execute(
        "SELECT COUNT(*) FROM apod_media WHERE apod_date='2026-10-01'"
    ).fetchone()[0]
    conn.close()
    assert n == 1


def test_echec_reseau_non_bloquant(tmp_path, monkeypatch):
    """Pan NASA pendant le téléchargement : la ligne est gravée sans
    fichier, AUCUNE exception remontée (l'envoi Discord a déjà réussi)."""
    monkeypatch.setattr(ar, "DOSSIER_MEDIA", str(tmp_path / "apod"))

    with patch.object(
        ar.requests, "get", side_effect=ar.requests.ConnectionError("pan")
    ):
        nom = ar.archiver_media(_apod_data())   # ne doit PAS lever

    assert nom is None

    from sentinelle.core.database import get_connection

    conn = get_connection()
    row = conn.execute(
        "SELECT fichier, octets FROM apod_media WHERE apod_date='2026-10-01'"
    ).fetchone()
    conn.close()
    assert row["fichier"] is None and row["octets"] == 0


def test_export_json(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DOSSIER_MEDIA", str(tmp_path / "apod"))
    with patch.object(ar.requests, "get",
                      return_value=_telechargement_factice(b"data")):
        ar.archiver_media(_apod_data())

    chemin = tmp_path / "archive.json"
    nb = ar.exporter_vers_json(str(chemin))
    assert nb == 1
    data = json.loads(chemin.read_text(encoding="utf-8"))
    assert data[0]["apod_date"] == "2026-10-01"
