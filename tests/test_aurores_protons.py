"""Tests de la détection directe des protons S1+ (GOES, privé).

Alerte de secours si `alerts.json` ne publie pas d'ALTP : seuil S1 =
10 pfu à >=10 MeV, un seul message par épisode, jamais de doublon avec
un ALTP récent.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from sentinelle.core import database as db
from sentinelle.modules.aurores import aurores_service as aurores


NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


def _mesure(flux: float, t: datetime | None = None) -> dict:
    return {
        "flux_pfu": flux,
        "time_tag": t or datetime(2026, 11, 13, 11, 55, tzinfo=timezone.utc),
        "satellite": 18,
    }


def _row(produit: str, message: str, serial: int = 1) -> dict:
    return {
        "product_id": produit,
        "issue_datetime": "2026-11-13 11:30:00.000",
        "message": (
            f"Space Weather Message Code: {produit}\n"
            f"Serial Number: {serial}\n"
            "Issue Time: 2026 Nov 13 1130 UTC\n\n"
            f"{message}"
        ),
    }


def test_fetch_protons_ne_garde_que_10_mev_et_le_plus_recent(monkeypatch):
    lignes = [
        {"time_tag": "2026-11-13T11:50:00Z", "energy": ">=10 MeV", "flux": 8.0},
        {"time_tag": "2026-11-13T11:55:00Z", "energy": ">=5 MeV", "flux": 150.0},
        {"time_tag": "2026-11-13T11:55:00Z", "energy": ">=10 MeV", "flux": 17.0,
         "satellite": 18},
        {"time_tag": "2026-11-13T11:55:00Z", "energy": ">=10 MeV", "flux": 12.0,
         "satellite": 19},
    ]
    monkeypatch.setattr(
        aurores, "_requete_flux_json_robuste",
        lambda *args, **kwargs: lignes,
    )

    mesure = aurores.fetch_protons_goes()

    assert mesure is not None
    assert mesure["flux_pfu"] == 17.0
    assert mesure["time_tag"] == datetime(2026, 11, 13, 11, 55, tzinfo=timezone.utc)


def test_fetch_protons_sans_mesure_retourne_none(monkeypatch):
    monkeypatch.setattr(
        aurores, "_requete_flux_json_robuste",
        lambda *args, **kwargs: [],
    )
    assert aurores.fetch_protons_goes() is None


def test_echelle_protons_s1_a_s5():
    assert aurores._echelle_protons(10.0) == "S1"
    assert aurores._echelle_protons(100.0) == "S2"
    assert aurores._echelle_protons(1000.0) == "S3"
    assert aurores._echelle_protons(10000.0) == "S4"
    assert aurores._echelle_protons(100000.0) == "S5"


def test_alerte_directe_une_fois_et_privee(monkeypatch):
    monkeypatch.setattr(aurores, "fetch_protons_goes", lambda timeout=30: _mesure(42.0))
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_protons_goes(NOW) == 1
    assert envoi.call_count == 1
    payload = envoi.call_args.args[0]
    assert "RADIATION SOLAIRE" in payload["title"]
    assert "42.0 pfu" in payload["fields"][0]["value"]

    event = db.get_event_par_source("swpc", "swpc-protons-20261113T1155")
    assert event is not None
    assert event["donnees_brutes"]["prive_only"] is True
    assert event["donnees_brutes"]["type"] == "swpc_protons"

    assert aurores.traiter_protons_goes(NOW) == 0
    assert envoi.call_count == 1


def test_altp_recent_couvre_l_alerte_directe(monkeypatch):
    db.creer_event(
        categorie="aurores",
        titre="ALTP test",
        date_evenement=NOW.isoformat(),
        source="swpc",
        external_id="swpc-ALTP-42",
    )
    monkeypatch.setattr(aurores, "fetch_protons_goes", lambda timeout=30: _mesure(42.0))
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_protons_goes(NOW) == 0
    envoi.assert_not_called()
    assert db.get_event_par_source("swpc", "swpc-protons-20261113T1155") is None
    etat = aurores._etat_protons()
    assert etat["actif"] is True and etat["source"] == "altp"


def test_fermeture_puis_nouvel_episode(monkeypatch):
    t1 = datetime(2026, 11, 13, 11, 55, tzinfo=timezone.utc)
    t2 = t1 + timedelta(minutes=10)
    t3 = t1 + timedelta(minutes=45)
    t4 = t1 + timedelta(minutes=50)
    courant = {"m": _mesure(12.0, t1)}
    monkeypatch.setattr(aurores, "fetch_protons_goes", lambda timeout=30: courant["m"])
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_protons_goes(t1) == 1
    courant["m"] = _mesure(4.0, t2)
    assert aurores.traiter_protons_goes(t2) == 0
    assert aurores._etat_protons()["actif"] is True

    courant["m"] = _mesure(4.0, t3)
    assert aurores.traiter_protons_goes(t3) == 0
    assert aurores._etat_protons() == {}

    courant["m"] = _mesure(20.0, t4)
    assert aurores.traiter_protons_goes(t4) == 1
    assert envoi.call_count == 2


def test_altp_ignore_si_protons_deja_signales(monkeypatch):
    """Un ALTP publié APRÈS l'alerte directe ne crée pas de doublon."""
    db.sauvegarder_state(
        module=aurores.SWPC_ALERTES_STATE,
        dernier_id_traite=NOW.isoformat(),
        donnees_etat={"amorce": True, "vus": []},
    )
    db.creer_event(
        categorie="aurores",
        titre="Protons GOES test",
        date_evenement=NOW.isoformat(),
        source="swpc",
        external_id="swpc-protons-20261113T1155",
    )
    monkeypatch.setattr(
        aurores, "fetch_swpc_alerts",
        lambda timeout=30: [_row("ALTP", "ALERT: Solar Radiation Storm\n"
                                 "NOAA Scale: S1 - Minor", 42)],
    )
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_alertes_swpc(NOW) == 0
    envoi.assert_not_called()
    assert db.get_event_par_source("swpc", "swpc-ALTP-42") is None
    etat = db.charger_state(aurores.SWPC_ALERTES_STATE)
    assert "swpc-ALTP-42" in etat["donnees_etat"]["vus"]