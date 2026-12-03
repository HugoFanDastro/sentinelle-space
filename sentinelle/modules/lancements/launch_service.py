"""
📡 SENTINELLE SPATIALE — Module LANCEMENTS (2.2)

Source : The Space Devs — Launch Library 2 (endpoint PROD, sans clé).
Retour utilisateur 02/10 (cf. ufotinik.com, « je veux TOUS les voir ») :
plus AUCUN filtre — Starlink compris, TOUS les lancements sont suivis et
annoncés (J-7 → J-1 → T-15min → résultat pour chaque tir).
Paliers (2.2.4) : J-7 → J-1 → T-15min, recréés si la date change (report),
avec édition du message Discord existant (PATCH) + message signalant le
report. Message de RÉSULTAT (succès/échec) une fois le tir passé (2.2.5).

COUVERTURE (retour utilisateur 02/10) : l'endpoint `/upcoming/` expose
471 lancements, dont 454 SANS date réelle (LL2 les parke au 31/12/2026 avec
`net_precision` Y/M/Q4/H2). On suit TOUT — mais un tir sans horaire ferme
n'AUCUN rappel : sa date est un placeholder, un « T-7j » y serait un
mensonge. Quand LL2 publie la vraie heure, le tir s'arme automatiquement.
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests

from sentinelle.modules.lancements import x_source
from sentinelle.modules.lancements.translation_service import translate_to_french
from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.ref_generator import ref_evenement, SUBCATEGORY_CODES
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_templates import launch_embed
from sentinelle.utils.time_utils import (
    MOIS_FR,
    formater_date_fr_long,
    formater_ecart_horaire,
    vers_paris,
    vers_utc,
)

logger = logging.getLogger(__name__)

# Endpoint PROD (le miroir lldev est réservé aux tests : quota minuscule)
LL2_URL = "https://ll.thespacedevs.com/2.2.0/launch/upcoming/"

# ── Suivi 2.2.2 — TOUS les lancements (retour 02/10) ───────────────────────────
# Écart des paliers avant le tir (heure UTC ; les échéances en BDD sont UTC)
PALIERS_LANCEMENT = [
    ("7j", timedelta(days=7)),
    ("1j", timedelta(days=1)),
    ("T-15min", timedelta(minutes=15)),
]

# ── Couverture LL2 (retour utilisateur 02/10) ───────────────────────────────
# Mesuré sur l'API ce jour-là : `/launch/upcoming/` renvoie 471 entrées —
# dont 17 avec une VRAIE date et 454 « sans date » (LL2 les parke toutes au
# 31/12/2026T00:00Z avec `net_precision` Y/M/Q4/H2). Le plafond `limit=30`
# d'origine était donc une TRONCATURE silencieuse : tout ce qui arrivait
# après le 30ᵉ tir n'était jamais vu. Le cron tourne TOUS LES 10 MIN,
# d'où la découple en deux temps (horizon détaillé + inventaire paginé).
HORIZON_ALERTE = 30          # lancements suivis en `mode=detailed` à chaque cycle
PAGE_LL2 = 100               # plafond imposé par LL2 sur le paramètre `limit`
INVENTAIRE_TTL_S = 6 * 3600  # re-pagination complète toutes les 6 h

# `net_precision` = à quel point LL2 connaît le T-0.
#   SEC / MIN / HR → horaire FERME : on alerte (T-7j, 1j, T-15min).
#   M / Q4 / H2 / Y → simple PÉRIODE (« dans le mois », « en 2026 ») :
#     AUCUN palier — LL2 ne sait pas quand le tir aura lieu, et un « T-7j »
#     calculé sur sa date placeholder produirait 42 alertes fausses le
#     31/12/2026 (Rivada, USSF, iQPS, Dream Chaser…). L'événement reste
#     en base et s'arme TOUT SEUL le jour où LL2 publie la vraie date.
PRECISION_FERME = {"SEC", "MIN", "HR"}

# Pagination : LL2 a répondu « 429 Too Many Requests » dès la 2ᵉ page quand
# les 5 pages s'enchaînaient à la seconde (02/10). La réponse définitive
# (03/10) n'est pas de ralentir une rafale mais de n'en faire qu'UNE par
# passage : `LL2_PAGES_MAX_PAR_PASSAGE = 1` + le curseur `_CACHE_INVENTAIRE`
# (repris au cycle suivant) + `INVENTAIRE_ECHANGE_MIN`. Les trois
# constantes d'origine — INVENTAIRE_PAUSE_S, INVENTAIRE_TENTATIVES et
# INVENTAIRE_RETRY_S — n'étaient plus lues par PERSONNE depuis ce
# rework : elles décrivaient une pagination qui n'existe plus (audit
# « constantes déclarées jamais lues », 03/10).

# Retour 30/09 : les noms d'orbites LL2 sont en anglais → traduction des
# courbes usuelles ; tout ce qui n'est pas dans la table reste brut (rare).
ORBITES_FR = {
    "Low Earth Orbit": "Orbite terrestre basse (LEO)",
    "Sun-Synchronous Orbit": "Orbite héliosynchrone (SSO)",
    "Geostationary Transfer Orbit": "Orbite de transfert géostationnaire (GTO)",
    "Geostationary Orbit": "Orbite géostationnaire (GEO)",
    "Medium Earth Orbit": "Orbite terrestre moyenne (MEO)",
    "High Earth Orbit": "Orbite terrestre haute (HEO)",
    "Highly Elliptical Orbit": "Orbite très elliptique (HEO)",
    "Polar Orbit": "Orbite polaire",
    "Heliocentric Orbit": "Orbite héliocentrique",
    "Lunar Transfer Orbit": "Trajectoire de transfert lunaire",
    "Trans Lunar Injection": "Injection de transfert lunaire",
    "Mars Transfer Orbit": "Trajectoire de transfert martienne",
    "Graveyard Orbit": "Orbite cimetière",
    "Suborbital": "Vol suborbital",
    "Direct Trans-Earth Injection": "Injection directe de retour Terre",
    "Elliptical Transfer Orbit": "Orbite de transfert elliptique",
    "Molniya Orbit": "Orbite Molniya",
    "Tundra Orbit": "Orbite Toundra",
    "Cis-Lunar": "Région cislunaire",
    "Elliptical": "Orbite elliptique",
    "Flight": "Vol atmosphérique",
}


# ══════════════════════════════════════════════════════════════════
# 2.2.1/2.2.2 — Appel API + filtres
# ══════════════════════════════════════════════════════════════════

def fetch_lancements(limit: int = HORIZON_ALERTE, timeout: int = 30) -> list[dict]:
    """Récupère les prochains lancements LL2 (endpoint prod, sans clé).

    mode=detailed (phase 7) : apporte le BOOSTER (serial + n° de vol
    pour le champ ♻️) et les images en objets. Coût : réponse ~3× plus
    grosse — traitée en entier (plus aucun filtre depuis le 02/10).
    Passe par `_get_ll2` : respecte la fenêtre de throttle et l'intervalle
    minimum (cf. « Budget API LL2 »).
    """
    data = _get_ll2(
        {
            "limit": limit,
            "mode": "detailed",
            "hide_recent_before": "24h",
            "ordering": "net",
        },
        timeout,
    )
    return data.get("results", [])


# ── Budget API LL2 — le throttle est GLOBAL et GLISSANT (02/10) ────────────
# Mesuré en conditions réelles, depuis la VM :
#   « {"detail":"Request was throttled. Expected available in 472 seconds."} »
# Deux faits mesurés qui changent tout :
#   1. chaque NOUVELLE requête REFAIT REPARTIR le compte à rebours
#      (472 → 468 → 463 → 459 → 455 sur 5 essais d'affilée). Donc
#      « réessayer avec un backoff » PROLONGE le ban au lieu de le
#      raccourcir — c'est ce que faisait la 1re version, et ça a empiré
#      les choses jusqu'à bloquer l'API entière pendant ~8 min.
#   2. le throttle porte sur l'ENDROIT, pas sur les paramètres : pendant
#      la fenêtre, même l'appel `mode=detailed&limit=30` est refusé.
#
# Règles retenues :
#  1. AUCUNE requête LL2 émise dans une fenêtre de throttle : on lit le
#     « Expected available in N seconds » et on attend, sans réessayer.
#  2. Le cron `lancements` passe toutes les 10 min PARCE QUE les paliers
#     vivent en BDD (`_envoyer_paliers_dus`) — LL2 n'est pas nécessaire
#     pour livrer une alerte T-15min. Donc LL2 est interrogé au plus une
#     fois par `LL2_INTERVAL_MIN`, et l'inventaire avance d'UNE page par
#     visite : 6 req/h → 4 req/h (2 par visite, espacées de 20 s),
#     repagination complète (5 pages) : 1 page par cycle de 10 min = 50 min.
#     ⚠️ `INVENTAIRE_ECHANGE_MIN` doit rester STRICTEMENT inférieurs à
#     `LL2_INTERVAL_MIN` : sinon le cache d'inventaire est encore frais
#     quand le budget laisse repasser l'horizon, et l'inventaire n'avance
#     qu'une page sur deux (mesuré le 02/10 : 5 h au lieu de 2 h 30).
LL2_INTERVAL_MIN = 10
LL2_PAUSE_S = 20                 # espacement minimum entre deux appels
LL2_THROTTLE_DEFAUT_S = 900
# Absorbe le décalage entre l'heure du tick cron et l'heure réelle de
# l'appel (chargement des éphémérides, BDD) — sans quoi la porte tombe
# APRÈS le tick suivant et la cadence demandée n'est jamais tenue.
LL2_TOLERANCE_S = 60
# ⚠️ Doit rester STRICTEMENT inférieurs à `LL2_INTERVAL_MIN` (10). Passé à
# 10 le 03/10, le cache d'inventaire était encore « frais » au moment où
# le budget laissait repasser l'horizon : une page sur deux était sautée
# et la couverture n'avançait qu'à mi-vitesse. À 5 min, une seule visite
# LL2 par cycle, donc une page d'inventaire par cycle.
INVENTAIRE_ECHANGE_MIN = 5       # < LL2_INTERVAL_MIN : un passage par visite LL2

# ── Budget RÉEL, connu de l'API (03/10) ─────────────────────────────────
# La limite est OFFICIELLE : 15 requêtes / 3600 s en anonyme
# (ll.thespacedevs.com, confirmé sur deux sources). Et surtout, l'API
# expose sa jauge : `GET /2.2.0/api-throttle/` répond
#   {"your_request_limit": 15, "limit_frequency_secs": 3600,
#    "current_use": 7, "next_use_secs": 0, "ident": "203.0.113.10"}
# sans CONSOMMER de budget (mesuré : 3 appels successifs → current_use
# inchangé, et une vraie requête de données ne l'a pas non plus).
#
# ⚠️ Ce n'est PAS temps réel : après une vraie requête, current_use
# restait à 7. LL2 rafraîchit son compteur périodiquement. C'est donc un
# INDICE, pas un compteur exact — on le consomme comme tel et la vraie
# protection reste la fenêtre de throttle + la réserve ci-dessous.
LL2_THROTTLE_URL = "https://ll.thespacedevs.com/2.2.0/api-throttle/"
LL2_RESERVE = 5                 # requêtes gardées pour l'horizon + résultats
LL2_PAGES_MAX_PAR_PASSAGE = 1   # jamais plus d'UNE page par passage

# ── Réserve DYNAMIQUE (demande 03/10) ──────────────────────────────
# AVANT : `LL2_RESERVE = 5` en permanence. La jauge LL2 annonce le
# plus souvent `current_use` 13-14 (solde 1-2), `budget = solde - 5`
# tombait donc à 0 : le cycle faisait « Inventaire LL2 en attente —
# rien sur ce cycle » et la couverture 471 n'avançait pas (200/471
# en base, mesuré en prod le 03/10).
# L'HORIZON d'alerte passe en priorité quand la couverture est
# complète. Tant que l'inventaire est incomplet, l'horizon n'a rien
# de neuf à dire (les tirs de l'horizon sont déjà dans la page 1) :
# la repagination peut donc descendre la réserve sans le piller.
LL2_RESERVE_INCOMPLET = 2

ETAT_INVENTAIRE = "ll2_inventaire"   # curseur persisté (survit au redémarrage)

_LL2_ETAT: dict = {
    "prochain_acces": 0.0,       # espacement court entre deux appels
    "cycle_jusqua": 0.0,         # intervalle minimum entre deux cycles
    "throttle_jusqua": 0.0,      # fenêtre imposée par un 429
    "dernier_acces": 0.0,
}
_CACHE_INVENTAIRE: dict = {
    "ts": 0.0, "results": [], "page": 0, "total": 0, "complet": False,
}


def _secondes_de_throttle(texte: str) -> int:
    """'Expected available in 472 seconds' -> 472 (0 si message inconnu)."""
    m = re.search(r"available in (\d+)\s*second", texte or "", re.I)
    return int(m.group(1)) if m else 0


def ll2_throttle_remaining() -> int:
    """Secondes restantes avant le prochain accès LL2 autorisé."""
    return max(
        0,
        int(_LL2_ETAT["throttle_jusqua"] - time.time()),
        int(_LL2_ETAT["cycle_jusqua"] - time.time()),
    )


def _marquer_throttle(exc: Exception) -> int:
    """Fige la fenêtre annoncée par LL2 — et ne réessaie surtout pas."""
    secondes = _secondes_de_throttle(str(exc)) or LL2_THROTTLE_DEFAUT_S
    _LL2_ETAT["throttle_jusqua"] = time.time() + secondes
    logger.warning(
        "LL2 throttle : %d s d'attente imposees (aucun retry sur cette "
        "fenetre — chaque nouvel appel ferait REPARTIR le compte a rebours)",
        secondes,
    )
    return secondes


def _ll2_autorise() -> bool:
    """Peut-on collecter ce cycle ? (ni throttle actif, ni intervalle écoulé).

    ⚠️ Les DEUX conditions sont obligatoires. Bug réel du 03/10 : la
    version précédente ne testait que `throttle_jusqua`, donc
    `cycle_jusqua` — et donc `LL2_INTERVAL_MIN` — n'était jamais lu :
    code mort, et l'API était STILLÉE toutes les 10 minutes malgré la
    docstring qui annonçait l'inverse.

    ⚠️ `LL2_TOLERANCE_S` (03/10, second correctif) : sans elle,
    `LL2_INTERVAL_MIN == période du cron` ne tient JAMAIS. Le tick
    part à HH:MM:00 mais le cycle n'est complet que quelques secondes
    plus tard (chargement des éphémérides, BDD…) ; `cycle_jusqua` tombe
    donc à HH:MM:0X, et le tick suivant à HH+10:00:00 arrive trop tôt
    → refusé. Mesuré en prod juste après le déploiement : **4 ticks
    sautés sur 6**, donc une requête LL2 toutes les 20 min au lieu de
    10. La tolérance ré-absorbe ce décalage : le tick à 10 min passe,
    et le rythme réel redevient 1 requête par cycle. Elle ne raccourcit
    PAS l'intervalle de façon durable — au pire 9 min entre deux
    appels, soit 6,6 req/h au lieu de 6.
    """
    maintenant = time.time()
    return (
        maintenant >= _LL2_ETAT["throttle_jusqua"]
        and maintenant + LL2_TOLERANCE_S >= _LL2_ETAT["cycle_jusqua"]
    )


def _marquer_acces_ll2() -> None:
    """Après un appel réussi : espacement court + début du nouveau cycle."""
    maintenant = time.time()
    _LL2_ETAT["dernier_acces"] = maintenant
    _LL2_ETAT["prochain_acces"] = maintenant + LL2_PAUSE_S
    if maintenant >= _LL2_ETAT["cycle_jusqua"]:
        # 1ᵉʳ appel du cycle → on programme le prochain passage possible
        _LL2_ETAT["cycle_jusqua"] = maintenant + LL2_INTERVAL_MIN * 60


def _get_ll2(params: dict, timeout: int) -> dict:
    """Un appel LL2 qui RESPECTE le throttle (jamais de retry automatique)."""
    resp = requests.get(LL2_URL, params=params, timeout=timeout)
    try:
        resp.raise_for_status()
    except requests.RequestException as exc:
        _marquer_throttle(exc)
        raise
    _marquer_acces_ll2()
    return resp.json()


def _solde_ll2(timeout: int = 20) -> int | None:
    """Requêtes LL2 encore disponibles dans l'heure, ou None si jauge KO.

    Appel GRATUIT (ne consomme pas le quota). Volontairement tolérant :
    en cas de panne de la jauge on renvoie None et l'appelant retombe
    sur la pagination prudente d'une page.
    """
    try:
        resp = requests.get(LL2_THROTTLE_URL, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        return int(data["your_request_limit"]) - int(data.get("current_use", 0))
    except Exception:
        logger.debug("Jauge LL2 indisponible — pagination prudente", exc_info=True)
        return None


def _page_inventaire(offset: int, timeout: int) -> tuple[list[dict], int]:
    page = _get_ll2(
        {
            "limit": PAGE_LL2,
            "offset": offset,
            "mode": "normal",
            "hide_recent_before": "24h",
            "ordering": "net",
        },
        timeout,
    )
    return page.get("results") or [], page.get("count") or 0


def _charger_curseur() -> None:
    """Relit le curseur de pagination depuis la BDD (survit au redémarrage).

    AVANT : le curseur vivait en mémoire (`_CACHE_INVENTAIRE`), donc
    chaque redéploiement faisait REPARTIR la repagination à la page 1 —
    et comme chaque déploiement est lui-même un redémarrage, la
    couverture complète n'avançait pas. Mesuré : 10 redémarrages en
    3 heures. Le curseur est donc persisté dans `source_state`.
    """
    try:
        etat = db.charger_state(ETAT_INVENTAIRE) or {}
        d = etat.get("donnees_etat") or {}
        _CACHE_INVENTAIRE["page"] = int(d.get("page", 0))
        _CACHE_INVENTAIRE["total"] = int(d.get("total", 0))
        _CACHE_INVENTAIRE["ts"] = float(d.get("ts", 0.0))
        _CACHE_INVENTAIRE["complet"] = bool(d.get("complet", False))
    except Exception:
        logger.warning("Curseur d'inventaire illisible — reprise à zéro",
                       exc_info=True)
        _CACHE_INVENTAIRE.update(
            {"page": 0, "total": 0, "ts": 0.0, "complet": False}
        )


def _sauver_curseur(page: int | None = None, total: int | None = None,
                    complet: bool | None = None) -> None:
    """Persiste le curseur de repagination.

    Sans argument, on réécrit l'état courant (appelée en tête de
    `fetch_inventaire` pour que TOUTE sortie — jauge à sec comprise —
    laisse une trace). Avec arguments, on fixe la nouvelle position.

    ⚠️ L'échec est logué en WARNING, pas en DEBUG (03/10) : en DEBUG
    il était totalement invisible, et c'est pour ça que la ligne
    `ll2_inventaire` manquait en base sans que rien ne le dise — la
    repagination repartait de la page 1 à chaque redémarrage sans
    que personne ne s'en aperçoive.
    """
    if page is not None:
        _CACHE_INVENTAIRE["page"] = page
    if total is not None:
        _CACHE_INVENTAIRE["total"] = total
    if complet is not None:
        _CACHE_INVENTAIRE["complet"] = complet
    _CACHE_INVENTAIRE["ts"] = time.time()
    etat = {
        "page": _CACHE_INVENTAIRE["page"],
        "total": _CACHE_INVENTAIRE["total"],
        "ts": _CACHE_INVENTAIRE["ts"],
        "complet": _CACHE_INVENTAIRE["complet"],
    }
    try:
        db.sauvegarder_state(
            module=ETAT_INVENTAIRE,
            dernier_id_traite=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M"),
            donnees_etat=etat,
        )
    except Exception:
        logger.warning("Curseur d'inventaire NON sauvegardé — la repagination "
                       "repartira de la page 1 au prochain redémarrage",
                       exc_info=True)


def ll2_reserve() -> int:
    """Réserve LL2 courante : basse tant que l'inventaire est incomplet.

    Tant que les 471 ne sont pas récupérés, la priorité est la
    COUVERTURE (c'est elle qui manque) ; la priorité est l'HORIZON
    d'alerte ensuite. Une fois l'inventaire complet, on repasse à la
    réserve haute de 5.
    """
    return LL2_RESERVE if _CACHE_INVENTAIRE["complet"] else LL2_RESERVE_INCOMPLET


def fetch_inventaire(timeout: int = 60) -> list[dict]:
    """Repagination ADAPTATIVE de l'inventaire LL2, pilotée par le budget réel.

    Combien de pages à chaque passage ? Tant que la jauge officielle
    (`/2.2.0/api-throttle/`, gratuite) annonce de la place, en gardant
    `LL2_RESERVE` requêtes pour l'horizon d'alerte et la finalisation des
    résultats — et jamais plus de `LL2_PAGES_MAX_PAR_PASSAGE` d'un coup
    (le rafale de 5 pages à la seconde est exactement ce qui a déclenché
    le ban du 02/10).

    Sans jauge (panne, réseau), on replie sur UNE page — le comportement
    prudent d'avant.

    Reprise SÉRIEUSE : le tri LL2 est par `net` ASCENDANT, donc un tir
    ajouté en tête décale TOUS les offsets. Reprendre à l'offset
    mémorisé passerait à côté de certaines entrées et en doublerait
    d'autres : on vérifie que la page demandée contient bien les ids
    qu'on y attendait, sinon on repart de zéro.
    """
    cache = _CACHE_INVENTAIRE
    if cache["results"] and (time.time() - cache["ts"]) < INVENTAIRE_ECHANGE_MIN * 60:
        return cache["results"]

    # Inventaire COMPLET et encore frais : AUCUNE requête LL2 (demandé
    # 03/10). `INVENTAIRE_TTL_S` était DÉFINI depuis le début mais
    # jamais utilisé — la repagination repartait de la page 1 à CHAQUE
    # cycle (constaté en prod : « page 1/5 », « page 2/5 », « page 1/5 »
    # …), ce qui coûtait 1 à 4 requêtes LL2 par cycle pour rien.
    # Une fois les 471 récupérés, l'inventaire n'a besoin d'être
    # rafraîchi que pour repérer les NOUVEAUX tirs ajoutés en tête :
    # une fois toutes les 6 h suffit largement.
    if cache["complet"] and (time.time() - cache["ts"]) < INVENTAIRE_TTL_S:
        return cache["results"]

    # Le curseur est écrit AVANT toute sortie : même un cycle affamé
    # (jauge à sec) laisse une trace persistée. Sans cela, un redémarrage
    # pendant une fenêtre sèche repartait de la page 1 — mesuré le 02/10
    # (22h30 page 2/5, 22h40 page 1/5).
    _sauver_curseur()

    solde = _solde_ll2()
    reserve = ll2_reserve()
    budget = 1 if solde is None else max(0, min(solde - reserve,
                                                LL2_PAGES_MAX_PAR_PASSAGE))
    if budget <= 0:
        logger.info(
            "Inventaire LL2 en attente (solde %s, reserve %d) — rien sur ce cycle",
            solde, reserve,
        )
        return cache["results"]

    offset = cache["page"] * PAGE_LL2
    lot, total = _page_inventaire(offset, timeout)

    if offset and lot:
        deja_vus = [str(l.get("id")) for l in cache["results"][offset:offset + len(lot)]]
        arrives = [str(l.get("id")) for l in lot[:len(deja_vus)]]
        if deja_vus and deja_vus != arrives:
            logger.info(
                "Inventaire LL2 deplace (tir ajoute en tete) — repagination complete"
            )
            cache["results"] = []
            offset = 0
            lot, total = _page_inventaire(0, timeout)

    cache["results"].extend(lot)
    pages = offset // PAGE_LL2 + 1
    total_pages = -(-total // PAGE_LL2) if total else 0
    nb_pages = 1

    # On enchaîne tant qu'il reste de la place ET qu'on n'a pas fini.
    while nb_pages < budget and lot:
        offset = pages * PAGE_LL2
        if total and offset >= total:      # plus de page : inutile de demander
            break
        time.sleep(LL2_PAUSE_S)
        lot, total = _page_inventaire(offset, timeout)
        if not lot:
            break
        cache["results"].extend(lot)
        pages += 1
        nb_pages += 1

    complet = bool(total_pages) and pages >= total_pages
    _sauver_curseur(0 if complet else pages, total, complet)   # 0 = reboucler

    logger.info(
        "LL2 : inventaire page %d/%d — %d lancement(s) cumules "
        "(solde %s, %d page(s) sur ce passage%s)",
        pages, total_pages, len(cache["results"]), solde, nb_pages,
        " — COMPLET" if complet else "",
    )
    return cache["results"]


def fusionner_detail(inventaire: list[dict], horizon: list[dict]) -> list[dict]:
    """Fusionne les deux lots — l'horizon `detailed` gagne sur l'inventaire.

    Trié par `net` pour que le ordre de création en BDD reste stable
    d'un cycle à l'autre (l'anti-doublon est par external_id, mais un
    ordre changeant ferait vibrer les logs de création).
    """
    par_id: dict[str, dict] = {}
    for launch in inventaire:
        par_id[str(launch.get("id"))] = launch
    for launch in horizon:                      # mode detailed : prioritaire
        par_id[str(launch.get("id"))] = launch
    return sorted(par_id.values(), key=lambda l: (l.get("net") or "", str(l.get("id"))))


def filtrer_lancements(results: list[dict]) -> list[dict]:
    """TOUS les lancements sont retenus (retour utilisateur 02/10, cf.
    ufotinik.com : « je veux TOUS les voir ») — les anciens filtres
    acteurs suivis / exclusion Starlink / Kourou sont RETIRÉS. La
    fonction reste le point de passage unique si un filtrage devait
    revenir un jour."""
    return list(results)


# ══════════════════════════════════════════════════════════════════
# Normalisation
# ══════════════════════════════════════════════════════════════════

def _media_url(valeur: object) -> Optional[str]:
    """LL2 2.2.0 renvoie image/infographic comme un OBJET {"image_url": …}
    (mode detailed), patch comme une LISTE de ces objets, et tout ça comme
    une string en mode list. Retourne l'URL, ou None si absent."""
    if isinstance(valeur, list):
        valeur = valeur[0] if valeur else None
    if isinstance(valeur, dict):
        url = valeur.get("image_url")
        return url or None
    if isinstance(valeur, str) and valeur.strip():
        return valeur.strip()
    return None


def _booster_txt(launch: dict) -> Optional[str]:
    """♻️ Réutilisation : « B1067 · vol 15 » (retour utilisateur 01/10,
    cf. capture d'écran LL2). Nécessite mode=detailed : le booster vit
    dans rocket.launcher_stage[].launcher (serial_number + flights).
    Format : Core de Falcon 9/Heavy uniquement (les Strap-On n'en sont
    pas au sens strict) ; absent si LL2 ne connaît pas le serial.
    """
    for stage in (launch.get("rocket") or {}).get("launcher_stage") or []:
        if (stage.get("type") or "") != "Core":
            continue
        la = stage.get("launcher") or {}
        serial = la.get("serial_number")
        vols = la.get("flights")
        if serial and isinstance(vols, int) and vols > 0:
            return f"{serial} · vol {vols}"
        return None
    return None


def _ref_lancement(l: dict, net_dt: datetime) -> str:
    """Réf = clé primaire (retour 07/10) : LNC-jour-HHMM-SPX.

    L'ancien LNC-{jour}-SPX faisait de DEUX tirs SpaceX le même jour une
    seule et même réf. L'heure du tir (net au moment de la première
    création) discriminate ; deux tirs du même fournisseur à la même
    minute étant physiquement impossibles, la réf est unique. Stable
    dans le temps : gravée une fois dans l'état, les reports ne la
    changent pas (règle specs 5)."""
    sub = (l.get("sous_categorie") or "GEN").lower()
    disc = SUBCATEGORY_CODES.get(sub, (sub or "GEN").upper()[:3])
    return ref_evenement("lancements", net_dt, disc)


# Mots-clés qui distinguent une RAISON de report d'un simple commentaire
# de création (« Adding launch ») ou d'un NET vague (« NET March 2025 »).
# Sens de lecture : c'est la version EN de la vie d'un tir — météo,
# technique, fenêtre, attente de licence…
_MOTS_RAISON_REPORT = re.compile(
    r"weather|m\u00e9t\u00e9o|meteorolog|lightning|precipitation|wind|"
    r"engine|moteur|helium|fuel|propellant|tank|technic|anomal|leak|"
    r"scrub|hold|aborted|abandon|"
    r"delay(?:ed)?(?: due)?|postpon|slip|push(?:ed)? (?:back|to)|net (?:is )?now|now targeting|"
    r"range|licence|license|range safety|"
    r"waiting|awaiting|pending",
    re.I,
)


def _derniere_update_comment(launch: dict) -> Optional[str]:
    """Le commentaire LL2 le plus récent qui ressemble à une Raison
    (report/scrub/attente), ou None. Les updates sont triés du plus
    ancien au plus récent dans la réponse API → on parcourt à l'envers.
    Non bloquant : structure inattendue → None."""
    try:
        updates = launch.get("updates") or []
        for u in reversed(updates):
            comment = (u.get("comment") or "").strip()
            if comment and _MOTS_RAISON_REPORT.search(comment):
                return comment
    except AttributeError:
        pass
    return None


#: Raisons de report vérifiées à la main, quand LL2 ne publie qu'un
#: commentaire générique. Retour utilisateur 14/11 : pour Vulcan / Amazon
#: Leo, LL2 affichait « Tweaked launch window. » alors que la cause réelle
#: était un problème de communication entre le lanceur et les installations.
RAISONS_REPORT_VERIFIEES = {
    "ef9850ad-1096-425b-9d27-f7bbd186e61a": (
        "Problème de communication entre le lanceur et les installations au sol."
    ),
}

#: Traductions locales des commentaires LL2 courts et fréquents. Le reste
#: passe par Gemini (best-effort) : une fiche de report ne doit pas rester
#: en anglais quand la source parle anglais.
RAISONS_REPORT_FR = {
    "tweaked launch window.": "Fenêtre de lancement ajustée.",
}


def _raison_report_fr(raison: str | None) -> str | None:
    """Raison de report lisible en français, ou None si rien à dire."""
    texte = str(raison or "").strip()
    if not texte:
        return None
    connue = RAISONS_REPORT_FR.get(texte.casefold())
    if connue:
        return connue
    traduit = translate_to_french(texte)
    return str(traduit or texte).strip()


# Classement opérateur → sous-catégorie couleur (retour 08/10, souci 2).
# L'ordre DU DICT importe : le premier alias trouvé en sous-chaîne gagne.
# `asie` couvre les agences chinoises (CASC/CALT/CASIC), japonaises
# (JAXA/IHI), coréennes (KARI) et indiennes (ISRO) — liserai marron.
PROVIDERS_COULEURS: tuple[tuple[str, str], ...] = (
    ("spacex", "spacex"),
    ("esa", "esa"),
    ("european space agency", "esa"),
    ("roscosmos", "roscosmos"),
    ("russian federal space agency", "roscosmos"),
    ("nasa", "nasa"),
    ("blue origin", "blue_origin"),
    # Asiatiques (marron) — AVANT le fallback « autre »
    ("china aerospace", "asie"),          # CASC (Long March…)
    ("casc", "asie"),
    ("calt", "asie"),
    ("casic", "asie"),
    ("japan aerospace", "asie"),          # JAXA (nom complet)
    ("jaxa", "asie"),
    ("ihi aerospace", "asie"),
    ("mitsubishi", "asie"),               # H-IIA/H3 via MHI
    ("korea aerospace", "asie"),          # Corée (Nuri…)
    ("kari", "asie"),
    ("indian space research", "asie"),    # Inde (GSLV, LVM-3…)
    ("isro", "asie"),
    ("ariane", "ariane"),                 # Europe : orange historique
    ("arianespace", "ariane"),
)


def _sous_categorie_operateur(provider: str) -> str:
    """Nom du fournisseur LL2 → clé de couleur (retour 08/10)."""
    bas = (provider or "").lower()
    for alias, cle in PROVIDERS_COULEURS:
        if alias in bas:
            return cle
    return "autre"


# LL2 colle parfois « TBD? » au nom de mission quand le numéro de groupe
# n'est pas connu (capture 20/11 : « SatNet LEO Group TBD? »). Ce n'est
# pas une donnée : on retire le placeholder avant de graver le titre.
_PLACEHOLDER_NOM_LL2 = re.compile(
    r"\s*[|—–:-]?\s*\b(?:TBD|TBC)\s*\?*\s*$", re.IGNORECASE
)


def _nom_sans_placeholder(texte: object) -> str:
    """Nom LL2 débarrassé d'un « TBD? » final, séparateur compris."""
    nom = str(texte or "").strip()
    nom = _PLACEHOLDER_NOM_LL2.sub("", nom)
    return nom.strip(" |—–-:").strip()


def normaliser(launch: dict) -> dict:
    """Extrait les champs utiles d'une entrée LL2 brute."""
    provider = (launch.get("launch_service_provider") or {}).get("name") or "N/A"
    rocket_cfg = ((launch.get("rocket") or {}).get("configuration") or {})
    mission = launch.get("mission") or {}
    pad = launch.get("pad") or {}
    location = pad.get("location") or {}

    sous_categorie = _sous_categorie_operateur(provider)
    nom_mission = _nom_sans_placeholder(mission.get("name"))

    return {
        "external_id": launch.get("id"),
        # Nom complet LL2 (ex "Starship | Flight 15") : plus clair que le
        # nom de mission seul ("Flight 15") pour le titre du message.
        "mission_name": (
            _nom_sans_placeholder(launch.get("name"))
            or nom_mission
            or "Lancement"
        ),
        "rocket": rocket_cfg.get("full_name") or rocket_cfg.get("name") or "N/A",
        "payload": nom_mission or "Non communiqué",
        "launch_site": f"{pad.get('name', 'N/A')} — {location.get('name', 'N/A')}",
        # Retour 30/09 : "Sun-Synchronous Orbit" → "Orbite héliosynchrone (SSO)"
        "orbit": ORBITES_FR.get(
            (mission.get("orbit") or {}).get("name") or "",
            (mission.get("orbit") or {}).get("name") or "N/A",
        ),
        "operator": provider,
        "net_utc": launch.get("net"),
        # 02/10 : LL2 distingue « T-0 connu à la minute » de « le tir aura
        # lieu dans le mois / en 2026 ». C'est le SEUL signal fiable pour
        # décider si on programme des rappels (voir PRECISION_FERME).
        "net_precision": (launch.get("net_precision") or {}).get("abbrev") or None,
        "date_precise": (launch.get("net_precision") or {}).get("abbrev") in PRECISION_FERME,
        "window_start": launch.get("window_start"),
        "window_end": launch.get("window_end"),
        "weather_prob": (
            f"{launch['probability']} %" if launch.get("probability") is not None else None
        ),
        "status": (launch.get("status") or {}).get("abbrev") or "N/A",
        "hold_reason": launch.get("holdreason") or None,
        # Raison du report (retour 08/10) : holdreason est VIDE dans 100 %
        # des tirs actuels (constat réel) — la vraie raison vit dans les
        # commentaires éditoriaux LL2 (`updates[].comment`, ex réel :
        # « Delayed to NET October 10 », « Now targeting Sep 30… »).
        # On stocke le commentaire le plus récent ; la détection de report
        # le transforme en « Raison du report » (voir plus bas).
        "derniere_update": _derniere_update_comment(launch),
        "image": _media_url(launch.get("image")),
        "infographic": _media_url(launch.get("infographic")),
        "patch": _media_url(launch.get("patch")),
        "booster_reuse": _booster_txt(launch),
        "sous_categorie": sous_categorie,
        "mission_description": mission.get("description"),
        # Retour 30/09 : plus d'infos utiles dans la fiche
        "mission_type": mission.get("type") or None,
        "webcast_live": bool(launch.get("webcast_live")),
    }


TYPES_MISSION_FR = {
    "Human Exploration": "Vol habité",
    "Dedicated Rideshare": "Rideshare (charges multiples groupées)",
    "Communications": "Télécommunications",
    "Earth Science": "Sciences de la Terre",
    "Planetary Science": "Science planétaire",
    "Astrophysics Science": "Astrophysique",
    "Technology Development": "Démonstrateur technologique",
    "Navigation and Global Position": "Navigation / positionnement",
    "Test Flight": "Vol d'essai",
    "Lunar Science": "Science lunaire",
    "Robotic Mission": "Mission robotique",
    "Resupply": "Ravitaillement de la Station spatiale",
    "Crewed Mission": "Vol habité",
    "Earth Observation": "Observation de la Terre",
    "Space Science": "Sciences de l'espace",
    "Heliophysics Science": "Héliophysique (étude du Soleil)",
}

# (05/10) Statuts LL2 qui ne confirment PAS le tir : un T-15min
# « SIGNAL IMMINENT » serait un mensonge tant qu'ils sont affichés.
# En revanche J-7/J-1 annoncent une DATE : ils partent malgré TBC, la
# fiche affiche « Date à confirmer ». Retour 13/11 : le J-1 du Starship
# Flight 15 (TBC, NET 13/11 22:45Z) a été retenu toute la nuit.
STATUTS_NON_CONFIRMES = {"TBC", "TBD"}
PALIERS_AUTORISES_TBC = {"7j", "1j"}

STATUTS_FR = {
    "Go": "Go — tir confirmé",
    "TBC": "Date à confirmer",
    "TBD": "Date à déterminer",
    "Success": "Réussi",
    "Hold": "Retenu (attente)",
    "In Flight": "En vol",
    "Partial Failure": "Échec partiel",
    "Failure": "Échec",
    "Scrub": "Annulé (repris)",
}


MOIS_FR = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre")

PERIODES_FR = {
    "M": "prévu en {mois} {annee} (date non annoncée)",
    "Q4": "prévu au 4e trimestre {annee} (date non annoncée)",
    "H2": "prévu au 2e semestre {annee} (date non annoncée)",
    "Y": "prévu en {annee} (date non annoncée)",
}


def _periode_ll2(net: str, precision: str | None) -> str:
    """« M », « Q4 », « H2 », « Y » : LL2 ne connaît qu'une PÉRIODE.

    On l'affiche tellequelle au lieu de laisser croire au 31/12/2026 (le
    placeholder de LL2) — c'est exactement ce que le site de l'utilisateur
    affiche (« date non confirmée »).
    """
    try:
        dt = datetime.fromisoformat(net.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return "Date non communiquée"
    modele = PERIODES_FR.get((precision or "").upper())
    if not modele:
        return formater_date_fr_long(dt)
    return modele.format(mois=MOIS_FR[dt.month - 1], annee=dt.year)


def _date_long_paris(dt: datetime) -> str:
    """« Lundi 05 octobre 2026, 08h17 » — date longue en heure de Paris.

    `formater_date_fr_long` gère automatiquement l'heure d'été et d'hiver.
    Les calculs et le stockage restent en UTC ; seule la lecture change.
    """
    return formater_date_fr_long(dt)


def _formater_fenetre(net: str, window_start: str, window_end: str,
                      precision: str | None = None) -> str:
    """Ligne "Date de tir" : date + heure de tir en heure de Paris, puis
    fenêtre de tir dans le même fuseau. Les offsets +01:00 (hiver) et
    +02:00 (été) sont normalisés en UTC pour le calcul, puis convertis à
    l'affichage : une heure locale de source ne peut pas décaler le tir.

    Date FLOUE (02/10) : LL2 ne donne qu'une période (« en 2026 »). On
    l'affiche telle quelle, SANS heure ni fenêtre de tir — un « lundi
    31/12/2026 à 00h00 » était une date inventée.
    """
    if (precision or "").upper() in PERIODES_FR:
        return _periode_ll2(net, precision)
    try:
        net_dt = datetime.fromisoformat(net.replace("Z", "+00:00"))
        ws = vers_utc(datetime.fromisoformat(window_start.replace("Z", "+00:00")))
        we = vers_utc(datetime.fromisoformat(window_end.replace("Z", "+00:00")))
        duree_min = int((we - ws).total_seconds() // 60)
        duree_txt = f" · fenêtre de {duree_min} min" if duree_min > 0 else ""
        return (
            f"{_date_long_paris(net_dt)} (heure de Paris)\n"
            f"Fenêtre de tir : {vers_paris(ws):%Hh%M} → "
            f"{vers_paris(we):%Hh%M} (heure de Paris){duree_txt}"
        )
    except (ValueError, AttributeError):
        return net or "N/A"


def _url_message_reutilisation(launch: dict) -> Optional[str]:
    """Info de réutilisation du booster, si l'API en fournit."""
    # LL2 expose rarement le n° de vol du booster dans /upcoming ; on garde
    # l'atterrissage prévu si présent dans le lancement.
    landing = (launch.get("rocket") or {}).get("lander") or None
    return landing


def _creneau_txt(net: str) -> str:
    """« Lundi 05 octobre 2026, 08h17 (heure de Paris) » — reports."""
    try:
        dt = datetime.fromisoformat(net.replace("Z", "+00:00"))
        return f"{_date_long_paris(dt)} (heure de Paris)"
    except (ValueError, AttributeError):
        return net or "N/A"


def decouper_description(texte: str | None, limite: int = 1000) -> list[str]:
    """Découpe une description en morceaux de `limite` caractères maximum.

    Retour 13/11 : la description du Starship Flight 15 faisait 1 361
    caractères traduits, mais `construire_embed` la coupait en dur à
    1 000 caractères (`[:1000]`). Le champ Discord s'arrêtait au milieu
    d'une phrase (« … en orbite terrestre basse stable et… »), sans même
    signaler la coupe. On répartit désormais le texte sur plusieurs
    champs, en préférant les sauts de paragraphe puis les espaces : aucun
    mot n'est coupé et la fin de la mission reste visible.
    """
    reste = (texte or "").strip()
    if not reste:
        return []

    morceaux: list[str] = []
    while len(reste) > limite:
        coupe = reste.rfind("\n\n", 0, limite + 1)
        if coupe < limite // 2:
            coupe = reste.rfind("\n", 0, limite + 1)
        if coupe < limite // 2:
            coupe = reste.rfind(" ", 0, limite + 1)
        if coupe <= 0:
            coupe = limite
        morceaux.append(reste[:coupe].rstrip())
        reste = reste[coupe:].lstrip()
    if reste:
        morceaux.append(reste)
    return morceaux


#: Nom historique conservé pour les appels externes éventuels.
_decouper_description = decouper_description


# ══════════════════════════════════════════════════════════════════
# Embeds
# ══════════════════════════════════════════════════════════════════

def construire_embed(
    l: dict, palier: str | None = None, report_de: str | None = None
) -> dict:
    """Construit le payload Discord du lancement (maquette 1, rev.3).

    palier : None (annonce initiale) ou un des PALIERS_LANCEMENT —
    l'horodatage affiche alors le palier en cours + le prochain.
    report_de : ancien créneau ISO (message de REPORT) — la fiche crie
    alors le changement d'horaire : titre « ⏩ REPORT » + champ ancien
    créneau seul + horodatage « HORAIRE MODIFIÉ » (retour 05/10). Le
    nouveau créneau est déjà dans la « Date de tir ».
    Réf. datée de l'ÉVÉNEMENT (specs 5 : "LNC-2026-1015-SPX").
    Retour 30/09 : la fiche gagne le TYPE de mission, une description
    traduite (Gemini, cache disque) et le drapeau de direct éventuel.
    """
    nom_mission = _nom_sans_placeholder(l.get("mission_name")) or "Lancement"
    charge_utile = _nom_sans_placeholder(l.get("payload")) or "Non communiqué"
    timestamp_text = None
    if report_de:
        # Retour utilisateur 05/10 : le message de report doit dire
        # EXPLICITEMENT que l'horaire du tir a changé — pas une fiche
        # standard dont seule la ligne « Date de tir » aurait bougé.
        # Demande 23/11 : la DURÉE du décalage, entre parenthèses
        # (« +3h45min »), pour ne pas obliger à soustraire les deux heures.
        ecart = formater_ecart_horaire(report_de, l["net_utc"])
        suffixe = f" ({ecart})" if ecart else ""
        timestamp_text = (
            f"⏩ HORAIRE MODIFIÉ{suffixe} — nouveau tir : "
            f"{_creneau_txt(l['net_utc'])}"
        )
    elif palier:
        idx = [p for p, _ in PALIERS_LANCEMENT].index(palier)
        prochain = (
            f"prochaine alerte : {PALIERS_LANCEMENT[idx + 1][0]}"
            if idx + 1 < len(PALIERS_LANCEMENT) else "prochain : résultat du tir"
        )
        timestamp_text = f"Rappel {palier} ({prochain})"

    try:
        net_dt = datetime.fromisoformat(l["net_utc"].replace("Z", "+00:00"))
        ref_id = l.get("ref_id") or _ref_lancement(l, net_dt)
    except (ValueError, KeyError):
        ref_id = None

    # Description traduite en français (cache disque ; fallback :
    # description originale si Gemini est en panne ou sans clé).
    # Un report ne répète PAS la description de mission : c'est une fiche
    # de changement d'horaire, pas une nouvelle annonce. On évite aussi
    # l'appel Gemini inutile au moment du report.
    description_fr = None
    if l.get("mission_description") and not report_de:
        description_fr = translate_to_french(l["mission_description"])

    # ── Images (phase 7.2, retour utilisateur : « les photos sont
    # géniales ! ») : la PHOTO LL2 passe en GRANDE image (elle était
    # écrasée en vignette de 80 px), l'écusson `patch` prend la vignette
    # (s'il existe), et le T-15min affiche l'INFOGRAPHIC en grand (le
    # schéma de mission est le meilleur visuel « c'est maintenant »).
    image_url = (
        l.get("infographic")
        if (palier == "T-15min" and l.get("infographic"))
        else l.get("image")
    ) or l.get("image")
    vignette = l.get("patch")   # écusson ; sinon grande image seule

    builder = launch_embed(
        mission_name=nom_mission,
        rocket=l["rocket"],
        payload=charge_utile,
        launch_site=l["launch_site"],
        orbit=l["orbit"],
        operator=l["operator"],
        launch_time=_formater_fenetre(
            l["net_utc"], l["window_start"], l["window_end"], l.get("net_precision"),
        ),
        weather_prob=l.get("weather_prob"),
        booster_reuse=l.get("booster_reuse"),
        narrative=l.get("narrative"),
        timestamp_text=timestamp_text,
        subcategory=l["sous_categorie"],
        thumbnail_url=vignette,
        image_url=image_url,
        ref_id=ref_id,
        # Retour utilisateur 01/10 : le T-15min est l'alerte « C'EST
        # MAINTENANT » → rouge urgence + bandeau 🚨 SIGNAL IMMINENT.
        imminent=(palier == "T-15min"),
        # Retour 09/10 (screenshot : SDA Tranche 1 en orange au lieu du
        # noir SpaceX) : le crescendo 1j ne doit PAS écraser la couleur
        # opérateur — l'orange J-1 n'existe plus pour les lancements.
        # Restent les overrides : T-15min rouge (imminent), report jaune
        # (report_de), résultat vert/rouge (construire_embed_resultat).
        attention=0,
        # Retour 08/10 (souci 2) : liserai JAUNE pour les reports (la
        # couleur opérateur s'applique aux fiches normales ; le T-15min
        # reste ROUGE via `imminent`, priorité de EmbedBuilder).
        couleur=(JAUNE_REPORT if report_de else None),
        # Retour utilisateur 05/10 : un report ne doit PAS ressembler à
        # une fiche standard — le titre crie le changement d'horaire.
        titre=f"⏩ REPORT — {nom_mission}" if report_de else None,
    )
    # L'ancien créneau est affiché juste SOUS la « Date de tir » ; le
    # nouveau y figure déjà, inutile de le répéter avec une flèche.
    if report_de:
        builder.fields.insert(
            6,
            (
                "⏩",
                "Report — ancien créneau",
                _creneau_txt(report_de),
            ),
        )
    # ── Enrichissements rev.3 (retours 30/09) ────────────────────
    if l.get("mission_type"):
        libelle = TYPES_MISSION_FR.get(l["mission_type"], l["mission_type"])
        builder.fields.insert(-1, ("🧭", "Type de mission", libelle))
    if l.get("status") and l["status"] != "N/A":
        libelle_statut = STATUTS_FR.get(l["status"], l["status"])
        builder.fields.insert(-1, ("🔖", "Statut du tir", libelle_statut))
    if description_fr and not report_de:
        morceaux = decouper_description(str(description_fr))
        total = len(morceaux)
        for index, morceau in enumerate(morceaux, start=1):
            libelle = "La mission" if total == 1 else f"La mission ({index}/{total})"
            builder.fields.insert(-1, ("📝", libelle, morceau))
    if l.get("webcast_live"):
        builder.fields.insert(
            -1, ("🔴", "Direct", "Retransmission EN COURS — liens sur la fiche LL2")
        )
    # Raison du report (retour utilisateur) : field dédié, pleine largeur,
    # UNIQUEMENT sur la carte de report. `report_raison` reste stocké dans
    # `donnees_brutes` après coup et les paliers J-7/J-1/T-15 réutilisent
    # cette fiche : sans le garde `report_de`, une fiche « Go » racontait
    # un report passé (retour utilisateur 14/11).
    if report_de and l.get("report_raison"):
        builder.fields.insert(
            -1, ("📌", "Raison du report", str(l["report_raison"])[:1000])
        )
    return builder.to_dict()


# Couleurs des messages « à part » (retour 08/10, souci 2) :
JAUNE_REPORT = 0xF1C40F    # report : jaune (visible, ni rouge ni orange)
VERT_SUCCES = 0x2ECC71     # résultat : succès
ROUGE_ECHEC = 0xE74C3C     # résultat : échec (même rouge que T-15min)


def construire_embed_resultat(l: dict, succes: bool, details: str = "") -> dict:
    """Message de résultat (2.2.5) : succès ou échec du tir."""
    nom_mission = _nom_sans_placeholder(l.get("mission_name")) or "Lancement"
    charge_utile = _nom_sans_placeholder(l.get("payload")) or "Non communiqué"
    titre = (
        f"✅ LANCEMENT RÉUSSI — {nom_mission}"
        if succes else f"❌ ÉCHEC DU LANCEMENT — {nom_mission}"
    )
    builder = launch_embed(
        mission_name=nom_mission,
        rocket=l["rocket"],
        payload=charge_utile,
        launch_site=l["launch_site"],
        orbit=l["orbit"],
        operator=l["operator"],
        launch_time=_creneau_txt(l["net_utc"]),
        # Retour 16/10 : « inutile la proba de tir pour les succès » —
        # le champ est retiré DES messages de résultat.
        result=True,
        narrative=(
            "Les moteurs se sont tus : la source annonce un lancement réussi. "
            "L'insertion sur l'orbite cible et la réussite de la mission ne "
            "sont pas vérifiées séparément."
            if succes else
            "Un silence lourd a suivi l'allumage. La source annonce l'échec "
            "du lancement ; le statut de la mission n'est pas qualifié."
        ),
        subcategory=l["sous_categorie"],
        thumbnail_url=l.get("patch"),
        image_url=l.get("image"),
        titre=titre,
        # Retour 08/10 (souci 2) : liserai VERT sur un succès, ROUGE sur
        # un échec — la couleur opérateur ne s'applique qu'aux fiches
        # normales (7j/1j) et aux annonces.
        couleur=(VERT_SUCCES if succes else ROUGE_ECHEC),
    )
    if details:
        builder.fields.append(("📄", "Détails", details[:1000]))
    return builder.to_dict()


# ── Raison d'échec communiquée APRÈS le résultat ─────────────────────────────
# LL2 publie parfois le `failreason` seulement quelques heures après le tir
# (retour réel 15/11 : Vulcan VC6L / Amazon Leo LV-01, « Failure » sans raison
# au moment du message). Le résultat est déjà posté et l'event est passé à
# « termine » : `_traiter_resultats` ne le reverra plus. On enrichit donc EN
# PLACE les messages récents dès que la source publie la raison — sans repost.
# La fiche du cycle sert de source quand elle est là ; après 24 h, la fiche
# normalisée stockée à la finalisation permet encore d'interroger X.
CLE_STATE_DETAILS_ECHECS = "lancements_details_echecs"
FENETRE_DETAILS_ECHECS = timedelta(days=2)
# Une recherche X par échec toutes les 30 min : X n'est pas gratuit et
# une raison officielle ne change pas toutes les 10 min.
CLE_STATE_X_ECHECS = "lancements_x_echecs"
X_INTERVAL_MIN = 30


def _statut_texte(data: dict) -> str:
    """Statut lisible, qu'il vienne de LL2 brut ou des données normalisées."""
    statut = data.get("status")
    if isinstance(statut, dict):
        statut = statut.get("name") or statut.get("abbrev") or ""
    return str(statut or "").casefold()


def _details_echec(data: dict) -> str:
    """Raison d'échec publiable depuis un objet LL2, ou chaîne vide.

    Ne JAMAIS inventer de cause : si `failreason` est vide, on ne met rien.
    Un échec partiel sans raison garde au moins la mention « Échec PARTIEL ».
    """
    statut = _statut_texte(data)
    raison = str(data.get("failreason") or "").strip()
    if "partial failure" in statut:
        return f"Échec PARTIEL — {raison}" if raison else "Échec PARTIEL"
    if "failure" in statut:
        return raison
    return ""


def _etat_details_echecs() -> dict:
    try:
        etat = db.charger_state(CLE_STATE_DETAILS_ECHECS) or {}
        donnees = etat.get("donnees_etat") or {}
        return dict(donnees) if isinstance(donnees, dict) else {}
    except Exception:
        logger.warning("État des raisons d'échec illisible", exc_info=True)
        return {}


def _etat_x_echecs() -> dict:
    try:
        etat = db.charger_state(CLE_STATE_X_ECHECS) or {}
        donnees = etat.get("donnees_etat") or {}
        return dict(donnees) if isinstance(donnees, dict) else {}
    except Exception:
        logger.warning("État des recherches X illisible", exc_info=True)
        return {}


def _x_peut_interroger(etat: dict, external_id: str, now: datetime) -> bool:
    """Anti-flood X : une tentative par échec au plus toutes les 30 min."""
    valeur = etat.get(str(external_id))
    if isinstance(valeur, dict):
        valeur = valeur.get("derniere_tentative")
    if not valeur:
        return True
    try:
        dernier = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
        if dernier.tzinfo is None:
            dernier = dernier.replace(tzinfo=timezone.utc)
        return now - dernier >= timedelta(minutes=X_INTERVAL_MIN)
    except (TypeError, ValueError):
        return True


def _memoriser_etat_x(etat: dict) -> None:
    try:
        db.sauvegarder_state(CLE_STATE_X_ECHECS, donnees_etat=etat)
    except Exception:
        logger.warning("État des recherches X non mémorisé", exc_info=True)


def _memoriser_details_echec(external_id: str, details: str) -> None:
    """Mémorise la raison déjà éditée pour ne pas re-PATCH le même message."""
    if not external_id or not details:
        return
    etat = _etat_details_echecs()
    if etat.get(str(external_id)) == details:
        return
    etat[str(external_id)] = details
    try:
        db.sauvegarder_state(CLE_STATE_DETAILS_ECHECS, donnees_etat=etat)
    except Exception:
        logger.warning("Raison d'échec non mémorisée", exc_info=True)


def _enrichir_details_echecs(dry_run: bool, bruts: Optional[list[dict]]) -> int:
    """Ajoute la raison d'échec aux résultats DÉJÀ postés, si elle arrive.

    Retourne le nombre de messages édités. Aucun nouvel envoi : on retrouve
    le message de résultat via `posted_messages`, et on le PATCH en place.
    """
    if dry_run:
        return 0

    par_id = {
        str(l.get("external_id") or l.get("id")): l
        for l in (bruts or [])
        if isinstance(l, dict) and (l.get("external_id") or l.get("id"))
    }

    etat = _etat_details_echecs()
    etat_x = _etat_x_echecs()
    x_modifie = False
    now = datetime.now(timezone.utc)
    limite = (now - FENETRE_DETAILS_ECHECS).isoformat()
    conn = db.get_connection()
    try:
        events = conn.execute(
            """SELECT id, external_id, donnees_brutes FROM events
               WHERE categorie = 'lancements' AND source = 'll2'
                 AND statut = 'termine' AND date_evenement >= ?
                 AND external_id IS NOT NULL""",
            (limite,),
        ).fetchall()
    finally:
        conn.close()

    edites = 0
    for event in events:
        external_id = str(event["external_id"])
        data = par_id.get(external_id)
        if not data:
            # Le tir n'est plus dans la liste LL2 (passé depuis > 24 h) :
            # la fiche normalisée stockée à la finalisation suffit pour
            # retrouver l'opérateur, la mission et le statut d'échec.
            stocke = event["donnees_brutes"]
            if isinstance(stocke, str):
                try:
                    stocke = json.loads(stocke)
                except json.JSONDecodeError:
                    stocke = None
            if not isinstance(stocke, dict) or "failure" not in _statut_texte(stocke):
                continue
            data = stocke

        message = db.get_message_par_palier(event["id"], "resultat")
        if not message or not message.get("message_id_discord"):
            continue
        # Une raison a déjà été éditée pour ce résultat : ne pas refaire
        # d'appel X ni de PATCH à chaque cycle.
        if etat.get(external_id):
            continue

        # Source officielle X d'abord (si un jeton est configuré), puis
        # repli LL2. Sans jeton, aucun appel réseau n'est fait ici.
        details = ""
        if (
            x_source.disponible()
            and x_source.est_echec(data)
            and _x_peut_interroger(etat_x, external_id, now)
        ):
            try:
                details = x_source.raison_officielle(data)
            except Exception:
                # Une réponse X inhabituelle ne doit jamais casser le
                # cycle : on retombe sur LL2 et on retentera plus tard.
                logger.warning(
                    "Raison X non exploitable pour %s", external_id,
                    exc_info=True,
                )
                details = ""
            etat_x[external_id] = {"derniere_tentative": now.isoformat()}
            x_modifie = True
        if not details:
            details = _details_echec(data)
        if not details or etat.get(external_id) == details:
            continue

        try:
            # `data` peut être la fiche normalisée stockée (elle porte déjà
            # mission_name) ou l'objet LL2 brut du cycle.
            l = data if data.get("mission_name") else normaliser(data)
            if not l.get("mission_name"):
                continue
            payload = construire_embed_resultat(l, succes=False, details=details)
            import asyncio

            diag: dict = {}
            ok = asyncio.run(discord_sender.edit_embed(
                "lancements", str(message["message_id_discord"]), payload,
                diagnostic=diag,
            ))
        except Exception:
            logger.warning(
                "Raison d'échec non ajoutée au résultat de %s",
                external_id, exc_info=True,
            )
            continue

        if ok:
            etat[external_id] = details
            _memoriser_details_echec(external_id, details)
            edites += 1
            logger.info(
                "Raison d'échec ajoutée au résultat déjà posté : %s — %s",
                l.get("mission_name"), details,
            )
        else:
            etat_edition = asyncio.run(continuite.qualifier_echec(
                str(message["message_id_discord"]),
                config.get_webhook("lancements") or "",
                statut=diag.get("statut"), code=diag.get("code"),
            ))
            if etat_edition == continuite.ANCIEN_PROPRIETAIRE:
                # Carte publiée par un webhook remplacé : le texte ne peut
                # plus être complété. On l'acte une fois pour ne pas
                # réinterroger Discord à chaque cycle de 10 min.
                etat[external_id] = details
                _memoriser_details_echec(external_id, details)
                logger.warning(
                    "Raison d'échec non ajoutée à %s : carte d'un ancien "
                    "webhook, non éditable (%s)",
                    l.get("mission_name"), etat_edition,
                )
    if x_modifie:
        _memoriser_etat_x(etat_x)
    return edites


# ══════════════════════════════════════════════════════════════════
# Persistance (events + alert_schedule + posted_messages)
# ══════════════════════════════════════════════════════════════════

# Tolérance au GLISSEMENT de la date LL2 (05/10) : entre deux cycles, LL2
# décale parfois `net` de quelques dizaines de secondes sans changement de
# programme. Constaté en réel sur SDA Tranche 1 Transport Layer A :
# 08:17:00 → 08:17:21 (23h30) puis → 08:18:17 (06h50) — chaque report
# reconstruisait les paliers et laissait tomber le T-15min « à moitié
# passé ». Au 4ᵉ report (08:17 → 06/10 08:17), le T-15min armé la
# veille au soir n'existait plus : un rappel T-15min a failli partir
# 24 H avant le tir (le réveil 08:02 du 05/10 tournait sur un palier
# re-à-venir). On épargne donc une échéance dépassée de moins de 90 s
# (≥ aux deux glissements observés, 21 s et 56 s).
TOLERANCE_REPORT_SEC = 90


def _paliers_depuis(net_utc: str) -> list[tuple[str, str]]:
    """Échéances des paliers (UTC ISO) qui ne sont PAS déjà passées (1.5.3).

    Une échéance dépassée de moins de TOLERANCE_REPORT_SEC est conservée :
    le glissement de la date LL2 ne doit pas faire perdre le rappel.
    """
    net = datetime.fromisoformat(net_utc.replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    paliers = []
    for nom, delta in PALIERS_LANCEMENT:
        echeance = net - delta
        if echeance > now or (now - echeance).total_seconds() <= TOLERANCE_REPORT_SEC:
            paliers.append((nom, echeance.isoformat()))
    return paliers


# ── Micro-glissements LL2 : comptage silencieux + résumé quotidien #logs ──
# Retour utilisateur 06/10 : « lors de ces actions silencieuses, je serai
# notifié dans les logs ? » Un glissement ≤ 90 s ne produit NI fiche NI
# message temps réel (voulu : LL2 réajuste `net` de quelques secondes sans
# cesser — SDA est passé de 08:17:00 à 08:17:21 puis 08:17:44 en une nuit ;
# un message par glissement noierait #logs). MAIS silencieux ≠ invisible :
# chaque glissement est compté en base (source_state) et le RÉSUMÉ part en
# UN SEUL message #logs par jour, au premier cycle du lendemain.

CLE_STATE_GLISS = "glissements_mineurs"


def _jour_paris(now: datetime | None = None) -> str:
    """Jour calendaire de PARIS : les résumés suivent le fuseau utilisateur."""
    return vers_paris(now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")


def _jour_fr_depuis_iso(jour_iso: str) -> str:
    """'2026-10-05' → '5 octobre 2026'."""
    try:
        return f"{int(jour_iso[8:10])} {MOIS_FR[int(jour_iso[5:7]) - 1]} {jour_iso[:4]}"
    except (ValueError, IndexError):
        return jour_iso


def noter_glissement_mineur(mission: str, glissement_s: float) -> None:
    """Compte un glissement LL2 mineur absorbé — AUCUN envoi Discord ici.

    Le lot du jour vit dans source_state (`glissements_mineurs`) : il
    survit aux redémarrages et le résumé part quel que soit le cycle qui
    franchira minuit. Comptage best-effort, jamais bloquant.
    """
    try:
        etat = (db.charger_state(CLE_STATE_GLISS) or {}).get("donnees_etat") or {}
        jour = _jour_paris()
        if etat.get("jour") != jour:
            # Le résumé de la veille a déjà été flushé au cycle précédent ;
            # ce reset ne peut perdre une trace que si le service est mort
            # entre les deux — acceptable pour une trace non bloquante.
            etat = {"jour": jour, "total": 0, "missions": {}}
        etat["total"] = int(etat.get("total") or 0) + 1
        missions = etat.setdefault("missions", {})
        missions.setdefault(mission, []).append(int(glissement_s))
        db.sauvegarder_state(CLE_STATE_GLISS, donnees_etat=etat)
        logger.info(
            "Micro-glissement compté (%d aujourd'hui) : %s (%d s)",
            etat["total"], mission, glissement_s,
        )
    except Exception:
        logger.exception("Comptage du glissement mineur impossible (non bloquant)")


def _poster_sur_logs(payload: dict) -> bool:
    """Envoi #logs dédié (webhook « logs »), jamais bloquant."""
    try:
        webhook = config.get_webhook("logs")
    except Exception:
        webhook = None
    if not webhook:
        return False
    try:
        reponse = requests.post(webhook, json=payload, timeout=10)
        if reponse.status_code in (200, 204):
            logger.info("Résumé glissements LL2 envoyé dans #logs")
            return True
        logger.error("Résumé glissements LL2 refusé (HTTP %s)", reponse.status_code)
    except Exception as exc:
        logger.error("Résumé glissements LL2 impossible : %s", exc)
    return False


def _flush_resume_glissements(dry_run: bool = False) -> bool:
    """UN message #logs par jour (anti-flood) : le résumé de la VEILLE.

    Appelé en fin de cycle — y compris les cycles sans LL2 (budget API,
    panne). Ne poste que si le lot compté date d'un jour PARIS précédent ;
    pendant la journée, le comptage continue en silence.
    """
    try:
        etat = (db.charger_state(CLE_STATE_GLISS) or {}).get("donnees_etat") or {}
    except Exception:
        logger.exception("Lecture du compteur de glissements impossible (non bloquant)")
        return False
    total = int(etat.get("total") or 0)
    if not etat or not total:
        return False
    if etat.get("jour") == _jour_paris():
        return False  # journée en cours : le résumé part au 1er cycle de demain

    missions = etat.get("missions") or {}
    lignes = [
        f"• {mission} — {len(ecarts)} glissement{'s' if len(ecarts) > 1 else ''} "
        f"({', '.join(f'{e} s' for e in ecarts)})"
        for mission, ecarts in sorted(missions.items())
    ]
    pluriel = "s" if total > 1 else ""
    resume = (
        f"__{total} micro-glissement{pluriel} LL2 absorbé{pluriel} "
        f"silencieusement le {_jour_fr_depuis_iso(etat['jour'])}__\n\n"
        + "\n".join(lignes[:25])
    )
    if len(lignes) > 25:
        resume += f"\n… et {len(lignes) - 25} autre(s) mission(s)"
    resume += (
        f"\n\nAucune fiche de report : glissements ≤ {TOLERANCE_REPORT_SEC} s, "
        "paliers recalculés en base (rappels intacts)."
    )
    if dry_run:
        logger.info("[DRY-RUN] Résumé glissements #logs : %d ligne(s)", len(lignes))
        return False
    # Compteur remis à zéro AVANT l'envoi : un échec Discord ne doit pas
    # re-poster le même résumé à chaque cycle (anti-doublon, cf. actus).
    try:
        db.sauvegarder_state(CLE_STATE_GLISS, donnees_etat=None)
    except Exception:
        logger.exception("RàZ du compteur de glissements impossible (non bloquant)")
        return False
    return _poster_sur_logs({
        "embeds": [{
            "title": (
                "🔇 GLISSEMENTS LL2 — RÉSUMÉ DU "
                f"{_jour_fr_depuis_iso(etat['jour']).upper()}"
            ),
            "description": resume,
            "color": 0x2F4F4F,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "SENTINELLE SPATIALE · Ajustements silencieux"},
        }],
        "username": "⚙️ Radar silencieux",
    })


def creer_lancement_en_bdd(l: dict) -> int:
    """Insère l'événement + ses paliers ; retourne l'id BDD.

    La réf est générée UNE fois (datée de la date de tir connue à la
    création) et stockée dans donnees_brutes : les reports ne la
    changent pas (même événement = même réf, logs faciles).

    Date FLOUE (02/10) : l'événement est bien créé (il est réel, il
    finira par être daté), mais SANS palier. Un « T-7j » calculé sur la
    date placeholder 31/12/2026 de LL2 annoncerait 14 lancements Rivada /
    USSF / iQPS / Dream Chaser comme « imminents » au 31/12 — un
    mensonge. LL2 publie la vraie date plus tard → le cycle la détecte et
    arme les paliers à ce moment-là (cf. run_lancements).
    """
    if not l.get("ref_id"):
        try:
            net_dt = datetime.fromisoformat(l["net_utc"].replace("Z", "+00:00"))
            l["ref_id"] = _ref_lancement(l, net_dt)
        except (ValueError, KeyError):
            l["ref_id"] = None
    event_id = db.creer_event(
        categorie="lancements",
        titre=l["mission_name"],
        sous_categorie=l["sous_categorie"],
        description=l.get("mission_description"),
        date_evenement=l["net_utc"],
        statut="a_venir",
        donnees_brutes=l,
        source="ll2",
        external_id=l["external_id"],
    )
    paliers = _paliers_depuis(l["net_utc"]) if l.get("date_precise") else []
    if paliers:
        db.creer_paliers_multiples(event_id, paliers)
    return event_id


def _purger_paliers_si_date_floue(event_id: int, l: dict) -> int:
    """Auto-réparation : supprime les rappels d'un tir SANS date ferme.

    Indispensable parce que les 14 événements créés AVANT cette règle
    ont déjà 42 paliers en base, datés du 31/12/2026 — sans ce passage
    en cycle, ils exploseraient tous le 31/12. Le tir reste visible en
    base, il perd simplement ses rappels jusqu'à ce que LL2 donne l'heure.
    """
    if l.get("date_precise"):
        return 0
    try:
        restants = [
            p for p in db.get_paliers_par_event(event_id)
            if not (p.get("envoye") if isinstance(p, dict) else p["envoye"])
        ]
    except Exception:
        logger.warning("Paliers illisibles pour l'event %s (purge ignorée)",
                       event_id, exc_info=True)
        return 0
    if not restants:
        return 0
    db.supprimer_paliers_par_event(event_id)
    return len(restants)


# ══════════════════════════════════════════════════════════════════
# Cycle principal (fetch → filtre → crée/reporté → alertes → résultat)
# ══════════════════════════════════════════════════════════════════

#: Lignes de mission dans l'info #logs groupée. Le champ « Message » de
#: `log_embed` est plafonné à 1024 caractères par Discord : 6 lignes
#: (nom court + deux dates ISO) tiennent avec de la marge.
MAX_LIGNES_REPORTS_LOGS = 6


def _payload_reports_silencieux(reports: list[dict]) -> dict:
    """Payload #logs groupé des reports non annoncés d'UN cycle.

    Retour 24/11 : LL2 déplace en masse ses dates-placeholders
    (31/12/2026 → 31/12/2027) pour des tirs jamais annoncés. Un message
    par tir a produit 30 posts #logs en une journée (46 en 7 jours) :
    le détail reste complet, mais dans UN embed par cycle.
    """
    lignes: list[str] = []
    for report in reports:
        nom = str(report.get("mission") or "Lancement").strip()[:55]
        # Demande 23/11 : la durée du décalage, même dans l'info discrète.
        ecart = formater_ecart_horaire(
            report.get("ancien"), report.get("nouveau")
        )
        suffixe = f" ({ecart})" if ecart else ""
        lignes.append(
            f"• **{nom}** : {report.get('ancien')} → "
            f"{report.get('nouveau')}{suffixe}"
        )
    reste = len(lignes) - MAX_LIGNES_REPORTS_LOGS
    if reste > 0:
        lignes = lignes[:MAX_LIGNES_REPORTS_LOGS] + [f"… et {reste} autre(s)"]
    intro = (
        f"{len(reports)} report(s) détecté(s) ce cycle sur des tirs qui "
        "n'avaient encore reçu AUCUNE alerte :\n"
    )
    from sentinelle.core.embed_templates import log_embed

    return log_embed(
        severity="🟠 REPORTS NON ANNONCÉS",
        module="lancements",
        message=intro + "\n".join(lignes),
    ).to_dict()


def _notifier_reports_silencieux(reports: list[dict]) -> None:
    """Une seule info #logs par cycle pour les reports non annoncés.

    Non bloquant : le webhook #logs manquant ou la panne Discord ne
    doivent pas casser le cycle (les reports BDD sont déjà appliqués).
    """
    if not reports:
        return
    try:
        webhook = config.get_webhook("logs")
        if not webhook:
            return
        payload = _payload_reports_silencieux(reports)
        import requests as _rq

        corps = {"embeds": [payload]}
        resp = _rq.post(webhook, json=corps, timeout=10)
        if resp.status_code not in (200, 204):
            logger.error("Info #logs refusée par Discord (%s)", resp.status_code)
        else:
            logger.info(
                "%d report(s) non annoncé(s) notifié(s) en une info #logs",
                len(reports),
            )
    except Exception:
        logger.exception("Notification #logs impossible (non bloquant)")


def _envoyer_embed(categorie: str, payload: dict, event_id: int, palier: str) -> bool:
    """Envoie l'embed via le sender central et trace le message en BDD."""
    import asyncio

    message_id = asyncio.run(
        discord_sender.send_embed(categorie, payload, subcategory=None)
    )
    if message_id:
        db.enregistrer_message_discord(event_id, palier, message_id, categorie)
        return True

    logger.error("Échec d'envoi Discord — le palier restera 'non envoyé' (retry)")
    return False


def _envoyer_paliers_dus(dry_run: bool) -> int:
    """Envoie les alertes dont l'échéance BDD est atteinte (T-15min, 1j…).

    Extrait de run_lancements (fix 01/10) : doit pouvoir tourner MÊME
    quand LL2 est injoignable — les paliers vivent en BDD, leur contenu
    ne dépend PAS de l'API (panne LL2 réelle 15h10-15h26 UTC le 01/10 :
    l'ancien `return 0` immédiat aurait retardé le T-15min de
    Transporter-18 pendant toute la panne).
    """
    actions = 0
    now = datetime.now(timezone.utc)
    for palier_row in db.get_paliers_a_envoyer(now.isoformat()):
        event = db.get_event(palier_row["event_id"])
        if not event or event["categorie"] != "lancements":
            continue
        if event["statut"] != "a_venir":
            db.marquer_palier_envoye(palier_row["id"])
            continue

        # DERNIER REMPART (02/10) : un tir SANS horaire ferme ne doit
        # jamais envoyer de « T-15min », même si un rappel a survécu à la
        # purge. Constaté en réel : `Falcon Heavy | USSF-75` gardait 3
        # rappels datés du 31/12/2026 alors que sa date est un placeholder
        # — il était passé au-delà de l'horizon des 30 pendant une fenêtre
        # de throttle LL2, donc la purge du cycle ne l'avait jamais vu.
        # On applique donc l'invariant AU MOMENT DE L'ENVOI : c'est le
        # dernier point où l'on peut encore empêcher le mensonge.
        stocke = event["donnees_brutes"] or {}
        if isinstance(stocke, str):
            try:
                stocke = json.loads(stocke)
            except json.JSONDecodeError:
                stocke = {}
        if stocke.get("date_precise") is False:
            db.supprimer_paliers_par_event(event["id"])
            logger.warning(
                "Rappels d'un tir sans horaire ferme supprimés à l'envoi : %s",
                event["titre"],
            )
            continue

        # STATUT NON CONFIRMÉ (05/10) : un « T-15min » rouge « SIGNAL
        # IMMINENT » serait un mensonge tant que LL2 affiche « TBC / TBD »
        # (SDA Tranche 1, 05/10). Les paliers J-7/J-1, eux, annoncent une
        # DATE : ils partent malgré TBC, la fiche affichant « Date à
        # confirmer » (retour 13/11 : J-1 du Starship Flight 15 retenu
        # toute la nuit). Le palier n'est PAS supprimé : si LL2 confirme
        # (Go) sans changer la date, il partira au tick suivant.
        statut = stocke.get("status")
        if statut in STATUTS_NON_CONFIRMES:
            if statut == "TBC" and palier_row["palier"] in PALIERS_AUTORISES_TBC:
                logger.info(
                    "Alerte %s maintenue malgré « Date à confirmer » : %s",
                    palier_row["palier"], event["titre"],
                )
            else:
                logger.info(
                    "Alerte %s retenue : %s est « %s » (LL2 n'a pas confirmé le tir)",
                    palier_row["palier"], event["titre"],
                    STATUTS_FR.get(statut, statut),
                )
                continue

        l = event["donnees_brutes"] or {}
        if isinstance(l, str):
            try:
                l = json.loads(l)
            except json.JSONDecodeError:
                l = {}
        payload = construire_embed(l, palier=palier_row["palier"])
        if dry_run:
            logger.info(
                "[DRY-RUN] Palier %s pour %s", palier_row["palier"], event["titre"]
            )
            actions += 1
            continue

        if _envoyer_embed("lancements", payload, event["id"], palier_row["palier"]):
            db.marquer_palier_envoye(palier_row["id"])
            actions += 1
            logger.info("Alerte %s envoyée : %s", palier_row["palier"], event["titre"])
    return actions


def run_lancements(dry_run: bool = False) -> int:
    """Cycle complet du module (retourne le nombre d'actions Discord)."""
    actions = 0
    # Retour 24/11 : les reports non annoncés sont accumulés pendant le
    # cycle puis notifiés en UNE seule info #logs (anti-flood quand LL2
    # déplace en masse ses dates-placeholders).
    reports_silencieux: list[dict] = []
    now = datetime.now(timezone.utc)

    # ── 1. Récupération + filtre ──
    # BUDGET API (02/10) : le cron passe toutes les 10 min pour les
    # PALIERS, qui vivent en BDD — LL2 n'est pas nécessaire pour livrer
    # une alerte T-15min. Donc on n'interroge LL2 que si la fenêtre de
    # throttle est passée ET que l'intervalle minimum est écoulé ; sinon
    # le cycle fait quand même son travail le plus important : les
    # alertes dues et les réveils one-shot.
    def _cycle_sans_ll2(motif: str) -> int:
        """Repli : alertes BDD + réveils, sans toucher l'API."""
        logger.info(motif)
        n = _envoyer_paliers_dus(dry_run)
        from sentinelle.core.scheduler import programmer_reveils_categorie

        programmer_reveils_categorie("lancements", "lancements")
        _flush_resume_glissements(dry_run)
        return n

    if not _ll2_autorise():
        return actions + _cycle_sans_ll2(
            "LL2 sous budget d'appel (%d s restantes) — alertes BDD uniquement"
            % ll2_throttle_remaining()
        )

    # Curseur de repagination relu UNE fois par cycle : il survit ainsi
    # aux redémarrages (déploi, reboot), qui remettaient sinon la
    # repagination à zéro et empêchaient la couverture d'avancer.
    if not _CACHE_INVENTAIRE["ts"]:
        _charger_curseur()

    try:
        # Horizon d'alerte : `detailed`, il porte la précision du T-15min.
        bruts = fetch_lancements()
    except requests.RequestException as exc:
        logger.error("LL2 injoignable : %s (alertes BDD maintenues)", exc)
        from sentinelle.core import superviseur

        superviseur.noter_execution("lancements", "echec")
        # Fix 01/10 (panne LL2 réelle 15h10-15h26 UTC) : même LL2 KO, les
        # PALIERS DUS partent quand même — ils vivent en BDD et ne dépendent
        # pas de l'API. L'ancien `return 0` immédiat aurait retardé un
        # T-15min (Transporter-18 : échéance 18h03) pendant toute la panne.
        return actions + _cycle_sans_ll2("Cycle lancements sans LL2 (panne)")

    try:
        # Inventaire : UNE page par visite, la pagination s'étale sur
        # plusieurs cycles (LL2 throttle les rafales).
        inventaire = fetch_inventaire()
    except requests.RequestException as exc:
        # Non bloquant : l'horizon d'alerte suffit à faire tourner le
        # cycle. On ne perd que la complétude de l'inventaire.
        logger.warning("Inventaire LL2 indisponible (%s) — horizon seul", exc)
        inventaire = []
    if inventaire:
        bruts = fusionner_detail(inventaire, bruts)
    pertinents = filtrer_lancements(bruts)
    logger.info("LL2 : %d lancement(s) pertinent(s) sur %d", len(pertinents), len(bruts))

    # ── 2. Création / détection de report ──
    for launch in pertinents:
        l = normaliser(launch)
        existant = db.get_event_par_source("ll2", l["external_id"])

        if not existant:
            if dry_run:
                # 5.2.1 : rien envoyé, RIEN CRÉÉ en BDD non plus
                logger.info("[DRY-RUN] Nouveau lancement %s — %s", l["mission_name"], l["net_utc"])
                actions += 1
                continue

            # Création SILENCIEUSE (specs 4.1 : les messages sont J-7 → J-1
            # → T-15min → résultat, pas d'annonce à la détection — sinon
            # spam. Le premier contact = le premier palier applicable, et
            # les paliers déjà passés sont ignorés, règle 1.5.3).
            event_id = creer_lancement_en_bdd(l)
            logger.info(
                "Lancement enregistré (silencieux) : %s — %s (%d palier(s))",
                l["mission_name"], l["net_utc"], len(_paliers_depuis(l["net_utc"])),
            )
            continue

        # Retour 09/11 : LL2 peut préciser le nom d'une mission classifiée
        # APRÈS la création (USSF-xxx ("R-5") → USSF-627). Le titre est
        # gravé à la création ; sans ce rafraîchissement, le public garde
        # le placeholder indéfiniment.
        if existant.get("titre") != l["mission_name"]:
            if dry_run:
                logger.info(
                    "[DRY-RUN] Titre LL2 à préciser : %s → %s",
                    existant.get("titre"), l["mission_name"],
                )
            else:
                db.maj_event(existant["id"], titre=l["mission_name"])
                logger.info(
                    "Titre LL2 précisé : %s → %s",
                    existant.get("titre"), l["mission_name"],
                )

        # Détection de report (1.5.4) : la date LL2 a-t-elle changé ?
        old_net = (existant.get("date_evenement") or "").replace("+00:00", "Z")
        new_net = l["net_utc"]
        if old_net and new_net and old_net != new_net:
            # 05/10 : LL2 glisse parfois `net` de quelques dizaines de
            # secondes (SDA : 08:17:00 → 08:17:44 le 05/10 23h00). La
            # tolérance de 90 s couvre les PALIERS depuis la nuit SDA ;
            # elle couvre aussi la FICHE de report : à l'affichage minute,
            # ancien et nouveau créneau y sont identiques → carte absurde
            # (« 10h17 → 10h17 », retour utilisateur du 05/10 soir).
            try:
                glissement_s = abs(
                    (
                        datetime.fromisoformat(new_net.replace("Z", "+00:00"))
                        - datetime.fromisoformat(old_net.replace("Z", "+00:00"))
                    ).total_seconds()
                )
            except ValueError:
                glissement_s = None
            glissement_mineur = (
                glissement_s is not None and glissement_s <= TOLERANCE_REPORT_SEC
            )
            logger.warning(
                "REPORT détecté pour %s : %s → %s%s",
                l["mission_name"], old_net, new_net,
                f" (glissement {glissement_s:.0f} s)" if glissement_s is not None else "",
            )
            # Réf FIGÉE à la création : le même événement garde sa réf malgré
            # le report → tous ses messages partagent la même réf (logs).
            # Fix 01/10 : à calculer AVANT maj_event — l'ancien ordre
            # sauvegardait donnees_brutes SANS ref_id, et le prochain palier
            # repartait avec une réf différente (réf « perdue » en BDD).
            l["ref_id"] = ((existant.get("donnees_brutes") or {}) or {}).get("ref_id") \
                if isinstance(existant.get("donnees_brutes"), dict) else None
            if not l["ref_id"]:
                try:
                    net_dt0 = datetime.fromisoformat(
                        (existant.get("date_evenement") or new_net).replace("Z", "+00:00")
                    )
                    l["ref_id"] = _ref_lancement(l, net_dt0)
                except (ValueError, KeyError):
                    l["ref_id"] = None

            # Raison du report (retour 08/10) : holdreason d'abord (le
            # champ officiel, rare), sinon le commentaire éditorial LL2 le
            # plus récent qui ressemble à une raison (météo, technique…).
            # Retour 14/11 : LL2 parle anglais et publie parfois un
            # commentaire générique ; on traduit, avec une correction
            # manuelle vérifiée quand elle existe. Calculée AVANT maj_event
            # pour que la raison soit stockée avec l'ancien créneau.
            raison = (
                (l.get("hold_reason") or "").strip()
                or (l.get("derniere_update") or "").strip()
            )
            corrigee = RAISONS_REPORT_VERIFIEES.get(l.get("external_id"))
            if corrigee:
                l["report_raison"] = corrigee
            elif raison:
                l["report_raison"] = _raison_report_fr(raison)

            # L'ancien créneau voyage avec l'événement : la copie publique
            # est reconstruite depuis `donnees_brutes`, et le rapport doit
            # pouvoir afficher l'ancienne heure, pas seulement la nouvelle.
            l["report_de"] = old_net
            db.maj_event(existant["id"], date_evenement=new_net, donnees_brutes=l)
            # Recalcul complet des paliers (les anciens partent, les futurs
            # sont recréés à partir de la nouvelle date — 1.5.4). Date
            # FLOUE → aucun rappel, c'est la date annoncée qui compte.
            db.supprimer_paliers_par_event(existant["id"])
            if l.get("date_precise"):
                nouveaux = _paliers_depuis(new_net)
                if nouveaux:
                    db.creer_paliers_multiples(existant["id"], nouveaux)

            if not l.get("date_precise"):
                logger.info(
                    "Report sans horaire ferme (%s) — AUCUN rappel programmé",
                    l["mission_name"],
                )

            if glissement_mineur:
                logger.info(
                    "Glissement LL2 mineur (%d s) pour %s — paliers recalculés, "
                    "AUCUNE fiche de report (≤ %d s)",
                    glissement_s, l["mission_name"], TOLERANCE_REPORT_SEC,
                )
                if not dry_run:
                    noter_glissement_mineur(l["mission_name"], glissement_s)
            elif not dry_run:
                # Retour 11/11 : l'embed était construit AVANT de savoir si
                # un message existait — Gemini était donc appelé (et pouvait
                # bloquer ~19 min sur un 503) pour un payload aussitôt jeté.
                # Trois rapports silencieux par cycle faisaient durer le
                # cycle 20 min, donc déclencher la fausse alerte « aucune
                # exécution depuis 29 min » du superviseur.
                # On ne construit le payload QUE s'il part réellement.
                if db.get_messages_par_event(existant["id"]):
                    payload = construire_embed(l, palier=None, report_de=old_net)
                    # Retour utilisateur 05/10 : les ANCIENS messages ne sont
                    # PLUS réveillés. L'édition Discord remonte leur horodatage
                    # à « maintenant » et appose « (modifié) » sous la fiche —
                    # le salon montrait 4 fiches horodatées 10h30 pour un tir
                    # repoussé trois fois en une nuit. Le message de report
                    # ci-dessous porte la correction avec la bonne date : c'est
                    # LUI la référence, l'historique du salon reste intact.
                    if _envoyer_embed(
                        "lancements", payload, existant["id"], palier="report"
                    ):
                        actions += 1
                        logger.info("Message de report envoyé : %s", l["mission_name"])
                else:
                    # Retour 08/10 (souci 1) : un report sur un tir DONT
                    # RIEN n'a encore été annoncé (aucun J-7/J-1/T-15 partis
                    # — le Starlink du 11/10 reporté au 12/10 avant tout
                    # message) ne doit PAS apparaître dans #lancements.
                    # Le changement de date est appliqué en BDD (fait plus
                    # haut : maj_event + paliers recalculés) et #logs est
                    # notifié pour information.
                    logger.info("Report silencieux (aucun message posté) : %s", l["mission_name"])
                    if not dry_run:
                        reports_silencieux.append({
                            "mission": l["mission_name"],
                            "ancien": old_net,
                            "nouveau": new_net,
                        })
            else:
                logger.info("[DRY-RUN] Report %s → %s", old_net, new_net)
                actions += 1
        else:
            # Pas de report : rafraîchissement SILENCIEUX de la fiche si
            # les infos utiles ont évolué (orbite, type, statut, fenêtre,
            # description) — les prochains paliers partent à jour.
            stocke = existant.get("donnees_brutes") or {}
            if isinstance(stocke, str):
                try:
                    stocke = json.loads(stocke)
                except json.JSONDecodeError:
                    stocke = {}

            # La date est devenue FERME sans que la chaîne change (LL2
            # passe de « en 2026 » à un horaire, en gardant le même `net`) :
            # il faut alors ARMER les rappels. C'est le pendant exact de
            # la purge ci-dessous — le tir « se réveille » tout seul.
            if l.get("date_precise") and stocke.get("date_precise") is False:
                if not dry_run:
                    armes = _paliers_depuis(l["net_utc"])
                    if armes:
                        db.creer_paliers_multiples(existant["id"], armes)
                    db.maj_event(existant["id"], date_evenement=l["net_utc"],
                                 donnees_brutes=l)
                    logger.info(
                        "Horaire LL2 désormais ferme pour %s — %d rappel(s) armé(s)",
                        l["mission_name"], len(armes),
                    )
                    continue

            cles_suivies = ("mission_name", "orbit", "mission_type",
                            "status", "weather_prob",
                            "mission_description", "window_start", "window_end",
                            "date_precise", "net_precision", "booster_reuse",
                            "image", "patch", "webcast_live")
            if any(l.get(k) != stocke.get(k) for k in cles_suivies):
                l["ref_id"] = stocke.get("ref_id")
                if not dry_run:
                    db.maj_event(existant["id"], donnees_brutes=l)
                    logger.info("Fiche mise à jour (sans report) : %s", l["mission_name"])
                else:
                    logger.info("[DRY-RUN] Fiche à mettre à jour : %s", l["mission_name"])

        # Auto-réparation (02/10) : un tir sans horaire ferme ne doit PAS
        # garder de rappels. C'est ce passage qui nettoie les 42 paliers
        # heredés de la règle précédente.
        if not dry_run and _purger_paliers_si_date_floue(existant["id"], l):
            logger.info(
                "Rappels supprimés (date non annoncée) : %s — %s",
                l["mission_name"], l.get("net_precision"),
            )

    # ── 3. Alertes dont l'échéance est atteinte (indépendant de LL2) ──
    actions += _envoyer_paliers_dus(dry_run)

    # ── 4. Résultat (2.2.5) : événements passés dont le résultat n'est pas posté ──
    # bruts est passé : les résultats se finalisent DEPUIS la liste déjà
    # récupérée (fix 02/10) — l'endpoint détail LL2 n'est qu'un fallback.
    actions += _traiter_resultats(dry_run, bruts)
    # Raison d'échec publiée APRÈS le résultat : éditer le message existant.
    actions += _enrichir_details_echecs(dry_run, bruts)
    logger.info("Lancements vus ce cycle : %d (inventaire)", len(bruts))

    # ── 5. Réveils à l'échéance exacte des paliers (fix 01/10) ──
    # Les paliers sont pollés par ce cron */10 : le T-15min partait au
    # premier tick suivant l'échéance (jusqu'à 10 min de retard). Un
    # one-shot à l'échéance exacte rend l'alerte PILE (le poll reste en
    # filet de sécurité ; auto-réparateur après redémarrage).
    from sentinelle.core.scheduler import programmer_reveils_categorie

    programmer_reveils_categorie("lancements", "lancements")

    # ── 6. Résumé quotidien des micro-glissements (anti-flood #logs) ──
    _flush_resume_glissements(dry_run)

    # ── 7. Reports non annoncés : UNE info #logs pour tout le cycle ──
    if not dry_run:
        _notifier_reports_silencieux(reports_silencieux)

    return actions


# Fix 02/10 : l'endpoint détail /launch/{id}/ est sévèrement throttlé par
# LL2 — 15 req/h par IP en temps normal, et encore MOINS autour des tirs
# très suivis (nuit du 01 au 02/10 : 429 en cascade pendant ~3 h dès que
# Falcon Heavy | NROL-97 eut tiré, chaque cron */10 ajoutant une requête
# de détail + les retries du superviseur → boucle 429 → retry → 429).
# Backoff minimal entre deux tentatives de détail après un échec.
RESULTAT_BACKOFF_MIN = 30


def _recuperer_detail_ll2(external_id: str) -> Optional[dict]:
    """FALLBACK : détail LL2 d'un tir absent de la liste du cycle (passé
    depuis > 24 h, ou liste indisponible). Backoff 30 min après un échec :
    re-tenter toutes les 10 min un endpoint qui répond 429 ne fait
    qu'épuiser le quota et nourrir la boucle 429 → retry → 429.
    """
    cle_backoff = f"resultat_check:{external_id}"
    etat = db.charger_state(cle_backoff) or {}
    dernier_echec = (etat.get("donnees_etat") or {}).get("dernier_echec")
    if dernier_echec:
        try:
            ecoule = datetime.now(timezone.utc) - datetime.fromisoformat(dernier_echec)
            if ecoule < timedelta(minutes=RESULTAT_BACKOFF_MIN):
                logger.info(
                    "Résultat %s : backoff LL2 (%d min après échec) — nouvelle tentative plus tard",
                    external_id, RESULTAT_BACKOFF_MIN,
                )
                return None
        except ValueError:
            pass  # état corrompu → on retente normalement
    try:
        resp = requests.get(
            f"https://ll.thespacedevs.com/2.2.0/launch/{external_id}/",
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        logger.error("Résultat LL2 indisponible pour %s : %s", external_id, e)
        from sentinelle.core import superviseur

        superviseur.noter_execution("lancements", "echec")  # LL2 résultat KO
        db.sauvegarder_state(
            cle_backoff,
            donnees_etat={"dernier_echec": datetime.now(timezone.utc).isoformat()},
        )
        return None
    if dernier_echec:
        # Succès après échec(s) : on lève le backoff (retour à la normale)
        db.sauvegarder_state(cle_backoff, donnees_etat=None)
    return data


def _traiter_resultats(dry_run: bool, bruts: Optional[list[dict]] = None) -> int:
    """Pour chaque lancement passé sans message de résultat : déterminer
    le statut final et poster succès/échec (2.2.5).

    Fix 02/10 (throttle LL2) : la liste /upcoming DÉJÀ récupérée par le
    cycle (hide_recent_before=24h) contient les tirs passés depuis moins
    de 24 h AVEC leur statut à jour → résultat finalisé DEPUIS CETTE
    LISTE, sans AUCUNE requête supplémentaire. L'endpoint détail
    /launch/{id}/ devient un simple fallback (tir absent de la liste),
    sous backoff 30 min (cf. _recuperer_detail_ll2).

    Fix 01/10 (critique) : seuls les statuts FINAUX LL2 sont traités.
    L'ancien code traitait « in flight » / « hold » / « tbd » comme des
    échecs → « ❌ ÉCHEC DU LANCEMENT » posté PENDANT le vol (le tir
    réussissait 10 min plus tard) et l'event marqué « termine » à jamais.
    """
    actions = 0
    now = datetime.now(timezone.utc)
    conn = db.get_connection()
    rows = conn.execute(
        """
        SELECT e.* FROM events e
        WHERE e.categorie = 'lancements' AND e.statut = 'a_venir'
          AND e.date_evenement < ? AND e.date_evenement > ?
        """,
        (now.isoformat(), (now - timedelta(days=7)).isoformat()),
    ).fetchall()
    # Les lancements passés de PLUS de 7 jours jamais finalisés par LL2
    # sont classés terminés : sans ça, chaque cycle interrogerait LL2
    # pour eux à l'infini (quota LL2). Un résultat arrivé après coup ne
    # sera simplement pas annoncé.
    conn.execute(
        """
        UPDATE events SET statut = 'termine'
        WHERE categorie = 'lancements' AND statut = 'a_venir'
          AND date_evenement <= ?
        """,
        ((now - timedelta(days=7)).isoformat(),),
    )
    conn.commit()
    conn.close()

    # Index des tirs DÉJÀ récupérés par le fetch principal de ce cycle :
    # y finaliser un résultat ne coûte AUCUNE requête (fix 02/10).
    par_id = {
        brut["id"]: brut
        for brut in (bruts or [])
        if isinstance(brut, dict) and brut.get("id")
    }

    for event in rows:
        # rows = rows SQL brutes : donnees_brutes est encore une string JSON
        brutes = event["donnees_brutes"]
        if isinstance(brutes, str):
            brutes = json.loads(brutes)
        l = brutes or {}
        if not l.get("external_id"):
            continue

        # Fix 02/10 : résultat GRATUIT depuis la liste du cycle quand le
        # tir y figure (toujours le cas dans les heures qui suivent un
        # tir — exactement la fenêtre où l'endpoint détail répond 429) ;
        # fallback détail backoffé sinon.
        data = par_id.get(l["external_id"])
        if data is None:
            data = _recuperer_detail_ll2(l["external_id"])
            if data is None:
                continue

        status_name = _statut_texte(data)
        if "success" in status_name:
            succes, details = True, ""
        elif "partial failure" in status_name:
            # Échec partiel : charge utile dégradée, pas un échec complet
            succes = False
            details = _details_echec(data)
        elif "failure" in status_name:
            succes = False
            details = _details_echec(data)
        else:
            # in flight, hold, tbd, scrub, go… : RIEN de final — on
            # retentera au prochain cycle (le cron passe toutes les 10 min).
            continue

        # Conserve la fiche NORMALISÉE au moment du résultat : elle porte
        # le statut final, indispensable pour enrichir le message une fois
        # le tir sorti de la liste LL2 des 24 h.
        l = normaliser(data)
        payload = construire_embed_resultat(l, succes, details)
        if dry_run:
            logger.info("[DRY-RUN] Résultat %s pour %s", status_name, event["titre"])
            actions += 1
            continue

        if _envoyer_embed("lancements", payload, event["id"], palier="resultat"):
            db.maj_event(event["id"], statut="termine", donnees_brutes=l)
            if details:
                _memoriser_details_echec(l["external_id"], details)
            actions += 1
            logger.info("Résultat envoyé : %s → %s", event["titre"], status_name)

    return actions
