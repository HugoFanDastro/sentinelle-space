"""
Sentinelle Spatiale · Tests module ÉCLIPSES (3.2)
Vérifie la détection contre des éclipses CONNUES (NASA) et les formules
de couverture contre des cas limites analytiques.
"""

from datetime import datetime, timezone

import pytest

from sentinelle.modules.eclipses.eclipse_service import (
    OBSCURATION_SEUIL_EDITORIAL,
    STATUT_INDETERMINE,
    STATUT_NON_VISIBLE,
    STATUT_VISIBLE,
    STATUT_VISIBLE_SOUS_SEUIL,
    PAS_ECHANTILLONNAGE_MIN,
    classer_obscuration,
    classer_visibilite_solaire,
    couverture_solaire_locale,
    detecter_eclipses,
    detecter_eclipses_lunaires,
    detecter_eclipses_solaires,
    fraction_occultee,
    rayon_angulaire,
    construire_fiche,
    construire_embed,
)


# ── Formules de couverture ───────────────────────────────────────

def test_fraction_occultee_cas_limites():
    assert fraction_occultee(10.0, 0.25, 0.26) == 0.0       # pas de contact
    # Alignement parfait : la Lune (0.25) couvre 92 % du Soleil (0.26) —
    # le reste est un anneau (c'est la définition d'une éclipse annulaire !)
    couverture_max = fraction_occultee(0.0, 0.25, 0.26)
    assert 0.9 < couverture_max <= 1.0
    # Lune plus grande que le Soleil → couverture totale
    assert fraction_occultee(0.0, 0.27, 0.26) == 1.0
    # Contact partiel : entre 0 et 1
    partiel = fraction_occultee(0.4, 0.25, 0.26)
    assert 0.0 < partiel < 1.0


def test_obscuration_n_est_pas_la_magnitude():
    """NASA : magnitude = rapport des diamètres ; obscuration = aire.

    Un alignement central avec une Lune de 0,25° devant un Soleil de 0,26°
    donne une magnitude de 0,25/0,26, mais une obscuration d'environ 92 %.
    Le seuil éditorial doit être comparé à la seconde, jamais à la première.
    """
    obscuration = fraction_occultee(0.0, 0.25, 0.26)
    magnitude = 0.25 / 0.26
    assert 0.90 < obscuration < 1.0
    assert magnitude > obscuration


@pytest.mark.parametrize(
    ("fraction", "attendu"),
    [
        (0.004, STATUT_VISIBLE_SOUS_SEUIL),  # 0,4 % : visible, sous seuil
        (0.005, STATUT_VISIBLE),             # 0,5 % exactement : publié
        (0.01, STATUT_VISIBLE),              # 1 %
        (0.49, STATUT_VISIBLE),              # 49 %
        (1.0, STATUT_VISIBLE),               # total
    ],
)
def test_seuil_editorial_est_une_obscuration(fraction, attendu):
    assert OBSCURATION_SEUIL_EDITORIAL == 0.005
    assert classer_obscuration(fraction) == attendu
    assert classer_visibilite_solaire(True, True, fraction) == attendu


def test_visibilite_distingue_contact_horizon_et_donnees_absentes():
    assert classer_visibilite_solaire(False, False, None) == STATUT_NON_VISIBLE
    assert classer_visibilite_solaire(True, False, 0.49) == STATUT_NON_VISIBLE
    assert classer_visibilite_solaire(True, True, None) == STATUT_INDETERMINE


def test_donnees_absentes_ne_sont_pas_qualifiees_d_invisibles():
    resultat = couverture_solaire_locale({"nature": "solaire"}, "site_alpha")
    assert resultat["statut"] == STATUT_INDETERMINE
    assert resultat["couverture_pct"] is None
    assert "absent" in resultat["raison"]


def test_resolution_du_balayage_est_documentee():
    """30 s : un contact plus court peut être manqué, sans être déclaré absent."""
    assert PAS_ECHANTILLONNAGE_MIN == 0.5
    resultat = couverture_solaire_locale({"nature": "solaire"}, "site_alpha")
    assert resultat["resolution_min"] == 0.5


def test_rayon_angulaire_soleil():
    """Le Soleil à 1 UA ≈ 0.267° de demi-diamètre (0.53° de diamètre)."""
    from unittest.mock import MagicMock

    import numpy as np

    pos = MagicMock()
    pos.distance.return_value = MagicMock(km=np.array([149597870.0]))
    r = rayon_angulaire(pos, 695700)
    assert 0.25 < r < 0.28, r


# ── Détection : éclipses CONNUES (NASA) ──────────────────────────

def test_eclipse_lunaire_2028_connue():
    """Éclipse lunaire PARTIELLE du 12 janvier 2028 (catalogue NASA).
    (Celle du 28/08/2026 est déjà passée au moment de l'écriture des tests.)"""
    lunaires = detecter_eclipses_lunaires()
    dates = [e["pic_utc"].strftime("%Y-%m-%d") for e in lunaires]
    assert "2028-01-12" in dates
    match = next(e for e in lunaires if e["pic_utc"].strftime("%Y-%m-%d") == "2028-01-12")
    assert "PARTIELLE" in match["type_eclipse"]
    assert match["sous_categorie"] == "lune"


def test_eclipses_lunaires_penombrale_partielle_et_totale():
    """Catalogue NASA : 17/08/2027 pénombrale, 12/01/2028 partielle,
    31/12/2028 totale. Les trois types sont distingués, sans les confondre."""
    lunaires = detecter_eclipses_lunaires()
    par_date = {e["pic_utc"].strftime("%Y-%m-%d"): e for e in lunaires}
    assert "PÉNOMBRALE" in par_date["2027-08-17"]["type_eclipse"]
    assert "PARTIELLE" in par_date["2028-01-12"]["type_eclipse"]
    assert "TOTALE" in par_date["2028-12-31"]["type_eclipse"]
    # La magnitude ombrale est une grandeur lunaire, pas une obscuration solaire.
    assert "magnitude_ombre" in par_date["2028-12-31"]


def test_eclipses_solaires_2027():
    """La totale du 2 août 2027 doit être détectée (échéance specs)."""
    solaires = detecter_eclipses_solaires()
    dates = [e["pic_utc"].strftime("%Y-%m-%d") for e in solaires]
    assert "2027-08-02" in dates, f"totale 2027 manquante, détecté : {dates}"
    match = next(e for e in solaires if e["pic_utc"].strftime("%Y-%m-%d") == "2027-08-02")
    assert match["type_eclipse"] == "SOLAIRE TOTALE"


def test_eclipse_solaire_annulaire_2028():
    """NASA : éclipse annulaire du 26/01/2028 (Saros 141)."""
    solaires = detecter_eclipses_solaires()
    match = next(
        (e for e in solaires if e["pic_utc"].strftime("%Y-%m-%d") == "2028-01-26"),
        None,
    )
    assert match is not None
    assert match["type_eclipse"] == "SOLAIRE ANNULAIRE"


def test_detecter_eclipses_triees():
    toutes = detecter_eclipses()
    dates = [e["pic_utc"] for e in toutes]
    assert dates == sorted(dates)
    assert len(toutes) >= 4  # lunaires + solaires sur 3 ans


# ── Fiche + embed ────────────────────────────────────────────────

def test_fiche_totale_2027():
    """La totale du 2 août 2027 : visible depuis nos lieux + zones mondiales."""
    solaires = detecter_eclipses_solaires()
    eclipse = next(e for e in solaires if e["pic_utc"].strftime("%Y-%m-%d") == "2027-08-02")
    fiche = construire_fiche(eclipse)

    assert fiche["nature"] == "solaire"
    assert fiche["couvertures"], "l'éclipse 2027 doit être visible depuis le sud de la France"
    assert any("Site Beta" in c[0] or "Site Alpha" in c[0] for c in fiche["couvertures"])
    assert fiche["zones"], "zones mondiales requises (specs 3)"
    # Horaires complets par lieu (retour design rev.2)
    for lieu, times in fiche["horaires_par_lieu"].items():
        assert {"debut", "maximum", "fin"} <= set(times)


def test_embed_maquette_3():
    solaires = detecter_eclipses_solaires()
    eclipse = next(e for e in solaires if e["pic_utc"].strftime("%Y-%m-%d") == "2027-08-02")
    fiche = construire_fiche(eclipse)
    payload = construire_embed(fiche, palier="1an", ref_id="ECL-20270802-SOL")

    assert "🌑 ÉCLIPSE SOLAIRE TOTALE" in payload["title"]
    assert "2 AOÛT 2027" in payload["title"]
    assert "ÉCLIPSE" in payload["description"]
    assert "📶📶📶" in payload["description"]  # calcul déterministe
    noms = [f["name"] for f in payload["fields"]]
    assert any("Horaires — " in n for n in noms)   # horaires par lieu
    assert "🗺️ Vu depuis" in noms                  # portée mondiale
    assert payload["footer"]["text"].endswith("ECL-20270802-SOL")
    assert "Rappel 1an" in payload["fields"][-1]["value"]


def _fiche_solaire(obscuration_pct, statut=STATUT_VISIBLE, nature="SOLAIRE TOTALE"):
    return {
        "type_eclipse": nature,
        "nature": "solaire",
        "sous_categorie": "soleil",
        "pic_utc": "2027-08-02T10:07:00+00:00",
        "couvertures": [("Site Alpha", obscuration_pct)],
        "statuts_locaux": {"Site Alpha": statut},
        "obscuration_max_pct": obscuration_pct,
        "seuil_editorial_obscuration": 0.005,
        "horaires_par_lieu": {
            "Site Alpha": {
                "debut": "19h42", "maximum": "20h51", "fin": "21h47",
                "statut": statut, "hauteur_soleil": 12.0,
            }
        },
        "zones": ["France (Paris)"],
    }


@pytest.mark.parametrize("pct", [0.4, 0.5, 1.0, 49.0])
def test_embed_affiche_une_obscuration_partielle_non_nulle(pct):
    """0,4 % ne doit plus devenir « Aucune de nos deux positions »."""
    payload = construire_embed(_fiche_solaire(pct), ref_id="ECL-TEST-SOL")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "Aucune de nos deux positions" not in valeurs
    assert f"{pct:g}".replace(".", ",") + " %" in valeurs
    assert "surface solaire" in valeurs
    assert "filtre certifié" in valeurs


def test_embed_sous_seuil_est_explicitement_qualifie():
    payload = construire_embed(
        _fiche_solaire(0.4, statut=STATUT_VISIBLE_SOUS_SEUIL, nature="SOLAIRE PARTIELLE"),
        ref_id="ECL-TEST-SOL",
    )
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "sous le seuil éditorial" in valeurs


def test_embed_indetermine_n_est_pas_une_absence_de_visibilite():
    fiche = _fiche_solaire(0.0)
    fiche["couvertures"] = []
    fiche["statuts_locaux"] = {"Site Alpha": STATUT_INDETERMINE}
    fiche["horaires_par_lieu"] = {}
    payload = construire_embed(fiche, ref_id="ECL-TEST-SOL")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "Visibilité locale indéterminée" in valeurs
    assert "Aucune de nos deux positions" not in valeurs


def test_ancienne_fiche_sans_couverture_ne_devient_pas_non_visible():
    """Les fiches d'avant P09-B1 n'ont pas de seuil ni de statuts locaux.
    Leur `couvertures=[]` ne doit plus être traduit en absence de visibilité."""
    fiche = _fiche_solaire(0.0)
    fiche.pop("seuil_editorial_obscuration")
    fiche.pop("statuts_locaux")
    fiche["couvertures"] = []
    fiche["horaires_par_lieu"] = {}
    payload = construire_embed(fiche, ref_id="ECL-HERITAGE-SOL")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "non documentée" in valeurs
    assert "Aucune de nos deux positions" not in valeurs


def test_embed_distingue_maximum_geometrique_et_observable():
    fiche = _fiche_solaire(50.0, nature="SOLAIRE PARTIELLE")
    fiche["horaires_par_lieu"]["Site Alpha"].update({
        "maximum_geometrique": "06h10",
        "hauteur_soleil_maximum_geometrique": -8.0,
        "maximum": "07h02",
    })
    payload = construire_embed(fiche, ref_id="ECL-TEST-SOL")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "maximum géométrique à 06h10" in valeurs
    assert "maximum local observable à 07h02" in valeurs
    assert "Soleil à -8°" in valeurs


def test_embed_lunaire_n_affiche_pas_100_pour_une_penombrale():
    fiche = {
        "type_eclipse": "LUNAIRE PÉNOMBRALE",
        "nature": "lunaire", "sous_categorie": "lune",
        "pic_utc": "2027-08-17T07:00:00+00:00",
        "couvertures": [("Site Alpha", None)],
        "statuts_locaux": {"Site Alpha": STATUT_VISIBLE},
        "obscuration_max_pct": None,
        "horaires_par_lieu": {"Site Alpha": {
            "debut": "—", "maximum": "09h00", "fin": "—"}},
        "zones": [],
    }
    payload = construire_embed(fiche, ref_id="ECL-TEST-LUN")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "100%" not in valeurs
    assert "0%" not in valeurs
    assert "Site Alpha" in valeurs


def test_embed_signale_debut_avant_lever_et_fin_apres_coucher():
    fiche = _fiche_solaire(20.0, nature="SOLAIRE PARTIELLE")
    fiche["horaires_par_lieu"]["Site Alpha"].update({
        "debut_avant_lever": True,
        "fin_apres_coucher": True,
        "hauteur_soleil": 4.2,
    })
    payload = construire_embed(fiche, ref_id="ECL-TEST-SOL")
    valeurs = " ".join(f["value"] for f in payload["fields"])
    assert "début avant le lever" in valeurs
    assert "fin après le coucher" in valeurs
    assert "4,2°" in valeurs or "4.2°" in valeurs
