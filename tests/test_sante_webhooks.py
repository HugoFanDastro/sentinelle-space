"""P07 — santé logique des webhooks, sans URL réelle ni réseau."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from sentinelle.core import sante_webhooks as sw
from sentinelle.core import superviseur as sup

BASE = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _compteurs_propres():
    sw.reinitialiser()
    yield
    sw.reinitialiser()


def test_trois_echecs_consecutifs_sont_durables():
    for _ in range(2):
        assert sw.enregistrer_echec("prive:apod", statut=503, maintenant=BASE) is False
    assert sw.enregistrer_echec("prive:apod", statut=503, maintenant=BASE) is True
    assert sw.etat("prive:apod", BASE)["echecs"] == 3


def test_un_404_est_durable_des_le_premier_echec():
    assert sw.enregistrer_echec("public:recap", statut=404, maintenant=BASE) is True


def test_deux_echecs_espaces_de_plus_de_quinze_minutes_sont_durables():
    sw.enregistrer_echec("prive:transits", statut=503, maintenant=BASE)
    assert sw.enregistrer_echec(
        "prive:transits", statut=503,
        maintenant=BASE + timedelta(minutes=16),
    ) is True


def test_succes_apres_alerte_produit_un_retablissement_unique():
    for _ in range(3):
        sw.enregistrer_echec("prive:apod", statut=503, maintenant=BASE)
    sw.marquer_alerte("prive:apod")

    assert sw.enregistrer_succes("prive:apod", BASE + timedelta(minutes=2)) is True
    assert sw.etat("prive:apod", BASE)["retabli"] is True

    sw.marquer_retablissement("prive:apod")
    assert sw.etat("prive:apod", BASE)["retabli"] is False
    assert sw.enregistrer_succes("prive:apod", BASE) is False


def test_l_etiquette_ne_contient_jamais_une_url():
    etiquette = sw.etiquette("apod", public=False)
    assert etiquette == "prive:apod"
    assert "http" not in etiquette
    assert "/api/webhooks/" not in etiquette


def test_le_superviseur_alerte_une_fois_puis_annonce_le_retour():
    for _ in range(3):
        sw.enregistrer_echec("prive:apod", statut=503, maintenant=BASE)

    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_webhooks(BASE) == ["prive:apod"]
        assert mock_log.call_count == 1
        assert mock_log.call_args.kwargs["public"] is False
        assert "injoignable" in mock_log.call_args.args[1]

        assert sup.verifier_webhooks(BASE) == []
        assert mock_log.call_count == 1

        sw.enregistrer_succes("prive:apod", BASE + timedelta(minutes=1))
        assert sup.verifier_webhooks(BASE) == ["prive:apod"]
        assert mock_log.call_count == 2
        assert "rétabli" in mock_log.call_args.args[1]


def test_une_panne_publique_reste_dans_le_logs_public():
    sw.enregistrer_echec("public:recap", statut=403, maintenant=BASE)

    with patch.object(sup, "_envoyer_log") as mock_log:
        assert sup.verifier_webhooks(BASE) == ["public:recap"]

    assert mock_log.call_args.kwargs["public"] is True
