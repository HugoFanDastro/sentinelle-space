"""
🗺️ SENTINELLE SPATIALE — Carte des transits ISS/Tiangong (07/10/2026)

Demande utilisateur 06/10 : « les messages de transit avec l'image du
modèle transit-finder — le rayon, la largeur de la bande, etc. — en
grand format à la fin du message ». Le rendu de transit-finder.com est
généré côté client (Leaflet) : impossible à récupérer tel quel. On le
RECRÉE donc avec les données que le module transits possède déjà :

  - fond de tuiles OpenStreetMap (© contributeurs OSM, usage fair ;
    3 tuiles seulement, User-Agent dédié, timeout court, non bloquant) ;
  - BANDE rouge semi-transparente orientée selon la trace de la station
    (azimut au pic, calculé côté service), ligne de centralité tiretée,
    PORTION FINIE qui dessert le cercle des 50 km (retour 07/10 : une
    bande edge-to-edge n'a aucun sens — transit-finder la bornait) ;
  - CERCLE des 50 km (zone d'alerte des specs 4.8) en pointillé vert
    autour du point d'attache le plus proche ;
  - marqueurs : spot optimal (bleu), points d'attache (rouge) ;
  - cadre + étiquettes, style sobrissime lisible en embed Discord.

PIL pur (Pillow) : matplotlib n'est pas dans les dépendances. Tout est
NON BLOQUANT : un échec (réseau, PIL manquant…) renvoie None et le
message part sans image, comme avant.
"""

import io
import logging
import math

import numpy as np

from sentinelle.core.config import config as cfg

logger = logging.getLogger(__name__)

# ── Rendu ────────────────────────────────────────────────────────
LARGEUR_PX = 1000        # embed Discord ~600px affiché : source 2× nette
HAUTEUR_PX = 600
TUILE = 256              # taille standard d'une tuile OSM

BANDE_ROUGE = (229, 57, 53)      # rouge transit-finder
CENTRE_ROUGE = (183, 28, 28)
VERT_CERCLE = (27, 94, 32)
BLEU_SPOT = (21, 101, 192)
ORANGE_PROCHE = (230, 126, 34)   # point de la bande au trajet minimal
ROUGE_ATTACHES = (198, 40, 40)
GRIS_TEXTE = (33, 33, 33)

# Rayon de déplacement transit-finder (km) — valeur du formulaire utilisé
# comme référence (12/10). Détermine la FENÊTRE de la bande :
# demi-fenêtre = travel_km / 5 s autour du pic (calculate.js v260114b).
TRAVEL_KM_TF = 80.0

# Échelle OSM zoom 10 ≈ 152.9 m/px au 45° de latitude (m/px = 156543.03
# × cos(lat) / 2^z) — recalculée à chaque carte depuis le zoom réel.


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance haversine (km) — sous-fonction locale du cadrage carte."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    dp = p2 - p1
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def _milieu_trace(axe: list[tuple[float, float]]) -> tuple[float, float]:
    """Point milieu (au sens kilométrique) d'une trace poly-ligne."""
    if not axe:
        return (0.0, 0.0)
    if len(axe) == 1:
        return (axe[0][0], axe[0][1])
    demis = [0.5]
    cumuls = [0.0]
    for i in range(len(axe) - 1):
        la1, lo1 = axe[i]
        la2, lo2 = axe[i + 1]
        cumuls.append(cumuls[-1] + _distance_km(la1, lo1, la2, lo2))
    total = cumuls[-1]
    if total <= 0:
        return (axe[0][0], axe[0][1])
    moitie = total / 2.0
    for i in range(1, len(cumuls)):
        if cumuls[i] >= moitie:
            f = (moitie - cumuls[i - 1]) / max(cumuls[i] - cumuls[i - 1], 1e-9)
            la1, lo1 = axe[i - 1]
            la2, lo2 = axe[i]
            return (la1 + (la2 - la1) * f, lo1 + (lo2 - lo1) * f)
    return (axe[-1][0], axe[-1][1])


def _charger_polices():
    """DejaVu (Linux VM) avec replis Windows/test : jamais bloquant.

    Retour 16/10 : les textes empêchaient la lecture de la carte
    (exemple utilisateur : labels qui masquent Montpellier) → taille
    abaissée de 22 à 15 px."""
    from PIL import ImageFont

    for chemin, taille in (
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 15),
        ("C:/Windows/Fonts/segoeuib.ttf", 15),
        ("C:/Windows/Fonts/arialbd.ttf", 15),
    ):
        try:
            return ImageFont.truetype(chemin, taille)
        except OSError:
            continue
    return ImageFont.load_default()


def _deg_px_zoom(lat_moy: float, zoom: int) -> float:
    """Mètres par pixel à cette latitude et ce zoom OSM."""
    return 156543.03 * math.cos(math.radians(lat_moy)) / (2 ** zoom)


def point_plus_proche(fiche: dict) -> dict | None:
    """Point de la bande au trajet minimal depuis chez soi (le « best
    viewing spot » de transit-finder) : projection orthogonale du point
    d'attache le plus proche sur la ligne de centralité. DISTINCT du spot
    optimal (le pic mesuré) — retour 07/10 : afficher les deux, avec les
    deux distances dans le message. Retourne {lat, lon, km, lieu} ou None.

    Retour 16/10 (question utilisateur : « le point orange n'est pas
    vraiment la projection orthogonale ! ») : l'ancien calcul projetait
    sur l'AXE DROIT passant par le spot, azimut FIGÉ au pic, alors que
    la vraie ligne de centralité est COURBE (balayage du cône d'ombre,
    cf. balayage_courbe) — et la largeur y varie. Désormais : si le
    balayage réel est calculable, la projection se fait sur la courbe
    (min de la distance point→ligne réelle, échantillonnée) ; sinon on
    garde l'axe droit (fiche héritée, repli)."""
    spot = fiche.get("spot") or {}
    az = fiche.get("azimut_deg")
    distances = fiche.get("distances_bande") or {}
    if not spot or az is None or not distances:
        return None
    cle = min(distances, key=lambda k: distances[k]["km"])
    infos = cfg.LIEUX[cle]
    lat_s, lon_s = float(spot["lat"]), float(spot["lon"])
    lat_m = (lat_s + infos["latitude"]) / 2.0

    def _projeter_courbe() -> dict | None:
        bal = balayage_courbe(fiche)
        if not bal or len(bal.get("axe") or []) < 3:
            return None
        lat_l, lon_l = float(infos["latitude"]), float(infos["longitude"])
        meilleur = None
        for la, lo in bal["axe"]:
            dn = (la - lat_l) * 110.574
            de = (lo - lon_l) * 111.320 * math.cos(math.radians((la + lat_l) / 2))
            km = math.hypot(de, dn)
            if meilleur is None or km < meilleur[0]:
                meilleur = (km, la, lo)
        if meilleur is None:
            return None
        return {
            "lat": meilleur[1], "lon": meilleur[2],
            "km": round(meilleur[0], 1), "lieu": cle,
        }

    try:
        sur_courbe = _projeter_courbe()
    except Exception:
        sur_courbe = None
    if sur_courbe is not None:
        return sur_courbe

    # Repli historique : axe droit au pic (fiche héritée / balayage KO)
    a = math.radians(float(az))
    ue, un = math.sin(a), math.cos(a)  # axe de la bande (est, nord)
    # Vecteur spot → lieu (km)
    de_l = (infos["longitude"] - lon_s) * 111.320 * math.cos(math.radians(lat_m))
    dn_l = (infos["latitude"] - lat_s) * 110.574
    t = de_l * ue + dn_l * un          # coordonnée du lieu LE LONG de l'axe
    dperp = math.hypot(de_l - t * ue, dn_l - t * un)
    lat_p = lat_s + (t * un) / 110.574
    lon_p = lon_s + (t * ue) / (111.320 * math.cos(math.radians(lat_m)))
    return {"lat": lat_p, "lon": lon_p, "km": round(dperp, 1), "lieu": cle}


def _segment_bande(fiche: dict, cle_proche: str, cercle_km: float,
                   demi_bande_km: float) -> tuple[float, float] | None:
    """Empan FINI de la bande à dessiner (retour 07/10 : « la bande
    n'est pas infinie ! »). Convention transit-finder : on ne dessine
    que la portion de la zone de visibilité qui dessert le cercle de
    déplacement (chez eux le « travel distance », défaut 80 km ; chez
    nous le cercle des 50 km) — un point Q de l'axe est utile s'il
    existe un point du cercle à moins d'une demi-bande de lui, soit
    dist(Q, centre) ≤ cercle + bande/2. Retourne (s_min, s_max) en km
    LE LONG de l'axe depuis le spot, ou None (bande hors de portée,
    fiche héritée sans azimut…)."""
    spot = fiche.get("spot") or {}
    az = fiche.get("azimut_deg")
    if not spot or az is None:
        return None
    infos = cfg.LIEUX[cle_proche]
    lat_s, lon_s = float(spot["lat"]), float(spot["lon"])
    lat_m = (lat_s + infos["latitude"]) / 2.0
    a = math.radians(float(az))
    ue, un = math.sin(a), math.cos(a)   # axe de la bande (est, nord)
    de_l = (infos["longitude"] - lon_s) * 111.320 * math.cos(math.radians(lat_m))
    dn_l = (infos["latitude"] - lat_s) * 110.574
    t = de_l * ue + dn_l * un           # coordonnée du lieu LE LONG de l'axe
    dperp = math.hypot(de_l - t * ue, dn_l - t * un)
    portee = cercle_km + demi_bande_km
    if dperp > portee:
        return None
    demi = math.sqrt(portee * portee - dperp * dperp)
    return (t - demi, t + demi)


_BALAYAGE_CACHE: dict[tuple, dict | None] = {}


def balayage_courbe(fiche: dict, demi_fenetre_s: float | None = None,
                    pas_s: float = 5.0) -> dict | None:
    """Bande = balayage RÉEL du cône d'ombre (v6 10/10).

    La critique du 10/10 : la bande dessinée était un RECTANGLE DROIT
    (axe = azimut au pic, largeur constante) alors que la vraie zone de
    visibilité est le balayage physique du cône d'ombre pendant
    quelques minutes : une courbe, orientée selon la trace réelle du
    sous-point, dont la largeur varie avec la hauteur du satellite.

    PRINCIPE CALIBRÉ (transit-finder) :
      - la LIGNE DE CENTRALITÉ = sous-point géodétique du satellite
        (trace du centre de l'ombre) balayé sur pic ±demi_fenêtre ;
      - la DEMI-LARGEUR à chaque instant : dichotomie 1D — au bord de
        la bande, sep(sat, corps vu du point offset) est exactement
        ⌀corps + ⌀sat, EXACTEMENT la même équation que la largeur
        numérique validée en fiche (_bande_km_numerique du module
        transits) — le pic est donc cohérent avec la fiche (tolérance
        <1 km), et le long de la trace la largeur suit l'altitude
        (le sat plus haut = bande plus large ; 700 km vs 1085 km →
        x1,75, conforme à la fiche lunaire Site Beta du 13/10 : 16,83 km).

    Retourne {"axe": [(lat, lon)...], "gauche": [...], "droite": [...], "demis_km": [...]} ou None (échec : repli rectangle).
    """
    keyed = (str(fiche.get("pic_utc")), fiche.get("sub"), fiche.get("cible"),
             demi_fenetre_s, pas_s)
    if keyed in _BALAYAGE_CACHE:
        return _BALAYAGE_CACHE[keyed]
    try:
        from datetime import datetime, timedelta, timezone

        from skyfield.framelib import itrs

        from sentinelle.modules.transits import transits_service as ts

        sub = fiche.get("sub") or "iss"
        station = next(
            (s for s in ts.STATIONS if s.get("sub") == sub), None)
        if station is None:
            return None
        charge = ts._charger_satellite(station["norad"])
        if charge is None:
            return None
        sat, eph = charge
        corps_nom, rayon_deg = ts.CORPS.get(
            fiche.get("cible") or "soleil", ("sun", None))
        if corps_nom is None or rayon_deg is None:
            return None
        corps = eph[corps_nom]
        ts_ = ts._get_ts()
        pic_utc = fiche.get("pic_utc")
        if not pic_utc:
            return None
        pic = datetime.fromisoformat(str(pic_utc))
        if pic.tzinfo is None:
            pic = pic.replace(tzinfo=timezone.utc)

        if demi_fenetre_s is None:
            # Convention transit-finder (calculate.js v260114b, ligne du
            # rendu : `_be06e8c4_(t_pic − travel/5/86400 j, t_pic + travel/5/86400 j, …)`) :
            # la bande dessinée = balayage du cône d'ombre sur ±travel/5 s
            # (80 km → ±16 s) AUTOUR du pic, puis coupure nette en bouts
            # plats. C'est ce qui rend la bande TF FINIE (~237 km pour le
            # 13/10 Soleil) au lieu d'une trace qui court d'un bord à
            # l'autre. Nos 12/10 : la demi-fenêtre 150 s donnait une
            # bande ×10 trop longue — « NE LA PROLONGE PAS INDEFINIMENT,
            # FAIS COMME transit-finder ».
            demi_fenetre_s = float(
                fiche.get("travel_km") or TRAVEL_KM_TF) / 5.0
        n = int(2 * demi_fenetre_s / pas_s) + 1
        instants = [pic + timedelta(seconds=pas_s * k - demi_fenetre_s)
                    for k in range(n)]
        t_g = ts_.from_datetimes(instants)

        # Centre de l'ombre instante par instante : graine géométrique
        # de _trouver_spot (droite corps→sat percant le sol), resserrée
        # par la grille locale du module (2 niveaux) — même code, donc
        # cohérence exacte avec le spot gravé en fiche au pic.
        # Seuil : la séparation TOPOCENTRIQUE au point le plus proche ne
        # s'annule JAMAIS (parallaxe corps : 0,017° au pic 511) — c'est
        # le même seuil de graine que le module transits (0,02°).
        SEUIL_GRAINE_DEG = 0.05
        axe: list[tuple[float, float]] = []
        instants_ok: list = []
        for t_i in instants:
            spot = ts._trouver_spot(sat, eph, ts_, corps, t_i)
            if spot is None or spot["sep_min_deg"] > SEUIL_GRAINE_DEG:
                continue  # alignement trop approx : hors bande de visée
            axe.append((spot["lat"], spot["lon"]))
            instants_ok.append(t_i)
        if len(axe) < 3:
            return None

        # Demi-largeur à chaque point : dichotomie sur l'offset
        # perpendiculaire — au bord, sep(sat, corps) = ⌀corps (+ ⌀sat,
        # négligeable au rendu). Même EQUATION que la largeur numérique
        # validée en fiche (_bande_km_numerique), évaluée POINT PAR
        # POINT : la largeur suit l'altitude du satellite le long de la
        # trace — la bande n'est plus un rectangle à largeur figée.
        # Si un bord > 60 km (sat très bas) : la dichotomie plafonne à
        # hi_km, le point garde 60 km (rare et indistingo au rendu).
        demis_ok: list[float] = []
        for i, (la_i, lo_i) in enumerate(axe):
            t_ici = instants_ok[i]
            # neighbours pour la normale locale
            la_av = axe[max(i - 1, 0)][0]
            lo_av = axe[max(i - 1, 0)][1]
            la_ap = axe[min(i + 1, len(axe) - 1)][0]
            lo_ap = axe[min(i + 1, len(axe) - 1)][1]
            de = (lo_ap - lo_av) * 111.320 * math.cos(math.radians(la_i))
            dn = (la_ap - la_av) * 110.574
            norme = math.hypot(de, dn) or 1.0
            ue, un = -dn / norme, de / norme
            hi_km = 60.0
            lo_b, hi_b = 0.0, hi_km
            for _ in range(14):
                mid = (lo_b + hi_b) / 2.0
                sep = ts._sep_min_topocentrique(
                    sat, eph, ts_, corps,
                    la_i + mid * un / 110.574,
                    lo_i + mid * ue / (111.320 * math.cos(math.radians(la_i))),
                    t_ici)
                if sep < rayon_deg:
                    lo_b = mid
                else:
                    hi_b = mid
            demis_ok.append(hi_b)           # demi-largeur = bord−centre

        # NOTE : sep au bord = ⌀corps SEUL, le +⌀sat (~0,005°) est
        # négligeable ici — la fiche l'inclut (10,39 vs 10,98) : à la
        # précision du rendu, indistinguables.

        # Calage calibré au pic : la largeur au pic = EXACTEMENT la
        # largeur numérique validée de la fiche (bande_km, définition
        # transit-finder v4 : ⌀corps + ⌀sat en 3D). Les autres points
        # suivent la variation géométrique relative (×ratio uniforme,
        # borné [1,4]) — correctif de SURFACE au rendu, la physique de
        # variation reste celle de la dichotomie ci-dessus.
        spot_fiche = fiche.get("spot") or {}
        bande_fiche = float(fiche.get("bande_km") or 0.0)
        if spot_fiche and bande_fiche > 0:
            lat_f, lon_f = float(spot_fiche["lat"]), float(spot_fiche["lon"])
            dists_axe = [
                math.hypot((la - lat_f) * 110.574,
                           (lo - lon_f) * 111.320
                           * math.cos(math.radians((la + lat_f) / 2)))
                for la, lo in axe
            ]
            i_pic = min(range(len(axe)), key=lambda i: dists_axe[i])
            if i_pic < len(demis_ok) and demis_ok[i_pic] > 0.1:
                # Clamp [0.5, 4] : le socle à 1.0 EMPÊCHAIT tout
                # resserrement (511 : dichotomie 8,73 km vs fiche 7,89
                # → ratio 0,904 écrasé → bande 11 % trop large au pic).
                ratio = min(4.0, max(0.5, (bande_fiche / 2.0) / demis_ok[i_pic]))
                demis_ok = [d * ratio for d in demis_ok]

        # Côtés : le long de la même normale locale (tiers-centre)
        gauche: list[tuple[float, float]] = []
        droite: list[tuple[float, float]] = []
        for i, (la, lo) in enumerate(axe):
            la_av = axe[max(i - 1, 0)][0]
            lo_av = axe[max(i - 1, 0)][1]
            la_ap = axe[min(i + 1, len(axe) - 1)][0]
            lo_ap = axe[min(i + 1, len(axe) - 1)][1]
            de = (lo_ap - lo_av) * 111.320 * math.cos(math.radians(la))
            dn = (la_ap - la_av) * 110.574
            norme = math.hypot(de, dn) or 1.0
            ue, un = -dn / norme, de / norme              # normale horaire
            demi = demis_ok[i] if i < len(demis_ok) else demis_ok[-1]
            gauche.append((
                la + demi * un / 110.574,
                lo + demi * ue / (111.320 * math.cos(math.radians(la))),
            ))
            droite.append((
                la - demi * un / 110.574,
                lo - demi * ue / (111.320 * math.cos(math.radians(la))),
            ))
        resultat = {
            "axe": axe, "gauche": gauche, "droite": droite,
            "demis_km": demis_ok,
        }
        _BALAYAGE_CACHE[keyed] = resultat
        return resultat
    except Exception:
        logger.exception("Balayage d'ombre impossible (non bloquant)")
        _BALAYAGE_CACHE[keyed] = None
        return None


def _polygone_bande_reelle(fiche: dict,
                           attache: tuple[float, float, float] | None = None
                           ) -> tuple[list, list, list] | None:
    """Renvoie (polygone, ligne_centrale, empan_km) pour dessin v6.
    None → le dessin retombe sur le rectangle v5.

    attache = (lat, lon, portée_km) du point d'attache + de sa portée :
    convention transit-finder — la bande dessinée ne Court que là où le
    balayage dessert le cercle de déplacement (portée = cercle + marge
    50 km), PAS une fronce de 2 300 km edge-to-edge (la trace complète
    est calculée, puis CLIPPÉE sur l'arc utile)."""
    bal = balayage_courbe(fiche)
    if not bal or len(bal["axe"]) < 3:
        return None
    if attache is not None:
        lat_a, lon_a, portee_km = attache
        gardes = [
            i for i, (la, lo) in enumerate(bal["axe"])
            if math.hypot(
                (la - lat_a) * 110.574,
                (lo - lon_a) * 111.320
                * math.cos(math.radians((la + lat_a) / 2)),
            ) <= portee_km
        ]
        if len(gardes) < 3:
            return None
        # un point tampon de chaque côté pour des bornes propres
        i0 = max(min(gardes) - 1, 0)
        i1 = min(max(gardes) + 1, len(bal["axe"]) - 1)
        bal = {k: v[i0:i1 + 1] for k, v in bal.items()}
    axe = bal["axe"]
    poly = bal["gauche"] + list(reversed(bal["droite"]))
    empan = 0.0
    for i in range(len(axe) - 1):
        la1, lo1 = axe[i]
        la2, lo2 = axe[i + 1]
        empan += math.hypot(
            (la2 - la1) * 110.574,
            (lo2 - lo1) * 111.320 * math.cos(math.radians((la1 + la2) / 2)),
        )
    demis = bal["demis_km"]
    empan += (max(demis) * 4 if demis else 20.0)
    return poly, axe, empan


def _latlon_vers_px(lat: float, lon: float, zoom: int, px0: float, py0: float) -> tuple[float, float]:
    """Projection Web-Mercator → pixels image (px0/py0 = coin de la vue)."""
    n = 2.0 ** zoom
    x = (lon + 180.0) / 360.0 * n * TUILE
    lat_r = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi) / 2.0 * n * TUILE
    return x - px0, y - py0


def _choisir_zoom(lat_moy: float, empan_km: float) -> int:
    """Zoom OSM tel que l'empan (km, demi-largeur de la vue) tienne.

    Retour 11/10 : « zoom sur les images, on ne voit pas bien » —
    la pile descend désormais jusqu'au z13 (≈ 20 km visibles) : la
    bande fait QUELQUES km de large, une vue Lyon–Genève pour un
    objet de 9 km est absurde. La valeur est TOUJOURS plafonnée pour
    que le contenu (cercle des 50 km) reste dans l'image
    : l'empan exigé est donc min(marge utile, ancien plan).
    """
    for zoom in (13, 12, 11, 10, 9, 8, 7):
        mpp = _deg_px_zoom(lat_moy, zoom)
        if empan_km * 1000.0 / mpp <= LARGEUR_PX / 2 * 0.9:
            return zoom
    return 7


def _recuperer_tuiles(zoom: int, x_min: int, x_max: int, y_min: int, y_max: int):
    """Assemble les tuiles OSM de la vue. Réseau KO → None (non bloquant)."""
    try:
        import requests
        from PIL import Image
    except ImportError:
        return None

    tuiles = {}
    for x in range(x_min, x_max + 1):
        for y in range(y_min, y_max + 1):
            if not (0 <= y <= 2 ** zoom - 1):
                continue
            url = (
                "https://tile.openstreetmap.org/"
                f"{zoom}/{x % 2 ** zoom}/{y % 2 ** zoom}.png"
            )
            try:
                r = requests.get(
                    url,
                    headers={"User-Agent": "SentinelleSpatiale/1.0 (bot Discord astro; usage cartographique ponctuel)"},
                    timeout=10,
                )
                if r.status_code == 200:
                    tuiles[(x, y)] = Image.open(io.BytesIO(r.content)).convert("RGB")
            except requests.RequestException:
                return None  # une tuile manquante = carte ilisible → on abandonne
    if not tuiles:
        return None

    fond = Image.new("RGB", ((x_max - x_min + 1) * TUILE, (y_max - y_min + 1) * TUILE))
    for (x, y), img in tuiles.items():
        fond.paste(img, ((x - x_min) * TUILE, (y - y_min) * TUILE))
    return fond


def dessiner_carte_transit(fiche: dict) -> bytes | None:
    """Carte du transit (PNG) : bande, cercle 50 km, spot, points.

    Toute erreur renvoie None — l'annonce part sans image, jamais bloqué.
    """
    try:
        from PIL import Image, ImageDraw

        spot = fiche.get("spot") or {}
        if not spot:
            return None
        distances = fiche.get("distances_bande") or {}
        if not distances:
            return None

        lat_s, lon_s = float(spot["lat"]), float(spot["lon"])
        azimut = float(fiche.get("azimut_deg") or 0.0)
        demi_bande_km = float(fiche.get("bande_km") or 4.0) / 2.0

        # Vue centrée sur le SPOT, suffisante pour le cercle des 50 km
        # autour du point d'attache le plus proche.
        cle_proche = min(distances, key=lambda k: distances[k]["km"])
        infos = cfg.LIEUX[cle_proche]
        cercle_km = float(infos.get("rayon_km") or 50.0)

        # Portion FINIE de la bande (retour 07/10 : « la bande n'est pas
        # infinie ») : v6 (retour 10/10, largeur + longueur « ne collent
        # pas au réel ») : si le module transits est joignable, la bande
        # = le balayage RÉEL du cône d'ombre (courbe, largeur variable)
        # ; repli : portion qui dessert le cercle des 50 km (v5).
        # Retour 12/10 v8 « FAIS COMME transit-finder » : la fenêtre de
        # balayage EST la convention TF (±travel/5 s autour du pic, bouts
        # plats) — la bande est donc naturellement finie, PLUS AUCUN
        # Clip artificiel : on prend le polygone réel IN ENTIER.
        reel = _polygone_bande_reelle(fiche)
        polygone = None
        axe_central = None
        if reel is not None:
            polygone, axe_central, _empan_reel = reel
            # Cadrage v8 : le contenu TOTAL = borne de l'attache
            # (cercle des rayon_km) ET les DEUX BOUTS de la bande finie.
            # Centre = milieu des extrêmes lat/lon du contenu ; empan =
            # la moitié du plus grand des empans lat conjuguée (assure le
            # cadre recouvre tout, quitte à (demande utilisateur) laisser
            # la bande sortir du cadre si le recouvrement dépasse).
            lats_contenu = [infos["latitude"] - cercle_km / 111.32,
                            infos["latitude"] + cercle_km / 111.32]
            lons_contenu = [infos["longitude"] - cercle_km / 78.0,
                            infos["longitude"] + cercle_km / 78.0]
            for la, lo in axe_central:
                lats_contenu.append(la)
                lons_contenu.append(lo)
            la_c = (min(lats_contenu) + max(lats_contenu)) / 2.0
            lo_c = (min(lons_contenu) + max(lons_contenu)) / 2.0
            # Marges : demi-largeur de bande + 8 % de respiration, sur
            # les DEUX axes — le zoom est choisi pour tenir la bbox
            # entière (1000 px de large ET 600 px de haut).
            # UNITÉS : spans convertis en KM (degré lat = 111,32 km,
            # degré lon à cette latitude = ~78 km) — bug du 12/10 : les
            # spans étaient comparés en degrés ×1000 (≈ ×111 trop
            # petits) → zoom 13 = vue de 200 m, pins hors image.
            # Retour 16/10 (« photos plus zoomées ») : le contenu TOTAL
            # (cercle 50 km + bande finie) déterminait la vue, mais le
            # contenu étant souvent allongé, la vue restait trop large
            # — on resserre : chaque empan est borné à l'axe DOMINANT
            # du contenu ×1,10 (au lieu de la bbox complète), et la
            # marge passe de 1,08 à 1,04. La bande et le cercle peuvent
            # légèrement sortir du cadre aux bouts — acceptable, c'est
            # ce que veut dire « zoomer » (exemple utilisateur 16/10).
            span_lat_brut = (max(lats_contenu) - min(lats_contenu)) * 111.32
            span_lon_brut = (max(lons_contenu) - min(lons_contenu)) * 78.0
            span_dominant = max(span_lat_brut, span_lon_brut) * 1.04 + 2 * demi_bande_km
            span_lat_km = min(span_lat_brut + 2 * demi_bande_km * 1.04, span_dominant)
            span_lon_km = min(span_lon_brut + 2 * demi_bande_km * 1.04, span_dominant)
            zoom = 7
            for z_cand in (13, 12, 11, 10, 9, 8, 7):
                mpp_c = _deg_px_zoom(la_c, z_cand)
                if (span_lon_km * 1000.0 / mpp_c <= LARGEUR_PX * 0.96
                        and span_lat_km * 1000.0 / mpp_c <= HAUTEUR_PX * 0.96):
                    zoom = z_cand
                    break
            lat_moy = la_c
        else:
            segment = _segment_bande(fiche, cle_proche, cercle_km, demi_bande_km)
            if segment is None:
                segment = (-50.0, 50.0)
            s_min, s_max = segment
            empan_km = max(cercle_km * 0.95, demi_bande_km * 6.0,
                           max(abs(s_min), abs(s_max)) * 1.08)
            la_c, lo_c = lat_s, lon_s
            lat_moy = (lat_s + infos["latitude"]) / 2.0
            zoom = _choisir_zoom(lat_moy, empan_km)

        # Coin NW de la vue en pixels globaux (Mercator) au zoom choisi
        mpp = _deg_px_zoom(lat_moy, zoom)
        px_c, py_c = _latlon_vers_px(la_c, lo_c, zoom, 0.0, 0.0)
        px0 = px_c - LARGEUR_PX / 2.0
        py0 = py_c - HAUTEUR_PX / 2.0
        x_min = int(px0 // TUILE)
        x_max = int((px0 + LARGEUR_PX) // TUILE)
        y_min = int(py0 // TUILE)
        y_max = int((py0 + HAUTEUR_PX) // TUILE)

        fond = _recuperer_tuiles(zoom, x_min, x_max, y_min, y_max)
        if fond is None:
            return None
        base = fond.crop((
            int(px0 - x_min * TUILE), int(py0 - y_min * TUILE),
            int(px0 - x_min * TUILE) + LARGEUR_PX,
            int(py0 - y_min * TUILE) + HAUTEUR_PX,
        ))

        # ── Calque alpha : bande, cercle, lignes ──────────────────
        calque = Image.new("RGBA", (LARGEUR_PX, HAUTEUR_PX), (0, 0, 0, 0))
        d = ImageDraw.Draw(calque)

        def px(lat, lon):
            return _latlon_vers_px(lat, lon, zoom, px0, py0)

        sx, sy = px(lat_s, lon_s)  # pin spot, défini pour les 2 branches
        # Bande rouge : v8 = balayage RÉEL du cône d'ombre FENÊTRÉ TF
        # (±travel/5 s), polygone courbe à bouts plats ; repli v5 =
        # portion rectangulaire orientée azimut qui dessert le cercle.
        if polygone and axe_central:
            d.polygon([px(*p) for p in polygone], fill=BANDE_ROUGE + (90,))
            pts_central = [px(*p) for p in axe_central]
            _ligne_tiretee_points(d, pts_central, CENTRE_ROUGE + (230,),
                                  largeur=3, tiret=14)
        else:
            s_min, s_max = segment
            s_mid, s_dem = (s_min + s_max) / 2.0, (s_max - s_min) / 2.0
            u = (math.sin(math.radians(azimut)), -math.cos(math.radians(azimut)))
            n_b = (-u[1], u[0])  # normale : vers l'est de la trace
            largeur_px = max(6, int(demi_bande_km * 2.0 * 1000.0 / mpp))
            demi_long_px = s_dem * 1000.0 / mpp
            ue, un = math.sin(math.radians(azimut)), math.cos(math.radians(azimut))
            lat_c = lat_s + (s_mid * un) / 110.574
            lon_c = lon_s + (s_mid * ue) / (111.320 * math.cos(math.radians(lat_moy)))
            c = px(lat_c, lon_c)
            p1 = (c[0] - u[0] * demi_long_px - n_b[0] * largeur_px / 2,
                  c[1] - u[1] * demi_long_px - n_b[1] * largeur_px / 2)
            p2 = (c[0] + u[0] * demi_long_px - n_b[0] * largeur_px / 2,
                  c[1] + u[1] * demi_long_px - n_b[1] * largeur_px / 2)
            p3 = (c[0] + u[0] * demi_long_px + n_b[0] * largeur_px / 2,
                  c[1] + u[1] * demi_long_px + n_b[1] * largeur_px / 2)
            p4 = (c[0] - u[0] * demi_long_px + n_b[0] * largeur_px / 2,
                  c[1] - u[1] * demi_long_px + n_b[1] * largeur_px / 2)
            d.polygon([p1, p2, p3, p4], fill=BANDE_ROUGE + (90,))
            a = (c[0] - u[0] * demi_long_px, c[1] - u[1] * demi_long_px)
            b = (c[0] + u[0] * demi_long_px, c[1] + u[1] * demi_long_px)
            _ligne_tiretee(d, a, b, CENTRE_ROUGE + (230,), largeur=3, tiret=14)

        # Cercle des 50 km pointillé autour du point d'attache le plus proche
        ax, ay = px(infos["latitude"], infos["longitude"])
        rayon_px = cercle_km * 1000.0 / mpp
        _cercle_tirete(d, (ax, ay), rayon_px, VERT_CERCLE + (220,), largeur=3)

        # Marqueurs : spot optimal (bleu), point le plus proche (orange),
        # points d'attache (rouge). Retour 07/10 : afficher les DEUX
        # points sur la bande — le pic mesuré ET le trajet minimal.
        # Retour 16/10 : côté TEXTES, plus aucun chevauchement —
        #   1) si les pins orange et bleu se superposent (< 26 px), on
        #      n'affiche PLUS les deux : un seul pin (celui le plus
        #      proche du lieu), l'autre disparaît (demande explicite :
        #      « si les points se superposent, ce n'est pas grave, tu
        #      n'affiche pas les deux c'est tout ») ;
        #   2) les labels sont posés un par un en évitant les rectangles
        #      déjà occupés (décalage à droite puis à gauche).
        pins: list[tuple[float, float, tuple, str]] = []
        proche = point_plus_proche(fiche)
        dist_bos = None
        if proche:
            px_p, py_p = px(proche["lat"], proche["lon"])
            dist_bos = math.hypot(px_p - sx, py_p - sy)
            if dist_bos >= 26.0:
                pins.append((px_p, py_p, ORANGE_PROCHE + (255,), "Le plus proche"))
            # sinon : superposés → le pin orange est DÉSASSÉ (le bleu
            # « Spot optimal » suffit à lui seul).
        # (le pin bleu est dessiné après, pour rester au-dessus)

        # Anti-chevauchement des étiquettes : une zone prise est un
        # rectangle (x, y, w, h) ; on essaie à droite puis à gauche du
        # pin, sinon on décale verticalement. Simple, robuste, PIL.
        zones: list[tuple[float, float, float, float]] = []

        def _placer_label(x, y, texte):
            police_ = _charger_polices()
            from PIL import ImageDraw as _ID

            wd = _ID.Draw(Image.new("RGBA", (1, 1)))
            w = wd.textlength(texte, font=police_)
            h = 18
            for dx_off, dy_off in ((x + 14, y - h), (x + 14, y + 4),
                                   (x - w - 14, y - h), (x - w - 14, y + 4),
                                   (x + 14, y + 14), (x - w - 14, y - 20)):
                rx0, ry0 = dx_off, dy_off
                rx1, ry1 = rx0 + w, ry0 + h
                if all(rx1 < zx0 or rx0 > zx1 or ry1 < zy0 or ry0 > zy1
                       for zx0, zy0, zx1, zy1 in zones):
                    zones.append((rx0, ry0, rx1, ry1))
                    return rx0, ry0
            zones.append((x + 14, y - h, x + 14 + w, y))
            return x + 14, y - h

        for cx, cy, coul, lab in pins:
            lx_, ly_ = _placer_label(cx, cy, lab)
            _pin(d, cx, cy, coul, "proche")
            d.text((lx_, ly_), lab, fill=GRIS_TEXTE + (255,),
                   font=_charger_polices(), stroke_width=2,
                   stroke_fill=(255, 255, 255, 230))

        # Étiquettes des points d'attache (rouges) : même anti-chevauchement
        for cle in distances:
            i = cfg.LIEUX[cle]
            lx, ly = px(i["latitude"], i["longitude"])
            lab = i.get("nom", cle)
            lx_, ly_ = _placer_label(lx, ly, lab)
            _pin(d, lx, ly, ROUGE_ATTACHES + (255,), "attache")
            d.text((lx_, ly_), lab, fill=GRIS_TEXTE + (255,),
                   font=_charger_polices(), stroke_width=2,
                   stroke_fill=(255, 255, 255, 230))

        # Pin bleu « Spot optimal » en dernier (au-dessus des autres, label protégé)
        lbl_spot_x, lbl_spot_y = _placer_label(sx, sy, "Spot optimal")
        _pin(d, sx, sy, BLEU_SPOT + (255,), "spot")
        d.text((lbl_spot_x, lbl_spot_y), "Spot optimal", fill=GRIS_TEXTE + (255,),
               font=_charger_polices(), stroke_width=2, stroke_fill=(255, 255, 255, 230))

        image = Image.alpha_composite(base.convert("RGBA"), calque)

        # ── Habillage : cadre + légende ───────────────────────────
        dr = ImageDraw.Draw(image)
        dr.rectangle([0, 0, LARGEUR_PX - 1, HAUTEUR_PX - 1], outline=(60, 60, 60, 255), width=2)
        _legende(image, cle_proche)

        buf = io.BytesIO()
        image.convert("RGB").save(buf, "PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        logger.exception("Carte de transit impossible (non bloquant)")
        return None


def _ligne_tiretee(d, a, b, couleur, largeur=3, tiret=14):
    """Ligne tiretée PIL (segment par segment)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    dist = math.hypot(dx, dy)
    if dist == 0:
        return
    ux, uy = dx / dist, dy / dist
    t = 0.0
    while t < dist:
        t2 = min(t + tiret, dist)
        d.line([(a[0] + ux * t, a[1] + uy * t),
                (a[0] + ux * t2, a[1] + uy * t2)], fill=couleur, width=largeur)
        t += tiret * 2


def _cercle_tirete(d, centre, rayon_px, couleur, largeur=3, arcs=64):
    """Cercle pointillé (arcs alternés)."""
    if rayon_px <= 0 or rayon_px > 5000:
        return
    for i in range(arcs):
        if i % 2:
            continue
        a1 = 360.0 * i / arcs
        a2 = 360.0 * (i + 1) / arcs
        d.arc(
            [centre[0] - rayon_px, centre[1] - rayon_px,
             centre[0] + rayon_px, centre[1] + rayon_px],
            start=a1, end=a2, fill=couleur, width=largeur,
        )


def _pin(d, x, y, couleur, genre, label=None):
    """Marqueur : cercle blanc bordé + point coloré (style sobre).
    (Les labels ne sont plus posés ici : voir l'anti-chevauchement de
    dessiner_carte_transit, retour 16/10.)"""
    r = 9
    d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 255), outline=couleur, width=3)
    r2 = 4
    d.ellipse([x - r2, y - r2, x + r2, y + r2], fill=couleur)


def _lignes_legende(cle_proche):
    """Légende de la carte. Retour 07/10 : la largeur de la bande a
    QUITTÉ la légende (elle est déjà dans le message) — seul le cercle
    des 50 km reste."""
    rayon = cfg.LIEUX[cle_proche].get("rayon_km", 50)
    return [
        f"Cercle = {rayon:.0f} km autour de "
        f"{cfg.LIEUX[cle_proche].get('nom', cle_proche)}"
    ]


def _legende(image, cle_proche):
    """Étiquettes directement sur la carte (pas de bandeau opaque)."""
    from PIL import ImageDraw

    dr = ImageDraw.Draw(image, "RGBA")
    police = _charger_polices()
    lignes = _lignes_legende(cle_proche)
    h = 16 + 30 * len(lignes)
    dr.rectangle([10, HAUTEUR_PX - h - 10, 10 + 560, HAUTEUR_PX - 10],
                 fill=(255, 255, 255, 215), outline=(80, 80, 80, 255), width=1)
    y = HAUTEUR_PX - h + 6
    for l in lignes:
        dr.text((22, y), l, fill=GRIS_TEXTE + (255,), font=police)
        y += 30


def _ligne_tiretee_points(d, points, couleur, largeur=3, tiret=14):
    """Ligne tiretée POLYLIGNE (v6 : la centrale du balayage est courbe)."""
    for i in range(len(points) - 1):
        _ligne_tiretee(d, points[i], points[i + 1], couleur,
                       largeur=largeur, tiret=tiret)
