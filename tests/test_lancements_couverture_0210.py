"""
Sentinelle Spatiale · COUVERTURE LL2 + date non annoncée (retour 02/10)

Ce que l'audit a mesuré sur l'API ce jour-là :
  `/launch/upcoming/`  →  471 entrées
    dont  17 avec une VRAIE date (net_precision MIN / HR / SEC)
    dont 454 SANS date     (LL2 les parke au 31/12/2026T00:00Z,
                           net_precision Y / M / Q4 / H2)

Deux défauts en découlaient :
  1. `fetch_lancements(limit=30)` tronquait la liste en silence — tout ce
     qui arrivait après le 30ᵉ tir n'était jamais vu ;
  2. ces 454 entrées sans date recevaient quand même 3 rappels (T-7j, 1j,
     T-15min) calculés sur le 31/12/2026 → 14 lancements « imminents »
     le 31/12 pour Rivada, USSF, iQPS, Dream Chaser…

Décision utilisateur : tout ingérer (couverture complète), mais ZÉRO
alerte pour ce qui n'a pas de date. L'événement reste en base — il est
 réel — et s'arme tout seul le jour où LL2 publie l'heure.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
import time

import pytest

from sentinelle.modules.lancements.launch_service import (
    construire_embed,
    normaliser,
)


@pytest.fixture(autouse=True)
def _etat_ll2_neuf(monkeypatch):
    """Remet à zéro l'état GLOBAL du budget LL2 avant chaque test.

    Sans ça, un test qui fait un vrai `run_lancements` pose
    `cycle_jusqua = now + 30 min` et tous les tests suivants sont
    bloqués par la garde — l'ordre d'exécution décide du résultat.
    C'est exactement la famille de bug qu'on vient de corriger en prod
    (état global non partagé), donc autant la neutraliser ici.
    """
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_LL2_ETAT", {
        "prochain_acces": 0.0, "cycle_jusqua": 0.0,
        "throttle_jusqua": 0.0, "dernier_acces": 0.0,
    })
    monkeypatch.setattr(ls, "_CACHE_INVENTAIRE",
                        {"ts": 0.0, "results": [], "page": 0, "total": 0,
                         "complet": False})
    yield


@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    """Même fixture que tests/test_lancements.py (BDD jetable par test)."""
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_lancements_couv.db")
    database.appliquer_migrations()
    yield database


def _champ_date(payload: dict) -> str:
    """Valeur du champ « 🕐 Date de tir » (le seul qui porte l'horaire)."""
    for champ in payload["fields"]:
        if champ["name"].endswith("Date de tir"):
            return champ["value"]
    raise AssertionError("champ « Date de tir » absent de l'embed")


# ── Fixture : une entrée LL2 « réelle » (T-0 connu à la minute) ──

def _ll2_launch(**overrides):
    base = {
        "id": "ll2-couv-1",
        "name": "Falcon 9 | DAVINCI",
        "net": "2026-10-05T14:32:00Z",
        "window_start": "2026-10-05T14:15:00Z",
        "window_end": "2026-10-05T15:30:00Z",
        "net_precision": {"abbrev": "MIN", "name": "Minute"},
        "probability": 85,
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {
            "name": "DAVINCI (sonde vénusienne)",
            "description": "Sonde atmosphérique vers Vénus.",
            "type": "Planetary Science",
            "orbit": {"name": "Heliocentric Orbit"},
        },
        "pad": {"name": "LC-39A", "location": {"name": "Cape Canaveral, FL, USA"}},
    }
    base.update(overrides)
    return base


def _dans(nb_jours: int) -> str:
    return (
        (datetime.now(timezone.utc) + timedelta(days=nb_jours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _sans_date(abbrev: str = "Y", net: str = "2026-12-31T00:00:00Z") -> dict:
    """Une entrée LL2 « date non annoncée », telle que l'API les renvoie."""
    return _ll2_launch(net=net,
                       window_start=net,
                       window_end=net,
                       net_precision={"abbrev": abbrev},
                       status={"abbrev": "TBD", "name": "To Be Determined"})


# ── 1. La précision LL2 est exposée ─────────────────────────────

def test_normaliser_expose_la_precision_ll2():
    ferme = normaliser(_ll2_launch(net_precision={"abbrev": "MIN"}))
    assert ferme["date_precise"] is True
    assert ferme["net_precision"] == "MIN"


def test_normaliser_precision_floue():
    """M / Q4 / H2 / Y = une PÉRIODE, pas un horaire → jamais « ferme »."""
    for abbrev in ("M", "Q4", "H2", "Y"):
        l = normaliser(_sans_date(abbrev))
        assert l["date_precise"] is False, abbrev
        assert l["net_precision"] == abbrev


def test_precision_absente_jamais_consideree_fermee():
    """LL2 sans `net_precision` → on ne promet rien → aucun rappel."""
    assert normaliser(_ll2_launch(net_precision=None))["date_precise"] is False


# ── 2. Aucun rappel pour un tir sans horaire ferme ────────────────

def test_tir_sans_date_naucun_palier(fake_db, monkeypatch):
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_sans_date()],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-couv-1")
    assert event is not None, "le tir reste enregistré : il est réel"
    assert fake_db.get_paliers_par_event(event["id"]) == []


def test_rappels_herites_purges_automatiquement(fake_db, monkeypatch):
    """Auto-réparation — c'est ce passage qui nettoie les 42 paliers prod.

    Les événements créés AVANT la règle ont déjà leurs rappels en base,
    datés du 31/12/2026. Le cycle les doit nettoyer tout seul.
    """
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    # Cycle 1 : date ferme → 3 rappels (l'état d'hier). Tir à 10 jours :
    # au-delà de T-7j, donc les 3 paliers sont encore tous dans le futur
    # (règle 1.5.3 — les paliers déjà passés sont ignorés).
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=_dans(10))],
    )
    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-couv-1")
    assert len(fake_db.get_paliers_par_event(event["id"])) == 3

    # Cycle 2 : LL2 repasse la date en « à déterminer » → purge
    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_sans_date()],
    )
    ls.run_lancements()
    assert fake_db.get_paliers_par_event(event["id"]) == []
    assert fake_db.get_event_par_source("ll2", "ll2-couv-1") is not None


def test_date_devenue_ferme_arme_les_rappels(fake_db, monkeypatch):
    """Le pendant exact : le tir se réveille TOUT SEUL quand LL2 tranche."""
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_sans_date()],
    )
    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-couv-1")
    assert fake_db.get_paliers_par_event(event["id"]) == []

    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=_dans(9))],
    )
    ls.run_lancements()
    paliers = fake_db.get_paliers_par_event(event["id"])
    assert [p["palier"] for p in paliers] == ["7j", "1j", "T-15min"]


def test_report_vers_date_floue_supprime_les_rappels(fake_db, monkeypatch):
    """Un tir reporté sur une date NON annoncée perd ses rappels."""
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=_dans(10))],
    )
    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-couv-1")
    assert len(fake_db.get_paliers_par_event(event["id"])) == 3

    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_sans_date()],
    )
    ls.run_lancements()
    assert fake_db.get_paliers_par_event(event["id"]) == []


# ── 3. L'affichage ne sort jamais d'heure inventée ────────────────

def test_embed_date_floue_ne_demontre_aucune_heure():
    """« Prévu en octobre 2026 », PAS « lundi 31/10/2026 à 00h00 »."""
    l = normaliser(_sans_date("M", "2026-10-31T00:00:00Z"))
    texte = _champ_date(construire_embed(l))
    assert "octobre 2026" in texte
    assert "00h00" not in texte
    assert "fenêtre" not in texte.lower()


def test_embed_periode_annee_et_trimestre():
    for abbrev, attendu in (
        ("Y", "prévu en 2026"),
        ("Q4", "4e trimestre 2026"),
        ("H2", "2e semestre 2026"),
        ("M", "décembre 2026"),
    ):
        l = normaliser(_sans_date(abbrev))
        assert attendu in _champ_date(construire_embed(l)), abbrev
    # Aucune de ces formulations ne prétend connaître l'heure
    for abbrev in ("Y", "Q4", "H2", "M"):
        texte = _champ_date(construire_embed(normaliser(_sans_date(abbrev))))
        assert "h00" not in texte and "Fenêtre" not in texte


def test_embed_date_ferme_en_heure_de_paris():
    """Le privé affiche l'heure de Paris, jamais l'UTC brut."""
    texte = _champ_date(construire_embed(normaliser(_ll2_launch())))
    assert "octobre 2026" in texte
    assert "16h32" in texte          # 14h32 UTC → 16h32 à Paris en octobre
    assert "Fenêtre de tir" in texte
    assert "(UTC)" not in texte


# ── 4. Couverture : le plafond de 30 est levé, le cron reste sage ──


def test_inventaire_plusieurs_pages_adaptatives(fake_db, monkeypatch):
    """Le nombre de pages par passage suit le BUDGET, plus une cadence fixe.

    Historique : 1 page par passage (2 h 30 pour tout couvrir) depuis que
    LL2 nous avait banni sur un rafale de 5 pages. Puis, le 03/10,
    découverte que l'API EXPOSE sa jauge (15 req/h) et qu'elle est
    gratuite : on peut donc enchaîner autant de pages que le budget le
    permet, tout en gardant la réserve.
    """
    from sentinelle.modules.lancements import launch_service as ls

    # Solde confortable (15/15) → UNE page par passage (plafond 03/10).
    offsets = _fake_pages(monkeypatch, ls, total=471)
    monkeypatch.setattr(ls, "_solde_ll2", lambda *a, **k: 15)
    assert len(ls.fetch_inventaire()) == 100
    assert offsets == [0]

    # 471 entrées / 100 par page = 5 passages, une page chacun.
    for attendu, offset in ((200, 100), (300, 200), (400, 300)):
        ls._CACHE_INVENTAIRE["ts"] = 0.0
        offsets.clear()
        assert len(ls.fetch_inventaire()) == attendu
        assert offsets == [offset], "une seule page par passage, même avec de la place"

    # Dernière page utile : on ne demande PAS de page hors bornes, et le
    # curseur est rebouclé pour rester frais.
    ls._CACHE_INVENTAIRE["ts"] = 0.0
    offsets.clear()
    monkeypatch.setattr(ls, "_solde_ll2", lambda *a, **k: 8)
    assert len(ls.fetch_inventaire()) == 471, "inventaire complet"
    assert offsets == [400], "on s'arrête à la dernière page utile"
    assert ls._CACHE_INVENTAIRE["page"] == 0, "curseur rebouclé"
    assert ls._CACHE_INVENTAIRE["complet"] is True, "couverture complète acquise"


def test_inventaire_throttle_respecte_la_fenetre(fake_db, monkeypatch):
    """Un 429 gèle l'accès ET on ne réessaie surtout pas.

    Chaque nouvelle requête fait REPARTIR le compte à rebours LL2
    (« 472 → 468 → 463 s » sur 3 essais) : réessayer PROLONGE le ban.
    """
    import requests as rq
    from sentinelle.modules.lancements import launch_service as ls

    appels = []

    def _get(url, params=None, timeout=None):
        if "api-throttle" in str(url):
            jauge = MagicMock()
            jauge.raise_for_status.return_value = None
            jauge.json.return_value = {"your_request_limit": 15, "current_use": 0}
            return jauge
        appels.append((params or {}).get("offset", 0))
        resp = MagicMock()
        resp.raise_for_status.side_effect = rq.HTTPError(
            "429 Client Error: ... Request was throttled. "
            "Expected available in 472 seconds."
        )
        return resp

    monkeypatch.setattr(ls.requests, "get", _get)
    monkeypatch.setattr(ls, "_CACHE_INVENTAIRE",
                        {"ts": 0.0, "results": [], "page": 0, "total": 0,
                         "complet": False})
    monkeypatch.setattr(ls, "_LL2_ETAT", {
        "prochain_acces": 0.0, "cycle_jusqua": 0.0,
        "throttle_jusqua": 0.0, "dernier_acces": 0.0,
    })

    with pytest.raises(rq.HTTPError):
        ls.fetch_inventaire()
    assert len(appels) == 1, "UN seul appel : aucun retry qui relance le ban"

    reste = ls.ll2_throttle_remaining()
    assert 460 <= reste <= 472, f"la fenêtre annoncée est respectée ({reste} s)"
    assert ls._ll2_autorise() is False


def test_cycle_sans_ll2_livre_quand_meme_les_alertes(fake_db, monkeypatch):
    """Throttle ou intervalle non écoulé → les paliers partent quand même.

    C'est LA propriété qui compte : une alerte T-15min ne doit jamais
    dépendre de l'API. Les paliers vivent en BDD.
    """
    import requests as rq
    from sentinelle.modules.lancements import launch_service as ls
    import sentinelle.core.scheduler as sched_mod

    # On arme un palier dû, puis on interdit tout accès LL2
    net_proche = (
        (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    monkeypatch.setattr(ls, "fetch_lancements",
                        lambda limit=30, timeout=30: [_ll2_launch(net=net_proche)])
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    ls.run_lancements()
    event = fake_db.get_event_par_source("ll2", "ll2-couv-1")
    paliers = fake_db.get_paliers_par_event(event["id"])
    assert paliers, "le tir proche a bien été armé"
    conn = fake_db.get_connection()
    conn.execute(
        "UPDATE alert_schedule SET date_prevue_envoi = ? WHERE event_id = ?",
        ("2020-01-01T00:00:00+00:00", event["id"]),
    )
    conn.commit()   # sans ça la connexion se ferme en rollback

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append(palier) or True,
    )
    reveils = []
    monkeypatch.setattr(
        sched_mod, "programmer_reveils_categorie",
        lambda module, categorie: reveils.append((module, categorie)),
    )
    # LL2 interdit : fenêtre de throttle active
    monkeypatch.setattr(ls, "_LL2_ETAT", {
        "prochain_acces": 0.0, "cycle_jusqua": 0.0,
        "throttle_jusqua": time.time() + 600, "dernier_acces": 0.0,
    })
    monkeypatch.setattr(ls, "fetch_lancements", _interdit)

    actions = ls.run_lancements()
    assert actions >= 1, "l'alerte T-15min est partie SANS LL2"
    assert envois, "un embed a bien été envoyé"
    assert ("lancements", "lancements") in reveils, "réveils re-armés"


def _interdit(*a, **k):
    raise AssertionError("aucun appel LL2 ne doit partir pendant le throttle")


def test_constantes_de_couverture():
    """Le cron tourne TOUTES LES 10 MIN : l'API a un budget serré.

    Décision 03/10 : `LL2_INTERVAL_MIN` passe de 30 à 10 min (le cron
    `*/10` interroge enfin LL2 à chaque tick, comme demandé), ce qui
    impose en compensation de plafonner le rafale d'inventaire à UNE
    page par passage — sinon 6 cycles/h × 5 pages = 30 req/h pour une
    limite officielle de 15.
    """
    from sentinelle.modules.lancements import launch_service as ls

    assert ls.HORIZON_ALERTE == 30          # horizon détaillé, inchangé
    assert ls.PAGE_LL2 == 100               # plafond imposé par LL2
    assert ls.LL2_INTERVAL_MIN == 10         # 6 cycles/h → 6 req/h d'horizon
    assert ls.LL2_PAGES_MAX_PAR_PASSAGE == 1  # sinon 6 × (1+4) = 30 req/h
    # Le pire cas doit tenir dans le quota officiel (15 req/h) :
    # horizon + 1 page = 2 req par cycle de 10 min.
    assert 2 * (60 / ls.LL2_INTERVAL_MIN) <= 15
    # Le cache d'inventaire doit être PLUS COURT que l'intervalle LL2,
    # sinon une page sur deux est sautée (repagination 2× trop longue).
    assert ls.INVENTAIRE_ECHANGE_MIN < ls.LL2_INTERVAL_MIN
    assert ls.INVENTAIRE_ECHANGE_MIN == 5  # pas 10 : une page sur deux
                                         # serait sautée (cf. le garde-fou
                                         # documenté dans launch_service)
    assert ls.PRECISION_FERME == {"SEC", "MIN", "HR"}


def test_fusionner_detail_le_detailed_gagne():
    from sentinelle.modules.lancements import launch_service as ls

    fusion = ls.fusionner_detail(
        [
            {"id": 1, "net": "2026-01-01T00:00:00Z", "mode": "normal"},
            {"id": 2, "net": "2026-02-01T00:00:00Z", "mode": "normal"},
        ],
        [{"id": 1, "net": "2026-01-01T00:00:00Z", "mode": "detailed"}],
    )
    assert len(fusion) == 2
    par_id = {str(l["id"]): l for l in fusion}
    assert par_id["1"]["mode"] == "detailed"
    assert par_id["2"]["mode"] == "normal"
    assert [l["id"] for l in fusion] == [1, 2]   # trié par net, déterministe


def test_inventaire_HS_ne_bloque_pas_le_cycle(fake_db, monkeypatch):
    """LL2 OK pour l'horizon mais KO pour l'inventaire → le cycle tourne."""
    import requests as rq
    from sentinelle.modules.lancements import launch_service as ls

    def _panne(*a, **k):
        raise rq.RequestException("inventaire KO")

    monkeypatch.setattr(
        ls, "fetch_lancements", lambda limit=30, timeout=30: [_ll2_launch(net=_dans(8))],
    )
    monkeypatch.setattr(ls, "fetch_inventaire", _panne)
    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)

    ls.run_lancements()
    assert fake_db.get_event_par_source("ll2", "ll2-couv-1") is not None


def test_cycle_ingere_l_inventaire_complet(fake_db, monkeypatch):
    """Le cycle voit bien les tirs au-delà du 30ᵉ (la régression d'origine)."""
    from sentinelle.modules.lancements import launch_service as ls

    horizon = [_ll2_launch(id="horizon-1", name="Falcon 9 | Prochain")]
    inventaire = [
        _sans_date(),
        _ll2_launch(id="loin-1", name="Vulcan | USSF-57"),
        _ll2_launch(id="loin-2", name="Electron | BlackSky Gen-3 6"),
    ]
    monkeypatch.setattr(ls, "fetch_lancements", lambda limit=30, timeout=30: horizon)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: inventaire)
    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)

    ls.run_lancements()
    for external_id in ("horizon-1", "ll2-couv-1", "loin-1", "loin-2"):
        assert fake_db.get_event_par_source("ll2", external_id) is not None, external_id


def test_dernier_rempart_a_l_envoi(fake_db, monkeypatch):
    """Un tir sans horaire ferme n'envoie JAMAIS de « T-15min ».

    Constaté en prod le 02/10 : `Falcon Heavy | USSF-75` gardait 3 rappels
    datés du 31/12/2026 alors que sa date est un placeholder. Il était
    passé au-delà de l'horizon des 30 pendant une fenêtre de throttle LL2,
    donc la purge du cycle ne l'avait jamais vu — le rappel aurait donc
    bien parti le 31/12/2026.

    L'invariant est appliqué AU MOMENT DE L'ENVOI, dernier rempart.
    """
    from sentinelle.modules.lancements import launch_service as ls

    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append(palier) or True,
    )
    monkeypatch.setattr(ls, "fetch_lancements", lambda *a, **k: [])
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])
    monkeypatch.setattr(ls, "_ll2_autorise", lambda: False)

    # On simule l'état hérité : événement « sans date » MAIS avec des
    # rappels déjà en base (ce que le throttle avait laissé derrière lui).
    event_id = fake_db.creer_event(
        categorie="lancements",
        titre="Falcon Heavy | USSF-75",
        sous_categorie="spacex",
        description=None,
        date_evenement="2026-12-31T00:00:00Z",
        statut="a_venir",
        donnees_brutes={"mission_name": "Falcon Heavy | USSF-75",
                        "net_utc": "2026-12-31T00:00:00Z",
                        "net_precision": "Y", "date_precise": False},
        source="ll2",
        external_id="ll2-herite",
    )
    fake_db.creer_paliers_multiples(event_id, [("T-15min", "2020-01-01T00:00:00+00:00")])
    assert len(fake_db.get_paliers_par_event(event_id)) == 1

    actions = ls.run_lancements()

    assert envois == [], "aucun embed « T-15min » ne doit partir"
    assert actions == 0
    assert fake_db.get_paliers_par_event(event_id) == [], "rappels purgés"


def test_la_garde_ll2_applique_BIIS_les_deux_regles(fake_db, monkeypatch):
    """`_ll2_autorise` doit tester le throttle ET l'intervalle.

    Régression du 03/10 : elle ne testait que `throttle_jusqua`, donc
    `LL2_INTERVAL_MIN` n'était jamais lu — code mort, et LL2 était
    appelée à chaque tick de 10 min alors que la règle annonce 30 min.
    Mesuré en prod : 5 appels d'horizon entre 22h00 et 22h40.
    Les autres tests mockent `_ll2_autorise` et ne l'exercent donc pas :
    il fallait un test DIRECT de la fonction.
    """
    from sentinelle.modules.lancements import launch_service as ls

    def _etat(**kw):
        base = dict(ls._LL2_ETAT)
        base.update(kw)
        return base

    # Rien n'interdit : autorisé
    monkeypatch.setattr(ls, "_LL2_ETAT", _etat())
    assert ls._ll2_autorise() is True

    # Throttle actif (fenêtre LL2 encore ouverte) : interdit
    monkeypatch.setattr(ls, "_LL2_ETAT", _etat(throttle_jusqua=time.time() + 600))
    assert ls._ll2_autorise() is False

    # ET surtout : intervalle 30 min non écoulé, throttle libre
    # (c'est exactement le cas que la version précédente laissait passer)
    monkeypatch.setattr(ls, "_LL2_ETAT", _etat(cycle_jusqua=time.time() + 1800))
    assert ls._ll2_autorise() is False, "l'intervalle LL2 doit bloquer"

    # Les deux écoulés : autorisé
    monkeypatch.setattr(ls, "_LL2_ETAT", _etat(
        cycle_jusqua=time.time() - 10, throttle_jusqua=time.time() - 10))
    assert ls._ll2_autorise() is True


def test_chaque_appel_reprogramme_le_prochain_cycle(fake_db, monkeypatch):
    """Un accès LL2 réussi doit repousser la fenêtre de 30 min."""
    from sentinelle.modules.lancements import launch_service as ls

    monkeypatch.setattr(ls, "_LL2_ETAT", {
        "prochain_acces": 0.0, "cycle_jusqua": 0.0,
        "throttle_jusqua": 0.0, "dernier_acces": 0.0,
    })
    ls._marquer_acces_ll2()
    cycle = ls._LL2_ETAT["cycle_jusqua"]
    assert cycle - time.time() > ls.LL2_INTERVAL_MIN * 60 - 5

    # Un 2ᵉ appel dans la même fenêtre NE doit pas repousser la limite
    # (sinon un rafale ferait glisser le prochain accès indéfiniment).
    limite = ls._LL2_ETAT["cycle_jusqua"]
    ls._marquer_acces_ll2()
    assert ls._LL2_ETAT["cycle_jusqua"] == limite


# ── Budget RÉEL : la jauge officielle /2.2.0/api-throttle/ (03/10) ────────
# LL2 impose 15 requêtes / 3600 s en anonyme, et EXPOSE sa jauge sur
# /2.2.0/api-throttle/ — gratuit (mesuré : current_use inchangé après
# 3 appels et après une vraie requête de données). La repagination est
# donc pilotée par le budget réel au lieu d'une cadence fixe.


def _gauge(monkeypatch, ls, limite=15, utilise=7):
    """Remplace la jauge par une valeur fixe."""
    monkeypatch.setattr(ls, "_solde_ll2", lambda *a, **k: limite - utilise)


def test_solde_ll2_lit_la_jauge(fake_db, monkeypatch):
    from sentinelle.modules.lancements import launch_service as ls

    rep = MagicMock()
    rep.raise_for_status.return_value = None
    rep.json.return_value = {
        "your_request_limit": 15, "limit_frequency_secs": 3600,
        "current_use": 7, "next_use_secs": 0, "ident": "1.2.3.4",
    }
    monkeypatch.setattr(ls.requests, "get", lambda url, timeout=None: rep)
    assert ls._solde_ll2() == 8


def test_solde_ll2_ko_ne_renvoie_pas_de_bidon(fake_db, monkeypatch):
    """Jauge en panne → None → pagination prudente (1 page), pas d'exception."""
    import requests as rq
    from sentinelle.modules.lancements import launch_service as ls

    def _ko(*a, **k):
        raise rq.RequestException("jauge KO")

    monkeypatch.setattr(ls.requests, "get", _ko)
    assert ls._solde_ll2() is None


def _fake_pages(monkeypatch, ls, total=471, taille=100):
    pages, offsets = {}, []

    def _get(url, params=None, timeout=None):
        offset = (params or {}).get("offset", 0)
        if "api-throttle" in str(url):
            r = MagicMock(); r.raise_for_status.return_value = None
            r.json.return_value = {"your_request_limit": 15, "current_use": 0}
            return r
        offsets.append(offset)
        n = min(taille, max(0, total - offset))
        r = MagicMock(); r.raise_for_status.return_value = None
        r.json.return_value = {
            "count": total,
            "results": [{"id": f"p{offset}_{i}", "net": "2026-12-31T00:00:00Z"}
                        for i in range(n)],
        }
        return r

    monkeypatch.setattr(ls.requests, "get", _get)
    monkeypatch.setattr(ls.time, "sleep", lambda *_: None)
    return offsets


def test_repagination_adaptative_au_solde(fake_db, monkeypatch):
    """Solde confortable → le rafale reste plafonné (1 page/passage, 03/10).

    AVANT le 03/10, `LL2_PAGES_MAX_PAR_PASSAGE = 4` : avec un cycle LL2
    toutes les 10 min cela faisait 6 × 5 = 30 req/h pour une limite
    officielle de 15 req/h — c'est exactement le rafale qui avait
    déclenché le ban du 02/10. Le plafond est donc descendu à 1.
    """
    from sentinelle.modules.lancements import launch_service as ls

    offsets = _fake_pages(monkeypatch, ls)
    _gauge(monkeypatch, ls, limite=15, utilise=0)   # solde 15

    resultat = ls.fetch_inventaire()
    nb = len(offsets)
    assert nb == ls.LL2_PAGES_MAX_PAR_PASSAGE == 1, "on ne dépasse pas le rafale max"
    assert len(resultat) == nb * 100


def test_repagination_respecte_la_reserve(fake_db, monkeypatch):
    """Solde trop bas → AUCUNE requête, même avec la réserve basse.

    La réserve est DYNAMIQUE (03/10) : 2 tant que l'inventaire est
    incomplet, 5 une fois complet. Ce test verrouille les deux.
    """
    from sentinelle.modules.lancements import launch_service as ls

    # Inventaire incomplet → réserve basse (2). Solde 1 → rien.
    offsets = _fake_pages(monkeypatch, ls)
    _gauge(monkeypatch, ls, limite=15, utilise=14)   # solde 1
    assert ls.ll2_reserve() == ls.LL2_RESERVE_INCOMPLET
    assert ls.fetch_inventaire() == []
    assert offsets == [], "aucune requête de données quand le solde est sous la réserve"

    # Inventaire complet → réserve haute (5). Solde 3 → rien non plus.
    ls._CACHE_INVENTAIRE["complet"] = True
    ls._CACHE_INVENTAIRE["ts"] = 0.0
    offsets.clear()
    _gauge(monkeypatch, ls, limite=15, utilise=12)   # solde 3
    assert ls.ll2_reserve() == ls.LL2_RESERVE == 5
    assert ls.fetch_inventaire() == []
    assert offsets == [], "la réserve haute protège l'horizon d'alerte"


def test_repagination_sans_jauge_une_seule_page(fake_db, monkeypatch):
    """Jauge KO → repli prudent : une seule page (03/10)."""
    from sentinelle.modules.lancements import launch_service as ls

    offsets = _fake_pages(monkeypatch, ls)
    monkeypatch.setattr(ls, "_solde_ll2", lambda *a, **k: None)

    assert len(ls.fetch_inventaire()) == 100
    assert offsets == [0]


def test_curseur_persiste_entre_deux_redemarrages(fake_db, monkeypatch):
    """Le curseur doit survivre au redémarrage (déploi) — c'était LE bug.

    Le cache mémoire était remis à zéro à chaque restart, donc la
    repagination repartait de la page 1 : comme chaque déploiement est un
    redémarrage, la couverture complète n'avançait pas (10 redémarrages
    mesurés en 3 h).
    """
    from sentinelle.modules.lancements import launch_service as ls

    _fake_pages(monkeypatch, ls, total=471)
    _gauge(monkeypatch, ls, limite=15, utilise=9)    # solde 6 - reserve 5 = 1 page
    ls.fetch_inventaire()
    assert ls._CACHE_INVENTAIRE["page"] == 1

    # « Redémarrage » : cache mémoire vierge, on relit la BDD
    monkeypatch.setattr(ls, "_CACHE_INVENTAIRE",
                        {"ts": 0.0, "results": [], "page": 0, "total": 0,
                         "complet": False})
    ls._charger_curseur()
    assert ls._CACHE_INVENTAIRE["page"] == 1, "le curseur doit venir de la BDD"
    assert ls._CACHE_INVENTAIRE["total"] == 471


def test_curseur_reboucle_quand_l_inventaire_est_complet(fake_db, monkeypatch):
    """Inventaire complet → curseur remis à 0 : le prochain tour refait un cycle."""
    from sentinelle.modules.lancements import launch_service as ls

    _fake_pages(monkeypatch, ls, total=250)          # 3 pages
    _gauge(monkeypatch, ls, limite=15, utilise=0)

    # 1 page par passage : il faut trois passages pour couvrir 250.
    assert len(ls.fetch_inventaire()) == 100
    ls._CACHE_INVENTAIRE["ts"] = 0.0
    assert len(ls.fetch_inventaire()) == 200
    ls._CACHE_INVENTAIRE["ts"] = 0.0
    assert len(ls.fetch_inventaire()) == 250
    assert ls._CACHE_INVENTAIRE["page"] == 0, "on reboucle pour rester frais"
    assert ls._CACHE_INVENTAIRE["complet"] is True


# ── Inventaire complet : plus UNE requête LL2 avant 6 h (demande 03/10) ──

def test_inventaire_complet_ne_consomme_plus_ll2_avant_6h(fake_db, monkeypatch):
    """Une fois les 471 récupérés, l'inventaire ne coûte PLUS rien.

    AVANT le 03/10, `INVENTAIRE_TTL_S = 6 * 3600` était DÉFINI mais
    JAMAIS UTILISÉ : la repagination repartait de la page 1 à chaque
    cycle (constaté en prod : « page 1/5 », « page 2/5 », « page 1/5 »),
    soit 1 à 4 requêtes LL2 par cycle pour rien. Ce test verrouille
    que le TTL est enfin branché.
    """
    from sentinelle.modules.lancements import launch_service as ls

    offsets = _fake_pages(monkeypatch, ls, total=250)   # 3 pages
    _gauge(monkeypatch, ls, limite=15, utilise=0)

    # Trois passages = couverture complète (1 page par passage, 03/10).
    for _ in range(3):
        ls._CACHE_INVENTAIRE["ts"] = 0.0
        ls.fetch_inventaire()
    assert ls._CACHE_INVENTAIRE["complet"] is True
    assert len(ls._CACHE_INVENTAIRE["results"]) == 250

    # Inventaire complet et frais : le cycle suivant ne touche PAS LL2.
    offsets.clear()
    ls._CACHE_INVENTAIRE["ts"] = time.time()
    assert len(ls.fetch_inventaire()) == 250, "le cache répond"
    assert offsets == [], "aucune requête LL2 tant que le TTL de 6 h tient"

    # TTL dépassé → on repasse une page (pour repérer les nouveaux tirs).
    ls._CACHE_INVENTAIRE["ts"] = time.time() - (ls.INVENTAIRE_TTL_S + 1)
    ls.fetch_inventaire()
    assert offsets == [0], "le TTL expiré redonne la main à la repagination"


def test_le_curseur_est_persiste_meme_cycle_starve(fake_db, monkeypatch):
    """Jauge à sec → le curseur est ÉCRIT quand même.

    AVANT : `_sauver_curseur` n'était appelé qu'en fin de passage
    réussi. Un cycle affamé ne laissait donc aucune trace, et le
    redémarrage suivant repartait de la page 1 — c'est exactement ce
    qu'on a vu en prod le 02/10 (22h30 page 2/5, 22h40 page 1/5).
    """
    from sentinelle.modules.lancements import launch_service as ls

    offsets = _fake_pages(monkeypatch, ls, total=471)
    _gauge(monkeypatch, ls, limite=15, utilise=0)
    ls.fetch_inventaire()
    assert ls._CACHE_INVENTAIRE["page"] == 1

    # Cycle suivant : jauge à sec (solde 0) → AUCUNE requête, et le
    # cache servi tel quel.
    ls._CACHE_INVENTAIRE["ts"] = 0.0
    offsets.clear()
    _gauge(monkeypatch, ls, limite=15, utilise=15)   # solde 0
    assert len(ls.fetch_inventaire()) == 100, "le cache alimente le cycle"
    assert offsets == [], "aucune requête de données quand le solde est à sec"

    # …mais le curseur reste relisible après un « redémarrage ».
    monkeypatch.setattr(ls, "_CACHE_INVENTAIRE",
                        {"ts": 0.0, "results": [], "page": 0, "total": 0,
                         "complet": False})
    ls._charger_curseur()
    assert ls._CACHE_INVENTAIRE["page"] == 1, "le curseur survit au cycle à sec"


def test_echec_de_sauvegarde_du_curseur_est_visible(fake_db, monkeypatch, caplog):
    """L'échec est logué en WARNING, pas en DEBUG.

    C'est la raison pour laquelle la ligne `ll2_inventaire` manquait en
    base sans que rien ne le dise (03/10) : `logger.debug` est invisible
    au niveau de log du service, l'incident passait totalement inaperçu.
    """
    import logging

    from sentinelle.core import database as db
    from sentinelle.modules.lancements import launch_service as ls

    def _boom(*a, **k):
        raise RuntimeError("BDD indisponible")

    monkeypatch.setattr(db, "sauvegarder_state", _boom)
    with caplog.at_level(logging.WARNING,
                         logger="sentinelle.modules.lancements.launch_service"):
        ls._sauver_curseur(3, 471)

    assert any("NON sauvegard" in r.message for r in caplog.records), (
        "l'échec de sauvegarde doit être visible dans les logs du service"
    )
    assert ls._CACHE_INVENTAIRE["page"] == 3, "le cache mémoire reste à jour"


def test_la_tolerance_absorbe_le_decalage_du_tick(fake_db, monkeypatch):
    """Le tick suivant doit passer malgré le décalage de traitement.

    Mesuré en prod le 03/10 : le tick part à HH:MM:00, mais le cycle
    n'est complet que 3 s plus tard (éphémérides, BDD) ; la porte
    `cycle_jusqua` s'ouvre donc à HH:MM:03 alors que le tick suivant est
    à HH+10:00:00. Sans tolérance il est refusé : 4 ticks sautés
    sur 6, donc une requête LL2 toutes les 20 min au lieu de 10.
    """
    import time as _t

    from sentinelle.modules.lancements import launch_service as ls

    ll2_etat = {"prochain_acces": 0.0, "cycle_jusqua": 0.0,
                "throttle_jusqua": 0.0, "dernier_acces": 0.0}
    monkeypatch.setattr(ls, "_LL2_ETAT", ll2_etat)

    assert ls._ll2_autorise() is True
    ls._marquer_acces_ll2()
    assert ls._ll2_autorise() is False, "immédiatement après : porte fermée"

    # On se place à l'instant du tick suivant : la porte s'ouvre 3 s
    # plus tard (l'appel précédent a été traité 3 s en retard).
    ll2_etat["cycle_jusqua"] = _t.time() + 3
    assert ls._ll2_autorise() is True, (
        "le tick suivant doit passer malgré les quelques secondes de "
        "traitement qui décalent l'appel réel"
    )

    # La tolérance ne doit pas devenir une porte de sortie : 5 min
    # d'avance, c'est un vrai appel trop rapproché → refusé.
    ll2_etat["cycle_jusqua"] = _t.time() + 300
    assert ls._ll2_autorise() is False, "5 min d'avance doivent être refusées"


def test_le_seuil_de_la_tolerance_est_documented():
    from sentinelle.modules.lancements import launch_service as ls

    assert ls.LL2_TOLERANCE_S < ls.LL2_INTERVAL_MIN * 60
    # Au pire (tick systématiquement en avance de la tolérance), la
    # cadence reste dans le quota officiel de 15 req/h.
    req_h = 3600 / (ls.LL2_INTERVAL_MIN * 60 - ls.LL2_TOLERANCE_S)
    assert req_h <= 15, f"{req_h:.1f} req/h dépassent le quota LL2"


# ── 4. La RAISON du report (retour 08/10) ─────────────────────────

def test_derniere_update_prend_le_commentaire_avec_raison():
    """« Delayed to NET October 10 » → gardé ; « Added launch » → ignoré."""
    from sentinelle.modules.lancements.launch_service import _derniere_update_comment

    launch = _ll2_launch(updates=[
        {"comment": "Adding launch.", "created_on": "2026-09-19T00:00:00Z"},
        {"comment": "Now targeting Sep 30 at 16:00 UTC", "created_on": "2026-09-20T00:00:00Z"},
        {"comment": "Delayed to NET October 10 due to range conflict.", "created_on": "2026-09-21T00:00:00Z"},
    ])
    assert _derniere_update_comment(launch) == "Delayed to NET October 10 due to range conflict."


def test_derniere_update_ignore_les_net_vagues():
    """« NET March 2025 » ne dit PAS de raison → None (pas de champ inventé)."""
    from sentinelle.modules.lancements.launch_service import _derniere_update_comment

    launch = _ll2_launch(updates=[
        {"comment": "Adding launch", "created_on": "2022-05-27T00:00:00Z"},
        {"comment": "NET late 2024.", "created_on": "2024-09-08T00:00:00Z"},
        {"comment": "NET March 2025.", "created_on": "2024-12-02T00:00:00Z"},
    ])
    # « NET March 2025 » seul : pas de mot-clé de raison → None
    assert _derniere_update_comment(launch) is None


def test_derniere_update_renvoi_none_sans_updates():
    from sentinelle.modules.lancements.launch_service import _derniere_update_comment

    assert _derniere_update_comment(_ll2_launch()) is None
    assert _derniere_update_comment(_ll2_launch(updates=[])) is None


def test_normaliser_expose_derniere_update():
    from sentinelle.modules.lancements.launch_service import normaliser

    launch = _ll2_launch(updates=[
        {"comment": "Scrubbed due to weather at the pad.", "created_on": "2026-10-07T00:00:00Z"},
    ])
    l = normaliser(launch)
    assert l["derniere_update"] == "Scrubbed due to weather at the pad."


def test_reason_mots_cles_meteo_et_moteur():
    from sentinelle.modules.lancements.launch_service import _MOTS_RAISON_REPORT

    for phrase in (
        "Scrubbed due to weather.",
        "Stand down due to an engine issue during static fire.",
        "Delayed by helium leak in the second stage.",
        "Launch postponed to await range availability.",
        "Reporté — météo défavorable.",
    ):
        assert _MOTS_RAISON_REPORT.search(phrase), phrase
    for phrase in ("Adding launch.", "NET October.", "Payload and vehicle uncertain."):
        assert not _MOTS_RAISON_REPORT.search(phrase), phrase


def test_message_de_report_porte_la_raison(fake_db, monkeypatch):
    """Un tir repoussé avec un commentaire LL2 « Delayed … weather » →
    la fiche REPORT contient le champ « Raison du report »."""
    from sentinelle.modules.lancements import launch_service as ls
    from sentinelle.modules.lancements.launch_service import construire_embed, normaliser

    monkeypatch.setattr(ls, "_envoyer_embed", lambda *a, **k: True)
    monkeypatch.setattr(ls, "fetch_inventaire", lambda *a, **k: [])

    launch = _ll2_launch(
        net=_dans(10),
        updates=[
            {"comment": "Adding launch.", "created_on": "2026-09-01T00:00:00Z"},
            {"comment": "Scrubbed due to weather; new target TBD.", "created_on": "2026-10-07T00:00:00Z"},
        ],
    )
    monkeypatch.setattr(ls, "fetch_lancements", lambda limit=30, timeout=30: [launch])
    ls.run_lancements()

    # Le tir glisse → fiche de report : le champ « Raison du report »
    # doit être DANS l'embed (test au niveau construire_embed, le cycle
    # complet dépend du glissement LL2 qui est simulé ci-dessous).
    l = normaliser(launch)
    l["report_raison"] = (
        (l.get("hold_reason") or "").strip()
        or (l.get("derniere_update") or "").strip()
    )
    d = construire_embed(l, palier=None, report_de="2026-10-05T14:32:00Z")
    labels = [f["name"] for f in d["fields"]]
    assert any(x.endswith("Raison du report") for x in labels)
    valeurs = [f["value"] for f in d["fields"] if f["name"].endswith("Raison du report")]
    assert "weather" in valeurs[0]


def test_report_sans_raison_connue_n_invente_rien(fake_db, monkeypatch):
    """Aucun holdreason, aucun commentaire qualifié → PAS de champ
    « Raison du report » (on n'invente pas une raison)."""
    from sentinelle.modules.lancements import launch_service as ls
    from sentinelle.modules.lancements.launch_service import construire_embed, normaliser

    launch = _ll2_launch(net=_dans(10), updates=[
        {"comment": "NET March 2025.", "created_on": "2024-12-02T00:00:00Z"},
    ])
    l = normaliser(launch)
    assert not l.get("derniere_update")
    # le code de report : raison = hold_reason or derniere_update → vide
    raison = (l.get("hold_reason") or "").strip() or (l.get("derniere_update") or "").strip()
    assert raison == ""
    if raison:
        l["report_raison"] = raison
    d = construire_embed(l, palier=None, report_de="2026-10-05T14:32:00Z")
    labels = [f["name"] for f in d["fields"]]
    assert not any(x.endswith("Raison du report") for x in labels)
