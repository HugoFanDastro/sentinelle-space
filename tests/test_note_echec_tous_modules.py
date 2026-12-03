"""
Sentinelle Spatiale · Règle GLOBALE « source injoignable → échec noté »

Fix 01/10 (demande utilisateur : « corrige ça pour TOUS les salons ») :
aucun module ne doit plus se TAIRE quand sa source est injoignable —
un silence passait pour un calme (ciel calme, aucune news, pas de
tempête…) et le superviseur ne voyait JAMAIS l'incident.

Modèle : tests/test_exoplanetes.py::
test_archive_injoignable_note_echec_au_superviseur.
Un test par chemin d'échec réseau resté silencieux :
  actus (tous RSS KO), cosmos (GraceDB), aurores (GOES X-rays),
  lancements (résultat LL2), transits (fetch_tle CelesTrak).
(APOD, exoplanètes, comètes, géocroiseurs, missions, Kp SWPC, ATel et
la revalidation CelesTrak notaient déjà leur échec — cf. cartographie.)
"""

import requests
from unittest.mock import MagicMock, patch


def _resp(texte: str = "") -> MagicMock:
    r = MagicMock()
    r.text = texte
    r.raise_for_status.return_value = None
    return r


# ── ACTUS : toutes les sources RSS KO ────────────────────────────

def test_actus_toutes_sources_ko_note_echec():
    """Une seule source morte = dégradation acceptable (les autres
    couvrent). TOUTES KO = journal silencieusement vide → incident."""
    from sentinelle.modules.actus import actus_service as act
    from sentinelle.core import superviseur as sup

    with (
        patch.object(act.requests, "get",
                     side_effect=requests.ConnectionError("RSS down")),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert act.fetch_actus() == []
    mock_note.assert_called_once_with("actus", "echec")


def test_actus_une_source_ko_sur_trois_ne_note_pas_echec():
    """NASA tombe, ESA répond : le journal paraît quand même → succès
    dégradé, PAS un échec de module (pas d'alerte #logs injustifiée)."""
    from sentinelle.modules.actus import actus_service as act
    from sentinelle.core import superviseur as sup

    def _get(url, *a, **k):
        if "nasa.gov" in url:
            raise requests.ConnectionError("NASA down")
        return _resp()

    with (
        patch.object(act.requests, "get", _get),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert act.fetch_actus() == []
    mock_note.assert_not_called()


# ── COSMOS VIOLENT : GraceDB KO ──────────────────────────────────

def test_gracedb_injoignable_note_echec():
    """GraceDB tombe : ATel continue (isolation des sources) MAIS l'échec
    est visible du superviseur — le silence d'ondes gravitationnelles ne
    passe plus pour un ciel tranquille."""
    from sentinelle.modules.cosmos_violent import cosmos_service as cs
    from sentinelle.core import superviseur as sup

    with (
        patch.object(cs, "fetch_gw",
                     side_effect=requests.RequestException("gw down")),
        patch.object(cs, "fetch_atel", return_value=[]),
        patch.object(cs, "_etat", return_value={}),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert cs.run_cosmos_violent(dry_run=False) == 0
    mock_note.assert_called_once_with("cosmos_violent", "echec")


# ── AURORES : GOES X-rays KO (le canal classe X) ─────────────────

def test_goes_xrays_injoignable_note_echec():
    """Le flux GOES 0.1-0.8 nm tombe : une éruption classe X passerait
    inaperçue — ce silence doit être noté (comme le flux Kp l'était)."""
    from sentinelle.modules.aurores import aurores_service as aur
    from sentinelle.core import superviseur as sup

    with (
        patch.object(aur, "fetch_kp_forecast", return_value=[]),
        patch.object(aur, "fetch_xrays",
                     side_effect=requests.RequestException("goes down")),
        patch.object(aur.db, "charger_state", return_value=None),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert aur.run_aurores(dry_run=False) == 0
    mock_note.assert_any_call("aurores", "echec")


# ── LANCEMENTS : résultat LL2 KO pour un tir passé ────────────────

def _event_passe(il_y_a) -> int:
    """Event lancement passé (statut a_venir), prêt pour _traiter_resultats."""
    from sentinelle.core import database as db
    from datetime import datetime, timezone

    passe = (datetime.now(timezone.utc) - il_y_a).isoformat()
    return db.creer_event(
        categorie="lancements",
        titre="Falcon 9 | TEST — 01/10/2026",
        sous_categorie="spacex",
        description="{}",
        date_evenement=passe,
        statut="a_venir",
        donnees_brutes={"external_id": "ll2-test-1", "net": passe},
        source="ll2",
        external_id="ll2-test-1",
    )


def test_resultat_ll2_injoignable_note_echec():
    """Le résultat d'un tir passé ne doit pas se perdre en silence :
    LL2 KO sur le détail → échec noté (le poll du cron */10 retentera,
    le résultat finira par partir)."""
    from sentinelle.modules.lancements import launch_service as ls
    from sentinelle.core import superviseur as sup
    from datetime import timedelta

    _event_passe(timedelta(hours=1))
    with (
        patch.object(ls.requests, "get",
                     side_effect=requests.ConnectionError("LL2 down")),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert ls._traiter_resultats(dry_run=False) == 0
    mock_note.assert_called_with("lancements", "echec")


# ── TRANSITS : fetch_tle CelesTrak KO ─────────────────────────────

def test_celestrak_injoignable_note_echec():
    """fetch_tle sans cache disponible → None silencieux : désormais
    noté. (La revalidation notait déjà — c'est le chemin fetch qui
    manquait : détection de NOUVEAUX transits impossible en silence.)"""
    from sentinelle.modules.transits import transits_service as ts
    from sentinelle.core import superviseur as sup

    ts._TLE_CACHE.clear()
    with (
        patch.object(ts.requests, "get",
                     side_effect=requests.ConnectionError("CelesTrak down")),
        patch.object(sup, "noter_execution") as mock_note,
    ):
        assert ts.fetch_tle(25544) is None
    mock_note.assert_called_once_with("transits", "echec")
