"""
🌑 SENTINELLE SPATIALE — Module ÉCLIPSES (3.2)

Détection + calcul locaux, SANS API externe (le calcul EST la source —
signal 📶📶📶 garanti, specs 4.6) :
  - Éclipses LUNAIRES : skyfield.eclipselib (almanac officiel JPL)
  - Éclipses SOLAIRES : géométrie du cône d'ombre implémentée ici
    (alignement Soleil-Lune vu de la Terre + demi-angles du cône)

Portée MONDIALE obligatoire (specs 3) : liste de zones testées au moment
du maximum + calcul local début/max/fin/obscuration % pour les deux sites
configurés. Paliers specs 4.6 : J-365 → J-30 → J-10 → J-7 → J-1 → T-15min.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import numpy as np
from numpy import cos, degrees, arcsin, sqrt

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.sites import cles_lieux, nom_lieu
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import eclipse_embed
from sentinelle.core.skyfield_engine import (
    _get_ephemerides,
    _get_ts,
    _get_loader,
    formater_heure_paris,
)
from sentinelle.utils.time_utils import formater_date_fr_long

logger = logging.getLogger(__name__)

# Paliers specs 4.6 (+ J-10 manquant dans le config → liste complète ici)
PALIERS_ECLIPSE = [
    ("1an", timedelta(days=365)),
    ("1mois", timedelta(days=30)),
    ("10j", timedelta(days=10)),
    ("7j", timedelta(days=7)),
    ("1j", timedelta(days=1)),
    ("T-15min", timedelta(minutes=15)),
]

# Zones mondiales (lat, lon, nom) — testées au moment du maximum (specs 3)
ZONES_MONDE = [
    (48.85, 2.35, "France (Paris)"),
    (40.42, -3.70, "Espagne (Madrid)"),
    (36.72, -4.42, "Espagne (Malaga)"),
    (33.57, -7.59, "Maroc (Casablanca)"),
    (36.80, 3.06, "Algérie (Alger)"),
    (41.00, 28.97, "Turquie (Istanbul)"),
    (30.04, 31.24, "Égypte (Le Caire)"),
    (40.71, -74.00, "USA (New York)"),
    (-23.55, -46.63, "Brésil (São Paulo)"),
    (35.68, 139.69, "Japon (Tokyo)"),
    (-33.87, 151.21, "Australie (Sydney)"),
    (55.75, 37.62, "Russie (Moscou)"),
]

# Seuil ÉDITORIAL de publication d'une éclipse solaire locale. C'est une
# fraction d'OBSCURATION (aire du disque solaire occultée), jamais une
# magnitude (rapport des diamètres) : NASA, « Glossary of Solar Eclipse
# Terms », https://eclipse.gsfc.nasa.gov/SEhelp/SEglossary.html .
OBSCURATION_SEUIL_EDITORIAL = 0.005  # 0,5 % de la surface solaire
#: Pas du balayage local (30 s). Un contact plus court que ce pas peut
#: être manqué : c'est une limite d'échantillonnage documentée, pas une
#: preuve d'absence. On ne développe pas de moteur de contacts complet.
PAS_ECHANTILLONNAGE_MIN = 0.5

STATUT_VISIBLE = "visible"
STATUT_VISIBLE_SOUS_SEUIL = "visible_sous_seuil"
STATUT_NON_VISIBLE = "non_visible"
STATUT_INDETERMINE = "indetermine"


def classer_obscuration(obscuration: float | None) -> str:
    """Classe une obscuration solaire (fraction [0, 1]) pour l'édition.

    Le seuil de 0,005 est un choix éditorial, pas une limite physique de
    visibilité : une obscuration de 0,4 % reste géométriquement visible.
    Une obscuration absente ou nulle ne prouve pas l'absence de contact.
    """
    if obscuration is None:
        return STATUT_INDETERMINE
    if obscuration < 0.0 or obscuration > 1.0:
        return STATUT_INDETERMINE
    if obscuration <= 0.0:
        return STATUT_NON_VISIBLE
    if obscuration < OBSCURATION_SEUIL_EDITORIAL:
        return STATUT_VISIBLE_SOUS_SEUIL
    return STATUT_VISIBLE


def classer_visibilite_solaire(
    contact_geometrique: bool,
    contact_observable: bool,
    obscuration_max: float | None,
) -> str:
    """Sépare contact géométrique, visibilité au-dessus de l'horizon et seuil.

    Un contact géométrique dont le Soleil est toujours sous l'horizon est
    ``non_visible`` depuis le lieu ; l'absence de données est
    ``indetermine``. Un contact observable sous 0,5 % reste
    ``visible_sous_seuil`` et ne doit jamais être présenté comme invisible.
    """
    if not contact_geometrique:
        return STATUT_NON_VISIBLE
    if not contact_observable:
        return STATUT_NON_VISIBLE
    return classer_obscuration(obscuration_max)

# Ellipsoïde WGS84 (km) — intersection de l'axe d'ombre (3.2.1)
A_ELL, B_ELL = 6378.137, 6356.7523142


def _geodetique_de_itrf(x_km: float, y_km: float, z_km: float) -> tuple[float, float]:
    """(lat, lon) géodésiques WGS84 depuis un vecteur ITRF (Bowring).

    Même conversion que la graine d'ombre du module transits : sur
    l'ellipsoïde, la latitude géodésique diffère de la géocentrique
    jusqu'à ~0,19° (≈ 12 km) — on fait donc l'itération complète.
    """
    import math

    e2 = (A_ELL**2 - B_ELL**2) / A_ELL**2
    lon = math.degrees(math.atan2(y_km, x_km))
    p = math.hypot(x_km, y_km)
    lat = math.atan2(z_km, p * (1 - e2))
    for _ in range(4):
        n = A_ELL / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        lat = math.atan2(z_km, p * (1 - e2 * n / (n + (p / math.cos(lat) - n))))
    return math.degrees(lat), lon


# ══════════════════════════════════════════════════════════════════
# 3.2.1 — Détection des éclipses à venir
# ══════════════════════════════════════════════════════════════════

def detecter_eclipses_lunaires(nb_annees: float = 3.0) -> list[dict]:
    """Éclipses lunaires à venir (eclipselib : PÉNOMBRALE/PARTIELLE/TOTALE)."""
    from skyfield import eclipselib

    eph, ts = _get_ephemerides(), _get_ts()
    now = datetime.now(timezone.utc)
    t0, t1 = ts.from_datetime(now), ts.tt_jd(ts.from_datetime(now).tt + 365.25 * nb_annees)
    times, flags, details = eclipselib.lunar_eclipses(t0, t1, eph)
    types = {0: "PÉNOMBRALE", 1: "PARTIELLE", 2: "TOTALE"}

    resultats = []
    for index, (t, fl) in enumerate(zip(times, flags)):
        # `lunar_eclipses` ne fournit pas les contacts locaux, mais donne les
        # magnitudes pénombrale et ombrale (fraction du diamètre lunaire
        # plongée dans l'ombre). On les conserve sans les confondre avec une
        # obscuration du disque solaire.
        magnitudes = {}
        for cle, libelle in (
            ("penumbral_magnitude", "magnitude_penombre"),
            ("umbral_magnitude", "magnitude_ombre"),
        ):
            try:
                valeur = float(details[cle][index])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            magnitudes[libelle] = round(valeur, 3)
        resultats.append({
            "type_eclipse": f"LUNAIRE {types[int(fl)]}",
            "sous_categorie": "lune",
            "pic_utc": t.utc_datetime().replace(tzinfo=timezone.utc),
            "nature": "lunaire",
            **magnitudes,
        })
    return resultats


def detecter_eclipses_solaires(
    nb_annees: float = 3.0,
    depuis: datetime | None = None,
    jusqua: datetime | None = None,
) -> list[dict]:
    """Éclipses solaires à venir par géométrie du cône d'ombre.

    Principe : une éclipse est possible autour de chaque nouvelle lune.
    On cherche le MINIMUM de séparation géocentrique Soleil-Lune (± 14 h,
    pas de 5 min) et on teste le contact AVEC PARALLAXE : depuis la
    surface, la Lune paraît décalée jusqu'à ~0,95° par rapport au centre
    de la Terre — bug 01/10 : l'ancien test géocentrique seul ratait
    l'éclipse TOTALE du 22/07/2028 (Sydney, séparation 0,61° > 0,54°)
    et les 4 partielles de 2029.

    La nature (TOTALE/ANNULAIRE/PARTIELLE) est mesurée TOPOCENTRIQUEMENT
    dans les zones témoins (avant : déduite du centre de la Terre, faux
    pour les partielles) ; l'instant retenu est le minimum réel, pas la
    nouvelle lune de l'almanac (conjonction en longitude ± 1 h).
    """
    from skyfield import almanac

    eph, ts = _get_ephemerides(), _get_ts()
    now = datetime.now(timezone.utc)
    t0 = ts.from_datetime(depuis or now)
    t1 = ts.tt_jd((ts.from_datetime(jusqua) if jusqua else ts.from_datetime(now)).tt
                  + 365.25 * (nb_annees if jusqua is None else 0.0))
    times, flags = almanac.find_discrete(t0, t1, almanac.moon_phases(eph))

    resultats = []
    terre, soleil, lune = eph["earth"], eph["sun"], eph["moon"]

    for t, fl in zip(times, flags):
        if int(fl) != 0:  # 0 = nouvelle lune
            continue

        # Minimum de séparation géocentrique autour de la nouvelle lune
        # (± 14 h, pas de 5 min) — vectorisé.
        grille = ts.tt_jd(np.linspace(t.tt - 14.0 / 24, t.tt + 14.0 / 24, 337))
        e = terre.at(grille)
        lat_lune, lon_lune, _dl = e.observe(lune).apparent().ecliptic_latlon("date")
        lat_soleil, lon_soleil, _ds = e.observe(soleil).apparent().ecliptic_latlon("date")
        dlat = lat_lune.degrees - lat_soleil.degrees
        dlon = lon_lune.degrees - lon_soleil.degrees
        sep = np.hypot(dlat, dlon * np.cos(np.radians(dlat)))
        i_min = int(np.argmin(sep))
        t_pic = grille[i_min]

        sep_min = float(sep[i_min])
        dist_lune = float(e.observe(lune).distance().km[i_min])
        dist_soleil = float(e.observe(soleil).distance().km[i_min])
        rayon_ang_lune = float(np.degrees(1737.4 / dist_lune))     # demi-diamètre
        rayon_ang_soleil = float(np.degrees(695700 / dist_soleil))
        parallaxe = float(np.degrees(np.arcsin(min(1.0, 6378.137 / dist_lune))))

        if sep_min > rayon_ang_lune + rayon_ang_soleil + parallaxe:
            continue  # aucun contact possible, même depuis la surface

        # Nature : intersection de l'AXE D'OMBRE (droite Soleil→Lune) avec
        # l'ellipsoïde terrestre = point de plus grande éclipse. Là-bas, un
        # contact CENTRAL (séparation topocentrique minimale ≤ |rl − rs|)
        # détermine TOTALE/ANNULAIRE par les tailles apparentes LOCALES —
        # l'ancien test géocentrique disait TOTALE pour une annulaire et
        # réciproquement, et le test aux zones témoins figées ratait les
        # trajectoires sans zone (océan, pôle). Pas de contact central →
        # PARTIELLE.
        nature = "PARTIELLE"
        # Tout le calcul d'axe en repère ITRF (même technique que la graine
        # d'ombre du module transits) : l'ellipsoïde WGS84 y est aligné sur
        # les axes, l'intersection donne DONC directement le point géodésique
        # — aucune rotation manuelle. (L'ancienne chaîne « rotation GAST »
        # était doublement fausse : t.gast de Skyfield est en HEURES, pas en
        # radians — d'où une erreur de ~109° sur la longitude du point d'axe
        # — et Rz(−GAST) seule oublie précession/nutation.)
        from skyfield.framelib import itrs

        pos_l = terre.at(t_pic).observe(lune).apparent().frame_xyz(itrs).km
        pos_s = terre.at(t_pic).observe(soleil).apparent().frame_xyz(itrs).km
        axe = pos_l - pos_s
        axe = axe / float(np.linalg.norm(axe))
        a_q = (axe[0] ** 2 + axe[1] ** 2) / A_ELL**2 + axe[2] ** 2 / B_ELL**2
        b_q = 2.0 * ((pos_l[0] * axe[0] + pos_l[1] * axe[1]) / A_ELL**2
                     + pos_l[2] * axe[2] / B_ELL**2)
        c_q = (pos_l[0] ** 2 + pos_l[1] ** 2) / A_ELL**2 + pos_l[2] ** 2 / B_ELL**2 - 1.0
        discriminant = b_q * b_q - 4.0 * a_q * c_q
        if discriminant > 0 and a_q > 0:
            # Racine MOINDRE = ENTRÉE de l'axe dans l'ellipsoïde (côté jour,
            # là où tombe l'ombre) ; la racine opposée est la sortie, côté
            # nuit — l'ancien « + racine » évaluait l'antipode : tout
            # ressortait PARTIELLE.
            s_axe = (-b_q - float(np.sqrt(discriminant))) / (2.0 * a_q)
            point = pos_l + s_axe * axe
            lat_axe, lon_axe = _geodetique_de_itrf(
                float(point[0]), float(point[1]), float(point[2])
            )

            obs_axe = terre + _topos_from_latlon(lat_axe, lon_axe)
            # Coarse ± 2 h (2,5 min) puis AFFINAGE ± 3 min (5 s) : au point
            # d'axe la séparation s'annule à UN instant précis — une grille
            # de 2,5 min laissait un min de ~0,01° soit l'ordre de
            # |rl − rs| → la nature basculait au hasard entre PARTIELLE
            # et centrale.
            grille_nature = ts.tt_jd(t_pic.tt + np.arange(-48, 49) * (2.5 / 60 / 24))
            rel_l = obs_axe.at(grille_nature).observe(lune).apparent()
            rel_s = obs_axe.at(grille_nature).observe(soleil).apparent()
            sep_topo = np.asarray(rel_l.separation_from(rel_s).degrees)
            i_m = int(np.argmin(sep_topo))
            grille_fine = ts.tt_jd(
                grille_nature[i_m].tt + np.arange(-36, 37) * (5.0 / 86400)
            )
            rel_lf = obs_axe.at(grille_fine).observe(lune).apparent()
            rel_sf = obs_axe.at(grille_fine).observe(soleil).apparent()
            sep_fine = np.asarray(rel_lf.separation_from(rel_sf).degrees)
            i_m = int(np.argmin(sep_fine))
            obs_m = obs_axe.at(grille_fine[i_m])
            rl_t = rayon_angulaire(obs_m.observe(lune).apparent(), 1737.4)
            rs_t = rayon_angulaire(obs_m.observe(soleil).apparent(), 695700)
            if float(sep_fine[i_m]) <= abs(rl_t - rs_t):
                nature = "TOTALE" if rl_t >= rs_t else "ANNULAIRE"

        resultats.append({
            "type_eclipse": f"SOLAIRE {nature}",
            "sous_categorie": "soleil",
            "pic_utc": t_pic.utc_datetime().replace(tzinfo=timezone.utc),
            "nature": "solaire",
            "separation_deg": round(sep_min, 4),
        })

    return resultats


def detecter_eclipses(nb_annees: float = 3.0) -> list[dict]:
    """Toutes les éclipses à venir, triées par date."""
    toutes = detecter_eclipses_lunaires(nb_annees) + detecter_eclipses_solaires(nb_annees)
    return sorted(toutes, key=lambda e: e["pic_utc"])


# ══════════════════════════════════════════════════════════════════
# 3.2.2 — Couverture locale (obscuration %, début/max/fin) par lieu
# ══════════════════════════════════════════════════════════════════

def couverture_solaire_locale(eclipse: dict, lieu_key: str,
                              pas_minutes: float = PAS_ECHANTILLONNAGE_MIN) -> dict:
    """Circonstances locales d'une éclipse solaire, sans faux négatif.

    On calcule l'**obscuration** (fraction d'aire du disque solaire
    occultée), pas la magnitude. La magnitude d'une éclipse solaire est le
    rapport des diamètres apparents Lune/Soleil, exprimé comme la fraction
    du diamètre solaire couverte : elle est supérieure ou égale à 1 pendant
    la totalité et peut dépasser 1 lorsque la Lune paraît plus grande que le
    Soleil. Au maximum d'une totale centrale, sa valeur dépend du rapport
    des diamètres et n'est pas nécessairement 1 ; l'obscuration, elle,
    atteint 1 pendant la totalité. Voir NASA, « Glossary of Solar Eclipse
    Terms » : <https://eclipse.gsfc.nasa.gov/SEhelp/SEglossary.html>. La
    magnitude n'est pas bornée à [0, 1] et n'est jamais utilisée comme seuil.

    Le balayage couvre ±3 h autour du maximum, avec un pas de 30 s. Un
    contact plus court que le pas peut être manqué ; les résultats portent
    cette limite (`resolution_min`) et ne transforment jamais une absence
    d'échantillon en certitude physique. On distingue quatre états :

    - ``visible`` : contact et obscuration ≥ 0,005 ;
    - ``visible_sous_seuil`` : contact réel mais obscuration < 0,005 ;
    - ``non_visible`` : aucun contact, ou Soleil sous l'horizon pendant
      toute la portion géométrique ;
    - ``indetermine`` : données insuffisantes ou calcul impossible.

    Le seuil de 0,005 est éditorial, jamais une limite physique. Les
    horaires renvoyés sont ceux de la portion EFFECTIVEMENT observable :
    ``debut_avant_lever`` / ``fin_apres_coucher`` signalent un événement
    tronqué par l'horizon. ``debut_geometrique`` et ``fin_geometrique``
    restent disponibles pour l'analyse.
    """
    if pas_minutes <= 0:
        pas_minutes = 1
    pic = eclipse.get("pic_utc")
    if not isinstance(pic, datetime):
        return {
            "statut": STATUT_INDETERMINE,
            "couverture_fraction": None,
            "couverture_pct": None,
            "debut": None, "maximum": None, "fin": None,
            "resolution_min": pas_minutes,
            "raison": "instant du maximum absent",
        }
    if pic.tzinfo is None:
        pic = pic.replace(tzinfo=timezone.utc)

    try:
        eph, ts = _get_ephemerides(), _get_ts()
        terre, soleil, lune = eph["earth"], eph["sun"], eph["moon"]
        observateur = terre + _topos(lieu_key)
    except Exception as exc:  # éphémérides indisponibles : ne pas inventer
        logger.warning("Circonstances solaires indisponibles (%s) : %s", lieu_key, exc)
        return {
            "statut": STATUT_INDETERMINE,
            "couverture_fraction": None,
            "couverture_pct": None,
            "debut": None, "maximum": None, "fin": None,
            "resolution_min": pas_minutes,
            "raison": "éphémérides indisponibles",
        }

    t_start = pic - timedelta(hours=3)
    n = int(3 * 2 * 60 / pas_minutes) + 1

    contact_geo = False
    contact_observable = False
    premier_geo = dernier_geo = None
    premier_obs = dernier_obs = None
    max_frac_geo = 0.0
    max_frac_obs = 0.0
    t_max_geo = None
    t_max_obs = None
    hauteur_max = None
    hauteur_au_max = None
    hauteur_au_max_geo = None
    hauteur_premier_geo = None
    hauteur_dernier_geo = None

    for i in range(n):
        dt = t_start + timedelta(minutes=pas_minutes * i)
        tt = ts.from_datetime(dt)
        obs = observateur.at(tt)
        rel_lune = obs.observe(lune).apparent()
        rel_soleil = obs.observe(soleil).apparent()
        sep = float(rel_lune.separation_from(rel_soleil).degrees)
        r_lune = rayon_angulaire(rel_lune, 1737.4)
        r_soleil = rayon_angulaire(rel_soleil, 695700)
        if sep >= r_lune + r_soleil:
            continue

        hauteur = float(rel_soleil.altaz()[0].degrees)
        contact_geo = True
        if premier_geo is None:
            premier_geo = dt
            hauteur_premier_geo = hauteur
        dernier_geo = dt
        hauteur_dernier_geo = hauteur
        frac = fraction_occultee(sep, r_lune, r_soleil)
        if frac > max_frac_geo or t_max_geo is None:
            max_frac_geo = frac
            t_max_geo = dt
            hauteur_au_max_geo = hauteur

        # Une éclipse sous l'horizon n'est pas observable depuis ce lieu.
        if hauteur <= 0.0:
            continue
        contact_observable = True
        if premier_obs is None:
            premier_obs = dt
        dernier_obs = dt
        hauteur_max = hauteur if hauteur_max is None else max(hauteur_max, hauteur)
        if frac > max_frac_obs or t_max_obs is None:
            max_frac_obs = frac
            t_max_obs = dt
            hauteur_au_max = hauteur

    statut = classer_visibilite_solaire(
        contact_geo, contact_observable, max_frac_obs if contact_observable else None
    )
    if statut == STATUT_INDETERMINE:
        raison = "obscuration non déterminée"
    elif statut == STATUT_NON_VISIBLE and not contact_geo:
        raison = "aucun contact géométrique avec le Soleil depuis ce lieu"
    elif statut == STATUT_NON_VISIBLE:
        raison = "Soleil sous l'horizon pendant toute la portion géométrique"
    elif statut == STATUT_VISIBLE_SOUS_SEUIL:
        raison = "contact réel, obscuration sous le seuil éditorial de 0,5 %"
    else:
        raison = "contact réel et obscuration au-dessus du seuil éditorial"

    return {
        "statut": statut,
        "couverture_fraction": round(max_frac_obs, 6) if contact_observable else None,
        "couverture_pct": round(max_frac_obs * 100, 1) if contact_observable else None,
        "debut": premier_obs,
        "maximum": t_max_obs,
        "fin": dernier_obs,
        "debut_geometrique": premier_geo,
        "fin_geometrique": dernier_geo,
        "debut_avant_lever": bool(
            contact_observable and premier_geo is not None
            and hauteur_premier_geo is not None and hauteur_premier_geo <= 0.0
            and premier_obs != premier_geo
        ),
        "fin_apres_coucher": bool(
            contact_observable and dernier_geo is not None
            and hauteur_dernier_geo is not None and hauteur_dernier_geo <= 0.0
            and dernier_obs != dernier_geo
        ),
        "hauteur_soleil_au_maximum": (
            round(hauteur_au_max, 1) if hauteur_au_max is not None else None
        ),
        "hauteur_soleil_max": round(hauteur_max, 1) if hauteur_max is not None else None,
        # Maximum GÉOMÉTRIQUE (même sous l'horizon) et maximum LOCAL
        # OBSERVABLE sont deux instants distincts : ne jamais présenter
        # l'obscuration géométrique comme ce qu'un observateur verra.
        "maximum_geometrique": t_max_geo,
        "hauteur_soleil_au_maximum_geometrique": (
            round(hauteur_au_max_geo, 1)
            if hauteur_au_max_geo is not None else None
        ),
        "obscuration_max_geometrique": round(max_frac_geo * 100, 1),
        "resolution_min": pas_minutes,
        "raison": raison,
    }


def couverture_lunaire_locale(eclipse: dict, lieu_key: str,
                              pas_minutes: int = 2) -> dict:
    """Hauteur de la Lune au maximum d'une éclipse lunaire.

    Skyfield ne renvoie pas les contacts locaux d'une éclipse lunaire. On
    ne peut donc pas affirmer « non visible » si le maximum est sous
    l'horizon : la Lune peut se lever avant la fin de l'éclipse. Dans ce
    cas le statut est ``indetermine``, jamais un faux « aucune position ».
    Aucune couverture de 100 % n'est affichée : une éclipse pénombrale ne
    couvre pas tout le disque lunaire.
    """
    pic = eclipse.get("pic_utc")
    if not isinstance(pic, datetime):
        return {"statut": STATUT_INDETERMINE, "couverture_pct": None,
                "maximum": None, "hauteur_deg": None,
                "raison": "instant du maximum absent"}
    if pic.tzinfo is None:
        pic = pic.replace(tzinfo=timezone.utc)
    try:
        eph, ts = _get_ephemerides(), _get_ts()
        obs = (eph["earth"] + _topos(lieu_key)).at(ts.from_datetime(pic))
        alt, _az, _dist = obs.observe(eph["moon"]).apparent().altaz()
        hauteur = float(alt.degrees)
    except Exception as exc:
        logger.warning("Visibilité lunaire indisponible (%s) : %s", lieu_key, exc)
        return {"statut": STATUT_INDETERMINE, "couverture_pct": None,
                "maximum": pic, "hauteur_deg": None,
                "raison": "éphémérides indisponibles"}
    if hauteur <= 0.0:
        return {
            "statut": STATUT_INDETERMINE,
            "couverture_pct": None,
            "maximum": pic,
            "hauteur_deg": round(hauteur, 1),
            "raison": "maximum sous l'horizon : portion locale non déterminée",
        }
    return {
        "statut": STATUT_VISIBLE,
        "couverture_pct": None,
        "maximum": pic,
        "debut": None,
        "fin": None,
        "hauteur_deg": round(hauteur, 1),
    }


def _topos(lieu_key: str):
    from skyfield.api import wgs84

    lieu = config.LIEUX.get(lieu_key) or next(iter(config.LIEUX.values()))
    return wgs84.latlon(lieu["latitude"], lieu["longitude"])


def rayon_angulaire(position, rayon_km: float) -> float:
    """Demi-diamètre apparent (deg) d'un corps depuis une position."""
    import math

    dist_km = float(np.linalg.norm(position.distance().km))
    return math.degrees(math.asin(min(1.0, rayon_km / dist_km)))


def fraction_occultee(sep_deg: float, r_lune: float, r_soleil: float) -> float:
    """Aire d'intersection de deux disques / aire du disque éclipsé (Soleil).

    r_lune : rayon apparent de la Lune (occulter) ; r_soleil : rayon apparent
    du Soleil (éclipsé). Retourne une fraction ∈ [0, 1].
    """
    import math

    d, a, b = sep_deg, r_lune, r_soleil
    if d >= a + b:
        return 0.0
    if d <= abs(a - b):
        # L'ombre couvre entièrement le Soleil si la Lune paraît plus grande
        return 1.0 if a >= b else (a ** 2) / (b ** 2)
    # Cas général (intersection de deux disques, formule classique)
    f1 = a ** 2 * math.acos((d ** 2 + a ** 2 - b ** 2) / (2 * d * a))
    f2 = b ** 2 * math.acos((d ** 2 + b ** 2 - a ** 2) / (2 * d * b))
    f3 = 0.5 * math.sqrt((-d + a + b) * (d + a - b) * (d - a + b) * (d + a + b))
    return (f1 + f2 - f3) / (math.pi * b ** 2)


# ══════════════════════════════════════════════════════════════════
# Zones mondiales au moment du maximum (specs 3)
# ══════════════════════════════════════════════════════════════════

def zones_visibles(eclipse: dict) -> list[str]:
    """Zones du monde où l'éclipse est visible au moment du maximum."""
    eph, ts = _get_ephemerides(), _get_ts()
    terre, soleil, lune = eph["earth"], eph["sun"], eph["moon"]
    visibles = []

    for lat, lon, nom in ZONES_MONDE:
        topos = _topos_from_latlon(lat, lon)
        obs = (terre + topos).at(ts.from_datetime(eclipse["pic_utc"]))

        if eclipse["nature"] == "solaire":
            rel_l = obs.observe(lune).apparent()
            rel_s = obs.observe(soleil).apparent()
            sep = float(rel_l.separation_from(rel_s).degrees)
            hauteur = float(rel_s.altaz()[0].degrees)
            # Un contact sous l'horizon n'est pas une observation possible.
            if (hauteur > 0.0
                    and sep < rayon_angulaire(rel_l, 1737.4) + rayon_angulaire(rel_s, 695700)):
                visibles.append(nom)
        else:
            alt = obs.observe(lune).apparent().altaz()[0]
            if alt.degrees > 0:
                visibles.append(nom)

    return visibles


def _topos_from_latlon(lat: float, lon: float):
    from skyfield.api import wgs84

    return wgs84.latlon(lat, lon)


# ══════════════════════════════════════════════════════════════════
# Fiche + cycle
# ══════════════════════════════════════════════════════════════════

def construire_fiche(eclipse: dict) -> dict:
    """Fiche normalisée : statuts locaux distincts et obscuration solaire.

    Une obscuration faible mais réellement calculée reste affichée ; elle
    n'est jamais remplacée par « aucune position ». Les éclipses lunaires
    n'affichent pas de pourcentage de couverture (100 % serait faux pour
    une pénombrale).
    """
    zones = zones_visibles(eclipse)
    horaires_par_lieu = {}
    couvertures = []
    statuts_locaux = {}
    obscurations = []

    for lieu_key in cles_lieux()[:2]:
        nom = nom_lieu(lieu_key)
        if eclipse["nature"] == "solaire":
            cov = couverture_solaire_locale(eclipse, lieu_key)
            statuts_locaux[nom] = cov["statut"]
            if cov["statut"] in (STATUT_VISIBLE, STATUT_VISIBLE_SOUS_SEUIL):
                couvertures.append((nom, round(cov["couverture_pct"], 1)))
                obscurations.append(cov["couverture_pct"])
                horaires_par_lieu[nom] = {
                    "debut": formater_heure_paris(cov["debut"]),
                    "maximum": formater_heure_paris(cov["maximum"]),
                    "fin": formater_heure_paris(cov["fin"]),
                    "statut": cov["statut"],
                    "hauteur_soleil": cov.get("hauteur_soleil_au_maximum"),
                    "debut_avant_lever": cov.get("debut_avant_lever", False),
                    "fin_apres_coucher": cov.get("fin_apres_coucher", False),
                    "maximum_geometrique": formater_heure_paris(
                        cov.get("maximum_geometrique")
                    ),
                    "hauteur_soleil_maximum_geometrique": cov.get(
                        "hauteur_soleil_au_maximum_geometrique"
                    ),
                    "resolution_min": cov.get("resolution_min"),
                }
        else:
            cov = couverture_lunaire_locale(eclipse, lieu_key)
            statuts_locaux[nom] = cov["statut"]
            if cov["statut"] == STATUT_VISIBLE:
                # Pas de pourcentage : une pénombrale ne couvre pas 100 %.
                couvertures.append((nom, None))
                horaires_par_lieu[nom] = {
                    "debut": "—", "maximum": formater_heure_paris(cov["maximum"]), "fin": "—",
                    "hauteur_lune": cov.get("hauteur_deg"),
                }

    return {
        "type_eclipse": eclipse["type_eclipse"],
        "nature": eclipse["nature"],
        "sous_categorie": eclipse["sous_categorie"],
        "pic_utc": eclipse["pic_utc"].isoformat(),
        "couvertures": couvertures,
        "statuts_locaux": statuts_locaux,
        "obscuration_max_pct": max(obscurations) if obscurations else None,
        "seuil_editorial_obscuration": OBSCURATION_SEUIL_EDITORIAL,
        "horaires_par_lieu": horaires_par_lieu,
        "zones": zones,
    }


def construire_embed(fiche: dict, palier: str | None = None, ref_id: str | None = None) -> dict:
    pic = datetime.fromisoformat(fiche["pic_utc"])
    date_label = formater_date_fr_long(pic)
    times_by_location = fiche.get("horaires_par_lieu") or {}

    timestamp_text = None
    if palier:
        idx = [p for p, _ in PALIERS_ECLIPSE].index(palier)
        prochain = (
            f"prochaine alerte : {PALIERS_ECLIPSE[idx + 1][0]}"
            if idx + 1 < len(PALIERS_ECLIPSE) else "prochain : jour de l'éclipse"
        )
        timestamp_text = f"Rappel {palier} ({prochain})"

    # Le fallback doit refléter le statut réel : « aucune position » est faux
    # si la visibilité est indéterminée. Un statut sous seuil est déjà dans
    # `couvertures` et ne doit jamais être remplacé par ce fallback.
    # Les fiches antérieures à P09-B1 n'ont ni statuts locaux ni seuil
    # éditorial : leur absence de couverture ne prouve pas une absence de
    # visibilité. On ne réécrit pas l'historique, on refuse d'en déduire
    # une affirmation.
    fiche_heritee = "seuil_editorial_obscuration" not in fiche
    if fiche["couvertures"]:
        visible_locations = fiche["couvertures"]
    elif fiche_heritee:
        visible_locations = [("Visibilité locale non documentée (ancienne fiche)", None)]
    elif any(s == STATUT_INDETERMINE for s in (fiche.get("statuts_locaux") or {}).values()):
        visible_locations = [("Visibilité locale indéterminée", None)]
    else:
        visible_locations = [("Pas de contact observable calculé pour nos deux positions", None)]

    obscuration = None
    if fiche.get("nature") == "solaire" and fiche.get("obscuration_max_pct") is not None:
        pourcentage = f"{fiche['obscuration_max_pct']:.1f}".rstrip("0").rstrip(".")
        obscuration = (
            f"{pourcentage.replace('.', ',')} % de la surface solaire "
            "(seuil éditorial : 0,5 %)"
        )

    builder = eclipse_embed(
        eclipse_type=fiche["type_eclipse"],
        date=date_label,
        visible_locations=visible_locations,
        times_by_location=times_by_location,
        global_regions=", ".join(fiche["zones"][:6]) or "Aucune zone témoin au maximum",
        duration=None,
        obscuration=obscuration,
        securite=(
            "Ne jamais observer le Soleil sans filtre certifié, sauf pendant "
            "la totalité d'une éclipse totale."
            if fiche.get("nature") == "solaire" else None
        ),
        subcategory=fiche["sous_categorie"],
        signal_level="📶📶📶",  # calcul astro déterministe (specs 4.6)
        ref_id=ref_id,
        timestamp_text=timestamp_text,
        # Retour utilisateur 01/10 : T-15min = dernier palier → 🚨 IMMINENT.
        imminent=(palier == "T-15min"),
        attention=(1 if palier == "1j" else 0),
    )
    return builder.to_dict()


def _ref_eclipse(fiche: dict) -> str | None:
    from sentinelle.core.ref_generator import ref_evenement

    pic = datetime.fromisoformat(fiche["pic_utc"])
    # Clé primaire (retour 07/10) : ECL-jour-HHMM-SOL/LUN — l'instant du
    # pic rend la réf unique même si deux éclipses partageaient un jour.
    disc = "SOL" if fiche["nature"] == "solaire" else "LUN"
    return ref_evenement("eclipses", pic, disc)


def _paliers_depuis(pic_utc: datetime) -> list[tuple[str, str]]:
    now = datetime.now(timezone.utc)
    return [
        (nom, (pic_utc - delta).isoformat())
        for nom, delta in PALIERS_ECLIPSE
        if pic_utc - delta > now
    ]


def run_eclipses(dry_run: bool = False) -> int:
    """Cycle complet : détection → fiches → création silencieuse + paliers."""
    actions = 0
    eclipses = detecter_eclipses()

    for eclipse in eclipses:
        pic = eclipse["pic_utc"]
        external_id = f"{eclipse['nature']}-{pic.strftime('%Y%m%d')}"
        if db.get_event_par_source("calcul", external_id):
            continue

        fiche = construire_fiche(eclipse)
        if dry_run:
            # 5.2.1 : rien envoyé, RIEN CRÉÉ en BDD non plus
            logger.info(
                "[DRY-RUN] Éclipse %s — %s — zones : %s",
                fiche["type_eclipse"], fiche["pic_utc"][:16], fiche["zones"],
            )
            actions += 1
            continue

        fiche["ref_id"] = _ref_eclipse(fiche)
        event_id = db.creer_event(
            categorie="eclipses",
            titre=f"{fiche['type_eclipse']} — {pic.strftime('%d/%m/%Y')}",
            sous_categorie=fiche["sous_categorie"],
            description=json.dumps(fiche["couvertures"]),
            date_evenement=fiche["pic_utc"],
            statut="a_venir",
            donnees_brutes=fiche,
            source="calcul",
            external_id=external_id,
        )

        paliers = _paliers_depuis(pic)
        if paliers:
            db.creer_paliers_multiples(event_id, paliers)
        logger.info(
            "Éclipse enregistrée : %s (%d palier(s)) — %s",
            fiche["type_eclipse"], len(paliers), fiche["pic_utc"],
        )
        # Mouvement discret (demande 29/09) : trace dans #logs, regroupée
        from sentinelle.core.journal_silencieux import noter_mouvement_discret

        valeurs = [c[1] for c in fiche["couvertures"] if c[1] is not None]
        if valeurs:
            cov = max(valeurs)
            noter_mouvement_discret(
                "eclipses",
                f"Éclipse {fiche['type_eclipse']} du {pic.strftime('%d/%m/%Y')} enregistrée "
                f"— couverture {cov}% chez nous — {len(paliers)} rappel(s) programmé(s)",
                "eclipses",
            )
        elif fiche["couvertures"]:
            noter_mouvement_discret(
                "eclipses",
                f"Éclipse {fiche['type_eclipse']} du {pic.strftime('%d/%m/%Y')} enregistrée "
                f"— visible chez nous — {len(paliers)} rappel(s) programmé(s)",
                "eclipses",
            )
        elif any(s == STATUT_INDETERMINE for s in (fiche.get("statuts_locaux") or {}).values()):
            noter_mouvement_discret(
                "eclipses",
                f"Éclipse {fiche['type_eclipse']} du {pic.strftime('%d/%m/%Y')} enregistrée "
                f"— visibilité locale indéterminée — {len(paliers)} rappel(s) programmé(s)",
                "eclipses",
            )
        else:
            noter_mouvement_discret(
                "eclipses",
                f"Éclipse {fiche['type_eclipse']} du {pic.strftime('%d/%m/%Y')} enregistrée "
                f"— non visible de nos positions — {len(paliers)} rappel(s) programmé(s)",
                "eclipses",
            )

    # Alertes dont l'échéance est atteinte (paliers J-365 → T-15min)
    now = datetime.now(timezone.utc)
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "eclipses":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue

        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            import json as _json

            fiche = _json.loads(fiche)
        payload = construire_embed(fiche, palier=palier_row["palier"],
                                   ref_id=fiche.get("ref_id"))

        if dry_run:
            logger.info("[DRY-RUN] Palier %s pour %s", palier_row["palier"], event["titre"])
            actions += 1
            continue

        import asyncio

        message_id = asyncio.run(
            discord_sender.send_embed(
                "eclipses",
                payload,
                subcategory=None,
                # Palier = publication distincte ; le texte, lui, peut être
                # corrigé sans rouvrir un rejeu incertain.
                identite_rejeu=f"eclipses:{event['id']}:{palier_row['palier']}",
            )
        )
        if message_id:
            db.enregistrer_message_discord(event["id"], palier_row["palier"],
                                           message_id, "eclipses")
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info("Alerte %s envoyée : %s", palier_row["palier"], event["titre"])

    # Journal silencieux : le lot de créations discrètes part en UN message
    from sentinelle.core.journal_silencieux import flush

    flush("eclipses", dry_run=dry_run)

    # Réveils à l'échéance exacte des paliers (fix 01/10) : le cron */3
    # faisait partir un « T-15min » jusqu'à 3 h APRÈS le maximum — one-shot
    # à l'échéance exacte (le poll reste en filet de sécurité).
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("eclipses", "eclipses")

    return actions
