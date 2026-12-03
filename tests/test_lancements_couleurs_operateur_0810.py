"""
Sentinelle Spatiale · Retour utilisateur 08/10 — deux soucis

1. Report sur un tir JAMAIS annoncé (aucun palier parti dans #lancements)
   → ne plus polluer le salon : information dans #logs seulement.
2. Liserai de couleur par OPÉRATEUR dans #lancements (SpaceX noir, ESA
   bleu foncé, Roscosmos violet, NASA bleu clair, Blue Origin orange,
   agences asiatiques marron) — avec les overrides prioritaires :
   T-15min ROUGE, succès VERT, échec ROUGE, report JAUNE.
"""

from datetime import datetime, timedelta, timezone

import pytest

from sentinelle.modules.lancements.launch_service import (
    JAUNE_REPORT,
    ROUGE_ECHEC,
    VERT_SUCCES,
    _notifier_reports_silencieux,
    _sous_categorie_operateur,
    construire_embed,
    construire_embed_resultat,
    normaliser,
)


def _ll2_launch(provider: str = "SpaceX", **overrides):
    """Entrée LL2 minimale (même structure que tests/test_lancements.py)."""
    net = (datetime.now(timezone.utc) + timedelta(days=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    base = {
        "id": "ll2-couleurs-1",
        "name": "Falcon 9 | DAVINCI",
        "net": net,
        "window_start": net,
        "window_end": net,
        "net_precision": {"abbrev": "MIN", "name": "Minute"},
        "probability": 85,
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": provider},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {
            "name": "DAVINCI",
            "description": "Sonde atmosphérique vers Vénus.",
            "type": "Planetary Science",
            "orbit": {"name": "Heliocentric Orbit"},
        },
        "pad": {"name": "LC-39A", "location": {"name": "Cape Canaveral, FL, USA"}},
    }
    base.update(overrides)
    return base


# ══ 1. Classement opérateur → sous-catégorie couleur ══════════════

@pytest.mark.parametrize("provider, attendu", [
    ("SpaceX", "spacex"),
    ("European Space Agency", "esa"),
    ("Roscosmos", "roscosmos"),
    ("NASA", "nasa"),
    ("Blue Origin", "blue_origin"),
    ("China Aerospace Science and Technology Corporation", "asie"),
    ("Japan Aerospace Exploration Agency", "asie"),
    ("Indian Space Research Organization", "asie"),
    ("Korea Aerospace Research Institute", "asie"),
    ("Arianespace", "ariane"),
    ("Rocket Lab", "autre"),
    ("", "autre"),
    (None, "autre"),
])
def test_classement_operateur(provider, attendu):
    assert _sous_categorie_operateur(provider) == attendu


def test_normaliser_propage_la_sous_categorie():
    assert normaliser(_ll2_launch(provider="SpaceX"))["sous_categorie"] == "spacex"
    assert normaliser(_ll2_launch(provider="Roscosmos"))["sous_categorie"] == "roscosmos"
    assert normaliser(
        _ll2_launch(provider="Japan Aerospace Exploration Agency")
    )["sous_categorie"] == "asie"


# ══ 2. Couleurs sur l'embed ═══════════════════════════════════════

def test_fiche_normale_couleur_operateur():
    """Fiche standard (annonce/palier 7j) : liserai = couleur opérateur."""
    l = normaliser(_ll2_launch(provider="Roscosmos"))
    d = construire_embed(l, palier="7j")
    assert d["color"] == 0x8A2BE2  # violet Roscosmos (config.yaml)


def test_fiche_spacex_noir():
    """Piège 0x000000 : le noir SpaceX doit passer (pas de `if couleur:`)."""
    l = normaliser(_ll2_launch(provider="SpaceX"))
    d = construire_embed(l, palier="7j")
    assert d["color"] == 0x000000


def test_t15_min_reste_rouge():
    """Override T-15min : rouge urgence, même pour un opérateur coloré."""
    l = normaliser(_ll2_launch(provider="Roscosmos"))
    d = construire_embed(l, palier="T-15min")
    assert d["color"] == 0xE74C3C


def test_palier_1j_couleur_operateur():
    """Retour 09/10 (screenshot SDA orange au lieu du noir SpaceX) : le
    crescendo orange J-1 N'ÉCRASE plus la couleur opérateur — la fiche
    1j porte le liserai de son opérateur comme les fiches 7j."""
    l = normaliser(_ll2_launch(provider="NASA"))
    d = construire_embed(l, palier="1j")
    assert d["color"] == 0x5DA9E9  # bleu clair NASA


def test_report_jaune_passe_devant_le_palier_1j():
    """Un report n'est PAS ré-écrasé en orange par le crescendo 1j."""
    l = normaliser(_ll2_launch(provider="NASA"))
    d = construire_embed(l, palier="1j", report_de="2026-10-05T14:32:00Z")
    assert d["color"] == JAUNE_REPORT


def test_report_jaune_quelle_que_soit_la_couleur_operateur():
    l = normaliser(_ll2_launch(provider="SpaceX"))
    d = construire_embed(l, palier=None, report_de="2026-10-05T14:32:00Z")
    assert d["color"] == JAUNE_REPORT


def test_resultat_succes_vert():
    l = normaliser(_ll2_launch(provider="Blue Origin"))
    d = construire_embed_resultat(l, succes=True)
    assert d["color"] == VERT_SUCCES


def test_resultat_echec_rouge():
    l = normaliser(_ll2_launch(provider="Blue Origin"))
    d = construire_embed_resultat(l, succes=False)
    assert d["color"] == ROUGE_ECHEC


# ══ 3. Report silencieux → #logs (souci 1) ════════════════════════

@pytest.fixture(autouse=True)
def _etat_ll2_neuf(monkeypatch):
    """Réinitialise l'état GLOBAL LL2 (même garde que les autres suites)."""
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_LL2_ETAT", {
        "prochain_acces": 0.0, "cycle_jusqua": 0.0,
        "throttle_jusqua": 0.0, "dernier_acces": 0.0,
    })
    monkeypatch.setattr(ls, "_CACHE_INVENTAIRE",
                        {"ts": 0.0, "results": [], "page": 0, "total": 0,
                         "complet": False})
    yield


def test_notifier_reports_silencieux_poste_dans_logs(monkeypatch):
    """Les reports non annoncés partent en UNE info #logs groupée."""
    posts = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(
        "sentinelle.modules.lancements.launch_service.config.get_webhook",
        lambda cle: "https://discord.com/api/webhooks/logs-fake" if cle == "logs" else None,
    )
    monkeypatch.setattr(
        "requests.post",
        lambda url, **kw: posts.append(url) or _Resp(),
    )
    _notifier_reports_silencieux([
        {
            "mission": "Falcon 9 | Starlink 11-41",
            "ancien": "11/10 14:32",
            "nouveau": "12/10 15:00",
        },
    ])

    assert len(posts) == 1
    assert "discord.com/api/webhooks" in posts[0]


def test_notifier_report_silencieux_precise_le_decalage(monkeypatch):
    """Demande 23/11 : même l'info discrète #logs donne la durée du report."""
    posts = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(
        "sentinelle.modules.lancements.launch_service.config.get_webhook",
        lambda cle: "https://discord.com/api/webhooks/logs-fake" if cle == "logs" else None,
    )
    monkeypatch.setattr(
        "requests.post",
        lambda url, **kw: posts.append(kw.get("json")) or _Resp(),
    )
    _notifier_reports_silencieux([
        {
            "mission": "Falcon 9 | Starlink 11-41",
            "ancien": "2026-10-11T14:32:00Z",
            "nouveau": "2026-10-11T15:00:00Z",
        },
    ])

    message = next(
        f["value"] for f in posts[0]["embeds"][0]["fields"]
        if f["name"].endswith("Message")
    )
    assert "(+28min)" in message


def test_reports_silencieux_du_cycle_sont_regroupes(monkeypatch):
    """Retour 24/11 : 3 reports du même cycle = UN seul post #logs."""
    posts = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(
        "sentinelle.modules.lancements.launch_service.config.get_webhook",
        lambda cle: "https://discord.com/api/webhooks/logs-fake" if cle == "logs" else None,
    )
    monkeypatch.setattr(
        "requests.post",
        lambda url, **kw: posts.append(kw.get("json")) or _Resp(),
    )

    _notifier_reports_silencieux([
        {
            "mission": "Falcon 9 | Rivada 1",
            "ancien": "2026-12-31T00:00:00Z",
            "nouveau": "2027-12-31T00:00:00Z",
        },
        {
            "mission": "Falcon 9 | Rivada 2",
            "ancien": "2026-12-31T00:00:00Z",
            "nouveau": "2027-12-31T00:00:00Z",
        },
        {
            "mission": "Vulcan | NROL-64",
            "ancien": "2026-12-31T00:00:00Z",
            "nouveau": "2027-12-31T00:00:00Z",
        },
    ])

    assert len(posts) == 1
    message = next(
        f["value"] for f in posts[0]["embeds"][0]["fields"]
        if f["name"].endswith("Message")
    )
    assert "3 report(s)" in message
    for nom in ("Rivada 1", "Rivada 2", "NROL-64"):
        assert nom in message
    assert message.count("2026-12-31") == 3


def test_notifier_report_silencieux_sans_webhook_ne_leve_pas(monkeypatch):
    """Webhook #logs absent → retour silencieux, PAS d'exception."""
    monkeypatch.setattr(
        "sentinelle.modules.lancements.launch_service.config.get_webhook",
        lambda cle: None,
    )
    # requests.post NE doit PAS être appelé : rien à mocker.
    _notifier_reports_silencieux([
        {"mission": "X", "ancien": "11/10", "nouveau": "12/10"},
    ])  # ne lève pas


def test_report_tir_jamais_annonce_ne_poste_pas_dans_lancements(
    fake_db, monkeypatch
):
    """Cycle complet (souci 1) : report sur un tir dont RIEN n'a été
    annoncé → AUCUN envoi #lancements, MAIS notification #logs part."""
    import requests as requests_module

    from sentinelle.modules.lancements import launch_service as ls

    posts = []

    class _Resp:
        status_code = 204

    def _post_espion(url, *a, **kw):
        posts.append(str(url))
        return _Resp()

    monkeypatch.setattr(requests_module, "post", _post_espion)
    monkeypatch.setattr(
        ls.config, "get_webhook",
        lambda cle: "https://discord.com/api/webhooks/logs-fake" if cle == "logs" else None,
    )
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda *a, **k: pytest.fail("AUCUN envoi #lancements attendu"),
    )
    # Retour 11/11 : le payload était construit (donc Gemini appelé) AVANT
    # de savoir qu'aucun message n'existait. Le cycle `lancements` durait
    # 20 min et le superviseur criait au silence. Un report silencieux ne
    # doit construire AUCUN embed.
    monkeypatch.setattr(
        ls, "construire_embed",
        lambda *a, **k: pytest.fail("payload construit pour un report silencieux"),
    )

    net_avant = (datetime.now(timezone.utc) + timedelta(days=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    monkeypatch.setattr(
        ls, "fetch_lancements",
        lambda limit=30, timeout=30: [_ll2_launch(net=net_avant)],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    assert ls.run_lancements() == 0  # création silencieuse

    net_apres = (datetime.now(timezone.utc) + timedelta(days=12)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    monkeypatch.setattr(
        ls, "fetch_lancements",
        lambda limit=30, timeout=30: [_ll2_launch(net=net_apres)],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    actions = ls.run_lancements()

    assert actions == 0  # rien dans #lancements
    event = fake_db.get_event_par_source("ll2", "ll2-couleurs-1")
    assert event["date_evenement"] == net_apres  # la BDD a bien glissé
    assert any("discord.com/api/webhooks" in p for p in posts)  # #logs notifié


def test_deux_reports_du_meme_cycle_ne_font_qu_un_post_logs(fake_db, monkeypatch):
    """Retour 24/11 : deux reports d'un cycle → UNE seule info #logs.

    C'est le cas réel du roulement de placeholders LL2 : plusieurs tirs
    jamais annoncés changent de date dans le même passage de 10 min.
    """
    import requests as requests_module

    from sentinelle.modules.lancements import launch_service as ls

    posts = []

    class _Resp:
        status_code = 204

    def _post_espion(url, *a, **kw):
        posts.append(kw.get("json"))
        return _Resp()

    monkeypatch.setattr(requests_module, "post", _post_espion)
    monkeypatch.setattr(
        ls.config, "get_webhook",
        lambda cle: "https://discord.com/api/webhooks/logs-fake" if cle == "logs" else None,
    )
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda *a, **k: pytest.fail("AUCUN envoi #lancements attendu"),
    )
    monkeypatch.setattr(
        ls, "construire_embed",
        lambda *a, **k: pytest.fail("payload construit pour un report silencieux"),
    )

    net_avant = (datetime.now(timezone.utc) + timedelta(days=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    avant = [
        _ll2_launch(id="ll2-couleurs-a", name="Falcon 9 | Rivada 1", net=net_avant),
        _ll2_launch(id="ll2-couleurs-b", name="Falcon 9 | Rivada 2", net=net_avant),
    ]
    monkeypatch.setattr(ls, "fetch_lancements", lambda limit=30, timeout=30: avant)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    assert ls.run_lancements() == 0  # créations silencieuses

    net_apres = (datetime.now(timezone.utc) + timedelta(days=12)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    apres = [
        _ll2_launch(id="ll2-couleurs-a", name="Falcon 9 | Rivada 1", net=net_apres),
        _ll2_launch(id="ll2-couleurs-b", name="Falcon 9 | Rivada 2", net=net_apres),
    ]
    monkeypatch.setattr(ls, "fetch_lancements", lambda limit=30, timeout=30: apres)
    assert ls.run_lancements() == 0  # deux reports silencieux

    assert len(posts) == 1, "deux reports du même cycle = UNE info #logs"
    message = next(
        f["value"] for f in posts[0]["embeds"][0]["fields"]
        if f["name"].endswith("Message")
    )
    assert "2 report(s)" in message
    assert "Rivada 1" in message and "Rivada 2" in message


@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_couleurs.db")
    database.appliquer_migrations()
    yield database
