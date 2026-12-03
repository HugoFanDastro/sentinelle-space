"""Resolution of configured observer sites (G04).

The tests use fictitious sites only. They verify that the calculation points
come from ``config.LIEUX`` and that no coordinate is hard-coded in the
resolver.
"""

from __future__ import annotations

from sentinelle.core import sites
from sentinelle.core.config import config

SITES = {
    "site_alpha": {
        "nom": "Site Alpha",
        "latitude": 48.8566,
        "longitude": 2.3522,
        "rayon_km": 50,
    },
    "site_beta": {
        "nom": "Site Beta",
        "latitude": 45.7640,
        "longitude": 4.8357,
        "rayon_km": 50,
    },
    "site_gamma": {
        "nom": "Site Gamma",
        "latitude": 43.6047,
        "longitude": 1.4442,
        "rayon_km": 50,
    },
}


def test_two_first_declared_sites_are_used(monkeypatch):
    monkeypatch.setattr(config, "LIEUX", SITES)
    assert sites.cles_lieux() == ["site_alpha", "site_beta", "site_gamma"]
    assert sites.cle_principale() == "site_alpha"
    assert sites.cle_secondaire() == "site_beta"


def test_single_site_has_no_secondary(monkeypatch):
    monkeypatch.setattr(config, "LIEUX", {"site_alpha": SITES["site_alpha"]})
    assert sites.cle_principale() == "site_alpha"
    assert sites.cle_secondaire() is None


def test_empty_configuration_keeps_resolver_usable(monkeypatch):
    monkeypatch.setattr(config, "LIEUX", {})
    assert sites.cles_lieux() == []
    assert sites.cle_principale() == sites.CLE_PRINCIPALE_HISTORIQUE
    assert sites.cle_secondaire() is None


def test_display_name_comes_from_configuration(monkeypatch):
    monkeypatch.setattr(config, "LIEUX", SITES)
    assert sites.nom_lieu("site_alpha") == "Site Alpha"
    assert sites.nom_lieu("site_gamma") == "Site Gamma"


def test_display_name_falls_back_to_a_humanized_key(monkeypatch):
    monkeypatch.setattr(config, "LIEUX", {"site_sans_nom": {"latitude": 0, "longitude": 0}})
    assert sites.nom_lieu("site_sans_nom") == "site sans nom"
    assert sites.nom_lieu(None) == "Site"


def test_no_coordinate_is_hardcoded():
    """The resolver module must not embed an observation coordinate."""
    source = __import__("inspect").getsource(sites)
    for marker in ("48.8566", "2.3522", "45.7640", "4.8357", "48.8566", "2.3522"):
        assert marker not in source
