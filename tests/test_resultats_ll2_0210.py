"""
Sentinelle Spatiale · Tests du fix 02/10 — résultats depuis la liste LL2

La nuit du 01 au 02/10 : dès qu'un tir (Falcon Heavy | NROL-97, 03:54 UTC)
venait de passer, chaque cycle */10 ajoutait une requête sur l'endpoint
détail /launch/{id}/ — sévèrement throttlé par LL2 → 429 en cascade, les
retries du superviseur rajoutant des requêtes → boucle « retry → succès →
retry » alertée toute la nuit dans #logs (6h00-8h30 Paris).

Fix : finaliser les résultats DEPUIS LA LISTE /upcoming déjà récupérée
(hide_recent_before=24h → contient les tirs passés avec leur statut, vérifié
en réel : NROL-97 « Launch Successful » dans la liste 3 h après le tir), et
ne garder l'endpoint détail que comme fallback sous backoff 30 min.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests

from sentinelle.core import database as db


def _event_passe(external_id: str = "ll2-fix-1", il_y_a=timedelta(hours=1)) -> int:
    """Event lancement passé (statut a_venir), prêt pour _traiter_resultats."""
    passe = (datetime.now(timezone.utc) - il_y_a).isoformat()
    return db.creer_event(
        categorie="lancements",
        titre="Falcon Heavy | TEST — 02/10/2026",
        sous_categorie="autre",
        description="{}",
        date_evenement=passe,
        statut="a_venir",
        donnees_brutes={"external_id": external_id, "net": passe},
        source="ll2",
        external_id=external_id,
    )


def _entree_liste(external_id: str, statut: str, passe: str) -> dict:
    """Entrée BRUTE de la liste /upcoming (mode detailed), même schéma."""
    return {
        "id": external_id,
        "name": "Falcon Heavy | TEST",
        "net": passe,
        "status": {"abbrev": "Success", "name": statut},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon Heavy"}},
        "mission": {"name": "TEST"},
        "pad": {"name": "LC-39A", "location": {"name": "Kennedy Space Center, FL, USA"}},
    }


def _reponse(payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


def _interdit(*a, **k):
    raise AssertionError(
        "LL2 ne doit PAS être interrogé : le résultat doit venir de la liste"
    )


# ════════════════════════════════════════════════════════════════
# RÉSULTAT DEPUIS LA LISTE — zéro requête supplémentaire
# ════════════════════════════════════════════════════════════════

def test_resultat_finalise_depuis_la_liste_sans_requete(monkeypatch):
    """Le tir passé figure dans la liste du cycle avec un statut FINAL →
    résultat posté et event clôturé SANS AUCUNE requête LL2 (l'endpoint
    détail, throttlé, n'est jamais touché)."""
    from sentinelle.modules.lancements import launch_service as ls

    passe = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    event_id = _event_passe()
    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )
    monkeypatch.setattr(ls.requests, "get", _interdit)

    bruts = [_entree_liste("ll2-fix-1", "Launch Successful", passe)]
    assert ls._traiter_resultats(dry_run=False, bruts=bruts) == 1
    assert envois[-1][0] == "resultat"
    assert "RÉUSSI" in envois[-1][1]["title"].upper()
    assert db.get_event(event_id)["statut"] == "termine"


def test_statut_non_final_depuis_la_liste_ne_coute_rien(monkeypatch):
    """Tir passé dans la liste mais statut non final (« In Flight ») :
    RIEN posté, AUCUNE requête, et surtout AUCUN échec noté au superviseur
    (la nuit du 01→02/10, ces cycles silencieux déclenchaient faux
    « retour à la normale » puis re-429 au cron suivant)."""
    from sentinelle.modules.lancements import launch_service as ls
    from sentinelle.core import superviseur as sup

    passe = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    event_id = _event_passe()
    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )
    monkeypatch.setattr(ls.requests, "get", _interdit)

    bruts = [_entree_liste("ll2-fix-1", "In Flight", passe)]
    with patch.object(sup, "noter_execution") as mock_note:
        assert ls._traiter_resultats(dry_run=False, bruts=bruts) == 0
    mock_note.assert_not_called()
    assert envois == []
    assert db.get_event(event_id)["statut"] == "a_venir"   # retenté plus tard


# ════════════════════════════════════════════════════════════════
# FALLBACK DÉTAIL — backoff 30 min après échec (anti tempête 429)
# ════════════════════════════════════════════════════════════════

def test_fallback_detail_echec_backoff_30min(monkeypatch):
    """Tir ABSENT de la liste → fallback détail. 1er échec (429) :
    échec noté au superviseur + backoff gravé ; au cycle suivant (< 30 min)
    AUCUNE nouvelle requête — la boucle 429 → retry → 429 est brisée."""
    from sentinelle.modules.lancements import launch_service as ls
    from sentinelle.core import superviseur as sup

    _event_passe()
    appels = []

    def _ko(*a, **k):
        appels.append(1)
        raise requests.ConnectionError("429 Client Error: Too Many Requests")

    monkeypatch.setattr(ls.requests, "get", _ko)
    with patch.object(sup, "noter_execution") as mock_note:
        assert ls._traiter_resultats(dry_run=False, bruts=[]) == 0
    assert len(appels) == 1
    mock_note.assert_called_with("lancements", "echec")

    etat = db.charger_state("resultat_check:ll2-fix-1")
    assert etat and (etat.get("donnees_etat") or {}).get("dernier_echec")

    # Cycle suivant, 10 min plus tard : le backoff bloque la requête
    monkeypatch.setattr(ls.requests, "get", _interdit)
    with patch.object(sup, "noter_execution") as mock_note_2:
        assert ls._traiter_resultats(dry_run=False, bruts=[]) == 0
    mock_note_2.assert_not_called()


def test_backoff_expire_le_fallback_reessaie(monkeypatch):
    """Backoff de plus de 30 min → le fallback retente normalement, et un
    succès efface l'état de backoff (retour à la normale)."""
    from sentinelle.modules.lancements import launch_service as ls

    event_id = _event_passe()
    vieux = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
    db.sauvegarder_state(
        "resultat_check:ll2-fix-1", donnees_etat={"dernier_echec": vieux}
    )

    passe = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    detail = _entree_liste("ll2-fix-1", "Launch Successful", passe)
    monkeypatch.setattr(ls.requests, "get", lambda *a, **k: _reponse(detail))
    envois = []
    monkeypatch.setattr(
        ls, "_envoyer_embed",
        lambda cat, payload, event_id, palier: envois.append((palier, payload)) or True,
    )

    assert ls._traiter_resultats(dry_run=False, bruts=[]) == 1
    assert db.get_event(event_id)["statut"] == "termine"
    etat = db.charger_state("resultat_check:ll2-fix-1")
    assert (etat or {}).get("donnees_etat") is None   # backoff levé
