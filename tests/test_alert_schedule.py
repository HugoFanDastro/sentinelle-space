"""Paliers de rappel (``alert_schedule``) — base SQLite jetable.

Ancien script manuel exécuté pendant la collecte pytest : il écrivait dans
la base réelle. Les assertions sont conservées (création de trois paliers,
sélection de celui qui est dû, marquage, suppression) et isolées par la
fixture ``_bdd_jetable`` de ``conftest``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sentinelle.core import database as db


def test_paliers_crees_filtres_marques_puis_supprimes():
    event_id = db.creer_event(
        categorie="lancement",
        sous_categorie="SpaceX",
        titre="Test paliers",
        date_evenement="2026-10-15T14:30:00+00:00",
    )
    maintenant = datetime.now(timezone.utc)
    paliers = [
        ("7j", (maintenant - timedelta(days=1)).isoformat()),
        ("1j", (maintenant + timedelta(days=5)).isoformat()),
        ("T-15min", (maintenant + timedelta(days=6)).isoformat()),
    ]

    ids = db.creer_paliers_multiples(event_id, paliers)
    assert len(ids) == 3
    assert len(set(ids)) == 3

    tous = db.get_paliers_par_event(event_id)
    assert len(tous) == 3
    assert {p["palier"] for p in tous} == {"7j", "1j", "T-15min"}
    assert all(p["envoye"] == 0 for p in tous)

    a_envoyer = db.get_paliers_a_envoyer(maintenant.isoformat())
    assert [p["id"] for p in a_envoyer] == [ids[0]]
    assert a_envoyer[0]["palier"] == "7j"

    db.marquer_palier_envoye(ids[0])
    apres = db.get_paliers_par_event(event_id)
    marque = next(p for p in apres if p["id"] == ids[0])
    assert marque["envoye"] == 1
    assert db.get_paliers_a_envoyer(maintenant.isoformat()) == []

    db.supprimer_paliers_par_event(event_id)
    assert db.get_paliers_par_event(event_id) == []

    db.supprimer_event(event_id)
    assert db.get_event(event_id) is None
