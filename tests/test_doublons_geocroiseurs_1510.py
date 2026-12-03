"""
Sentinelle Spatiale · Les géocroiseurs annoncés DEUX fois à deux heures
différentes (#géocroiseurs, retour 15/10)

Spec HMAC : « Normalement c'est juste une alerte de détection, puis
celle à T-15min, c'est tout ! »

Constat réel en BDD le 15/10 :
- 2026 TP6 = 5 events distincts (publiés 4 fois entre le 12/10 et le
  14/10) ;
- 2026 TG9 = 3 events, chacun annoncé 2 fois à deux heures différentes.

Cause racine : l'external_id incluait le JD de l'approche
(`DES|2461328.500814924`) ; CNEOS raffine ce JD à chaque relevé
orbitaire (millisecondes près : …500814924 → …500814789 → …500804286),
donc le MÊME passage redevait « nouveau » à chaque cycle → un event +
une annonce à chaque fois.

Fix : la clé est la DÉSIGNATION + le JOUR de passage (`cd` est stable à
la minute, tronqué au jour). Un relevé qui déplace le passage de
quelques minutes reste le même event. Deux passages réels du même
objet à des dates différentes restent distinguables (la clé inclut le
jour), et un deuxième event « historique » pour la même journée ne se
repose pas.

Le T-15min reste l'unique rappel (PALIERS_GEO) : détection, puis
T-15min, c'est tout.
"""

from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def fake_db(monkeypatch, tmp_path):
    import sentinelle.core.database as database

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test_doublon_jd.db")
    database.appliquer_migrations()
    yield database


def test_jd_raffine_ne_reprovoque_plus_l_annonce(fake_db, monkeypatch):
    """Le grief exact : CNEOS rafraîchit le JD entre deux cycles → le
    même passage doit rester LE MÊME event (une seule détection + un
    T-15min), jamais une nouvelle annonce à une autre heure."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    passage = datetime.now(timezone.utc) + timedelta(days=3)
    cd = passage.strftime("%Y-%b-%d %H:%M")
    # Deux « relevés » du MÊME passage : le JD se raffine (dernières
    # décimales changent), le cd reste identique à la minute.
    relevé_1 = {"des": "2026 TP6", "orbit_id": "6", "jd": "2461328.500814924",
                "cd": cd, "dist": "0.00146363563551003",
                "dist_min": "0.00146279910488503",
                "dist_max": "0.0014644721355753",
                "v_rel": "10.286", "v_inf": "10.107",
                "t_sigma_f": "< 00:01", "h": "27.259"}
    relevé_2 = dict(relevé_1, jd="2461328.500804286")   # jd raffiné
    monkeypatch.setattr(gs, "_envoyer", lambda payload, eid, palier="approche": True)
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)

    # Cycle 1 : détection
    monkeypatch.setattr(gs, "fetch_approches", lambda a, b, timeout=30: [relevé_1])
    assert gs.run_geocroiseurs() == 1

    # Cycle 2 (2 h plus tard, jd raffiné) : RIEN — c'est le même passage
    monkeypatch.setattr(gs, "fetch_approches", lambda a, b, timeout=30: [relevé_2])
    assert gs.run_geocroiseurs() == 0

    # Exactement UN event pour l'objet
    events = fake_db.get_events_par_categorie("geocroiseurs")
    assert [e["titre"] for e in events] == ["2026 TP6"]


def test_doublon_deja_en_bdd_ancien_format_ne_repart_pas(fake_db, monkeypatch):
    """Repli pour la BDD polluée : un event créé sous l'ancien format
    (DES|jd) pour la même journée bloque la re-création — la fiche
    historique ne repart pas pour le même passage."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    passage = datetime.now(timezone.utc) + timedelta(days=2)
    cd = passage.strftime("%Y-%b-%d %H:%M")
    jour = passage.strftime("%Y-%m-%d")
    relevé = {"des": "2026 TG9", "orbit_id": "4",
              "jd": "2461327.706977297", "cd": cd,
              "dist": "0.0015237", "dist_min": "0.0015222",
              "dist_max": "0.0015251", "v_rel": "11.66", "v_inf": "11.51",
              "t_sigma_f": "< 00:01", "h": "27.27"}
    # Event « historique » créé à l'ANCIEN format (jd dans la clé)
    fake_db.creer_event(
        categorie="geocroiseurs", titre="2026 TG9",
        sous_categorie="approche_proche", description=None,
        date_evenement=datetime.fromisoformat(
            passage.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        ),
        statut="a_venir", donnees_brutes={}, source="cneos",
        external_id=f"2026 TG9|2461327.706977297",
    )
    monkeypatch.setattr(gs, "_envoyer", lambda payload, eid, palier="approche": True)
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)
    monkeypatch.setattr(gs, "fetch_approches", lambda a, b, timeout=30: [relevé])

    # Le passage du même jour ne repart PAS (le doublon est bloqué)
    assert gs.run_geocroiseurs() == 0
    events = fake_db.get_events_par_categorie("geocroiseurs")
    assert len(events) == 1   # toujours l'ancien event seul


def test_deux_passages_differents_reposent_leur_annonce(fake_db, monkeypatch):
    """Deux passages RÉELS du même objet à des jours différents restent
    deux events distincts (c'est un vrai événement astrononomique, pas
    un raffinement)."""
    from sentinelle.modules.geocroiseurs import geo_service as gs

    p1 = datetime.now(timezone.utc) + timedelta(days=3)
    p2 = datetime.now(timezone.utc) + timedelta(days=10)
    def _relevé(passage, jd):
        return {"des": "2026 VN4", "orbit_id": "1", "jd": jd,
                "cd": passage.strftime("%Y-%b-%d %H:%M"),
                "dist": "0.002", "dist_min": "0.0019", "dist_max": "0.0021",
                "v_rel": "9.0", "v_inf": "8.9", "t_sigma_f": "< 00:01",
                "h": "26.5"}
    monkeypatch.setattr(gs, "_envoyer", lambda payload, eid, palier="approche": True)
    monkeypatch.setattr(gs, "fetch_sbdb", lambda des, timeout=30: None)

    monkeypatch.setattr(
        gs, "fetch_approches",
        lambda a, b, timeout=30: [_relevé(p1, "2461330.51"), _relevé(p2, "2461337.42")]
    )
    assert gs.run_geocroiseurs() == 2   # deux détections légitimes

    # Les deux events existent, avec des clés à jour différents
    events = fake_db.get_events_par_categorie("geocroiseurs")
    cles = sorted(e["external_id"] for e in events)
    assert cles == [
        f"2026 VN4|{p1.strftime('%Y-%m-%d')}",
        f"2026 VN4|{p2.strftime('%Y-%m-%d')}",
    ]
