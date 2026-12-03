"""P01 — transition APOD NASA (26/11/2026).

Contexte officiel (api.nasa.gov) : « The APOD API has been updated. It now
returns information from science.nasa.gov/wp-json/wp/v2/apod-basic. The
legacy APOD API will be archived on December 1, 2026. »

WordPress est déjà la source primaire sans clé. Ce lot rend NASA_API_KEY
optionnelle au démarrage et coupe proprement le repli legacy :
  - clé absente          → aucune requête api.nasa.gov ;
  - clé refusée (401/403) ou endpoint explicitement disparu (410) → repli
    coupé pour le processus, sans le retenter à chaque cycle de 15 min ;
  - un 404 (date pas encore publiée) ne coupe PAS le repli ;
  - date d'archivage atteinte (01/12/2026) → aucune requête, même avec
    une clé encore présente dans le .env.

Les garanties APOD (français ou rien, retries bornés, date épinglée,
anti-doublon, archivage, diffusion publique) ne sont pas touchées : les
tests historiques de tests/test_apod*.py restent la référence.
"""

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from sentinelle.core import autocheck as ac
from sentinelle.core.config import Config
from sentinelle.modules.apod import apod_service as svc


WEBHOOKS = (
    "lancements", "missions", "exoplanetes", "cosmos_violent", "cometes",
    "meteores", "eclipses", "transits", "aurores", "geocroiseurs",
    "apod", "ciel_du_jour", "anecdotes", "logs",
)


@pytest.fixture(autouse=True)
def _etat_propre():
    """Cache WordPress et verrou de repli neufs pour chaque test."""
    svc.reset_cache()
    svc.reset_etat_repli()
    yield
    svc.reset_cache()
    svc.reset_etat_repli()


def _config_sans_nasa(monkeypatch):
    """Config fraîche sans NASA_API_KEY, avec Gemini + 14 webhooks."""
    for k in list(os.environ):
        if k.startswith(("WEBHOOK_", "NASA_API_KEY", "GEMINI_API_KEY")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in WEBHOOKS:
        monkeypatch.setenv(
            f"WEBHOOK_{nom.upper()}", "https://discord.com/api/webhooks/x/y"
        )
    fresh = object.__new__(Config)
    fresh._load()
    return fresh


def _post_wp(date="2026-11-26", titre="Eye in the Sky"):
    return {
        "date": date,
        "title": titre,
        "media_type": "image",
        "hdurl": "https://assets.science.nasa.gov/x/apod.png",
        "permalink": "https://science.nasa.gov/image-article/apod-2026-november-26/",
        "explanation": "<p>Explanation: A fine image.</p>",
    }


def _reponse(json_value, status=200):
    r = MagicMock(status_code=status)
    r.raise_for_status.return_value = None
    r.json.return_value = json_value
    return r


def _http_error(status):
    err = requests.exceptions.HTTPError(f"{status} Client Error")
    err.response = SimpleNamespace(status_code=status)
    return err


def _avant_archivage(monkeypatch):
    monkeypatch.setattr(
        svc,
        "_maintenant_utc",
        lambda: datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc),
    )


# ── Démarrage : la clé NASA n'est plus bloquante ────────────────────────

def test_autocheck_sans_nasa_api_key_demarre(monkeypatch):
    """P01 : sans NASA_API_KEY, l'auto-check passe (WordPress suffit)."""
    fresh = _config_sans_nasa(monkeypatch)
    assert fresh.NASA_API_KEY is None

    ok, problemes = ac.executer_autocheck(fresh)

    assert ok is True
    assert not any("NASA_API_KEY" in p for p in problemes)


def test_autocheck_avec_nasa_api_key_presente(monkeypatch):
    """Régression : une clé présente ne change rien au démarrage."""
    fresh = _config_sans_nasa(monkeypatch)
    fresh.NASA_API_KEY = "x"

    ok, problemes = ac.executer_autocheck(fresh)

    assert ok is True
    assert problemes == []


def test_validate_sans_nasa_api_key(monkeypatch):
    """P01 : validate() ne réclame plus la clé NASA."""
    fresh = _config_sans_nasa(monkeypatch)
    assert fresh.validate() is True


# ── Source primaire WordPress ──────────────────────────────────────────

def test_wordpress_repond_sans_cle_sans_appel_legacy(monkeypatch):
    """Sans clé, WordPress sert l'APOD : une seule requête, aucune legacy."""
    monkeypatch.delenv("NASA_API_KEY", raising=False)

    with patch.object(
        svc.requests, "get", return_value=_reponse([_post_wp()])
    ) as mock_get:
        data = asyncio.run(svc.fetch_apod("2026-11-26"))

    assert data["title"] == "Eye in the Sky"
    assert mock_get.call_count == 1
    assert "science.nasa.gov" in mock_get.call_args.args[0]
    assert svc.DERNIERE_ERREUR_API is None


def test_wordpress_muet_sans_cle_aucune_requete_legacy(monkeypatch):
    """Sans clé, WordPress muet ne doit PAS déclencher api.nasa.gov."""
    monkeypatch.delenv("NASA_API_KEY", raising=False)
    wp = MagicMock(status_code=503)
    wp.raise_for_status.side_effect = _http_error(503)

    with patch.object(svc.requests, "get", return_value=wp) as mock_get:
        data = asyncio.run(svc.fetch_apod("2026-11-26"))

    assert data is None
    assert mock_get.call_count == 1
    assert "api.nasa.gov" not in mock_get.call_args.args[0]
    assert "NASA_API_KEY absente" in svc.DERNIERE_ERREUR_API


# ── Repli legacy : disponible avant l'archivage ───────────────────────

def test_wordpress_muet_avec_cle_repli_legacy_disponible(monkeypatch):
    """Avec clé et avant le 01/12, le repli legacy reste le filet."""
    monkeypatch.setenv("NASA_API_KEY", "cle-test")
    _avant_archivage(monkeypatch)
    wp = MagicMock()
    wp.raise_for_status.side_effect = _http_error(503)
    legacy = _reponse({
        "date": "2026-11-26",
        "title": "Legacy OK",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2611/legacy.jpg",
    })

    with patch.object(
        svc.requests, "get", side_effect=[wp, legacy]
    ) as mock_get:
        data = asyncio.run(svc.fetch_apod("2026-11-26"))

    assert data["title"] == "Legacy OK"
    assert mock_get.call_count == 2
    assert "api.nasa.gov" in mock_get.call_args_list[1].args[0]
    assert mock_get.call_args_list[1].kwargs["params"]["api_key"] == "cle-test"


@pytest.mark.parametrize(
    "moment, appels_attendus",
    [
        (datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc), 2),
        (datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc), 1),
    ],
)
def test_frontiere_archivage_legacy(monkeypatch, moment, appels_attendus):
    """Le repli bascule exactement au 01/12/2026 00:00 UTC."""
    monkeypatch.setenv("NASA_API_KEY", "cle-test")
    monkeypatch.setattr(svc, "_maintenant_utc", lambda: moment)
    wp = MagicMock()
    wp.raise_for_status.side_effect = _http_error(503)
    legacy = _reponse({
        "date": "2026-11-30",
        "title": "Legacy OK",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2611/legacy.jpg",
    })

    with patch.object(
        svc.requests, "get", side_effect=[wp, legacy]
    ) as mock_get:
        data = asyncio.run(svc.fetch_apod("2026-11-30"))

    assert mock_get.call_count == appels_attendus
    if appels_attendus == 2:
        assert data["title"] == "Legacy OK"
    else:
        assert data is None
        assert "archivée" in svc.DERNIERE_ERREUR_API


# ── Repli legacy : indisponible / inutile ─────────────────────────────

@pytest.mark.parametrize("status", [401, 403, 410])
def test_cle_refusee_ou_endpoint_disparu_desactive_le_repli(monkeypatch, status):
    """Une clé refusée ou un endpoint archivé coupe le repli pour le processus."""
    monkeypatch.setenv("NASA_API_KEY", "cle-test")
    _avant_archivage(monkeypatch)
    wp1 = MagicMock()
    wp1.raise_for_status.side_effect = _http_error(503)
    legacy = MagicMock(status_code=status)
    legacy.raise_for_status.side_effect = _http_error(status)
    wp2 = MagicMock()
    wp2.raise_for_status.side_effect = _http_error(503)

    with patch.object(
        svc.requests, "get", side_effect=[wp1, legacy, wp2]
    ) as mock_get:
        assert asyncio.run(svc.fetch_apod("2026-11-26")) is None
        assert asyncio.run(svc.fetch_apod("2026-11-26")) is None

    urls = [appel.args[0] for appel in mock_get.call_args_list]
    assert sum("api.nasa.gov" in u for u in urls) == 1
    assert "déjà désactivé" in svc.DERNIERE_ERREUR_API


def test_404_de_date_non_publiee_ne_desactive_pas_le_repli(monkeypatch):
    """404 = souvent « date pas encore publiée » : le repli doit rester ouvert."""
    monkeypatch.setenv("NASA_API_KEY", "cle-test")
    _avant_archivage(monkeypatch)
    wp1 = MagicMock()
    wp1.raise_for_status.side_effect = _http_error(503)
    legacy_404 = MagicMock(status_code=404)
    legacy_404.raise_for_status.side_effect = _http_error(404)
    wp2 = MagicMock()
    wp2.raise_for_status.side_effect = _http_error(503)
    legacy_ok = _reponse({
        "date": "2026-11-27",
        "title": "Publié plus tard",
        "media_type": "image",
        "url": "https://apod.nasa.gov/apod/image/2611/late.jpg",
    })

    with patch.object(
        svc.requests, "get",
        side_effect=[wp1, legacy_404, wp2, legacy_ok],
    ) as mock_get:
        assert asyncio.run(svc.fetch_apod("2026-11-27")) is None
        data = asyncio.run(svc.fetch_apod("2026-11-27"))

    assert data["title"] == "Publié plus tard"
    urls = [appel.args[0] for appel in mock_get.call_args_list]
    assert sum("api.nasa.gov" in u for u in urls) == 2


def test_erreur_http_ne_logue_jamais_la_cle_nasa(monkeypatch, caplog):
    """Une erreur HTTP contenant la clé ne doit ni logger ni alerter la clé."""
    key = "cle-nasa-secrete-123456"
    monkeypatch.setenv("NASA_API_KEY", key)
    _avant_archivage(monkeypatch)
    wp = MagicMock()
    wp.raise_for_status.side_effect = _http_error(503)
    legacy = MagicMock(status_code=403)
    legacy.raise_for_status.side_effect = requests.exceptions.HTTPError(
        f"403 Forbidden: clé {key} refusée (api_key={key})"
    )
    caplog.set_level("ERROR")

    with patch.object(svc.requests, "get", side_effect=[wp, legacy]):
        assert asyncio.run(svc.fetch_apod("2026-11-26")) is None

    assert key not in (svc.DERNIERE_ERREUR_API or "")
    assert key not in caplog.text


def test_erreur_reseau_ne_logue_jamais_la_cle_nasa(monkeypatch, caplog):
    """Une ConnectionError contenant la clé ne doit pas la faire fuiter."""
    key = "cle-nasa-secrete-123456"
    monkeypatch.setenv("NASA_API_KEY", key)
    _avant_archivage(monkeypatch)
    wp = MagicMock()
    wp.raise_for_status.side_effect = _http_error(503)
    legacy = MagicMock(status_code=200)
    legacy.raise_for_status.side_effect = requests.exceptions.ConnectionError(
        f"Connexion interrompue pour la clé {key}"
    )
    caplog.set_level("ERROR")

    with patch.object(svc.requests, "get", side_effect=[wp, legacy]):
        assert asyncio.run(svc.fetch_apod("2026-11-26")) is None

    assert key not in (svc.DERNIERE_ERREUR_API or "")
    assert key not in caplog.text


def test_legacy_degrade_reste_un_echec_exploitable(monkeypatch):
    """Le repli peut encore répondre 200 avec la page générique : {} (échec)."""
    monkeypatch.setenv("NASA_API_KEY", "cle-test")
    _avant_archivage(monkeypatch)
    wp = MagicMock()
    wp.raise_for_status.side_effect = _http_error(503)
    degrade = _reponse({
        "date": "2026-11-26",
        "title": "NASA Science",
        "media_type": "image",
        "url": "https://science.nasa.gov/nasa-logo@2x.png",
    })

    with patch.object(svc.requests, "get", side_effect=[wp, degrade]):
        assert asyncio.run(svc.fetch_apod("2026-11-26")) == {}
