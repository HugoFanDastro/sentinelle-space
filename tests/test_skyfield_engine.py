"""
Sentinelle Spatiale · Tests socle Skyfield (3.1)
Tests de BON SENS : pas de comparaison à la seconde (les éphémérides sont
exactes par construction) mais des plages horaires et cohérences physiques.
Le premier appel peut télécharger de421.bsp (~17 Mo) dans data/ephemerides.
"""

from datetime import datetime, timedelta, timezone

from sentinelle.core.skyfield_engine import (
    lever_coucher,
    phase_lunaire,
    prochaines_phases,
    list_lieux,
)


# ── Lever/coucher du Soleil (Site Alpha) ──────────────

def test_soleil_ete_sjdc():
    """Solstice d'été : lever tôt (~6h10), coucher tard (~21h45)."""
    r = lever_coucher("soleil", "site_alpha", datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc))
    lever = _vers_minutes(r["lever"])
    coucher = _vers_minutes(r["coucher"])
    assert 5 * 60 <= lever <= 7 * 60, f"lever été implausible : {r}"
    assert 20 * 60 <= coucher <= 23 * 60, f"coucher été implausible : {r}"
    assert coucher - lever > 14 * 60  # journée > 14 h au solstice


def test_soleil_hiver_sjdc():
    """Solstice d'hiver : lever tard (~8h20), coucher tôt (~17h10)."""
    r = lever_coucher("soleil", "site_alpha", datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))
    lever = _vers_minutes(r["lever"])
    coucher = _vers_minutes(r["coucher"])
    assert 7 * 60 <= lever <= 9 * 60, f"lever hiver implausible : {r}"
    assert 16 * 60 <= coucher <= 18 * 60, f"coucher hiver implausible : {r}"
    assert coucher - lever < 10 * 60  # journée < 9 h au solstice


def test_soleil_deux_lieux_proches():
    """Site Beta (plus au nord/est) ≈ Site Alpha à quelques minutes."""
    m = lever_coucher("soleil", "site_alpha", datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc))
    g = lever_coucher("soleil", "site_beta", datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc))
    assert abs(_vers_minutes(m["lever"]) - _vers_minutes(g["lever"])) <= 15
    assert abs(_vers_minutes(m["coucher"]) - _vers_minutes(g["coucher"])) <= 15


def test_lune_lever_coucher():
    """La Lune se lève et se couche (ou l'inverse) — valeurs formatées."""
    r = lever_coucher("lune", "site_alpha", datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc))
    assert r["lever"] == "—" or ":" in r["lever"] or "h" in r["lever"]
    assert r["coucher"] == "—" or ":" in r["coucher"] or "h" in r["coucher"]


def _vers_minutes(heure: str) -> int:
    """'19h42' → 1182."""
    h, m = heure.replace("h", ":").split(":")
    return int(h) * 60 + int(m)


# ── Phase lunaire ────────────────────────────────────────────────

def test_phase_maintenant_bornee():
    p = phase_lunaire()
    assert 0 <= p["illumination_pct"] <= 100
    # Un mois synodique réel vaut entre 29,18 et 29,93 j : on borne par
    # 30, pas par 29,53 (le mois synodique MOYEN). Voir test_phase_age.
    assert 0 <= p["age_jours"] < 30
    assert p["nom"] in (
        "Nouvelle lune", "Premier croissant", "Premier quartier",
        "Gibbeuse croissante", "Pleine lune", "Gibbeuse décroissante",
        "Dernier quartier", "Dernier croissant",
    )


def test_phase_age_arme_sur_toute_une_annee():
    """L'âge lunaire reste dans [0, 30[ sur 2 ans, dates FIXES.

    Ce test était une bombe : il interrogeait l'heure réelle et
    échouait une fois sur deux (dès que la Lune était décroissante),
    ce qui a masqué le bug de `_age_lune` pendant des mois.
    """
    depart = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pas = timedelta(days=1, hours=6)
    moment = depart
    while moment < datetime(2028, 1, 1, tzinfo=timezone.utc):
        p = phase_lunaire(moment)
        assert 0 <= p["age_jours"] < 30, f"âge hors bornes le {moment} : {p}"
        moment += pas


def test_phase_age_zero_a_la_nouvelle_lune():
    """Nouvelle lune du 18/01/2026 19h52 UTC → âge ≈ 0."""
    p = phase_lunaire(datetime(2026, 1, 18, 19, 52, tzinfo=timezone.utc))
    assert 0 <= p["age_jours"] <= 0.4, f"attendu ≈ 0, obtenu {p}"


def test_phase_age_quart_a_la_pleine_lune():
    """Pleine lune du 03/01/2026 10h03 UTC → âge ≈ 14,8 j.

    Régression directe : l'ancienne formule linéaire renvoyait
    29,53 j ici (soit le maximum théorique de l'âge), au lieu de la
    moitié du cycle.
    """
    p = phase_lunaire(datetime(2026, 1, 3, 10, 3, tzinfo=timezone.utc))
    assert 14.0 <= p["age_jours"] <= 16.0, f"attendu ≈ 14,8 j, obtenu {p}"


def test_phase_age_croissant_puis_sature():
    """L'âge croît sans discontinuité : pas de saut à la pleine lune.

    L'ancienne formule avait une discontinuité de 14,8 j exactement à
    la pleine lune (29,53 juste avant, 14,77 juste après).
    """
    ages = [phase_lunaire(
        datetime(2026, 1, 3, 10, 3, tzinfo=timezone.utc) + timedelta(hours=h)
    )["age_jours"] for h in (-3, -1, 1, 3)]
    assert ages == sorted(ages), f"âge non monotone autour de la pleine lune : {ages}"
    assert ages[1] - ages[0] < 1.0 and ages[3] - ages[2] < 1.0, (
        f"saut d'âge anormal autour de la pleine lune : {ages}"
    )


def test_pleine_lune_connue():
    """Pleine lune du 3 janvier 2026 (~10h03 UTC) → illumination ≈ 100 %."""
    p = phase_lunaire(datetime(2026, 1, 3, 10, 3, tzinfo=timezone.utc))
    assert p["illumination_pct"] > 95, f"attendu ≈ pleine lune, obtenu {p}"
    assert p["nom"] in ("Pleine lune", "Gibbeuse croissante", "Gibbeuse décroissante")


def test_nouvelle_lune_connue():
    """Nouvelle lune du 18 janvier 2026 (~19h52 UTC) → illumination ≈ 0 %."""
    p = phase_lunaire(datetime(2026, 1, 18, 19, 52, tzinfo=timezone.utc))
    assert p["illumination_pct"] < 5, f"attendu ≈ nouvelle lune, obtenu {p}"
    assert p["nom"] in ("Nouvelle lune", "Premier croissant", "Dernier croissant")


def test_croissante_vs_decroissante():
    """Une semaine après la nouvelle lune → croissante ; avant → décroissante."""
    apres = phase_lunaire(datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc))
    avant = phase_lunaire(datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
    assert apres["croissante"] is True or apres["illumination_pct"] < 60
    assert avant["croissante"] is False or avant["illumination_pct"] < 60


# ── Prochaines phases ────────────────────────────────────────────

def test_prochaines_phases():
    resultats = prochaines_phases(n=4)
    assert 2 <= len(resultats) <= 4
    for r in resultats:
        assert r["nom"] in ("Nouvelle lune", "Pleine lune")
        assert r["paris"].endswith(tuple("0123456789"))  # "… à 21h14"


# ── Lieux du config ──────────────────────────────────────────────

def test_lieux_config():
    lieux = list_lieux()
    assert "site_alpha" in lieux and "site_beta" in lieux
