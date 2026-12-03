"""
🔭 SENTINELLE SPATIALE — Socle Skyfield (3.1)

Calculs astronomiques locaux à partir des éphémérides DE421 (JPL, 1900-2050,
17 Mo — jamais versionnées, téléchargées une fois dans data/ephemerides/).
Utilisé par les modules de calcul : éclipses (3.2), météores (3.3), comètes
(3.4), transits (3.5), ciel du soir (3.6).

Tout est calculé en UTC, converti en heure de Paris uniquement à l'affichage
(règle specs 8). Les lieux de calcul viennent du config.yaml : les clés
historiques ``site_alpha``/``site_beta`` restent prioritaires en production,
sinon les deux premiers sites déclarés sont utilisés.
"""

import logging
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sentinelle.core.config import config

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")
EPHEMERIDES_DIR = Path("data") / "ephemerides"
_DE421 = "de421.bsp"

# Instances partagées (chargées une seule fois par processus)
_loader = None
_ephemerides = None
_timescale = None


def _get_loader():
    global _loader
    if _loader is None:
        from skyfield.api import Loader

        _loader = Loader(str(EPHEMERIDES_DIR), verbose=False)
    return _loader


def _get_ephemerides():
    """Charge DE421 une seule fois (téléchargement auto au premier appel)."""
    global _ephemerides
    if _ephemerides is None:
        _ephemerides = _get_loader()(_DE421)
        logger.info("Éphémérides %s chargées", _DE421)
    return _ephemerides


def _get_ts():
    """Timescale partagée (utc=True → datetimes timezone-aware acceptés)."""
    global _timescale
    if _timescale is None:
        _timescale = _get_loader().timescale(builtin=True)
    return _timescale


def get_lieu(key: str):
    """Observateur au sol pour un lieu du config (ex : "site_alpha")."""
    from skyfield.api import wgs84

    lieu = config.LIEUX.get(key) or next(iter(config.LIEUX.values()))
    return wgs84.latlon(lieu["latitude"], lieu["longitude"])


def list_lieux() -> dict:
    """Les lieux de calcul du config (site_alpha, site_beta…)."""
    return config.LIEUX or {}


# ══════════════════════════════════════════════════════════════════
# 3.1.2 — Lever / coucher Soleil et Lune (implémentation almanac)
# ══════════════════════════════════════════════════════════════════

def formater_heure_paris(dt_utc: datetime) -> str:
    """'19h42' — l'heure seule, pour les tables lever/coucher."""
    if dt_utc is None:
        return "—"
    local = dt_utc.astimezone(PARIS)
    return f"{local.hour}h{local.minute:02d}"


# ══════════════════════════════════════════════════════════════════
# Phase lunaire
# ══════════════════════════════════════════════════════════════════

PHASES = [
    ("Nouvelle lune", 0.0),
    ("Premier croissant", 0.0625),
    ("Premier quartier", 0.25),
    ("Gibbeuse croissante", 0.3125),
    ("Pleine lune", 0.5),
    ("Gibbeuse décroissante", 0.6875),
    ("Dernier quartier", 0.75),
    ("Dernier croissant", 0.9375),
]


def phase_lunaire(quand_utc: datetime | None = None) -> dict:
    """Phase, illumination (%) et âge de la Lune (jours depuis la nouvelle)."""
    eph = _get_ephemerides()
    ts = _get_ts()
    if quand_utc is None:
        quand_utc = datetime.now(timezone.utc)
    t = ts.from_datetime(quand_utc)

    terre, soleil, lune = eph["earth"], eph["sun"], eph["moon"]

    # Élongation Soleil-Lune vue de la Terre (0° = nouvelle, 180° = pleine)
    e = terre.at(t)
    _, lon_lune, _ = e.observe(lune).apparent().ecliptic_latlon("date")
    _, lon_soleil, _ = e.observe(soleil).apparent().ecliptic_latlon("date")
    elongation = (lon_lune.degrees - lon_soleil.degrees) % 360.0

    phase_frac = elongation / 360.0
    illumination = (1 - _degres_to_cos(elongation)) / 2 * 100

    # Nom de phase : croissante si élongation < 180°, décroissante ensuite
    if phase_frac < 0.03 or phase_frac > 0.97:
        nom = "Nouvelle lune"
    elif phase_frac < 0.22:
        nom = "Premier croissant"
    elif phase_frac < 0.28:
        nom = "Premier quartier"
    elif phase_frac < 0.47:
        nom = "Gibbeuse croissante"
    elif phase_frac < 0.53:
        nom = "Pleine lune"
    elif phase_frac < 0.72:
        nom = "Gibbeuse décroissante"
    elif phase_frac < 0.78:
        nom = "Dernier quartier"
    else:
        nom = "Dernier croissant"

    # Âge : temps depuis la nouvelle lune précédente (recherche locale)
    age_jours = _age_lune(quand_utc, phase_frac)

    return {
        "nom": nom,
        "fraction": round(phase_frac, 3),
        "illumination_pct": round(illumination, 1),
        "age_jours": round(age_jours, 1),
        "croissante": phase_frac < 0.5,
    }


def _degres_to_cos(deg: float) -> float:
    import math

    return math.cos(math.radians(deg))


def _age_lune(quand_utc: datetime, phase_frac: float) -> float:
    """Âge lunaire RÉEL : jours écoulés depuis la nouvelle lune précédente.

    L'élongation Soleil-Lune n'est PAS proportionnelle au temps — la
    vitesse orbitale de la Lune varie, si bien que le mois synodique
    réel va de 29,18 à 29,93 j. L'ancienne formule linéaire
    `phase_frac * 2 * 29,53` était donc fausse : elle annonçait 29,53 j
    à la PLEINE lune (au lieu de ~14,8) et jusqu'à 44,3 j au dernier
    croissant. Bug Trouvé le 03/10/2026, à 29,7 j constatés alors que
    la nouvelle lune tombait 4 jours plus tard.

    On retrouve donc l'instant exact de la dernière nouvelle lune par
    balayage d'almanach (même source que `prochaines_phases`).
    """
    from skyfield.almanac import find_discrete, moon_phases

    eph = _get_ephemerides()
    ts = _get_ts()
    t = ts.from_datetime(quand_utc)
    # 35 j : couvre le mois synodique le plus long (~29,93 j) avec marge
    t0 = ts.tt_jd(t.tt - 35.0)
    try:
        times, phases = find_discrete(t0, t, moon_phases(eph))
    except Exception:
        return phase_frac * 29.53  # repli (jamais atteint en pratique)
    # `find_discrete` renvoie les instants CROISSANTS : on garde la
    # DERNIÈRE nouvelle lune, pas la première (sinon on rapporte l'âge
    # du cycle précédent, soit ~30 j au lieu de ~1 j).
    age = None
    for tt, ph in zip(times, phases):
        if int(ph) == 0:  # nouvelle lune
            # `find_discrete` renvoie des objets Time (skyfield >= 1.49)
            # sur les versions récentes, des flotants JJ sur les autres.
            d = t.tt - getattr(tt, "tt", tt)
            if d >= 0:
                age = d
    if age is not None:
        return age
    return phase_frac * 29.53  # repli : anomalie < 29,93 j


def prochaines_phases(n: int = 4) -> list[dict]:
    """Les n prochaines nouvelles/pleines lunes (quartiers exclus)."""
    from skyfield.almanac import find_discrete, moon_phases

    eph = _get_ephemerides()
    ts = _get_ts()
    t0 = ts.now()
    t1 = ts.tt_jd(t0.tt + 90)  # horizon 90 jours
    times, phases = find_discrete(t0, t1, moon_phases(eph))
    etiquettes = {0: "Nouvelle lune", 1: "Premier quartier",
                  2: "Pleine lune", 3: "Dernier quartier"}
    resultat = []
    for t, ph in zip(times, phases):
        nom = etiquettes[int(ph)]
        if nom in ("Nouvelle lune", "Pleine lune"):
            dt = t.utc_datetime().replace(tzinfo=timezone.utc)
            resultat.append({
                "nom": nom,
                "utc": dt.isoformat(),
                "paris": formater_date_heure_paris(dt),
            })
        if len(resultat) >= n:
            break
    return resultat


def formater_date_heure_paris(dt_utc: datetime) -> str:
    local = dt_utc.astimezone(PARIS)
    return f"{local.day} {MOIS_FR[local.month - 1]} à {local.hour}h{local.minute:02d}"


MOIS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


# ══════════════════════════════════════════════════════════════════
# Lever/coucher — implémentation almanac (remplace le brouillon plus haut)
# ══════════════════════════════════════════════════════════════════

def lever_coucher(corps: str, lieu_key: str, jour: datetime | None = None) -> dict:
    """Lever/coucher (heure Paris) du 'soleil' ou de la 'lune' pour un lieu.

    jour : datetime UTC (naïf accepté) ; défaut = maintenant.
    Valeurs None traduites en "—" (corps jamais levé/couché ce jour-là,
    ex : Soleil de minuit polaire — non applicable à la France mais robuste).
    """
    from skyfield import almanac

    eph = _get_ephemerides()
    ts = _get_ts()
    if jour is None:
        jour = datetime.now(timezone.utc)
    if jour.tzinfo is None:
        jour = jour.replace(tzinfo=timezone.utc)
    jour = jour.astimezone(timezone.utc)
    debut = jour.replace(hour=0, minute=0, second=0, microsecond=0)

    t0 = ts.from_datetime(debut)
    t1 = ts.tt_jd(t0.tt + 1.0)

    topos = get_lieu(lieu_key)
    if corps.lower() in ("soleil", "sun"):
        f = almanac.sunrise_sunset(eph, topos)
        # flags : True = lever (soleil au-dessus de l'horizon)
    elif corps.lower() in ("lune", "moon"):
        # horizon par défaut (−0.566°) = bord supérieur + réfraction,
        # même convention que sunrise_sunset
        f = almanac.risings_and_settings(eph, eph["moon"], topos)
    else:
        raise ValueError(f"Corps inconnu : {corps}")

    times, flags = almanac.find_discrete(t0, t1, f)

    result = {"lever": "—", "coucher": "—", "date": debut.strftime("%Y-%m-%d")}
    for t, flag in zip(times, flags):
        dt = t.utc_datetime().replace(tzinfo=timezone.utc)
        heure = formater_heure_paris(dt)
        if bool(flag):
            if result["lever"] == "—":
                result["lever"] = heure
        else:
            if result["coucher"] == "—":
                result["coucher"] = heure
    return result
