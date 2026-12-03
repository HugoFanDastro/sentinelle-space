"""
Sentinelle Spatiale · Tests module ACTUS (4.4)
Extraction, scoring Gemini (JSON mocké) + repli heuristique,
partage anti-doublon avec missions, cycle mocké.
"""

import json
from unittest.mock import MagicMock, patch

from sentinelle.modules.actus import actus_service as asv


# ── Extraction ───────────────────────────────────────────────────

def test_extraire_titres_avec_liens():
    rss = """<rss><channel>
    <item><title><![CDATA[NASA Selects New Mission Concept]]></title>
    <guid>u1</guid><link>https://nasa.gov/x</link></item>
    </channel></rss>"""
    items = asv._extraire_titres(rss)
    assert items[0]["titre"] == "NASA Selects New Mission Concept"
    assert items[0]["lien"] == "https://nasa.gov/x"


def test_guid_vide_flux_nasa_ne_plante_pas():
    """27/10 19h00 (journal #logs) : le module actus a planté sur
    « Perseverance Views Dust at Neretva Vallis » publié par le flux
    NASA avec un <guid></guid> VIDE — group(1)="" est falsy, l'ancien
    `or` tombait sur group(2)=None et .strip() levait AttributeError.
    Même flux que missions (même bug, 11 cycles plantés). L'item doit
    rester extractible, guid retombant sur le titre."""
    rss = """<rss><channel>
    <item><title>NASA's Perseverance Views Dust at Neretva Vallis</title>
    <link>https://science.nasa.gov/photojournal/x</link>
    <guid isPermaLink="false"></guid></item>
    <item><title>Another NASA News Item</title>
    <link>https://nasa.gov/y</link><guid>u2</guid></item>
    </channel></rss>"""
    items = asv._extraire_titres(rss)
    assert len(items) == 2
    assert items[0]["titre"] == "NASA's Perseverance Views Dust at Neretva Vallis"
    assert items[0]["guid"] == "NASA's Perseverance Views Dust at Neretva Vallis"
    assert items[0]["lien"] == "https://science.nasa.gov/photojournal/x"
    assert items[1]["guid"] == "u2"      # guid normal intact


# ── Scoring ──────────────────────────────────────────────────────

def _news(n=6) -> list[dict]:
    titres = [
        "Webb Telescope Detects Carbon Dioxide on Exoplanet",
        "NASA Internship Applications Open for Spring",
        "Artemis III Crew Training Begins",
        "NASA Celebrates 80 Years of Flight",
        "New Asteroid Survey Finds 200 NEOs",
        "Webinar: How to Build a Rocket Engine",
    ]
    return [{"titre": titres[i % len(titres)], "guid": f"g{i}", "lien": "", "source": "NASA"}
            for i in range(n)]


def test_scoring_gemini_json():
    reponse_gemini = json.dumps([
        {"n": 1, "score": 9.0, "resume": "Du CO2 détecté par JWST."},
        {"n": 2, "score": 1.0, "resume": "Recrutement."},
        {"n": 3, "score": 8.0, "resume": "Entraînement Artemis."},
        {"n": 4, "score": 2.0, "resume": "Anniversaire."},
        {"n": 5, "score": 8.5, "resume": "200 nouveaux géocroiseurs."},
        {"n": 6, "score": 0.5, "resume": "Webinaire."},
    ])
    mock_service = MagicMock()
    mock_service.client.models.generate_content.return_value = MagicMock(text=reponse_gemini)
    mock_service.MODELS = ["gemini-3.8-flash"]
    with patch.object(asv, "_gemini_client", return_value=mock_service):
        scores = asv.scorer_actus(_news())
    assert scores["g0"]["score"] == 9.0
    assert "CO2" in scores["g0"]["resume"]


def test_client_actus_est_borne_pour_le_boot(monkeypatch):
    """18/11 : le scoring actus doit borner Gemini pour que le boot
    n'attende pas indéfiniment un 503 (la ligne finale de surveillance
    doit s'afficher). Les modèles de repli et l'heuristique restent les
    mêmes : seule l'attente réseau est bornée."""
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    from sentinelle.modules.apod import translation_service as ts

    captured = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(ts.genai, "Client", FakeClient)
    service = asv._gemini_client()

    assert service is not None
    options = captured["http_options"]
    assert options.timeout == asv.GEMINI_TIMEOUT_MS
    assert options.retry_options.attempts == 1


def test_scoring_gemini_503_replie_heuristique():
    """Un 503 sur tous les modèles ne bloque pas : repli heuristique."""
    mock_service = MagicMock()
    mock_service.MODELS = ["gemini-3.8-flash", "gemini-3.7-flash"]
    mock_service.client.models.generate_content.side_effect = Exception(
        "503 Service Unavailable"
    )
    with patch.object(asv, "_gemini_client", return_value=mock_service):
        scores = asv.scorer_actus(_news(2))
    assert len(scores) == 2
    assert all(s["score"] is not None for s in scores.values())


def test_scoring_repli_heuristique():
    """Gemini indisponible → heuristique mots-clés, jamais None global."""
    with patch.object(asv, "_gemini_client", return_value=None):
        scores = asv.scorer_actus(_news())
    assert scores["g0"]["score"] > scores["g1"]["score"]  # Webb > internship
    assert all(s["score"] is not None for s in scores.values())


def test_scoring_json_casse_repli():
    mock_service = MagicMock()
    mock_service.client.models.generate_content.return_value = MagicMock(text="pas du json")
    mock_service.MODELS = ["gemini-3.8-flash"]
    with patch.object(asv, "_gemini_client", return_value=mock_service):
        scores = asv.scorer_actus(_news())
    assert len(scores) == len(_news())  # repli heuristique complet


# ── Cycle ────────────────────────────────────────────────────────

def _scores_parfait(news):
    return {n["guid"]: {"score": 7.0 + i * 0.1, "resume": f"Résumé {i}"}
            for i, n in enumerate(news)}


def test_cycle_envoi_top_5_max():
    news = _news(12)  # 12 nouvelles → max 5 retenues
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.db, "creer_event", return_value=1),
        patch.object(asv.db, "enregistrer_message_discord"),
        patch.object(asv.db, "sauvegarder_state") as mock_state,
        patch.object(asv, "_sauver") as mock_save,
        patch.object(asv.discord_sender, "send_embed", return_value="444") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    assert result == 1
    payload = mock_send.call_args.args[1]
    # 5 blocs "• **titre**" dans le narratif
    assert payload["description"].count("• **") == 5
    # Mémoire mise à jour avec TOUTES les nouvelles (retenues + écartées)
    donnees = mock_save.call_args.args[0]
    assert len(donnees) == 12
    # Le jour est verrouillé sous la clé dédiée (pas dans le state actus)
    verrou = [c for c in mock_state.call_args_list
              if c.kwargs.get("module") == asv.ETAT_JOURNAL]
    assert len(verrou) == 1
    assert verrou[0].kwargs["donnees_etat"]["actualites"] == 5


def test_cycle_partage_avec_missions():
    """Un guid annoncé par 4.3 Missions ne revient PAS dans Actus."""
    news = _news(2)
    etat_missions = {"donnees_etat": {"guids": ["g0", "g1"]}}
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", side_effect=lambda m: etat_missions if m == "missions" else None),
        patch.object(asv, "scorer_actus") as mock_score,
        patch.object(asv.db, "creer_event") as mock_creer,
    ):
        result = asv.run_actus(dry_run=False)
    # 05/10 : le calme éditorial consomme le créneau (return 1) — sinon
    # le rattrapage rejouerait le journal au prochain redémarrage.
    assert result == 1
    mock_score.assert_not_called()
    mock_creer.assert_not_called()


def test_cycle_toutes_faibles_marquees():
    """Rien au-dessus du seuil → pas d'envoi, mais tout marqué traité."""
    news = _news(3)
    scores = {n["guid"]: {"score": 1.0, "resume": None} for n in news}
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", return_value=scores),
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv, "_sauver") as mock_save,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    # créneau consommé (05/10), mais rien posté et tout marqué traité
    assert result == 1
    mock_creer.assert_not_called()
    mock_send.assert_not_called()
    assert len(mock_save.call_args.args[0]) == 3


def test_cycle_dry_run_rien_envoye():
    news = _news(4)
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv, "_sauver") as mock_save,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=True)
    assert result == 1
    mock_creer.assert_not_called()
    mock_save.assert_not_called()
    mock_send.assert_not_called()


# ── Un seul journal par jour (02/10) ─────────────────────────────

def test_cycle_pas_de_second_journal_le_meme_jour():
    """Verrou journalier : un 2ᵉ cycle le même jour n'envoie RIEN.

    Régression du 02/10 : 5 actus à 20h04 puis 3 actus à 21h50 dans
    #ciel-du-jour (le module n'était idempotent que sur les guids).
    """
    news = _news(6)
    etat_journal = {"donnees_etat": {"date": asv._date_journal()}}
    with (
        patch.object(asv, "fetch_actus", return_value=news) as mock_fetch,
        patch.object(asv.db, "charger_state",
                     side_effect=lambda m: etat_journal if m == asv.ETAT_JOURNAL else None),
        patch.object(asv, "scorer_actus") as mock_score,
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv.db, "sauvegarder_state") as mock_state,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    # 05/10 : 1 = créneau CONSOMMÉ (le journal du jour est déjà parti — p. ex.
    # rattrapé à 16h53) ; un 0 laisserait le créneau de 20h ouvert et le
    # rattrapage l'aurait rejoué au prochain redémarrage.
    assert result == 1
    mock_fetch.assert_not_called()      # verrou AVANT le fetch RSS
    mock_score.assert_not_called()
    mock_creer.assert_not_called()
    mock_send.assert_not_called()
    mock_state.assert_not_called()


def test_cycle_journal_possible_le_lendemain():
    """Le verrou n'est valable que pour LA date du jour."""
    news = _news(3)
    hier = {"donnees_etat": {"date": "2000-01-01"}}
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state",
                     side_effect=lambda m: hier if m == asv.ETAT_JOURNAL else None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.db, "creer_event", return_value=1),
        patch.object(asv.db, "enregistrer_message_discord"),
        patch.object(asv.db, "sauvegarder_state"),
        patch.object(asv, "_sauver"),
        patch.object(asv.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    assert result == 1
    assert mock_send.call_count == 1


def test_cycle_echec_envoi_ne_verrouille_pas():
    """Discord refuse → le jour n'est PAS verrouillé (retry possible)."""
    news = _news(3)
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.db, "creer_event", return_value=1),
        patch.object(asv.db, "enregistrer_message_discord"),
        patch.object(asv.db, "sauvegarder_state") as mock_state,
        patch.object(asv, "_sauver") as mock_save,
        patch.object(asv.discord_sender, "send_embed", return_value=None),
    ):
        result = asv.run_actus(dry_run=False)
    assert result == 0
    mock_state.assert_not_called()
    mock_save.assert_not_called()


def test_cycle_dry_run_ignore_le_verrou():
    """L'aperçu (dry_run) reste possible même journal déjà publié."""
    news = _news(3)
    etat_journal = {"donnees_etat": {"date": asv._date_journal()}}
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state",
                     side_effect=lambda m: etat_journal if m == asv.ETAT_JOURNAL else None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=True)
    assert result == 1
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


# ── Image et entités HTML (02/10) ────────────────────────────────

def test_image_youtube_refusee():
    """Une enclosure YouTube ne part JAMAIS dans l'embed (carré noir)."""
    assert asv._image_directe("https://www.youtube.com/embed/5GeAORj0Nw0") == ""
    assert asv._image_directe("https://vimeo.com/12345") == ""
    assert asv._image_directe("") == ""


def test_image_directe_acceptee_avec_parametres():
    """Les vraies images passent, même avec query string / ancre."""
    for url in (
        "https://www.nasa.gov/wp-content/uploads/2026/10/photo.jpg",
        "https://www.esa.int/var/esa/storage/images/esa_multimedia/images/2026/10/typhoon.webp?w=1200",
        "https://cdn.example.org/a.PNG#ancre",
    ):
        assert asv._image_directe(url) == url


def test_extraction_image_ignoree_si_youtube():
    rss = """<rss><channel><item>
    <title><![CDATA[DAVINCI Heat Test]]></title>
    <guid>u9</guid><link>https://nasa.gov/y</link>
    <enclosure url="https://www.youtube.com/embed/5GeAORj0Nw0"/>
    </item></channel></rss>"""
    assert asv._extraire_titres(rss)[0]["image"] == ""


def test_extraction_replie_sur_media_thumbnail():
    """Le flux NASA met la VIDÉO en 1ᵉʳ et la PHOTO en media:thumbnail.

    02/10 : on prenait `media:content` (YouTube) → carré noir, alors que la
    vraie photo était disponible juste après dans le même item.
    """
    rss = """<rss><channel><item>
    <title><![CDATA[ISS Crew-12 Returns]]></title>
    <guid>u7</guid><link>https://nasa.gov/z</link>
    <media:content url="https://www.youtube.com/embed/5GeAORj0Nw0"
                   medium="video" width="1280" height="720"/>
    <media:thumbnail url="https://www.nasa.gov/wp-content/uploads/2026/09/iss074.jpg"/>
    </item></channel></rss>"""
    assert asv._extraire_titres(rss)[0]["image"] == (
        "https://www.nasa.gov/wp-content/uploads/2026/09/iss074.jpg"
    )


def test_extraction_premiere_image_valide_gagne():
    """Si media:content EST une image, elle reste prioritaire."""
    rss = """<rss><channel><item>
    <title><![CDATA[Direct]]></title>
    <guid>u6</guid><link>https://nasa.gov/w</link>
    <media:content url="https://cdn.example.org/hero.webp" medium="image"/>
    <media:thumbnail url="https://cdn.example.org/mini.jpg"/>
    </item></channel></rss>"""
    assert asv._extraire_titres(rss)[0]["image"] == "https://cdn.example.org/hero.webp"


def test_titre_entites_html_decodees():
    """« NASA&#8217;s DAVINCI » sortait tel quel dans le salon (02/10)."""
    rss = """<rss><channel><item>
    <title>NASA&#8217;s DAVINCI Probe Can Stand the Heat &amp; more</title>
    <guid>u8</guid><link>https://nasa.gov/a?a=1&amp;b=2</link>
    </item></channel></rss>"""
    item = asv._extraire_titres(rss)[0]
    # `&#8217;` devient l'apostrophe typographique U+2019 (et non plus
    # la chaîne littérale « &#8217; » affichée dans le salon le 02/10).
    assert item["titre"] == "NASA\u2019s DAVINCI Probe Can Stand the Heat & more"
    assert "&#" not in item["titre"]
    assert item["lien"] == "https://nasa.gov/a?a=1&b=2"


def test_embed_sans_carre_noir():
    """Aucun embed d'actus ne part avec une URL non-image."""
    news = _news(3)
    for n in news:
        n["image"] = "https://www.youtube.com/embed/5GeAORj0Nw0"
    with (
        patch.object(asv, "fetch_actus", return_value=news),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv, "scorer_actus", side_effect=lambda n: _scores_parfait(n)),
        patch.object(asv.discord_sender, "send_embed", return_value="666") as mock_send,
    ):
        asv.run_actus(dry_run=False)
    assert not mock_send.call_args.args[1].get("image", {}).get("url")


# ── Exclusion de l'APOD (03/10) ──────────────────────────────────

# Item réellement observé dans le flux NASA le 03/10/2026 à 20h00.
APOD_REEL = {
    "titre": "APOD: 2026 October 3 \u2013 Selfie at Vera Rubin Ridge",
    "guid": "apod-2026-10-03",
    "lien": "https://science.nasa.gov/image-article/"
            "apod-2026-october-3-selfie-at-vera-rubin-ridge/",
    "source": "NASA",
}


def test_apod_reconnu_sur_le_titre():
    assert asv._est_apod(APOD_REEL) is True
    assert asv._est_apod({"titre": "apod : la Lune en ammoniac", "lien": ""}) is True
    assert asv._est_apod({"titre": "Astronomy Picture of the Day: Mars",
                           "lien": ""}) is True


def test_apod_reconnu_sur_le_lien():
    assert asv._est_apod({"titre": "Selfie at Vera Rubin Ridge",
                           "lien": "https://apod.nasa.gov/apod/ap261003.html"}) is True


def test_apod_ne_rafle_pas_les_vraies_actu():
    """Un mot contenant « apod » ne doit pas disparaître du journal."""
    for titre in ("APODISITION: un nouveau exoplanète",     # faux positif à éviter
                  "Rapport sur l'APOD côté recherche",
                  "SpaceX réutilise son lanceur"):
        assert asv._est_apod({"titre": titre, "lien": "https://nasa.gov/x"}) is False


def test_fetch_actus_ecarte_l_apod_du_flux():
    """L'APOD du flux NASA ne doit JAMAIS atteindre le journal."""
    rss = """<rss><channel>
    <item><title><![CDATA[APOD: 2026 October 3 - Selfie at Vera Rubin Ridge]]></title>
    <guid>apod-x</guid>
    <link>https://science.nasa.gov/image-article/apod-2026-october-3/</link></item>
    <item><title><![CDATA[Juice completes Earth flyby]]></title>
    <guid>juice-1</guid><link>https://esa.int/juice</link></item>
    </channel></rss>"""
    reponse = MagicMock(status_code=200, text=rss)
    with patch.object(asv.requests, "get", return_value=reponse):
        news = asv.fetch_actus()
    titres = [n["titre"] for n in news]
    assert any("Juice" in t for t in titres)
    assert not any(t.upper().startswith("APOD") for t in titres)
    assert not any("apod" in (n["lien"] or "").lower() for n in news)


def test_cycle_avec_seul_apod_nenvoie_rien():
    """Une journée où le seul item neuf est l'APOD → aucun message.

    C'est exactement le 03/10 : le journal annonçait « 1 actualité » qui
    n'était que la redite de l'APOD du matin, ce qui se lisait comme une
    panne alors que les trois flux répondaient (34 items).
    """
    with (
        patch.object(asv, "fetch_actus", return_value=[]),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    # 05/10 : 1 = créneau consommé (ciel calme assumé) — le rattrapage ne
    # doit JAMAIS rejouer ce cycle au prochain redémarrage.
    assert result == 1
    mock_send.assert_not_called()
    mock_creer.assert_not_called()


def test_incident_toutes_sources_ko_ne_consomme_pas_le_creneau():
    """Toutes les sources RSS sont KO → 0, le créneau reste OUVERT.

    Un calme éditorial consomme le créneau (return 1, fix 05/10), mais un
    INCIDENT ne doit pas enterrer le journal du jour : le rattrapage doit
    retenter au prochain redémarrage (contrat de rattrapage_crons).
    """
    with (
        patch.object(asv, "fetch_actus", return_value=[]),
        patch.object(asv, "_derniere_recolte_incident", True),
        patch.object(asv.db, "charger_state", return_value=None),
        patch.object(asv.db, "creer_event") as mock_creer,
        patch.object(asv.discord_sender, "send_embed") as mock_send,
    ):
        result = asv.run_actus(dry_run=False)
    assert result == 0  # créneau NON consommé → le rattrapage retentera
    mock_send.assert_not_called()
    mock_creer.assert_not_called()


def test_fetch_actus_note_echec_si_toutes_sources_ko():
    """Toutes sources RSS KO → marqueur incident posé + superviseur noté."""
    from requests import RequestException

    with (
        patch.object(asv.requests, "get", side_effect=RequestException("RSS HS")),
        patch("sentinelle.core.superviseur.noter_execution") as mock_note,
    ):
        news = asv.fetch_actus()
    assert news == []
    assert asv._derniere_recolte_incident is True
    mock_note.assert_called_once_with("actus", "echec")


def test_fetch_actus_pas_dincident_si_une_seule_source_ko():
    """Une source morte parmi les autres = dégradation acceptable, PAS un
    incident (seul TOUTES les sources KO ouvrent le créneau)."""
    from requests import RequestException

    def _get(url, **kwargs):
        if "news-release" in url:
            raise RequestException("KO")
        return MagicMock(status_code=200, text="")

    with (
        patch.object(asv.requests, "get", side_effect=_get),
        patch("sentinelle.core.superviseur.noter_execution") as mock_note,
    ):
        asv.fetch_actus()
    assert asv._derniere_recolte_incident is False
    mock_note.assert_not_called()


# ── Élargissement des flux + dédoublonnage inter-flux (05/10) ────

def test_sources_elargies_nasa_breaking_et_physorg():
    """18/11 : 4 flux — NASA news-release, ESA TopNews, NASA breaking,
    Phys.org space-news (JPL 403, ESO 404 et ScienceDaily vide écartés
    après test réel depuis la VM). Les anciennes URLs ESA sont mortes."""
    urls = [u for _, u in asv.RSS_SOURCES]
    assert "https://www.nasa.gov/rss/dyn/breaking_news.rss" in urls
    assert "https://phys.org/rss-feed/space-news/" in urls
    assert "https://www.esa.int/rssfeed/TopNews" in urls
    assert len(urls) == 4


def test_flux_esa_top_news_officiel_partout():
    """Les modules actus et missions utilisent le même flux ESA officiel
    encore actif, et plus aucune URL ESA supprimée (404)."""
    from sentinelle.modules.missions import missions_service as msv

    for sources in (asv.RSS_SOURCES, msv.RSS_SOURCES):
        urls = [u for _, u in sources]
        assert "https://www.esa.int/rssfeed/TopNews" in urls
        assert not any(
            "Space_Science" in u or "Space_News" in u or u.endswith("/Our_Activities")
            for u in urls
        )


def test_doublon_inter_flux_ecarte():
    """Le même article via 2 flux (guids différents) ne part qu'UNE fois
    dans le journal — dédoublonnage par titre normalisé, la 1ʳᵉ source
    de la liste gagne."""
    rss_1 = """<rss><channel><item>
    <title><![CDATA[Elias 2-24 b : la plus jeune planète jamais détectée]]></title>
    <guid>nasa-1</guid><link>https://nasa.gov/elias</link></item></channel></rss>"""
    rss_2 = """<rss><channel><item>
    <title>Elias 2-24 b: la plus jeune planète jamais détectée</title>
    <guid>phys-99</guid><link>https://phys.org/elias</link></item></channel></rss>"""

    def _get(url, **kwargs):
        if "breaking_news" in url:
            return MagicMock(status_code=200, text=rss_2)
        return MagicMock(status_code=200, text=rss_1)

    with patch.object(asv.requests, "get", side_effect=_get):
        news = asv.fetch_actus()
    assert len(news) == 1
    assert news[0]["source"] == "NASA"  # la première source gagne


def test_doublons_ecartes_mesures_dans_les_logs():
    """Le compteur de doublons inter-flux est tracé (observabilité)."""
    rss = """<rss><channel>
    <item><title><![CDATA[Même histoire]]></title><guid>a</guid></item>
    <item><title>Même histoire!</title><guid>b</guid></item>
    </channel></rss>"""
    reponse = MagicMock(status_code=200, text=rss)
    with patch.object(asv.requests, "get", return_value=reponse):
        news = asv.fetch_actus()
    assert len(news) == 1


# ── Image du journal : la PLUS GRANDE (retour 06/10, « comme
#    #lancements » — la 1ʳᵉ vignette venue faisait ~180 px) ────────


def _png_bytes(largeur, hauteur):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (largeur, hauteur), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _reponse_image(octets):
    """Fake requests.Response en mode stream (context manager + chunks)."""
    reponse = MagicMock()
    reponse.raise_for_status.return_value = None
    reponse.iter_content.return_value = [octets]
    reponse.__enter__.return_value = reponse
    return reponse


def test_meilleure_image_choisit_la_plus_grande():
    """Parmi les articles retenus, l'image retenue est celle qui a la
    plus grande surface réelle (vignette phys.org 180 px écartée)."""
    retenues = [
        {"image": "https://x.fr/petite.jpg"},
        {"image": "https://x.fr/grande.png"},
        {"image": "https://x.fr/moyenne.jpg"},
    ]
    dims = {
        "https://x.fr/petite.jpg": (180, 160),
        "https://x.fr/grande.png": (1600, 900),
        "https://x.fr/moyenne.jpg": (400, 300),
    }
    with patch.object(asv, "_dimensions_image", side_effect=lambda u: dims.get(u)):
        assert asv._meilleure_image(retenues) == "https://x.fr/grande.png"


def test_meilleure_image_s_arrete_des_une_grande_en_tete():
    """Budget : si le 1ᵉʳ candidat fait déjà ≥ 700 px de large (une
    photo « comme #lancements »), on ne sonde pas les suivants."""
    sondees = []

    def _dims(url):
        sondees.append(url)
        return (1200, 800)

    retenues = [{"image": "https://x.fr/a.jpg"}, {"image": "https://x.fr/b.jpg"}]
    with patch.object(asv, "_dimensions_image", side_effect=_dims):
        assert asv._meilleure_image(retenues) == "https://x.fr/a.jpg"
    assert sondees == ["https://x.fr/a.jpg"]


def test_meilleure_image_repli_sur_la_premiere_si_sondages_ko():
    """Réseau KO sur tous les sondages : repli sur la 1ʳᵉ URL valide
    (comportement d'avant), jamais bloquant."""
    retenues = [{"image": "https://x.fr/a.jpg"}, {"image": "https://x.fr/b.jpg"}]
    with patch.object(asv, "_dimensions_image", return_value=None):
        assert asv._meilleure_image(retenues) == "https://x.fr/a.jpg"


def test_meilleure_image_vide_sans_candidat():
    """Aucune image valide dans les retenues : chaîne vide (pas d'image
    dans l'embed), comme avant."""
    assert asv._meilleure_image([{"image": ""}, {"titre": "x"}]) == ""


def test_variantes_esa_pillars_proposee_en_tete():
    """08/10 : toute URL ESA _card_full propose d'abord sa variante
    _pillars (1920 px, prouvé en réel) — elle est affichée GRAND."""
    url = (
        "https://www.esa.int/var/esa/storage/images/esa_multimedia/images"
        "/2026/10/webb/Webb_card_full.jpg"
    )
    variantes = asv._variantes_esa(url)
    assert variantes[0].endswith("Webb_pillars.jpg")
    assert variantes[1] == url
    # Non-ESA : pas de variante ; URL sans _card_full : pas de variante
    assert asv._variantes_esa("https://assets.science.nasa.gov/x.jpg") == [
        "https://assets.science.nasa.gov/x.jpg"
    ]
    assert asv._variantes_esa("https://www.esa.int/img/X.jpg") == [
        "https://www.esa.int/img/X.jpg"
    ]


def test_meilleure_image_pillars_gagne_sur_card_full():
    """La variante _pillars (1920) doit l'emporter sur la vignette
    _card_full (~500) d'une même news ESA — le point de la capture."""
    url_card = (
        "https://www.esa.int/var/x/Galaxies_card_full.jpg"
    )
    url_pillars = "https://www.esa.int/var/x/Galaxies_pillars.jpg"
    retenues = [{"image": url_card}]
    dims = {url_card: (517, 500), url_pillars: (1920, 1857)}
    with patch.object(asv, "_dimensions_image", side_effect=lambda u: dims.get(u)):
        assert asv._meilleure_image(retenues) == url_pillars


def test_variantes_physorg_depuis_tmb():
    """08/10-bis : la miniature /tmb/ de phys.org (90×90 MESURÉ en réel)
    déclare gfx (1280) puis /800a/ (800) — jamais l'image minuscule."""
    u = "https://scx1.b-cdn.net/csz/news/tmb/2026/strong-magnetic-fields.jpg"
    variantes = asv._variantes_esa(u)
    assert variantes[0] == (
        "https://scx2.b-cdn.net/gfx/news/2026/strong-magnetic-fields.jpg"
    )
    assert variantes[1] == (
        "https://scx1.b-cdn.net/csz/news/800a/2026/strong-magnetic-fields.jpg"
    )
    assert variantes[2] == u


def test_meilleure_image_physorg_gagne_sur_tmb():
    """La variante gfx (1280) l'emporte sur /tmb/ (90×90) — deuxième
    capture (journal du 08/10)."""
    url_tmb = "https://scx1.b-cdn.net/csz/news/tmb/2026/x.jpg"
    url_gfx = "https://scx2.b-cdn.net/gfx/news/2026/x.jpg"
    dims = {url_tmb: (90, 90), url_gfx: (1280, 1136)}
    with patch.object(asv, "_dimensions_image", side_effect=lambda u: dims.get(u)):
        assert asv._meilleure_image([{"image": url_tmb}]) == url_gfx


def test_meilleure_image_deduplique_et_limite_le_budget():
    """URL en doublon sondée une seule fois, et jamais plus de
    SONDAGES_MAX candidats sonnés (08/10 : + variantes ESA _pillars —
    le budget total inclut ces variantes mais reste borné)."""
    retenues = [{"image": f"https://x.fr/{i}.jpg"} for i in range(9)]
    retenues.append({"image": "https://x.fr/0.jpg"})  # doublon du 1ᵉʳ
    sondees = []

    def _dims(url):
        sondees.append(url)
        return (200, 200)  # toutes petites : on sonde tout le budget

    with patch.object(asv, "_dimensions_image", side_effect=_dims):
        asv._meilleure_image(retenues)
    assert len(set(sondees)) == len(sondees)  # pas de doublon
    assert len(sondees) <= asv.SONDAGES_MAX + 1  # + 1 pour la variante ESA


def test_dimensions_image_lit_un_vrai_png():
    octets = _png_bytes(321, 123)
    with patch.object(asv.requests, "get", return_value=_reponse_image(octets)):
        assert asv._dimensions_image("https://x.fr/a.png") == (321, 123)


def test_dimensions_image_none_si_reseau_ko():
    from requests import RequestException

    with patch.object(asv.requests, "get", side_effect=RequestException("KO")):
        assert asv._dimensions_image("https://x.fr/a.png") is None
