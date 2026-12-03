"""CRUD des événements — base SQLite jetable fournie par ``conftest``.

Ce fichier était un script manuel exécuté à la collecte : il écrivait dans
la base réelle. Il vérifie désormais les mêmes contrats (création, lecture,
mise à jour, filtre par catégorie, suppression) sous forme de tests pytest,
sans jamais toucher la base de production.
"""

from __future__ import annotations

from sentinelle.core import database as db


def test_creation_lecture_mise_a_jour_filtre_et_suppression():
    event_id = db.creer_event(
        categorie="lancement",
        sous_categorie="SpaceX",
        titre="Test Falcon 9 — Starlink",
        description="Lancement de test pour valider le CRUD",
        date_evenement="2026-10-15T14:30:00+00:00",
        donnees_brutes={"fusee": "Falcon 9", "site": "Cap Canaveral"},
    )
    assert event_id > 0

    event = db.get_event(event_id)
    assert event is not None
    assert event["categorie"] == "lancement"
    assert event["sous_categorie"] == "SpaceX"
    assert event["titre"] == "Test Falcon 9 — Starlink"
    assert event["statut"] == "a_venir"
    assert event["date_evenement"] == "2026-10-15T14:30:00+00:00"
    assert event["donnees_brutes"] == {
        "fusee": "Falcon 9",
        "site": "Cap Canaveral",
    }

    db.maj_event(
        event_id,
        statut="reporte",
        date_evenement="2026-10-16T14:30:00+00:00",
    )
    maj = db.get_event(event_id)
    assert maj is not None
    assert maj["statut"] == "reporte"
    assert maj["date_evenement"] == "2026-10-16T14:30:00+00:00"

    liste = db.get_events_par_categorie("lancement")
    assert [e["id"] for e in liste] == [event_id]

    reportes = db.get_events_par_categorie("lancement", statut="reporte")
    assert [e["id"] for e in reportes] == [event_id]

    db.supprimer_event(event_id)
    assert db.get_event(event_id) is None
    assert db.get_events_par_categorie("lancement") == []


def test_recherche_par_source_et_identifiant_externe():
    """L'anti-doublon 1.5.5 repose sur (source, external_id)."""
    event_id = db.creer_event(
        categorie="lancement",
        titre="Mission dédupliquée",
        source="launch-library",
        external_id="ll2|test-001",
    )

    retrouve = db.get_event_par_source("launch-library", "ll2|test-001")
    assert retrouve is not None
    assert retrouve["id"] == event_id

    assert db.get_event_par_source("launch-library", "ll2|absent") is None
    assert db.get_event_par_source("autre-source", "ll2|test-001") is None
