"""
Sentinelle Spatiale · Mode « IMMINENT » — dernier palier visuellement alarmant

Retour utilisateur 01/10 (après le T-15min Crew-13 parti pile à 16h55) :
une alerte de DERNIER palier doit se distinguer au premier coup d'œil —
bandeau « 🚨 SIGNAL IMMINENT » (au lieu de « 📡 SIGNAL DÉTECTÉ ») et
bandeau de couleur ROUGE urgence 0xE74C3C (au lieu de la couleur catégorie).

Règle par module (dernier palier de chaque chaîne) :
  lancements / eclipses / mercure / geocroiseurs → "T-15min"
  transits stations                              → "1h"  (dernier palier)
  meteores                                       → "matin" (annonce du jour J,
                                                     PAS une urgence nocturne)
"""

from datetime import datetime, timedelta, timezone

from sentinelle.core.embed_builder import COULEUR_IMMINENTE


def _est_imminent(d: dict) -> bool:
    """Le payload porte-t-il le traitement imminent complet ?"""
    return (
        d["color"] == COULEUR_IMMINENTE
        and "🚨 SIGNAL IMMINENT" in d["description"]
    )


# ── LANCEMENTS ────────────────────────────────────────────────────

def _lancement_normalise() -> dict:
    from sentinelle.modules.lancements.launch_service import normaliser

    return normaliser({
        "id": "ll2-imminent-test",
        "name": "Falcon 9 | TEST",
        "net": "2026-10-05T14:32:00Z",
        "net_precision": {"abbrev": "MIN", "name": "Minute"},
        "window_start": "2026-10-05T14:15:00Z",
        "window_end": "2026-10-05T15:30:00Z",
        "status": {"abbrev": "Go", "name": "Go for Launch"},
        "launch_service_provider": {"name": "SpaceX"},
        "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
        "mission": {"name": "TEST", "type": "Planetary Science"},
        "pad": {"name": "LC-39A", "location": {"name": "Cape Canaveral, FL, USA"}},
    })


def test_t15_lancement_rouge_et_imminent():
    from sentinelle.modules.lancements import launch_service as ls

    d = ls.construire_embed(_lancement_normalise(), palier="T-15min")
    assert _est_imminent(d)
    assert "Rappel T-15min" in d["fields"][-1]["value"]


def test_paliers_tardifs_lancement_restant_normaux():
    """7j / 1j / annonce initiale : bandeau 📡 et couleur catégorie —
    SEUL le T-15min passe en mode urgence."""
    from sentinelle.modules.lancements import launch_service as ls

    l = _lancement_normalise()
    for palier in (None, "7j", "1j"):
        d = ls.construire_embed(l, palier=palier)
        assert not _est_imminent(d), f"palier {palier} ne doit PAS être imminent"
        assert "📡 SIGNAL DÉTECTÉ" in d["description"]


# ── TRANSITS STATIONS (dernier palier = 1h) ──────────────────────

def _fiche_transit() -> dict:
    pic = datetime(2026, 10, 15, 12, 30, tzinfo=timezone.utc)
    return {
        "station": "ISS", "code": "ISS", "sub": "iss", "cible": "soleil",
        "lieu": "site_alpha",
        "pic_utc": pic.isoformat(),
        "duree_s": 0.8, "sep_deg": 0.05, "altitude_deg": 34.0,
        "distance_km": 510.0, "bande_km": 3.6,
        "spot": {"lat": 43.4867, "lon": 4.0204},
        "distances_bande": {
            "site_alpha": {"km": 0.0, "direction": "sud"},
            "site_beta": {"km": 223.1, "direction": "sud"},
        },
        "ref_id": "TRA-20261015-ISS",
    }


def test_t1h_transit_rouge_et_imminent():
    """Le T-1h est le DERNIER palier des transits (l'événement dure
    0,5-3 s) — c'est lui qui doit être alarmant, pas les autres."""
    from sentinelle.modules.transits import transits_service as ts

    d = ts.construire_embed(_fiche_transit(), palier="1h")
    assert _est_imminent(d)


def test_paliers_tardifs_transit_restant_normaux():
    from sentinelle.modules.transits import transits_service as ts

    fiche = _fiche_transit()
    for palier in (None, "7j", "3j", "1j"):
        d = ts.construire_embed(fiche, palier=palier)
        assert not _est_imminent(d), f"palier {palier} ne doit PAS être imminent"


# ── ÉCLIPSES ─────────────────────────────────────────────────────

def _fiche_eclipse() -> dict:
    pic = datetime(2027, 8, 2, 18, 7, tzinfo=timezone.utc)
    return {
        "type_eclipse": "SOLAIRE TOTALE",
        "pic_utc": pic.isoformat(),
        "couvertures": [("Site Alpha", 12.5)],
        "zones": ["Espagne", "Maroc"],
        "horaires_par_lieu": {},
        "sous_categorie": "soleil",
    }


def test_t15_eclipse_rouge_et_imminent():
    from sentinelle.modules.eclipses import eclipse_service as es

    d = es.construire_embed(_fiche_eclipse(), palier="T-15min")
    assert _est_imminent(d)
    # Les paliers tardifs restent normaux (couleur catégorie, bandeau 📡)
    d7 = es.construire_embed(_fiche_eclipse(), palier="7j")
    assert not _est_imminent(d7)


# ── MÉTÉORES (annonce du matin, non urgente) ─────────────────────

def _fiche_meteores() -> dict:
    pic = datetime(2026, 11, 17, 23, 0, tzinfo=timezone.utc)
    return {
        "nom": "Léonides", "pic_utc": pic.isoformat(), "zhr": 100,
        "gene_lunaire": "Faible", "phase_lune": "premier croissant",
        "illumination_pct": 15.0, "parent": "55P/Tempel-Tuttle",
        "heure_optimale": "3h-6h", "ref_id": "MET-20261117-LEO",
    }


def test_matin_meteores_n_est_pas_une_urgence():
    """L'annonce du matin dit que la pluie se déroule dans la nuit À VENIR :
    elle ne doit porter ni rouge ni bandeau « SIGNAL IMMINENT »."""
    from sentinelle.modules.meteores import meteores_service as ms

    d = ms.construire_embed(_fiche_meteores(), palier="matin")
    assert not _est_imminent(d)
    assert "CETTE NUIT" in d["title"]
    assert "CETTE NUIT" in d["description"]
    for palier in (None, "30j", "7j", "1j"):
        d2 = ms.construire_embed(_fiche_meteores(), palier=palier)
        assert not _est_imminent(d2), f"palier {palier} ne doit PAS être imminent"


# ── GÉOCROISEURS ─────────────────────────────────────────────────

def _passage_geo() -> dict:
    return {
        "nom": "2026 TB3", "date_utc": "2026-10-03T14:00:00+00:00",
        "incertitude": "< 00:01", "distance_ld": "1.8", "taille": "~40 m",
        "vitesse": "9.2 km/s", "signal_level": "📶📶📶",
    }


def test_t15_geo_rouge_et_imminent():
    from sentinelle.modules.geocroiseurs import geo_service as gs

    d = gs.construire_embed(_passage_geo(), palier="T-15min")
    assert _est_imminent(d)
    d0 = gs.construire_embed(_passage_geo(), palier=None)
    assert not _est_imminent(d0)


# ── TRANSITS MERCURE ─────────────────────────────────────────────

def _fiche_mercure() -> dict:
    pic = datetime(2032, 11, 13, 8, 54, tzinfo=timezone.utc)
    return {
        "pic_utc": pic.isoformat(),
        "debut_utc": (pic - timedelta(hours=2)).isoformat(),
        "fin_utc": (pic + timedelta(hours=3)).isoformat(),
        "duree_h": 5.0,
        "hauteurs_soleil": {"site_alpha": 8.0, "site_beta": 7.5},
        "visible_ici": True,
        "ref_id": "TRM-20321113-MEC",
    }


def test_t15_mercure_rouge_et_imminent():
    from sentinelle.modules.transits import mercure_service as merc

    d = merc.construire_embed(_fiche_mercure(), palier="T-15min")
    assert _est_imminent(d)
    d7 = merc.construire_embed(_fiche_mercure(), palier="7j")
    assert not _est_imminent(d7)


# ── Infrastructure EmbedBuilder ──────────────────────────────────

def test_rouge_independant_de_la_categorie():
    """Un embed imminent est ROUGE même pour une catégorie dont la
    couleur est déjà rouge/orange : le rouge urgence prime."""
    from sentinelle.core.embed_builder import EmbedBuilder

    for categorie in ("lancements", "aurores", "cosmos_violent"):
        b = EmbedBuilder(
            category=categorie, signal_label="X", event_title="TEST",
            narrative="x", fields=[("a", "A", "b")], imminent=True,
        )
        assert b.to_dict()["color"] == COULEUR_IMMINENTE


def test_modification_sur_place_apres_creation():
    """Cas d'usage des modules qui construisent l'embed avant de connaître
    le palier : builder.imminent = True suffit, même après coup."""
    from sentinelle.core.embed_builder import EmbedBuilder

    b = EmbedBuilder(
        category="lancements", signal_label="LANCEMENT", event_title="TEST",
        narrative="x", fields=[("a", "A", "b")],
    )
    b.imminent = True
    assert _est_imminent(b.to_dict())
