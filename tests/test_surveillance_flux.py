"""
Sentinelle Spatiale · Tests de la surveillance des flux RSS (18/11/2026)

Le 18/11/2026, les flux ESA Space_Science/Space_News étaient en 404 et
personne ne l'a vu avant le boot de 19h23. Ces tests verrouillent :
  - la détection d'un 404, d'un flux 200 vide et d'une erreur réseau ;
  - la couverture de TOUTES les sources RSS des modules actus/missions ;
  - l'alerte #logs, au plus une fois par jour pour une même panne ;
  - l'effacement de la signature quand les flux reviennent.

Le test d'audit réseau réel est désactivé par défaut (les tests unitaires
ne doivent pas dépendre d'Internet). Pour l'exécuter volontairement :
    SENTINELLE_AUDIT_FLUX=1 pytest tests/test_surveillance_flux.py -q
"""

import os
from unittest.mock import MagicMock

import pytest

from sentinelle.core import database as db
from sentinelle.core import surveillance_flux as sf


def _flux(url="https://example.test/feed") -> sf.FluxRSS:
    return sf.FluxRSS("Flux test", url, ("actus",))


def _reponse(status: int, texte: str = "") -> MagicMock:
    reponse = MagicMock()
    reponse.status_code = status
    reponse.text = texte
    return reponse


def test_404_est_signale_explicitement(monkeypatch):
    monkeypatch.setattr(
        sf.requests, "get", lambda *a, **k: _reponse(404, "<html>gone</html>")
    )
    resultat = sf.verifier_flux(_flux())
    assert resultat.items == 0
    assert resultat.probleme == "HTTP 404"


def test_flux_200_vide_est_signale(monkeypatch):
    """Un flux qui répond 200 mais sans item est aussi mort qu'un 404."""
    monkeypatch.setattr(
        sf.requests, "get",
        lambda *a, **k: _reponse(200, "<rss><channel></channel></rss>"),
    )
    resultat = sf.verifier_flux(_flux())
    assert resultat.items == 0
    assert resultat.probleme == "flux vide (0 item)"


def test_flux_valide_compte_les_items(monkeypatch):
    rss = (
        "<rss><channel>"
        "<item><title>Une</title></item>"
        "<item><title>Deux</title></item>"
        "</channel></rss>"
    )
    monkeypatch.setattr(sf.requests, "get", lambda *a, **k: _reponse(200, rss))
    resultat = sf.verifier_flux(_flux())
    assert resultat.probleme is None
    assert resultat.items == 2


def test_erreur_reseau_ne_leve_pas(monkeypatch):
    def _get(*args, **kwargs):
        raise sf.requests.ConnectionError("DNS KO")

    monkeypatch.setattr(sf.requests, "get", _get)
    resultat = sf.verifier_flux(_flux())
    assert resultat.items == 0
    assert "erreur réseau" in resultat.probleme


def test_audit_couvre_toutes_les_sources_rss_des_modules():
    """Le registre dynamique doit couvrir actus ET missions, sans doublon.

    C'est le test d'audit demandé : une source ajoutée à un module ne peut
    pas être oubliée par la surveillance.
    """
    from sentinelle.modules.actus import actus_service as actus
    from sentinelle.modules.missions import missions_service as missions

    attendues = {}
    for module, sources in (
        ("actus", actus.RSS_SOURCES),
        ("missions", missions.RSS_SOURCES),
    ):
        for _nom, url in sources:
            attendues.setdefault(url, set()).add(module)

    surveillees = sf.sources_a_surveiller()
    urls = [f.url for f in surveillees]
    assert len(urls) == len(set(urls))                 # dédupliqué par URL
    assert set(urls) == set(attendues)
    for flux in surveillees:
        assert set(flux.modules) == attendues[flux.url]


def test_module_est_planifie(monkeypatch):
    """Sans entrée scheduler enabled, le job ne tournerait jamais."""
    from sentinelle.core.config import config

    cfg = config.SCHEDULER_CONFIG.get(sf.MODULE) or {}
    assert cfg.get("enabled") is True
    assert cfg.get("frequency") == "0 */6 * * *"


def test_alerte_une_fois_par_jour_et_etat_sauve(monkeypatch):
    resultat = sf.ResultatFlux(_flux(), probleme="HTTP 404")
    monkeypatch.setattr(
        sf, "verifier_tous_les_flux", lambda timeout=10: [resultat]
    )
    monkeypatch.setattr(sf, "_aujourdhui", lambda: "2026-11-18")
    envois = []
    monkeypatch.setattr(
        sf, "send_error_to_discord", lambda *a, **k: envois.append((a, k))
    )

    assert sf.surveiller_flux() == 1
    assert len(envois) == 1
    etat = db.charger_state(sf.ETAT_MODULE)["donnees_etat"]
    assert etat["date"] == "2026-11-18"
    assert etat["problemes"][0]["probleme"] == "HTTP 404"
    assert etat["signature"]

    # Même panne, même jour : pas de second message.
    assert sf.surveiller_flux() == 1
    assert len(envois) == 1


def test_retablissement_efface_la_signature(monkeypatch):
    resultat_ko = sf.ResultatFlux(_flux(), probleme="flux vide (0 item)")
    monkeypatch.setattr(
        sf, "verifier_tous_les_flux", lambda timeout=10: [resultat_ko]
    )
    monkeypatch.setattr(sf, "_aujourdhui", lambda: "2026-11-18")
    monkeypatch.setattr(sf, "send_error_to_discord", lambda *a, **k: None)
    assert sf.surveiller_flux() == 1

    resultat_ok = sf.ResultatFlux(_flux(), items=3)
    monkeypatch.setattr(
        sf, "verifier_tous_les_flux", lambda timeout=10: [resultat_ok]
    )
    assert sf.surveiller_flux() == 1
    etat = db.charger_state(sf.ETAT_MODULE)["donnees_etat"]
    assert etat["problemes"] == []
    assert etat["signature"] == ""


@pytest.mark.skipif(
    os.getenv("SENTINELLE_AUDIT_FLUX") != "1",
    reason="audit réseau réel : lancer avec SENTINELLE_AUDIT_FLUX=1",
)
def test_audit_reel_de_tous_les_flux_rss():
    """Audit volontaire des URLs réelles ; jamais dans la suite par défaut."""
    resultats = sf.verifier_tous_les_flux(timeout=20)
    problemes = [r for r in resultats if r.probleme]
    assert not problemes, [
        f"{r.flux.nom} ({r.flux.url}) : {r.probleme}" for r in problemes
    ]
    assert all(r.items > 0 for r in resultats)
