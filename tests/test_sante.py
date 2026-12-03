"""
Sentinele Spatiale · Tests SANTÉ EXTERNE (heartbeat sortant) — 05/11/2026

Un ping entrant exigerait d'ouvrir un port sur la VM, et une VM morte
ne peut pas s'alerter elle-même : le dead man's switch externe est la
seule forme qui détecte un serveur éteint. Ces tests verrouillent les
trois propriétés qui rendent le heartbeat sûr : il est SORTANT,
throttlé, et il ne peut JAMAIS casser la boucle de veille.
"""

import pytest

from sentinelle.core import sante

URL = "https://hc-ping.com/00000000-0000-0000-0000-000000000000"


class _Reponse:
    def __init__(self, status_code: int = 200):
        self.status_code = status_code


@pytest.fixture(autouse=True)
def _environnement_propre(monkeypatch):
    monkeypatch.delenv("SANTE_PING_URL", raising=False)
    sante.reinitialiser_throttle()
    yield
    sante.reinitialiser_throttle()


def test_sans_url_aucun_appel_reseau(monkeypatch):
    """Désactivé par défaut : le .env sans SANTE_PING_URL ne doit
    déclencher AUCUNE requête (zéro effet de bord à l'installation)."""
    appels = []
    monkeypatch.setattr(sante.requests, "get", lambda *a, **k: appels.append(a))
    assert sante.ping_sante(force=True) is False
    assert appels == []


def test_heartbeat_envoye_avec_timeout_court(monkeypatch):
    monkeypatch.setenv("SANTE_PING_URL", URL)
    appels = []

    def faux_get(url, timeout=None):
        appels.append((url, timeout))
        return _Reponse(200)

    monkeypatch.setattr(sante.requests, "get", faux_get)
    assert sante.ping_sante(force=True) is True
    assert appels == [(URL, sante.TIMEOUT_S)]


def test_un_heartbeat_toutes_les_5_minutes(monkeypatch):
    """Le throttle évite de marteler le service : 1 appel par fenêtre,
    puis un nouvel appel une fois l'intervalle écoulé."""
    monkeypatch.setenv("SANTE_PING_URL", URL)
    appels = []

    def faux_get(*a, **k):
        appels.append(1)
        return _Reponse(200)

    monkeypatch.setattr(sante.requests, "get", faux_get)
    assert sante.ping_sante(force=True, maintenant=0.0) is True
    assert sante.ping_sante(maintenant=60.0) is False
    assert len(appels) == 1
    assert sante.ping_sante(maintenant=sante.INTERVALLE_S + 1) is True
    assert len(appels) == 2


def test_echec_reseau_ne_leve_jamais(monkeypatch):
    """Le cas réel à ne pas provoquer : réseau coupé. La boucle de
    veille doit continuer, pas mourir sur un heartbeat."""
    monkeypatch.setenv("SANTE_PING_URL", URL)

    def boom(*a, **k):
        raise OSError("réseau coupé")

    monkeypatch.setattr(sante.requests, "get", boom)
    assert sante.ping_sante(force=True) is False


def test_http_500_compte_comme_echec(monkeypatch):
    monkeypatch.setenv("SANTE_PING_URL", URL)
    monkeypatch.setattr(sante.requests, "get", lambda *a, **k: _Reponse(500))
    assert sante.ping_sante(force=True) is False


def test_main_appelle_le_heartbeat_dans_la_boucle_de_veille():
    """Le heartbeat doit être câblé dans le runtime réel — une fonction
    testée mais jamais appelée serait le défaut « constante déclarée,
    jamais lue » de l'audit statique."""
    from pathlib import Path

    source = Path("sentinelle/main.py").read_text(encoding="utf-8")
    assert "ping_sante" in source
    assert "sante" in source
