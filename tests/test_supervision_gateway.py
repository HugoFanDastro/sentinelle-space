"""P07 — surveillance d'une déconnexion durable de la gateway Discord."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sentinelle.core import commandes as cmd
from sentinelle.core import etat_gateway
from sentinelle.core import superviseur as sup

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _etat_propre():
    etat_gateway.reinitialiser()
    yield
    etat_gateway.reinitialiser()


def _info(*, connectee=False, durable=False, configuree=True, secondes=0):
    return {
        "configuree": configuree,
        "connectee": connectee,
        "durable": durable,
        "deconnectee_depuis_s": secondes,
    }


def test_un_hoquet_de_moins_de_dix_minutes_n_est_pas_durable():
    etat_gateway.configurer(True, BASE)
    etat_gateway.connectee(BASE)
    etat_gateway.deconnectee("test", BASE + timedelta(seconds=1))

    assert etat_gateway.etat(BASE + timedelta(minutes=9))["durable"] is False
    assert etat_gateway.etat(BASE + timedelta(minutes=10, seconds=1))["durable"] is True


def test_reconnexion_efface_l_etat_durable():
    etat_gateway.configurer(True, BASE)
    etat_gateway.deconnectee("test", BASE)
    assert etat_gateway.etat(BASE + timedelta(minutes=20))["durable"] is True

    etat_gateway.connectee(BASE + timedelta(minutes=21))
    info = etat_gateway.etat(BASE + timedelta(minutes=22))
    assert info["connectee"] is True
    assert info["durable"] is False


def test_gateway_non_configuree_ne_produit_aucune_alerte(monkeypatch):
    fake = SimpleNamespace(etat_connexion=lambda maintenant=None: _info(configuree=False))
    monkeypatch.setattr(cmd, "bot_commandes", fake)
    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_gateway(BASE) is False
    mock_log.assert_not_called()


def test_alerte_unique_puis_retablissement(monkeypatch):
    infos = iter([
        _info(connectee=False, durable=False, secondes=300),
        _info(connectee=False, durable=True, secondes=600),
        _info(connectee=False, durable=True, secondes=900),
        _info(connectee=True, durable=False),
    ])
    fake = SimpleNamespace(etat_connexion=lambda maintenant=None: next(infos))
    monkeypatch.setattr(cmd, "bot_commandes", fake)

    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_gateway(BASE) is False
        assert mock_log.call_count == 0

        assert sup.verifier_gateway(BASE) is True
        assert mock_log.call_count == 1
        assert "déconnectée depuis" in mock_log.call_args.args[1]
        assert mock_log.call_args.kwargs.get("public") is None

        assert sup.verifier_gateway(BASE) is False
        assert mock_log.call_count == 1

        assert sup.verifier_gateway(BASE) is True
        assert mock_log.call_count == 2
        assert "rétablie" in mock_log.call_args.args[1]


def test_alerte_persistee_ne_produit_pas_de_retablissement_sans_connexion(monkeypatch):
    """Après redémarrage, une alerte héritée reste muette tant que la
    gateway n'est pas réellement connectée ; le retour n'est annoncé
    qu'une fois la connexion observée."""
    etat = sup._charger_etat()
    etat["alertes_gateway"] = True
    sup._sauver_etat(etat)

    infos = iter([
        _info(connectee=False, durable=False, secondes=1200),
        _info(connectee=False, durable=True, secondes=1500),
        _info(connectee=True, durable=False),
    ])
    fake = SimpleNamespace(etat_connexion=lambda maintenant=None: next(infos))
    monkeypatch.setattr(cmd, "bot_commandes", fake)

    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_gateway(BASE) is False
        assert sup.verifier_gateway(BASE) is False
        assert mock_log.call_count == 0
        assert sup.verifier_gateway(BASE) is True
        assert mock_log.call_count == 1
        assert "rétablie" in mock_log.call_args.args[1]


def test_bot_etat_connexion_lit_le_client_sans_reconnecter(monkeypatch):
    bot = cmd.BotCommandes()
    monkeypatch.setattr(bot, "actif", lambda: True)
    bot._client = SimpleNamespace(is_closed=lambda: False, is_ready=lambda: True)
    etat_gateway.configurer(True, BASE)

    info = bot.etat_connexion(BASE)
    assert info["connectee"] is True
    assert info["durable"] is False


def test_battement_appelle_les_deux_watchdogs(monkeypatch):
    appels = []
    monkeypatch.setattr(sup, "verifier_obligations", lambda cfg: [])
    monkeypatch.setattr(sup, "verifier_gateway", lambda: appels.append("gateway"))
    monkeypatch.setattr(sup, "verifier_webhooks", lambda: appels.append("webhooks"))

    assert sup.battement({}) == []
    assert appels == ["gateway", "webhooks"]
