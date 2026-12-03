"""
💥 SENTINELLE SPATIALE — Module COSMOS VIOLENT (4.2)

Trois familles d'événements (specs 4.3), deux sources actives :

1. ONDES GRAVITATIONNELLES — GraceDB (LIGO/Virgo/KAGRA), API publique
   sans clé. On ne garde que les superevents `category == 'Production'`
   hors injections (`INJ`, `HWINJ*`, pipeline matériel). `ADVOK` est
   seulement un avis de suivi EM ; `gw_id` marque une confirmation GW
   par GraceDB, pas une publication scientifique. Les VOEvents `RE`
   fournissent les rétractations, sans les déduire d'une disparition.
   Alternance campagnes/pauses techniques : des périodes sans alerte
   sont NORMALES (specs).
2. NOVAE + CLASSIFICATIONS SPECTROSCOPIQUES — ATel (Astronomer's
   Telegram), liste publique des derniers télégrammes : novae (M31…),
   supernovae classées par spectroscopie, flares VHE. Filtrage par
   mots-clés de titres (novae, supernova, gamma-ray, GRB…).
3. SUPERNOVAE BRILLANTES — le Transient Name Server ferme son API
   derrière une clé (401 sans compte) et sne.space a un certificat SSL
   auto-signé : les SNe arrivent via les CLASSIFICATIONS ATel en
   attendant une clé TNS officielle (gratuite) — limitation honnête
   notée dans la doc (specs : "à tester avant intégration définitive").

Anti-doublon par superevent_id / n° de télégramme (source_state).
Signal : 📶📶 pour une détection préliminaire, 📶📶📶 quand c'est
confirmé/spectroscopique.
"""

import html
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import cosmic_violent_embed
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core import gemini_utils


def _ref_gw(se: dict) -> str:
    """Réf GW = clé primaire (retour 07/10) : CSV-jour-{ID GraceDB}.

    L'ancien CSV-{id sans S, tronqué à 8}-GW écrasait la fin des IDs
    (S250206bo et S250206bw partageaient CSV-250206b-GW !) et n'était
    horodatée que par hasard. L'ID superevent est UNIQUE par construction
    → il devient le discriminant complet ; sa date encodée (S+YYMMDD)
    sert d'ancre temporelle (repli : maintenant)."""
    sid = str((se or {}).get("id") or "GW")
    m = re.match(r"S(\d{6})", sid)
    ancre = None
    if m:
        try:
            ancre = datetime.strptime("20" + m.group(1), "%Y%m%d").replace(
                hour=12, tzinfo=timezone.utc
            )
        except ValueError:
            ancre = None
    return ref_evenement(
        "cosmos_violent", ancre or datetime.now(timezone.utc), sid
    )
from sentinelle.core.mise_a_jour import notifier_mise_a_jour

logger = logging.getLogger(__name__)

GRACEDB_URL = "https://gracedb.ligo.org/api/superevents/"
ATEL_URL = "https://www.astronomerstelegram.org/?read=list"
TNS_URL_SEARCH = "https://www.wis-tns.org/api/get/search"
TNS_URL_OBJECT = "https://www.wis-tns.org/api/get/object"

# GraceDB : catégories à alerter. `Test` et `MDC` sont des essais /
# injections ; une catégorie Production peut encore porter un label d'injection.
GW_CATEGORIES = {"Production"}
GW_LABELS_INJECTION = {"INJ", "MOCK", "HWINJ"}
#: `ADVOK` = « EM advocate says event is okay » : le suivi électromagnétique
#: ne s'y oppose pas. Ce n'est PAS une confirmation astrophysique.
GW_LABELS_SUIVI_EM = {"ADVOK"}
#: Types de notices VOEvent documentés (IGWN : PR, IN, UP, RE).
#: Seul `RE` change le statut du candidat ; les autres sont conservés.
GW_VOEVENT_RETRACTATION = "RE"
#: Plafond nommé : une requête voevents par superevent récent, jamais 30.
GW_VOEVENTS_MAX_PAR_CYCLE = 8
#: Classes documentées par la notice IGWN (`event.classification`).
GW_CLASSES_DOCUMENTEES = ("BNS", "NSBH", "BBH", "Terrestrial", "MassGap", "Noise")
#: Propriétés conditionnelles documentées (`event.properties`).
GW_PROPRIETES_DOCUMENTEES = ("HasNS", "HasRemnant", "HasMassGap", "HasSSM")

_TIMESCALE_GPS = None


def _timescale_gps():
    """Table de temps Skyfield, chargée une seule fois.

    Skyfield est déjà une dépendance du projet (éphémérides). Sa table de
    secondes intercalaires est utilisée pour la conversion GPS → UTC ; on
    n'ajoute donc aucune dépendance et on ne code pas l'époque GPS à la main.
    """
    global _TIMESCALE_GPS
    if _TIMESCALE_GPS is None:
        from skyfield.api import load

        _TIMESCALE_GPS = load.timescale()
    return _TIMESCALE_GPS


def _gps_vers_utc(secondes: float) -> datetime | None:
    """Secondes GPS depuis 1980-01-06 → datetime UTC, secondes intercalaires incluses.

    GPS = TAI − 19 s. L'époque GPS correspond donc à 1980-01-06 00:00:19
    TAI. Skyfield applique ensuite la table TAI−UTC : une conversion naïve
    « époque + secondes » se trompe de 18 s aujourd'hui, ce qui peut changer
    la date UTC près de minuit. Une seconde intercalaire exacte (:60), que
    Python ne peut pas représenter, est normalisée à la seconde suivante.
    """
    try:
        valeur = float(secondes)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(valeur) or valeur < 0:
        return None
    try:
        ts = _timescale_gps()
        epoque = ts.tai(1980, 1, 6, 0, 0, 19.0)
        temps = ts.tai_jd(epoque.tai + valeur / 86400.0)
        date, seconde_intercalaire = temps.utc_datetime_and_leap_second()
    except (ValueError, OverflowError, OSError, ImportError) as exc:
        logger.warning("Conversion GPS/UTC impossible : %s", exc)
        return None
    if seconde_intercalaire:
        date += timedelta(seconds=1)
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone.utc)

# Troncature propre (retour récap 00h00 : « ...énergie pr » coupé en
# plein mot) : on coupe au dernier mot complet et on ajoute « … ».
def tronquer(texte: str, limite: int) -> str:
    texte = (texte or "").strip()
    if len(texte) <= limite:
        return texte
    couper = texte[: limite - 1].rsplit(" ", 1)[0].rstrip(" ,;:.-")
    return f"{couper} …"


# ATel : titres qui nous concernent (specs : novae, supernovae, sursauts gamma).
# ORDRE IMPORTANT : du plus spécifique au plus générique (le VHE flare
# de NGC 1275 matchait "gamma-ray" avant sa règle dédiée).
ATEL_PATTERNS = [
    (r"vhe gamma-ray flare", "flare VHE", "📶📶"),
    (r"gamma-ray (flare|burst)", "sursaut gamma", "📶📶"),
    (r"grb ?\d{6}", "sursaut gamma", "📶📶"),
    (r"supernov", "supernova", "📶📶📶"),
    (r"sn ?20\d{2}[a-z]+", "supernova", "📶📶📶"),
    (r"nova (candidate|in)", "nova", "📶📶"),
    (r"\bnova\b", "nova", "📶📶"),
    (r"gravitational wave", "ondes gravitationnelles", "📶📶"),
]

FENETRE_GW_JOURS = 3  # GraceDB "orderBy -created" → on lit les récents

# TNS (supernovae en direct) : fenêtre de recherche sur la date de
# PUBLICATION (discoverydate/announce), User-Agent obligatoire (l'API
# rejette les requêtes sans UA identifiable).
FENETRE_TNS_JOURS = 2
TNS_USER_AGENT = "SentinelleSpatiale/1.0 (bot Discord astro; Python)"

# Magnitude minimale : une SN plus faible que 18 est hors de portée d'un
# télescope amateur/Vespera et gonflerait le salon (le TNS en publie des
# dizaines par nuit).
TNS_MAG_MAX = 18.0

# Audit API 03/10 : le search TNS ne donne PAS la magnitude, donc CHAQUE
# résultat candidat coûte un get/object. La boucle était bornée par un
# `[:40]` MAGIQUE — donc non BudgetAPI, donc invisible : 1 search + 40
# get/object = 41 requêtes d'un cycle, en rafale, contre un quota TNS
# « fenêtre glissante de 60 s » dont le sous-quota search est le plus
# étroit (doc TNS « Getting started »). Le budget déclarait 18/cycle :
# une valeur DEVINÉE, que rien ne vérifiait.
#
# Deux garde-fous NOMMÉS, et le plafond retombe à 13 req/cycle
# (1 search + 12 fiches) largement sous le quota.
TNS_FICHES_MAX_PAR_CYCLE = 12
#: Espace entre deux get/object : 12 fiches étalées sur ~6 s, pas 41
#: requêtes en moins de 2 s. Le TNS ne renvoie pas d'erreur 429 mais
#: ignore les requêtes au-delà du quota — une fenêtre de 2 jours
#: silencieusement amputée. `time.sleep` est ici la politesse.
TNS_ESPACE_S = 0.5


def _etat(cle: str) -> dict:
    etat = db.charger_state(cle) or {}
    return etat.get("donnees_etat", {})


def _sauver_etat(cle: str, donnees: dict, dernier_id: str) -> None:
    db.sauvegarder_state(module=cle, dernier_id_traite=dernier_id, donnees_etat=donnees)


# ══════════════════════════════════════════════════════════════════
# 1. Ondes gravitationnelles (GraceDB)
# ══════════════════════════════════════════════════════════════════

def _labels_gw(se: dict) -> set[str]:
    labels = (se or {}).get("labels")
    if isinstance(labels, dict):
        labels = labels.get("data", [])
    if not isinstance(labels, (list, tuple, set)):
        return set()
    return {str(label) for label in labels if label}


def _date_gw(valeur) -> datetime | None:
    """Date GraceDB (ISO, « … UTC » ou GPS) en UTC.

    `t_0` est un nombre de secondes GPS. La conversion passe par Skyfield,
    qui connaît les secondes intercalaires ; l'ancienne addition naïve à
    l'époque GPS pouvait afficher le mauvais jour UTC près de minuit.
    """
    if valeur is None or isinstance(valeur, bool):
        return None
    if isinstance(valeur, (int, float)):
        return _gps_vers_utc(valeur)
    texte = str(valeur).strip().replace(" UTC", "+00:00").replace("Z", "+00:00")
    try:
        date = datetime.fromisoformat(texte)
    except ValueError:
        return None
    return date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date.astimezone(timezone.utc)


def _far_valide(far) -> float | None:
    """FAR en Hz si réel, fini et ≥ 0 ; sinon None (jamais de division)."""
    if isinstance(far, bool):
        return None
    try:
        valeur = float(far)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(valeur) or valeur < 0:
        return None
    return valeur


def _far_texte(far, est_limite_superieure: bool = False) -> str:
    """FAR en Hz + intervalle moyen, sans jamais parler de probabilité.

    Un FAR nul est conservé comme « nul » : il ne prouve pas une certitude
    (le taux de fond mesuré peut être nul sans que l'événement soit vrai).
    `far_is_upper_limit` est respecté : une borne supérieure n'est pas une
    mesure exacte du taux.
    """
    valeur = _far_valide(far)
    if valeur is None:
        if far is None:
            return "non fourni"
        return "non valide (valeur ignorée)"
    if valeur == 0:
        texte = (
            "0 Hz — taux nul dans l'échantillon de fond ; ne signifie pas "
            "une certitude ni une probabilité de détection"
        )
        if est_limite_superieure:
            texte += " (limite supérieure fournie par le pipeline)"
        return texte
    intervalle_s = 1.0 / valeur
    if intervalle_s >= 2 * 365.25 * 86400:
        intervalle = f"≈ 1 tous les {intervalle_s / (365.25 * 86400):.0f} ans"
    elif intervalle_s >= 86400:
        intervalle = f"≈ 1 tous les {intervalle_s / 86400:.0f} jours"
    elif intervalle_s >= 3600:
        intervalle = f"≈ 1 toutes les {intervalle_s / 3600:.0f} h"
    else:
        intervalle = f"≈ 1 toutes les {intervalle_s:.0f} s"
    prefixe = "≤ " if est_limite_superieure else ""
    suffixe = (
        " ; le pipeline fournit une limite supérieure, pas une mesure exacte"
        if est_limite_superieure else ""
    )
    return (
        f"{prefixe}{valeur:.2e} Hz (soit {intervalle} en moyenne — ordre de "
        f"grandeur, pas une garantie){suffixe}"
    )


def _probas_dict_gw(brut) -> tuple[list[tuple[str, float]], int]:
    """Probabilités valides d'un dictionnaire, sans normalisation.

    Les clés sont conservées telles quelles. Les booléens, valeurs non
    numériques, non finies ou hors [0, 1] sont comptés comme invalides et
    écartés individuellement ; aucune valeur n'est inventée ni ramenée dans
    l'intervalle.
    """
    if not isinstance(brut, dict):
        return [], 0
    valeurs: list[tuple[str, float]] = []
    invalides = 0
    for categorie, proba in brut.items():
        if not isinstance(categorie, str) or not categorie.strip():
            invalides += 1
            continue
        if isinstance(proba, bool):
            invalides += 1
            continue
        try:
            valeur = float(proba)
        except (TypeError, ValueError):
            invalides += 1
            continue
        if not math.isfinite(valeur) or not 0.0 <= valeur <= 1.0:
            invalides += 1
            continue
        valeurs.append((categorie.strip(), valeur))
    valeurs.sort(key=lambda item: item[1], reverse=True)
    return valeurs, invalides


def _classification_gw(se: dict) -> str:
    """Classification réellement exposée, sans la déduire de `p_astro`.

    Le contrat IGWN place les classes dans `event.classification` (BNS,
    NSBH, BBH, Terrestrial) et les propriétés dans `event.properties`.
    `p_astro` est traité séparément : un dictionnaire peut contenir des
    probabilités par catégorie, mais on ne suppose jamais que c'est le cas.
    """
    preferred = se.get("preferred_event_data")
    preferred = preferred if isinstance(preferred, dict) else {}
    classification = preferred.get("classification")
    if not isinstance(classification, dict):
        classification = se.get("classification")
    if isinstance(classification, dict):
        valeurs, invalides = _probas_dict_gw(classification)
        if valeurs:
            detail = " ; ".join(
                f"{nom} {valeur * 100:.0f} %" for nom, valeur in valeurs[:6]
            )
            total = sum(valeur for _, valeur in valeurs)
            if abs(total - 1.0) <= 1e-3:
                etat = "somme ≈ 1"
            else:
                etat = (
                    f"somme {total:.3f} — classification partielle, aucune "
                    "renormalisation"
                )
            texte = (
                f"{detail}. {etat}. Catégorie la plus probable : "
                f"{valeurs[0][0]} — probabilités du pipeline, pas une nature "
                "confirmée."
            )
            if invalides:
                texte += f" {invalides} valeur(s) invalide(s) ignorée(s)."
            return texte
        return (
            "classification fournie mais invalide ou illisible — aucune "
            "valeur exploitable, aucune catégorie inventée."
        )

    # Repli explicite : certains pipelines exposent un p_astro.json par
    # catégorie. On le reconnaît seulement si c'est un dictionnaire ; un
    # scalaire p_astro n'est PAS une classification.
    p_astro = preferred.get("p_astro") if "p_astro" in preferred else se.get("p_astro")
    if isinstance(p_astro, dict):
        valeurs, invalides = _probas_dict_gw(p_astro)
        if valeurs:
            detail = " ; ".join(
                f"{nom} {valeur * 100:.0f} %" for nom, valeur in valeurs[:6]
            )
            total = sum(valeur for _, valeur in valeurs)
            texte = (
                f"p_astro par catégorie : {detail}. Somme {total:.3f} — "
                "structure conservée sans renormalisation ; catégorie la plus "
                f"probable : {valeurs[0][0]}, pas une nature confirmée."
            )
            if invalides:
                texte += f" {invalides} valeur(s) invalide(s) ignorée(s)."
            return texte
        return (
            "p_astro fourni comme dictionnaire mais invalide ou illisible — "
            "aucune catégorie inventée."
        )
    if "PASTRO_READY" in _labels_gw(se) or "PASTRO_READY" in _labels_gw(preferred):
        return (
            "probabilités annoncées comme disponibles par le pipeline "
            "(PASTRO_READY) mais non exposées dans la réponse API récupérée."
        )
    return "non exposée dans les données récupérées (aucune catégorie inventée)."


def _p_astro_texte(se: dict) -> str | None:
    """Probabilité astrophysique globale si `p_astro` est un scalaire valide."""
    preferred = se.get("preferred_event_data")
    preferred = preferred if isinstance(preferred, dict) else {}
    if "p_astro" not in preferred and "p_astro" not in se:
        return None
    brut = preferred.get("p_astro") if "p_astro" in preferred else se.get("p_astro")
    if isinstance(brut, dict):
        return None  # traité comme catégories dans _classification_gw
    if brut is None or isinstance(brut, bool):
        return "p_astro présent mais non valide (valeur ignorée)."
    try:
        valeur = float(brut)
    except (TypeError, ValueError):
        return "p_astro présent mais non numérique (valeur ignorée)."
    if not math.isfinite(valeur) or not 0.0 <= valeur <= 1.0:
        return "p_astro hors bornes ou non fini (valeur ignorée)."
    return (
        f"p_astro = {valeur * 100:.1f} % — probabilité astrophysique globale "
        "du pipeline, pas une certitude."
    )


def _proprietes_gw(se: dict) -> str | None:
    """Propriétés probabilistes conditionnelles, si le pipeline les expose."""
    preferred = se.get("preferred_event_data")
    preferred = preferred if isinstance(preferred, dict) else {}
    proprietes = preferred.get("properties")
    if not isinstance(proprietes, dict):
        proprietes = se.get("properties")
    if not isinstance(proprietes, dict):
        return None
    valeurs, invalides = _probas_dict_gw(proprietes)
    if not valeurs:
        return None
    detail = " ; ".join(
        f"{nom} {valeur * 100:.0f} %" for nom, valeur in valeurs[:4]
    )
    texte = (
        f"Propriétés conditionnelles (probabilités du pipeline, pas des "
        f"mesures) : {detail}."
    )
    if invalides:
        texte += f" {invalides} valeur(s) invalide(s) ignorée(s)."
    return texte


def _significatif_gw(se: dict) -> bool | None:
    """Booléen `significant` explicitement fourni, jamais déduit du FAR."""
    preferred = se.get("preferred_event_data")
    preferred = preferred if isinstance(preferred, dict) else {}
    for source in (preferred, se):
        if "significant" in source and isinstance(source["significant"], bool):
            return source["significant"]
    return None


def _voevents_a_controler(
    resultats: list[dict], vus: set[str], controles: dict[str, str],
    limite: int = GW_VOEVENTS_MAX_PAR_CYCLE,
) -> set[str]:
    """Sélection persistante des superevents dont on vérifie les VOEvents.

    Priorité aux nouveaux candidats, puis aux événements contrôlés le plus
    anciennement (ou jamais). À nombre de requêtes constant, les mêmes
    superevents ne monopolisent donc plus le budget. Les échecs ne sont pas
    horodatés : ils repassent en tête au cycle suivant.
    """
    recents = [se for se in resultats if se.get("recent")]
    recents.sort(
        key=lambda se: (
            se["id"] in vus,
            controles.get(se["id"], ""),
            se.get("created") or "",
        )
    )
    return {se["id"] for se in recents[: max(0, limite)]}


def _statut_gw(se: dict) -> str:
    if se.get("retracte"):
        return "RÉTRACTÉ — ne plus considérer comme un candidat actif"
    if se.get("gw_confirme"):
        return (
            "confirmé GW par GraceDB (identifiant GW) — pas encore un "
            "résultat scientifique publié"
        )
    if se.get("advok"):
        return (
            "candidat en évaluation — suivi EM approuvé (ADVOK), "
            "pas une confirmation astrophysique"
        )
    return "candidat en évaluation — alerte préliminaire"


def _voevents_gw(sid: str, timeout: int = 15) -> dict:
    """Types de notices VOEvent d'un superevent, pour détecter `RE`."""
    r = requests.get(
        f"{GRACEDB_URL}{sid}/voevents/",
        params={"format": "json"},
        timeout=timeout,
        headers={"User-Agent": "SentinelleSpatiale/1.0"},
    )
    r.raise_for_status()
    donnees = r.json()
    if not isinstance(donnees, dict):
        return {"verifie": False, "types": [], "retracte": False}
    brut = donnees.get("voevents")
    if isinstance(brut, dict):
        brut = brut.get("data", [])
    types = []
    for evenement in brut if isinstance(brut, list) else []:
        if not isinstance(evenement, dict):
            continue
        type_notice = str(evenement.get("voevent_type") or "").upper()
        if type_notice:
            types.append(type_notice)
    return {
        "verifie": True,
        "types": types,
        "retracte": GW_VOEVENT_RETRACTATION in types,
    }


def _gw_est_injection(se: dict, labels: set[str]) -> bool:
    """Injection même dans Production : labels documentés ou pipeline explicite."""
    preferred = se.get("preferred_event_data")
    preferred = preferred if isinstance(preferred, dict) else {}
    pipeline = str(preferred.get("pipeline") or "").lower()
    return (
        bool(labels & GW_LABELS_INJECTION)
        or any(label.startswith("HWINJ") for label in labels)
        or pipeline in {"hardwareinjection", "vtinjection"}
        or str(preferred.get("search") or "").lower() == "vtinjection"
    )


def fetch_gw(etat: dict | None = None) -> list[dict]:
    """Superevents de production récents, qualifiés par les champs réels.

    `ADVOK` n'est qu'un avis de suivi EM ; `gw_id` est la seule marque
    GraceDB d'un GW confirmé. Les rétractations vivent dans les VOEvents
    (`RE`) et ne sont pas déduites d'une disparition de la liste.

    Les huit consultations VOEvents sont réparties entre les superevents
    récents : nouveaux candidats d'abord, puis ceux contrôlés le plus
    anciennement. L'état est fourni par `run_cosmos_violent` (source_state)
    et reste compatible avec les installations existantes.
    """
    etat = etat if isinstance(etat, dict) else _etat("cosmos_gw")
    vus = set(etat.get("vus", []))
    controles = etat.get("voevents_controles")
    controles = controles if isinstance(controles, dict) else {}
    r = requests.get(
        GRACEDB_URL,
        # Filtre SERVEUR : sans lui, le flux MDC (100 événements) remplit
        # la page et masque totalement les superevents Production.
        params={
            "format": "json", "results": 30, "orderBy": "-created",
            "query": "category: Production",
        },
        timeout=30,
        headers={"User-Agent": "SentinelleSpatiale/1.0"},
    )
    r.raise_for_status()
    resultats = []
    for se in r.json().get("superevents", []):
        if se.get("category") not in GW_CATEGORIES:
            continue  # Test / MDC = essais ou injections
        labels = _labels_gw(se)
        if _gw_est_injection(se, labels):
            continue
        preferred = se.get("preferred_event_data")
        preferred = preferred if isinstance(preferred, dict) else {}
        created = _date_gw(se.get("created"))
        t_0 = _date_gw(se.get("t_0"))
        recent = bool(
            created
            and datetime.now(timezone.utc) - created
            <= timedelta(days=FENETRE_GW_JOURS)
        )
        resultats.append({
            "id": se.get("superevent_id"),
            "source": "gracedb",
            "created": created.isoformat() if created else "",
            "created_iso": created.isoformat() if created else "",
            "t_0": t_0.isoformat() if t_0 else None,
            "far": se.get("far"),
            "far_is_upper_limit": bool(
                preferred.get("far_is_upper_limit")
                or se.get("far_is_upper_limit")
            ),
            "advok": bool(labels & GW_LABELS_SUIVI_EM),
            # Compatibilité : ce booléen ne signifie plus « ADVOK ».
            "confirme": bool(se.get("gw_id")),
            "gw_confirme": bool(se.get("gw_id")),
            "gw_id": se.get("gw_id"),
            "retracte": False,
            "voevents_verifies": False,
            "voevents_types": [],
            "recent": recent,
            "category": se.get("category"),
            "group": preferred.get("group"),
            "pipeline": preferred.get("pipeline"),
            "search": preferred.get("search"),
            "p_astro": (
                preferred.get("p_astro")
                if "p_astro" in preferred else se.get("p_astro")
            ),
            "classification": (
                preferred.get("classification")
                if "classification" in preferred else se.get("classification")
            ),
            "properties": (
                preferred.get("properties")
                if "properties" in preferred else se.get("properties")
            ),
            "significant": _significatif_gw(se),
            "preferred_event_data": preferred,
            "url": f"https://gracedb.ligo.org/superevents/{se.get('superevent_id')}/view/",
            "gcn": bool(labels & {"GCN_PRELIM_SENT", "GCN_INITIAL_SENT"}),
        })

    a_controler = _voevents_a_controler(resultats, vus, controles)
    index = {se["id"]: se for se in resultats}
    for sid in sorted(a_controler):
        try:
            voevents = _voevents_gw(str(sid))
        except Exception as exc:  # une notice indisponible ne bloque pas
            logger.warning("VOEvents GraceDB indisponibles pour %s : %s", sid, exc)
            continue
        se = index[sid]
        se["retracte"] = bool(voevents.get("retracte"))
        se["voevents_verifies"] = bool(voevents.get("verifie"))
        se["voevents_types"] = list(voevents.get("types") or [])
    return resultats


def _gw_est_alerter(se: dict, seen: set) -> bool:
    """Production + récent + non rétracté + pas déjà vu."""
    if se["id"] in seen or se.get("retracte"):
        return False
    created = _date_gw(se.get("created_iso") or se.get("created"))
    if created is None:
        return False
    return datetime.now(timezone.utc) - created <= timedelta(days=FENETRE_GW_JOURS)


def construire_embed_gw(se: dict) -> dict:
    retracte = bool(se.get("retracte"))
    confirme = bool(se.get("gw_confirme"))
    far_txt = _far_texte(
        se.get("far"), bool(se.get("far_is_upper_limit"))
    )
    classification = _classification_gw(se)
    p_astro_txt = _p_astro_texte(se)
    if p_astro_txt:
        classification = f"{classification}\n{p_astro_txt}"
    proprietes = _proprietes_gw(se)
    if proprietes:
        classification = f"{classification}\n{proprietes}"
    statut = _statut_gw(se)
    localisation = (
        "région probabiliste (carte HEALPix GraceDB) — aucune coordonnée "
        "ponctuelle ni distance ne sont fournies dans cette fiche API."
    )
    if retracte:
        narrative = (
            "Ce candidat a été RÉTRACTÉ par la collaboration : il est "
            "probablement non astrophysique. Il ne doit plus être présenté "
            "comme un candidat actif ; l'identifiant reste conservé pour la "
            "traçabilité."
        )
        signal = "⚠️"
    elif confirme:
        narrative = (
            "Le superevent a reçu un identifiant GW de GraceDB : la "
            "collaboration le traite comme un événement gravitationnel "
            "confirmé. Cela ne constitue pas encore un résultat scientifique "
            "publié ; la nature des objets reste une inférence probabiliste."
        )
        signal = "📶📶📶"
    else:
        narrative = (
            "Un excès cohérent a été détecté dans les détecteurs. C'est un "
            "CANDIDAT, pas une découverte confirmée : les paramètres et la "
            "classification peuvent être révisés, voire rétractés."
        )
        signal = "📶📶"
    pipeline_txt = " / ".join(
        str(valeur) for valeur in (
            se.get("group"), se.get("pipeline"), se.get("search")
        ) if valeur
    )
    source = (
        "GraceDB · LIGO/Virgo/KAGRA — "
        + ("candidat rétracté" if retracte else "candidat")
    )
    if pipeline_txt:
        source += f" · pipeline {pipeline_txt}"
    date_evenement = _date_gw(se.get("t_0") or se.get("created"))
    date_txt = None
    if date_evenement:
        paris = date_evenement.astimezone(ZoneInfo("Europe/Paris"))
        date_txt = (
            f"{date_evenement:%Y-%m-%d %H:%M} UTC "
            f"({paris:%Y-%m-%d %H:%M} à Paris)"
        )
    builder = cosmic_violent_embed(
        event_type="Candidat d'ondes gravitationnelles",
        designation=se["id"],
        distance=None,
        source=source,
        statut=statut,
        signification=far_txt,
        classification=classification,
        localisation=localisation,
        date_evenement=date_txt,
        narrative=narrative,
        subcategory="gw",
        signal_level=signal,
        ref_id=_ref_gw(se),
    )
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# 2. ATel — novae / supernovae / gamma
# ══════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════
# 2bis. Traduction FR des titres ATel (retour utilisateur 29/09 :
# "les titres et les infos sont en anglais, donc pas traduits")
# ══════════════════════════════════════════════════════════════

def _traduire_titres_atel(items: list[dict]) -> dict[int, str]:
    """Traduction FR groupée des titres ATel (UN appel Gemini pour tous).

    Retourne {n° de télégramme: titre FR}. Sans Gemini (pas de clé,
    saturation) : dict vide → les titres anglais restent affichés,
    jamais de perte d'information.
    """
    if not items:
        return {}
    service = gemini_utils._gemini_service()
    if not service:
        return {}
    lignes = "\n".join(f"{i['tel']}: {i['titre']}" for i in items)
    prompt = f"""Voici des titres de télégrammes d'astronomie (ATel), en anglais :
{lignes}

Traduis CHAQUE titre en français. Garde les désignations d'objets telles
quelles (AT 2026aabo, SN 2026pel, GRB 260928A, NGC 1275, M31, ZTF26abramlb…).

Réponds UNIQUEMENT en JSON valide : {{"17415": "titre traduit", ...}}
(les clés sont les numéros de télégramme)."""
    donnees = gemini_utils.demander_json(service, prompt, type_attendu=dict)
    if not isinstance(donnees, dict):
        logger.warning("Traduction ATel illisible — titres anglais conservés")
        return {}
    traductions = {}
    for item in items:
        fr = donnees.get(str(item["tel"]))
        if isinstance(fr, str) and fr.strip():
            traductions[item["tel"]] = fr.strip()
    return traductions


def fetch_atel() -> list[dict]:
    """Les derniers télégrammes ATel (titre + numéro), sans clé."""
    r = requests.get(ATEL_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    html = r.text
    items = re.findall(
        # Borne 300 (retour 02/10 : les titres > 160 étaient silencieusement
        # coupés par l'ancienne borne {10,160} — l'original complet sert à
        # la classification, la traduction ET le champ Source) :
        r'href="?[^">]*read=(\d+)[^">]*"?[^>]*>([^<]{10,300})', html
    )
    return [{"tel": int(num), "titre": titre.strip()} for num, titre in items]


# ══════════════════════════════════════════════════════════════
# Corps du télégramme ATel (retour 15/10, « Modifications à faire » :
# magnitude + date de découverte manquaient sur les fiches ATel).
# La LISTE des titres ne porte ni l'une ni l'autre : elles vivent dans
# le CORPS du télégramme (structure réelle vérifiée sur ATel #18103,
# 7,9 Ko) : plaque photométrique « <th>Magnitude</th> » (une ligne
# <tr> par filtre : g'/r'/i' → 14.830 …) et phrase « <nom> was
# discovered on 2026 September 25 by … ». UNE requête light par
# NOUVELLE annonce seulement (jamais les déjà-vus) — budget cf.
# budget_api.py.
# ══════════════════════════════════════════════════════════════

# Mois ATel (anglais) → numéro : « 2026 September 25 » → 2026-09-25.
_MOIS_EN = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12,
}


def _extraire_magnitude(corps: str) -> str | None:
    """Magnitude la plus BRIGHT des lignes photométriques (min numerique)."""
def _extraire_magnitude(corps: str) -> str | None:
    """Magnitude la plus BRIGHT des lignes photométriques (min numerique)."""
    mags = re.findall(
        r"<tr>(?:\s*<td>[^<]*</td>){4}\s*<td>(\d+\.\d+)</td>",
        corps,
    )
    if not mags:
        return None
    valeurs = [float(m) for m in mags]
    return f"{min(valeurs):.1f} (photométrie ATel)"


def _extraire_date_decouverte(corps: str) -> str | None:
    """Phrase « … was discovered on 2026 September 25 … » → « 25/09/2026 ».

    Le corps peut contenir des balises (liens TNS au milieu de la
    phrase, cf. ATel #18103 réel) : on les retire LOCALEMENT avant le
    match — l'extraction magnitude, elle, a besoin des balises."""
    texte = re.sub(r"<[^>]+>", " ", corps)
    m = re.search(
        r"discovered on (\d{4}) (\w+) (\d{1,2})",
        texte, re.I,
    )
    if not m:
        return None
    mois = _MOIS_EN.get(m.group(2).lower())
    if not mois:
        return None
    try:
        d = datetime(int(m.group(1)), mois, int(m.group(3)))
    except ValueError:
        return None
    return d.strftime("%d/%m/%Y")


# ── Galaxie hôte (retour 12/11, ATel #18151) ──────────────────────
# « discovered by ATLAS in NGC 1433 » vit dans le CORPS du télégramme,
# pas dans le titre. Le champ dédié évite de la noyer dans « Distance ».
# Noms assez explicites pour être extraits sans faux positif (on ne
# prend pas « SN 2026ahvu » pour une galaxie).
_GALAXIE_NOM = (
    r"(?P<galaxie>(?:NGC|IC|UGC|PGC|CGCG|MCG|ESO|SDSS|2MASX|2MASS)"
    r"\s*[+-]?\s*\d+(?:[-–]\d+)*[A-Za-z]?|M\s*\d+)"
)
_GALAXIE_CONTEXTE = re.compile(
    r"(?:host galaxy|galaxie hôte|in the (?:nearby )?galaxy|in)\s+"
    + _GALAXIE_NOM,
    re.IGNORECASE,
)
_GALAXIE_SIMPLE = re.compile(_GALAXIE_NOM, re.IGNORECASE)


def _extraire_galaxie_hote(corps: str = "", titre: str = "") -> str | None:
    """Galaxie hôte citée par un ATel (ex. « ... in NGC 1433 »).

    Le corps est la source la plus fiable (#18151 : « discovered by
    ATLAS in NGC 1433 ») ; le titre sert de repli (#18148 : « ... in
    NGC 1433 »). On privilégie les formulations explicites pour ne pas
    confondre avec une galaxie de comparaison, puis on retombe sur le
    premier nom de galaxie reconnu.
    """
    for source in (corps, titre):
        texte = html.unescape(re.sub(r"<[^>]+>", " ", source or ""))
        for motif in (_GALAXIE_CONTEXTE, _GALAXIE_SIMPLE):
            m = motif.search(texte)
            if m:
                return " ".join(m.group("galaxie").split())
    return None


def _corriger_entites(texte: str) -> str:
    """Entités HTML des flux ATel (§5 : `html.unescape` sur TITRE et
    LIEN avant tout affichage — sorti littéralement « g&#39;r&#39;i&#39; »
    dans le salon le 13/10, ATel #18103)."""
    return html.unescape(texte or "")


def fetch_atel_body(tel: int) -> str:
    """Corps du télégramme, avec BALISES — l'extraction magnitude lit la
    table photométrique (th/tr/td), l'extraction "découverte" dé-tagge
    localement. Les entités HTML sont dégaîties UNE fois pour toutes
    les extractions.
    Lève RequestException — le cycle gère la dégradation."""
    r = requests.get(
        ATEL_URL, params={"read": tel},
        timeout=30, headers={"User-Agent": "Mozilla/5.0"},
    )
    r.raise_for_status()
    return _corriger_entites(r.text)


# ══════════════════════════════════════════════════════════════
# 2ter. TNS — supernovae EN DIRECT (Transient Name Server, IAU)
# Le TNS est le registre OFFICIEL : une SN y est publiée dès sa
# découverte, bien avant le télégramme ATel de la communauté.
# API : POST get/search (clé + UA obligatoires, gratuite sur inscription
# à https://www.wis-tns.org/user/register). Sans clé → dégradation
# propre : les SNe continuent d'arriver via les classifications ATel.
# ══════════════════════════════════════════════════════════════

def _tns_headers() -> dict:
    return {"User-Agent": TNS_USER_AGENT}


def fetch_tns(api_key: str | None = None, jours: int = FENETRE_TNS_JOURS) -> list[dict]:
    """Les supernovae publiées dans la fenêtre (get/search → get/object).

    Retourne [] sans clé (dégradation propre — jamais d'exception vers
    le cycle, l'ATel reste la source de secours).
    """
    api_key = api_key or config.TNS_API_KEY
    if not api_key:
        logger.info("TNS : pas de clé (TNS_API_KEY) — SNe via ATel seulement")
        return []

    depuis = (datetime.now(timezone.utc) - timedelta(days=jours)).strftime("%Y-%m-%d")
    payload = {
        "api_key": api_key,
        "format": "json",
        "discovered_period": jours,
        "published_period": jours,
        "class": "SN",           # supernovae uniquement (pas les AT non classés)
    }
    try:
        r = requests.post(
            TNS_URL_SEARCH,
            data={"api_key": api_key, "data": json.dumps(payload)},
            headers=_tns_headers(), timeout=30,
        )
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("TNS get/search indisponible : %s", exc)
        return []

    resultats = []
    candidats = (data.get("data", {}) or {}).get("results", [])
    if len(candidats) > TNS_FICHES_MAX_PAR_CYCLE:
        logger.info(
            "TNS : %d candidats, on n'en détaille que %d (quota 60 s + "
            "les plus faibles magnitudes arrivent en tête du search)",
            len(candidats), TNS_FICHES_MAX_PAR_CYCLE,
        )
    for item in candidats[:TNS_FICHES_MAX_PAR_CYCLE]:
        nom = (item.get("objname") or "").strip()
        prefixe = (item.get("prefix") or "").strip()
        if not nom:
            continue
        # Le search ne donne pas la magnitude → fiche complète par objet
        if resultats or TNS_ESPACE_S:
            time.sleep(TNS_ESPACE_S)  # étale le quota, voir TNS_ESPACE_S
        fiche = _tns_fiche(api_key, f"{prefixe}{nom}" if prefixe else nom)
        if fiche:
            resultats.append(fiche)
    return resultats


def _tns_fiche(api_key: str, nom: str) -> dict | None:
    """Fiche complète d'une SN (get/object) : mag, découverte, type, hôte."""
    payload = {"api_key": api_key, "objname": nom}
    try:
        r = requests.post(
            TNS_URL_OBJECT,
            data={"api_key": api_key, "data": json.dumps(payload)},
            headers=_tns_headers(), timeout=30,
        )
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("TNS get/object %s : %s", nom, exc)
        return None

    d = (data.get("data", {}) or {})
    reponses = d.get("reply", []) or []
    if not reponses:
        return None
    obj = reponses[0]

    # Mag : dernière photométrie disponible
    mag = None
    photometries = obj.get("photometry", []) or []
    for ph in photometries:
        try:
            mag = float(ph["value"])
            break
        except (KeyError, TypeError, ValueError):
            continue
    if mag is None or mag >= TNS_MAG_MAX:
        return None

    discovery = (obj.get("discoverydate") or "")[:10]
    hote = (obj.get("hostname") or "").strip()
    return {
        "nom": nom,
        "type": (obj.get("type") or "SN").strip(),
        "mag": round(mag, 1),
        "discovery": discovery,
        "hote": hote or "—",
        "ra": obj.get("ra"), "dec": obj.get("dec"),
        "url": f"https://www.wis-tns.org/object/{nom}",
    }


def construire_embed_tns(sn: dict) -> dict:
    """Alerte supernova EN DIRECT (signal 📶📶 — candidate IAU officielle,
    classification spectroscopique = étape suivante)."""
    builder = cosmic_violent_embed(
        event_type="Supernova (mort explosive d'une étoile)",
        designation=f"{sn['nom']} — mag {sn['mag']}",
        # Retour 12/11 : la galaxie hôte a son propre champ — elle ne
        # détourne plus le libellé « Distance » (qui n'en est pas une).
        distance=None,
        galaxie_hote=sn["hote"] if sn["hote"] not in ("", "—") else None,
        source=(
            f"TNS · Transient Name Server — découverte {sn['discovery']}, "
            f"type {sn['type']}"
        ),
        narrative=(
            "Une étoile vient de mourir en éclat : plus brillante qu'une "
            "galaxie entière le temps de quelques semaines. Détectée en "
            "direct par le registre officiel de l'Union astronomique — "
            "les spectres d'expertise arrivent dans les prochaines nuits."
        ),
        subcategory="supernovae",
        signal_level="📶📶",
        # Clé primaire (retour 09/10) : l'ancien CSV-{jour}-TNS donnait la
        # MÊME réf à toutes les supernovae découvertes le même jour. L'ancre
        # reste le jour de découverte (12h UTC), le discriminant est le NOM
        # officiel de l'objet — unique par construction côté TNS.
        ref_id=ref_evenement(
            "cosmos_violent",
            f"{sn['discovery']}T12:00:00+00:00",
            sn["nom"],
            code="CSV",
        ),
    )
    return builder.to_dict()


# Plafond NOMMÉ de fetchs de corps ATel par cycle (règle audit
# statique : un littéral qui borne une boucle réseau doit être nommé
# pour entrer dans le budget). 5 nouvelles annonces au même cycle =
# journée très active ; au-delà, la fiche part sans magnitude/date
# (fièrement re-rattrapée par les sources suivantes si relevant).
ATEL_CORPS_MAX_PAR_CYCLE = 5

#: Plafond du titre ATel conservé en BDD (le public le relit). 80 coupait
#: « SN … » (ATel #18146, 09/11) : le nom de l'objet disparaissait. 190
#: laisse la marge nécessaire sous la limite Discord de 256 (emoji +
#: préfixe de type du privé inclus).
ATEL_TITRE_MAX = 190


def classer_atel(titre: str) -> tuple[str, str] | None:
    """(type, signal) si le titre correspond à une catégorie specs, sinon None."""
    bas = titre.lower()
    for pattern, type_evt, signal in ATEL_PATTERNS:
        if re.search(pattern, bas):
            return (type_evt, signal)
    return None


def construire_embed_atel(item: dict, type_evt: str, signal: str,
                          titre_fr: str | None = None,
                          magnitude: str | None = None,
                          date_decouverte: str | None = None,
                          galaxie_hote: str | None = None) -> dict:
    TYPE_FR = {
        "nova": "Nova (explosion thermonucléaire sur naine blanche)",
        "supernova": "Supernova (mort explosive d'une étoile)",
        "sursaut gamma": "Sursaut gamma (l'explosion la plus violente de l'Univers)",
        "flare VHE": "Éruption gamma très haute énergie",
        "ondes gravitationnelles": "Événement d'ondes gravitationnelles",
    }
    # Retour utilisateur 29/09 : titre affiché en FR (traduit), l'original
    # reste dans le champ Source (traçabilité scientifique).
    # Retour 02/10 (ATel #18060, « radiogalaxie NGC … ») : la limite de 110
    # coupait PILE avant le nom de la galaxie (NGC 1275 invisible) et la
    # source [:80] coupait « NGC » en plein mot → limites relevées et
    # troncature TOUJOURS au mot complet (tronquer). Plafond 190 : marge
    # titre Discord 256 moins l'emoji, le séparateur « — » et le libellé
    # de type le plus long (58 car.) — discord.py refuse au-delà de 256.
    designation = tronquer(titre_fr or item["titre"], ATEL_TITRE_MAX)
    builder = cosmic_violent_embed(
        event_type=TYPE_FR.get(type_evt, type_evt),
        designation=designation,
        # Retour 15/10 : le field Distance « Voir le télégramme (distance
        # en cours d'estimation) » disparaît — inventé pour combler le vide,
        # il mentait (l'ATel ne le donne que rarement). Il reviendra SANS
        # mensonge si une source un jour fournit la vraie valeur.
        distance=None,
        # Retour 15/10 fix 4 : entités HTML dégaîties (g&#39;r&#39;i&#39;
        # sortait littéralement dans le salon, ATel #18103) — le titre est
        # dégaît ICI plutôt qu'à la collecte, pour que le garde-fou
        # survive à toute nouvelle source (même contrat que le §RSS).
        source=f"ATel #{item['tel']} · {_corriger_entites(tronquer(item['titre'], 200))}",
        magnitude=magnitude,
        date_decouverte=date_decouverte,
        # Retour 12/11 (ATel #18151) : la galaxie hôte est extraite du
        # corps (« ... in NGC 1433 ») et affichée dans son propre champ.
        galaxie_hote=galaxie_hote,
        narrative=(
            "Le ciel transitoire est imprévisible : une explosion vient d'être "
            "signalée par la communauté des observatoires. Les chasseurs de "
            "comètes savent à quel point ces éclairs éphémères méritent l'œil. "
        ),
        subcategory=type_evt.replace(" ", "_"),
        signal_level=signal,
        # Clé primaire (retour 07/10) : le n° de télégramme ATel est
        # unique par construction → discriminant naturel.
        ref_id=ref_evenement(
            "cosmos_violent", datetime.now(timezone.utc), f"AT{item['tel']}"
        ),
    )
    # CONTRAT : comme tous les modules, on retourne l'embed SEUL
    # (to_dict()) — discord_sender fait lui-même le wrapping "embeds":
    return builder.to_dict()


# ══════════════════════════════════════════════════════════════════
# Cycle
# ══════════════════════════════════════════════════════════════════

def run_cosmos_violent(dry_run: bool = False) -> int:
    """GW (GraceDB) + novae/SNe/GRB (ATel) → alertes temps réel."""
    actions = 0
    import asyncio

    # ── Ondes gravitationnelles ──────────────────────────────────
    try:
        etat_gw = _etat("cosmos_gw")
        gws = fetch_gw(etat_gw)
        seen_gw = set(etat_gw.get("vus", []))
        annonces_gw = dict(etat_gw.get("annonces", {}))  # {id: 0 candidat / 1 GW}
        retractes_gw = set(etat_gw.get("retractes", []))
        retractations_annoncees = set(etat_gw.get("retractations_annoncees", []))
        controles_gw = dict(etat_gw.get("voevents_controles", {}))
        maintenant_iso = datetime.now(timezone.utc).isoformat()
        if "annonces" not in etat_gw:
            # Migration douce : les events annoncés AVANT cette fonctionnalité
            # étaient affichés avec leur état du moment → pas de fausse MAJ
            # au premier cycle (seules les NOUVELLES transitions comptent).
            annonces_gw = {sid: 1 for sid in seen_gw}

        for se in gws:
            sid = se["id"]
            if se.get("voevents_verifie"):
                # Horodatage seulement après une consultation réussie : un
                # échec réseau repassera en tête au cycle suivant.
                controles_gw[sid] = maintenant_iso
            deja_retracte = sid in retractes_gw
            if se.get("retracte") or deja_retracte:
                # Une rétractation est une information scientifique : on
                # conserve l'identifiant, on ne rediffuse JAMAIS le candidat
                # comme actif, et on n'annonce la rétractation qu'une fois.
                retractes_gw.add(sid)
                se["retracte"] = True
                seen_gw.add(sid)
                if sid not in retractations_annoncees:
                    event_existant = db.get_event_par_source("gracedb", sid)
                    annonce_ok = True
                    if event_existant and not dry_run:
                        annonce_ok = bool(notifier_mise_a_jour(
                            event_id=event_existant["id"],
                            resume=(
                                f"Le candidat d'ondes gravitationnelles {sid} a "
                                "été RÉTRACTÉ par la collaboration : il ne doit "
                                "plus être considéré comme actif."
                            ),
                            categorie="cosmos_violent",
                            objet=f"Candidat rétracté {sid}",
                            sous_categorie="gw",
                            nouvel_embed=construire_embed_gw(se),
                            details="Statut : candidat → rétracté (VOEvent RE)",
                            ref_id=_ref_gw(se),
                        ))
                        if annonce_ok:
                            actions += 1
                    if annonce_ok:
                        # Un échec d'envoi ne marque pas l'annonce : la
                        # rectification sera retentée, sans rediffuser le
                        # candidat comme actif (il est déjà dans `retractes`).
                        retractations_annoncees.add(sid)
                continue
            if sid in seen_gw:
                # Déjà vu : un identifiant GW (pas ADVOK) est-il arrivé ?
                if se.get("gw_confirme") and annonces_gw.get(sid, 0) == 0:
                    event_existant = db.get_event_par_source("gracedb", sid)
                    annonce_ok = True
                    if event_existant and not dry_run:
                        annonce_ok = bool(notifier_mise_a_jour(
                            event_id=event_existant["id"],
                            resume=(
                                f"GraceDB a attribué un identifiant GW au "
                                f"superevent {sid} : il est désormais traité "
                                "comme un événement gravitationnel confirmé "
                                "par la base, pas comme une publication "
                                "scientifique définitive."
                            ),
                            categorie="cosmos_violent",
                            objet=f"Candidat d'ondes gravitationnelles {sid}",
                            sous_categorie="gw",
                            nouvel_embed=construire_embed_gw(se),
                            details="Statut : candidat → confirmé GW par GraceDB",
                            ref_id=_ref_gw(se),
                        ))
                        if annonce_ok:
                            actions += 1
                    if annonce_ok:
                        annonces_gw[sid] = 1
                continue
            if not _gw_est_alerter(se, seen_gw):
                continue
            payload = construire_embed_gw(se)
            if dry_run:
                logger.info(
                    "[DRY-RUN] GW %s (statut : %s)",
                    sid, _statut_gw(se),
                )
                actions += 1
                continue
            message_id = asyncio.run(
                discord_sender.send_embed("cosmos_violent", payload, subcategory="gw")
            )
            if message_id:
                event_id = db.creer_event(
                    categorie="cosmos_violent",
                    titre=f"Candidat d'ondes gravitationnelles {sid}",
                    sous_categorie="gw",
                    description=(
                        f"Statut : {_statut_gw(se)} ; FAR : "
                        f"{_far_texte(se.get('far'), bool(se.get('far_is_upper_limit')))}"
                    ),
                    date_evenement=se.get("t_0") or se.get("created"),
                    statut="termine",
                    donnees_brutes=se,
                    source="gracedb",
                    external_id=sid,
                )
                db.enregistrer_message_discord(event_id, "detection", message_id, "cosmos_violent")
                seen_gw.add(sid)
                annonces_gw[sid] = 1 if se.get("gw_confirme") else 0
                actions += 1
                logger.info("GW annoncée : %s", sid)
        if not dry_run and seen_gw:
            _sauver_etat(
                "cosmos_gw",
                {
                    "vus": sorted(seen_gw)[-200:],
                    "annonces": annonces_gw,
                    # Une rétractation ne doit JAMAIS être oubliée : ces deux
                    # listes ne sont pas tronquées, contrairement au cache des
                    # identifiants vus. Leur volume réel est faible.
                    "retractes": sorted(retractes_gw),
                    "retractations_annoncees": sorted(retractations_annoncees),
                    "voevents_controles": dict(
                        sorted(controles_gw.items(), key=lambda item: item[1])[-200:]
                    ),
                },
                sorted(seen_gw)[-1],
            )
    except requests.RequestException as exc:
        logger.error("GraceDB injoignable : %s", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("cosmos_violent", "echec")  # GraceDB KO

    # ── ATel : novae / SNe / GRB ─────────────────────────────────
    try:
        items = fetch_atel()
        etat_atel = _etat("cosmos_atel")
        seen_atel = set(etat_atel.get("vus", []))
        # Retour utilisateur 29/09 : titres ATel traduits en FR — UN appel
        # Gemini groupé pour tous les télégrammes à annoncer ce cycle.
        # (Pas d'appel en dry-run : coût/token inutile pour une simulation.)
        a_traduire = [
            it for it in items
            if classer_atel(it["titre"]) and it["tel"] not in seen_atel and not dry_run
        ]
        traductions = _traduire_titres_atel(a_traduire)
        nb_corps_fetches = 0
        for item in items:
            classe = classer_atel(item["titre"])
            if not classe or item["tel"] in seen_atel:
                continue
            type_evt, signal = classe
            # Retour 12/11 (ATel #18151) : la galaxie hôte vit dans le
            # corps, pas dans le titre. Le titre sert de repli immédiat
            # (#18148 : « ... in NGC 1433 »), le corps affine ensuite.
            galaxie_hote = _extraire_galaxie_hote("", item["titre"])
            # Retour 15/10 (fix 2+3) : magnitude + date de découverte =
            # le CORPS du télégramme, une requête light par NOUVELLE
            # annonce uniquement (les déjà-vus ne re-frappent jamais).
            # En dry-run : pas d'appel réseau (le cycle n'enverra rien).
            # Un corps indisponible ne bloque PAS l'annonce : la fiche
            # part sans magnitude ni date (dégradation propre, §6).
            magnitude = date_decouverte = None
            if not dry_run and nb_corps_fetches < ATEL_CORPS_MAX_PAR_CYCLE:
                nb_corps_fetches += 1
                try:
                    corps = fetch_atel_body(item["tel"])
                    magnitude = _extraire_magnitude(corps)
                    date_decouverte = _extraire_date_decouverte(corps)
                    galaxie_hote = (
                        _extraire_galaxie_hote(corps, item["titre"])
                        or galaxie_hote
                    )
                except requests.RequestException as exc:
                    logger.warning(
                        "ATel #%d : corps indisponible (%s) — fiche sans "
                        "magnitude/date", item["tel"], exc,
                    )
            # Le public relit donnees_brutes : la galaxie hôte doit y
            # survivre pour que sa carte ne perde pas l'information.
            item["galaxie_hote"] = galaxie_hote
            if dry_run:
                logger.info(
                    "[DRY-RUN] ATel #%d — %s — %s", item["tel"], type_evt, item["titre"][:60]
                )
                actions += 1
                continue
            payload = construire_embed_atel(
                item, type_evt, signal, titre_fr=traductions.get(item["tel"]),
                magnitude=magnitude,
                date_decouverte=date_decouverte,
                galaxie_hote=galaxie_hote,
            )
            message_id = asyncio.run(
                discord_sender.send_embed("cosmos_violent", payload, subcategory=type_evt.replace(" ", "_"))
            )
            if message_id:
                event_id = db.creer_event(
                    categorie="cosmos_violent",
                    # Titre FR (traduit) si disponible → le récap 00h00
                    # cite l'alerte en français, pas le télégramme brut.
                    # 190, pas 80 : le public relit ce titre (ATel #18146
                    # affichait « SN … » sans le nom 2026sqf).
                    titre=tronquer(
                        traductions.get(item["tel"]) or item["titre"],
                        ATEL_TITRE_MAX,
                    ),
                    sous_categorie=type_evt.replace(" ", "_"),
                    description=None,
                    date_evenement=None,
                    statut="termine",
                    donnees_brutes=item,
                    source="atel",
                    external_id=str(item["tel"]),
                )
                db.enregistrer_message_discord(event_id, "detection", message_id, "cosmos_violent")
                seen_atel.add(item["tel"])
                actions += 1
                logger.info("ATel #%d annoncé (%s)", item["tel"], type_evt)
        if not dry_run and seen_atel:
            _sauver_etat("cosmos_atel", {"vus": sorted(seen_atel)[-300:]}, str(sorted(seen_atel)[-1]))
    except requests.RequestException as exc:
        logger.error("ATel injoignable : %s", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("cosmos_violent", "echec")  # ATel KO

    # ── TNS : supernovae EN DIRECT (si clé) ───────────────
    # Anti-doublon CROISÉ : une SN déjà annoncée par un télégramme ATel
    # (le titre contient son nom, ex "SN 2026pel") ne repart pas du TNS.
    try:
        etat_tns = _etat("cosmos_tns")
        vus_tns = set(etat_tns.get("vus", []))
        for sn in fetch_tns():
            if sn["nom"] in vus_tns:
                continue
            if dry_run:
                logger.info(
                    "[DRY-RUN] TNS %s — mag %s — type %s",
                    sn["nom"], sn["mag"], sn["type"],
                )
                actions += 1
                continue
            # Le nom TNS apparaît-il dans un titre ATel déjà vu ?
            if any(sn["nom"].lower() in t.lower() for t in _titres_atel_vus()):
                vus_tns.add(sn["nom"])
                logger.info("TNS %s déjà annoncé via ATel — ignoré", sn["nom"])
                continue
            payload = construire_embed_tns(sn)
            message_id = asyncio.run(
                discord_sender.send_embed("cosmos_violent", payload, subcategory="supernovae")
            )
            if message_id:
                event_id = db.creer_event(
                    categorie="cosmos_violent",
                    titre=f"Supernova {sn['nom']} (mag {sn['mag']})",
                    sous_categorie="supernovae",
                    description=f"type {sn['type']} — hôte {sn['hote']}",
                    date_evenement=sn["discovery"] or None,
                    statut="termine",
                    donnees_brutes=sn,
                    source="tns",
                    external_id=sn["nom"],
                )
                db.enregistrer_message_discord(event_id, "detection", message_id, "cosmos_violent")
                vus_tns.add(sn["nom"])
                actions += 1
                logger.info("SN annoncée via TNS : %s (mag %s)", sn["nom"], sn["mag"])
        if not dry_run and vus_tns:
            _sauver_etat("cosmos_tns", {"vus": sorted(vus_tns)[-500:]}, sorted(vus_tns)[-1])
    except requests.RequestException as exc:
        logger.warning("TNS indisponible ce cycle : %s", exc)

    return actions


def _titres_atel_vus() -> set[str]:
    """Titres des télégrammes ATel déjà annoncés (anti-doublon croisé TNS)."""
    events = db.get_events_par_categorie("cosmos_violent")
    return {
        e["titre"] for e in events
        if e.get("source") == "atel" and e.get("titre")
    }
