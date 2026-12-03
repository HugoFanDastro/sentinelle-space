"""
Sentinelle Spatiale · Retour 09/10 — les réfs doivent être des CLÉS PRIMAIRES

« S'il y a deux transits le même jour ils ont la même référence ! » —
audit de TOUTES les catégories : plus aucune collision possible.

Format : XXX-AAAAMMJJ-HHMM-DISC
  • l'instant de l'événement (UTC, à la minute) discriminate temporellement ;
  • DISC porte l'identité réelle (nom d'objet, atéria, code opérateur…) ;
  • sans identité plus fine (aurores, lancements multi-tiroirs), suffixe
    aléatoire 6 car. (~1 milliard de combinaisons sans O/0/I/1).
Les refs déjà gravées (BDD/Discord) ne sont PAS réécrites (accord
utilisateur 09/10).
"""

from datetime import datetime, timezone

import pytest

from sentinelle.core.ref_generator import ref_evenement, slug_discriminant


NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


# ── Format général ────────────────────────────────────────────────

def test_format_cle_primaire():
    r = ref_evenement("transits", NOW, "ISSLOO")
    assert r == "TRA-20261009-1200-ISSLOO"


def test_instant_utc_change_la_ref():
    """Deux événements à des MINUTES différentes → deux réfs."""
    a = ref_evenement("transits", NOW, "ISSLOO")
    b = ref_evenement("transits", NOW.replace(minute=5), "ISSLOO")
    assert a != b


# ── Transits : deux passages le même jour ne collisionnent plus ──

def test_deux_transits_meme_jour_refs_differentes():
    """Le cas signalé : ISS×Lune et ISS×Soleil le même jour."""
    pic_lune = datetime(2026, 10, 13, 4, 15, tzinfo=timezone.utc)
    pic_soleil = datetime(2026, 10, 13, 19, 55, tzinfo=timezone.utc)
    r_lune = ref_evenement("transits", pic_lune, "OOLOON")  # code station+cible
    r_soleil = ref_evenement("transits", pic_soleil, "OOSOL")
    assert r_lune != r_soleil
    assert r_lune.startswith("TRA-20261013-0415-")
    assert r_soleil.startswith("TRA-20261013-1955-")


def test_transit_meme_minute_autre_cible_differe():
    pic = datetime(2026, 10, 13, 4, 15, tzinfo=timezone.utc)
    assert ref_evenement("transits", pic, "TISLOO") != ref_evenement(
        "transits", pic, "TISMAR"
    )


# ── Exoplanètes : le paquet du jour ──────────────────────────────

def test_ref_paquet_exoplanetes():
    from sentinelle.modules.exoplanetes.exoplanetes_service import _ref_paquet

    planets = [
        {"pl_name": "Elias 2-24 b", "rowupdate": "2026-10-09", "pl_rade": 1.2,
         "pl_eqt": 280, "pl_bmasse": 2.0, "sy_dist": 40,
         "discoverymethod": "Transit"},
        {"pl_name": "K2-999 c", "rowupdate": "2026-10-09", "pl_rade": 2.8,
         "pl_eqt": 500, "pl_bmasse": 9.0, "sy_dist": 300,
         "discoverymethod": "Radial Velocity"},
    ]
    r = _ref_paquet(planets)
    assert r.startswith("EXO-20261009-1200-")
    assert "ELIAS2" in r.upper().replace(" ", "") or "ELIAS" in r


def test_deux_lots_exoplanetes_distincts_refs_differentes():
    from sentinelle.modules.exoplanetes.exoplanetes_service import _ref_paquet

    lot1 = [{"pl_name": "Elias 2-24 b", "rowupdate": "2026-10-09"}]
    lot2 = [{"pl_name": "K2-999 c", "rowupdate": "2026-10-09"}]
    assert _ref_paquet(lot1) != _ref_paquet(lot2)


# ── Aurores : une réf par événement (l'ancien module n'en avait pas) ─

def test_aurore_tempete_a_une_ref_stable():
    from sentinelle.modules.aurores.aurores_service import construire_embed_tempete

    tempete = {
        "pic_kp": 7.33,
        "pic_time": NOW.replace(hour=15),
        "debut": NOW.replace(hour=12),
        "cle": "kp-test",
    }
    payload = construire_embed_tempete(tempete)
    ref = payload["footer"]["text"]
    assert "AUR-20261009-1500-" in ref


def test_aurore_eruption_ref_reliée_au_pic_reel():
    from sentinelle.modules.aurores.aurores_service import construire_embed_eruption

    eruption = {"classe": "X2.4", "pic_time": NOW, "flux": 2.4e-4, "cle": "x-test"}
    payload = construire_embed_eruption(eruption)
    assert "AUR-20261009-1200-" in payload["footer"]["text"]


# ── Cosmos violent : les supernovae TNS ─────────────────────────

def test_deux_supernovae_meme_jour_refs_differentes():
    """L'ancien CSV-20261009-TNS identique pour les deux sn — corrigé."""
    from sentinelle.modules.cosmos_violent.cosmos_service import construire_embed_tns

    sn1 = {"nom": "2026abcv", "type": "SN Ia", "mag": 15.2,
           "discovery": "2026-10-09", "hote": "NGC 1234",
           "ra": None, "dec": None, "url": "x"}
    sn2 = {"nom": "2026abcw", "type": "SN II", "mag": 16.4,
           "discovery": "2026-10-09", "hote": "NGC 5678",
           "ra": None, "dec": None, "url": "x"}
    r1 = construire_embed_tns(sn1)["footer"]["text"]
    r2 = construire_embed_tns(sn2)["footer"]["text"]
    assert "2026ABCV" in r1
    assert "2026ABCW" in r2
    assert r1 != r2


# ── Lanéments : noter les remplacements du test du haut ─────────

def test_slug_discriminant_detruit_caracteres_speciaux():
    assert slug_discriminant("Géminides") == "GEMINIDES"
    assert slug_discriminant("β Tucanae") == "TUCANAE"  # grec → filtré
    assert slug_discriminant("") == ""


# ── Stabilité (règle specs 5) ────────────────────────────────────

def test_ref_stable_deux_appels_meme_event():
    """Rappels + détection partagent la même réf : PAS de récuid généré."""
    pic = datetime(2026, 10, 20, 3, 5, tzinfo=timezone.utc)
    assert ref_evenement("meteores", pic, "ORIONIDES") == (
        ref_evenement("meteores", pic, "ORIONIDES")
    )
