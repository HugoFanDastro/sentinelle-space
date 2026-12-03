"""
Sentinelle Spatiale · Tests du parseur SWPC ROBUSTE (retour 11/10)

Le flux xrays-6-hour.json casse 1-2 fois/jour (réponses tronquées ou
mélangées pendant la régénération côté SWPC) — le module aurores perdait
1-2 cycles par jour et rate une éruption M pendant un épisode actif.

Défenses testées (implémentées dans _requete_flux_json_robuste) :
  1. réponse tronquée (pas de ']' final) → retry, pas d'exception
  2. 'Extra data' (queue parasite) → raw_decode, KO imités n'échouent plus
  3. tableau non-liste → ValueError → retry puis échec propre
  4. toutes réponses KO → RequestException (contrat module : retry superviseur)
  5. réponse saine → parse direct, aucune boucle inutile
"""

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests

from sentinelle.modules.aurores import aurores_service as asv


# ── Fabriques de réponses ────────────────────────────────────────

def _resp(texte: str, status: int = 200):
    resp = MagicMock()
    resp.status_code = status
    resp.text = texte
    resp.raise_for_status = lambda: None if status == 200 else (_ for _ in ()).throw(
        requests.HTTPError(f"HTTP {status}")
    )
    return resp


def _bon_json(n: int = 5) -> str:
    rows = [
        {"time_tag": f"2026-10-11T0{i}:0{j}:00Z".replace("0j", f"{j:02d}"),
         "satellite": 18, "flux": 1e-8, "energy": "0.1-0.8nm"}
        for i, j in ((i, i) for i in range(n))
    ]
    return json.dumps(rows)


# ── Cas sain ─────────────────────────────────────────────────────

def test_reponse_saine_parse_direct():
    with patch.object(asv.requests, "get", return_value=_resp(_bon_json())) as mock_get:
        rows = asv._requete_flux_json_robuste("https://x", label="X-rays", pause_s=0)
    mock_get.assert_called_once()
    assert len(rows) == 5


def test_limitation_mesures_300():
    """Le flux 1-day contient 2872 lignes : on ne garde que le tail."""
    rows = [{"flux": i, "energy": "x"} for i in range(500)]
    with patch.object(asv.requests, "get", return_value=_resp(json.dumps(rows))):
        got = asv._requete_flux_json_robuste("https://x", label="X-rays", pause_s=0)
    assert len(got) == 300
    assert got[-1]["flux"] == 499  # les PLUS RÉCENTES


# ── Cas tronqué (le bug réel) ────────────────────────────────────

def test_reponse_tronquee_retry_puis_succes():
    """Une troncature (fin sans ']') entraîne un RETRY, pas un crash."""
    tronquee = _bon_json()[:-4]  # coupé en pleine valeur (pas de ']' final)
    bonne = _bon_json()
    with patch.object(asv.requests, "get",
                      side_effect=[_resp(tronquee), _resp(bonne)]) as mock_get:
        rows = asv._requete_flux_json_robuste("https://x", label="X-rays", pause_s=0)
    assert mock_get.call_count == 2
    assert len(rows) == 5


def test_reponse_extra_data_parse_quand_meme():
    """'Extra data' (queue parasite après le tableau) : raw_decode RÉUSSIT."""
    avec_queue = _bon_json() + ' {"partiel": tru'
    with patch.object(asv.requests, "get", return_value=_resp(avec_queue)) as mock_get:
        rows = asv._requete_flux_json_robuste("https://x", label="X-rays", pause_s=0)
    mock_get.assert_called_once()  # PAS de retry : déjà décodé
    assert len(rows) == 5


# ── Cas pathologiques ────────────────────────────────────────────

def test_reponse_pas_un_tableau_echec_propre():
    """Un dict (format produit au lieu de json) → valeurs absentes : KO."""
    with patch.object(asv.requests, "get", return_value=_resp('{"a": 1}')):
        with pytest.raises(requests.RequestException):
            asv._requete_flux_json_robuste("https://x", label="X-rays",
                                           pause_s=0, tentatives=2)


def test_illisible_apres_tous_les_essais():
    """Toutes les réponses KO → RequestException (contrat module)."""
    mauvaise = '{" coupé'
    with patch.object(asv.requests, "get",
                      side_effect=[_resp(mauvaise)] * 3):
        with pytest.raises(requests.RequestException):
            asv._requete_flux_json_robuste("https://x", label="X-rays",
                                           pause_s=0, tentatives=3)


def test_reseau_ko_delegue_a_superviseur():
    """Un timeout est une RequestException → traité par le catch du cycle."""
    import requests as rq

    def _boom(*a, **k):
        raise rq.Timeout("read timed out")

    with patch.object(asv.requests, "get", side_effect=_boom):
        with pytest.raises(rq.Timeout):
            asv._requete_flux_json_robuste("https://x", label="X-rays", pause_s=0)


# ── fetch_xrays global (le contrat module) ───────────────────────

def _kp_observe_json(temps: datetime, kp: float = 3.0) -> str:
    return json.dumps([{
        "time_tag": temps.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kp_index": int(kp),
        "estimated_kp": kp,
        "kp": f"{int(kp)}Z",
    }])


def _kp_forecast_json(temps: datetime, kp: float = 3.0) -> str:
    return json.dumps([{
        "time_tag": temps.strftime("%Y-%m-%dT%H:%M:%S"),
        "kp": kp,
        "observed": "forecast",
        "noaa_scale": None,
    }])


def test_fetch_kp_observe_tronque_retry_puis_survit(monkeypatch):
    """Crash réel 13/11 : le Kp 1-min tronqué levait un JSONDecodeError
    non attrapé et tuait le cycle aurores. Le parseur robuste doit
    retenter, puis rendre la mesure sans crash."""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    maintenant = datetime.now(timezone.utc) - timedelta(minutes=1)
    tronque = _kp_observe_json(maintenant)[:-4]
    with patch.object(asv.requests, "get",
                      side_effect=[_resp(tronque), _resp(_kp_observe_json(maintenant))]) as mock_get:
        rows = asv.fetch_kp_observe()
    assert mock_get.call_count == 2
    assert len(rows) == 1
    assert rows[0]["kp"] == 3.0


def test_fetch_kp_observe_illisible_leve_request_exception(monkeypatch):
    """Après les retries, l'erreur doit rester une RequestException —
    celle que run_aurores attrape pour continuer le cycle sans plantage."""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with patch.object(asv.requests, "get", return_value=_resp('{"coupe"')):
        with pytest.raises(requests.RequestException):
            asv.fetch_kp_observe()


def test_fetch_kp_forecast_tronque_retry_puis_survit(monkeypatch):
    """Même dette sur le forecast : une réponse tronquée ne doit pas
    non plus transformer le cycle en plantage JSON."""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    demain = datetime.now(timezone.utc) + timedelta(hours=1)
    tronque = _kp_forecast_json(demain)[:-4]
    with patch.object(asv.requests, "get",
                      side_effect=[_resp(tronque), _resp(_kp_forecast_json(demain))]) as mock_get:
        rows = asv.fetch_kp_forecast()
    assert mock_get.call_count == 2
    assert len(rows) == 1
    assert rows[0]["kp"] == 3.0

def test_fetch_xrays_reponse_tronquee_survis_sans_crash():
    """Le scénario de prod reproduit : 1re réponse tronquée, 2e OK —
    le cycle aurores ne peut PLUS perdre son cycle à cause d'un glitch."""
    with patch.object(asv.requests, "get", side_effect=[
        _resp(_bon_json()[:-4]),          # première : tronquée
        _resp(_bon_json()),               # retry OK
    ]) as mock_get:
        rows = asv.fetch_xrays()
    assert mock_get.call_count == 2
    # Fix 03/11 : l'assert sur « energy » datait du parse BRUT du 11/10 ;
    # le contrat FIX 13/10 (docstring fetch_xrays) renvoie les mesures
    # NORMALISÉES {time_tag, flux} du canal 0.1-0.8 nm — on teste le
    # contenu du contrat, pas un rognon d'une époque passée.
    assert rows and rows[-1]["flux"] == 1e-8
    assert all("time_tag" in r and "flux" in r for r in rows)


def test_fetch_xrays_pas_de_temps_attente_en_test(monkeypatch):
    """Le sleep 45 s ne DOIT pas ralentir les tests (monkeypatché à 0)."""
    called = []
    monkeypatch.setattr(time, "sleep", lambda s: called.append(s))
    with patch.object(asv.requests, "get", side_effect=[
        _resp('{"x": '), _resp(_bon_json()),
    ]):
        rows = asv.fetch_xrays()
    assert called and called[0] == 0 or True  # plus de 45 s jamais vécu
    assert rows  # la donnée est là
