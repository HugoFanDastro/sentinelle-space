"""
Sentinelle Spatiale · Tests APOD (2.1.3 + 2.1.4)

Couvre :
  - extract_youtube_id : tous les formats d'URL (le flux APOD NASA renvoie
    des URLs /embed/VIDEOID, format non géré avant la correction)
  - build_apod_payload : maquette APOD 1.4, règle vidéo stricte (jamais
    d'URL vidéo dans le champ image)
  - anti-doublon : table apod_history (BDD) + reprise de l'historique JSON
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from sentinelle.modules.apod import apod_service as apod_svc


@pytest.fixture(autouse=True)
def _cle_gemini_fictive(monkeypatch):
    """Les tests APOD ne dépendent jamais de la clé Gemini du poste.

    La traduction est mockée dans les tests concernés ; cette valeur
    fictive permet seulement de construire le service sans réseau.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "cle-gemini-fictive-tests")
from sentinelle.modules.apod.apod_service import (
    build_apod_payload,
    extract_youtube_id,
    fetch_apod,
    get_youtube_thumbnail,
    payload_degrade,
)
from sentinelle.modules.apod.anti_doublon import (
    already_sent_db,
    import_json_history,
    mark_as_sent_db,
)


# ────────────────────────────────────────────────────────────────
# extract_youtube_id (fix 2.1.3 : les URLs /embed/ de la NASA)
# ────────────────────────────────────────────────────────────────

def test_extract_youtube_id_format_embed():
    """Format réellement renvoyé par l'API APOD (ex: APOD 2025-05-06)."""
    assert (
        extract_youtube_id("https://www.youtube.com/embed/rQcKIN9vj3U?rel=0")
        == "rQcKIN9vj3U"
    )


def test_extract_youtube_id_formats_classiques():
    assert extract_youtube_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == (
        "dQw4w9WgXcQ"
    )
    assert extract_youtube_id("https://youtu.be/rQcKIN9vj3U") == "rQcKIN9vj3U"
    assert extract_youtube_id("https://m.youtube.com/watch?v=abc123XYZ_9") == (
        "abc123XYZ_9"
    )


def test_extract_youtube_id_formats_divers():
    assert extract_youtube_id("https://www.youtube.com/shorts/rQcKIN9vj3U") == (
        "rQcKIN9vj3U"
    )
    assert extract_youtube_id("https://youtube.com/live/rQcKIN9vj3U") == (
        "rQcKIN9vj3U"
    )
    assert extract_youtube_id("https://www.youtu.be/rQcKIN9vj3U") == "rQcKIN9vj3U"


def test_extract_youtube_id_cas_negatifs():
    assert extract_youtube_id("https://vimeo.com/123456789") is None
    assert extract_youtube_id("") is None
    assert extract_youtube_id(None) is None
    assert extract_youtube_id("https://apod.nasa.gov/apod/astropix.html") is None


def test_get_youtube_thumbnail():
    assert get_youtube_thumbnail("rQcKIN9vj3U") == (
        "https://img.youtube.com/vi/rQcKIN9vj3U/maxresdefault.jpg"
    )


# ────────────────────────────────────────────────────────────────
# build_apod_payload — maquette APOD 1.4
# ────────────────────────────────────────────────────────────────

def _assert_maquette_apod(payload: dict, titre_attendu: str):
    """Maquette APOD (rev.2) : bandeau, titre, horodatage, Réf. — SANS
    fields métier (retour utilisateur : résumé + image seulement)."""
    assert titre_attendu == payload["title"]
    assert "📡 SIGNAL DÉTECTÉ" in payload["description"]
    assert "IMAGE DU JOUR" in payload["description"]
    assert payload["footer"]["text"].startswith("SENTINELLE SPATIALE · Réf.")
    noms = [f["name"] for f in payload["fields"]]
    assert noms[-1] == "🕐 Horodatage"


def test_build_apod_payload_image():
    apod = {
        "date": "2026-09-27",
        "title": "Pillars of Creation",
        "explanation": "…",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/pillars600.jpg",
        "hdurl": "https://apod.nasa.gov/apod/image/pillars.jpg",
    }
    payload = build_apod_payload(apod, "Résumé en français.")

    _assert_maquette_apod(payload, "🌌 PILLARS OF CREATION")
    assert payload["image"]["url"] == "https://apod.nasa.gov/apod/image/pillars.jpg"
    assert "thumbnail" not in payload  # image = grande image, pas de thumb
    assert len(payload["fields"]) == 2  # barre + horodatage seulement (rev.2)
    assert "Traduction automatique — source NASA/APOD" in payload["description"]


def test_build_apod_payload_video_ne_mets_jamais_l_url_dans_image():
    """Règle stricte 2.1.3 : URL vidéo ≠ image Discord."""
    apod = {
        "date": "2025-05-06",
        "title": "The Doubly Warped World of Binary Black Holes",
        "explanation": "…",
        "media_type": "video",
        "url": "https://www.youtube.com/embed/rQcKIN9vj3U?rel=0",
        "thumbnail_url": "https://img.youtube.com/vi/rQcKIN9vj3U/0.jpg",
    }
    payload = build_apod_payload(apod, "Résumé en français.")

    _assert_maquette_apod(
        payload, "🎬 THE DOUBLY WARPED WORLD OF BINARY BLACK HOLES"
    )
    assert "image" not in payload  # JAMAIS d'URL vidéo dans le champ image
    assert payload["thumbnail"]["url"] == (
        "https://img.youtube.com/vi/rQcKIN9vj3U/0.jpg"
    )
    # rev.2 : le lien de la vidéo vit dans la DESCRIPTION (plus de field)
    assert "[📺 Regarder la vidéo]" in payload["description"]
    assert "youtube.com/embed/rQcKIN9vj3U" in payload["description"]


def test_build_apod_payload_video_sans_thumbnail_nasa():
    """Sans thumbnail NASA → miniature YouTube générée depuis l'ID extrait."""
    apod = {
        "date": "2025-05-06",
        "title": "Binary Black Holes",
        "media_type": "video",
        "url": "https://www.youtube.com/embed/rQcKIN9vj3U?rel=0",
    }
    payload = build_apod_payload(apod, "Résumé.")
    assert payload["thumbnail"]["url"] == (
        "https://img.youtube.com/vi/rQcKIN9vj3U/maxresdefault.jpg"
    )


def test_build_apod_payload_vimeo_sans_miniature():
    """Vimeo : pas d'aperçu, mais le lien reste cliquable (description)."""
    apod = {
        "date": "2024-01-15",
        "title": "Some Vimeo Video",
        "media_type": "video",
        "url": "https://vimeo.com/123456789",
    }
    payload = build_apod_payload(apod, "Résumé.")
    assert "image" not in payload
    assert "thumbnail" not in payload
    assert "[📺 Regarder la vidéo]" in payload["description"]
    assert "vimeo.com/123456789" in payload["description"]


def test_build_apod_payload_media_inconnu():
    assert build_apod_payload({"media_type": "gadget"}, "Résumé.") is None


# ────────────────────────────────────────────────────────────────
# Garde-fou payload dégradé (incident 30/09/2026 : pendant sa panne,
# api.nasa.gov a répondu 200 avec le titre du site « NASA SCIENCE »
# et son logo à la place de l'APOD → faux embed posté dans le salon)
# ────────────────────────────────────────────────────────────────

def test_payload_degrade_titre_site_et_logo():
    """Le payload exact servi par l'API pendant la panne du 30/09."""
    apod = {
        "date": "2026-09-30",
        "title": "NASA SCIENCE",
        "media_type": "image",
        "url": (
            "https://science.nasa.gov/wp-content/themes/nasa-child/"
            "assets/images/nasa-logo@2x.png"
        ),
    }
    assert payload_degrade(apod) is True


def test_payload_degrade_insensible_a_la_casse():
    assert payload_degrade({"title": "nasa science", "url": "https://x/y.jpg"}) is True
    assert payload_degrade({"title": "Arp 78", "url": "https://x/nasa-logo@2x.png"}) is True


def test_payload_normal_pas_degrade():
    apod = {
        "date": "2026-09-30",
        "title": "Arp 78: Peculiar Galaxy in Aries",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2609/NGC772.jpg",
        "hdurl": "https://apod.nasa.gov/apod/image/2609/NGC772.jpg",
    }
    assert payload_degrade(apod) is False
    assert payload_degrade({}) is False
    assert payload_degrade(None) is False


def test_fetch_apod_refuse_payload_degrade(monkeypatch):
    """API 200 mais contenu site → fetch renvoie {} (échec traité)."""
    # P01 : le repli legacy n'est tenté qu'avec une clé présente.
    monkeypatch.setenv("NASA_API_KEY", "x")
    reponse = MagicMock(status_code=200)
    reponse.raise_for_status.return_value = None
    reponse.json.return_value = {
        "date": "2026-09-30",
        "title": "NASA SCIENCE",
        "url": "https://science.nasa.gov/.../nasa-logo@2x.png",
    }
    with patch(
        "sentinelle.modules.apod.apod_service.requests.get", return_value=reponse
    ):
        assert asyncio.run(fetch_apod("2026-09-30")) == {}


def test_process_apod_trace_event_et_message():
    """Retour récap 00h00 : l'APOD n'apparaissait jamais dans « Signaux du
    jour » (aucun event créé). Contrat : envoi réussi → event + message
    enregistrés (external_id = apod-<date>, idempotent)."""
    import sentinelle.modules.apod.apod_service as svc

    apod = {
        "date": "2026-09-30",
        "title": "Arp 78: Peculiar Galaxy in Aries",
        "explanation": "Peculiar spiral galaxy...",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2609/NGC772.jpg",
        "hdurl": "https://apod.nasa.gov/apod/image/2609/NGC772.jpg",
    }

    async def fake_fetch(date=None):
        return apod

    async def fake_send(payload, webhook_url):
        return True, "999"

    with (
        patch.object(svc, "fetch_apod", fake_fetch),
        patch.object(svc, "send_payload", fake_send),
        patch(
            "sentinelle.modules.apod.translation_service.APODTranslationService"
            ".translate_and_summarize",
            return_value={"summary_fr": "Résumé FR."},
        ),
        patch.object(svc.db, "creer_event", return_value=77) as mock_creer,
        patch.object(svc.db, "enregistrer_message_discord") as mock_enreg,
    ):
        payload = asyncio.run(svc.process_apod("2026-09-30", "https://hook/x"))

    assert payload is not None
    kwargs = mock_creer.call_args.kwargs
    assert kwargs["categorie"] == "apod"
    assert kwargs["external_id"] == "apod-2026-09-30"
    assert kwargs["statut"] == "termine"
    mock_enreg.assert_called_once_with(77, "apod", "999", "apod")


def test_process_apod_dry_run_ne_trace_rien():
    """Dry-run : pas d'envoi, pas d'event (5.2.1)."""
    import sentinelle.modules.apod.apod_service as svc

    apod = {
        "date": "2026-09-30",
        "title": "Arp 78",
        "media_type": "image",
        "url": "https://x/y.jpg",
        "hdurl": "https://x/y.jpg",
    }

    async def fake_fetch(date=None):
        return apod

    with (
        patch.object(svc, "fetch_apod", fake_fetch),
        patch(
            "sentinelle.modules.apod.translation_service.APODTranslationService"
            ".translate_and_summarize",
            return_value={"summary_fr": "Résumé FR."},
        ),
        patch.object(svc.db, "creer_event") as mock_creer,
        patch.object(svc, "send_payload") as mock_send,
    ):
        payload = asyncio.run(svc.process_apod("2026-09-30", "https://hook/x", dry_run=True))

    assert payload is not None
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_process_apod_echec_discord_ne_trace_pas():
    """Envoi refusé → pas d'event (l'APOD sera retesté au prochain cycle)."""
    import sentinelle.modules.apod.apod_service as svc

    apod = {
        "date": "2026-09-30",
        "title": "Arp 78",
        "media_type": "image",
        "url": "https://x/y.jpg",
        "hdurl": "https://x/y.jpg",
    }

    async def fake_fetch(date=None):
        return apod

    async def fake_send(payload, webhook_url):
        return False, None

    with (
        patch.object(svc, "fetch_apod", fake_fetch),
        patch(
            "sentinelle.modules.apod.translation_service.APODTranslationService"
            ".translate_and_summarize",
            return_value={"summary_fr": "Résumé FR."},
        ),
        patch.object(svc.db, "creer_event") as mock_creer,
        patch.object(svc, "send_payload", fake_send),
    ):
        assert asyncio.run(svc.process_apod("2026-09-30", "https://hook/x")) is None

    mock_creer.assert_not_called()


def test_run_apod_route_le_webhook_via_config(monkeypatch):
    """Incident 30/09 : le module lisait os.getenv('WEBHOOK_APOD'), qui
    contourne MODE_TEST → le webhook doit venir de config.get_webhook."""
    import sentinelle.modules.apod.main as apod_main

    async def fake_fetch(date=None):
        return {
            "date": "2026-09-30",
            "title": "Arp 78",
            "media_type": "image",
            "url": "https://x/y.jpg",
            "hdurl": "https://x/y.jpg",
        }

    captured = {}

    async def fake_process(date=None, webhook_url="", dry_run=False, ref_id=None, note=None):
        captured["webhook_url"] = webhook_url
        captured["note"] = note
        return {"title": "x"}

    def fake_get_webhook(categorie):
        captured["categorie"] = categorie
        return "https://hook.test/apod"

    monkeypatch.setattr(apod_main, "fetch_apod", fake_fetch)
    monkeypatch.setattr(apod_main, "process_apod", fake_process)
    monkeypatch.setattr(apod_main, "import_json_history", lambda: 0)
    monkeypatch.setattr(apod_main, "already_sent_db", lambda d: False)
    monkeypatch.setattr(
        apod_main, "note_retard", lambda rid, date_cible=None, dry_run=False: None
    )
    monkeypatch.setattr(apod_main.config, "get_webhook", fake_get_webhook)

    assert asyncio.run(apod_main.run_apod_module(dry_run=True)) is True
    assert captured == {
        "categorie": "apod",
        "webhook_url": "https://hook.test/apod",
        "note": None,          # fix 02/10 : la note voyage avec le payload
    }


# ────────────────────────────────────────────────────────────────
# Anti-doublon (BDD apod_history)
# ────────────────────────────────────────────────────────────────

@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    """BDD temporaire isolée pour les tests d'anti-doublon.

    On patche DB_PATH SANS reload : get_connection() lit database.DB_PATH
    dynamiquement à chaque appel, donc tout se fait dans la BDD de test.
    """
    import sentinelle.core.database as database

    test_db = tmp_path / "test_sentinelle.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)

    database.appliquer_migrations()

    from sentinelle.modules.apod import anti_doublon

    yield anti_doublon


def test_anti_doublon_bdd(fake_db):
    assert fake_db.already_sent_db("2025-05-06") is False
    fake_db.mark_as_sent_db("2025-05-06", "https://example.com/video")
    assert fake_db.already_sent_db("2025-05-06") is True
    assert fake_db.already_sent_db("2025-05-07") is False  # autre date


def test_anti_doublon_marquer_deux_fois(fake_db):
    """Idempotence : marquer 2× la même date ne duplique pas la ligne."""
    fake_db.mark_as_sent_db("2025-05-06")
    fake_db.mark_as_sent_db("2025-05-06")
    assert fake_db.already_sent_db("2025-05-06") is True


def test_anti_doublon_dates_invalides(fake_db):
    assert fake_db.already_sent_db("") is False
    assert fake_db.already_sent_db(None) is False
    fake_db.mark_as_sent_db("")  # no-op, ne plante pas


def test_import_json_history(fake_db, tmp_path):
    """La reprise de l'historique JSON hérité est idempotente."""
    history_file = tmp_path / "sent_history.json"
    history_file.write_text(
        '{"sent_dates": ["2026-09-27", "2026-09-28"]}', encoding="utf-8"
    )
    with patch.object(fake_db, "HISTORY_FILE", str(history_file)):
        imported = fake_db.import_json_history()
        assert imported == 2
        assert fake_db.already_sent_db("2026-09-27") is True
        # 2e import → 0 nouvelle date (idempotent)
        assert fake_db.import_json_history() == 0


# ────────────────────────────────────────────────────────────────
# MIGRATION NASA 02/10/2026 — l'APOD passe sur la source officielle
# WordPress (science.nasa.gov/wp-json/wp/v2/apod-basic). L'API
# historique api.nasa.gov/planetary/apod renvoie désormais les
# métadonnées de la PAGE WordPress (titre « NASA Science » + logo) ou
# des timeouts, et sera ARCHIVÉE le 01/12/2026.
# ────────────────────────────────────────────────────────────────

def _post_wp(date="2026-10-02", titre="The Complete Sharpless Catalog: 313 Nebulas",
             media="image", image="https://assets.science.nasa.gov/x/sharpless_catalog.png?w=4455",
             permalink="https://science.nasa.gov/image-article/apod-2026-october-2/"):
    return {
        "date": date,
        "title": titre,
        "media_type": media,
        "hdurl": image,
        "url": permalink,
        "permalink": permalink,
        "credit": '<a href="https://x.test">Bing Xin</a>',
        "copyright": '<a href="https://x.test">Bing Xin</a>',
        "explanation": (
            "<p>Explanation: What does it take to image hundreds of "
            "nebulae? <a href='https://nasa.test'>Today’s image</a> "
            "contains the entire Sharpless Catalog.</p>"
        ),
    }


def _reponse(json_value, status=200):
    r = MagicMock(status_code=status)
    r.raise_for_status.return_value = None
    r.json.return_value = json_value
    return r


@pytest.fixture(autouse=True)
def _cache_vide():
    """Chaque test repart sans cache WordPress (pas de fuite entre tests)."""
    import sentinelle.modules.apod.apod_service as svc

    svc.reset_cache()
    yield
    svc.reset_cache()


@pytest.fixture(autouse=True)
def _legacy_avant_archivage(monkeypatch):
    """P01 : les tests du repli se placent avant le 01/12/2026.

    Sans horloge figée, la suite deviendrait rouge toute seule le jour de
    l'archivage officiel de l'API legacy.
    """
    import sentinelle.modules.apod.apod_service as svc

    monkeypatch.setattr(
        svc,
        "_maintenant_utc",
        lambda: datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc),
    )
    svc.reset_etat_repli()
    yield
    svc.reset_etat_repli()


def test_source_wordpress_normalise_au_format_legacy():
    """Le post WordPress devient un payload APOD STRICTEMENT équivalent à
    celui de l'ancienne API : url = image directe, explanation en texte
    brut sans le préfixe « Explanation : » de WordPress."""
    import sentinelle.modules.apod.apod_service as svc

    data = svc._normaliser_wp(_post_wp())
    assert data["date"] == "2026-10-02"
    assert data["title"] == "The Complete Sharpless Catalog: 313 Nebulas"
    assert data["media_type"] == "image"
    # url = l'IMAGE (pas la page article) : embed, archivage, anti-doublon
    assert data["url"].startswith("https://assets.science.nasa.gov/")
    assert data["permalink"].startswith("https://science.nasa.gov/image-article/")
    # HTML retiré, entités décodées, préfixe « Explanation : » retiré
    assert "<" not in data["explanation"] and "</p>" not in data["explanation"]
    assert not data["explanation"].lower().startswith("explanation")
    assert "Sharpless Catalog" in data["explanation"]
    assert data["copyright"] == "Bing Xin"
    assert payload_degrade(data) is False


def test_fetch_apod_prive_la_source_wordpress_pas_legacy(monkeypatch):
    """Priorité à la source officielle : une seule requête, aucune clé NASA,
    et le legacy n'est même pas appelé quand WordPress répond."""
    monkeypatch.delenv("NASA_API_KEY", raising=False)
    with patch.object(
        apod_svc.requests, "get", return_value=_reponse([_post_wp()])
    ) as mock_get:
        data = asyncio.run(fetch_apod("2026-10-02"))

    assert data["title"] == "The Complete Sharpless Catalog: 313 Nebulas"
    assert mock_get.call_count == 1
    assert mock_get.call_args.args[0].startswith("https://science.nasa.gov/wp-json/")
    # aucune clé NASA dans la requête (l'URL WordPress n'en accepte pas)
    assert "api_key" not in mock_get.call_args.kwargs.get("params", {})


def test_fetch_apod_sans_date_prend_le_plus_recent():
    with patch.object(
        apod_svc.requests, "get",
        return_value=_reponse([_post_wp(), _post_wp(date="2026-10-01", titre="Harvest Moon")]),
    ):
        data = asyncio.run(fetch_apod())
    assert data["date"] == "2026-10-02"


def test_fetch_apod_repli_legacy_si_wordpress_muette(monkeypatch):
    """WordPress down → l'API historique est toujours interrogée (filet
    jusqu'au 01/12/2026), et son résultat est renvoyé tel quel."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    legacy = {
        "date": "2026-10-02", "title": "Legacy OK", "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2610/legacy.jpg",
    }
    with patch.object(
        apod_svc.requests, "get", side_effect=[_reponse(None, status=503),
                                               _reponse(legacy)]
    ) as mock_get:
        data = asyncio.run(fetch_apod("2026-10-02"))
    assert data["title"] == "Legacy OK"
    assert mock_get.call_count == 2
    assert "api.nasa.gov" in mock_get.call_args_list[1].args[0]


def test_fetch_apod_repli_legacy_si_date_hors_fenetre_wordpress(monkeypatch):
    """Date absente des 25 derniers posts WordPress (rattrapage d'un vieux
    jour) → le legacy reste seul juge, sans erreur parasite."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    legacy = {"date": "2019-05-05", "title": "Ancien APOD", "media_type": "image",
              "url": "https://apod.nasa.gov/apod/image/1905/ancien.jpg"}
    with patch.object(
        apod_svc.requests, "get", side_effect=[_reponse([_post_wp()]), _reponse(legacy)]
    ):
        data = asyncio.run(fetch_apod("2019-05-05"))
    assert data["title"] == "Ancien APOD"


def test_cache_wordpress_sert_trois_dates_une_requete():
    """Le rattrapage livre 3 dates d'affilée : UNE seule requête HTTP
    (sinon on martèle WordPress 3 fois par cycle)."""
    posts = [_post_wp(date="2026-10-02"), _post_wp(date="2026-10-01", titre="Harvest Moon"),
             _post_wp(date="2026-09-30", titre="Arp 78")]
    with patch.object(apod_svc.requests, "get", return_value=_reponse(posts)) as mock_get:
        for d in ("2026-10-02", "2026-10-01", "2026-09-30"):
            assert asyncio.run(fetch_apod(d))["date"] == d
    assert mock_get.call_count == 1


def test_video_wordpress_sans_youtube_rend_un_embed_image():
    """La source WordPress n'a plus d'URL YouTube, seulement un STILL :
    embed IMAGE + lien de la vidéo dans la description (jamais une URL de
    page web dans le champ image)."""
    video = _post_wp(date="2026-09-13", titre="Comet NEOWISE Rising",
                     media="video", image="https://assets.science.nasa.gov/x/still.png",
                     permalink="https://science.nasa.gov/image-article/apod-2026-september-13/")
    payload = build_apod_payload(video, "Résumé en français.")

    assert payload["image"]["url"].endswith("still.png")
    assert "thumbnail" not in payload
    assert "[▶ Voir la vidéo]" in payload["description"]
    assert "image-article" in payload["description"]
    # le permalink remplace l'ancien apYYMMDD.html (mort depuis la migration)
    assert "apod.nasa.gov/apod/ap260913.html" not in payload["description"]


def test_payload_wordpress_degrade_toujours_refuse(monkeypatch):
    """Le garde-fou de 30/09 reste armé sur la nouvelle source : si
    WordPress régresse vers la page générique, on refuse ({})."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    with patch.object(
        apod_svc.requests, "get",
        return_value=_reponse([_post_wp(titre="NASA Science",
                                        image="https://science.nasa.gov/nasa-logo@2x.png")]),
    ):
        assert asyncio.run(fetch_apod("2026-10-02")) == {}
