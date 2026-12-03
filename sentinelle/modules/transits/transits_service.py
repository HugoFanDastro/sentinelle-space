"""
🛸 SENTINELLE SPATIALE — Module TRANSITS STATIONS (3.5.1 → 3.5.5)

ISS (NORAD 25544) et Tiangong (48274) devant le Soleil ou la Lune,
calculés TOPOCENTRIQUEMENT autour des deux sites configurés. La bande de
centralité ne fait que quelques km et passe
RAREMENT exactement sur nos points — on la CHERCHE donc dans un rayon
de 50 km (règle des 50 km des specs) et on donne le SPOT OPTIMAL où
se placer, comme les transit-finders de référence.

Physique (méthode des transit-finders, validée 30/09 contre
issinfo.net — TLE epoch 272 : Tiangong×Soleil 07:04:38 UTC spot
44.06°/4.10° 3.4 s ; ISS×Lune 12:15:07 UTC spot 43.49°/4.02° 2.7 s) :
  - TLE CelesTrak (SGP4) — cache 2 h (CelesTrak déconseille de spammer),
    TLE de plus de 14 jours = trop imprécis → aucun transit prédit
  - Scan vectorisé (20 s, 7 jours) depuis nos deux points d'attache,
    seuil ÉLARGI : séparation ≤ rayon du corps + marge correspondant à
    50 km à la distance de visée (parallaxe ~1° pour 15 km à basse
    hauteur) ET station ET corps au-dessus de l'horizon
  - Localisation de la bande par OMBRE PORTÉE : la droite corps→
    satellite prolongée perce le sol au point de centralité (graine
    géocentrique via rotation GAST), puis affinage sur grilles locales
    (vecteurs ITRF purs) → spot optimal au km près
  - Mesures au spot (Skyfield topocentrique apparent) : pic à 0,05 s,
    DURÉE RÉELLE du transit (grille 0,25 s — un transit ISS dure
    0,5 à 4 s, PAS des minutes : une première version mesurait la
    durée du groupe "au-dessus de l'horizon", d'où des 340 s aberrants,
    corrigé le 30/09), hauteur du corps, distance + direction depuis
    chaque point d'attache (0 km = dans la bande)
  - Annonce uniquement si la bande passe à ≤ 50 km d'au moins un de
    nos deux points ; paliers 7j → 3j → 1j → 1h recalculés à chaque
    étape (PATCH si décalage > 10 min, annulation si la bande sort)

Signal : 📶📶 à la détection/pré-alerte (TLE dérivent), 📶📶📶 à 1j/1h.
"""

import json
import logging
import math
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core.config import config as cfg
from sentinelle.core.sites import cles_lieux, nom_lieu
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import transit_embed
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core.skyfield_engine import (
    _get_ephemerides,
    _get_ts,
    get_lieu,
    phase_lunaire,
)
from sentinelle.utils.time_utils import (
    JOURS_FR,
    MOIS_FR,
    formater_date_fr_long,
    vers_paris,
)

logger = logging.getLogger(__name__)

STATIONS = [
    {"nom": "ISS", "norad": 25544, "sub": "iss", "code": "ISS"},
    {"nom": "Tiangong", "norad": 48274, "sub": "tiangong", "code": "TRG"},
]

CELESTRAK_URL = "https://celestrak.org/NORAD/elements/gp.php"
TLE_CACHE_DUREE = timedelta(hours=3)   # CelesTrak : pas de spam de requêtes.
# Budget API 03/10 : le cron est passé de `0 *` à `0 */2` (2 stations ×
# 12 cycles/j). Un cache de 2 h ne servait plus à rien (chaque cycle
# refaisait 2 requêtes) ; 3 h couvre largement l'intervalle de 2 h et
# laisse le budget CelesTrak à 60 % de son plafond opérationnel.
TLE_MAX_AGE_JOURS = 14                 # au-delà, la prédiction est fiction

SCAN_JOURS = 7          # fenêtre de prédiction (specs : J-7 max)
SCAN_PAS_SEC = 10.0     # grille du scan vectorisé (secondes) — la fenêtre
                        # de contact ÉLARGI peut ne durer que ~15 s (un
                        # pas de 20 s laissait passer des transits ENTRE
                        # deux points, piège déjà vu sur Mercure 2032)
PIC_PAS_SEC = 0.25      # grille d'affinage du pic et de la durée (s)
PASSE_MIN_ALT = 10.0    # station ET corps au-dessus de cet horizon (deg)
ZONE_RAYON_KM = 50.0    # la bande doit passer à ≤ 50 km d'un point (specs)

# Géodésie WGS84 (recherche du spot par vecteurs purs)
WGS_A_KM = 6378.137
WGS_E2 = (1 / 298.257223563) * (2 - 1 / 298.257223563)
RE_MOYENNE_KM = 6371.0

SOL_TAILLE = 0.2665     # demi-diamètre apparent Soleil (deg)
LUN_TAILLE = 0.2590     # demi-diamètre apparent Lune (deg)
# Marge de balayage : les constantes ci-dessus sont des MOYENNES. Le
# demi-diamètre réel varie de ±0,015° (Lune au périgée/apogée) ; sans
# cette marge, un transit RASANT pouvait être écarté dès le balayage
# initial, avant même la mesure au rayon réel. 0,02° couvre la variation
# lunaire et reste très inférieur à la marge des 50 km.
MARGE_RAYON_DEG = 0.02
# Demi-largeur ISS : aligné transit-finder (référence unique 10/10) —
# ⌀ équivalent 134 m, vérifié sur 3 events TF (679,7/700,6/1085,7 km →
# 40,65″/39,44″/25,45″ = 134 m constants).
RAYON_SAT_KM = 0.067

# Rayons physiques pour les demi-diamètres apparents RÉELS au moment du
# transit (F-15) : les constantes SOL_TAILLE/LUN_TAILLE restent les valeurs
# moyennes du balayage, mais la mesure finale utilise la distance réelle.
RAYON_SOLEIL_KM = 695700.0
RAYON_LUNE_KM = 1737.4
_RAYONS_PHYSIQUES = {10: RAYON_SOLEIL_KM, 301: RAYON_LUNE_KM}

# Paliers specs 4.8 : (nom, écart avant le pic)
PALIERS_STATIONS = [
    ("7j", timedelta(days=7)),
    ("3j", timedelta(days=3)),
    ("1j", timedelta(days=1)),
    ("1h", timedelta(hours=1)),
]

LIBELLES_PALIER = {
    "7j": "pré-alerte — position à confirmer",
    "3j": "alerte — TLE affinés",
    "1j": "confirmation — point d'observation exact",
    "1h": "recalcul final — c'est maintenant",
}

CORPS = {"soleil": ("sun", SOL_TAILLE), "lune": ("moon", LUN_TAILLE)}

def _lieux_calcul() -> tuple[str, ...]:
    """Les deux premiers sites déclarés (``site_alpha``/``site_beta`` en prod)."""
    return tuple(cles_lieux()[:2])

DIRECTIONS_FR = ["nord", "nord-est", "est", "sud-est", "sud",
                 "sud-ouest", "ouest", "nord-ouest"]


# ══════════════════════════════════════════════════════════════════
# TLE CelesTrak (cache + fraîcheur) et chargement SGP4
# ══════════════════════════════════════════════════════════════════

_TLE_CACHE: dict = {}   # norad -> {"l1", "l2", "fetched"}
_SAT_CACHE: dict = {}   # (norad, l1) -> (EarthSatellite, eph)


def fetch_tle(norad: int) -> dict | None:
    """TLE 2 lignes depuis CelesTrak, avec cache de 2 h et repli cache."""
    entree = _TLE_CACHE.get(norad)
    now = datetime.now(timezone.utc)
    if entree and now - entree["fetched"] < TLE_CACHE_DUREE:
        return entree

    try:
        r = requests.get(
            CELESTRAK_URL, params={"CATNR": norad, "FORMAT": "2LE"}, timeout=30
        )
        r.raise_for_status()
        lignes = [l for l in r.text.strip().splitlines() if l.strip()]
        if len(lignes) < 2:
            logger.warning("CelesTrak : réponse inattendue pour NORAD %s", norad)
            return entree
        tle = {"l1": lignes[-2].rstrip(), "l2": lignes[-1].rstrip(), "fetched": now}
        _TLE_CACHE[norad] = tle
        return tle
    except requests.RequestException as exc:
        logger.error("CelesTrak injoignable (NORAD %s) : %s", norad, exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("transits", "echec")  # CelesTrak KO
        return entree


def _epoch_tle(l1: str) -> datetime:
    """Époque du TLE — YY (col 19-20) puis DDD.ddddddd (col 21-32),
    jour de l'année (le jour 1 = 1er janvier 00h00 → +0 jour)."""
    yy = int(l1[18:20])
    ddd = float(l1[20:32])
    return datetime(2000 + yy, 1, 1, tzinfo=timezone.utc) + timedelta(days=ddd - 1.0)


def _charger_satellite(norad: int):
    """EarthSatellite Skyfield prêt à propager, ou None si TLE inutilisable."""
    tle = fetch_tle(norad)
    if not tle:
        return None
    age = datetime.now(timezone.utc) - _epoch_tle(tle["l1"])
    if age.days > TLE_MAX_AGE_JOURS or age.days < -1:
        logger.warning("TLE NORAD %s hors fraîcheur (%.0f j) — prédiction ignorée", norad, age.days)
        return None
    cle = (norad, tle["l1"])
    if cle not in _SAT_CACHE:
        from skyfield.api import EarthSatellite

        eph, ts = _get_ephemerides(), _get_ts()
        _SAT_CACHE[cle] = (EarthSatellite(tle["l1"], tle["l2"], f"NORAD {norad}", ts), eph)
    return _SAT_CACHE[cle]


# ══════════════════════════════════════════════════════════════════
# Géodésie : conversion ITRF (via Skyfield), grilles, Bowring
# ══════════════════════════════════════════════════════════════════
# NB : GCRS → ITRF passe par frame_xyz(itrs) de Skyfield — précession,
# nutation, rotation sidérale et mouvement du pôle EXACTS. (Une rotation
# Rz(−GAST) seule oublie précession/nutation ≈ 0,4° en 2026 — bug
# corrigé le 30/09 : la graine d'ombre tombait à 3000 km du spot.)
# ══════════════════════════════════════════════════════════════════

def _geodetique_de_itrf(x_km: float, y_km: float, z_km: float) -> tuple[float, float]:
    """(lat, lon) géodésiques WGS84 depuis un vecteur ITRF (Bowring)."""
    lon = math.degrees(math.atan2(y_km, x_km))
    p = math.hypot(x_km, y_km)
    lat = math.atan2(z_km, p * (1 - WGS_E2))
    for _ in range(4):
        n = WGS_A_KM / math.sqrt(1 - WGS_E2 * math.sin(lat) ** 2)
        lat = math.atan2(z_km, p * (1 - WGS_E2 * n / (n + (p / math.cos(lat) - n))))
    return math.degrees(lat), lon


def _cartesien_de_geodetique(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Points au sol (h=0) : (lat, lon)° → vecteurs ITRF km (3×N)."""
    phi = np.radians(lats)
    lam = np.radians(lons)
    n = WGS_A_KM / np.sqrt(1 - WGS_E2 * np.sin(phi) ** 2)
    return np.vstack((
        n * np.cos(phi) * np.cos(lam),
        n * np.cos(phi) * np.sin(lam),
        n * (1 - WGS_E2) * np.sin(phi),
    ))


def _sep_grille(s_itrf: np.ndarray, b_itrf: np.ndarray,
                lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Séparation (deg) station-corps vue de points au sol (vecteurs purs —
    aberration/lumière ≪ bande : suffisant pour LOCALISER le spot)."""
    LAT, LON = np.meshgrid(lats, lons, indexing="ij")
    x = _cartesien_de_geodetique(LAT.ravel(), LON.ravel())
    v_sat = s_itrf[:, None] - x
    v_corps = b_itrf[:, None] - x
    cosang = np.sum(v_sat * v_corps, axis=0) / (
        np.linalg.norm(v_sat, axis=0) * np.linalg.norm(v_corps, axis=0)
    )
    return np.degrees(np.arccos(np.clip(cosang, -1.0, 1.0))).reshape(LAT.shape)


def _trouver_spot(sat, eph, ts, corps, t_approx: datetime) -> dict | None:
    """Point au sol où station-corps sont ALIGNÉS (sep ≈ 0) vers t_approx.

    Ombre portée : la droite corps→satellite prolongée perce le sol au
    point de centralité (graine géocentrique ~20 km), puis deux grilles
    locales (vecteurs ITRF) resserrent le spot au kilomètre.
    """
    from skyfield.framelib import itrs

    t = ts.from_datetime(t_approx)
    s = np.asarray(sat.at(t).frame_xyz(itrs).km)
    b = np.asarray(
        eph["earth"].at(t).observe(corps).apparent().frame_xyz(itrs).km
    )
    d = s - b
    norme = float(np.linalg.norm(d))
    if norme == 0:
        return None
    d = d / norme  # direction ombre : du corps vers le satellite, prolongée
    sd = float(np.dot(s, d))
    disc = sd * sd - (float(np.dot(s, s)) - RE_MOYENNE_KM ** 2)
    if disc <= 0:
        return None
    # Intersection PROCHE du rayon avec la sphère (côté jour) : l'autre
    # racine est l'alignement « à travers le globe » côté nuit (Soleil
    # sous l'horizon là-bas) — bug 30/09 : la graine tombait dans
    # l'Atlantique au lieu du Vaucluse.
    u = -sd - math.sqrt(disc)
    if u <= 0:
        return None
    x_seed = s + u * d
    lat0, lon0 = _geodetique_de_itrf(x_seed[0], x_seed[1], x_seed[2])

    for empan, pas, nb in ((0.40, 0.033, 25), (0.05, 0.005, 21)):
        lats = lat0 + np.linspace(-empan, empan, nb)
        lons = lon0 + np.linspace(-empan, empan, nb)
        sep = _sep_grille(s, b, lats, lons)
        i0, j0 = np.unravel_index(int(np.argmin(sep)), sep.shape)
        lat0, lon0 = float(lats[i0]), float(lons[j0])
    sep_min = float(_sep_grille(s, b, np.array([lat0]), np.array([lon0]))[0, 0])
    return {"lat": lat0, "lon": lon0, "sep_min_deg": sep_min}


def _zone_ok(fiche: dict) -> bool:
    """Règle des 50 km (specs 4.8) : la bande de centralité doit passer
    à ≤ 50 km d'au moins UN de nos deux points d'attache."""
    distances = fiche.get("distances_bande") or {}
    if not distances:
        return True  # fiche héritée (point du pic = dans la bande)
    return min(d["km"] for d in distances.values()) <= ZONE_RAYON_KM


def _azimut_entre(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Cap (deg 0-360, N=0, E=90) du point 1 vers le point 2 — version
    NUMÉRIQUE (la carte de transit oriente la bande avec le degré ; le
    mot « sud-ouest » de _distance_et_direction ne suffit pas, bug 07/10
    attrapé par le test d'orbite équatoriale : l'azimut était une str)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    dp = p2 - p1
    theta = math.degrees(math.atan2(
        math.sin(dl) * math.cos(p2),
        math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl),
    )) % 360.0
    return theta


def _distance_et_direction(lat1: float, lon1: float, lat2: float, lon2: float):
    """Distance (km, haversine) et direction en 8 vents (français)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    dp = p2 - p1
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * RE_MOYENNE_KM * math.asin(math.sqrt(a))
    theta = _azimut_entre(lat1, lon1, lat2, lon2)
    return km, DIRECTIONS_FR[int((theta + 22.5) // 45) % 8]


# ══════════════════════════════════════════════════════════════════
# Détection des transits (scan zonal élargi + spot optimal)
# ══════════════════════════════════════════════════════════════════

def _detecter_transits_bruts(sat, eph, ts, t0, t1, corps, rayon_deg) -> list[dict]:
    """Groupes candidats vus d'au moins un point d'attache : contact
    ÉLARGI (rayon du corps + marge 50 km à la distance de visée) et les
    deux corps au-dessus de l'horizon. Chaque groupe est affiné par
    point (pic ±25 s à 0,25 s) ; le candidat garde le meilleur point.

    Satellites terrestres : pas de .observe() (centre Terre ≠ barycentre
    SSB) — Skyfield impose le VECTEUR DIFFÉRENCE sat - topos.
    """
    latlons = {k: get_lieu(k) for k in _lieux_calcul()}
    topos = {k: eph["earth"] + latlons[k] for k in latlons}
    diffs = {k: sat - latlons[k] for k in latlons}
    nb_points = int((t1.tt - t0.tt) * 86400 / SCAN_PAS_SEC) + 1
    t_grille = ts.tt_jd(np.linspace(t0.tt, t1.tt, nb_points))

    donnees = {}
    ok_global = np.zeros(len(t_grille), dtype=bool)
    for k in latlons:
        p_sat = diffs[k].at(t_grille)
        alt_sat = p_sat.altaz()[0].degrees
        dist_sat = p_sat.distance().km
        p_corps = topos[k].at(t_grille).observe(corps).apparent()
        alt_corps = p_corps.altaz()[0].degrees
        sep = p_sat.separation_from(p_corps).degrees
        # Marge : être à X km au sol du centre de la bande décale la ligne
        # de visée de atan(X / hauteur du sat AU-DESSUS DU SOL) — la
        # hauteur (slant × sin élévation) est la bonne base, PAS la
        # distance de visée (validé 30/09 : issinfo 'miss by 0.9°' ↔
        # 36 km au sol ↔ ~10° avec hauteur 273 km).
        hauteur_km = dist_sat * np.sin(np.radians(np.maximum(alt_sat, 0.0)))
        marge_deg = np.degrees(ZONE_RAYON_KM / np.maximum(hauteur_km, 200.0))
        ok_global |= (
            (alt_sat > PASSE_MIN_ALT)
            & (alt_corps > PASSE_MIN_ALT)
            & (sep <= rayon_deg + MARGE_RAYON_DEG + marge_deg)
        )
        donnees[k] = {"sep": sep, "alt_sat": alt_sat, "alt_corps": alt_corps}

    groupes = []
    n = len(ok_global)
    i = 0
    while i < n:
        if not ok_global[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and ok_global[j + 1]:
            j += 1

        g = t_grille[i:j + 1]
        meilleur = None
        for k in latlons:
            sep_g = donnees[k]["sep"][i:j + 1]
            imin = int(np.argmin(sep_g))
            # Affinage du pic : ±25 s à 0,25 s
            t_fin = ts.tt_jd(np.linspace(
                g[imin].tt - 25.0 / 86400, g[imin].tt + 25.0 / 86400, 201
            ))
            p_sat_f = diffs[k].at(t_fin)
            p_corps_f = topos[k].at(t_fin).observe(corps).apparent()
            sep_f = p_sat_f.separation_from(p_corps_f).degrees
            jmin = int(np.argmin(sep_f))
            alt_sat_f = p_sat_f.altaz()[0].degrees
            alt_corps_f = p_corps_f.altaz()[0].degrees
            candidat = {
                "lieu": k,
                "pic": t_fin[jmin].utc_datetime().replace(tzinfo=timezone.utc),
                "sep_deg": float(sep_f[jmin]),
                "altitude_deg": float((alt_sat_f[jmin] + alt_corps_f[jmin]) / 2.0),
                "distance_km": float(p_sat_f.distance().km[jmin]),
            }
            if meilleur is None or candidat["sep_deg"] < meilleur["sep_deg"]:
                meilleur = candidat
        if meilleur:
            groupes.append(meilleur)
        i = j + 1
    return groupes


def _azimut_trace(sat, ts, spot: dict, pic: datetime) -> float:
    """Azimut (deg NUMÉRIQUE, 0-360) de la trace au sol au pic : cap du
    sous-point vers pic+5 s. Sous-points GÉOCENTRIQUES (sat.at().subpoint()
    — le vecteur topocentrique sat-ll n'a pas de .subpoint(), bug 07/10 :
    l'exception était avalée et l'azimut retombait à 0.0, bande N-S)."""
    try:
        _t1 = ts.from_datetime(pic - timedelta(seconds=5))
        _t2 = ts.from_datetime(pic + timedelta(seconds=5))
        _p1 = sat.at(_t1).subpoint()
        _p2 = sat.at(_t2).subpoint()
        return _azimut_entre(
            _p1.latitude.degrees, _p1.longitude.degrees,
            _p2.latitude.degrees, _p2.longitude.degrees,
        )
    except Exception:
        logger.exception("Azimut de trace incalculable — bande orientée N-S par défaut")
        return 0.0


def _rayon_apparent_deg(eph, ts, corps, quand: datetime,
                        defaut: float, lat: float = 0.0,
                        lon: float = 0.0) -> float:
    """Demi-diamètre apparent réel du Soleil ou de la Lune (degrés).

    Le balayage garde les rayons moyens (rapidité), mais la mesure finale
    utilise la distance topocentrique à l'instant du transit. Le repli sur
    la constante historique est explicite et non bloquant.
    """
    try:
        from skyfield.api import wgs84

        t = ts.from_datetime(quand)
        distance_km = float(
            (eph["earth"] + wgs84.latlon(lat, lon)).at(t)
            .observe(corps).apparent().distance().km
        )
        rayon_km = _RAYONS_PHYSIQUES.get(getattr(corps, "target", None))
        if rayon_km is None or distance_km <= 0:
            return defaut
        return math.degrees(math.asin(min(1.0, rayon_km / distance_km)))
    except Exception:
        logger.debug("Rayon apparent réel indisponible — repli constante", exc_info=True)
        return defaut


def _mesurer_spot(sat, eph, ts, corps, spot: dict, t_approx: datetime,
                  rayon_deg: float) -> dict:
    """Au spot : pic réel (±0,05 s), DURÉE réelle du contact (grille
    0,25 s), hauteur du corps au pic, distance de visée."""
    from skyfield.api import wgs84

    ll = wgs84.latlon(spot["lat"], spot["lon"])
    rayon_deg = _rayon_apparent_deg(
        eph, ts, corps, t_approx, rayon_deg, spot["lat"], spot["lon"]
    )
    pas = PIC_PAS_SEC
    demi = 30.0
    n = int(2 * demi / pas) + 1
    instants = [t_approx + timedelta(seconds=pas * k - demi) for k in range(n)]
    t_g = ts.from_datetimes(instants)
    p_sat = (sat - ll).at(t_g)
    p_corps = (eph["earth"] + ll).at(t_g).observe(corps).apparent()
    sep = p_sat.separation_from(p_corps).degrees
    imin = int(np.argmin(sep))

    # Affinage du pic : ±1 s à 0,05 s
    instants2 = [instants[imin] + timedelta(seconds=0.05 * k - 1.0) for k in range(41)]
    t_g2 = ts.from_datetimes(instants2)
    sep2 = (sat - ll).at(t_g2).separation_from(
        (eph["earth"] + ll).at(t_g2).observe(corps).apparent()
    ).degrees
    jmin = int(np.argmin(sep2))
    pic = instants2[jmin]

    r_slant = float(p_sat.distance().km[imin])
    sat_ang = math.degrees(RAYON_SAT_KM / max(r_slant, 1.0))
    contact = np.where(sep <= rayon_deg + sat_ang)[0]
    if len(contact) == 0:
        return {"pic": pic, "duree_s": 0.0, "alt_corps_deg": 0.0,
                "distance_km": r_slant, "sep_deg": float(sep2[jmin])}
    # Durée FINE (retour 10/10 audit TF : la grille 0,25 s + pas
    # surestimait d'une case entière — transit-finder 0,94 s vs nous
    # 1,2 s sur le 511) : re-mesure sur la grille 0,05 s déjà calculée
    # autour du pic. Repli grossier si le contact touche le bord de la
    # fenêtre fine (transit > 2 s, jamais vu sur nos spots).
    contact2 = np.where(sep2 <= rayon_deg + sat_ang)[0]
    if contact2[0] == 0 or contact2[-1] == len(sep2) - 1:
        duree = float(contact[-1] - contact[0]) * pas + pas
    else:
        duree = float(contact2[-1] - contact2[0]) * 0.05 + 0.05
    alt = float(p_corps.altaz()[0].degrees[imin])
    return {"pic": pic, "duree_s": duree, "alt_corps_deg": alt,
            "distance_km": r_slant, "sep_deg": float(sep2[jmin]),
            "rayon_deg": rayon_deg}


def _sep_min_topocentrique(sat, eph, ts, corps, lat: float, lon: float,
                           pic: datetime, demi_fenetre_s: float = 8.0,
                           pas_s: float = 0.25) -> float:
    """Séparation minimale (deg) station/corps vue du point (lat, lon),
    sur ±demi_fenetre_s autour du pic (grille pas_s). Brique de la
    largeur de bande numérique (v4 07/10) : au bord de la bande, cette
    séparation minimale atteint exactement rayon_corps + rayon_station."""
    from skyfield.api import wgs84

    ll = wgs84.latlon(lat, lon)
    n = int(2 * demi_fenetre_s / pas_s) + 1
    instants = [pic + timedelta(seconds=pas_s * k - demi_fenetre_s)
                for k in range(n)]
    t_g = ts.from_datetimes(instants)
    p_sat = (sat - ll).at(t_g)
    p_corps = (eph["earth"] + ll).at(t_g).observe(corps).apparent()
    return float(np.min(p_sat.separation_from(p_corps).degrees))


def _bande_km_numerique(sat, eph, ts, corps, spot: dict, pic: datetime,
                        rayon_deg: float, distance_km: float,
                        azimut_deg: float) -> float | None:
    """Largeur RÉELLE de la zone de visibilité au sol — définition
    transit-finder (« width of the transit visibility region on the
    surface of Earth », page help du site). Retour 07/10 : la formule
    plate donnait 6.6 km pour le 13/10 là où transit-finder affiche
    10.99 km ; le corps bas et décalé de la trace élargit la bande en
    géométrie 3D (l'offset au sol se projette obliquement sur la visée).

    Dichotomie sur l'offset x PERPENDICULAIRE à l'axe de la bande : au
    bord, la séparation minimale (fonction ci-dessus) vaut exactement
    rayon_corps + rayon_station ; la largeur complète = 2·x.
    None → repli formule plate (jamais bloquant).

    Retour 16/10 (audit d'incertitudes) : fenêtre élargie à ±60 km
    (bandes jusqu'à 120 km) — le 23/10 ISS×Soleil à 15,7° de hauteur
    donnait un REPLI formule plate au lieu de la vraie largeur 3D ; les
    events très bas (corps < 20°) sortaient de la fenêtre ±30 km."""
    try:
        theta_deg = rayon_deg + math.degrees(
            RAYON_SAT_KM / max(distance_km, 1.0))
        a = math.radians(float(azimut_deg))
        lat0, lon0 = float(spot["lat"]), float(spot["lon"])

        def _sep_offset(x_km: float) -> float:
            # perpendiculaire à l'axe (az+90°) : (est, nord) = (cos a, −sin a)
            dlat = -x_km * math.sin(a) / 110.574
            dlon = (x_km * math.cos(a)
                    / (111.320 * math.cos(math.radians(lat0))))
            return _sep_min_topocentrique(
                sat, eph, ts, corps, lat0 + dlat, lon0 + dlon, pic)

        lo, hi = 0.0, 60.0   # ±60 km → bande jusqu'à 120 km (retour 16/10)
        if _sep_offset(hi) <= theta_deg:
            return None  # bande > 120 km (event quasi à l'horizon) → repli
        for _ in range(16):
            mid = (lo + hi) / 2.0
            if _sep_offset(mid) < theta_deg:
                lo = mid
            else:
                hi = mid
        return 2.0 * hi
    except Exception:
        logger.exception(
            "Largeur de bande numérique impossible — repli formule plate")
        return None


def _spot_proche_zone(sat, eph, ts, corps, t_pic: datetime) -> dict | None:
    """Le long de la trace de l'ombre (elle filent à ~7 km/s au sol :
    ±150 s = ±1000 km !), cherche l'instant où le CENTRE de l'ombre
    passe le plus près de notre zone.

    Le pic vu d'un point d'attache n'est PAS l'instant du passage sur
    la zone (bug 30/09 : à t_pic l'ombre était encore à 200 km → aucun
    transit retenu). Retourne {'t', 'spot', 'dist_km'} ou None.
    """
    lieux = [(k, cfg.LIEUX[k]["latitude"], cfg.LIEUX[k]["longitude"])
             for k in _lieux_calcul()]

    def _eval(t_c: datetime) -> dict | None:
        spot = _trouver_spot(sat, eph, ts, corps, t_c)
        if spot is None or spot["sep_min_deg"] > 0.02:  # graine ratée
            return None
        dmin = min(
            _distance_et_direction(lat, lon, spot["lat"], spot["lon"])[0]
            for _k, lat, lon in lieux
        )
        return {"t": t_c, "spot": spot, "dist_km": dmin}

    # Balayage grossier : ±170 s, pas de 10 s
    meilleur = None
    for dt in range(-170, 171, 10):
        candidat = _eval(t_pic + timedelta(seconds=dt))
        if candidat and (meilleur is None or candidat["dist_km"] < meilleur["dist_km"]):
            meilleur = candidat
    if meilleur is None:
        return None
    # Affinage temporel : ±10 s, pas de 2 s
    for dt in range(-10, 11, 2):
        if dt == 0:
            continue
        candidat = _eval(meilleur["t"] + timedelta(seconds=dt))
        if candidat and candidat["dist_km"] < meilleur["dist_km"]:
            meilleur = candidat
    return meilleur


def _transits_station(station: dict, cible: str, fenetre: tuple[datetime, datetime] | None = None) -> list[dict]:
    """Transits station/cible dont la bande de centralité passe à ≤ 50 km
    d'un de nos deux points (défaut : 7 jours à venir)."""
    charge = _charger_satellite(station["norad"])
    if charge is None:
        return []
    sat, eph = charge
    # TLE courant (cache frais — _charger_satellite vient de le remplir) :
    # sert à l'incertitude (âge de l'époque). Un échec ici = incertitude 0,
    # jamais bloquant.
    try:
        tle_courant = fetch_tle(station["norad"]) or {"l1": ""}
    except Exception:
        tle_courant = {"l1": ""}
    ts = _get_ts()
    nom_corps, rayon_deg = CORPS[cible]
    corps = eph[nom_corps]

    if fenetre is None:
        now = datetime.now(timezone.utc)
        fenetre = (now, now + timedelta(days=SCAN_JOURS))
    t0 = ts.from_datetime(fenetre[0])
    t1 = ts.from_datetime(fenetre[1])

    resultats = []
    for brut in _detecter_transits_bruts(sat, eph, ts, t0, t1, corps, rayon_deg):
        trace = _spot_proche_zone(sat, eph, ts, corps, brut["pic"])
        if trace is None or trace["dist_km"] > ZONE_RAYON_KM:
            continue  # la bande ne s'approche jamais à 50 km de la zone
        spot = trace["spot"]

        mesure = _mesurer_spot(sat, eph, ts, corps, spot, trace["t"], rayon_deg)
        if mesure["duree_s"] <= 0:
            continue  # contact seulement marginal au spot
        mesure_at_pic = mesure["pic"]

        # INCERTITUDE TLE (retour 16/10) : la seule incertitude physique
        # qui reste entre deux SGP4 bien écrits est la dérive du TLE lui-
        # même — la position prédite fuit avec l'âge de son époque.
        # Calibré sur l'audit 13/10 (bot vs transit-finder, TLE de ~3 j
        # au moment du transit) : écart pic 4-6 s, bande ±3 km. Fit
        # quadratique + bruit plancher des éléments GP de qualité
        # normale (~0,5 s / 100 m incompressibles même à époque fraîche) :
        #   pic   : ±(0,5 + 0,3·âge²) s
        #   bande : ±(0,1 + 0,3·âge²) km
        # (âge 3 j → ±3,2 s et ±2,8 km — dans la fourchette mesurée.)
        # ⚠️ l'échéance n'arrive pas maintenant : le TLE courant aura
        # dérivé de (pic − maintenant) de PLUS au moment J. La fidélité
        # affichée est celle du TLE ACTUEL projetée à la date du pic ;
        # les paliers 3j/1j/1h re-recalculent avec un TLE frais (la
        # fidélité des prochains messages sera meilleure).
        try:
            now_i = datetime.now(timezone.utc)
            age_tle_j = (now_i - _epoch_tle(tle_courant["l1"])).total_seconds() / 86400.0
            age_tle_j += max((mesure_at_pic - now_i).total_seconds() / 86400.0, 0.0)
        except Exception:
            age_tle_j = 0.0
        age_tle_j = max(min(age_tle_j, TLE_MAX_AGE_JOURS), 0.0)
        incertitude_s = 0.5 + 0.3 * age_tle_j * age_tle_j
        incertitude_km = 0.1 + 0.3 * age_tle_j * age_tle_j

        # Azimut de la TRACE au pic (demande 07/10 : la carte style
        # transit-finder dessine la bande dans l'axe du passage).
        azimut_deg = _azimut_trace(sat, ts, spot, mesure["pic"])

        # Distance + direction depuis chaque point d'attache vers le spot
        distances = {}
        for cle in _lieux_calcul():
            infos = cfg.LIEUX[cle]
            km, direction = _distance_et_direction(
                infos["latitude"], infos["longitude"], spot["lat"], spot["lon"]
            )
            distances[cle] = {"km": round(km, 1), "direction": direction}
        if not _zone_ok({"distances_bande": distances}):
            continue  # bande hors de la zone des 50 km (règle specs)

        # Largeur de la bande au sol — v4 07/10 : largeur NUMÉRIQUE par
        # défaut (dichotomie 3D sur la séparation minimale : le corps
        # bas et décalé de la trace élargit la bande — transit-finder
        # affiche 10.99 km pour le 13/10 là où la formule plate ci-
        # dessous donne 6.6 km. Repli : jamais bloquant.
        # La formule plate (v3) prend déjà la bande de VISIBILITÉ
        # complète, pas le rayon seul.
        rayon_mesure = float(mesure.get("rayon_deg") or rayon_deg)
        r_sat_deg = math.degrees(RAYON_SAT_KM / max(mesure["distance_km"], 1.0))
        bande_km = 2.0 * math.radians(rayon_mesure + r_sat_deg) * mesure["distance_km"]
        bande_num = _bande_km_numerique(
            sat, eph, ts, corps, spot, mesure["pic"],
            rayon_mesure, mesure["distance_km"], azimut_deg,
        )
        if bande_num is not None:
            bande_km = bande_num

        resultats.append({
            "station": station["nom"],
            "code": station["code"],
            "sub": station["sub"],
            "cible": cible,
            "lieu": min(distances, key=lambda k: distances[k]["km"]),
            "pic_utc": mesure["pic"].isoformat(),
            "duree_s": round(mesure["duree_s"], 1),
            "sep_deg": round(mesure["sep_deg"], 4),
            "altitude_deg": round(mesure["alt_corps_deg"], 1),
            "distance_km": round(mesure["distance_km"], 0),
            "bande_km": round(bande_km, 2),
            "azimut_deg": round(azimut_deg, 1),
            "spot": {"lat": round(spot["lat"], 4), "lon": round(spot["lon"], 4)},
            "distances_bande": distances,
            "incertitude_s": round(incertitude_s, 1),
            "incertitude_km": round(incertitude_km, 2),
            "tle_age_j": round(age_tle_j, 1),
        })
    return resultats


# ══════════════════════════════════════════════════════════════════
# Embeds
# ══════════════════════════════════════════════════════════════════

def config_nom_lieu(cle: str) -> str:
    """Nom humain du lieu configuré (les fiches héritées 'montpellier'
    désignent le même point que le site principal historique)."""
    return nom_lieu(cle)


def _date_txt(pic: datetime) -> str:
    """'Samedi 3 octobre 2026, 14h15m07s (heure de Paris)' — les
    secondes comptent pour un événement de 0,5 à 4 s (demande 30/09)."""
    p = vers_paris(pic)
    return (
        f"{JOURS_FR[p.weekday()].capitalize()} {p.day} {MOIS_FR[p.month - 1]} {p.year}, "
        f"{p.hour}h{p.minute:02d}m{p.second:02d}s (heure de Paris)"
    )


def _zone_txt(fiche: dict) -> str:
    """Spot optimal + UN SEUL lieu de rattachement : le plus proche (≤ 50 km).

    'Spot optimal : 43.4867° N, 4.0204° E\nSite Alpha : 27 km vers le sud'
    Retours 30/09 : ne plus lister les deux lieux (celui à > 50 km n'a aucun
    intérêt), ni répéter durée/altitude (déjà dans leurs champs dédiés).
    Fiches héritées (sans spot) : le lieu du pic était dans la bande.
    """
    spot = fiche.get("spot")
    if not spot:
        nom = config_nom_lieu(fiche.get("lieu"))
        return f"{nom} — DANS la bande (0 km)"

    ns = "N" if spot["lat"] >= 0 else "S"
    eo = "E" if spot["lon"] >= 0 else "O"
    lignes = [
        f"Spot optimal : {abs(spot['lat']):.4f}° {ns}, {abs(spot['lon']):.4f}° {eo}"
    ]
    distances = sorted((fiche.get("distances_bande") or {}).items(),
                       key=lambda kv: kv[1]["km"])
    if distances:
        cle, d = distances[0]  # le plus proche uniquement
        nom = config_nom_lieu(cle)
        if d["km"] <= 0.5:
            lignes.append(f"{nom} : DANS la bande")
        else:
            lignes.append(f"{nom} : {d['km']:.0f} km vers le {d['direction']}")
    # Retour 07/10 : la DEUXIÈME distance — le point de la bande au
    # trajet minimal depuis chez soi (projection du lieu sur l'axe),
    # distinct du spot optimal. Les deux pins figurent sur la carte.
    # Retour 10/10 (ambiguïté signalée) : les DEUX chiffres mesurent la
    # même chose (depuis le point d'attache) ; le libellé doit le dire —
    # « Point le plus proche de la bande : X km du spot (Y km de chez
    # vous) » sinon « Point le plus proche (28,7 km) » se lit comme
    # « une 2ᵉ distance depuis chez vous » qui n'existe pas.
    try:
        from sentinelle.core.carte_transit import point_plus_proche

        proche = point_plus_proche(fiche)
    except Exception:
        proche = None
    if proche:
        # « de chez vous » = la distance d'attache est déjà affichée
        # ci-dessus — on ne la répète pas si elle est la même ligne.
        lignes.append(
            f"Point le plus proche de la bande : "
            f"{proche['km']:.1f} km du spot (à {abs(proche['lat']):.4f}° "
            f"{'N' if proche['lat'] >= 0 else 'S'}, "
            f"{abs(proche['lon']):.4f}° "
            f"{'E' if proche['lon'] >= 0 else 'O'})"
        )
    return "\n".join(lignes)


def _narration(cible: str) -> str:
    """Narratif adapté : devant le SOLEIL ('notre étoile') ou devant la
    LUNE ; la bande est étroite, le spot optimal est donné."""
    fin = (
        "La bande de centralité ne fait que quelques kilomètres — le spot "
        "optimal pour la voir est indiqué ci-dessous."
    )
    if cible == "soleil":
        return (
            "Une silhouette minuscule va glisser devant notre étoile : un "
            "alignement parfait entre la Terre et l'orbite d'un vaisseau "
            f"habité à 400 km d'altitude. {fin}"
        )
    return (
        "Un point noir va effleurer le disque lunaire : un alignement "
        "parfait entre la Terre et l'orbite d'un vaisseau habité à "
        f"400 km d'altitude. {fin}"
    )


def _lune_pct_txt(fiche: dict) -> str | None:
    """'89 %' — illumination de la Lune à l'instant du pic (demande
    30/09 : savoir si la gêne sera forte ce soir-là)."""
    if fiche["cible"] != "lune":
        return None
    try:
        pic = datetime.fromisoformat(fiche["pic_utc"])
        return f"{int(round(phase_lunaire(pic)['illumination_pct']))} %"
    except Exception:
        return None


def _fidelite_txt(fiche: dict) -> str | None:
    """« précision pic ±3,2 s · bande ±2,8 km (TLE à 3,2 j) » ou None
    (fiches héritées/annulées sans clé). Retour 16/10 : l'incertitude
    affichée est celle du TLE (âge de l'époque), PAS une erreur de
    calcul — c'est la seule limite physique restante entre deux SGP4
    bien écrits (audit bot vs transit-finder : pics à ±4-6 s et bande
    ±3 km pour un TLE de 3 j). Calage : cf. _transits_station."""
    try:
        inc_s = float(fiche.get("incertitude_s") or 0)
        inc_km = float(fiche.get("incertitude_km") or 0)
        age = float(fiche.get("tle_age_j") or 0)
    except (TypeError, ValueError):
        return None
    if age <= 0 or (inc_s <= 0 and inc_km <= 0):
        return None
    return (
        f"précision pic ±{inc_s:.1f} s · bande ±{inc_km:.1f} km "
        f"(TLE à {age:.1f} j)".replace(".", ",")
    )


def construire_embed(fiche: dict, palier: str | None = None) -> dict:
    pic = datetime.fromisoformat(fiche["pic_utc"])
    nature = "Soleil" if fiche["cible"] == "soleil" else "Lune"

    timestamp_text = None
    if palier:
        timestamp_text = f"Rappel {palier} — {LIBELLES_PALIER.get(palier, '')}"

    # Retour 07/10 : les SECONDES dans l'intitulé (gros texte du titre),
    # même si le champ Date les répète — un transit dure 0,5 à 3 s,
    # chaque seconde compte.
    _p_titre = vers_paris(pic)
    date_titre = (
        f"{JOURS_FR[_p_titre.weekday()].capitalize()} {_p_titre.day} "
        f"{MOIS_FR[_p_titre.month - 1]} {_p_titre.year}, "
        f"{_p_titre.hour}h{_p_titre.minute:02d}m{_p_titre.second:02d}s"
    )

    builder = transit_embed(
        transit_type=f"{fiche['station']} devant {nature == 'Soleil' and 'le Soleil' or 'la Lune'}",
        date=_date_txt(pic),
        date_courte=date_titre,
        best_zone=_zone_txt(fiche),
        # Retour 07/10 (v4) : les DÉCIMALES s'affichent (transit-finder
        # : « visibility path width: 10.99 km »), virgule française.
        band_width=f"{fiche['bande_km']:.2f} km".replace(".", ","),
        duration=f"{fiche['duree_s']:.1f} s",
        altitude_deg=f"{fiche['altitude_deg']:.0f}°",
        moon_pct=_lune_pct_txt(fiche),
        narrative=_narration(fiche["cible"]),
        timestamp_text=timestamp_text,
        subcategory=fiche["sub"],
        signal_level="📶📶" if palier in (None, "7j") else "📶📶📶",
        ref_id=fiche.get("ref_id"),
        # Retour 16/10 : la fidélité TLE (±s / ±km) est affichée quand la
        # fiche la porte — les fiches héritées/cancel ne l'ont pas → None.
        fidelite=_fidelite_txt(fiche),
        # Retour utilisateur 01/10 : le T-1h est le DERNIER palier avant
        # le transit (0,5-3 s !) → rouge urgence + bandeau 🚨 IMMINENT.
        imminent=(palier == "1h"),
        attention=(1 if palier == "1j" else 0),
    )
    return builder.to_dict()


def _envoyer_avec_carte(fiche: dict, payload: dict, subcategory: str):
    """Annonce AVEC la carte en grande pièce jointe (demande 06/10 :
    « image en grand format à la fin du message, comme transit-finder »).

    Repli propre : carte indisponible (tuiles OSM KO, PIL manquant) ou
    envoi multipart refusé → l'embed part SEUL, comme avant. Jamais
    bloquant, jamais de message sans fiche.
    """
    from sentinelle.core.carte_transit import dessiner_carte_transit

    png = dessiner_carte_transit(fiche)
    if png:
        message_id = asyncio_run(discord_sender.send_embed_with_file(
            "transits", payload, png,
            nom_fichier="carte_transit.png", subcategory=subcategory,
        ))
        if message_id:
            return message_id
        logger.warning("Carte de transit non envoyée — annonce sans image")
    return asyncio_run(
        discord_sender.send_embed("transits", payload, subcategory=subcategory)
    )


def _embed_annulation(fiche: dict) -> dict:
    """Version 'annulé' du message, pour le PATCH (specs 4.8)."""
    pic = datetime.fromisoformat(fiche["pic_utc"])
    nature = "Soleil" if fiche["cible"] == "soleil" else "Lune"
    builder = transit_embed(
        transit_type=f"{fiche['station']} devant {nature == 'Soleil' and 'le Soleil' or 'la Lune'}",
        date=_date_txt(pic),
        date_courte=formater_date_fr_long(pic),
        best_zone=_zone_txt(fiche),
        band_width="—",
        duration="—",
        altitude_deg=None,
        narrative=_narration(fiche["cible"]),
        timestamp_text="⛔ ANNULÉ — le recalcul TLE place la bande hors de notre zone",
        subcategory=fiche["sub"],
        signal_level="📶",
    )
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# Revalidation (specs 4.8 : recalcul à chaque étape)
# ══════════════════════════════════════════════════════════════════

def _revalider_event(event: dict) -> tuple[str, dict | None]:
    """'valide' (fiche à jour) | 'corrige' (données affinées) |
    'deplace' | 'annule' | 'termine' | 'indetermine' (TLE injoignable).

    En 'valide'/'corrige', la fiche RETOURNÉE est le RECALCUL fraîchement
    mesuré (spot, durée fine, distances) : le cycle la resauvegarde —
    les fiches héritées (durée-minute, sans spot) partent en 'corrige'
    et leurs messages sont corrigés sur place.

    IMPORTANT (bug 30/09) : CelesTrak injoignable ≠ bande partie — une
    panne TLE ne doit JAMAIS provoquer d'annulation (un transit ISS×Lune
    a été faussement annulé pendant une erreur 500 de CelesTrak).
    """
    fiche = event["donnees_brutes"]
    if isinstance(fiche, str):
        fiche = json.loads(fiche)
    pic = datetime.fromisoformat(fiche["pic_utc"])
    now = datetime.now(timezone.utc)
    if pic < now - timedelta(hours=1):
        return ("termine", fiche)
    if fiche.get("annule"):
        return ("annule", fiche)

    station = next(s for s in STATIONS if s["nom"] == fiche["station"])
    if _charger_satellite(station["norad"]) is None:
        logger.warning(
            "TLE %s indisponible — revalidation reportée (pas d'annulation)",
            fiche["station"],
        )
        from sentinelle.core import superviseur

        superviseur.noter_execution("transits", "echec")  # CelesTrak KO
        return ("indetermine", fiche)

    fenetre = (pic - timedelta(hours=2), pic + timedelta(hours=2))
    trouves = _transits_station(station, fiche["cible"], fenetre=fenetre)
    if not trouves:
        return ("annule", fiche)

    meilleur = min(
        trouves,
        key=lambda t: abs((datetime.fromisoformat(t["pic_utc"]) - pic).total_seconds()),
    )
    ecart = abs((datetime.fromisoformat(meilleur["pic_utc"]) - pic).total_seconds())
    meilleur["ref_id"] = fiche.get("ref_id")
    if ecart > 600:  # la bande a bougé de plus de 10 min
        return ("deplace", meilleur)

    ancienne_duree = float(fiche.get("duree_s") or 0.0)
    heritee = "spot" not in fiche
    if heritee or abs(meilleur["duree_s"] - ancienne_duree) > max(1.0, 0.5 * ancienne_duree):
        return ("corrige", meilleur)
    return ("valide", meilleur)


def _palier_actuel(pic: datetime, now: datetime) -> str:
    """Stade d'alerte effectif pour un transit détecté tardivement."""
    restant = (pic - now).total_seconds()
    if restant > 6 * 86400:
        return "7j"
    if restant > 2 * 86400:
        return "3j"
    if restant > 12 * 3600:
        return "1j"
    return "1h"


def _event_proche_existant(station_nom: str, cible: str, pic: datetime) -> bool:
    """Un event du même couple station/cible existe déjà à ±30 min
    (ancien external_id à la minute près différent) → pas de doublon :
    la revalidation le corrigera au cycle suivant."""
    for event in db.get_events_par_categorie("transits"):
        if event["source"] != "celestrak" or event["statut"] != "a_venir":
            continue
        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            try:
                fiche = json.loads(fiche)
            except (ValueError, TypeError):
                continue
        if not isinstance(fiche, dict):
            continue
        if fiche.get("station") != station_nom or fiche.get("cible") != cible:
            continue
        try:
            autre = datetime.fromisoformat(fiche["pic_utc"])
        except (ValueError, TypeError, KeyError):
            continue
        if abs((autre - pic).total_seconds()) < 1800:
            return True
    return False


# ══════════════════════════════════════════════════════════════════
# Cycle principal
# ══════════════════════════════════════════════════════════════════

def _signaler_edition_impossible(message_id: str, diag: dict) -> None:
    """Qualifie un PATCH refusé sans jamais le confondre avec un succès.

    G02-B3 : après une rotation, un message publié par l'ancien webhook
    répond 404. On le dit explicitement (aucun repost, aucune suppression).
    """
    etat = asyncio_run(continuite.qualifier_echec(
        str(message_id), cfg.get_webhook("transits") or "",
        statut=diag.get("statut"), code=diag.get("code"),
    ))
    logger.warning(
        "Transit : message %s non édité (%s, HTTP %s, code %s)",
        message_id, etat, diag.get("statut"), diag.get("code"),
    )


def run_transits_stations(dry_run: bool = False) -> int:
    """Revalidation des transits suivis + détection de nouveaux + paliers."""
    actions = 0
    now = datetime.now(timezone.utc)

    # ── 1) Revalidation des transits à venir (specs 4.8) ─────────
    for event in db.get_events_par_categorie("transits"):
        if event["source"] != "celestrak" or event["statut"] != "a_venir":
            continue
        verdict, fiche = _revalider_event(event)

        if verdict == "termine":
            db.maj_event(event["id"], statut="termine")
            continue
        if verdict == "indetermine":
            continue  # CelesTrak injoignable : on retente au prochain cycle
        if verdict == "annule" and not fiche.get("annule"):
            fiche["annule"] = True
            if not dry_run:
                db.maj_event(event["id"], statut="termine", donnees_brutes=fiche)
                db.supprimer_paliers_par_event(event["id"])
            payload = _embed_annulation(fiche)
            if dry_run:
                logger.info("[DRY-RUN] Annulation transit %s", fiche["station"])
                actions += 1
                continue
            for msg in db.get_messages_par_event(event["id"]):
                diag: dict = {}
                if asyncio_run(discord_sender.edit_embed(
                    "transits", msg["message_id_discord"], payload,
                    diagnostic=diag,
                )):
                    actions += 1
                else:
                    _signaler_edition_impossible(msg["message_id_discord"], diag)
            logger.info("Transit %s ANNULÉ (bande sortie de zone)", fiche["station"])
            continue
        if verdict == "deplace":
            ancien_pic = fiche["pic_utc"]
            if dry_run:
                logger.info("[DRY-RUN] Déplacement transit %s", fiche["station"])
                actions += 1
                continue
            db.maj_event(event["id"], donnees_brutes=fiche, date_evenement=fiche["pic_utc"])
            db.supprimer_paliers_par_event(event["id"])
            for nom, delta in PALIERS_STATIONS:
                echeance = datetime.fromisoformat(fiche["pic_utc"]) - delta
                if echeance > now:
                    db.creer_paliers_multiples(
                        event["id"], [(nom, echeance.isoformat())]
                    )
            payload = construire_embed(fiche)
            ancien_paris = vers_paris(datetime.fromisoformat(ancien_pic))
            payload.setdefault("fields", []).append({
                "name": "🔄 Recalcul",
                "value": (
                    "Nouvelle heure (avant : "
                    f"{ancien_paris:%Hh%M}, heure de Paris) — TLE affinés"
                ),
                "inline": False,
            })
            for msg in db.get_messages_par_event(event["id"]):
                diag: dict = {}
                if asyncio_run(discord_sender.edit_embed(
                    "transits", msg["message_id_discord"], payload,
                    diagnostic=diag,
                )):
                    actions += 1
                else:
                    _signaler_edition_impossible(msg["message_id_discord"], diag)
            logger.info("Transit %s déplacé : %s → %s", fiche["station"], ancien_pic, fiche["pic_utc"])
            continue
        if verdict == "corrige":
            # Fiche héritée (durée aberrante, pas de spot) ou durée
            # sensiblement revue : BDD + PATCH des messages postés +
            # replanification des paliers (les données ont changé).
            if dry_run:
                logger.info("[DRY-RUN] Correction transit %s", fiche["station"])
                actions += 1
                continue
            db.maj_event(event["id"], donnees_brutes=fiche)
            db.supprimer_paliers_par_event(event["id"])
            for nom, delta in PALIERS_STATIONS:
                echeance = datetime.fromisoformat(fiche["pic_utc"]) - delta
                if echeance > now:
                    db.creer_paliers_multiples(
                        event["id"], [(nom, echeance.isoformat())]
                    )
            payload = construire_embed(fiche)
            payload.setdefault("fields", []).append({
                "name": "📋 Données affinées",
                "value": ("Durée réelle mesurée au spot optimal et distances "
                          "à la bande recalculées (grille fine)"),
                "inline": False,
            })
            for msg in db.get_messages_par_event(event["id"]):
                diag: dict = {}
                if asyncio_run(discord_sender.edit_embed(
                    "transits", msg["message_id_discord"], payload,
                    diagnostic=diag,
                )):
                    actions += 1
                else:
                    _signaler_edition_impossible(msg["message_id_discord"], diag)
            logger.info("Transit %s corrigé (durée réelle + spot optimal)", fiche["station"])
            continue

        # verdict == 'valide' : la fiche recalculée (spot, durée fine,
        # distances) remplace l'ancienne en BDD — migration silencieuse.
        if not dry_run:
            db.maj_event(event["id"], donnees_brutes=fiche)

    # ── 2) Détection de nouveaux transits ────────────────────────
    for station in STATIONS:
        for cible in ("soleil", "lune"):
            for fiche in _transits_station(station, cible):
                pic = datetime.fromisoformat(fiche["pic_utc"])
                external_id = f"{station['nom']}-{cible}-{pic:%Y%m%d%H%M}"
                existant = db.get_event_par_source("celestrak", external_id)
                if existant:
                    # Auto-résurrection (bug 30/09) : un transit marqué
                    # 'termine' (fausse annulation pendant une panne
                    # CelesTrak) est rétabli dès que la détection fraîche
                    # le retrouve DANS la zone — la détection du moment
                    # (TLE valide) est la vérité, le drapeau 'annule' écrit
                    # par l'ancien code ne fait pas foi. Le message Discord
                    # édité en ⛔ ANNULÉ est repatché à l'embed rétabli.
                    donnees = existant["donnees_brutes"]
                    if isinstance(donnees, str):
                        donnees = json.loads(donnees)
                    if existant["statut"] == "termine" and not donnees.get("annule"):
                        fiche["ref_id"] = donnees.get("ref_id")
                        if not dry_run:
                            db.maj_event(existant["id"], statut="a_venir", donnees_brutes=fiche)
                            db.supprimer_paliers_par_event(existant["id"])
                            paliers = [
                                (nom, (pic - delta).isoformat())
                                for nom, delta in PALIERS_STATIONS
                                if pic - delta > now
                            ]
                            if paliers:
                                db.creer_paliers_multiples(existant["id"], paliers)
                        logger.info("Transit %s RESURRECTÉ (fausse annulation panne TLE)", fiche["station"])
                        actions += 1
                    elif existant["statut"] == "termine" and donnees.get("annule"):
                        # Dégât de l'ANCIEN code (annule=True gravé pendant
                        # la panne) : la détection fraîche contredit cette
                        # annulation → rétablissement complet + repatch du
                        # message ⛔ déjà édité.
                        fiche["ref_id"] = donnees.get("ref_id")
                        payload = construire_embed(fiche)
                        payload.setdefault("fields", []).append({
                            "name": "🔄 Rétabli",
                            "value": ("Vérification TLE effectuée : le transit est bien "
                                      "dans notre zone (annulation erronée d'une panne "
                                      "de source) — spot et durée confirmés ci-dessus."),
                            "inline": False,
                        })
                        if not dry_run:
                            db.maj_event(existant["id"], statut="a_venir", donnees_brutes=fiche)
                            db.supprimer_paliers_par_event(existant["id"])
                            paliers = [
                                (nom, (pic - delta).isoformat())
                                for nom, delta in PALIERS_STATIONS
                                if pic - delta > now
                            ]
                            if paliers:
                                db.creer_paliers_multiples(existant["id"], paliers)
                            for msg in db.get_messages_par_event(existant["id"]):
                                asyncio_run(discord_sender.edit_embed(
                                    "transits", msg["message_id_discord"], payload
                                ))
                        logger.info("Transit %s RESURRECTÉ (annulation erronée réparée)", fiche["station"])
                        actions += 1
                    continue
                if _event_proche_existant(station["nom"], cible, pic):
                    continue
                # Ref = clé primaire (retour 07/10) : cible + heure du pic
                # incluse — l'ancien ºTRA-{jour}-{code}µ faisait d'un ISS×Lune
                # et d'un ISS×Soleil le même jour la MÊME réf.
                fiche["ref_id"] = ref_evenement(
                    "transits", pic, f"{station['code']}{cible[:3].upper()}"
                )

                if dry_run:
                    logger.info(
                        "[DRY-RUN] Transit %s/%s — %.1f s — spot %.4f/%.4f — %s",
                        station["nom"], cible, fiche["duree_s"],
                        fiche["spot"]["lat"], fiche["spot"]["lon"],
                        fiche["distances_bande"],
                    )
                    actions += 1
                    continue

                event_id = db.creer_event(
                    categorie="transits",
                    titre=f"Transit {station['nom']} — {pic.strftime('%d/%m/%Y %Hh%M')}",
                    sous_categorie=station["sub"],
                    description=json.dumps({"cible": cible, "lieu": fiche["lieu"]}),
                    date_evenement=fiche["pic_utc"],
                    statut="a_venir",
                    donnees_brutes=fiche,
                    source="celestrak",
                    external_id=external_id,
                )
                paliers = [
                    (nom, (pic - delta).isoformat())
                    for nom, delta in PALIERS_STATIONS
                    if pic - delta > now
                ]
                if paliers:
                    db.creer_paliers_multiples(event_id, paliers)
                actions += 1
                logger.info(
                    "Transit enregistré : %s/%s — %s (%d palier(s))",
                    station["nom"], cible, fiche["pic_utc"], len(paliers),
                )
                # Journal silencieux (02/10) :Mercure le faisait déjà,
                # pas les stations — un nouveau transit ISS/Tiangong
                # détecté ne laissait AUCUNE trace dans #logs. Note
                # scalpée : elle rejoint le lot « transits », posté par le
                # flush de fin de cycle (UN message pour le module).
                from sentinelle.core.journal_silencieux import noter_mouvement_discret

                _distances = fiche.get("distances_bande") or {}
                if _distances:
                    _lieu = min(_distances, key=lambda k: _distances[k]["km"])
                    _km = _distances[_lieu]["km"]
                    _vers = _distances[_lieu].get("direction") or ""
                    _bande = (f"bande à {_km} km de {config_nom_lieu(_lieu)}"
                              + (f" vers {_vers}" if _vers else ""))
                else:
                    _bande = "bande dans la zone"
                _pic_paris = vers_paris(pic)
                noter_mouvement_discret(
                    "transits",
                    f"{station['nom']} devant le {cible} le {_pic_paris:%d/%m/%Y} "
                    f"à {_pic_paris:%Hh%M} — {_bande} — "
                    f"{len(paliers)} rappel(s) programmé(s)",
                    categorie="transits",
                )
                # Annonce IMMÉDIATE si les premiers paliers (7j/3j) sont
                # déjà passés — sinon le transit ne serait annoncé qu'au
                # prochain palier futur, voire jamais (retour 30/09 :
                # "pourquoi je n'ai pas eu d'annonce ?").
                if pic - timedelta(days=7) <= now:
                    palier_actuel = _palier_actuel(pic, now)
                    payload = construire_embed(fiche, palier=palier_actuel)
                    message_id = _envoyer_avec_carte(fiche, payload, fiche["sub"])
                    if message_id:
                        db.enregistrer_message_discord(
                            event_id, palier_actuel, message_id, "transits"
                        )
                        # Cette annonce tient lieu du palier correspondant :
                        # sans ce marquage, le même 3j (ou 1j) repartait à
                        # son échéance — doublon observé sur les événements
                        # 304, 494 et 845 (archive du 27/11).
                        for palier_row in db.get_paliers_par_event(event_id):
                            if (
                                palier_row.get("palier") == palier_actuel
                                and not palier_row.get("envoye")
                            ):
                                db.marquer_palier_envoye(palier_row["id"])
                        logger.info(
                            "Annonce immédiate transit %s (stade %s — paliers antérieurs passés)",
                            station["nom"], palier_actuel,
                        )

    # ── 3) Échéances de paliers atteintes ────────────────────────
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "transits" or event["source"] != "celestrak":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue
        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            fiche = json.loads(fiche)
        if fiche.get("annule"):
            db.marquer_palier_envoye(palier_row["id"])
            continue

        payload = construire_embed(fiche, palier=palier_row["palier"])
        if dry_run:
            logger.info(
                "[DRY-RUN] Palier %s — transit %s", palier_row["palier"], fiche["station"]
            )
            actions += 1
            continue

        message_id = _envoyer_avec_carte(fiche, payload, fiche["sub"])
        if message_id:
            db.enregistrer_message_discord(
                event["id"], palier_row["palier"], message_id, "transits"
            )
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info(
                "Palier %s envoyé — transit %s", palier_row["palier"], fiche["station"]
            )

    # Réveils à l'échéance exacte (fix 02/10) : le cron transits est
    # HORAIRE ("0 * * * *"), donc sans one-shot le palier « 1h » partait au
    # premier tick plein après pic−1h — soit jusqu'à ~59 min de retard, et
    # pour un pic à 14h00m30s l'alerte H-1 arrivait APRÈS le transit.
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("transits", "transits")

    return actions


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)
