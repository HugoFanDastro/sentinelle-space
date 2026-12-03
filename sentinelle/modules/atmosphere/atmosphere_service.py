"""
☄️ SENTINELLE SPATIALE — Module ATMOSPHÈRE (demande 08/10)

« Si un astéroïde venait à se désintégrer dans l'atmosphère après calcul
de son orbite, la NASA le dit ? » — OUI, aux DEUX moments, par des API
publiques JSON (sans clé) du JPL SSD/CNEOS :

    1. AVANT — Scout (scout.api) : le système de défense planétaire
     recalcule en continu l'orbite des NOUVELLES détections (NEOCP).
     Un objet peut arriver dans < 96 h, et une fraction de ses orbites
     échantillonnées porte le flag `impFlag` (trajectoire simulée qui
     passe sous le rayon terrestre). Ce n'est PAS une probabilité
     calibrée ni une prévision d'impact confirmée.
     → CANDIDAT « SOUS SURVEILLANCE — DONNÉES ORBITALES PRÉLIMINAIRES »
       (orange, prudent).

  2. APRÈS — Fireball (fireball.api) : les capteurs du gouvernement US
     mesurent l'énergie de chaque entrée significative (kilotonnes TNT).
     → ALERTE « BOLIDE DÉTECTÉ » (l'énergie en « Hiroshima »).

Deux flux INDEPENDANTS, anti-doublons séparés dans source_state.

Cadence : la politique JPL (« request reasonably necessary », pas de
plafond chiffré) autorise des polls courts. Scout est recalculé par
CNEOS toutes les ~5 min, l'horodatage `lastRun` par objet permet un
cache dirigé ; Fireball est alimenté par capteurs (rafraîchissement
~1 h). Les deux pollers sont économes : 1 requête/cycle chacun, plus
un appel d'orbites par candidat rare.

Zéro clé API, tout échec réseau est NON BLOQUANT (retry au prochain
cycle, noté par le superviseur via le wrapper `executer_module`).
"""

import logging
import math
import re
from datetime import datetime, timedelta, timezone

import requests

logger = logging.getLogger(__name__)

SCOUT_URL = "https://ssd-api.jpl.nasa.gov/scout.api"
FIREBALL_URL = "https://ssd-api.jpl.nasa.gov/fireball.api"

_UA = "SentinelleSpatiale/1.0 (bot Discord astro; defense planetaire, contact via Discord)"

# ── Scout : qu'est-ce qui mérite un « fou furieux » ? ────────────
# `caDist` (LD) : distance la plus proche du centre de la Terre sur
# l'orbite NOMINALE. Un impacteur potentiel a caDist ≤ rayon Terre
# (≈ 0.0166 LD) ; on alerte dès que l'orbite médiane passe SOUS 1 rayon
# terrestre + marge atmosphérique — le seuil « l'objet nous tombe dessus ».
SCOUT_CADIST_MAX_LD = 0.0170
# Fraction minimale de solutions impactrices dans l'échantillon Scout.
# 1/1000 = 0,1 % : ce n'est PAS une probabilité calibrée, seulement une
# fraction de trajectoires simulées. Seuil conservé par P09-A : la
# contre-expertise n'a pas encore tranché la politique d'alerte.
SCOUT_FRACTION_MIN = 0.001
SCOUT_PROBA_MIN = SCOUT_FRACTION_MIN  # ancien nom conservé pour compatibilité

# Échelle qualitative officielle Scout (1 à 5). Ce n'est pas une probabilité.
RATINGS_SCOUT = {
    1: "Négligeable",
    2: "Faible",
    3: "Modeste",
    4: "Modérée",
    5: "Élevée",
}

ETA_MIN_H = 0        # fenêtre d'arrivée : entre maintenant…
ETA_MAX_H = 96       # …et dans 4 jours (au-delà : Sentry s'en charge à long terme)

# ── Fireball : seuil d'importance ────────────────────────────────
# L'API publie TOUT (jusqu'aux météores de ~0.1 kt). On crie sur les
# bolides ≥ 0,1 kt (≈ 4 tonnes de TNT) : assez brillants pour être
# mesurés par les capteurs, sans attendre l'événement « Hiroshima »
# qui n'arrive qu'une fois par an. Tchelyabinsk = 440 kt, Hiroshima ≈ 15 kt.
# ⚠️ Le seuil porte sur `impact-e` (kt), PAS sur `energy` (énergie
# rayonnée en 10¹⁰ J) : les deux champs diffèrent d'un facteur ~30.
FIREBALL_ENERGY_MIN_KT = 0.1
KT_PAR_HIROSHIMA = 15.0

#: CNEOS le dit explicitement : « data are not provided in real-time and
#: not all fireballs are reported ». Une fenêtre de 48 h ratait donc les
#: publications tardives (retour 22/11 : le dernier bolide publié datait
#: du 04/10, soit 49 jours). On scrute 90 jours ; les événements de plus
#: de 48 h partent en UN digest, pas un message par bolide.
FENETRE_FIREBALL_H = 90 * 24
FENETRE_FIREBALL_LIVE_H = 48

_RE_DATE_FIREBALL = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$")

# JD Unix epoch (1970-01-01 = JD 2440587.5) — pour tca (impact prédit)
_JD_UNIX = 2440587.5


def jd_vers_datetime(jd: float) -> datetime:
    """Jour julien → datetime UTC aware (pour `tca` des orbites Scout)."""
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=jd - _JD_UNIX)


# ════════════════════════════════════════════════════════════════
# Requêtes HTTP (non bloquantes)
# ════════════════════════════════════════════════════════════════

def fetch_scout(timeout: int = 30) -> list[dict]:
    """Liste des objets suivis par Scout (mode S, sans paramètre)."""
    r = requests.get(SCOUT_URL, timeout=timeout, headers={"User-Agent": _UA})
    r.raise_for_status()
    p = r.json()
    if p.get("signature", {}).get("source") != "NASA/JPL Scout API":
        raise ValueError(f"Source Scout inattendue : {p.get('signature')}")
    return p.get("data") or []


SCOUT_ORBIT_REQUIS = frozenset({"impFlag", "tca", "dca"})


def fetch_orbits(tdes: str, timeout: int = 30) -> list[dict]:
    """Échantillon d'orbites Scout, indexé par les noms de `fields`.

    L'API expose un tableau `fields` et des lignes positionnelles. On ne
    suppose jamais l'ordre : chaque ligne est convertie en dictionnaire
    nommé. Si `fields` est absent, dupliqué, ou s'il manque `impFlag`,
    `tca` ou `dca`, on refuse l'échantillon (aucune fraction calculée) au
    lieu de lire un mauvais index. Une ligne de longueur incohérente
    invalide aussi tout l'échantillon : mieux vaut ne rien publier que
    produire un numérateur/dénominateur faux après un changement d'API.
    """
    r = requests.get(
        SCOUT_URL,
        params={"tdes": tdes, "orbits": "1", "n-orbits": "1000"},
        timeout=timeout,
        headers={"User-Agent": _UA},
    )
    r.raise_for_status()
    p = r.json()
    orbs = p.get("orbits")
    if not isinstance(orbs, dict):
        return []
    fields = orbs.get("fields")
    data = orbs.get("data")
    if (
        not isinstance(fields, list) or not fields
        or len(set(fields)) != len(fields)
    ):
        logger.warning(
            "Scout %s : champ `fields` d'orbites absent, vide ou dupliqué — "
            "échantillon refusé", tdes,
        )
        return []
    champs = [str(champ) for champ in fields]
    manquants = SCOUT_ORBIT_REQUIS - set(champs)
    if manquants:
        logger.warning(
            "Scout %s : champs d'orbites requis absents (%s) — échantillon refusé",
            tdes, ", ".join(sorted(manquants)),
        )
        return []
    if not isinstance(data, list):
        logger.warning("Scout %s : données d'orbites non listées — refus", tdes)
        return []
    lignes: list[dict] = []
    for row in data:
        if not isinstance(row, (list, tuple)) or len(row) != len(champs):
            logger.warning(
                "Scout %s : ligne d'orbite incohérente avec `fields` — "
                "échantillon refusé", tdes,
            )
            return []
        lignes.append(dict(zip(champs, row)))
    return lignes


def fetch_fireballs(hours: int = FENETRE_FIREBALL_H, timeout: int = 30) -> list[dict]:
    """Bolides mesurés de la fenêtre, triés du plus récent au plus ancien."""
    date_min = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d")
    r = requests.get(
        FIREBALL_URL,
        params={"date-min": date_min, "sort": "date"},
        timeout=timeout,
        headers={"User-Agent": _UA},
    )
    r.raise_for_status()
    p = r.json()
    if p.get("signature", {}).get("source") != "NASA/JPL Fireball Data API":
        raise ValueError(f"Source Fireball inattendue : {p.get('signature')}")
    fields = p.get("fields") or []
    out = []
    for row in p.get("data") or []:
        out.append(dict(zip(fields, row)))
    return out


# ════════════════════════════════════════════════════════════════
# Normalisation
# ════════════════════════════════════════════════════════════════

def _nombre_fini(valeur, minimum=None, maximum=None) -> float | None:
    """Convertit une valeur API en float fini, ou None si ambiguë.

    Aucune valeur inventée : NaN, infini, texte non numérique, valeur
    hors domaine et None sont tous traités comme « non disponible ».
    """
    if isinstance(valeur, bool):
        return None
    try:
        nombre = float(valeur)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(nombre):
        return None
    if minimum is not None and nombre < minimum:
        return None
    if maximum is not None and nombre > maximum:
        return None
    return nombre


def _flag_impactor(valeur) -> int | None:
    """Lit `impFlag` (0/1) sans confondre une valeur invalide avec 0."""
    if isinstance(valeur, bool):
        return int(valeur)
    if isinstance(valeur, (int, float)):
        nombre = _nombre_fini(valeur)
        if nombre == 0.0:
            return 0
        if nombre == 1.0:
            return 1
        return None
    if isinstance(valeur, str):
        texte = valeur.strip()
        if texte in {"0", "0.0"}:
            return 0
        if texte in {"1", "1.0"}:
            return 1
    return None


def _rating_scout(valeur) -> str | None:
    """Échelle qualitative Scout 1–5, jamais convertie en probabilité."""
    nombre = _nombre_fini(valeur, minimum=1, maximum=5)
    if nombre is None or not nombre.is_integer():
        return None
    return RATINGS_SCOUT.get(int(nombre))


def _entier_positif(valeur) -> int | None:
    nombre = _nombre_fini(valeur, minimum=1)
    if nombre is None or not nombre.is_integer():
        return None
    return int(nombre)


def _valeur_orbite(orbite, index: int, nom: str):
    """Lit une orbite par NOM (production) ou par index (fixtures legacy)."""
    if isinstance(orbite, dict):
        return orbite.get(nom)
    if isinstance(orbite, (list, tuple)) and len(orbite) > index:
        return orbite[index]
    return None


def normaliser_scout(obj: dict, orbits: list) -> dict | None:
    """Scout record → fiche de candidat, ou None si pas candidat.

    Candidat si : caDist ≤ seuil (orbite nominale dans la Terre+marge)
    ET fraction de solutions impactrices ≥ seuil ET arrivée dans la
    fenêtre ETA.

    La fraction `nb_impacteurs / total_orbites` est calculée sur les
    orbites échantillonnées (`impFlag`) ; ce n'est PAS une probabilité
    calibrée et Scout ne fournit pas de probabilité officielle dans son
    résumé. Toute ligne mal formée ou tout `impFlag` ambigu fait rejeter
    le candidat entier : on ne publie jamais une fraction partielle.
    """
    if not isinstance(obj, dict):
        return None
    ca = _nombre_fini(obj.get("caDist"), minimum=0.0)
    tdes = str(obj.get("objectName") or "").strip()
    if not tdes or ca is None or ca > SCOUT_CADIST_MAX_LD:
        return None

    total = 0
    impacteurs = []
    for orbite in orbits or []:
        # Une ligne mal formée ou un `impFlag` ambigu rendrait la fraction
        # incertaine : on ne publie pas de candidat plutôt que d'inventer
        # un dénominateur ou de compter une orbite inconnue comme sûre.
        if isinstance(orbite, dict):
            if not SCOUT_ORBIT_REQUIS.issubset(orbite):
                return None
        elif not isinstance(orbite, (list, tuple)) or len(orbite) < 15:
            return None
        flag = _flag_impactor(_valeur_orbite(orbite, 14, "impFlag"))
        if flag is None:
            return None
        total += 1
        if flag == 1:
            impacteurs.append(orbite)
    if total == 0:
        return None

    fraction = len(impacteurs) / total
    if fraction < SCOUT_FRACTION_MIN:
        return None

    # Fenêtre d'arrivée : toutes les orbites impactrices doivent fournir
    # une tca réellement exploitable. La PIRE tca (impact le plus tardif)
    # borne le compte à rebours ; une tca absente/invalide rend la fenêtre
    # ambiguë, donc le candidat n'est pas publié.
    tcas = []
    for impacteur in impacteurs:
        jd = _parse_jd(_valeur_orbite(impacteur, 10, "tca"))
        if not math.isfinite(jd) or jd <= 0 or jd >= 1e7:
            return None
        try:
            tcas.append(jd_vers_datetime(jd))
        except (TypeError, ValueError, OverflowError):
            return None
    if not tcas:
        return None
    t_min, t_max = min(tcas), max(tcas)
    now = datetime.now(timezone.utc)
    if t_max < now or t_min > now + timedelta(hours=ETA_MAX_H):
        return None

    # Compte à rebours : « dans X h » jusqu'au début de la fenêtre
    eta_h = max(0.0, (t_min - now).total_seconds() / 3600.0)
    if eta_h < ETA_MIN_H - 1e-9 and t_max < now:
        return None  # fenêtre entièrement déjà passée : trop tard

    lat, lon_txt = _lieu_entree_impacteurs(impacteurs)
    h = _nombre_fini(obj.get("H"), minimum=-10.0, maximum=60.0)
    return {
        "tdes": tdes,
        "fraction_solutions": fraction,
        "nb_impacteurs": len(impacteurs),
        "total_orbites": total,
        "H": h,
        "taille": taille_depuis_h(h) if h is not None else "Inconnue",
        "v_inf": _nombre_fini(obj.get("vInf"), minimum=0.0),
        "eta_h": eta_h,
        "fenetre_debut": t_min.isoformat(),
        "fenetre_fin": t_max.isoformat(),
        "lat": lat,
        "lon_txt": lon_txt,
        "last_run": str(obj.get("lastRun") or "").strip() or None,
        "rating": _rating_scout(obj.get("rating")),
        "n_obs": _entier_positif(obj.get("nObs")),
        "arc_h": _nombre_fini(obj.get("arc"), minimum=0.0),
        "unc": _nombre_fini(obj.get("unc"), minimum=0.0),
        "unc_p1": _nombre_fini(obj.get("uncP1"), minimum=0.0),
        "ca_dist_ld": ca,
        "moid_au": _nombre_fini(obj.get("moid"), minimum=0.0),
        "pha_score": _nombre_fini(obj.get("phaScore"), minimum=0.0, maximum=100.0),
        "neo_score": _nombre_fini(obj.get("neoScore"), minimum=0.0, maximum=100.0),
    }


def _parse_jd(v) -> float:
    """Parse un JD ; le marqueur « pas d'impact calculé » de Scout est
    1.000000000E+99 → 9e9 (filtré ensuite)."""
    if isinstance(v, str) and "E+99" in v.upper():
        return 9e9
    try:
        return float(v)
    except (TypeError, ValueError):
        return 9e9


def _lieu_entree_impacteurs(impacteurs: list[list]) -> tuple[float | None, str | None]:
    """Lieu d'entrée : dca (distance au centre à l'approche la plus
    proche, en rayons terrestres) médian des orbites impactrices —
    l'altitude d'entrée (~100 km ≈ 1.016 R⊕) est déduite de dca ; la
    position géographique exacte demande une propagation qu'on ne fait
    pas ici : on donne la REGION que la marge d'orbites couvre via les
    tca ( légende honnête « à confirmer par CNEOS »).
    """
    dcas = sorted(
        _parse_num(_valeur_orbite(o, 9, "dca")) for o in impacteurs
        if _parse_num(_valeur_orbite(o, 9, "dca")) < 1000
        # dca en rayons terrestres, « NULL » parse = 9e9
    )
    if not dcas:
        return None, None
    med = dcas[len(dcas) // 2]
    alt_km = max(0.0, (med - 1.0) * 6371.0)
    return alt_km, None


def _parse_num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 9e9


def taille_depuis_h(h: float) -> str:
    """Estimation du diamètre depuis H (même formule que géocroiseurs)."""
    try:
        d_centre = 1329 / math.sqrt(0.14) * (10 ** (-h / 5)) * 1000
        d_min, d_max = d_centre / 1.7, d_centre * 1.7
        if d_max < 5:
            return f"{d_max:.1f}-{(d_max * 1.5):.0f} m"
        if d_max < 1000:
            return f"{d_min:.0f}-{d_max:.0f} m"
        return f"{d_min/1000:.1f}-{d_max/1000:.1f} km"
    except (OverflowError, ValueError):
        return "Inconnue"


def normaliser_fireball(f: dict) -> dict | None:
    """Fireball record → fiche, ou None si pas assez énergétique.

    Le seuil et l'énergie affichée viennent de `impact-e` (kilotonnes),
    jamais de `energy` (énergie rayonnée, en 10¹⁰ J). Bug historique :
    l'ancien code comparait `energy` à un seuil en kt, affichait 42,1 kt
    pour un bolide de 1,1 kt et ratait donc l'échelle réelle.
    """
    try:
        e = float(f.get("impact-e") or 0)
        if e < FIREBALL_ENERGY_MIN_KT:
            return None
        m = _RE_DATE_FIREBALL.match(str(f.get("date") or ""))
        if not m:
            return None
        d = datetime(*map(int, m.groups()), tzinfo=timezone.utc)
        lat = float(f["lat"]) * (-1 if f.get("lat-dir") == "S" else 1)
        lon = float(f["lon"]) * (-1 if f.get("lon-dir") == "W" else 1)
        return {
            "date_utc": d.isoformat(),
            "energie_kt": e,
            "hiroshimas": e / KT_PAR_HIROSHIMA,
            "lat": lat,
            "lon": lon,
            "altitude_km": float(f["alt"]) if f.get("alt") else None,
            "vitesse_kms": float(f["vel"]) if f.get("vel") else None,
            "impact_e": e,
        }
    except (TypeError, ValueError, KeyError):
        return None


def _formater_coordonnees(lat: float, lon: float) -> str:
    la = f"{abs(lat):.1f}° {'N' if lat >= 0 else 'S'}"
    lo = f"{abs(lon):.1f}° {'E' if lon >= 0 else 'W'}"
    return f"{la}, {lo}"


def eta_txt(eta_h: float) -> str:
    if eta_h < 1:
        return f"T-{int(eta_h * 60)} min"
    if eta_h < 48:
        h = int(eta_h)
        m = int((eta_h - h) * 60)
        return f"T-{h} h {m:02d}" if m else f"T-{h} h"
    return f"T-{eta_h / 24:.1f} jours".replace(".", ",")
