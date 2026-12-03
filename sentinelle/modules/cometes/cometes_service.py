"""
☄️ SENTINELLE SPATIALE — Module COMÈTES (3.4)

Source : catalogue JPL SBDB (sbdb_query.api, sans clé) — pour CHAQUE
comète connue : éléments orbitaux (e, q, tp, om, w, i) + magnitude
absolue M1 et pente K1 (fit officiel AUTOCMOD).

Le reste est CALCULÉ (specs : modules de calcul) :
  - Propagation képlérienne maison (solveur Newton, cas elliptique ET
    hyperbolique — indispensable pour les comètes interstellaires comme
    3I/ATLAS, e ≈ 6)
  - Magnitude prédite : m = M1 + 5·log10(Δ) + K1·log10(r)
    (Δ = distance géocentrique, r = héliocentrique ; Terre via DE421)
  - Hauteur dans le ciel depuis les deux sites configurés, ce soir

Filtres specs 4.7 : alerte si m < 15, mise en avant ŒIL NU si m < 6.
Priorité publique (20/11) : les comètes ≤ 9,0 (belles aux jumelles) et les
trois plus brillantes du cycle portent `priorite_publique` et sont relayées
même si le seuil public général (6,5) les refuserait.
Anti-doublon par comète + seuil franchi (une comète qui devient visible
à l'œil nu reçoit une alerte dédiée). Signal : 📶📶 (magnitude prédite,
jamais certaine pour une comète — le coma varie).
"""

import logging
import math
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import comet_embed
from sentinelle.core.mise_a_jour import notifier_mise_a_jour
from sentinelle.core.config import config
from sentinelle.core.sites import cle_principale, cle_secondaire, nom_lieu
from sentinelle.core.skyfield_engine import (
    _get_ephemerides,
    _get_ts,
    formater_date_heure_paris,
    formater_heure_paris,
    get_lieu,
)
from sentinelle.utils.time_utils import PARIS_TZ

logger = logging.getLogger(__name__)

SBDB_QUERY_URL = "https://ssd-api.jpl.nasa.gov/sbdb_query.api"
# Éléments + paramètres de magnitude. epoch/ma (anomalie moyenne À
# L'ÉPOQUE de la solution) permettent de propager depuis un point
# récent et fiable plutôt que depuis tp (souvent ancien).
FIELDS = (
    "full_name,epoch,ma,e,q,tp,om,w,i,per,M1,K1,M2,K2,PC,last_obs"
)

# Fiabilité : une comète n'est jamais purement képlérienne (forces non
# gravitationnelles, coma variable). LA règle fiable : la fraîcheur de
# l'arc d'observation (last_obs). Un last_obs récent = la solution SBDB
# colle aux observations actuelles, même si l'époque de référence des
# éléments (tp) est ancienne. Un last_obs vieux/absent = comète perdue
# (ex : 5D/Brorsen, 1857 ; 25D/Neujmin 2, 1927) → position = fiction.
ORBIT_FRAICHE_MAX_JOURS = 1095  # arc d'observation pas plus vieux que 3 ans

# Seuils specs 4.7
MAG_OBSERVABLE = 15.0   # alerte "comète observable" (téléscope)
MAG_OEIL_NU = 6.0       # alerte dédiée "œil nu"
ALT_MIN_AFFICHAGE = 0.0  # au-dessus de l'horizon seulement
# Priorité publique : une comète visible aux jumelles ne doit pas rester
# dans le privé parce que le seuil public général est plus strict. Le
# miroir public honore ce drapeau, sans élargir les autres seuils.
MAG_COMETE_PRIORITAIRE = 9.0

# ── Visibilité locale (P09-B2) ───────────────────────────────────
# Ces valeurs sont des CRITÈRES ÉDITORIAUX d'aide à l'observation, pas des
# limites physiques universelles. Une comète peut rester observable hors
# critères selon son éclat, l'instrument et le site.
SOLEIL_CREPUSCULE_DEG = -12.0
SOLEIL_NUIT_DEG = -18.0
COMETE_HAUTEUR_FAVORABLE_DEG = 20.0
COMETE_HAUTEUR_MARGINALE_DEG = 10.0
VISIBILITE_HORIZON_H = 24
VISIBILITE_PAS_MIN = 10
#: Plafond de calculs détaillés par cycle. Le catalogue SBDB est bien plus
#: large que les comètes réellement sous le seuil m < 15 ; on n'ouvre jamais
#: une boucle d'échantillonnage non bornée sur la VM ARM64. Charge maximale
#: mesurée localement en P09-B2 : ~9,95 s pour 4 comètes, réseau compris ;
#: 40 est le plafond de sécurité, à mesurer sur ARM64 au déploiement groupé.
MAX_COMETES_VISIBILITE = 40
#: Hypothèse de repli lorsque K1 manque : le catalogue SBDB peut fournir
#: M1 sans pente ajustée. 4,5 est une pente totale usuelle (n ≈ 1,8 dans
#: 2,5·n), PAS une valeur JPL pour cette comète. Elle est signalée comme
#: hypothèse dans la fiche et ne devient jamais une mesure.
K1_REPLI = 4.5


def est_prioritaire_publique(magnitude: float) -> bool:
    """Comète assez lumineuse pour intéresser le public (cible aux jumelles)."""
    return magnitude <= MAG_COMETE_PRIORITAIRE


K_GAUSS = 0.01720209895  # constante gravitationnelle de Gauss, UA^1.5/jour
OBLIQUITE_DEG = 23.4367  # J2000, suffit pour l'affichage


# ══════════════════════════════════════════════════════════════════
# Mécanique céleste — solveur de Kepler (elliptique + hyperbolique)
# ══════════════════════════════════════════════════════════════════

def solve_kepler_elliptique(M: float, e: float) -> float:
    """Résout E − e·sin(E) = M par Newton (M en radians)."""
    E = M if e < 0.8 else math.pi
    for _ in range(60):
        f = E - e * math.sin(E) - M
        fp = 1.0 - e * math.cos(E)
        dE = f / fp
        E -= dE
        if abs(dE) < 1e-12:
            break
    return E


def solve_kepler_hyperbolique(M: float, e: float) -> float:
    """Résout e·sinh(N) − N = M (anomalie hyperbolique)."""
    N = math.asinh(M / e) if M != 0 else 0.0
    for _ in range(80):
        f = e * math.sinh(N) - N - M
        fp = e * math.cosh(N) - 1.0
        dN = f / fp
        N -= dN
        if abs(dN) < 1e-12:
            break
    return N


def position_comete(elem: dict, t_jd: float) -> tuple[float, float, float] | None:
    """Position héliocentrique ÉCLIPTIQUE (UA) d'une comète à t_jd (JJ).

    elem : e, q (UA), tp (JJ), om/w/i (deg). Retourne (x, y, z) ou None
    si les données sont incomplètes.
    """
    e, q, tp = elem["e"], elem["q"], elem["tp"]
    if e is None or q is None or tp is None:
        return None
    if abs(e - 1.0) < 1e-9:
        # e = 1 exact : Kepler E/N divergent → considéré parabolique = trop
        # incertain pour une magnitude fiable (données d'arc très courtes)
        return None

    dt_jours = t_jd - tp
    if abs(dt_jours) > 365_250:  # tp aberrant (comète à période infinie)
        return None

    # Anomalie moyenne — ancrée sur l'ÉPOQUE de la solution quand elle
    # existe (récente quand l'orbite vient d'être ajustée), sinon sur tp.
    epoch, ma = elem.get("epoch"), elem.get("ma")
    if e < 1.0:
        a = q / (1.0 - e)
        n = K_GAUSS / a**1.5  # rad/jour
        if epoch is not None and ma is not None:
            M = math.radians(ma) + n * (t_jd - epoch)
            M %= 2 * math.pi
        else:
            M = n * dt_jours % (2 * math.pi)
        E = solve_kepler_elliptique(M, e)
        r = a * (1.0 - e * math.cos(E))
        nu = math.atan2(math.sqrt(1 - e * e) * math.sin(E), math.cos(E) - e)
    else:
        a_h = q / (e - 1.0)  # positif (demi-axe "négatif" en valeur)
        n = K_GAUSS / a_h**1.5
        M_h = n * dt_jours if (epoch is None or ma is None) \
            else math.radians(ma) + n * (t_jd - epoch)
        N = solve_kepler_hyperbolique(M_h, e)
        r = a_h * (e * math.cosh(N) - 1.0)
        nu = math.atan2(math.sqrt(e * e - 1.0) * math.sinh(N), e - math.cosh(N))

    # Coordonnées périfocales → rotation vers l'écliptique (om, i, w)
    x_pf, y_pf = r * math.cos(nu), r * math.sin(nu)
    om, i, w = math.radians(elem["om"] or 0.0), math.radians(elem["i"] or 0.0), math.radians(elem["w"] or 0.0)

    cos_om, sin_om = math.cos(om), math.sin(om)
    cos_i, sin_i = math.cos(i), math.sin(i)
    cos_w, sin_w = math.cos(w), math.sin(w)

    # R = Rz(om) · Rx(i) · Rz(w)
    x = (cos_om * cos_w - sin_om * sin_w * cos_i) * x_pf \
        + (-cos_om * sin_w - sin_om * cos_w * cos_i) * y_pf
    y = (sin_om * cos_w + cos_om * sin_w * cos_i) * x_pf \
        + (-sin_om * sin_w + cos_om * cos_w * cos_i) * y_pf
    z = (sin_w * sin_i) * x_pf + (cos_w * sin_i) * y_pf
    return (x, y, z)


def magnitude_predite(r: float, delta: float, M1: float, K1: float) -> float:
    """m = M1 + 5·log10(Δ) + K1·log10(r) — formule cométaire standard."""
    return M1 + 5.0 * math.log10(delta) + K1 * math.log10(max(r, 1e-6))


# ══════════════════════════════════════════════════════════════════
# Catalogue SBDB + fiche par comète
# ══════════════════════════════════════════════════════════════════

def fetch_catalogue() -> list[dict]:
    """Toutes les comètes avec éléments + paramètres de magnitude."""
    r = requests.get(
        SBDB_QUERY_URL,
        params={"fields": FIELDS, "sb-kind": "c", "limit": 5000},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    champs = data["fields"]
    idx = {nom: i for i, nom in enumerate(champs)}
    resultats = []
    for ligne in data["data"]:
        def val(nom):
            if nom not in idx:
                return None
            v = ligne[idx[nom]]
            return float(v) if v not in (None, "") else None

        last_obs_brut = (ligne[idx["last_obs"]] or "").strip()
        try:
            last_obs = datetime.strptime(last_obs_brut, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            last_obs = None

        resultats.append({
            "full_name": (ligne[idx["full_name"]] or "").strip(),
            "epoch": val("epoch"), "ma": val("ma"),
            "e": val("e"), "q": val("q"), "tp": val("tp"),
            "om": val("om"), "w": val("w"), "i": val("i"),
            "per": val("per"), "M1": val("M1"), "K1": val("K1"),
            "M2": val("M2"), "K2": val("K2"), "PC": val("PC"),
            "last_obs": last_obs,
        })
    return resultats


def _terre_ecliptique(t) -> tuple[float, float, float]:
    """Position de la Terre héliocentrique écliptique (UA) via DE421."""
    vec = _get_ephemerides()["earth"].at(t).ecliptic_position()
    # Selon versions Skyfield : Distance unique ou (Distance, Angle, Angle)
    if hasattr(vec, "au"):
        x, y, z = vec.au
    else:
        x, y, z = (c.au for c in vec)
    return (float(x), float(y), float(z))


def _equatorial_geocentrique(
    geo_ecl: tuple[float, float, float],
) -> tuple[float, float]:
    """RA/Dec géocentriques d'un vecteur écliptique, sans bibliothèque externe."""
    eps = math.radians(OBLIQUITE_DEG)
    x, y, z = geo_ecl
    y_eq = y * math.cos(eps) - z * math.sin(eps)
    z_eq = y * math.sin(eps) + z * math.cos(eps)
    r_eq = math.sqrt(x * x + y_eq * y_eq + z_eq * z_eq)
    ra_h = (math.degrees(math.atan2(y_eq, x)) / 15.0) % 24.0
    dec_d = math.degrees(math.asin(z_eq / r_eq))
    return ra_h, dec_d


def _direction_cardinale(azimut_deg: float) -> str:
    """Direction lisible depuis un azimut Skyfield (0° = nord, 90° = est)."""
    directions = (
        "nord", "nord-est", "est", "sud-est",
        "sud", "sud-ouest", "ouest", "nord-ouest",
    )
    return directions[int((azimut_deg % 360) / 45 + 0.5) % 8]


def _conditions_ciel(now_utc: datetime) -> dict:
    """Hauteur du Soleil, par lieu, sur l'horizon local de 24 h.

    Le Soleil est calculé UNE fois par lieu et par instant, puis partagé
    entre toutes les comètes : aucune requête Horizons, uniquement les
    éphémérides DE421 déjà chargées.
    """
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    eph, ts = _get_ephemerides(), _get_ts()
    nombre = int(VISIBILITE_HORIZON_H * 60 / VISIBILITE_PAS_MIN) + 1
    instants = [
        now_utc + timedelta(minutes=VISIBILITE_PAS_MIN * k)
        for k in range(nombre)
    ]
    sorties = {
        "samples": {},
        "resolution_min": VISIBILITE_PAS_MIN,
        "horizon_debut": instants[0],
        "horizon_fin": instants[-1],
    }
    for lieu_key in config.LIEUX:
        echantillons = []
        obs_lieu = eph["earth"] + get_lieu(lieu_key)
        for instant in instants:
            try:
                t = ts.from_datetime(instant)
                obs = obs_lieu.at(t)
                soleil = obs.observe(eph["sun"]).apparent()
                soleil_alt = float(soleil.altaz()[0].degrees)
            except Exception:
                continue
            echantillons.append({
                "dt": instant,
                "t": t,
                "soleil_alt": soleil_alt,
            })
        sorties["samples"][lieu_key] = echantillons
    return sorties


def _classer_condition(
    hauteur_comete: float, hauteur_soleil: float,
) -> str:
    """Critères éditoriaux locaux : favorable, marginal ou aucune.

    - favorable de nuit : comète ≥ 20° et Soleil ≤ −18° ;
    - favorable au crépuscule : comète ≥ 20° et Soleil ≤ −12° ;
    - marginal : comète ≥ 10° avec Soleil ≤ −12°, ou comète ≥ 20°
      avec Soleil entre −12° et −6°.
    Ces seuils ne sont pas des limites physiques de visibilité.
    """
    if hauteur_comete >= COMETE_HAUTEUR_FAVORABLE_DEG:
        if hauteur_soleil <= SOLEIL_NUIT_DEG:
            return "favorable_nuit"
        if hauteur_soleil <= SOLEIL_CREPUSCULE_DEG:
            return "favorable_crepuscule"
        if hauteur_soleil <= -6.0:
            return "marginale"
    if (hauteur_comete >= COMETE_HAUTEUR_MARGINALE_DEG
            and hauteur_soleil <= SOLEIL_CREPUSCULE_DEG):
        return "marginale"
    return "aucune"


def _instant_iso(dt: datetime) -> str:
    """Instant ISO 8601 UTC, contrat de sérialisation des fenêtres.

    BUG-006 (02/12/2026) : `debut`/`fin` étaient des datetime bruts, donc
    `json.dumps` de la fiche levait `TypeError` dans `db.creer_event`.
    On ne masque jamais le type avec un `default=str` global : l'instant
    est converti explicitement en UTC, le seul format durable en BDD.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _instant_depuis_iso(valeur) -> datetime | None:
    """Relit un instant ISO UTC (ou un datetime hérité) en datetime aware.

    Les fiches déjà en BDD peuvent contenir l'ancien type datetime ; la
    relecture reste donc tolérante, mais ne devine jamais un fuseau : une
    valeur naïve est traitée comme UTC, convention de la base.
    """
    if isinstance(valeur, datetime):
        dt = valeur
    elif isinstance(valeur, str) and valeur:
        try:
            dt = datetime.fromisoformat(valeur)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _marquer_limites_horizon(
    fenetres: list[dict], echantillons: list[dict],
) -> None:
    """Marque les fenêtres tronquées par le début/la fin de l'horizon.

    Une fenêtre qui touche le dernier échantillon n'est pas close par les
    conditions : sa fin affichée est seulement la fin de l'échantillon de
    24 h. Le texte doit le dire, sinon elle ressemble à une fin physique.
    """
    if not fenetres or not echantillons:
        return
    horizon_debut = echantillons[0]["dt"]
    horizon_fin = echantillons[-1]["dt"]
    marge = timedelta(minutes=VISIBILITE_PAS_MIN) * 1.5
    for fenetre in fenetres:
        debut = _instant_depuis_iso(fenetre.get("debut"))
        fin = _instant_depuis_iso(fenetre.get("fin"))
        if debut is None or fin is None:
            continue
        fenetre["limite_fin_horizon"] = fin >= horizon_fin - marge
        fenetre["limite_debut_horizon"] = debut <= horizon_debut + marge


def _segmenter_fenetres(
    echantillons: list[dict],
) -> list[dict]:
    """Regroupe les échantillons contigus en fenêtres distinctes.

    Une portion MARGINALE (Soleil entre −6° et −12°, ou comète entre 10°
    et 20°) n'est jamais fusionnée avec une portion favorable : sinon son
    maximum, parfois calculé en plein crépuscule, serait présenté comme le
    meilleur instant d'une fenêtre favorable.
    """
    fenetres = []
    courant = []

    def _categorie(e):
        return (
            "favorable" if e["etat"].startswith("favorable")
            else "marginale"
        )

    def _clore():
        if not courant:
            return
        meilleur = max(courant, key=lambda e: e["comete_alt"])
        if any(e["etat"] == "favorable_nuit" for e in courant):
            niveau = "favorable_nuit"
        elif any(e["etat"] == "favorable_crepuscule" for e in courant):
            niveau = "favorable_crepuscule"
        else:
            niveau = "marginale"
        fenetres.append({
            # Contrat JSON : instants ISO 8601 UTC, jamais des datetime
            # bruts (BUG-006). Les heures/dates Paris restent des champs
            # d'affichage distincts, calculés depuis ces mêmes instants.
            "debut": _instant_iso(courant[0]["dt"]),
            "fin": _instant_iso(courant[-1]["dt"]),
            "debut_heure": formater_heure_paris(courant[0]["dt"]),
            "fin_heure": formater_heure_paris(courant[-1]["dt"]),
            # Les heures seules ne suffisent pas quand la fenêtre traverse
            # minuit ou un changement d'heure : on garde aussi la date
            # locale (Europe/Paris), calculée par zoneinfo.
            "debut_date_heure": formater_date_heure_paris(courant[0]["dt"]),
            "fin_date_heure": formater_date_heure_paris(courant[-1]["dt"]),
            "niveau": niveau,
            "meilleur": {
                "heure": formater_heure_paris(meilleur["dt"]),
                "alt": round(meilleur["comete_alt"], 1),
                "azimut": round(meilleur["azimut"], 1),
                "direction": _direction_cardinale(meilleur["azimut"]),
                "soleil_alt": round(meilleur["soleil_alt"], 1),
                "elongation": round(meilleur["elongation"], 1),
            },
        })

    for e in echantillons:
        if e["etat"] == "aucune":
            _clore()
            courant = []
            continue
        if courant and (
            e["dt"] - courant[-1]["dt"]
            > timedelta(minutes=VISIBILITE_PAS_MIN * 1.5)
            or _categorie(e) != _categorie(courant[-1])
        ):
            _clore()
            courant = []
        courant.append(e)
    _clore()
    return fenetres


def _fenetres_lieu(
    comete: dict, lieu_key: str, conditions: dict,
) -> dict:
    """Fenêtres d'observation d'une comète pour UN lieu."""
    from skyfield.api import Star

    eph, ts = _get_ephemerides(), _get_ts()
    obs_lieu = eph["earth"] + get_lieu(lieu_key)
    echantillons = []
    for base in conditions.get("samples", {}).get(lieu_key, []):
        try:
            t = base["t"]
            pos = position_comete(comete, t.tt)
            if pos is None:
                continue
            terre = _terre_ecliptique(t)
            geo = tuple(p - q for p, q in zip(pos, terre))
            ra_h, dec_d = _equatorial_geocentrique(geo)
            obs = obs_lieu.at(t)
            apparent = obs.observe(
                Star(ra_hours=ra_h, dec_degrees=dec_d)
            ).apparent()
            alt, az, _ = apparent.altaz()
            hauteur = float(alt.degrees)
            azimut = float(az.degrees)
            elongation = float(
                apparent.separation_from(
                    obs.observe(eph["sun"]).apparent()
                ).degrees
            )
        except Exception:
            continue
        etat = _classer_condition(hauteur, base["soleil_alt"])
        echantillons.append({
            "dt": base["dt"],
            "comete_alt": hauteur,
            "azimut": azimut,
            "soleil_alt": base["soleil_alt"],
            "elongation": elongation,
            "etat": etat,
        })
    if not echantillons:
        return {
            "statut": "indetermine",
            "raison": "échantillons topocentriques indisponibles",
            "fenetres": [],
            "meilleur": None,
            "maximum_geometrique": None,
            "hauteurs": None,
        }

    fenetres = _segmenter_fenetres(echantillons)
    _marquer_limites_horizon(fenetres, echantillons)
    favorables = [f for f in fenetres if f["niveau"].startswith("favorable")]
    if favorables:
        statut = "favorable"
    elif fenetres:
        statut = "marginale"
    else:
        statut = "aucune_fenetre"

    # Maximum purement géométrique : il peut tomber en plein jour et ne
    # doit jamais être présenté comme une fenêtre d'observation.
    max_geo = max(echantillons, key=lambda e: e["comete_alt"])
    # Meilleur compromis : plus haute comète avec un Soleil au moins au
    # crépuscule astronomique (−12°). On ne choisit pas un instant diurne.
    candidats = [
        e for e in echantillons if e["soleil_alt"] <= SOLEIL_CREPUSCULE_DEG
    ]
    meilleur = max(candidats, key=lambda e: e["comete_alt"]) if candidats else None
    meilleur_txt = None
    if meilleur:
        meilleur_txt = {
            "heure": formater_heure_paris(meilleur["dt"]),
            "date_heure": formater_date_heure_paris(meilleur["dt"]),
            "alt": round(meilleur["comete_alt"], 1),
            "azimut": round(meilleur["azimut"], 1),
            "direction": _direction_cardinale(meilleur["azimut"]),
            "soleil_alt": round(meilleur["soleil_alt"], 1),
            "elongation": round(meilleur["elongation"], 1),
            "etat": meilleur["etat"],
        }

    hauteur = {
        "alt": round(max_geo["comete_alt"]),
        "heure": formater_heure_paris(max_geo["dt"]),
        "sous_horizon": max_geo["comete_alt"] < ALT_MIN_AFFICHAGE,
        "soleil_alt": round(max_geo["soleil_alt"], 1),
    }
    return {
        "statut": statut,
        "raison": (
            "au moins une fenêtre répond aux critères éditoriaux"
            if statut == "favorable" else
            "conditions marginales seulement" if statut == "marginale" else
            "aucune fenêtre ne répond aux critères éditoriaux, sans "
            "constituer une impossibilité physique d'observation"
        ),
        "fenetres": fenetres,
        "meilleur": meilleur_txt,
        "maximum_geometrique": {
            "heure": formater_heure_paris(max_geo["dt"]),
            "date_heure": formater_date_heure_paris(max_geo["dt"]),
            "alt": round(max_geo["comete_alt"], 1),
            "azimut": round(max_geo["azimut"], 1),
            "direction": _direction_cardinale(max_geo["azimut"]),
            "soleil_alt": round(max_geo["soleil_alt"], 1),
        },
        "hauteurs": hauteur,
        "resolution_min": conditions.get("resolution_min", VISIBILITE_PAS_MIN),
    }


def fenetres_visibilite(
    comete: dict, now_utc: datetime, conditions: dict | None = None,
) -> dict:
    """Fenêtres locales simultanées (comète + Soleil) pour tous les lieux.

    Le calcul ne suppose jamais qu'une culmination diurne est observable.
    Les statuts distinguent favorable, marginal, aucune fenêtre et données
    insuffisantes ; l'absence de fenêtre n'est pas une impossibilité.
    """
    conditions = conditions or _conditions_ciel(now_utc)
    par_lieu = {}
    for lieu_key in config.LIEUX:
        par_lieu[lieu_key] = _fenetres_lieu(comete, lieu_key, conditions)

    statuts = [v["statut"] for v in par_lieu.values()]
    if "favorable" in statuts:
        statut = "favorable"
    elif "marginale" in statuts:
        statut = "marginale"
    elif "indetermine" in statuts:
        statut = "indetermine"
    else:
        statut = "aucune_fenetre"

    classement = {"favorable": 3, "marginale": 2, "aucune_fenetre": 1,
                  "indetermine": 0}
    candidats = [
        (lieu_key, v["meilleur"], v["statut"])
        for lieu_key, v in par_lieu.items() if v.get("meilleur")
    ]
    meilleur = None
    if candidats:
        lieu_key, valeur, _ = max(
            candidats,
            key=lambda item: (
                classement.get(item[2], 0), item[1]["alt"]
            ),
        )
        meilleur = {
            **valeur,
            "lieu": nom_lieu(lieu_key),
        }

    hauteurs = {
        key: v.get("hauteurs") for key, v in par_lieu.items()
    }
    maxima = [
        (key, v["maximum_geometrique"])
        for key, v in par_lieu.items() if v.get("maximum_geometrique")
    ]
    maximum_global = None
    if maxima:
        key, valeur = max(maxima, key=lambda item: item[1]["alt"])
        maximum_global = {
            **valeur,
            "lieu": nom_lieu(key),
        }
    return {
        "statut": statut,
        "maximum_geometrique": maximum_global,
        "lieux": {
            key: {
                "nom": nom_lieu(key),
                **valeur,
            }
            for key, valeur in par_lieu.items()
        },
        "hauteurs": hauteurs,
        "meilleur": meilleur,
        "resolution_min": conditions.get("resolution_min", VISIBILITE_PAS_MIN),
    }


def construire_fiche(
    comete: dict, now_utc: datetime,
    avec_visibilite: bool = True,
    conditions: dict | None = None,
) -> dict | None:
    """Fiche complète d'une comète observable, ou None si hors filtre.

    `avec_visibilite=False` ne calcule que le pré-filtre photométrique :
    le balayage local coûteux est réservé aux comètes retenues, et borné
    par `MAX_COMETES_VISIBILITE`.
    """
    eph, ts = _get_ephemerides(), _get_ts()
    t = ts.from_datetime(now_utc)
    t_jd = t.tt  # JJ (TT ; écart TDB/UT de ~1 min, négligeable ici)

    # Fraîcheur de l'orbite : SBDB fournit la fin de l'arc d'observation.
    # Une solution vieillie (comète perdue, tp ancien) → position non fiable.
    last_obs = comete.get("last_obs")
    if last_obs is None or (now_utc - last_obs).days > ORBIT_FRAICHE_MAX_JOURS:
        return None

    pos = position_comete(comete, t_jd)
    if pos is None or comete["M1"] is None:
        return None

    terre = _terre_ecliptique(t)
    geo = tuple(p - q for p, q in zip(pos, terre))
    r = math.sqrt(sum(c * c for c in pos))
    delta = math.sqrt(sum(c * c for c in geo))

    k1_reel = comete.get("K1")
    k1_effectif = k1_reel if k1_reel is not None else K1_REPLI
    m = magnitude_predite(r, delta, comete["M1"], k1_effectif)
    if k1_reel is None:
        nature_magnitude = (
            "estimation photométrique M1 avec pente K1 de repli 4,5 "
            "(hypothèse, non fournie par JPL), non mesurée"
        )
    else:
        nature_magnitude = (
            "estimation photométrique M1/K1 du catalogue, non mesurée"
        )
    if m >= MAG_OBSERVABLE:
        return None

    priorite_publique = est_prioritaire_publique(m)
    visibilite = None
    hauteurs = None
    if avec_visibilite:
        visibilite = fenetres_visibilite(comete, now_utc, conditions)
        hauteurs = visibilite.get("hauteurs")

    # Périhélie : date lisible + distance (q est déjà le périhélie)
    perihelie_date = None
    if comete["tp"] is not None:
        jd_ref = 2451545.0  # J2000 = 2000-01-01 12h UTC
        base = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
        perihelie_date = base + timedelta(days=comete["tp"] - jd_ref)

    periode_txt = None
    if comete["per"] and 0 < comete["per"] < 1e5:
        annees = comete["per"] / 365.25
        periode_txt = f"{annees:.1f} ans" if annees >= 1 else f"{comete['per']:.0f} jours"
    elif comete["e"] is not None and comete["q"]:
        # SBDB omet `per` pour les comètes à longue période (e ≈ 1) et
        # ouvertes (e ≥ 1) — retour utilisateur 01/10 : le champ 📅
        # disparaissait de l'embed. Kepler : a = q/(1−e), P = 365,25·a^1,5.
        # Pour les quasi-paraboliques le calcul donne des millions
        # d'années : on reste honnête plutôt que d'afficher une fausse
        # précision (seuil = la garde 1e5 jours ≈ 274 ans du cas `per`).
        e = comete["e"]
        if e >= 1:
            periode_txt = "non périodique (trajectoire ouverte)"
        else:
            p_jours = 365.25 * (comete["q"] / (1 - e)) ** 1.5
            if 0 < p_jours < 1e5:
                annees = p_jours / 365.25
                periode_txt = (f"{annees:.1f} ans" if annees >= 1
                               else f"{p_jours:.0f} jours")
            else:
                periode_txt = "très longue (> 274 ans)"

    # Désignation COMPLÈTE : "C/2025 F2 (ATLAS)" et non "ATLAS" — il
    # existe plusieurs comètes ATLAS, seules les lettres désambiguïsent
    nom = comete["full_name"]
    designation = nom
    return {
        "nom": nom,
        "designation": designation,
        "magnitude": round(m, 1),
        "magnitude_nature": nature_magnitude,
        "magnitude_hypotheses": {
            "M1": comete["M1"],
            "K1": k1_effectif,
            "K1_source": (
                "catalogue SBDB" if k1_reel is not None
                else "hypothèse de repli 4,5 (K1 non fourni par JPL)"
            ),
            "K1_est_mesure": k1_reel is not None,
            "modele": "loi photométrique cométaire totale (coma comprise)",
        },
        "magnitude_nucleaire": (
            {
                "M2": comete.get("M2"),
                "K2": comete.get("K2"),
                "PC": comete.get("PC"),
            }
            if comete.get("M2") is not None or comete.get("K2") is not None
            else None
        ),
        "oeil_nu": m < MAG_OEIL_NU,
        "priorite_publique": priorite_publique,
        "distance_terre_ua": round(delta, 2),
        "distance_soleil_ua": round(r, 2),
        "visibilite": visibilite,
        "hauteurs": hauteurs,  # maximum GÉOMÉTRIQUE par lieu, pas une preuve de visibilité
        "perihelie": perihelie_date.strftime("%d/%m/%Y") if perihelie_date else None,
        "q_ua": round(comete["q"], 2) if comete["q"] else None,
        "periode": periode_txt,
        "excentricite": round(comete["e"], 3) if comete["e"] else None,
    }


def cometes_observables(now_utc: datetime | None = None) -> list[dict]:
    """Catalogue → fiches des comètes actuellement m < 15, triées par mag."""
    now_utc = now_utc or datetime.now(timezone.utc)
    try:
        catalogue = fetch_catalogue()
    except requests.RequestException as exc:
        logger.error("SBDB injoignable : %s", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("cometes", "echec")  # échec API visible
        return []

    # Pré-filtre photométrique d'abord, sans aucun balayage local : le
    # catalogue SBDB complet ne doit pas déclencher 40 calculs de 24 h.
    candidates = []
    for comete in catalogue:
        if comete["M1"] is None:
            continue
        fiche = construire_fiche(comete, now_utc, avec_visibilite=False)
        if fiche:
            candidates.append((comete, fiche))
    candidates.sort(key=lambda item: item[1]["magnitude"])

    retenues = candidates[:MAX_COMETES_VISIBILITE]
    conditions = _conditions_ciel(now_utc) if retenues else None
    fiches = []
    for comete, fiche in retenues:
        fiche["visibilite"] = fenetres_visibilite(comete, now_utc, conditions)
        fiche["hauteurs"] = fiche["visibilite"].get("hauteurs")
        fiches.append(fiche)
    for _comete, fiche in candidates[MAX_COMETES_VISIBILITE:]:
        fiche["visibilite"] = {
            "statut": "non_evalue",
            "raison": (
                f"calcul local non effectué au-delà de "
                f"{MAX_COMETES_VISIBILITE} comètes"
            ),
            "fenetres": [],
            "meilleur": None,
            "hauteurs": None,
        }
        fiche["hauteurs"] = None
        fiches.append(fiche)
    return sorted(fiches, key=lambda f: f["magnitude"])


# ══════════════════════════════════════════════════════════════════
# Embed + cycle
# ══════════════════════════════════════════════════════════════════

def _resume_fenetre(fenetre: dict) -> str:
    debut_dt = _instant_depuis_iso(fenetre.get("debut"))
    fin_dt = _instant_depuis_iso(fenetre.get("fin"))
    traversee = (
        debut_dt is not None and fin_dt is not None
        and debut_dt.astimezone(PARIS_TZ).date()
        != fin_dt.astimezone(PARIS_TZ).date()
    )
    if traversee and fenetre.get("debut_date_heure") and fenetre.get("fin_date_heure"):
        quand = f"{fenetre['debut_date_heure']} – {fenetre['fin_date_heure']}"
    else:
        debut, fin = fenetre["debut_heure"], fenetre["fin_heure"]
        quand = f"{debut}–{fin}" if debut != fin else f"vers {debut}"
    if fenetre.get("limite_fin_horizon"):
        quand += " [fin de l'horizon de calcul]"
    m = fenetre["meilleur"]
    return (
        f"{quand} ({fenetre['niveau']}), max {m['alt']}° à {m['heure']}, "
        f"{m['direction']} ({m['azimut']:g}°)"
    )


def _fenetre_visibilite_txt(fiche: dict) -> str:
    """Fenêtre locale honnête : Soleil ET comète, jamais la culmination seule.

    Retour 30/09 : ce champ ne doit pas contenir des distances. Retour
    P09 : une culmination diurne n'est pas une fenêtre d'observation.
    """
    visibilite = fiche.get("visibilite")
    if not isinstance(visibilite, dict):
        return (
            "Visibilité locale non recalculée (fiche antérieure) : la "
            "culmination seule ne prouve pas l'observabilité."
        )
    statut = visibilite.get("statut")
    if statut == "non_evalue":
        return (
            "Visibilité locale non calculée pour cette fiche "
            f"({visibilite.get('raison', 'hors plafond')})."
        )
    if statut == "indetermine":
        return (
            "Données insuffisantes pour établir une fenêtre locale ; "
            "aucune conclusion de visibilité n'est tirée."
        )

    lignes = []
    for lieu in (visibilite.get("lieux") or {}).values():
        fenetres = lieu.get("fenetres") or []
        if statut == "favorable":
            fenetres = [f for f in fenetres if f["niveau"].startswith("favorable")]
        if not fenetres:
            continue
        morceaux = [_resume_fenetre(f) for f in fenetres[:3]]
        suffixe = " · …" if len(fenetres) > 3 else ""
        lignes.append(f"{lieu['nom']} : {' ; '.join(morceaux)}{suffixe}")

    limites = (
        f" Échantillonnage {visibilite.get('resolution_min', 10):g} min sur "
        "24 h ; une fenêtre marquée « fin de l'horizon de calcul » peut se "
        "poursuivre au-delà. Météo, Lune, pollution lumineuse et instrument "
        "non pris en compte."
    )
    if statut == "favorable":
        return "Fenêtre locale favorable — " + " · ".join(lignes) + limites
    if statut == "marginale":
        return (
            "Conditions marginales seulement — " + " · ".join(lignes) + limites
        )
    return (
        "Aucune fenêtre ne répond aux critères éditoriaux (Soleil ≤ −12°, "
        "comète ≥ 20°) dans l'échantillon de 24 h au pas de "
        f"{visibilite.get('resolution_min', 10):g} min. Cela ne signifie pas "
        "une impossibilité absolue d'observation." + limites
    )

def _nucleaire_txt(fiche: dict) -> str | None:
    noyau = fiche.get("magnitude_nucleaire")
    if not noyau:
        return None
    morceaux = []
    if noyau.get("M2") is not None:
        morceaux.append(f"M2 {noyau['M2']}")
    if noyau.get("K2") is not None:
        morceaux.append(f"K2 {noyau['K2']}")
    if noyau.get("PC") is not None:
        morceaux.append(f"PC {noyau['PC']}")
    return (
        "Paramètres nucléaires du catalogue (" + ", ".join(morceaux) +
        ") : ils décrivent le noyau et ne sont pas convertis ici en "
        "magnitude apparente."
    )


def _perihelie_txt(fiche: dict) -> str | None:
    """Périhélie honnête (retour 30/09 : des dates de 2019/2005 affichées
    sans contexte faisaient croire à un passage À VENIR)."""
    if not fiche.get("perihelie") or not fiche.get("q_ua"):
        return None
    perihelie = _date_perihelie(fiche)
    if perihelie is None:
        return f"{fiche['perihelie']} (à {fiche['q_ua']} UA du Soleil)"
    jours = (perihelie - datetime.now(timezone.utc)).days
    if jours > 0:
        return f"{fiche['perihelie']} dans {jours} j (à {fiche['q_ua']} UA du Soleil)"
    if jours == -1:
        return f"{fiche['perihelie']} — passé hier (à {fiche['q_ua']} UA du Soleil)"
    return (
        f"{fiche['perihelie']} — passé il y a {-jours} j "
        f"(à {fiche['q_ua']} UA du Soleil) : encore brillante sur son élan"
    )


def _alt_france_txt(fiche: dict) -> str:
    """'Site Alpha 34° (max à 23h20) · Site Beta 37° (23h20)'.

    Format riche 30/09 (dict alt/heure/sous_horizon, culmination sur 24 h)
    ou hérité (float = valeur figée à 22h, fiches déjà en BDD).
    Une culmination négative s'affiche avec son signe : '-39° (max à 12h40)'
    = jamais visible chez nous, dit honnêtement.
    """
    def _partie(ville: str, v) -> str | None:
        if v is None:
            return None
        if isinstance(v, dict):
            soleil = v.get("soleil_alt")
            complement = (
                f", Soleil {soleil:g}°" if soleil is not None else ""
            )
            return (
                f"{ville} {v['alt']}° (maximum géométrique à "
                f"{v['heure']}{complement})"
            )
        return f"{ville} {v:.0f}°"  # hérité : mesure à 22h

    h = fiche.get("hauteurs") or {}
    principale = cle_principale()
    secondaire = cle_secondaire()
    # « montpellier » = fiches héritées du site principal historique.
    h_m = h.get(principale, h.get("montpellier"))
    h_r = h.get(secondaire) if secondaire else None
    if h_m is None and h_r is None:
        return (
            "Maximum géométrique non calculé (données insuffisantes ou "
            "fiche antérieure) ; aucune conclusion de visibilité."
        )
    morceaux = [
        p for p in (
            _partie(nom_lieu(principale), h_m),
            _partie(nom_lieu(secondaire), h_r) if secondaire else None,
        ) if p
    ]
    return " · ".join(morceaux)


def construire_embed(
    fiche: dict, palier: str | None = None, ref_id: str | None = None,
    timestamp_text: str | None = None,
) -> dict:
    oeil_nu = fiche["oeil_nu"]
    nature = fiche.get("magnitude_nature", "estimation photométrique")
    magnitude_txt = f"{fiche['magnitude']} — {nature}"
    if oeil_nu:
        magnitude_txt += " (sous le seuil indicatif de 6, sans garantie d'observabilité)"

    # Référence STABLE par comète (partagée par tous ses messages : la
    # détection et les rappels — retour 30/09 : réfs identiques = bug,
    # MAIS pour un même événement la réf DOIT être stable, règle specs 5).
    # Priorité : ref_id explicite > ref_id stockée dans la fiche > génération.
    if not ref_id:
        ref_id = fiche.get("ref_id") or _ref_stable(
            fiche, datetime.now(timezone.utc)
        )

    # Fenêtre de visibilité : magnitude re-calculée à ±45 jours (approx
    # de transition, la fiche reste la vérité du jour)
    builder = comet_embed(
        comet_name=fiche["designation"],
        magnitude=magnitude_txt,
        altitude=_alt_france_txt(fiche),
        # Retour 30/09 : les distances n'ont RIEN à faire dans "Période de
        # visibilité" → la fenêtre réelle y vit maintenant, les distances
        # sont reléguées en fin de description via le champ distances.
        visibility_period=_fenetre_visibilite_txt(fiche),
        perihelion=_perihelie_txt(fiche),
        orbital_period=fiche["periode"],
        naked_eye=oeil_nu,
        nuclear_magnitude=_nucleaire_txt(fiche),
        signal_level="📶📶",
        timestamp_text=timestamp_text,
        ref_id=ref_id,
    )
    return builder.to_dict()


def _external_id(fiche: dict) -> str:
    # Une alerte par comète + seuil (une comète qui passe à l'œil nu
    # après l'alerte "observable" mérite sa propre annonce)
    seuil = "NU" if fiche["oeil_nu"] else "OBS"
    slug = fiche["designation"].replace(" ", "").replace("/", "-")[:24]
    return f"{slug}-{seuil}"


# Anti-flood (retour 30/09 : 7 comètes d'un coup dans #test).
MAX_NOUVELLES_PAR_CYCLE = 4
#: Les plus brillantes du cycle : même si aucune n'atteint le seuil public
#: général, elles méritent la carte publique. Le public ne reçoit pas pour
#: autant tout le catalogue (max 4 nouvelles par cycle côté privé).
MAX_COMETES_PRIORITAIRES = 3
RAPPEL_PERIHELIE = "3j"  # palier J-3 (les autres modules parlent de "J-3")


def _ref_stable(fiche: dict, date: datetime = None) -> str:
    """Référence STABLE de la comète (détection + rappels partagent la même).
    Convention specs 5 : une réf identifie un ÉVÉNEMENT, pas un envoi.

    Clé primaire (retour 07/10) : l'ANCRE temporelle est le PÉRIHÉLIE
    (l'instant de l'événement lui-même, insensible au jour de détection)
    et le discriminant porte le SEUIL (OBS/NU) — l'ancien
    COM-{jour détection}-{slug10} donnait la MÊME réf à deux événements
    distincts d'une même comète le même jour (passe à l'œil nu le jour
    de sa détection) et dépendait de l'heure de gravure."""
    from sentinelle.core.ref_generator import ref_evenement, slug_discriminant

    ancre = _date_perihelie(fiche) or date or datetime.now(timezone.utc)
    seuil = "NU" if fiche.get("oeil_nu") else "OBS"
    slug = slug_discriminant(fiche.get("designation") or "COM", max_len=8)
    return ref_evenement("cometes", ancre, f"{slug}{seuil}")


def _date_perihelie(fiche: dict) -> datetime | None:
    """Périhélie de la fiche au format datetime (ou None)."""
    if not fiche.get("perihelie"):
        return None
    try:
        return datetime.strptime(fiche["perihelie"], "%d/%m/%Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _creer_palier_perihelie(fiche: dict, event_id: int) -> bool:
    """Programme le rappel J-3 du périhélie si la date est encore future
    (au-delà de J-3, pas de rappel : l'info est déjà dans l'embed initial
    et l'anti-doublon externe interdit de la reposter)."""
    perihelie = _date_perihelie(fiche)
    if not perihelie:
        return False
    rappel = perihelie - timedelta(days=3)
    if rappel <= datetime.now(timezone.utc):
        return False  # périhélie trop proche ou passé → rien à programmer
    db.creer_palier(event_id, RAPPEL_PERIHELIE, rappel.isoformat())
    return True


def _envoyer_rappels_perihelie(dry_run: bool) -> int:
    """Moteur d'échéances (même pattern que lancements/éclipses) limité aux
    events comètes : au palier atteint, ré-embed de la fiche en mémoire
    (magnitude à jour) avec la RÉF STABLE de la comète (celle de la
    détection, stockée dans donnees_brutes à la création)."""
    import json

    envoyes = 0
    now = datetime.now(timezone.utc)
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "cometes":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue
        fiche = event["donnees_brutes"]
        if isinstance(fiche, str):
            fiche = json.loads(fiche)

        payload = construire_embed(
            fiche, palier=palier_row["palier"],
            ref_id=fiche.get("ref_id") or _ref_stable(fiche, now),
            # Fix 01/10 : le rappel était un clone EXACT de l'embed de
            # détection (même titre, même horodatage) — impossible de le
            # distinguer dans le salon. Il porte désormais sa marque J-3.
            timestamp_text=(
                f"Rappel J-3 — périhélie le {fiche.get('perihelie', '?')}"
            ),
        )
        if dry_run:
            logger.info(
                "[DRY-RUN] Rappel %s — comète %s",
                palier_row["palier"], fiche.get("designation"),
            )
            envoyes += 1
            continue

        import asyncio

        message_id = asyncio.run(
            discord_sender.send_embed(
                "cometes",
                payload,
                subcategory=None,
                # Identité métier : un palier est une publication distincte,
                # mais une correction du texte ne doit pas rejouer le même.
                identite_rejeu=f"cometes:{event['id']}:{palier_row['palier']}",
            )
        )
        if message_id:
            db.enregistrer_message_discord(
                event["id"], palier_row["palier"], message_id, "cometes"
            )
            db.marquer_palier_envoye(palier_row["id"])
            envoyes += 1
            logger.info(
                "Rappel %s envoyé — comète %s",
                palier_row["palier"], fiche.get("designation"),
            )
        # échec → palier non marqué → retry au prochain cycle (2 h)
    return envoyes


def marquer_cometes_prioritaires(fiches: list[dict]) -> list[dict]:
    """Marque les comètes les plus brillantes du cycle pour le public.

    `cometes_observables()` trie déjà par magnitude croissante. Le top 3
    est volontairement indépendant du seuil 9,0 : quand le ciel ne propose
    que des comètes faibles, les meilleures partent quand même. Les autres
    restent privées et le seuil public de 6,5 continue de s'appliquer.
    """
    for fiche in fiches[:MAX_COMETES_PRIORITAIRES]:
        fiche["priorite_publique"] = True
    return fiches


def run_cometes(dry_run: bool = False) -> int:
    """Cycle : catalogue SBDB → nouvelles comètes sous le seuil → alerte
    + rappel J-3 du périhélie (demande 30/09). Déjà annoncées → la
    magnitude a-t-elle bougé ? (PATCH + annonce de rectification.)
    Anti-flood (retour 30/09 : 7 comètes d'un coup) : MAX 4 nouvelles
    comètes par cycle, le reste attend le cycle suivant (2 h plus tard)."""
    actions = 0
    fiches = marquer_cometes_prioritaires(cometes_observables())
    nb_nouvelles = 0  # compteur anti-flood (les mises à jour mag ne comptent pas)

    for fiche in fiches:
        external_id = _external_id(fiche)
        event_existant = db.get_event_par_source("sbdb", external_id)

        if event_existant:
            # ── Rattrapage du rappel J-3 périhélie (30/09) : les comètes
            # créées par l'ancien code (avant 14d0a6c) n'ont pas de palier —
            # on le programme silencieusement s'il manque toujours.
            stocke = event_existant.get("donnees_brutes") or {}
            if isinstance(stocke, str):
                try:
                    import json as _json

                    stocke = _json.loads(stocke)
                except Exception:
                    stocke = {}
            if stocke.get("perihelie") and not stocke.get("ref_id"):
                stocke["ref_id"] = _ref_stable(
                    stocke, datetime.now(timezone.utc)
                )
                db.maj_event(event_existant["id"], donnees_brutes=stocke)
                logger.info("Réf stable ajoutée rétroactivement : %s", stocke.get("designation"))
            a_deja_palier = any(
                p["palier"] == RAPPEL_PERIHELIE
                for p in db.get_paliers_par_event(event_existant["id"])
            )
            if not a_deja_palier:
                if _creer_palier_perihelie(stocke or fiche, event_existant["id"]):
                    logger.info(
                        "Rappel J-3 périhélie rattrapé : %s",
                        (stocke or fiche).get("designation"),
                    )

            # ── Mise à jour de données (demande 29/09) ──
            ancienne_mag = stocke.get("magnitude")
            if ancienne_mag is not None and abs(fiche["magnitude"] - ancienne_mag) >= 0.5:
                ecart = fiche["magnitude"] - ancienne_mag
                sens = "brille davantage ✨" if ecart < 0 else "s'est affaiblie 🌫️"
                resume = (
                    f"La comète {fiche['designation']} {sens} : magnitude "
                    f"{ancienne_mag} → {fiche['magnitude']} (prediction recalculée "
                    "sur les dernières observations)."
                )
                if notifier_mise_a_jour(
                    event_id=event_existant["id"],
                    resume=resume,
                    categorie="cometes",
                    objet=fiche["designation"],
                    nouvel_embed=construire_embed(fiche),
                    details=f"Magnitude : {ancienne_mag} → {fiche['magnitude']}",
                    # Fix 01/10 + 07/10 : la réf de la MAJ = celle de la
                    # DÉTECTION (stockée dans la fiche en BDD), pas une
                    # nouvelle réf datée du jour — une réf identifie un
                    # événement.
                    ref_id=stocke.get("ref_id") or _ref_stable(fiche),
                    dry_run=dry_run,
                ):
                    db.maj_event(
                        event_existant["id"],
                        donnees_brutes=fiche,
                        description=f"mag {fiche['magnitude']} — {fiche['distance_terre_ua']} UA",
                    )
                    actions += 1
            continue    
        payload = construire_embed(fiche)
        if dry_run:
            logger.info(
                "[DRY-RUN] Comète %s — mag %s — œil nu: %s",
                fiche["designation"], fiche["magnitude"], fiche["oeil_nu"],
            )
            actions += 1
            continue

        if nb_nouvelles >= MAX_NOUVELLES_PAR_CYCLE:
            from sentinelle.core.journal_silencieux import noter_mouvement_discret

            noter_mouvement_discret(
                "cometes",
                f"Comète {fiche['designation']} (mag {fiche['magnitude']}) reportée "
                "au prochain cycle (anti-flood : 4 max par cycle)",
                "cometes",
            )
            continue

        fiche["ref_id"] = _ref_stable(fiche)
        event_id = db.creer_event(
            categorie="cometes",
            titre=f"Comète {fiche['designation']}",
            sous_categorie="oeil_nu" if fiche["oeil_nu"] else "telescope",
            description=f"mag {fiche['magnitude']} — {fiche['distance_terre_ua']} UA",
            date_evenement=None,
            statut="a_venir",
            donnees_brutes=fiche,
            source="sbdb",
            external_id=external_id,
        )
        import asyncio

        message_id = asyncio.run(
            discord_sender.send_embed(
                "cometes",
                payload,
                subcategory=None,
                identite_rejeu=f"cometes:{event_id}:detection",
            )
        )
        if message_id:
            db.enregistrer_message_discord(event_id, "detection", message_id, "cometes")
            nb_nouvelles += 1
            actions += 1
            logger.info(
                "Comète annoncée : %s (mag %s%s)",
                fiche["designation"], fiche["magnitude"],
                ", ŒIL NU" if fiche["oeil_nu"] else "",
            )
            # Rappel J-3 du périhélie (demande 30/09) : programmé comme
            # pour les éclipses/météores, envoyé par le moteur paliers.
            if _creer_palier_perihelie(fiche, event_id):
                logger.info("Rappel J-3 périhélie programmé : %s", fiche["designation"])
        else:
            # Fix 01/10 : envoi Discord échoué → event effacé pour une
            # vraie re-création au prochain cycle (l'anti-doublon par
            # external_id bloquait sinon ce « retry » à jamais).
            db.supprimer_event(event_id)
            logger.error("Échec envoi comète %s (retry au prochain cycle)", fiche["designation"])

    # ── Rappels périhélie dont l'échéance est atteinte (moteur 1.5) ──
    actions += _envoyer_rappels_perihelie(dry_run)

    # Réveils à l'échéance exacte (fix 01/10) : rappel J-3 pile, poll cron
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("cometes", "cometes")

    # Journal silencieux : comètes reportées (anti-flood), regroupées
    from sentinelle.core.journal_silencieux import flush

    flush("cometes", dry_run=dry_run)
    return actions
