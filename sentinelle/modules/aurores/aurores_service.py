"""
📡 SENTINELLE SPATIALE — Module MÉTÉO SPATIALE / AURORES (2.4)

Source : NOAA SWPC (sans clé) :
  - Kp prévu (forecast 3h) : alerte si Kp ≥ 7 (specs 4.9) → visibilité France
  - Rayons X GOES : éruptions au-dessus du PLANCHER D'ALERTE (demande
    05/11 : C5 — le plancher C1 de la demande 03/11 transformait le
    fond C actif en avalanche d'alertes sans intérêt) ; classes A-D
    jamais alertées
Anti-spam impératif (specs 4.9) : UNE alerte par épisode de tempête.
Éruptions (demande 19/11) : AUCUN message pendant la montée. On attend
que le MAXIMUM soit clairement visible — la courbe redescend — puis on
envoie UNE SEULE alerte avec la classe de ce maximum (machine à états
`gerer_eruption`, état BDD `swpc_eruption`). Aucun message n'est édité.
Deux éruptions DISTINCTES dans une même période ≥ C5 (creux profond
puis remontée, ex. M2.4 → M1.1 du 19/11) ont chacune leur alerte ; un
simple rebond local reste verrouillé par la clé du pic et l'état BDD.
Au redémarrage, l'état est réconcilié avec les événements BDD : un
event absent invalide le verrou, et un ancien pic sorti de la fenêtre
GOES ne bloque pas le pic suivant.
L'ancien comportement (alerte à chaque pic glissant, puis édition du
message de début) spamait ou modifiait #aurores pendant l'éruption.
Vent solaire rapide (demande 13/11) : alerte DIRECTE dès que la vitesse
ACE SWEPAM atteint 600 km/s, avec hystérésis (retour sous 550 km/s
pendant 30 min) et UN SEUL message privé par épisode.
"""

import hashlib
import logging
import math
import re
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import aurora_embed
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core.skyfield_engine import get_lieu
from sentinelle.utils.time_utils import formater_date_fr_long, vers_paris

logger = logging.getLogger(__name__)

KP_FORECAST_URL = (
    "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"
)
KP_1MIN_URL = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"
XRAYS_URL = "https://services.swpc.noaa.gov/json/goes/primary/xrays-6-hour.json"
SWEPAM_URL = "https://services.swpc.noaa.gov/text/ace-swepam.txt"
ACE_MAG_URL = "https://services.swpc.noaa.gov/text/ace-magnetometer.txt"
SWPC_ALERTS_URL = "https://services.swpc.noaa.gov/products/alerts.json"
SWPC_3DAY_URL = "https://services.swpc.noaa.gov/text/3-day-forecast.txt"
#: Prévision géographique OVATION : grille 1° de valeurs 0-100 issues du
#: modèle empirique d'INTENSITÉ. NOAA documente qu'une probabilité de
#: visibilité peut en être DÉRIVÉE par relation linéaire ; ce n'est ni une
#: observation locale, ni une probabilité calibrée d'observation au sol.
#: Cadence réelle : 5 min ; horizon : 30-90 min après l'observation L1.
OVATION_URL = "https://services.swpc.noaa.gov/json/ovation_aurora_latest.json"
#: Politique de fraîcheur conservatrice : le produit est régénéré toutes
#: les 5 min et vise un instant FUTUR. Une prévision dont l'échéance est
#: dépassée de plus de 5 min n'est plus une estimation actuelle ; une
#: observation de plus de 3 h ou une échéance à plus de 2 h est incohérente.
OVATION_RETARD_MAX_MIN = 5
OVATION_OBSERVATION_MAX_H = 3
OVATION_HORIZON_MAX_H = 2
OVATION_DERIVE_MAX_MIN = 5  # tolérance d'horloge sur l'heure d'observation
#: Écart maximal observation → échéance. NOAA documente un horizon typique
#: de 30-90 min, mais ne garantit pas le même horizon pour toutes les
#: prévisions : 2 h est un garde-fou de cohérence, pas une durée de validité.
OVATION_ECART_MAX_MIN = 120
#: Une mesure Kp plus ancienne que cette borne n'est plus « actuelle » :
#: l'utiliser pour ouvrir/clore un épisode reviendrait à annoncer du présent
#: avec du passé. En cas de périmètre, on ne clôt pas l'épisode.
KP_OBS_FRAICHEUR_MIN = 30
PROTONS_URL = (
    "https://services.swpc.noaa.gov/json/goes/primary/integral-protons-1-day.json"
)

# Images pédagogiques NASA/SDO : la couronne (193 Å) pour une signature
# de choc/CME, la chromosphère (304 Å) pour une émission radio de type IV.
# URLs publiques vérifiées le 14/11 ; jamais bloquantes pour l'envoi.
IMAGE_SDO_AIA_193 = (
    "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_0193.jpg"
)
IMAGE_SDO_AIA_304 = (
    "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_0304.jpg"
)

#: État de l'amorçage du relais d'alertes : la PREMIÈRE exécution marque
#: tout le stock courant comme déjà vu (sinon les 68 alertes historiques
#: de `alerts.json` partiraient d'un coup dans #aurores).
SWPC_ALERTES_STATE = "swpc_alerts"
SWPC_ALERTES_MAX_VUS = 400

# ── Détection directe des protons S1+ (demande 13/11) ────────────
# Secours si `alerts.json` ne publie pas d'ALTP. NOAA définit S1 à
# 10 pfu pour les protons >= 10 MeV ; on ferme l'épisode sous 5 pfu
# pendant 30 min pour éviter le spam autour du seuil.
PROTONS_SEUIL_PFU = 10.0
PROTONS_RETOMBE_PFU = 5.0
PROTONS_RETOMBE_MIN = 30
PROTONS_STATE_MODULE = "swpc_protons"

KP_SEUIL = float(config.SEUILS.get("aurores_kp_min", 7))  # specs 4.9
# Retour URGENT 10/10 (épisode Kp 7 réel non alerté) : le module ne
# regardait que le FORECAST — le Kp OBSERVÉ (1-min) est ajouté, et le
# seuil observé est abaissé à 6 : au pic observé, il est déjà trop tard
# pour prévenir, chaque minute compte (les specs 4.9 visaient la
# prévention, pas le constat).
KP_SEUIL_OBSERVE = float(config.SEUILS.get("aurores_kp_min_observe", 6))
# Définitions NOAA du canal GOES (0.1-0.8 nm) — ce sont des ÉTIQUETTES,
# NE JAMAIS les modifier : elles disent de quelle CLASSE parle l'embed.
SEUIL_CLASSE_X = 1e-4  # W/m² — definition NOAA : classe X dès 1e-4
SEUIL_CLASSE_M = 1e-5   # W/m² — definition NOAA : classe M dès 1e-5
CLASSE_C_W_M2 = 1e-6    # W/m² — definition NOAA : classe C dès 1e-6
# Retour 10/10 : les éruptions M5+ (≈ R2 NOAA) précèdent souvent les
# gros épisodes — alertées aussi. Demande 03/11 : plancher C1 (TOUTES
# les M ET TOUTES les C) — IMMEUTABLEMENT RÉVISÉE le 05/11 : le fond C
# actif produit plusieurs C1-C4 par jour (nuit réelle 04→05/11: C1.1,
# C1.2, C1.3, C1.0… tous postés) et SpaceWeatherLive ne les référence
# même pas. Demande 05/11 : PLANCHER D'ALERTE = C5 (5e-6 W/m²).
SEUIL_PLANCHER = 5e-6   # W/m² — plancher d'ALERTE des éruptions (C5)
# Alerte maximale : TOUS les paramètres coïncident (demande 10/10).
# Coïncidence = Kp observé ≥ 6 ET Bz ≤ −10 nT (nord répulsif renversé)
# ET vitesse vent ≥ 600 km/s (choc/CME en approche).
SEUIL_BZ_NT = -10.0
SEUIL_VITESSE_KMS = 600.0

# ── Alerte directe de VENT SOLAIRE RAPIDE (demande 13/11) ────────
# ACE SWEPAM est déjà interrogé pour la coïncidence ; on réutilise sa
# mesure sans requête supplémentaire. Un seul message à l'ouverture de
# l'épisode : tant que la vitesse reste au-dessus du seuil BAS, aucun
# nouveau message. Il faut 30 min sous ce seuil bas pour réarmer.
VENT_RAPIDE_SEUIL_KMS = float(
    config.SEUILS.get("aurores_vent_rapide_kms", SEUIL_VITESSE_KMS)
)
VENT_RAPIDE_HYSTERESIS_KMS = float(
    config.SEUILS.get("aurores_vent_rapide_hysteresis_kms", 50)
)
VENT_RAPIDE_SEUIL_BAS_KMS = max(
    0.0, VENT_RAPIDE_SEUIL_KMS - VENT_RAPIDE_HYSTERESIS_KMS
)
VENT_RAPIDE_RETOMBE_MIN = int(
    config.SEUILS.get("aurores_vent_rapide_retombe_min", 30)
)
VENT_RAPIDE_STATE_MODULE = "swpc_vent_rapide"

# Échelle NOAA G COMPLÈTE (noaa-scales-explanation : G1=Kp5 … G5=Kp9).
# Fix 10/10 : l'ancienne table commençait à Kp 7 → un Kp 6,67 retombait
# sur G5 « extrême » (faute grave !). Aucune table ne convertit Kp en
# visibilité locale : c'est le rôle documenté d'OVATION, pas du Kp.
G_SCALE = {
    5: "G1 (mineure)",
    6: "G2 (modérée)",
    7: "G3 (forte)",
    8: "G4 (sévère)",
    9: "G5 (extrême)",
}
FENETRE_FORECAST_H = 48  # on regarde les 48 prochaines heures prédites

# ── Suivi d'épisode (machine à états, retour 10/10 soir) ─────────
# Le Kp est mesuré en 1-min mais se lit par BUCKETS de 3 h (NOAA :
# « 3-hour planetary Kp ») : le pic est atteint en ~3 h, puis l'orage
# redescend. Le suivi suit le CYCLE NOAA :
#   ALERTE   : premier bucket observé ≥ seuil (Kp ≥ 5 = G1, début d'orage
#              au sens NOAA) → alerte d'ouverture ; rappel si le niveau G
#              monte (G1→G3 par ex.), pas si égal ;
#   SUIVI    : rappel horaire tant que le bucket courant reste ≥ seuil
#              (embed « épisode en cours », valeur Kp fraîche) ;
#   RETOMBÉE : Kp < 5 pendant 1 h (EPISODE_RETOMBE_MIN) → embed de
#              clôture avec récap du pic atteint et de la durée totale.
#              Retour 08/11 : les 2 buckets de 3 h (6 h de calme)
#              faisaient arriver la fin 6 h après la retombée — trop
#              tard ; 1 h suffit à écarter un creux passager du Kp 1-min.
# Persistance : table source_state, module 'swpc_episode'.
EPISODE_SEUIL_KPMIN = 5.0      # G1 = début d'orage au sens NOAA
EPISODE_RETOMBE_MIN = 60       # 1 h sous le seuil = épisode fermé
EPISODE_RAPPEL_MIN = 60        # rappel « en cours » toutes les heures


# ══════════════════════════════════════════════════════════════════
# Sources externes
# ══════════════════════════════════════════════════════════════════

def fetch_kp_forecast(timeout: int = 30) -> list[dict]:
    """Entrées Kp PRÉVUES dans les 48 prochaines heures (forecast SWPC).

    Passe par le parseur robuste SWPC : ce flux est petit, mais une
    réponse tronquée pendant une régénération ne doit pas transformer
    une prévision manquante en plantage du module entier.
    """
    rows = _requete_flux_json_robuste(
        KP_FORECAST_URL, timeout=timeout, label="Kp forecast", max_rows=None,
    )

    now = datetime.now(timezone.utc)
    futures = []
    for r in rows:
        if r.get("observed") == "observed":
            continue  # on alerte sur le PRÉVU, pas l'observé
        try:
            t = datetime.fromisoformat(r.get("time_tag")).replace(tzinfo=timezone.utc)
            kp = float(r.get("kp"))
        except (ValueError, TypeError):
            continue
        if now <= t <= now + timedelta(hours=FENETRE_FORECAST_H):
            futures.append({"time_tag": t, "kp": kp})
    return futures


def fetch_xrays(timeout: int = 30) -> list[dict]:
    """Mesures GOES du canal long 0.1-0.8 nm (celui des classes A-B-C-M-X).

    Retour 11/10 : le flux casse 1-2 fois/jour avec des erreurs JSON
    DIFFÉRENTES à des positions voisines (~160k) : SWPC RÉGÉNÈRE le
    fichier pendant des épisodes M actifs et la réponse téléchargée
    est parfois TRONCHÉE/mélangée ( réponse écrite en même temps qu'elle
    est lue). Trois défenses :
      1. complétude : le JSON doit se terminer par '] ' — sinon retry
      2. raw_decode : un 'Extra data' éventuel n'est plus fatal (on
         décode le premier objet valide)
      3. retry x2 espacé de 45 s : le fichier se stabilise en < 1 min

    FIX 13/10 (plantage réel en prod : « '>' not supported between
    instances of 'str' and 'datetime.datetime' » à chaque cycle avec
    curseur) : la refactorisation du 11/10 renvoyait les lignes JSON
    BRUTES — sans le filtre canal ni la conversion datetime/float — et
    detecter_eruption_x comparait un time_tag CHAÎNE à un curseur
    datetime. Le parse est RÉTABLI ICI, en aval du fetch robuste : les
    défenses réseau du 11/10 sont conservées, les mesures repartent
    normalisées comme avant.
    """
    lignes = _requete_flux_json_robuste(
        XRAYS_URL, timeout=timeout, label="X-rays",
    )
    mesures = []
    for r in lignes:
        if r.get("energy") != "0.1-0.8nm":
            continue
        try:
            t = datetime.fromisoformat(r["time_tag"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            continue
        mesures.append({"time_tag": t, "flux": float(r.get("flux") or 0)})
    return mesures


def fetch_protons_goes(timeout: int = 30) -> dict | None:
    """Flux GOES des protons >= 10 MeV le plus récent (pfu).

    Source : `integral-protons-1-day.json`, déjà sur l'hôte SWPC. Le flux
    `>= 10 MeV` est celui de l'échelle NOAA S1-S5 (S1 = 10 pfu).
    `None` si la fenêtre ne contient aucune mesure exploitable.
    """
    lignes = _requete_flux_json_robuste(
        PROTONS_URL, timeout=timeout, label="protons GOES",
    )
    mesures = []
    for ligne in lignes:
        if str(ligne.get("energy") or "").strip() != ">=10 MeV":
            continue
        try:
            t = datetime.fromisoformat(
                str(ligne["time_tag"]).replace("Z", "+00:00")
            )
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            flux = float(ligne.get("flux"))
        except (KeyError, TypeError, ValueError):
            continue
        mesures.append({
            "time_tag": t,
            "flux_pfu": flux,
            "satellite": ligne.get("satellite"),
        })
    if not mesures:
        return None
    dernier = max(m["time_tag"] for m in mesures)
    recents = [m for m in mesures if m["time_tag"] == dernier]
    retenu = max(recents, key=lambda m: m["flux_pfu"])
    return retenu


#: Lignes d'un flux x-rays conservées après parse (les plus récentes).
#: Le module n'utilise que ~2 h glissantes : garder tout le 6-h ferait
#: 700+ dict pour rien. La fenêtre d'analyse (détection des éruptions
#: M/X puis C — demande 03/11) est 1 h.
XRAYS_MAX_MESURES = 300

#: Kp 1-min : 600 lignes couvrent largement la fenêtre de 6 h (360 min).
KP_1MIN_MAX_MESURES = 600


def _requete_flux_json_robuste(url: str, *, timeout: int = 30, label: str,
                               tentatives: int = 3,
                               pause_s: int = 45,
                               max_rows: int | None = XRAYS_MAX_MESURES) -> list[dict]:
    """GET + parse JSON défendu contre les réponses tronquées/mélangées
    de SWPC (voir fetch_xrays). Lève requests.RequestException si le
    réseau est KO aprés toutes les tentatives — c'est le contrat
    attendu du module (retry superviseur en aval).
    """
    import json as _json
    import time as _time

    dernier_pb = "inconnu"
    for essai in range(1, tentatives + 1):
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        raw = resp.text
        try:
            # Défense 2 : raw_decode survit à un 'Extra data' — on prend
            # le PREMIER parse valide du buffer en ignorant toute queue.
            rows, _fin = _json.JSONDecoder().raw_decode(raw.strip())
            # Défense bis : un tableau vide ne dit rien de la troncature
            # (SWPC peut servir [] en pleine régénération) → traité par
            # la boucle : un flux réellement vide a des lignes derrière.
            if not isinstance(rows, list):
                raise ValueError(f"{label}: JSON pas un tableau ({type(rows).__name__})")
            del raw
            return rows if max_rows is None else rows[-max_rows:]
        except (_json.JSONDecodeError, ValueError) as exc:
            dernier_pb = (
                f"{exc} (fin du buffer={raw[-1:]!r}, longueur={len(raw)})"
            )
            # Défense 1 : une réponse SAIN se termine par ']' (tableau).
            # Une fin autre = troncature réseau → retry. Un parse KO alors
            # que la fin est nette ('Extra data' sur une fin ']') peut
            # aussi être un mélange de deux fichiers → le raw_decode ne
            # devrait pas en produire : fallback retry quand même.
            if essai < tentatives:
                logger.warning(
                    "SWPC %s : réponse imparfaite (%d/%d) — %s",
                    label, essai, tentatives, dernier_pb,
                )
                _time.sleep(pause_s)
                continue
            raise requests.RequestException(
                f"SWPC {label} illisible apres {tentatives} essais : {dernier_pb}"
            ) from exc
    raise requests.RequestException(
        f"SWPC {label} illisible apres {tentatives} essais : {dernier_pb}"
    )


def fetch_kp_observe(timeout: int = 30, heures: float = 6.0) -> list[dict]:
    """Kp OBSERVÉ/estimé (grille 1-min SWPC) sur les dernières heures.

    Retour URGENT 10/10 : le module ne regardait que le FORECAST alors
    que l'épisode réel en cours n'était jamais alerté.
    Retour 11/10 (graphe Kp) : fenêtre 6 h par défaut — la machine à
    états n'utilise que les 3 premières heures (identique), le graphe
    restitue TOUTE la fenêtre. Une réponse KO réduit à 3 h (la donnée
    1-min SWPC est périodiquement régénérée — le même bug de troncature
    que xrays, cf. _requete_flux_json_robuste).
    """
    # Le flux 1-min est régénéré par SWPC : même troncature que X-rays.
    # Le parseur robuste retente, puis lève RequestException — attrapée
    # par run_aurores qui continue le cycle avec kp_obs=[] au lieu de
    # laisser un JSONDecodeError tuer le module (crash réel 13/11).
    rows = _requete_flux_json_robuste(
        KP_1MIN_URL, timeout=timeout, label="Kp 1-min",
        max_rows=KP_1MIN_MAX_MESURES,
    )
    now = datetime.now(timezone.utc)
    sorties = []
    for r in rows:
        try:
            t = datetime.fromisoformat(r["time_tag"].replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            kp = float(r.get("estimated_kp"))
        except (ValueError, KeyError, TypeError):
            continue
        if now - timedelta(hours=heures) <= t <= now:
            sorties.append({"time_tag": t, "kp": kp})
    return sorties


def _parse_iso_utc(valeur: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t


def _cellule_ovation_valeur(valeur) -> float | None:
    """Valeur de cellule OVATION valide (0-100) ou None.

    Le JSON officiel ne documente pas une valeur négative ni > 100. On
    REJETTE ces cellules au lieu de les écraser à 0/100 : un clamp
    fabriquerait une probabilité que la source n'a pas fournie.
    """
    try:
        nombre = float(valeur)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(nombre) or not 0.0 <= nombre <= 100.0:
        return None
    return nombre


def _cellule_ovation_coordonnees(lon, lat) -> tuple[int, int] | None:
    """Coordonnées entières de la grille 1°, ou None si hors contrat.

    La grille NOAA actuelle est 0-359° en longitude et -90..90° en
    latitude. Les longitudes négatives (-180..-1) sont acceptées comme
    variante explicite et ramenées dans 0-359° ; une valeur 360 ou 999
    n'est PAS une cellule valide et ne doit jamais retomber sur 0/279
    par un modulo silencieux.
    """
    try:
        lon_f = float(lon)
        lat_f = float(lat)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lon_f) or not math.isfinite(lat_f):
        return None
    if lon_f != int(lon_f) or lat_f != int(lat_f):
        return None
    lon_i, lat_i = int(lon_f), int(lat_f)
    if not -180 <= lon_i <= 359 or not -90 <= lat_i <= 90:
        return None
    return lon_i % 360, lat_i


def _fraicheur_ovation(
    observation: datetime | None, prevision: datetime | None, now: datetime,
) -> tuple[bool, str]:
    """Politique de fraîcheur OVATION, séparée des valeurs de la grille.

    On ne confond pas l'horizon de prévision (30-90 min) avec une durée
    de validité après l'heure cible. Une prévision ciblée dans le passé
    n'est affichée que pendant la tolérance d'une cadence (5 min) ;
    au-delà, elle est ignorée. Aucune heure de production n'est fournie
    par ce JSON : elle reste explicitement inconnue.
    """
    if observation is None or prevision is None:
        return False, "heures d'observation ou de prévision absentes"
    if observation > now + timedelta(minutes=OVATION_DERIVE_MAX_MIN):
        return False, "heure d'observation dans le futur (horloge incohérente)"
    if observation < now - timedelta(hours=OVATION_OBSERVATION_MAX_H):
        return False, "observation du vent solaire trop ancienne"
    if prevision < observation:
        return False, "heure de prévision antérieure à l'observation"
    if prevision > now + timedelta(hours=OVATION_HORIZON_MAX_H):
        return False, "échéance de prévision trop lointaine ou incohérente"
    if prevision - observation > timedelta(minutes=OVATION_ECART_MAX_MIN):
        return False, "écart observation/prévision incohérent (plus de 2 h)"
    if prevision < now - timedelta(minutes=OVATION_RETARD_MAX_MIN):
        return False, "échéance de prévision dépassée"
    return True, "prévision récente et cohérente"


def fetch_ovation(timeout: int = 30) -> dict | None:
    """Prévision géographique OVATION (grille 1°), sans clé.

    Le produit officiel « Aurora - 30 Minute Forecast » fournit une grille
    de valeurs 0-100 à 1° de résolution. NOAA le décrit comme un modèle
    d'INTENSITÉ ; la probabilité de visibilité en est dérivée par une
    relation empirique. On ne fabrique aucune probabilité à partir du Kp :
    on lit uniquement la cellule la plus proche de chaque lieu configuré.
    Une réponse absente, tronquée, incohérente ou sans horodatage est une
    indisponibilité, jamais un zéro.
    """
    try:
        reponse = requests.get(OVATION_URL, timeout=timeout)
        reponse.raise_for_status()
        donnees = reponse.json()
        coordonnees = donnees.get("coordinates")
        if not isinstance(coordonnees, list) or not coordonnees:
            return None
        grille = {}
        for cellule in coordonnees:
            try:
                lon, lat, valeur = cellule
            except (TypeError, ValueError):
                continue
            coord = _cellule_ovation_coordonnees(lon, lat)
            val = _cellule_ovation_valeur(valeur)
            if coord is None or val is None:
                continue
            grille[coord] = val
        if not grille:
            return None
    except Exception as exc:  # réseau, JSON, structure : jamais bloquant
        logger.warning("OVATION indisponible : %s", exc)
        return None

    observation = _parse_iso_utc(donnees.get("Observation Time"))
    prevision = _parse_iso_utc(donnees.get("Forecast Time"))
    now = datetime.now(timezone.utc)
    frais, motif = _fraicheur_ovation(observation, prevision, now)
    lieux = {}
    for cle in config.LIEUX:
        try:
            lieu = get_lieu(cle)
            lon = int(round(lieu.longitude.degrees)) % 360
            lat = int(round(lieu.latitude.degrees))
            probabilite = grille.get((lon, lat))
        except Exception:
            probabilite = None
            lon = lat = None
        if probabilite is not None:
            lieux[cle] = {
                "nom": NOMS_LIEUX_OVATION.get(cle, cle),
                "probabilite_pct": round(probabilite, 1),
                "lat": lat,
                "lon": lon,
            }
    return {
        "observation_time": observation,
        "forecast_time": prevision,
        "production_time": None,
        "production_time_disponible": False,
        "frais": frais,
        "motif": motif,
        "lieux": lieux,
    }


NOMS_LIEUX_OVATION = {
    "site_alpha": "Site Alpha",
    "site_beta": "Site Beta",
}


def _parse_ace(texte: str, valeurs: dict[str, int]) -> list[dict]:
    """Parseur commun des fichiers texte ACE (colonnes fixes : 0-3 =
    date/heure, 4-5 = julian/milliseconds, 6 = code statut : 0 = valide).
    valeurs = {nom: index_colonne}. Ne garde que les 90 dernières
    minutes."""
    now = datetime.now(timezone.utc)
    sorties = []
    for ligne in texte.splitlines():
        cols = ligne.split()
        if len(cols) < 8:
            continue
        try:
            hhmm = cols[3]
            t = datetime(int(cols[0]), int(cols[1]), int(cols[2]),
                         int(hhmm[:2]), int(hhmm[2:4]), tzinfo=timezone.utc)
            if int(cols[6]) != 0 or t < now - timedelta(minutes=90):
                continue
            m = {"time_tag": t}
            for nom, idx in valeurs.items():
                m[nom] = float(cols[idx])
            sorties.append(m)
        except (ValueError, IndexError):
            continue
    return sorties


def fetch_vent_solaire(timeout: int = 30) -> dict | None:
    """Médianes des 15 dernières minutes : vitesse (ACE SWEPAM col 8)
    et Bz/Bt (ACE MAG cols 8/9, GSM).

    None seulement si SWEPAM est muet : la vitesse suffit à l'alerte
    directe de vent rapide. Si MAG est muet, `bz_nt`/`bt_nt` valent
    None et l'alerte maximale Kp+Bz+vitesse reste simplement inactive.
    """
    try:
        sw = _parse_ace(requests.get(SWEPAM_URL, timeout=timeout).text,
                        {"vitesse": 8})
    except (requests.RequestException, ValueError, IndexError) as e:
        logger.warning("Vent solaire ACE SWEPAM indisponible : %s", e)
        return None
    if not sw:
        return None
    sw = sorted(sw, key=lambda m: m["time_tag"])[-15:]
    vit = sorted(m["vitesse"] for m in sw)[len(sw) // 2]

    mag = []
    try:
        mag = _parse_ace(requests.get(ACE_MAG_URL, timeout=timeout).text,
                         {"bz_gsm": 8, "bt": 9})
    except (requests.RequestException, ValueError, IndexError) as e:
        logger.warning("Vent solaire ACE MAG indisponible (vitesse seule) : %s", e)

    bz = bt = None
    time_tag = sw[-1]["time_tag"]
    if mag:
        mag = sorted(mag, key=lambda m: m["time_tag"])[-15:]
        bz = sorted(m["bz_gsm"] for m in mag)[len(mag) // 2]
        bt = sorted(m["bt"] for m in mag)[len(mag) // 2]
        time_tag = min(time_tag, mag[-1]["time_tag"])

    return {"vitesse_kms": vit, "bz_nt": bz, "bt_nt": bt,
            "time_tag": time_tag}


def fetch_swpc_alerts(timeout: int = 30) -> list[dict]:
    """Alertes officielles SWPC (produits `alerts.json`).

    Source fiable et sans clé : elle contient TOUS les produits d'alerte
    SWPC (Kp, électrons, radiation, blackout radio, Type II, burst 10 cm,
    veilles géomagnétiques…). On réutilise le parseur JSON défendu du
    module : une réponse tronquée pendant une régénération SWPC ne doit
    pas faire tomber le cycle.
    """
    lignes = _requete_flux_json_robuste(
        SWPC_ALERTS_URL, timeout=timeout, label="alertes SWPC",
    )
    return [ligne for ligne in lignes if isinstance(ligne, dict)]


def fetch_swpc_forecast(timeout: int = 30) -> str:
    """Prévision 3 jours SWPC (texte brut, utilisée pour les trous coronaux)."""
    resp = requests.get(SWPC_3DAY_URL, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def _date_swpc(valeur) -> datetime:
    """Date d'émission SWPC (naïve UTC dans le flux) → datetime aware."""
    brut = str(valeur or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(brut, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return datetime.now(timezone.utc)


def _cle_alerte_swpc(row: dict, message: str) -> str:
    """Clé stable d'une alerte : produit + numéro de série SWPC.

    Le numéro de série est le discriminant officiel entre deux alertes
    du même produit ; à défaut (produit ancien), on empreinte le contenu
    pour ne jamais confondre deux messages identiques par hasard.
    """
    produit = str(row.get("product_id") or "INCONNU").strip().upper()
    serial = re.search(r"Serial Number:\s*(\d+)", message, re.IGNORECASE)
    if serial:
        identifiant = serial.group(1)
    else:
        empreinte = f"{produit}|{row.get('issue_datetime') or ''}|{message}"
        identifiant = hashlib.sha1(empreinte.encode("utf-8")).hexdigest()[:16]
    produit_propre = re.sub(r"[^A-Z0-9_-]+", "-", produit)
    return f"swpc-{produit_propre}-{identifiant}"


def _type_alerte_swpc(produit: str, message: str) -> str | None:
    """Classe une alerte SWPC, ou retourne None si elle est déjà couverte.

    Les Kp OBSERVÉS (`K05A`…) sont volontairement ignorés : la machine à
    états d'épisode les traite déjà, avec un embed plus riche et un suivi
    horaire. Les Kp < 5 (`K04…`) ne sont pas des alertes. Les alertes
    X-ray sans blackout radio sont couvertes par `gerer_eruption`.
    """
    bas = message.casefold()
    if produit.startswith("K04"):
        return None
    if re.fullmatch(r"K0[5-9]A", produit):
        return None
    if produit == "EF3A" and "continued alert" in bas:
        # Un « CONTINUED ALERT » d'électrons part chaque jour pendant
        # des semaines : le premier message de l'épisode suffit.
        return None
    if produit == "A20F" and not re.search(r"\bG[1-5]\b", message, re.IGNORECASE):
        return None
    if produit.startswith(("XRA", "SUMX", "ALTX", "WARX", "WATX")):
        if "radio blackout" not in bas and not re.search(
                r"\bR[1-5]\b", message, re.IGNORECASE):
            return None  # éruption X-ray déjà couverte par gerer_eruption

    if "radio blackout" in bas or re.search(r"\bR[1-5]\b", message, re.IGNORECASE):
        return "blackout"
    if "radiation storm" in bas or re.search(r"\bS[1-5]\b", message, re.IGNORECASE):
        return "radiation"
    if "electron" in bas:
        return "electrons"
    if "type iv" in bas:
        return "radio_emission"
    if "type ii" in bas:
        return "cme"
    if "10cm radio burst" in bas or "10 cm radio burst" in bas:
        return "radio_burst"
    if "coronal mass ejection" in bas or re.search(r"\bCME\b", message):
        return "cme"
    if "coronal hole" in bas:
        return "coronal_hole"
    if "geomagnetic" in bas or "k-index" in bas:
        return "geomagnetique"
    if "x-ray" in bas or "solar flare" in bas:
        return "flare"
    return "autre"


def _echelle_swpc(message: str) -> str:
    """Échelle NOAA lisible (G1/S2/R1), ou classe GOES (M5.2)."""
    m = re.search(r"Noaa Scale:\s*([GSR][1-5])", message, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m = re.search(r"K-index of\s*(\d)", message, re.IGNORECASE)
    if m:
        kp = int(m.group(1))
        return f"G{kp - 4}" if 5 <= kp <= 9 else f"Kp {kp}"
    m = re.search(r"\b([GSR][1-5])\b", message, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m = re.search(r"\b([CMX]\d+(?:\.\d+)?)\b", message, re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _resume_alerte_swpc(message: str, max_chars: int = 900) -> str:
    """Corps utile du bulletin, sans les en-têtes techniques répétitifs."""
    lignes = []
    for brute in message.replace("\r", "").splitlines():
        ligne = " ".join(brute.split())
        if not ligne:
            continue
        if ligne.startswith(("Space Weather Message Code:",
                              "Serial Number:", "Issue Time:")):
            continue
        if ligne.lower().startswith("noaa space weather scale descriptions"):
            break
        lignes.append(ligne)
    resume = "\n".join(lignes).strip()
    return (resume or "Bulletin SWPC sans détail supplémentaire.")[:max_chars].rstrip()


def _titre_swpc(kind: str, message: str) -> str:
    """Titre d'embed adapté au produit (et à l'action WATCH/WARNING)."""
    if kind == "geomagnetique":
        upper = message.upper()
        if "WATCH" in upper:
            action = "VEILLE"
        elif "WARNING" in upper:
            action = "AVIS"
        elif "ALERT" in upper:
            action = "ALERTE"
        else:
            action = "ACTIVITÉ"
        return f"🧲 {action} GÉOMAGNÉTIQUE"
    if kind == "cme":
        return ("💥 SIGNATURE CME (TYPE II)" if "type ii" in message.casefold()
                else "💥 CME — ÉJECTION SOLAIRE")
    return {
        "radio_emission": "📡 ÉMISSION RADIO TYPE IV — ACTIVITÉ SOLAIRE",
        "blackout": "📻 BLACKOUT RADIO — COUPURE HF",
        "radiation": "☢️ TEMPÊTE DE RADIATION SOLAIRE",
        "electrons": "⚡ FLUX D'ÉLECTRONS ÉLEVÉ",
        "radio_burst": "📡 SURSAUT RADIO 10 CM",
        "flare": "☀️ ÉRUPTION SOLAIRE",
        "coronal_hole": "🕳️ TROU CORONAL — FLUX RAPIDE ATTENDU",
        "autre": "🛰️ ALERTE MÉTÉO SPATIALE",
    }.get(kind, "🛰️ ALERTE MÉTÉO SPATIALE")


def _visibilite_swpc(kind: str, echelle: str) -> str:
    """Conséquence aurores, sans promettre un phénomène non garanti."""
    if kind == "geomagnetique":
        m = re.fullmatch(r"G([1-5])", echelle)
        if m:
            return _situation_globale(min(4 + int(m.group(1)), 9), prevu=None)
        return (
            "Activité géomagnétique signalée : aucune visibilité locale "
            "n'est déduite du niveau G."
        )
    if kind in ("cme", "coronal_hole"):
        return ("Aurores possibles SI l'éjection/le flux atteint la Terre "
                "et SI Bz devient sud")
    if kind == "electrons":
        return "Pas d'aurore directe — risque de charge des satellites"
    if kind == "radiation":
        return "Pas d'aurore directe — risque satellites et radio polaire"
    if kind == "blackout":
        return "Pas d'aurore directe — coupures radio HF côté jour"
    if kind == "radio_burst":
        return "Pas d'aurore directe — interférences radio possibles"
    if kind == "radio_emission":
        return ("Pas d'aurore directe — signal radio à surveiller, "
                "une CME peut être annoncée séparément")
    return "Pas d'impact direct sur les aurores — veille météo spatiale"


def _impact_swpc(kind: str) -> str:
    """Explication en français du phénomène, adaptée au produit."""
    if kind == "geomagnetique":
        return ("La magnétosphère est perturbée : des aurores peuvent "
                "descendre plus bas que d'habitude, surtout si le champ "
                "magnétique interplanétaire s'oriente au sud (Bz négatif).")
    if kind == "cme":
        return ("Une éjection de masse coronale est signalée. Si elle vise "
                "la Terre, elle peut provoquer une tempête géomagnétique "
                "et des aurores 1 à 3 jours plus tard — ce n'est pas garanti.")
    if kind == "coronal_hole":
        return ("Un trou coronal libère un flux de vent solaire rapide. "
                "Les aurores ne sont pas garanties : il faut que le flux "
                "atteigne la Terre et que Bz devienne négatif. Si une "
                "éruption ou une CME s'y ajoute, le risque augmente.")
    if kind == "radiation":
        return ("Les protons énergétiques peuvent perturber les satellites, "
                "les communications polaires et les vols à haute altitude. "
                "Ce n'est pas un phénomène d'aurores direct.")
    if kind == "blackout":
        return ("Une éruption a ionisé la haute atmosphère : des coupures "
                "radio HF sont possibles côté jour. Cela ne produit pas "
                "d'aurores directement.")
    if kind == "electrons":
        return ("Le flux d'électrons énergétiques peut charger les "
                "satellites et provoquer des anomalies. Pas d'aurores "
                "directement liées à ce signal.")
    if kind == "radio_burst":
        return ("Le Soleil émet un sursaut radio ; des interférences sont "
                "possibles sur certaines fréquences. Pas d'aurores directes.")
    if kind == "radio_emission":
        return ("Une émission radio de type IV est un rayonnement continu "
                "produit par des électrons énergétiques piégés dans la "
                "couronne. Elle accompagne parfois une éruption ou une CME, "
                "mais ne prouve pas qu'une éjection vise la Terre. Aucune "
                "aurore n'est attendue directement de ce signal.")
    if kind == "flare":
        return ("L'éruption peut être suivie d'une CME ; la Sentinelle "
                "surveille l'arrivée éventuelle du choc vers la Terre.")
    return ("Phénomène solaire à surveiller : son impact sur les aurores "
            "n'est pas garanti.")


def _moment_debut_swpc(message: str) -> str | None:
    """Heure de début d'un bulletin radio, convertie en heure de Paris.

    SWPC écrit « 2026 Nov 14 2132 UTC » ; on préfère « 14/11/2026 à
    22h32 (heure de Paris) » dans une fiche lue par des humains. Le
    changement d'heure été/hiver est appliqué par `vers_paris`.
    """
    m = re.search(
        r"Begin Time:\s*(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2})(\d{2})\s+UTC",
        message,
        re.IGNORECASE,
    )
    if m:
        mois = _MOIS_SWPC.get(m.group(2).upper())
        if mois:
            try:
                dt = datetime(
                    int(m.group(1)), mois, int(m.group(3)),
                    int(m.group(4)), int(m.group(5)),
                    tzinfo=timezone.utc,
                )
            except ValueError:
                pass
            else:
                paris = vers_paris(dt)
                return (
                    f"{paris:%d/%m/%Y} à {paris:%Hh%M} "
                    "(heure de Paris)"
                )
    m = re.search(r"Begin Time:\s*([^\n]+)", message, re.IGNORECASE)
    if not m:
        return None
    brut = " ".join(m.group(1).split())
    # Repli sur un format SWPC inhabituel : on ne laisse jamais « UTC »
    # dans une fiche publique ou privée.
    return re.sub(r"\s*UTC\b", "", brut, flags=re.IGNORECASE) + " (heure de Paris)"


def _vitesse_swpc(message: str) -> str | None:
    """Vitesse estimée du choc (km/s), si le bulletin la fournit."""
    m = re.search(
        r"(?:Estimate\s+)?Velocity:\s*([\d\s,.]+?)\s*km/s",
        message,
        re.IGNORECASE,
    )
    return " ".join(m.group(1).split()) if m else None


def _description_radio_swpc(type_radio: str, message: str) -> str:
    """Résumé en français d'un Type II/IV, sans le jargon brut du bulletin."""
    moment = _moment_debut_swpc(message)
    debut = f" à **{moment}**" if moment else ""
    if type_radio == "II":
        texte = (
            f"Le SWPC a détecté une **émission radio de type II**{debut}. "
            "C'est la signature d'une onde de choc qui traverse la couronne, "
            "souvent liée à une éruption et à une éjection de masse "
            "coronale (CME)."
        )
        vitesse = _vitesse_swpc(message)
        if vitesse:
            texte += f" Vitesse estimée du choc : **{vitesse} km/s**."
        return texte
    return (
        f"Le SWPC a détecté une **émission radio de type IV**{debut}. "
        "C'est un rayonnement continu produit par des électrons énergétiques "
        "piégés dans la couronne, signe d'une activité solaire intense."
    )


def _explication_radio_swpc(type_radio: str) -> str:
    """Ce que le signal signifie — et ce qu'il ne signifie pas."""
    if type_radio == "II":
        return (
            "Le Type II est le **bruit radio d'une onde de choc**, pas la "
            "CME elle-même. Il aide à repérer qu'une éjection vient peut-être "
            "de partir, mais il ne dit pas si elle vient vers la Terre."
        )
    return (
        "Le Type IV est un **rayonnement radio prolongé** émis par des "
        "électrons piégés dans la couronne. C'est un signe d'activité "
        "solaire intense, pas une mesure de CME ni une alerte aux aurores."
    )


def _suite_radio_swpc(type_radio: str) -> str:
    """Ce qui peut se passer ensuite, sans promettre d'aurores."""
    if type_radio == "II":
        return (
            "La CME associée peut atteindre la Terre en **1 à 3 jours**. "
            "Aurores possibles **seulement si** elle arrive et si le champ "
            "magnétique (Bz) devient sud — rien n'est garanti."
        )
    return (
        "Ce signal seul n'annonce pas de tempête géomagnétique. La "
        "Sentinelle surveille les prochaines alertes CME/vent solaire ; "
        "les aurores ne sont pas attendues directement."
    )


def _image_radio_swpc(type_radio: str | None) -> str | None:
    """Image NASA/SDO adaptée au phénomène (couronne ou chromosphère)."""
    if type_radio == "II":
        return IMAGE_SDO_AIA_193
    if type_radio == "IV":
        return IMAGE_SDO_AIA_304
    return None


def _legende_image_radio(type_radio: str | None) -> str | None:
    """Légende de l'image, pour que le lecteur sache ce qu'il regarde."""
    if type_radio == "II":
        return "SDO/AIA 193 Å — couronne solaire (NASA)"
    if type_radio == "IV":
        return "SDO/AIA 304 Å — chromosphère solaire (NASA)"
    return None


_LIBELLES_SWPC = {
    "blackout": "Blackout radio",
    "radiation": "Radiation solaire",
    "electrons": "Flux d'électrons",
    "cme": "Éjection de masse coronale",
    "radio_burst": "Sursaut radio",
    "radio_emission": "Émission radio Type IV",
    "geomagnetique": "Activité géomagnétique",
    "flare": "Éruption solaire",
    "coronal_hole": "Trou coronal",
    "autre": "Météo spatiale",
}


def _analyser_alerte_swpc(row: dict) -> dict | None:
    """Transforme une ligne `alerts.json` en événement privé prêt à poster."""
    produit = str(row.get("product_id") or "").strip().upper()
    message = str(row.get("message") or "").strip()
    if not produit or not message:
        return None
    kind = _type_alerte_swpc(produit, message)
    if kind is None:
        return None
    date = _date_swpc(row.get("issue_datetime"))
    echelle = _echelle_swpc(message)
    titre = _titre_swpc(kind, message)
    niveau = _LIBELLES_SWPC.get(kind, "Météo spatiale")
    if echelle:
        niveau = f"{niveau} — {echelle}"
    bas = message.casefold()
    type_radio = "IV" if "type iv" in bas else "II" if "type ii" in bas else None
    description = f"{_resume_alerte_swpc(message)}\n\n{_impact_swpc(kind)}"
    if type_radio:
        description = _description_radio_swpc(type_radio, message)
    upper = message.upper()
    signal = ("📶📶📶" if "ALERT" in upper else
              "📶📶" if ("WARNING" in upper or "WATCH" in upper) else "📶")
    return {
        "external_id": _cle_alerte_swpc(row, message),
        "titre": titre,
        "description": description,
        "date_evenement": date.isoformat(),
        "type": f"swpc_{kind}",
        "prive_only": True,
        "echelle": echelle,
        "produit_swpc": produit,
        "titre_embed": titre,
        "niveau": niveau,
        "visibilite": _visibilite_swpc(kind, echelle),
        "signal_level": signal,
        "type_radio": type_radio,
        "explication": _explication_radio_swpc(type_radio) if type_radio else None,
        "suite": _suite_radio_swpc(type_radio) if type_radio else None,
        "image_url": _image_radio_swpc(type_radio),
        "image_legende": _legende_image_radio(type_radio),
    }


def _phrase_trou_coronal(texte: str) -> str | None:
    """Phrase du bulletin 3 jours qui mentionne un trou coronal / flux rapide."""
    plat = " ".join(texte.replace("\r", " ").split())
    for phrase in re.split(r"(?<=[.!?])\s+", plat):
        bas = phrase.casefold()
        if "coronal hole" in bas:
            return phrase.strip()[:700]
        if "high speed stream" in bas and "recurrent" in bas:
            return phrase.strip()[:700]
    return None


_MOIS_SWPC = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}


def _date_forecast_swpc(texte: str) -> datetime:
    """`:Issued: 2026 Nov 13 1230 UTC` → datetime aware (fallback = now)."""
    m = re.search(
        r":Issued:\s*(\d{4})\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{2})(\d{2})\s+UTC",
        texte, re.IGNORECASE,
    )
    if m:
        try:
            return datetime(
                int(m.group(1)), _MOIS_SWPC[m.group(2).upper()], int(m.group(3)),
                int(m.group(4)), int(m.group(5)), tzinfo=timezone.utc,
            )
        except (ValueError, KeyError):
            pass
    return datetime.now(timezone.utc)


# ══════════════════════════════════════════════════════════════════
# Détections
# ══════════════════════════════════════════════════════════════════

def detecter_tempete(kp_entries: list[dict]) -> dict | None:
    """Pic Kp ≥ seuil dans la fenêtre → épisode de tempête (ou None).

    Retourne {pic_kp, debut, cle} où cle identifie l'ÉPISODE (premier
    bucket ≥ seuil) : plusieurs buckets consécutifs ≥ 7 = une seule
    tempête = une seule alerte (anti-spam specs 4.9).
    """
    depassements = [e for e in kp_entries if e["kp"] >= KP_SEUIL]
    if not depassements:
        return None
    premier = min(depassements, key=lambda e: e["time_tag"])
    pic = max(depassements, key=lambda e: e["kp"])
    return {
        "pic_kp": pic["kp"],
        "pic_time": pic["time_tag"],
        "debut": premier["time_tag"],
        "cle": f"kp-{premier['time_tag'].strftime('%Y%m%dT%H%M')}",
    }


def coincident(kp_observe: float, vent: dict | None) -> bool:
    """Alerte maximale : Kp observé ≥ seuil ET Bz ≤ −10 nT ET vitesse
    ≥ 600 km/s (demande 10/10 : « quand TOUS les paramètres coïncident
    c'est l'alerte maximale »)."""
    if vent is None:
        return False
    if vent.get("bz_nt") is None or vent.get("vitesse_kms") is None:
        return False
    return (kp_observe >= KP_SEUIL_OBSERVE
            and vent["bz_nt"] <= SEUIL_BZ_NT
            and vent["vitesse_kms"] >= SEUIL_VITESSE_KMS)


# ══════════════════════════════════════════════════════════════════
# Suivi d'ÉPISODE géomagnétique (machine à états persistante, 10/10)
# ══════════════════════════════════════════════════════════════════
# Fix SPAM 10/10 soir : la clé d'épisode « minute du premier dépassement
# » vivait dans une fenêtre glissante de 3 h → quand cette minute
# sortait de la fenêtre, NOUVELLE clé = NOUVELLE alerte toutes les
# 5 min. L'état de l'épisode vit désormais en BDD (source_state) et
# survit aux cycles :
#
#   OUVERTURE : aucun épisode en cours ET Kp courant ≥ 5 (G1, début
#               d'orage au sens NOAA) → alerte d'ouverture ;
#   MONTÉE    : épisode ouvert ET niveau G courant > dernier G notifié
#               → alerte d'escalade (G1→G3 par exemple) ;
#   SUIVI     : épisode ouvert, même niveau G → rappel horaire MAX
#               (embed « épisode en cours » avec Kp frais) ;
#   RETOMBÉE  : Kp < 5 pendant EPISODE_RETOMBE_MIN (1 h) → embed de
#               clôture avec récap (pic, durée, niveau max) et état
#               effacé.

def _niveau_g_int(kp: float) -> int:
    """Niveau G entier (1-5) pour un Kp, échelle NOAA complète."""
    return min(max(int(kp), 5), 9) - 4


def gerer_episode(kp_actuel: float, t_actuel: datetime,
                  vent: dict | None, now: datetime) -> tuple[dict | None, dict | None]:
    """Avance la machine à états d'un cycle. Retourne (alerte, cloture).

    alerte  : dict embed à envoyer (ouverture / montée / suivi) ou None
    cloture : dict récap de retombée à envoyer, ou None
    Persiste l'état via db.charger_state / db.sauvegarder_state.
    """
    import json as _json

    etat = db.charger_state("swpc_episode")
    ep = {}
    if etat and etat.get("donnees_etat"):
        ep = etat["donnees_etat"]  # charger_state déJSON-ifie déjà

    en_cours = bool(ep.get("ouvert"))
    kp_seuil = EPISODE_SEUIL_KPMIN
    alerte = cloture = None

    if not en_cours:
        if kp_actuel < kp_seuil:
            return None, None
        # OUVERTURE d'épisode
        ep = {
            "ouvert": True,
            "debut": now.isoformat(),
            "pic_kp": kp_actuel,
            "pic_time": t_actuel.isoformat(),
            "g_notifie": _niveau_g_int(kp_actuel),
            "dernier_rappel": now.isoformat(),
            "sous_seuil_depuis": None,
        }
        db.sauvegarder_state(module="swpc_episode", dernier_id_traite=now.isoformat(),
                             donnees_etat=ep)
        alerte = {"type": "ouverture", "pic_kp": kp_actuel,
                  "pic_time": t_actuel, "vent": vent}
        return alerte, cloture

    # ── Épisode en cours ──
    if kp_actuel > ep.get("pic_kp", 0):
        ep["pic_kp"] = kp_actuel
        ep["pic_time"] = t_actuel.isoformat()

    g_courant = _niveau_g_int(kp_actuel) if kp_actuel >= kp_seuil else 0
    g_notifie = ep.get("g_notifie", 0)
    dernier_rappel = datetime.fromisoformat(ep["dernier_rappel"])

    if kp_actuel >= kp_seuil:
        ep["sous_seuil_depuis"] = None
        if g_courant > g_notifie:
            # MONTÉE de niveau G → alerte d'escalade immédiate
            ep["g_notifie"] = g_courant
            ep["dernier_rappel"] = now.isoformat()
            db.sauvegarder_state(module="swpc_episode", dernier_id_traite=now.isoformat(),
                                 donnees_etat=ep)
            alerte = {"type": "montee", "pic_kp": kp_actuel,
                      "pic_time": t_actuel, "vent": vent}
        elif (now - dernier_rappel).total_seconds() >= EPISODE_RAPPEL_MIN * 60:
            # SUIVI horaire (rappel « toujours en cours »)
            ep["dernier_rappel"] = now.isoformat()
            db.sauvegarder_state(module="swpc_episode", dernier_id_traite=now.isoformat(),
                                 donnees_etat=ep)
            alerte = {"type": "suivi", "pic_kp": kp_actuel,
                      "pic_time": t_actuel, "vent": vent}
        # sinon : même niveau G, rappel < 1 h → silence (anti-spam)
    else:
        # Sous le seuil : chronomètre de retombée (1 h de calme)
        if ep.get("sous_seuil_depuis") is None:
            ep["sous_seuil_depuis"] = now.isoformat()
        ss = datetime.fromisoformat(ep["sous_seuil_depuis"])
        duree_sous = (now - ss).total_seconds()
        if duree_sous >= EPISODE_RETOMBE_MIN * 60:
            # RETOMBÉE → clôture + récap, état effacé
            cloture = {
                "pic_kp": ep.get("pic_kp", kp_actuel),
                "pic_time": datetime.fromisoformat(ep.get("pic_time", now.isoformat())),
                "debut": datetime.fromisoformat(ep["debut"]),
                # Retour 08/11 : la durée affichée courait jusqu'au PIC,
                # pas jusqu'à la retombée — on transmet l'heure réelle de
                # fin (début du calme) pour un récap exact.
                "fin": ss,
                "g_max": ep.get("g_notifie", 1),
            }
            db.sauvegarder_state(module="swpc_episode", dernier_id_traite=now.isoformat(),
                                 donnees_etat={})
        else:
            db.sauvegarder_state(module="swpc_episode", dernier_id_traite=now.isoformat(),
                                 donnees_etat=ep)
    return alerte, cloture


def _classe_de(flux: float) -> str:
    """Classe NOAA d'un pic de flux (canal GOES 0.1-0.8 nm) :
      ≥ 1e-4 → classe X ; ≥ 1e-5 → classe M ; sinon classe C.
    (Le plancher d'alerte SEUIL_PLANCHER = C5 est appliqué en amont.
    Les diviseurs ci-dessous sont les DÉFINITIONS classiques NOAA —
    une étiquette comme « C4.3 » reste exacte quand bien même elle
    sous le plancher, ne serait jamais alertée.)
    """
    if flux >= SEUIL_CLASSE_X:
        return f"X{flux / SEUIL_CLASSE_X:.1f}"
    if flux >= SEUIL_CLASSE_M:
        return f"M{flux / SEUIL_CLASSE_M:.1f}"
    return f"C{flux / CLASSE_C_W_M2:.1f}"


def pic_eruption_courant(mesures: list[dict]) -> dict | None:
    """Pic de la FENÊTRE X-ray s'il dépasse le PLANCHER C5, sinon None.

    Contrat daté 04/11 (remplace detecter_eruption_x) : une éruption
    n'est PAS instantanée — le flux GOES reste au-dessus du plancher
    pendant des dizaines de minutes à des heures, et l'AUTRE décision
    (« en cours ? finie ? quand alerter ? ») appartient à la machine à
    états `gerer_eruption` : cette fonction ne fait qu'identifier le
    MAXIMUM de la fenêtre. Clé = minute du pic (anti-doublon inchangé).
    Plancher d'alerte : C5 depuis la demande 05/11 (5e-6 W/m² ; le
    fond C actif, plusieurs par jour, ne doit plus alerter).
    Sous le plancher : None. Fenêtre vide (réseau KO) : None — le
    décideur N'UTILISE JAMAIS ce None pour clôturer.
    """
    if not mesures:
        return None
    pic = max(mesures, key=lambda m: m["flux"])
    if pic["flux"] < SEUIL_PLANCHER:
        return None
    return {
        "classe": _classe_de(pic["flux"]),
        "pic_time": pic["time_tag"],
        "flux": pic["flux"],
        "cle": f"x-{pic['time_tag'].strftime('%Y%m%dT%H%M')}",
    }


# Machine à états des ÉRUPTIONS (demande 04/11) — état persistant BDD.
# Module DÉDIÉ : §14, `sauvegarder_state` REMPLACE tout `donnees_etat`,
# jamais mélangé au curseur du module « swpc ».
ERUPTION_STATE_MODULE = "swpc_eruption"


def _pic_en_json(pic: dict) -> dict:
    """Sérialise un pic (datetime → ISO) pour source_state."""
    return {
        "classe": pic["classe"],
        "flux": pic["flux"],
        "cle": pic["cle"],
        "pic_time": pic["pic_time"].isoformat(),
    }


def _etat_eruption_charge() -> dict | None:
    """>Charger l'état persistant `swpc_eruption`, datetimes reparsés.
    None si pas d'éruption en mémoire (ou état corrompu : on repart
    sur un calme assumé plutôt que de poster avec des données fausses).
    """
    data = (db.charger_state(ERUPTION_STATE_MODULE) or {}).get("donnees_etat") or {}
    pic = data.get("pic")
    if not pic:
        return None
    try:
        pic = {**pic, "pic_time": datetime.fromisoformat(pic["pic_time"])}
    except (ValueError, TypeError):
        return None
    return {
        "pic": pic,
        "debut": data.get("debut"),
        # Verrou d'épisode : une fois le maximum confirmé et l'alerte
        # partie, on ne ré-annonce plus cette éruption, même si le flux
        # remonte localement. L'état est vidé à la retombée sous C5.
        "annonce_envoyee": bool(data.get("annonce_envoyee")),
    }


#: Un pic n'est un MAXIMUM que si la fenêtre montre une MONTÉE d'au moins
#: ce facteur depuis son premier point. Retour réel 07/11 : une fenêtre
#: GOES tronquée commençant en pleine retombée du M1.3 de 12:43 a fait de
#: C6.8 (12:48) une « éruption » distincte, postée à 15:20 alors que
#: SpaceWeatherLive ne montre qu'un seul pic. Mieux vaut manquer une
#: alerte que d'en inventer une.
FACTEUR_MONTEE_MIN = 1.2

#: Le maximum d'une éruption n'est annoncé que lorsque la courbe a
#: CLAIREMENT redescendu : au moins deux mesures consécutives sous 80 %
#: du pic. Un simple point plus bas pendant la montée ne suffit pas.
FACTEUR_RETOMBEE_CONFIRMEE = 0.8

#: Deux éruptions peuvent se succéder SANS repasser sous le plancher C5.
#: Retour réel 19/11 : M2.4 à 13:24, creux à C6.5 vers 13:56 (27 % du
#: pic), puis M1.1 à 13:59 — la première alerte ne doit pas verrouiller
#: la seconde. Un nouveau pic n'est déclaré DISTINCT qu'après deux
#: mesures sous 50 % du pic précédent, une remontée d'au moins 20 %
#: depuis le creux et au moins 10 min après le pic précédent. En dessous
#: de ces bornes, on reste dans la même éruption (anti-doublon intact).
FACTEUR_SEPARATION_ERUPTION = 0.5
ECART_MIN_ERUPTIONS = 10

#: Fenêtre GOES utilisée par `pic_eruption_courant`. Une éruption qui dure
#: plus longtemps garde son ancien pic hors de la fenêtre après redémarrage :
#: le début de l'épisode (state `debut`) est alors le seul marqueur de
#: continuité permettant de ne pas réannoncer la même éruption.
DUREE_FENETRE_GOES = timedelta(hours=6)


def _montee_mesuree(mesures: list[dict], pic: dict) -> bool:
    """Le pic est-il le sommet d'une MONTÉE visible dans la fenêtre ?

    - une mesure isolée : rien ne contredit le pic (fetch minimal) ;
    - pic au PREMIER point d'une fenêtre plus longue : maximum non
      prouvé (fenêtre GOES tronquée/régénérée) → False ;
    - sinon : flux du pic ≥ FACTEUR_MONTEE_MIN × premier flux.
    """
    if len(mesures) < 2:
        return True
    avant = [m for m in mesures if m["time_tag"] < pic["pic_time"]]
    if not avant:
        return False
    premier = min(avant, key=lambda m: m["time_tag"])
    return pic["flux"] >= premier["flux"] * FACTEUR_MONTEE_MIN


def _retombee_confirmee(mesures: list[dict], pic: dict) -> bool:
    """La courbe a-t-elle clairement redescendu après le pic ?

    On exige AU MOINS DEUX mesures après le pic (une seule mesure plus
    basse peut être un trou de données) et que ces deux dernières
    mesures soient sous ``FACTEUR_RETOMBEE_CONFIRMEE × flux du pic``.
    C'est ce qui distingue un maximum atteint d'un simple accident de
    mesure pendant la montée.
    """
    apres = [m for m in mesures if m["time_tag"] > pic["pic_time"]]
    if len(apres) < 2:
        return False
    seuil = pic["flux"] * FACTEUR_RETOMBEE_CONFIRMEE
    return all(m["flux"] <= seuil for m in apres[-2:])


def _dernier_segment(mesures: list[dict]) -> list[dict]:
    """Mesures du DERNIER épisode au-dessus du plancher d'alerte.

    Un épisode = une suite continue de mesures ≥ SEUIL_PLANCHER (une
    mesure sous le plancher le termine). Retour réel 07/11 : la fenêtre
    GOES de 6 h contient PLUSIEURS éruptions ; prendre le max de la
    fenêtre a fait annoncer le début de celle de 18:36 avec le pic M1.4
    de 17:17, pourtant clôturé à 17:35 — un début daté d'une heure plus
    tôt, et une classe qui n'était plus la sienne. Le pic d'un épisode
    se lit DANS SON SEGMENT, jamais dans la fenêtre entière.
    """
    tri = sorted(mesures, key=lambda m: m["time_tag"])
    courant: list[dict] = []
    dernier: list[dict] = []
    for m in tri:
        if m["flux"] >= SEUIL_PLANCHER:
            courant.append(m)
        elif courant:
            dernier, courant = courant, []
    if courant:
        dernier = courant
    return dernier


def _sous_segments_eruption(segment: list[dict]) -> list[list[dict]]:
    """Découpe un épisode continu ≥ C5 en éruptions DISTINCTES.

    Le plancher C5 ne suffit pas à séparer deux éruptions : le 19/11,
    M2.4 (13:24), un creux à C6.5 (13:56) et M1.1 (13:59) formaient un
    seul segment continu. On ne coupe donc qu'à un creux vraiment
    significatif — au moins deux mesures sous 50 % du pic précédent —
    suivi d'une remontée d'au moins 20 % depuis le creux, au moins
    10 min après le pic. Le creux retenu est le MINIMUM du creux, pas
    la première mesure basse : sinon le nouveau segment commencerait
    en pleine descente et sa montée paraîtrait artificiellement faible
    (c'est exactement le piège du 19/11, où C6.8 à 13:32 précédait le
    creux de 13:56).

    Retourne toujours des sous-listes triées ; la dernière est
    l'éruption COURANTE. Un épisode sans creux profond reste d'un bloc.
    """
    tri = sorted(segment, key=lambda m: m["time_tag"])
    if len(tri) < 2:
        return [tri] if tri else []

    sous: list[list[dict]] = []
    debut = 0
    pic_flux = tri[0]["flux"]
    pic_time = tri[0]["time_tag"]
    creux_debut = None
    creux_min = None
    creux_min_idx = None
    creux_nb = 0

    for i in range(1, len(tri)):
        mesure = tri[i]
        flux = mesure["flux"]

        if creux_debut is None:
            if flux > pic_flux:
                pic_flux = flux
                pic_time = mesure["time_tag"]
            if flux <= pic_flux * FACTEUR_SEPARATION_ERUPTION:
                creux_debut = i
                creux_min = flux
                creux_min_idx = i
                creux_nb = 1
            continue

        if flux < creux_min:
            creux_min = flux
            creux_min_idx = i
        if flux <= pic_flux * FACTEUR_SEPARATION_ERUPTION:
            creux_nb += 1

        # La remontée se juge depuis le CREUX, pas depuis le pic précédent :
        # le M1.1 du 19/11 (1,1e-5) reste sous 50 % du M2.4 (2,4e-5)
        # alors qu'il est déjà 1,7× le creux de C6.5. Exiger un retour
        # au-dessus de 50 % du pic précédent ne couperait donc jamais.
        montee_depuis_creux = flux >= creux_min * FACTEUR_MONTEE_MIN
        assez_loin = (
            mesure["time_tag"] - pic_time
            >= timedelta(minutes=ECART_MIN_ERUPTIONS)
        )
        if creux_nb >= 2 and montee_depuis_creux and assez_loin:
            # Le creux appartient au NOUVEAU segment (sa mesure la plus
            # basse), pas à l'ancien : la montée se juge depuis lui.
            sous.append(tri[debut:creux_min_idx])
            debut = creux_min_idx
            nouveau = tri[debut:i + 1]
            sommet = max(nouveau, key=lambda m: m["flux"])
            pic_flux = sommet["flux"]
            pic_time = sommet["time_tag"]
            creux_debut = None
            creux_min = None
            creux_min_idx = None
            creux_nb = 0

    sous.append(tri[debut:])
    return [s for s in sous if s]


def _reconcilier_etat_eruption(
    pic_memorise: dict | None,
    deja_annonce: bool,
    mesures: list[dict],
    segment_courant: list[dict],
    pic_segment: dict | None,
    debut_episode: datetime | None = None,
) -> tuple[dict | None, bool]:
    """Réconcilie `swpc_eruption` avec les événements RÉELLEMENT en BDD.

    Le verrou `annonce_envoyee` ne doit pas survivre à une fenêtre GOES
    qui ne contient plus l'ancien pic : après un redémarrage ou une
    panne plus longue que la fenêtre de 6 h, un nouveau pic serait
    bloqué à jamais par un état devenu invérifiable. La BDD est la
    référence :

    - état « annoncé » sans événement `swpc` correspondant → l'alerte
      n'a pas réellement été tracée ; on réarme ;
    - état « non annoncé » alors que l'événement existe → panne entre
      la création de l'event et la sauvegarde de l'état ; on referme le
      verrou (aucun second envoi) ;
    - ancien pic SORTI de la fenêtre, event ancien présent, nouveau pic
      sans event et montée mesurée → on réarme pour ce nouveau pic, SAUF
      si l'épisode a commencé avant la fenêtre (éruption longue) : le pic
      local est alors la continuité de la même éruption ;
    - nouveau pic déjà présent en BDD → on aligne l'état sur lui sans
      envoyer.

    Le garde `len(segment_courant) >= 2` évite de réarmer sur un simple
    rebond local d'une seule mesure après l'alerte. Retourne le pic à
    mémoriser (ou None pour réarmer) et le nouveau verrou.
    """
    if not pic_memorise:
        return pic_memorise, deja_annonce

    evenement_ancien = _deja_traite(pic_memorise["cle"])

    if deja_annonce and not evenement_ancien:
        logger.warning(
            "Éruption : état annoncé sans événement BDD (%s) — réarmement",
            pic_memorise["cle"],
        )
        return None, False

    if not deja_annonce and evenement_ancien:
        logger.info(
            "Éruption : événement BDD déjà présent (%s) — état réaligné",
            pic_memorise["cle"],
        )
        deja_annonce = True

    debut_fenetre = min(m["time_tag"] for m in mesures) if mesures else None
    fin_fenetre = max(m["time_tag"] for m in mesures) if mesures else None
    ancien_dans_fenetre = bool(
        debut_fenetre is not None
        and debut_fenetre <= pic_memorise["pic_time"] <= fin_fenetre
    )

    # Cas d'une alerte qui n'est jamais partie (état non annoncé, aucun
    # event) puis d'une coupure plus longue que la fenêtre : l'ancien pic
    # n'est plus rejouable. On abandonne ce fantôme plutôt que d'envoyer
    # une alerte vieille de plusieurs heures avec un pic hors fenêtre.
    if not deja_annonce and not evenement_ancien:
        if (
            not ancien_dans_fenetre
            and pic_segment
            and len(segment_courant) >= 2
            and segment_courant[0]["time_tag"] > pic_memorise["pic_time"]
            and _montee_mesuree(segment_courant, pic_segment)
        ):
            logger.warning(
                "Éruption : ancien pic non annoncé %s hors fenêtre — "
                "abandon au profit du pic %s",
                pic_memorise["cle"],
                pic_segment["cle"],
            )
            return None, False
        return pic_memorise, deja_annonce

    if not deja_annonce or not evenement_ancien or not pic_segment:
        return pic_memorise, deja_annonce
    if ancien_dans_fenetre or pic_segment["cle"] == pic_memorise["cle"]:
        return pic_memorise, deja_annonce

    # Le pic courant a peut-être déjà été posté avant la coupure : on
    # aligne l'état sur la BDD, sans renvoyer de message.
    if _deja_traite(pic_segment["cle"]):
        logger.info(
            "Éruption : pic courant déjà en BDD (%s) — état aligné après "
            "ancien pic hors fenêtre",
            pic_segment["cle"],
        )
        return pic_segment, True

    # Éruption qui dure au-delà de la fenêtre GOES : son début est plus
    # vieux que 6 h. Après redémarrage l'ancien pic n'est plus visible,
    # mais un maximum local dans la fenêtre reste la MÊME éruption — le
    # réarmer enverrait une seconde alerte. Un épisode réellement distinct
    # est déjà couvert par `nouvel_episode` (creux profond + remontée).
    debut_episode = debut_episode or pic_memorise["pic_time"]
    if (
        debut_fenetre is not None
        and debut_fenetre - debut_episode >= DUREE_FENETRE_GOES
    ):
        logger.info(
            "Éruption : épisode commencé avant la fenêtre (%s), pic local "
            "%s — continuité conservée",
            pic_memorise["cle"],
            pic_segment["cle"],
        )
        return pic_memorise, deja_annonce

    # L'ancien pic n'est plus vérifiable et le nouveau n'a jamais été
    # annoncé. On exige une vraie montée dans le segment courant et au
    # moins deux mesures : un rebond isolé ne réarme pas la machine.
    if (
        len(segment_courant) >= 2
        and segment_courant[0]["time_tag"] > pic_memorise["pic_time"]
        and _montee_mesuree(segment_courant, pic_segment)
    ):
        logger.info(
            "Éruption : ancien pic %s hors fenêtre, nouveau pic %s non "
            "annoncé — réarmement",
            pic_memorise["cle"],
            pic_segment["cle"],
        )
        return None, False

    return pic_memorise, deja_annonce


def _envoyer_eruption_max(pic: dict, dry_run: bool = False) -> tuple[int, bool]:
    """Poste l'UNIQUE alerte d'une éruption, sur son maximum confirmé."""
    n = {
        "external_id": pic["cle"],
        "titre": f"Éruption solaire — maximum atteint — classe {pic['classe']}",
        "description": (
            f"Flux pic {pic['flux']:.2e} W/m² (canal 0.1-0.8 nm) — "
            "maximum confirmé, la courbe a redescendu"
        ),
        "date_evenement": pic["pic_time"].isoformat(),
        "type": "flare",
    }
    return _creer_et_envoyer(
        n, construire_embed_eruption(pic), dry_run
    )


def gerer_eruption(mesures: list[dict], now: datetime, dry_run: bool = False) -> int:
    """Machine à états des ÉRUPTIONS : UNE alerte, après le maximum.

    Demande 04/11 (spam réel dans #aurores) : pendant une éruption le
    flux GOES reste au-dessus du plancher des dizaines de minutes à
    des heures — chaque cycle repartait une alerte dès que le pic
    glissait (une nouvelle clé-minute). Plancher C5 depuis la demande
    05/11 (le fond C actif, plusieurs C1-C4/jour, ne doit plus
    alerter). Comportement demandé le 19/11 :

    - AUCUN message au début : on mémorise le pic le plus haut vu sur
      toute la durée (état BDD persistant, il survit aux redémarrages) ;
    - la courbe doit CLAIREMENT redescendre après le pic (au moins deux
      mesures consécutives sous 80 % du maximum) avant l'envoi ;
    - une fois cette descente confirmée, UNE seule alerte part avec la
      classe du maximum. Aucun message n'est édité, aucun second envoi
      n'est fait pour la même éruption, même si le flux remonte ;
    - flux courant < plancher → l'éruption est finie : si elle n'a pas
      encore été annoncée, on livre son maximum ; sinon on se contente
      de vider l'état (le verrou d'épisode est terminé) ;
    - flux courant < plancher sans état en mémoire → calme réel, rien ;
    - fenêtre VIDE (GOES KO) → on ne décide RIEN : clôturer une
      éruption faute de données serait un mentir par défaut ;
    - dry-run (charte §9) → aperçu en log uniquement : ni envoi, ni
      création d'event, ni écriture d'état (le cycle réel devra
      rester rejouable à l'identique).

    Une éruption TOUTE ENTIÈRE contenue dans la fenêtre (montée
    + retombée entre deux cycles de 2 h) est gérée dans le MÊME
    cycle : mémorisation du pic puis alerte immédiate.

    Retourne le nombre d'actions Discord (0 ou 1).
    """
    if not mesures:
        return 0  # réseau KO : aucune décision, l'état reste tel quel

    # « Flux courant » = la mesure la plus RÉCENTE de la fenêtre (et
    # non « y a-t-il un pic dans la fenêtre ») : c'est SA valeur qui
    # dit si l'éruption est encore en cours ou retombée.
    dernier = max(mesures, key=lambda m: m["time_tag"])
    segment = _dernier_segment(mesures)
    sous_segments = _sous_segments_eruption(segment)
    segment_courant = sous_segments[-1] if sous_segments else []
    pic_segment = (
        pic_eruption_courant(segment_courant) if segment_courant else None
    )
    etat = _etat_eruption_charge()
    pic_memorise = etat["pic"] if etat else None
    deja_annonce = bool((etat or {}).get("annonce_envoyee"))

    # Répare les états laissés par un redémarrage/une panne : l'ancien
    # pic peut avoir quitté la fenêtre GOES, ou l'état peut mentir sur
    # l'existence de l'événement. La BDD `events` tranche.
    try:
        debut_episode = (
            datetime.fromisoformat(str(etat["debut"]))
            if etat and etat.get("debut")
            else None
        )
    except (ValueError, TypeError):
        debut_episode = None
    pic_memorise, deja_annonce = _reconcilier_etat_eruption(
        pic_memorise,
        deja_annonce,
        mesures,
        segment_courant,
        pic_segment,
        debut_episode=debut_episode,
    )
    if pic_memorise is None:
        etat = None

    # Un creux profond suivi d'une remontée dans le MÊME segment continu
    # signale une éruption DISTINCTE (cas M2.4 → M1.1 du 19/11). Le
    # verrou de la précédente ne s'applique alors plus. Il faut au
    # moins DEUX sous-segments : un simple rebond local après l'alerte
    # ne doit pas réarmer la machine (le segment courant commencerait
    # après le pic, sans qu'un creux profond n'ait été mesuré).
    nouvel_episode = bool(
        deja_annonce
        and pic_memorise
        and len(sous_segments) > 1
        and segment_courant
        and pic_segment
        and segment_courant[0]["time_tag"] > pic_memorise["pic_time"]
        and _montee_mesuree(segment_courant, pic_segment)
    )
    if nouvel_episode:
        etat = None
        pic_memorise = None
        deja_annonce = False

    if dry_run:
        # Diagnostic pur : description de ce que ferait le cycle,
        # sans toucher à rien (ni event, ni état).
        if dernier["flux"] >= SEUIL_PLANCHER:
            if nouvel_episode:
                logger.info("[DRY-RUN] Nouvelle éruption distincte — pic %s",
                            pic_segment["classe"] if pic_segment else "?")
            elif deja_annonce:
                logger.info("[DRY-RUN] Éruption déjà annoncée — silence")
            elif pic_memorise and _retombee_confirmee(mesures, pic_memorise):
                logger.info("[DRY-RUN] Maximum confirmé — alerte %s",
                            pic_memorise["classe"])
            elif pic_segment:
                logger.info("[DRY-RUN] Éruption en cours — attente d'une "
                            "descente claire (pic %s)", pic_segment["classe"])
        elif dernier["flux"] < SEUIL_PLANCHER and pic_memorise:
            logger.info("[DRY-RUN] Fin d'éruption — alerte max %s",
                        pic_memorise["classe"])
        return 0

    if dernier["flux"] >= SEUIL_PLANCHER:
        # EN COURS : on garde le pic le plus haut de toute la durée.
        plus_haut = pic_memorise
        if pic_segment and (plus_haut is None
                            or pic_segment["flux"] > plus_haut["flux"]):
            # Ouverture d'épisode : le pic doit être un maximum PROUVÉ
            # par une montée DANS LE SEGMENT courant (cf. _montee_mesuree).
            # Après un découpage, la fenêtre peut commencer sur le pic
            # précédent (limite des 6 h GOES) : la preuve se lit alors
            # dans le sous-segment, depuis son creux.
            mesures_montee = segment_courant if nouvel_episode else mesures
            if plus_haut is not None or _montee_mesuree(
                mesures_montee, pic_segment
            ):
                plus_haut = pic_segment
        if plus_haut is None:
            return 0  # sécurité : en cours mais aucun pic lisible

        # Le verrou d'épisode prime : une alerte déjà partie ne doit
        # jamais être doublée si le flux remonte après une descente.
        if deja_annonce:
            db.sauvegarder_state(
                module=ERUPTION_STATE_MODULE,
                dernier_id_traite=now.isoformat(),
                donnees_etat={
                    "pic": _pic_en_json(plus_haut),
                    "debut": (etat or {}).get("debut")
                             or plus_haut["pic_time"].isoformat(),
                    "annonce_envoyee": True,
                },
            )
            return 0

        # Tant que la courbe ne montre pas une descente NETTE, on se
        # tait. C'est la différence avec l'ancien message de début.
        if not _retombee_confirmee(mesures, plus_haut):
            db.sauvegarder_state(
                module=ERUPTION_STATE_MODULE,
                dernier_id_traite=now.isoformat(),
                donnees_etat={
                    "pic": _pic_en_json(plus_haut),
                    "debut": (etat or {}).get("debut")
                             or plus_haut["pic_time"].isoformat(),
                    "annonce_envoyee": False,
                },
            )
            return 0

        # Maximum confirmé : UNE alerte, sans édition de message.
        nb, echec = _envoyer_eruption_max(plus_haut, dry_run)
        db.sauvegarder_state(
            module=ERUPTION_STATE_MODULE,
            dernier_id_traite=now.isoformat(),
            donnees_etat={
                "pic": _pic_en_json(plus_haut),
                "debut": (etat or {}).get("debut")
                         or plus_haut["pic_time"].isoformat(),
                # Un refus Discord laisse le verrou ouvert pour le rejeu.
                "annonce_envoyee": not echec,
            },
        )
        return nb

    if not pic_memorise:
        if pic_segment and _montee_mesuree(mesures, pic_segment):
            # Retombée observée dans une fenêtre qui contient ENCORE
            # le pic (éruption TOUTE ENTIÈRE entre deux cycles) — c'est
            # CE pic qu'on livre : un seul cycle voit toute l'éruption.
            pic_memorise = pic_segment
        else:
            # Calme réel, ou maximum NON PROUVÉ (fenêtre tronquée dont
            # le max est un bord) : on ne fabrique aucune éruption.
            return 0

    if deja_annonce:
        # L'alerte unique est déjà partie : fin d'épisode silencieuse.
        db.sauvegarder_state(
            module=ERUPTION_STATE_MODULE,
            dernier_id_traite=now.isoformat(),
            donnees_etat={},
        )
        return 0

    # Fin d'éruption avant que la descente n'ait pu être confirmée :
    # on livre quand même le maximum, une seule fois.
    nb, echec = _envoyer_eruption_max(pic_memorise, dry_run)
    if not echec:
        # Envoi OK → état vidé (idempotent). Un refus Discord doit
        # rester rejouable : l'état conserve le pic pour le prochain
        # cycle (même garde que le verrou journalier `actus`, §14).
        db.sauvegarder_state(
            module=ERUPTION_STATE_MODULE,
            dernier_id_traite=now.isoformat(),
            donnees_etat={},
        )
    return nb


def _niveau_g(pic_kp: float) -> str:
    palier = min(int(pic_kp), 9)
    return G_SCALE.get(palier, G_SCALE[9])


def _situation_globale(pic_kp: float, prevu: bool | None) -> str:
    """Contexte GLOBAL du Kp, sans aucune promesse de visibilité locale.

    Kp est un indice planétaire moyenné (13 stations) : il ne devient
    jamais une probabilité de voir une aurore depuis un point donné. Le
    seul produit géographique utilisé ici est OVATION, séparément.
    """
    kp = float(pic_kp)
    if kp >= 9:
        base = (
            "Activité G5 (extrême) : phénomène exceptionnel ; des aurores "
            "ont été signalées à des latitudes très basses lors d'épisodes "
            "comparables, sans garantie depuis un site précis."
        )
    elif kp >= 8:
        base = (
            "Activité G4 (sévère) : l'ovale auroral peut descendre vers des "
            "latitudes moyennes, mais aucune visibilité locale n'est garantie."
        )
    elif kp >= 7:
        base = (
            "Activité G3 (forte) : l'ovale auroral peut atteindre des "
            "latitudes inhabituelles ; le Kp seul ne prouve pas une "
            "visibilité depuis la France."
        )
    elif kp >= 6:
        base = (
            "Activité G2 (modérée) : généralement visible aux hautes "
            "latitudes ; aucune conclusion locale n'est tirée du Kp."
        )
    else:
        base = (
            "Activité G1 (mineure) : surtout visible aux hautes latitudes ; "
            "aucune visibilité locale n'est déduite du Kp."
        )
    if prevu is True:
        return "Prévision géomagnétique — " + base
    if prevu is False:
        return "Observation géomagnétique — " + base
    return base


def _ovation_txt(ovation: dict | None) -> str:
    """Valeurs OVATION par lieu, avec nature, échéance et limites explicites."""
    if not isinstance(ovation, dict):
        return (
            "Prévision géographique OVATION indisponible : aucune valeur "
            "locale n'est affichée. Le Kp global ne la remplace pas."
        )
    if not ovation.get("frais"):
        motif = ovation.get("motif") or "données non qualifiées"
        return (
            f"Prévision géographique OVATION ignorée ({motif}) : elle n'est "
            "pas présentée comme une estimation actuelle."
        )
    lieux = ovation.get("lieux") or {}
    if not lieux:
        return (
            "Prévision OVATION reçue, mais aucune cellule exploitable pour "
            "nos deux sites : aucune valeur locale n'est inventée."
        )
    morceaux = [
        f"{valeur['nom']} {valeur['probabilite_pct']:g} %"
        for valeur in lieux.values()
    ]
    prevision = ovation.get("forecast_time")
    observation = ovation.get("observation_time")
    echeance = (
        f"prévision ciblée au {formater_date_fr_long(prevision)} "
        "(heure de Paris)" if prevision else "échéance non fournie"
    )
    actualisation = (
        f"observation du vent solaire : {formater_date_fr_long(observation)} ; "
        if observation else ""
    )
    return (
        "OVATION (modèle empirique d'intensité, grille 1°) : "
        + " · ".join(morceaux) +
        f" — {actualisation}{echeance}. Ces chiffres sont une probabilité "
        "DÉRIVÉE du modèle pour la cellule, pas une probabilité calibrée "
        "d'observation depuis le sol, ni une observation ; 0 % ne prouve "
        "pas une absence. Heure de production non fournie. Source : "
        "services.swpc.noaa.gov/json/ovation_aurora_latest.json"
    )


# ══════════════════════════════════════════════════════════════════
# Embeds
# ══════════════════════════════════════════════════════════════════

def construire_embed_tempete(tempete: dict, ovation: dict | None = None) -> dict:
    """Alerte aurore : Kp PRÉVU → signal 📶📶 (prévision, specs section 5).

    Le Kp décrit l'activité GLOBALE. La seule information géographique
    est OVATION, clairement datée et limitée à une probabilité de cellule.
    Réf CLÉ PRIMAIRE (retour 09/10) : AUR-jour-HHMM du pic + suffixe
    aléatoire 6 car. — plusieurs épisodes peuvent prévoir le pic à la
    même minute, la clé d'épisode NOAA reste l'anti-doublon réel.
    """
    horaire = formater_date_fr_long(
        tempete["pic_time"].replace(tzinfo=None) - tempete["pic_time"].utcoffset()
    )
    builder = aurora_embed(
        kp_index=f"{tempete['pic_kp']:.1f} (prévu)",
        alert_level=(
            f"Tempête géomagnétique {_niveau_g(tempete['pic_kp'])} — prévue"
        ),
        visibility=(
            _situation_globale(tempete["pic_kp"], prevu=True)
            + "\n\n" + _ovation_txt(ovation)
        ),
        narrative=(
            "Le Soleil a lancé vers nous un nuage de plasma : le bouclier "
            "magnétique terrestre pourrait vaciller. Le Kp prévu décrit "
            "l'activité globale, pas une probabilité de voir une aurore "
            "depuis un point donné ; la météo, la latitude et la luminosité "
            "du ciel décident sur place."
        ),
        timestamp_text=f"Pic Kp prévu : {horaire} (heure de Paris)",
        subcategory="aurore_boreale",
        signal_level="📶📶",
        ref_id=ref_evenement("aurores", tempete["pic_time"], ""),
    )
    return builder.to_dict()


def construire_embed_episode(alerte: dict, kp_actuel: float,
                             vent: dict | None, maximale: bool,
                             ovation: dict | None = None) -> dict:
    """Embeds du SUIVI d'épisode (machine à états 10/10) :
      - ouverture : la tempête démarre (Kp ≥ G1) ;
      - montée    : le niveau G s'élève (G1→G3 par ex.) ;
      - suivi     : rappel horaire « toujours en cours ».
    Alerte maximale (coïncidence totale) → titre 🚨 + 📶📶📶."""
    t_pic = alerte["pic_time"]
    horaire = formater_date_fr_long(
        t_pic.replace(tzinfo=None) - t_pic.utcoffset())
    vent_txt = None
    if vent:
        if vent.get("bz_nt") is not None and vent.get("bt_nt") is not None:
            vent_txt = (f"{vent['vitesse_kms']:.0f} km/s — "
                        f"Bz {vent['bz_nt']:+.0f} nT (Bt {vent['bt_nt']:.0f})")
        else:
            vent_txt = f"{vent['vitesse_kms']:.0f} km/s (Bz indisponible)"

    titres = {
        "ouverture": ("🚨 ALERTE MAXIMALE — TEMPÊTE EN COURS" if maximale
                      else "🌌 TEMPÊTE GÉOMAGNÉTIQUE — DÉBUT D'ÉPISODE"),
        "montee": ("🚨 ALERTE MAXIMALE — ESCALADE EN COURS" if maximale
                   else "📈 TEMPÊTE GÉOMAGNÉTIQUE — ESCALADE"),
        "suivi": ("🚨 ALERTE MAXIMALE — ÉPISODE TOUJOURS EN COURS" if maximale
                  else "🔄 ÉPISODE GÉOMAGNÉTIQUE EN COURS (suivi)"),
    }
    narrations = {
        "ouverture": (
            "L'activité géomagnétique observée franchit le seuil G1. "
            "Cela ne garantit pas une aurore visible depuis chez vous : "
            "la latitude géomagnétique, l'heure, la météo et la pollution "
            "lumineuse décident sur place."
            if not maximale else
            "🚨 Démarrage d'épisode avec Kp fort, Bz renversé et vent "
            "rapide EN MÊME TEMPS. L'activité globale est majeure ; la "
            "visibilité locale reste à confirmer par OVATION et le ciel."),
        "montee": (
            "L'activité géomagnétique observée MONTE : le niveau G vient "
            "de s'élever. Le Kp ne dit pas si une aurore est visible depuis "
            "un site précis ; consultez la prévision OVATION ci-dessous."
            if not maximale else
            "🚨 ESCALADE avec coïncidence totale : le niveau G monte, Bz "
            "reste renversé et le vent est rapide. L'activité globale est "
            "majeure ; aucune visibilité locale n'est garantie."),
        "suivi": (
            "L'épisode se poursuit (rappel horaire) : le Kp observé reste "
            "au-dessus du seuil. La visibilité locale n'est pas déduite du "
            "Kp ; OVATION fournit une probabilité de modèle, sous réserve "
            "des conditions d'observation."
            if not maximale else
            "🚨 Toujours en coïncidence totale : Kp fort, Bz négatif, vent "
            "rapide. L'épisode majeur continue ; aucune visibilité locale "
            "n'est garantie par le seul Kp."),
    }
    builder = aurora_embed(
        kp_index=f"{kp_actuel:.1f} (observé)",
        event_title=titres[alerte["type"]],
        alert_level=(f"Tempête {_niveau_g(kp_actuel)} observée"
                     + (" — COÏNCIDENCE TOTALE" if maximale else "")),
        visibility=(
            _situation_globale(kp_actuel, prevu=False)
            + "\n\n" + _ovation_txt(ovation)
        ),
        solar_wind=vent_txt,
        narrative=narrations[alerte["type"]],
        timestamp_text=f"Kp observé à {horaire} (heure de Paris)",
        subcategory="aurore_boreale",
        signal_level="📶📶📶" if maximale else "📶📶",
        ref_id=ref_evenement("aurores", t_pic, ""),
    )
    return builder.to_dict()


def construire_embed_vent_rapide(vent: dict, ovation: dict | None = None) -> dict:
    """Embed de l'alerte DIRECTE « vent solaire rapide » (ACE SWEPAM).

    Distinct des tempêtes géomagnétiques : la vitesse est mesurée, mais
    les aurores ne sont pas garanties (il faut aussi un Bz sud). Signal
    📶📶 et aucun Kp affiché, car aucun Kp n'est requis ici.
    """
    t = vent.get("time_tag") or datetime.now(timezone.utc)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    horaire = formater_date_fr_long(t)
    vitesse = float(vent["vitesse_kms"])
    builder = aurora_embed(
        kp_index=None,
        event_title=f"🌬️ VENT SOLAIRE RAPIDE — {vitesse:.0f} KM/S",
        alert_level=(f"Flux rapide mesuré (seuil "
                     f"{VENT_RAPIDE_SEUIL_KMS:.0f} km/s)"),
        visibility=(
            "Aurores possibles SI le champ magnétique s'oriente au sud — "
            "surveiller l'horizon nord. Le Kp n'est pas utilisé ici.\n\n"
            + _ovation_txt(ovation)
        ),
        solar_wind=f"{vitesse:.0f} km/s — médiane ACE SWEPAM sur 15 min",
        narrative=(
            f"ACE vient de mesurer un vent solaire rapide à "
            f"{vitesse:.0f} km/s. Ce flux peut comprimer la magnétosphère "
            f"et favoriser les aurores, mais seulement si le Bz devient "
            f"négatif : la vitesse seule ne garantit pas de spectacle. "
            f"Un seul message sera envoyé pour cet épisode."),
        timestamp_text=f"Mesure ACE à {horaire} (heure de Paris)",
        subcategory="aurore_boreale",
        signal_level="📶📶",
        ref_id=ref_evenement("aurores", t, ""),
    )
    return builder.to_dict()


def construire_embed_cloture(cloture: dict) -> dict:
    """Embed de RETOMBÉE (fin d'épisode) : récap pic / niveau G max /
    durée. Signal 📶 (info) — c'est un dénouement, pas une alerte."""
    # Retour 08/11 : « épisode duré » doit aller jusqu'à la RETOMBÉE,
    # pas jusqu'au pic (le récap affichait 5 h 49 pour un épisode bien
    # plus long).
    fin = cloture.get("fin") or cloture["pic_time"]
    duree = fin - cloture["debut"]
    heures = max(int(duree.total_seconds() // 3600), 0)
    minutes = int((duree.total_seconds() % 3600) // 60)
    builder = aurora_embed(
        kp_index=f"pic {cloture['pic_kp']:.1f}",
        event_title="✅ ÉPISODE GÉOMAGNÉTIQUE TERMINÉ",
        alert_level=f"Niveau max atteint : {_niveau_g(cloture['pic_kp'])}",
        visibility=(
            "Retour progressif de l'activité globale ; aucune conclusion "
            "locale n'est tirée du seul Kp."
        ),
        narrative=(
            f"L'orage s'est calmé : le Kp est repassé sous le seuil depuis "
            f"plus d'une heure (retour 08/11 : 6 h de calme, c'était trop "
            f"long). Épisode duré environ {heures} h {minutes:02d} — merci "
            f"d'avoir veillé avec la Sentinelle. Prochaine alerte au "
            f"prochain franchissement."),
        timestamp_text="Clôture de l'épisode géomagnétique",
        subcategory="aurore_boreale",
        signal_level="📶",
        ref_id=ref_evenement("aurores", cloture["pic_time"], ""),
    )
    return builder.to_dict()


def construire_embed_eruption(eruption: dict) -> dict:
    """Éruption OBSERVÉE → signal 📶📶📶 (mesure certaine).

    Réf CLÉ PRIMAIRE : AUR-jour-HHMM de l'instant du pic mesuré (et non
    un CSV-jour-FLAR qui collisionnait deux éruptions X le même jour).
    Le message n'est envoyé qu'APRÈS confirmation de la descente : le
    récit parle donc du maximum atteint, jamais d'un début d'éruption.
    """
    # Qualification honnête par classe (demande 03/11 : « éruption
    # majeure » sur une C1 serait faux — X est majeure, M notable,
    # C reste une éruption ordinaire mais alertée).
    lettre = eruption["classe"][0]
    if lettre == "X":
        titre_alerte = f"Éruption solaire majeure ({eruption['classe']})"
        em_titre = f"🚨 ÉRUPTION SOLAIRE MAJEURE ({eruption['classe']}) — MAXIMUM ATTEINT"
    elif lettre == "M":
        titre_alerte = f"Éruption solaire notable ({eruption['classe']})"
        em_titre = f"☀️ ÉRUPTION SOLAIRE NOTABLE ({eruption['classe']}) — MAXIMUM ATTEINT"
    else:
        titre_alerte = f"Éruption solaire ({eruption['classe']})"
        em_titre = f"☀️ ÉRUPTION SOLAIRE ({eruption['classe']}) — MAXIMUM ATTEINT"
    builder = aurora_embed(
        # Retour utilisateur 03/11 : le titre par défaut « AURORES
        # POLAIRES EN APPROCHE » sur un message qui ne parle QUE d'une
        # éruption était incohérent (capture réelle 23h45 : titre
        # aurores + Indice Kp « — ») → titre éruption dédié par classe
        # et champ Kp SUPPRIMÉ (aucun rapport avec une éruption).
        kp_index=None,
        event_title=em_titre,
        alert_level=titre_alerte,
        timestamp_text=(
            "Pic mesuré à "
            f"{formater_date_fr_long(eruption['pic_time'].replace(tzinfo=None) - eruption['pic_time'].utcoffset())} "
            "(heure de Paris)"
        ),
        visibility="Impact possible sous 1 à 3 jours (CME) — surveillance",
        event_class=eruption["classe"],
        narrative=(
            "La courbe X est redescendue : le maximum de cette éruption "
            "est atteint. Notre étoile a relâché un sursaut d'énergie ; "
            "si l'éjection associée vise la Terre, le choc arrivera dans "
            "un à trois jours. La Sentinelle surveille l'approche."
        ),
        subcategory="aurore_boreale",
        signal_level="📶📶📶",
        ref_id=ref_evenement("aurores", eruption["pic_time"], ""),
    )
    return builder.to_dict()


def construire_embed_swpc_alerte(alerte: dict) -> dict:
    """Embed privé commun aux alertes SWPC et à la veille trou coronal."""
    date = datetime.fromisoformat(alerte["date_evenement"])
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    horaire = formater_date_fr_long(date)
    builder = aurora_embed(
        kp_index=None,
        event_title=alerte.get("titre_embed") or alerte["titre"],
        alert_level=alerte.get("niveau") or "Météo spatiale",
        visibility=alerte.get("visibilite") or "À surveiller",
        narrative=alerte.get("description") or alerte["titre"],
        timestamp_text=f"Bulletin SWPC du {horaire} (heure de Paris)",
        subcategory="aurore_boreale",
        signal_level=alerte.get("signal_level") or "📶",
        image_url=alerte.get("image_url"),
        explication=alerte.get("explication"),
        suite=alerte.get("suite"),
        ref_id=ref_evenement("aurores", date, "SWPC"),
    )
    if alerte.get("image_legende"):
        builder.fields.append(("🖼️", "Image", alerte["image_legende"]))
    return builder.to_dict()


def _echelle_protons(flux_pfu: float) -> str:
    """Échelle NOAA des tempêtes de radiation selon le flux >= 10 MeV."""
    if flux_pfu >= 100000:
        return "S5"
    if flux_pfu >= 10000:
        return "S4"
    if flux_pfu >= 1000:
        return "S3"
    if flux_pfu >= 100:
        return "S2"
    return "S1"


def construire_embed_protons(protons: dict) -> dict:
    """Embed privé de la détection DIRECTE GOES des protons S1+.

    Sert de secours quand `alerts.json` ne publie pas d'ALTP. La vitesse
    solaire et les aurores ne sont pas promises : les protons sont un
    risque satellites/radio polaire, pas un signal d'aurore direct.
    """
    date = protons.get("time_tag") or datetime.now(timezone.utc)
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    flux = float(protons["flux_pfu"])
    echelle = _echelle_protons(flux)
    builder = aurora_embed(
        kp_index=None,
        event_title=f"☢️ TEMPÊTE DE RADIATION SOLAIRE — {echelle}",
        alert_level=f"{echelle} — protons ≥10 MeV : {flux:.1f} pfu",
        visibility="Pas d'aurores directes — risque satellites et radio polaire",
        narrative=(
            f"GOES a mesuré un flux de protons ≥10 MeV à {flux:.1f} pfu, "
            f"au-dessus du seuil S1 (10 pfu). Alerte de secours : aucun "
            f"bulletin ALTP n'a été publié. Ces protons peuvent perturber "
            f"les satellites et les communications polaires ; ils ne "
            f"produisent pas directement des aurores."),
        timestamp_text=f"Mesure GOES à {formater_date_fr_long(date)} (heure de Paris)",
        subcategory="aurore_boreale",
        signal_level="📶📶📶",
        ref_id=ref_evenement("aurores", date, "PROTONS"),
    )
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# Cycle principal
# ══════════════════════════════════════════════════════════════════

def _deja_traite(external_id: str) -> bool:
    return db.get_event_par_source("swpc", external_id) is not None


def _graphe_kp_png(kp_obs: list[dict], pic_kp: float | None = None) -> bytes | None:
    """PNG du graphe Kp 6h (retour 11/10). Jamais bloquant : None si
    PIL KO / données trop maigres / crash de dessin."""
    try:
        from sentinelle.core.graphe_kp import dessiner_graphe_kp

        return dessiner_graphe_kp(kp_obs, pic_kp=pic_kp)
    except Exception:
        logger.exception("Graphe Kp impossible (non bloquant)")
        return None


def _envoyer(payload: dict, event_id: int, graphe_png: bytes | None = None) -> bool:
    """Envoi avec pièce jointe si graphe dispo (retour 11/10) ; repli
    sans image propre (le message doit PARTIR, pas être retenu à
    l'image — une tempête en cours ne peut pas attendre un rendu)."""
    import asyncio

    if graphe_png:
        message_id = asyncio.run(discord_sender.send_embed_with_file(
            "aurores", payload, graphe_png, nom_fichier="graphe_kp.png"
        ))
        if message_id:
            db.enregistrer_message_discord(event_id, "alerte", message_id, "aurores")
            return True
        logger.warning("Graphe Kp non envoyé — alerte sans image")
    message_id = asyncio.run(discord_sender.send_embed("aurores", payload))
    if message_id:
        db.enregistrer_message_discord(event_id, "alerte", message_id, "aurores")
        return True
    logger.error("Échec d'envoi Discord — retry au prochain cycle")
    return False


def _creer_et_envoyer(n: dict, payload: dict, dry_run: bool,
                      graphe_png: bytes | None = None) -> tuple[int, bool]:
    """Crée l'événement (anti-doublon par clé d'épisode) et envoie.

    graphe_png (retour 11/10) : joint aux alertes d'ÉPISODE (ouverture /
    montée / suivi / clôture) et aux éruptions — pas aux alertes de
    tempête PRÉVUE (le graphe 6h OBSERVÉ ne dit rien d'un pic prévu).

    Retourne (actions, envoi_echoue) — `envoi_echoue` sert à ne PAS avancer
    le curseur NOAA quand l'alerte n'est pas partie (sinon l'éruption était
    perdue à jamais : le pic passait sous le curseur et ne serait jamais
    re-détecté).
    """
    if _deja_traite(n["external_id"]):
        return 0, False
    event_id = db.creer_event(
        categorie="aurores",
        titre=n["titre"],
        sous_categorie="aurore_boreale",
        description=n["description"],
        date_evenement=n["date_evenement"],
        statut="termine",  # phénomène instantané : rien à suivre ensuite
        donnees_brutes=n,
        source="swpc",
        external_id=n["external_id"],
    )
    if dry_run:
        logger.info("[DRY-RUN] %s", n["titre"])
        return 1, False
    if _envoyer(payload, event_id, graphe_png):
        logger.info("Alerte envoyée : %s", n["titre"])
        return 1, False
    # Envoi Discord échoué → event effacé pour un vrai retry au prochain
    # cycle (l'anti-doublon bloquait sinon ce « retry » à jamais).
    db.supprimer_event(event_id)
    return 0, True


def traiter_vent_rapide(vent: dict | None, now: datetime,
                        dry_run: bool = False,
                        ovation: dict | None = None) -> int:
    """Alerte DIRECTE de vent solaire rapide mesuré par ACE SWEPAM.

    Un seul message par épisode : l'état persistant `swpc_vent_rapide`
    reste actif tant que la vitesse ne passe pas sous le seuil bas
    (600 − 50 = 550 km/s) pendant 30 min. Aucun message de clôture.
    Le message est PRIVÉ (`prive_only`) : le relais public l'exclut.
    """
    if not vent or vent.get("vitesse_kms") is None:
        return 0
    try:
        vitesse = float(vent["vitesse_kms"])
    except (TypeError, ValueError):
        logger.warning("Vent rapide : vitesse illisible (%r)",
                       vent.get("vitesse_kms"))
        return 0

    etat = ((db.charger_state(VENT_RAPIDE_STATE_MODULE) or {})
            .get("donnees_etat") or {})
    if not isinstance(etat, dict):
        etat = {}

    if etat.get("actif"):
        etat["derniere_vitesse"] = vitesse
        try:
            pic = float(etat.get("pic_kms") or 0)
        except (TypeError, ValueError):
            pic = vitesse
        etat["pic_kms"] = max(pic, vitesse)

        if vitesse < VENT_RAPIDE_SEUIL_BAS_KMS:
            bas_depuis = etat.get("bas_depuis")
            if not bas_depuis:
                etat["bas_depuis"] = now.isoformat()
            else:
                try:
                    debut_bas = datetime.fromisoformat(bas_depuis)
                    if debut_bas.tzinfo is None:
                        debut_bas = debut_bas.replace(tzinfo=timezone.utc)
                    ecoule = (now - debut_bas).total_seconds()
                except (TypeError, ValueError):
                    ecoule = 0.0
                if ecoule >= VENT_RAPIDE_RETOMBE_MIN * 60:
                    if dry_run:
                        logger.info("[DRY-RUN] Fin de l'épisode de vent rapide "
                                    "(%.0f km/s sous %.0f)", vitesse,
                                    VENT_RAPIDE_SEUIL_BAS_KMS)
                        return 0
                    db.sauvegarder_state(
                        module=VENT_RAPIDE_STATE_MODULE,
                        dernier_id_traite=now.isoformat(),
                        donnees_etat={},
                    )
                    logger.info("Vent rapide : épisode terminé après %d min "
                                "sous %.0f km/s (pic %.0f km/s)",
                                VENT_RAPIDE_RETOMBE_MIN,
                                VENT_RAPIDE_SEUIL_BAS_KMS,
                                etat.get("pic_kms") or vitesse)
                    return 0
        else:
            # Retour au-dessus du seuil bas : le creux était passager.
            etat["bas_depuis"] = None

        if not dry_run:
            db.sauvegarder_state(
                module=VENT_RAPIDE_STATE_MODULE,
                dernier_id_traite=now.isoformat(),
                donnees_etat=etat,
            )
        return 0

    if vitesse < VENT_RAPIDE_SEUIL_KMS:
        return 0

    t = vent.get("time_tag") or now
    if not isinstance(t, datetime):
        t = now
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    t_utc = t.astimezone(timezone.utc)
    external_id = "vent-rapide-" + t_utc.strftime("%Y%m%dT%H%M")

    if dry_run:
        logger.info("[DRY-RUN] Vent solaire rapide : %.0f km/s (seuil %.0f)",
                    vitesse, VENT_RAPIDE_SEUIL_KMS)
        return 0

    nouvel_etat = {
        "actif": True,
        "debut": t_utc.isoformat(),
        "pic_kms": vitesse,
        "derniere_vitesse": vitesse,
        "bas_depuis": None,
    }
    if _deja_traite(external_id):
        # Trace déjà créée mais état perdu (redémarrage entre les deux) :
        # on réarme sans reposter le même épisode.
        db.sauvegarder_state(
            module=VENT_RAPIDE_STATE_MODULE,
            dernier_id_traite=now.isoformat(),
            donnees_etat=nouvel_etat,
        )
        return 0

    n = {
        "external_id": external_id,
        "titre": f"Vent solaire rapide — {vitesse:.0f} km/s (ACE)",
        "description": (f"ACE SWEPAM : {vitesse:.0f} km/s (médiane 15 min) — "
                        f"seuil {VENT_RAPIDE_SEUIL_KMS:.0f} km/s. "
                        "Message unique pour cet épisode."),
        "date_evenement": t_utc.isoformat(),
        "type": "vent_rapide",
        "vitesse_kms": vitesse,
        "seuil_kms": VENT_RAPIDE_SEUIL_KMS,
        # Garde-fou : ne jamais relayer cette alerte sur le serveur public.
        "prive_only": True,
    }
    payload = construire_embed_vent_rapide(vent, ovation=ovation)
    nb, echec = _creer_et_envoyer(n, payload, dry_run=False)
    if echec:
        # Discord a refusé : aucun état actif → rejeu au prochain cycle.
        return 0
    db.sauvegarder_state(
        module=VENT_RAPIDE_STATE_MODULE,
        dernier_id_traite=now.isoformat(),
        donnees_etat=nouvel_etat,
    )
    return nb


def traiter_alertes_swpc(now: datetime, dry_run: bool = False) -> int:
    """Relais PRIVÉ des alertes officielles SWPC.

    Le premier passage est un AMORÇAGE silencieux : il mémorise tout le
    stock courant sans envoyer, pour ne pas rejouer l'historique de
    `alerts.json`. Ensuite, chaque nouvelle alerte part une seule fois,
    identifiée par produit + numéro de série SWPC.
    """
    def etat_swpc(amorce: bool, vus: set[str], nb_alertes: int) -> dict:
        """État commun : `dernier_fetch` sert au diagnostic `/sante`."""
        return {
            "amorce": bool(amorce),
            "vus": sorted(vus)[-SWPC_ALERTES_MAX_VUS:],
            "dernier_fetch": now.isoformat(),
            "alertes_dernier_fetch": int(nb_alertes),
        }

    try:
        lignes = fetch_swpc_alerts()
    except requests.RequestException as e:
        logger.warning("SWPC alertes indisponibles : %s", e)
        return 0

    alertes = [a for a in (_analyser_alerte_swpc(ligne) for ligne in lignes) if a]
    etat = db.charger_state(SWPC_ALERTES_STATE) or {}
    donnees = etat.get("donnees_etat") or {}
    vus = set(donnees.get("vus") or [])
    amorce = bool(donnees.get("amorce"))

    if not amorce:
        if dry_run:
            logger.info("[DRY-RUN] SWPC : amorçage silencieux de %d alerte(s)",
                        len(alertes))
            return 0
        cles = sorted({a["external_id"] for a in alertes})
        db.sauvegarder_state(
            module=SWPC_ALERTES_STATE,
            dernier_id_traite=now.isoformat(),
            donnees_etat=etat_swpc(True, set(cles), len(alertes)),
        )
        logger.info("SWPC alertes : amorçage silencieux (%d alerte(s) vue(s))",
                    len(cles))
        return 0

    nouvelles = [a for a in alertes if a["external_id"] not in vus]
    nouvelles.sort(key=lambda a: a["date_evenement"])
    if not nouvelles:
        if not dry_run:
            db.sauvegarder_state(
                module=SWPC_ALERTES_STATE,
                dernier_id_traite=now.isoformat(),
                donnees_etat=etat_swpc(True, vus, len(alertes)),
            )
        return 0

    actions = 0
    for alerte in nouvelles:
        if dry_run:
            logger.info("[DRY-RUN] Alerte SWPC %s : %s",
                        alerte["produit_swpc"], alerte["titre"])
            continue
        if (str(alerte.get("produit_swpc") or "").upper().startswith("ALTP")
                and _protons_deja_signale(now)):
            logger.info("ALTP ignoré : protons déjà couverts par la détection GOES")
            vus.add(alerte["external_id"])
            db.sauvegarder_state(
                module=SWPC_ALERTES_STATE,
                dernier_id_traite=now.isoformat(),
                donnees_etat=etat_swpc(True, vus, len(alertes)),
            )
            continue
        payload = construire_embed_swpc_alerte(alerte)
        nb, echec = _creer_et_envoyer(alerte, payload, dry_run=False)
        if echec:
            logger.warning("Alerte SWPC non envoyée — rejeu au prochain cycle : %s",
                           alerte["titre"])
            db.sauvegarder_state(
                module=SWPC_ALERTES_STATE,
                dernier_id_traite=now.isoformat(),
                donnees_etat=etat_swpc(True, vus, len(alertes)),
            )
            break
        actions += nb
        vus.add(alerte["external_id"])
        db.sauvegarder_state(
            module=SWPC_ALERTES_STATE,
            dernier_id_traite=now.isoformat(),
            donnees_etat=etat_swpc(True, vus, len(alertes)),
        )
    return actions


def _etat_protons() -> dict:
    """État persistant de l'épisode de protons S1+ (détection directe)."""
    data = (db.charger_state(PROTONS_STATE_MODULE) or {}).get("donnees_etat") or {}
    return data if isinstance(data, dict) else {}


def _sauver_protons(now: datetime, etat: dict) -> None:
    db.sauvegarder_state(
        module=PROTONS_STATE_MODULE,
        dernier_id_traite=now.isoformat(),
        donnees_etat=etat,
    )


def _alerte_recente(prefixe: str, now: datetime, heures: int = 24) -> bool:
    """Un event SWPC de ce préfixe existe-t-il dans les dernières 24 h ?"""
    conn = db.get_connection()
    try:
        row = conn.execute(
            """
            SELECT 1 FROM events
            WHERE source = 'swpc'
              AND external_id LIKE ?
              AND date_evenement >= ?
            LIMIT 1
            """,
            (prefixe, (now - timedelta(hours=heures)).isoformat()),
        ).fetchone()
        return row is not None
    except Exception as exc:
        logger.warning("Protons : recherche ALTP/directe impossible : %s", exc)
        return False
    finally:
        conn.close()


def _altp_recent(now: datetime) -> bool:
    """`alerts.json` a-t-il déjà publié un ALTP récent ?"""
    return _alerte_recente("swpc-ALTP-%", now)


def _protons_deja_signale(now: datetime) -> bool:
    """Une détection directe GOES a-t-elle déjà couvert cet épisode ?"""
    etat = _etat_protons()
    if etat.get("actif") and etat.get("source") == "goes":
        return True
    return _alerte_recente("swpc-protons-%", now)


def traiter_protons_goes(now: datetime, dry_run: bool = False) -> int:
    """Détection DIRECTE des protons S1+ depuis GOES (privé uniquement).

    Secours si `alerts.json` ne publie pas d'ALTP. Seuil S1 = 10 pfu
    (>=10 MeV), fermeture sous 5 pfu pendant 30 min, un seul message par
    épisode. Si un ALTP récent existe, l'épisode est marqué couvert sans
    envoyer de doublon.
    """
    try:
        protons = fetch_protons_goes()
    except requests.RequestException as exc:
        logger.warning("GOES protons indisponibles : %s", exc)
        return 0
    if not protons:
        return 0
    try:
        flux = float(protons["flux_pfu"])
    except (KeyError, TypeError, ValueError):
        logger.warning("GOES protons : flux illisible (%r)", protons)
        return 0

    etat = _etat_protons()
    if etat.get("actif"):
        etat["derniere_pfu"] = flux
        try:
            pic = float(etat.get("pic_pfu") or 0)
        except (TypeError, ValueError):
            pic = flux
        etat["pic_pfu"] = max(pic, flux)
        if flux < PROTONS_RETOMBE_PFU:
            bas_depuis = etat.get("bas_depuis")
            if not bas_depuis:
                etat["bas_depuis"] = now.isoformat()
            else:
                try:
                    debut_bas = datetime.fromisoformat(bas_depuis)
                    if debut_bas.tzinfo is None:
                        debut_bas = debut_bas.replace(tzinfo=timezone.utc)
                    ecoule = (now - debut_bas).total_seconds()
                except (TypeError, ValueError):
                    ecoule = 0.0
                if ecoule >= PROTONS_RETOMBE_MIN * 60:
                    if dry_run:
                        logger.info("[DRY-RUN] Fin de l'épisode protons S1+")
                        return 0
                    _sauver_protons(now, {})
                    logger.info(
                        "Protons S1+ : épisode terminé après %d min sous %.0f pfu",
                        PROTONS_RETOMBE_MIN, PROTONS_RETOMBE_PFU,
                    )
                    return 0
        else:
            etat["bas_depuis"] = None
        if not dry_run:
            _sauver_protons(now, etat)
        return 0

    if flux < PROTONS_SEUIL_PFU:
        return 0

    t = protons.get("time_tag") or now
    if not isinstance(t, datetime):
        t = now
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    t_utc = t.astimezone(timezone.utc)

    nouvel_etat = {
        "actif": True,
        "source": "goes",
        "debut": t_utc.isoformat(),
        "pic_pfu": flux,
        "derniere_pfu": flux,
        "bas_depuis": None,
    }

    if _altp_recent(now):
        logger.info("Protons S1+ : ALTP récent présent — détection directe couverte")
        if not dry_run:
            nouvel_etat["source"] = "altp"
            _sauver_protons(now, nouvel_etat)
        return 0

    external_id = "swpc-protons-" + t_utc.strftime("%Y%m%dT%H%M")
    if _deja_traite(external_id):
        if not dry_run:
            _sauver_protons(now, nouvel_etat)
        return 0

    if dry_run:
        logger.info("[DRY-RUN] Protons GOES S1+ : %.1f pfu", flux)
        return 0

    echelle = _echelle_protons(flux)
    n = {
        "external_id": external_id,
        "titre": f"Radiation solaire {echelle} — protons {flux:.1f} pfu (GOES)",
        "description": (
            f"GOES : protons ≥10 MeV à {flux:.1f} pfu — seuil S1 = 10 pfu. "
            "Alerte de secours (aucun ALTP publié)."),
        "date_evenement": t_utc.isoformat(),
        "type": "swpc_protons",
        "echelle": echelle,
        "flux_pfu": flux,
        "produit_swpc": "GOES-PROTONS",
        "prive_only": True,
    }
    payload = construire_embed_protons(protons)
    nb, echec = _creer_et_envoyer(n, payload, dry_run=False)
    if echec:
        return 0
    _sauver_protons(now, nouvel_etat)
    return nb


def traiter_trou_coronal(now: datetime, dry_run: bool = False) -> int:
    """Veille PRIVÉE : trou coronal / flux rapide dans la prévision 3 jours.

    Un trou coronal n'est PAS une éruption : le message parle de risque
    accru, jamais d'aurores garanties. Une phrase de bulletin identique
    n'est envoyée qu'une fois (empreinte du texte).
    """
    try:
        texte = fetch_swpc_forecast()
    except requests.RequestException as e:
        logger.warning("SWPC prévision 3 jours indisponible : %s", e)
        return 0
    phrase = _phrase_trou_coronal(texte)
    if not phrase:
        return 0
    date = _date_forecast_swpc(texte)
    identifiant = "swpc-ch-" + hashlib.sha1(
        phrase.casefold().encode("utf-8")
    ).hexdigest()[:16]
    if _deja_traite(identifiant):
        return 0
    alerte = {
        "external_id": identifiant,
        "titre": "Trou coronal — flux rapide attendu",
        "description": (
            f"Le bulletin SWPC signale : « {phrase} »\n\n"
            "Un trou coronal libère un flux de vent solaire rapide. Les "
            "aurores ne sont pas garanties : il faut que le flux atteigne "
            "la Terre et que Bz devienne négatif. Si une éruption ou une "
            "CME s'y ajoute, le risque augmente."
        ),
        "date_evenement": date.isoformat(),
        "type": "coronal_hole",
        "prive_only": True,
        "echelle": "CH HSS",
        "produit_swpc": "3-day-forecast",
        "titre_embed": "🕳️ TROU CORONAL — FLUX RAPIDE ATTENDU",
        "niveau": "Veille météo spatiale — pas une tempête",
        "visibilite": ("Aurores possibles SI le flux arrive et SI Bz "
                       "devient sud"),
        "signal_level": "📶📶",
    }
    if dry_run:
        logger.info("[DRY-RUN] Veille trou coronal : %s", phrase[:120])
        return 0
    payload = construire_embed_swpc_alerte(alerte)
    nb, _echec = _creer_et_envoyer(alerte, payload, dry_run=False)
    return nb


def run_aurores(dry_run: bool = False) -> int:
    """Cycle complet (retourne le nombre d'actions Discord)."""
    actions = 0
    now = datetime.now(timezone.utc)
    # Une seule requête OVATION par cycle, partagée par tous les embeds.
    # Indisponible = None, jamais une probabilité inventée ni un crash.
    ovation = fetch_ovation()

    # ── 1. Tempête géomagnétique prévue (Kp ≥ 7) ──
    try:
        kp_entries = fetch_kp_forecast()
        tempete = detecter_tempete(kp_entries)
    except requests.RequestException as e:
        logger.error("SWPC Kp indisponible : %s", e)
        from sentinelle.core import superviseur

        superviseur.noter_execution("aurores", "echec")  # SWPC injoignable
        tempete, kp_entries = None, []

    if tempete:
        n = {
            "external_id": tempete["cle"],
            "titre": f"Tempête géomagnétique — Kp {tempete['pic_kp']:.1f}",
            "description": f"Pic Kp {tempete['pic_kp']:.1f} prévu ({_niveau_g(tempete['pic_kp'])})",
            "date_evenement": tempete["pic_time"].isoformat(),
            "type": "kp",
            # Retour réel 07/11 : sans `pic_kp`, le filtre public (Kp ≥ 8)
            # ne pouvait pas lire le niveau d'une PRÉVISION et relayait
            # jusqu'aux G3 (Kp 7) dans #alertes.
            "pic_kp": tempete["pic_kp"],
        }
        payload = construire_embed_tempete(tempete, ovation=ovation)
        nb, _echec = _creer_et_envoyer(n, payload, dry_run)
        actions += nb
        if _echec:
            # La tempête n'est pas partie : on NE marque pas son épisode,
            # le prochain cycle la re-détectera (clé d'épisode inchangée).
            pass

    # ── 1bis. Suivi d'ÉPISODE géomagnétique (machine à états, 10/10) ──
    # Fix SPAM : la clé glissante 3 h re-partait une alerte toutes les
    # 5 min. Désormais : ouverture → escalade G → rappel horaire →
    # clôture après 1 h sous le seuil (retour 08/11 : 6 h, trop long).
    vent = fetch_vent_solaire()
    # ── 1ter. Vent solaire RAPIDE mesuré par ACE (alerte directe) ──
    # Réutilise l'appel SWEPAM ci-dessus : aucune requête supplémentaire.
    # Un seul message par épisode ; état persistant `swpc_vent_rapide`.
    try:
        actions += traiter_vent_rapide(vent, now, dry_run, ovation=ovation)
    except Exception:
        logger.exception("Alerte vent rapide : erreur (non bloquant)")
    try:
        kp_obs = fetch_kp_observe()
    except requests.RequestException as e:
        logger.error("SWPC Kp 1-min indisponible : %s", e)
        kp_obs = []

    # Une dernière mesure trop ancienne n'est PAS l'état actuel : on ne
    # l'utilise ni pour ouvrir ni pour clore un épisode. Un silence de
    # NOAA ne doit jamais être interprété comme une retombée du Kp.
    kp_frais = bool(
        kp_obs
        and now - kp_obs[-1]["time_tag"] <= timedelta(minutes=KP_OBS_FRAICHEUR_MIN)
    )
    if kp_obs and not kp_frais:
        logger.warning(
            "Kp observé périmé (dernière mesure %s) : épisode non évalué",
            kp_obs[-1]["time_tag"].isoformat(),
        )
    kp_actuel = kp_obs[-1]["kp"] if kp_frais else 0.0
    t_actuel = kp_obs[-1]["time_tag"] if kp_frais else now
    try:
        if kp_frais:
            alerte_ep, cloture_ep = gerer_episode(kp_actuel, t_actuel, vent, now)
        else:
            alerte_ep = cloture_ep = None
    except Exception:
        logger.exception("Machine à états épisode : erreur (non bloquant)")
        alerte_ep = cloture_ep = None

    # Graphe Kp 6h (retour 11/10) : dessiné UNE fois par cycle, joint à
    # tout message d'épisode (ouverture/montée/suivi/clôture). PIL KO /
    # données maigres → None → envoi sans image (jamais bloquant).
    graphe_png = _graphe_kp_png(kp_obs) if kp_obs else None

    if alerte_ep:
        maxi = coincident(kp_actuel, vent)
        n = {
            "external_id": ("ep-ouverture-" + alerte_ep["pic_time"].strftime("%Y%m%dT%H%M")
                            if alerte_ep["type"] == "ouverture" else
                            "ep-suivi-" + now.strftime("%Y%m%dT%H%M")),
            "titre": f"Tempête géomagnétique ({alerte_ep['type']}) — Kp {kp_actuel:.1f}",
            "description": f"Suivi d'épisode — Kp OBSERVÉ {kp_actuel:.1f} ({_niveau_g(kp_actuel)})",
            "date_evenement": alerte_ep["pic_time"].isoformat(),
            "type": "kp_obs",
            # Retour réel 07/11 20:35 : sans `pic_kp`, le filtre public
            # (Kp ≥ 8) ne pouvait pas lire le niveau et a relayé une G1.
            "pic_kp": kp_actuel,
        }
        payload = construire_embed_episode(
            alerte_ep, kp_actuel, vent, maxi, ovation=ovation
        )
        nb, _echec = _creer_et_envoyer(n, payload, dry_run,
                                       graphe_png=graphe_png)
        actions += nb

    if cloture_ep:
        n = {
            "external_id": "ep-cloture-" + cloture_ep["debut"].strftime("%Y%m%dT%H%M"),
            "titre": f"✅ Tempête terminée — pic Kp {cloture_ep['pic_kp']:.1f}",
            "description": "Retombée sous le seuil : récapitulatif de l'épisode",
            "date_evenement": now.isoformat(),
            "type": "kp_cloture",
            "pic_kp": cloture_ep["pic_kp"],
        }
        payload = construire_embed_cloture(cloture_ep)
        nb, _echec = _creer_et_envoyer(n, payload, dry_run,
                                       graphe_png=graphe_png)
        actions += nb

    # ── 2. Éruptions solaires (GOES) — machine à états ──
    # Demande 19/11 : aucun message pendant la montée. On attend que
    # la courbe redescende clairement après le pic, puis on envoie UNE
    # SEULE alerte avec la classe du maximum. L'ancienne détection par
    # Curseur repartait à chaque nouveau pic glissant (spam 03/11) et
    # le message de début était ensuite édité (comportement retiré).
    # Le pic est MÉMORISÉ en BDD (`swpc_eruption`) et un envoi raté
    # conserve l'état (rejeu au prochain cycle).
    try:
        mesures = fetch_xrays()
    except requests.RequestException as e:
        logger.error("SWPC X-rays indisponible : %s", e)
        from sentinelle.core import superviseur

        superviseur.noter_execution("aurores", "echec")  # GOES KO
        mesures = []  # fenêtre vide → gerer_eruption ne décide RIEN
    actions += gerer_eruption(mesures, now, dry_run)

    # ── 3. Relais des alertes SWPC officielles (PRIVÉ uniquement) ──
    # Kp/éruptions restent gérés par les machines à états ci-dessus ; ce
    # pont couvre les autres produits SWL : radiation, blackout radio,
    # électrons, Type II/CME, burst 10 cm, veilles géomagnétiques.
    actions += traiter_alertes_swpc(now, dry_run)

    # ── 4. Protons GOES S1+ — secours si alerts.json ne publie pas d'ALTP ──
    # PRIVÉ uniquement : jamais relayé sur le serveur public.
    actions += traiter_protons_goes(now, dry_run)

    # ── 5. Veille trou coronal / flux rapide (PRIVÉ uniquement) ──
    actions += traiter_trou_coronal(now, dry_run)

    # Anti-spam actif : un épisode alerté n'est jamais ré-alerté (la clé
    # d'épisode couvre tous les buckets ≥ 7 consécutifs de la tempête).
    return actions
