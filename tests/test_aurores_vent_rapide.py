"""Tests de l'alerte DIRECTE de vent solaire rapide (ACE SWEPAM, 13/11/2026).

Seuil 600 km/s, hystérésis à 550 km/s pendant 30 min, un seul message
privé par épisode. Aucun réseau ni Discord réel.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from sentinelle.core import database as db
from sentinelle.modules.aurores import aurores_service as aurores

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


def _vent(vitesse: float, when: datetime | None = None) -> dict:
    """Mesure ACE minimale : la vitesse suffit, Bz peut être indisponible."""
    return {
        "vitesse_kms": vitesse,
        "bz_nt": None,
        "bt_nt": None,
        "time_tag": when or NOW,
    }


def _etat() -> dict:
    return (db.charger_state(aurores.VENT_RAPIDE_STATE_MODULE) or {}).get(
        "donnees_etat"
    ) or {}


def test_ouverture_et_un_seul_message_pendant_l_episode(monkeypatch):
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_vent_rapide(_vent(612), NOW) == 1
    assert envoi.call_count == 1
    assert _etat()["actif"] is True

    # Toujours au-dessus du seuil : aucun nouveau message.
    assert aurores.traiter_vent_rapide(
        _vent(640, NOW + timedelta(minutes=5)), NOW + timedelta(minutes=5)
    ) == 0
    assert envoi.call_count == 1

    # Petit creux au-dessus du seuil bas : l'épisode reste actif.
    assert aurores.traiter_vent_rapide(
        _vent(570, NOW + timedelta(minutes=10)), NOW + timedelta(minutes=10)
    ) == 0
    assert _etat()["actif"] is True
    assert envoi.call_count == 1


def test_hysteresis_ferme_puis_nouvel_episode(monkeypatch):
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_vent_rapide(_vent(610), NOW) == 1

    # Sous 550 : le chronomètre de retombée démarre, sans message.
    assert aurores.traiter_vent_rapide(
        _vent(545, NOW + timedelta(minutes=5)), NOW + timedelta(minutes=5)
    ) == 0
    assert _etat()["bas_depuis"] is not None

    # 29 min sous le seuil bas : encore actif.
    assert aurores.traiter_vent_rapide(
        _vent(545, NOW + timedelta(minutes=34)), NOW + timedelta(minutes=34)
    ) == 0
    assert _etat()["actif"] is True

    # 31 min : l'épisode est fermé silencieusement (aucun message de fin).
    assert aurores.traiter_vent_rapide(
        _vent(545, NOW + timedelta(minutes=36)), NOW + timedelta(minutes=36)
    ) == 0
    assert envoi.call_count == 1

    # Nouveau franchissement : nouvel épisode, nouveau message unique.
    assert aurores.traiter_vent_rapide(
        _vent(620, NOW + timedelta(minutes=40)), NOW + timedelta(minutes=40)
    ) == 1
    assert envoi.call_count == 2


def test_message_prive_et_jamais_relaye_au_public(monkeypatch):
    monkeypatch.setattr(aurores, "_envoyer", MagicMock(return_value=True))

    assert aurores.traiter_vent_rapide(_vent(605), NOW) == 1
    event = db.get_event_par_source(
        "swpc", "vent-rapide-" + NOW.strftime("%Y%m%dT%H%M")
    )
    assert event is not None
    assert event["donnees_brutes"]["prive_only"] is True

    from sentinelle.modules import diffusion_publique

    assert diffusion_publique._passe_le_seuil(event) is False


def test_dry_run_ne_cree_ni_etat_ni_evenement(monkeypatch):
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_vent_rapide(_vent(610), NOW, dry_run=True) == 0
    envoi.assert_not_called()
    assert db.charger_state(aurores.VENT_RAPIDE_STATE_MODULE) is None
    assert db.get_event_par_source(
        "swpc", "vent-rapide-" + NOW.strftime("%Y%m%dT%H%M")
    ) is None


def test_fetch_vent_solaire_garde_la_vitesse_si_mag_est_muet(monkeypatch):
    """Une panne ACE MAG ne doit pas priver l'alerte directe de vitesse."""
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    ligne = (f"{now.year} {now.month:02d} {now.day:02d} "
             f"{now.hour:02d}{now.minute:02d} 317 0000 0 0 612.0")

    def fake_get(url, timeout=30):
        if "ace-swepam" in url:
            return type("Reponse", (), {"text": ligne})()
        raise aurores.requests.RequestException("ACE MAG muet")

    monkeypatch.setattr(aurores.requests, "get", fake_get)
    vent = aurores.fetch_vent_solaire()
    assert vent is not None
    assert vent["vitesse_kms"] == 612.0
    assert vent["bz_nt"] is None
    assert vent["bt_nt"] is None
