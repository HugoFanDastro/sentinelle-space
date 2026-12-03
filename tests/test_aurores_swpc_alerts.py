"""
Tests du relais d'alertes SWPC (13/11/2026).

Réseau et Discord mockés : on vérifie le filtrage des produits déjà
couverts, l'amorçage silencieux, l'anti-doublon et la veille trou coronal.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from sentinelle.core import database as db
from sentinelle.modules.aurores import aurores_service as aurores


NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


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


def _trou_coronal() -> str:
    return (
        ":Issued: 2026 Nov 13 1230 UTC\n"
        "Rationale: A recurrent coronal hole high speed stream is expected "
        "to become geoeffective on 15 Nov.\n"
    )


def test_filtre_les_produits_deja_couverts_ou_sous_seuil():
    assert aurores._analyser_alerte_swpc(_row(
        "K04W", "WARNING: Geomagnetic K-index of 4 expected"
    )) is None
    assert aurores._analyser_alerte_swpc(_row(
        "K05A", "ALERT: Geomagnetic K-index of 5\nNOAA Scale: G1 - Minor"
    )) is None
    assert aurores._analyser_alerte_swpc(_row(
        "EF3A",
        "CONTINUED ALERT: Electron 2MeV Integral Flux exceeded 1000pfu",
    )) is None


def test_classe_les_alertes_swpc_restantes():
    kp = aurores._analyser_alerte_swpc(_row(
        "K05W",
        "WARNING: Geomagnetic K-index of 5 expected\nNOAA Scale: G1 - Minor",
    ))
    assert kp is not None
    assert kp["type"] == "swpc_geomagnetique"
    assert kp["echelle"] == "G1"
    assert "Nord de la France" not in kp["visibilite"]
    assert "aucune" in kp["visibilite"].lower()
    assert kp["prive_only"] is True

    radiation = aurores._analyser_alerte_swpc(_row(
        "ALTP",
        "ALERT: Solar Radiation Storm\nNOAA Scale: S1 - Minor",
    ))
    assert radiation is not None and radiation["type"] == "swpc_radiation"

    blackout = aurores._analyser_alerte_swpc(_row(
        "ALTX",
        "ALERT: Radio Blackout\nNOAA Scale: R1 - Minor",
    ))
    assert blackout is not None and blackout["type"] == "swpc_blackout"

    type_ii = aurores._analyser_alerte_swpc(_row(
        "TIIA",
        "ALERT: Type II Radio Emission\nBegin Time: 2026 Nov 14 2127 UTC\n"
        "Velocity: 650 km/s",
    ))
    assert type_ii is not None
    assert type_ii["type"] == "swpc_cme"
    assert "TYPE II" in type_ii["titre_embed"]
    assert "onde de choc" in type_ii["explication"]
    assert "1 à 3 jours" in type_ii["suite"]
    assert "14/11/2026 à 22h27 (heure de Paris)" in type_ii["description"]
    assert type_ii["image_url"].endswith("0193.jpg")

    type_iv = aurores._analyser_alerte_swpc(_row(
        "TIVA",
        "ALERT: Type IV Radio Emission\nBegin Time: 2026 Nov 14 2132 UTC",
    ))
    assert type_iv is not None
    assert type_iv["type"] == "swpc_radio_emission"
    assert "TYPE IV" in type_iv["titre_embed"]
    assert "rayonnement radio" in type_iv["explication"]
    assert "pas attendues directement" in type_iv["suite"]
    assert "UTC" not in type_iv["description"]
    assert type_iv["image_url"].endswith("0304.jpg")

    payload_iv = aurores.construire_embed_swpc_alerte(type_iv)
    champs = {f["name"]: f["value"] for f in payload_iv["fields"]}
    assert "🧠 En clair" in champs
    assert "⏱️ Et ensuite" in champs
    assert payload_iv["image"]["url"].endswith("0304.jpg")
    assert "🖼️ Image" in champs
    assert "chromosphère" in champs["🖼️ Image"]

    burst = aurores._analyser_alerte_swpc(_row(
        "BHIS", "ALERT: 10cm Radio Burst\nDuration: 5 minutes",
    ))
    assert burst is not None and burst["type"] == "swpc_radio_burst"

    electron = aurores._analyser_alerte_swpc(_row(
        "EF3A", "ALERT: Electron 2MeV Integral Flux exceeded 1000pfu",
    ))
    assert electron is not None and electron["type"] == "swpc_electrons"


def test_premier_passage_amorce_sans_envoyer(monkeypatch):
    monkeypatch.setattr(
        aurores, "fetch_swpc_alerts",
        lambda timeout=30: [_row("TIIA", "ALERT: Type II Radio Emission", 42)],
    )
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_alertes_swpc(NOW) == 0
    envoi.assert_not_called()
    etat = db.charger_state(aurores.SWPC_ALERTES_STATE)
    assert etat["donnees_etat"]["amorce"] is True
    assert "swpc-TIIA-42" in etat["donnees_etat"]["vus"]
    assert db.get_event_par_source("swpc", "swpc-TIIA-42") is None


def test_nouvelle_alerte_envoyee_une_seule_fois(monkeypatch):
    db.sauvegarder_state(
        module=aurores.SWPC_ALERTES_STATE,
        dernier_id_traite=NOW.isoformat(),
        donnees_etat={"amorce": True, "vus": []},
    )
    monkeypatch.setattr(
        aurores, "fetch_swpc_alerts",
        lambda timeout=30: [_row("TIIA", "ALERT: Type II Radio Emission", 42)],
    )
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_alertes_swpc(NOW) == 1
    assert envoi.call_count == 1
    payload = envoi.call_args.args[0]
    assert "TYPE II" in payload["title"]
    assert db.get_event_par_source("swpc", "swpc-TIIA-42") is not None

    assert aurores.traiter_alertes_swpc(NOW) == 0
    assert envoi.call_count == 1


def test_dernier_fetch_trace_meme_sans_nouvelle_alerte(monkeypatch):
    """Le diagnostic /sante doit voir un fetch même si rien de neuf."""
    db.sauvegarder_state(
        module=aurores.SWPC_ALERTES_STATE,
        dernier_id_traite=(NOW - timedelta(hours=1)).isoformat(),
        donnees_etat={
            "amorce": True,
            "vus": ["swpc-TIIA-42"],
            "dernier_fetch": (NOW - timedelta(minutes=20)).isoformat(),
        },
    )
    monkeypatch.setattr(
        aurores, "fetch_swpc_alerts",
        lambda timeout=30: [_row("TIIA", "ALERT: Type II Radio Emission", 42)],
    )

    assert aurores.traiter_alertes_swpc(NOW) == 0
    etat = db.charger_state(aurores.SWPC_ALERTES_STATE)
    assert etat["donnees_etat"]["dernier_fetch"] == NOW.isoformat()
    assert etat["donnees_etat"]["alertes_dernier_fetch"] == 1


def test_kp_observe_ignore_meme_apres_amorcage(monkeypatch):
    db.sauvegarder_state(
        module=aurores.SWPC_ALERTES_STATE,
        dernier_id_traite=NOW.isoformat(),
        donnees_etat={"amorce": True, "vus": []},
    )
    monkeypatch.setattr(
        aurores, "fetch_swpc_alerts",
        lambda timeout=30: [_row(
            "K05A",
            "ALERT: Geomagnetic K-index of 5\nNOAA Scale: G1 - Minor",
        )],
    )
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_alertes_swpc(NOW) == 0
    envoi.assert_not_called()


def test_trou_coronal_envoye_une_fois(monkeypatch):
    monkeypatch.setattr(aurores, "fetch_swpc_forecast", lambda timeout=30: _trou_coronal())
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_trou_coronal(NOW) == 1
    assert envoi.call_count == 1
    payload = envoi.call_args.args[0]
    assert "TROU CORONAL" in payload["title"]
    assert "ne sont pas garanties" in payload["description"]

    assert aurores.traiter_trou_coronal(NOW) == 0
    assert envoi.call_count == 1


def test_pas_de_trou_coronal_sans_mention(monkeypatch):
    monkeypatch.setattr(
        aurores, "fetch_swpc_forecast",
        lambda timeout=30: ":Issued: 2026 Nov 13 1230 UTC\n"
                           "Rationale: No significant transient or recurrent "
                           "solar wind features are forecast.\n",
    )
    envoi = MagicMock(return_value=True)
    monkeypatch.setattr(aurores, "_envoyer", envoi)

    assert aurores.traiter_trou_coronal(NOW) == 0
    envoi.assert_not_called()
