"""
Sentinelle Spatiale · Tests module COMÈTES (3.4)
Physique : solveurs de Kepler (cas analytiques), magnitude standard,
validation contre Horizons (Hartley 2, Δ = 6.728 UA au 29/09/2026).
Cycle : fetch/mocké + BDD/mockée (déjà couverte ailleurs).
"""

import json
import math
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from sentinelle.modules.cometes import cometes_service as cs


# ── Mécanique céleste ────────────────────────────────────────────

def test_kepler_elliptique_cas_analytiques():
    # e = 0 (circulaire) : E = M exactement
    assert abs(cs.solve_kepler_elliptique(1.0, 0.0) - 1.0) < 1e-12
    # Vérification d'équation pour e = 0.5
    E = cs.solve_kepler_elliptique(1.0, 0.5)
    assert abs((E - 0.5 * math.sin(E)) - 1.0) < 1e-9
    # Période complète (égalité modulo 2π)
    E2 = cs.solve_kepler_elliptique(2 * math.pi + 0.1, 0.9)
    M_verif = (E2 - 0.9 * math.sin(E2)) % (2 * math.pi)
    assert abs(M_verif - 0.1) < 1e-6


def test_kepler_hyperbolique_cas_analytiques():
    N = cs.solve_kepler_hyperbolique(2.0, 3.0)
    assert abs((3.0 * math.sinh(N) - N) - 2.0) < 1e-9
    N0 = cs.solve_kepler_hyperbolique(0.0, 6.0)
    assert abs(N0) < 1e-12


def test_position_comete_perihelie():
    """À tp exactement, r = q (passage au périhélie)."""
    elem = {"e": 0.7, "q": 1.2, "tp": 2460000.0, "om": 100.0, "w": 45.0, "i": 10.0}
    x, y, z = cs.position_comete(elem, 2460000.0)
    r = math.sqrt(x * x + y * y + z * z)
    assert abs(r - 1.2) < 1e-9


def test_position_comete_hyperbolique():
    """3I/ATLAS-like (e = 6) : symétrie au périhélie, r croît en s'éloignant."""
    elem = {"e": 6.0, "q": 2.0, "tp": 2460900.0, "om": 322.0, "w": 128.0, "i": 175.0}
    # Symétrie hyperbolique : ±100 jours du périhélie → même r
    avant = cs.position_comete(elem, 2460800.0)
    apres = cs.position_comete(elem, 2461000.0)
    r_av = math.sqrt(sum(c * c for c in avant))
    r_ap = math.sqrt(sum(c * c for c in apres))
    assert abs(r_av - r_ap) < 1e-6
    assert r_av > 2.0
    # Et bien plus loin 100 jours de plus → r croît
    loin = cs.position_comete(elem, 2461150.0)
    r_loin = math.sqrt(sum(c * c for c in loin))
    assert r_loin > r_ap


# ── Magnitude ────────────────────────────────────────────────────

def test_magnitude_formule_standard():
    # Cas de référence : m = M1 + 5·log10(Δ) + K1·log10(r)
    assert abs(cs.magnitude_predite(1.0, 1.0, 10.0, 4.5) - 10.0) < 1e-9
    m = cs.magnitude_predite(2.0, 2.0, 10.0, 5.0)
    assert abs(m - (10.0 + 5 * math.log10(2) + 5 * math.log10(2))) < 1e-9


def test_hartley2_validation_horizons():
    """Le propagateur reproduit Horizons : Δ = 6.728 UA au 2026-09-29."""
    from sentinelle.core.skyfield_engine import _get_ts

    elem = {"e": 0.694, "q": 1.06, "tp": 2457863.958,
            "om": 220.0, "w": 181.0, "i": 13.6}
    t = _get_ts().from_datetime(datetime(2026, 9, 29, tzinfo=timezone.utc))
    pos = cs.position_comete(elem, t.tt)
    terre = cs._terre_ecliptique(t)
    geo = [p - q for p, q in zip(pos, terre)]
    delta = math.sqrt(sum(c * c for c in geo))
    assert abs(delta - 6.728) < 0.05, delta


# ── Fiche complète (calculs réels, DE421 local) ──────────────────

def _elem_proche(now_tt: float) -> dict:
    """Comète fictive proche : périhélie passé de 30 j, brillante."""
    return {"full_name": "X/2026 T1 (Testa)", "e": 0.3, "q": 1.0,
            "tp": now_tt - 30.0, "om": 0.0, "w": 0.0, "i": 0.0,
            "per": 500.0, "M1": 8.0, "K1": 5.0,
            "epoch": None, "ma": None,
            "last_obs": datetime.now(timezone.utc)}


def test_construire_fiche_comete_brillante():
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    fiche = cs.construire_fiche(_elem_proche(now_tt), now)
    assert fiche is not None  # mag ~10 → observable
    # Désignation complète (plusieurs comètes partagent un même nom court)
    assert fiche["designation"] == "X/2026 T1 (Testa)"
    assert fiche["magnitude"] < cs.MAG_OBSERVABLE
    assert 0 < fiche["distance_soleil_ua"] < 5
    assert 0 < fiche["distance_terre_ua"] < 10
    assert set(fiche["hauteurs"]) == {"site_alpha", "site_beta"}
    # Format riche 30/09 : culmination sur 24 h (alt + heure + drapeau)
    for ville in ("site_alpha", "site_beta"):
        v = fiche["hauteurs"][ville]
        assert isinstance(v, dict) and "alt" in v and "heure" in v
        assert isinstance(v["sous_horizon"], bool)
    assert fiche["perihelie"]  # date lisible
    assert "1.4 ans" in fiche["periode"]


def test_fiche_periode_calculee_si_sbdb_omet_per():
    """SBDB omet `per` pour les comètes à longue période — retour 01/10 :
    le champ 📅 disparaissait. Kepler depuis q/e prend le relais
    (a = q/(1−e), P = 365,25·a^1,5 jours)."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    elem = dict(_elem_proche(now_tt), per=None, e=0.7, q=1.0)
    fiche = cs.construire_fiche(elem, now)
    assert fiche is not None
    # a = 3.33 UA → P ≈ 6.1 ans (le `per` officiel aurait dit pareil)
    assert fiche["periode"] == "6.1 ans"


def test_fiche_periode_orbite_ouverte_non_periodique():
    """e ≥ 1 (comète hyperbolique, ex. C/2024 T5 e=1.0023) : elle ne
    reviendra JAMAIS — affiché honnêtement au lieu du champ absent."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    elem = dict(_elem_proche(now_tt), per=None, e=1.0023, q=3.84)
    fiche = cs.construire_fiche(elem, now)
    assert fiche is not None
    assert fiche["periode"] == "non périodique (trajectoire ouverte)"


def test_fiche_periode_quasi_parabolique_sans_fausse_precision():
    """e = 0.9999 (ex. C/2026 C1) : le calcul donnerait ~1,2 million
    d'années — fausse précision interdite → « très longue (> 274 ans) »."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    elem = dict(_elem_proche(now_tt), per=None, e=0.9999, q=1.152)
    fiche = cs.construire_fiche(elem, now)
    assert fiche is not None
    assert fiche["periode"] == "très longue (> 274 ans)"


def test_construire_fiche_comete_lointaine_filtree():
    """Hartley 2 à 23.6 → filtrée (mag ≥ 15)."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    elem = {"full_name": "103P/Hartley 2", "e": 0.694, "q": 1.06,
            "tp": 2457863.958, "om": 220.0, "w": 181.0, "i": 13.6,
            "per": 2370.0, "M1": 16.0, "K1": 4.5}
    assert cs.construire_fiche(elem, now) is None


def test_priorite_publique_des_cometes_aux_jumelles():
    """Le public reçoit aussi les comètes 6,5–9,0 : trop faibles pour le
    seuil général, mais belles aux jumelles. Au-delà, elles restent privées."""
    assert cs.est_prioritaire_publique(6.5) is True
    assert cs.est_prioritaire_publique(9.0) is True
    assert cs.est_prioritaire_publique(9.1) is False


def test_les_trois_cometes_les_plus_brillantes_sont_prioritaires():
    """Même sans comète ≤ 9, le public reçoit les trois meilleures du
    catalogue : les autres restent filtrées par le seuil 6,5."""
    fiches = [
        {"magnitude": 11.4, "priorite_publique": False},
        {"magnitude": 12.2, "priorite_publique": False},
        {"magnitude": 13.0, "priorite_publique": False},
        {"magnitude": 14.6, "priorite_publique": False},
    ]

    cs.marquer_cometes_prioritaires(fiches)

    assert [f["priorite_publique"] for f in fiches] == [
        True, True, True, False
    ]


def test_fiche_marque_la_priorite_publique():
    """La fiche transmise au miroir public doit porter le drapeau, pas
    seulement la magnitude : c'est lui que `_passe_le_seuil` consultera."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    elem = _elem_proche(now_tt)
    with (
        patch.object(cs, "magnitude_predite", return_value=8.5),
    ):
        fiche = cs.construire_fiche(elem, now, avec_visibilite=False)
    assert fiche is not None
    assert fiche["magnitude"] == 8.5
    assert fiche["priorite_publique"] is True


def test_construire_fiche_donnees_incompletes():
    now = datetime.now(timezone.utc)
    elem = {"full_name": "?", "e": None, "q": 1.0, "tp": None,
            "om": 0.0, "w": 0.0, "i": 0.0, "per": None, "M1": 10.0, "K1": 4.5,
            "epoch": None, "ma": None, "last_obs": now}
    assert cs.construire_fiche(elem, now) is None


def test_construire_fiche_orbite_vieille_rejetee():
    """Comète perdue (last_obs très vieux ou absent) → jamais de fiche.
    C'est le cas 5D/Brorsen (perdue depuis 1857) : position = fiction."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    # Orbite "parfaitement brillante" mais aucune observation récente
    elem = {"full_name": "5D/Vieille", "e": 0.3, "q": 1.0,
            "tp": now_tt - 30.0, "om": 0.0, "w": 0.0, "i": 0.0,
            "per": 500.0, "M1": 8.0, "K1": 5.0,
            "epoch": None, "ma": None, "last_obs": None}
    assert cs.construire_fiche(elem, now) is None


# ── Fetch catalogue (mocké) ──────────────────────────────────────

def test_fetch_catalogue_parsing():
    reponse = MagicMock()
    reponse.json.return_value = {
        "fields": ["full_name", "epoch", "ma", "e", "q", "tp", "om", "w", "i", "per", "M1", "K1", "last_obs"],
        "data": [
            ["1P/Halley", "2439875.5", "274.38", "0.967", "0.586", "2446467.4", "58.4", "111.3", "162.3", "27509.0", "5.5", "8.0", "1994-01-11"],
            ["2P/Encke", "2460062.5", "307.08", "0.848", "0.336", "2460240.0", "334.6", "186.5", "11.8", "1208.0", "15.7", "4.5", "2026-09-20"],
        ],
    }
    with patch.object(cs.requests, "get", return_value=reponse):
        catalogue = cs.fetch_catalogue()
    assert len(catalogue) == 2
    halley = catalogue[0]
    assert halley["full_name"] == "1P/Halley"
    assert abs(halley["e"] - 0.967) < 1e-9
    assert abs(halley["tp"] - 2446467.4) < 1e-6
    assert abs(halley["epoch"] - 2439875.5) < 1e-6
    assert halley["last_obs"].year == 1994  # comète perdue → sera filtrée
    assert halley["M2"] is None and halley["K2"] is None


# ── Embed ────────────────────────────────────────────────────────

def _fiche_fixe(oeil_nu: bool = False) -> dict:
    return {
        "nom": "C/2026 A1 (Testa)", "designation": "C/2026 A1",
        "magnitude": 5.2 if oeil_nu else 12.0,
        "oeil_nu": oeil_nu,
        "distance_terre_ua": 1.4, "distance_soleil_ua": 1.1,
        "hauteurs": {"site_alpha": 34.0, "site_beta": 37.0},
        "perihelie": "12/04/2026", "q_ua": 0.9, "periode": "6.5 ans",
        "excentricite": 0.7,
    }


def _fiche_avec_fenetre() -> dict:
    """Fiche complète avec une fenêtre traversant minuit (cas BUG-006)."""
    base = datetime(2026, 11, 29, 22, 50, tzinfo=timezone.utc)
    echantillons = [
        _ech(base + timedelta(minutes=10 * i), 30.0, -20.0)
        for i in range(4)
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    assert len(fenetres) == 1
    fiche = _fiche_fixe()
    fiche["visibilite"] = {
        "statut": "favorable",
        "lieux": {
            "site_alpha": {
                "nom": "Site Alpha",
                "statut": "favorable",
                "fenetres": fenetres,
            },
        },
    }
    return fiche


def test_embed_comete_telescope():
    d = cs.construire_embed(_fiche_fixe())
    assert "C/2026 A1" in d["title"]
    assert "ŒIL NU" not in d["title"]
    valeurs = " ".join(f["value"] for f in d["fields"])
    assert "12.0" in valeurs and "Site Alpha" in valeurs and "Site Beta" in valeurs
    assert "Réf. " in d["footer"]["text"]


def test_embed_comete_oeil_nu_ne_promet_pas_l_observation():
    d = cs.construire_embed(_fiche_fixe(oeil_nu=True))
    # Le seuil photométrique est une prédiction, pas une garantie locale.
    champ = next(f for f in d["fields"] if "Seuil photométrique" in f["name"])
    assert "pas une garantie" in champ["value"]
    magnitude = next(f["value"] for f in d["fields"] if "Magnitude" in f["name"])
    assert "sans garantie" in magnitude
    assert "à l'œil nu" not in magnitude


def test_alt_txt_sous_horizon():
    fiche = _fiche_fixe()
    fiche["hauteurs"] = {"site_alpha": None, "site_beta": None}
    txt = cs._alt_france_txt(fiche)
    assert "non calculé" in txt and "aucune conclusion de visibilité" in txt


def test_alt_txt_culmination_format_riche():
    """Retour 30/09 : altitude maximale + heure de culmination (pas une
    mesure figée à 22h qui peut être sous l'horizon)."""
    fiche = _fiche_fixe()
    fiche["hauteurs"] = {
        "site_alpha": {"alt": 34, "heure": "23h20", "sous_horizon": False},
        "site_beta": {"alt": 37, "heure": "23h20", "sous_horizon": False},
    }
    txt = cs._alt_france_txt(fiche)
    assert "Site Alpha 34° (maximum géométrique à 23h20)" in txt
    assert "Site Beta 37° (maximum géométrique à 23h20)" in txt


def test_alt_txt_culmination_negative_honnete():
    """Une comète qui culmine sous l'horizon : le signe négatif s'affiche
    (jamais visible chez nous) au lieu d'un faux 'sous l'horizon ce soir'."""
    fiche = _fiche_fixe()
    fiche["hauteurs"] = {
        "site_alpha": {"alt": -39, "heure": "12h40", "sous_horizon": True},
        "site_beta": {"alt": -41, "heure": "12h40", "sous_horizon": True},
    }
    txt = cs._alt_france_txt(fiche)
    assert "-39°" in txt and "maximum géométrique à 12h40" in txt


def test_perihelie_passe_dit_honnetement_passe():
    """Retour 30/09 : des périhélies 2019/2005 affichés sans contexte
    laissaient croire à un passage À VENIR."""
    from datetime import datetime, timedelta, timezone

    fiche = _fiche_fixe()
    fiche["perihelie"] = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%d/%m/%Y")
    fiche["q_ua"] = 0.9
    txt = cs._perihelie_txt(fiche)
    assert "passé" in txt and "il y a" in txt and "0.9 UA" in txt

    fiche["perihelie"] = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%d/%m/%Y")
    txt = cs._perihelie_txt(fiche)
    assert "dans" in txt and "j (" in txt


def test_fenetre_visibilite_ancienne_fiche_ne_conclut_pas():
    """Retour 30/09 : ce champ ne contient pas des distances. P09-B2 :
    une fiche antérieure sans calcul local ne doit pas affirmer une
    visibilité déduite de la seule culmination."""
    fiche = _fiche_fixe()
    fiche["hauteurs"] = {
        "site_alpha": {"alt": 34, "heure": "23h20", "sous_horizon": False},
        "site_beta": {"alt": 37, "heure": "23h20", "sous_horizon": False},
    }
    txt = cs._fenetre_visibilite_txt(fiche)
    assert "non recalculée" in txt and "culmination seule" in txt
    assert "Visible ces nuits-ci" not in txt
    assert "UA" not in txt


# ── Visibilité locale P09-B2 ─────────────────────────────────────

def _ech(dt, alt, soleil, etat=None):
    return {
        "dt": dt,
        "comete_alt": alt,
        "azimut": 270.0,
        "soleil_alt": soleil,
        "elongation": 45.0,
        "etat": etat or cs._classer_condition(alt, soleil),
    }


def test_conditions_editoriales_aux_seuils():
    assert cs._classer_condition(20.0, -18.0) == "favorable_nuit"
    assert cs._classer_condition(20.0, -17.9) == "favorable_crepuscule"
    assert cs._classer_condition(20.0, -12.0) == "favorable_crepuscule"
    assert cs._classer_condition(20.0, -11.9) == "marginale"
    assert cs._classer_condition(10.0, -12.0) == "marginale"
    assert cs._classer_condition(9.9, -20.0) == "aucune"
    assert cs._classer_condition(20.0, -5.9) == "aucune"


def test_culmination_diurne_ne_cree_aucune_fenetre():
    """Défaut P09 reproduit : une comète haute en plein jour n'est pas
    observable, même si sa culmination géométrique est spectaculaire."""
    base = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    echantillons = [
        _ech(base + timedelta(minutes=10 * i), 80.0, 35.0)
        for i in range(5)
    ]
    assert cs._segmenter_fenetres(echantillons) == []


def test_fenetre_apres_coucher_soleil_malgre_culmination_diurne():
    base = datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc)
    echantillons = [
        _ech(base, 80.0, 3.0),
        _ech(base + timedelta(minutes=10), 40.0, -13.0),
        _ech(base + timedelta(minutes=20), 25.0, -16.0),
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    assert len(fenetres) == 1
    assert fenetres[0]["debut_heure"] == "18h10"
    assert fenetres[0]["niveau"] == "favorable_crepuscule"


def test_fenetre_nuit_astronomique_et_crepuscule():
    base = datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc)
    echantillons = [
        _ech(base, 22.0, -12.0),
        _ech(base + timedelta(minutes=10), 30.0, -15.0),
        _ech(base + timedelta(minutes=20), 35.0, -20.0),
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    assert len(fenetres) == 1
    assert fenetres[0]["niveau"] == "favorable_nuit"
    assert fenetres[0]["meilleur"]["alt"] == 35.0


def test_marginal_n_est_pas_fusionne_avec_favorable():
    """Le maximum d'une portion marginale ne doit pas devenir le meilleur
    instant d'une fenêtre favorable (défaut observé : 72° annoncés à un
    Soleil encore à −6°)."""
    base = datetime(2026, 11, 29, 16, 30, tzinfo=timezone.utc)
    fenetres = cs._segmenter_fenetres([
        _ech(base, 72.0, -6.0),
        _ech(base + timedelta(minutes=10), 70.0, -10.0),
        _ech(base + timedelta(minutes=20), 66.0, -13.0),
        _ech(base + timedelta(minutes=30), 64.0, -19.0),
    ])
    assert len(fenetres) == 2
    assert fenetres[0]["niveau"] == "marginale"
    assert fenetres[0]["meilleur"]["alt"] == 72.0
    assert fenetres[1]["niveau"] == "favorable_nuit"
    assert fenetres[1]["meilleur"]["alt"] == 66.0
    assert fenetres[1]["debut_heure"] == "17h50"


def test_hauteur_insuffisante_reste_marginale():
    base = datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc)
    fenetres = cs._segmenter_fenetres([
        _ech(base, 12.0, -20.0),
        _ech(base + timedelta(minutes=10), 15.0, -20.0),
    ])
    assert len(fenetres) == 1
    assert fenetres[0]["niveau"] == "marginale"


def test_fenetre_traversant_minuit_reste_unique():
    base = datetime(2026, 11, 29, 23, 40, tzinfo=timezone.utc)
    fenetres = cs._segmenter_fenetres([
        _ech(base, 30.0, -20.0),
        _ech(base + timedelta(minutes=10), 32.0, -22.0),
        _ech(base + timedelta(minutes=20), 33.0, -24.0),
        _ech(base + timedelta(minutes=30), 31.0, -25.0),
    ])
    assert len(fenetres) == 1
    assert fenetres[0]["debut_heure"] == "0h40"
    assert fenetres[0]["fin_heure"] == "1h10"


def test_fenetre_traversant_minuit_affiche_les_dates():
    """Une fenêtre 23h50 → 00h20 ne doit pas s'afficher « 23h50–0h20 »
    sans dates : l'ordre paraîtrait inversé."""
    base = datetime(2026, 11, 29, 22, 50, tzinfo=timezone.utc)
    echantillons = [
        _ech(base + timedelta(minutes=10 * i), 30.0, -20.0)
        for i in range(4)
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    assert len(fenetres) == 1
    resume = cs._resume_fenetre(fenetres[0])
    assert "29 novembre à 23h50" in resume
    assert "30 novembre à 0h20" in resume
    assert "–" in resume


def test_fenetres_visibilite_sont_serialisables_json():
    """BUG-006 (02/12/2026) : `debut`/`fin` étaient des datetime bruts.

    `run_cometes` passait la fiche à `db.creer_event`, qui faisait
    `json.dumps` : le cycle plantait toutes les 3 h avant toute création
    ou publication. La fenêtre doit être sérialisable dès sa construction,
    sans encodeur global qui masquerait les types.
    """
    base = datetime(2026, 11, 29, 22, 50, tzinfo=timezone.utc)
    echantillons = [
        _ech(base + timedelta(minutes=10 * i), 30.0, -20.0)
        for i in range(4)
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    assert len(fenetres) == 1

    payload = json.dumps({"fenetres": fenetres})
    relue = json.loads(payload)["fenetres"][0]
    assert relue["debut"] == "2026-11-29T22:50:00+00:00"
    assert relue["fin"] == "2026-11-29T23:20:00+00:00"
    assert cs._instant_depuis_iso(relue["debut"]) == base
    assert "29 novembre à 23h50" in cs._resume_fenetre(relue)


def test_fiche_reelle_visibilite_est_serialisable_json():
    """Le calcul P09 réel (DE421 + deux lieux) doit produire une fiche
    directement sérialisable : c'est ce que `creer_event` reçoit."""
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime(2026, 11, 29, 22, 50, tzinfo=timezone.utc)
    now_tt = _get_ts().from_datetime(now).tt
    fiche = cs.construire_fiche(_elem_proche(now_tt), now)
    assert fiche is not None
    fenetres = [
        fenetre
        for lieu in fiche["visibilite"]["lieux"].values()
        for fenetre in lieu["fenetres"]
    ]
    assert fenetres
    assert all(isinstance(f["debut"], str) for f in fenetres)
    assert all(f["debut"].endswith("+00:00") for f in fenetres)
    json.dumps(fiche, ensure_ascii=False)


def test_fiche_comete_avec_fenetre_est_persistee_et_relue():
    """BUG-006 : la fiche réelle doit traverser `creer_event` puis
    `maj_event` et être relue avec ses instants ISO UTC."""
    fiche = _fiche_avec_fenetre()
    event_id = cs.db.creer_event(
        categorie="cometes",
        titre="Comète C/2026 A1",
        donnees_brutes=fiche,
        source="sbdb",
        external_id="C-2026A1-TEST",
    )
    relu = cs.db.get_event(event_id)
    fenetre = relu["donnees_brutes"]["visibilite"]["lieux"]["site_alpha"]["fenetres"][0]
    assert fenetre["debut"] == "2026-11-29T22:50:00+00:00"
    assert fenetre["fin"] == "2026-11-29T23:20:00+00:00"
    assert "29 novembre à 23h50" in cs._resume_fenetre(fenetre)

    cs.db.maj_event(event_id, donnees_brutes=fiche)
    relu = cs.db.get_event(event_id)
    fenetre = relu["donnees_brutes"]["visibilite"]["lieux"]["site_alpha"]["fenetres"][0]
    assert fenetre["debut"] == "2026-11-29T22:50:00+00:00"


def test_run_cometes_persiste_et_ne_duplique_pas():
    """Cycle simulé : création réelle en BDD jetable, puis second passage
    sans doublon. Le défaut BUG-006 se produisait avant `creer_event`."""
    fiche = _fiche_avec_fenetre()
    with (
        patch.object(cs, "cometes_observables", return_value=[fiche]),
        patch.object(cs, "_creer_palier_perihelie", return_value=False),
        patch.object(cs.discord_sender, "send_embed", return_value="555"),
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs.db, "get_paliers_a_envoyer", return_value=[]),
        patch("sentinelle.core.scheduler.programmer_reveils_categorie"),
        patch("sentinelle.core.journal_silencieux.flush"),
    ):
        assert cs.run_cometes(dry_run=False) == 1
        assert cs.run_cometes(dry_run=False) == 0

    events = cs.db.get_events_par_categorie("cometes")
    assert len(events) == 1
    fenetre = events[0]["donnees_brutes"]["visibilite"]["lieux"]["site_alpha"]["fenetres"][0]
    assert fenetre["debut"] == "2026-11-29T22:50:00+00:00"


def test_changement_heure_paris_est_respecte():
    """Le 29/03/2026 à 01:30 UTC, Paris est déjà à 03h30 (CEST) ;
    le 28/03 à la même heure UTC, Paris est à 02h30 (CET)."""
    assert cs.formater_heure_paris(
        datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)
    ) == "3h30"
    assert cs.formater_heure_paris(
        datetime(2026, 3, 28, 1, 30, tzinfo=timezone.utc)
    ) == "2h30"


def test_fenetre_tronquee_par_horizon_est_signalee():
    base = datetime(2026, 11, 29, 22, 0, tzinfo=timezone.utc)
    echantillons = [
        _ech(base + timedelta(minutes=10 * i), 30.0, -20.0)
        for i in range(4)
    ]
    fenetres = cs._segmenter_fenetres(echantillons)
    cs._marquer_limites_horizon(fenetres, echantillons)
    assert fenetres[0]["limite_fin_horizon"] is True
    assert "fin de l'horizon de calcul" in cs._resume_fenetre(fenetres[0])


def test_deux_fenetres_distinctes_ne_sont_pas_fusionnees():
    base = datetime(2026, 11, 29, 19, 0, tzinfo=timezone.utc)
    fenetres = cs._segmenter_fenetres([
        _ech(base, 25.0, -15.0),
        _ech(base + timedelta(minutes=10), 22.0, -16.0),
        _ech(base + timedelta(minutes=20), 5.0, -17.0, "aucune"),
        _ech(base + timedelta(minutes=30), 21.0, -20.0),
    ])
    assert len(fenetres) == 2
    assert fenetres[0]["debut_heure"] != fenetres[1]["debut_heure"]


def _visibilite_fictive(statut, niveau="favorable_nuit"):
    return {
        "statut": statut,
        "lieux": {
            "site_alpha": {
                "nom": "Site Alpha",
                "statut": statut if statut != "favorable" else "favorable",
                "fenetres": ([{
                    "debut_heure": "20h10", "fin_heure": "22h30",
                    "niveau": niveau,
                    "meilleur": {
                        "alt": 31.0, "heure": "21h20",
                        "azimut": 225.0, "direction": "sud-ouest",
                    },
                }] if statut in ("favorable", "marginale") else []),
            }
        },
    }


def test_texte_fenetre_favorable_et_marginale():
    fiche = _fiche_fixe()
    fiche["visibilite"] = _visibilite_fictive("favorable")
    txt = cs._fenetre_visibilite_txt(fiche)
    assert "Fenêtre locale favorable" in txt
    assert "20h10–22h30" in txt and "31.0°" in txt

    fiche["visibilite"] = _visibilite_fictive("marginale", "marginale")
    txt = cs._fenetre_visibilite_txt(fiche)
    assert "Conditions marginales" in txt


def test_texte_absence_de_fenetre_n_est_pas_une_impossibilite():
    fiche = _fiche_fixe()
    fiche["visibilite"] = _visibilite_fictive("aucune_fenetre")
    txt = cs._fenetre_visibilite_txt(fiche)
    assert "Aucune fenêtre" in txt
    assert "échantillon de 24 h" in txt
    assert "impossibilité absolue" in txt


def test_texte_donnees_insuffisantes_et_non_evalue():
    fiche = _fiche_fixe()
    fiche["visibilite"] = {"statut": "indetermine", "lieux": {}}
    assert "Données insuffisantes" in cs._fenetre_visibilite_txt(fiche)
    fiche["visibilite"] = {"statut": "non_evalue", "raison": "plafond"}
    assert "non calculée" in cs._fenetre_visibilite_txt(fiche)


def test_magnitude_est_qualifiee_et_k1_absent_est_signale():
    from sentinelle.core.skyfield_engine import _get_ts

    now = datetime.now(timezone.utc)
    elem = _elem_proche(_get_ts().from_datetime(now).tt)
    elem["K1"] = None
    with patch.object(cs, "magnitude_predite", return_value=8.5):
        fiche = cs.construire_fiche(elem, now, avec_visibilite=False)
    assert fiche["magnitude_nature"].startswith("estimation")
    assert "hypothèse" in fiche["magnitude_nature"]
    assert fiche["magnitude_hypotheses"]["K1_source"].startswith("hypothèse")
    assert fiche["magnitude_hypotheses"]["K1_est_mesure"] is False


def test_plafond_de_cometes_evaluees_est_borne():
    catalogue = [{"M1": 10.0} for _ in range(cs.MAX_COMETES_VISIBILITE + 3)]
    with (
        patch.object(cs, "fetch_catalogue", return_value=catalogue),
        patch.object(
            cs, "construire_fiche",
            side_effect=lambda *a, **k: {"magnitude": 12.0},
        ),
        patch.object(cs, "_conditions_ciel", return_value={"samples": {}}),
        patch.object(cs, "fenetres_visibilite", return_value={
            "statut": "indetermine", "fenetres": [], "meilleur": None,
            "hauteurs": None,
        }) as mock_fenetres,
    ):
        fiches = cs.cometes_observables(datetime.now(timezone.utc))
    assert len(fiches) == cs.MAX_COMETES_VISIBILITE + 3
    assert mock_fenetres.call_count == cs.MAX_COMETES_VISIBILITE
    assert sum(1 for f in fiches if f["visibilite"]["statut"] == "non_evalue") == 3


# ── Anti-doublon par seuil ───────────────────────────────────────

def test_external_id_seuil_separe():
    obs = cs._external_id(_fiche_fixe(oeil_nu=False))
    nu = cs._external_id(_fiche_fixe(oeil_nu=True))
    assert obs.endswith("-OBS") and nu.endswith("-NU")
    assert obs != nu  # une comète qui devient œil nu → nouvelle alerte


# ── Cycle (moteur mocké) ─────────────────────────────────────────

def test_run_cometes_nouvelles_cometes():
    fiches = [_fiche_fixe(), _fiche_fixe(oeil_nu=True)]
    with (
        patch.object(cs, "cometes_observables", return_value=fiches),
        patch.object(cs.db, "get_event_par_source", return_value=None),
        patch.object(cs.db, "creer_event", return_value=1) as mock_creer,
        patch.object(cs.db, "enregistrer_message_discord") as mock_msg,
        patch.object(cs.discord_sender, "send_embed", return_value="555") as mock_send,
    ):
        actions = cs.run_cometes(dry_run=False)
    assert actions == 2
    assert mock_creer.call_count == 2
    assert mock_send.call_count == 2
    assert mock_msg.call_count == 2


def test_run_cometes_doublon():
    with (
        patch.object(cs, "cometes_observables", return_value=[_fiche_fixe()]),
        patch.object(cs.db, "get_event_par_source", return_value={"id": 3}),
        patch.object(cs.db, "creer_event") as mock_creer,
    ):
        actions = cs.run_cometes(dry_run=False)
    assert actions == 0
    mock_creer.assert_not_called()


def test_run_cometes_dry_run_ne_cree_rien():
    with (
        patch.object(cs, "cometes_observables", return_value=[_fiche_fixe()]),
        patch.object(cs.db, "get_event_par_source", return_value=None),
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.discord_sender, "send_embed") as mock_send,
    ):
        actions = cs.run_cometes(dry_run=True)
    assert actions == 1
    mock_creer.assert_not_called()
    mock_send.assert_not_called()


def test_run_cometes_rattrapage_palier_perihelie():
    """Comète créée par l'ANCIEN code (avant 14d0a6c) : pas de palier J-3
    ni de réf stable → le cycle les ajoute silencieusement, sans repost."""
    event_herite = {
        "id": 7,
        "donnees_brutes": {  # fiche stockée SANS ref_id (ancien code)
            "designation": "C/2026 A1",
            "magnitude": 12.0,
            "perihelie": "12/04/2027",  # futur → palier programmable
            "q_ua": 0.9,
        },
    }
    with (
        patch.object(cs, "cometes_observables", return_value=[_fiche_fixe()]),
        patch.object(cs.db, "get_event_par_source", return_value=event_herite),
        patch.object(cs.db, "get_paliers_par_event", return_value=[]) as mock_paliers,
        patch.object(cs.db, "creer_palier") as mock_creer_palier,
        patch.object(cs.db, "maj_event") as mock_maj,
        patch.object(cs.db, "creer_event") as mock_creer,
        patch.object(cs.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(cs.discord_sender, "send_embed") as mock_send,
        patch("sentinelle.core.journal_silencieux.flush"),
    ):
        actions = cs.run_cometes(dry_run=False)
    assert actions == 0                      # rien reposté
    mock_send.assert_not_called()
    mock_creer.assert_not_called()
    mock_paliers.assert_called_once_with(7)
    mock_creer_palier.assert_called_once()   # palier J-3 créé rétroactivement
    args = mock_creer_palier.call_args.args
    assert args[0] == 7 and args[1] == cs.RAPPEL_PERIHELIE
    mock_maj.assert_called_once()            # réf stable gravée dans la fiche


# ── Anti-flood + rappel J-3 périhélie (retour 30/09) ──────────

def test_run_cometes_max_4_nouvelles_par_cycle():
    """7 comètes d'un coup = flood : 4 max par cycle, le reste en report
    discret (journal silencieux), rattrapé au cycle suivant."""
    fiches = []
    for i in range(7):
        f = _fiche_fixe()
        f["designation"] = f"C/2026 B{i}"
        f["nom"] = f["designation"]
        fiches.append(f)
    with (
        patch.object(cs, "cometes_observables", return_value=fiches),
        patch.object(cs.db, "get_event_par_source", return_value=None),
        patch.object(cs.db, "creer_event", return_value=1),
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs.db, "creer_palier"),
        patch.object(cs, "_creer_palier_perihelie", return_value=False),
        patch.object(cs.db, "get_paliers_a_envoyer", return_value=[]),
        patch.object(cs, "flush_discret", create=True),
        patch.object(cs.discord_sender, "send_embed", return_value="555") as mock_send,
        patch("sentinelle.core.journal_silencieux.noter_mouvement_discret") as mock_discret,
        patch("sentinelle.core.journal_silencieux.flush"),
    ):
        actions = cs.run_cometes(dry_run=False)
    assert mock_send.call_count == cs.MAX_NOUVELLES_PAR_CYCLE == 4
    assert actions == 4
    assert mock_discret.call_count == 3  # 3 comètes reportées discrètement


def test_palier_perihelie_programme_si_future():
    """Demande 30/09 : rappel J-3 du périhélie, programmé comme les autres
    paliers du projet (éclipses, météores…)."""
    from datetime import datetime, timedelta, timezone

    fiche = _fiche_fixe()
    fiche["perihelie"] = (datetime.now(timezone.utc) + timedelta(days=10)).strftime("%d/%m/%Y")
    with patch.object(cs.db, "creer_palier") as mock_palier:
        assert cs._creer_palier_perihelie(fiche, event_id=42) is True
    event_id_arg, palier, date_iso = mock_palier.call_args.args
    assert event_id_arg == 42
    assert palier == "3j"
    date_rappel = datetime.fromisoformat(date_iso)
    j3 = datetime.strptime(fiche["perihelie"], "%d/%m/%Y").replace(tzinfo=timezone.utc) - timedelta(days=3)
    assert date_rappel == j3


def test_palier_perihelie_pas_si_trop_proche():
    """Périhélie dans 2 jours : le J-3 serait déjà passé → pas de palier."""
    from datetime import datetime, timedelta, timezone

    fiche = _fiche_fixe()
    fiche["perihelie"] = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%d/%m/%Y")
    with patch.object(cs.db, "creer_palier") as mock_palier:
        assert cs._creer_palier_perihelie(fiche, event_id=42) is False
    mock_palier.assert_not_called()


def test_ref_comete_stable_entre_detection_et_rappel():
    """La réf du rappel = celle stockée à la détection (convention specs 5 :
    une réf identifie un ÉVÉNEMENT ; les identiques DUS AU BUG sont corrigés
    par l'unicité, pas en cassant la stabilité d'un même événement)."""
    fiche = _fiche_fixe()
    fiche["ref_id"] = "COM-20260920-C2026A1"
    d = cs.construire_embed(fiche, palier="3j")
    assert "COM-20260920-C2026A1" in d["footer"]["text"]


def test_rappel_envoye_marque_palier():
    """Moteur d'échéances comètes : même contrat que les autres modules."""
    import json
    from datetime import datetime, timedelta, timezone

    fiche = _fiche_fixe()
    fiche["ref_id"] = "COM-20260920-C2026A1"
    palier_row = {"id": 7, "event_id": 1, "palier": "3j"}
    event = {
        "id": 1, "categorie": "cometes", "statut": "a_venir",
        "donnees_brutes": json.dumps(fiche),
    }
    with (
        patch.object(cs, "cometes_observables", return_value=[]),
        patch.object(cs.db, "get_paliers_a_envoyer", return_value=[palier_row]),
        patch.object(cs.db, "get_event", return_value=event),
        patch.object(cs.db, "marquer_palier_envoye") as mock_marque,
        patch.object(cs.db, "enregistrer_message_discord"),
        patch.object(cs.discord_sender, "send_embed", return_value="558") as mock_send,
        patch("sentinelle.core.journal_silencieux.flush"),
    ):
        nb = cs.run_cometes(dry_run=False)
    assert nb == 1
    mock_send.assert_awaited_once() if hasattr(mock_send, "assert_awaited_once") else mock_send.assert_called_once()
    mock_marque.assert_called_once_with(7)
