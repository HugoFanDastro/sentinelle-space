"""🛬 SENTINELLE SPATIALE — Rentrées atmosphériques Space-Track (TIP)

Source unique : la classe `tip` de Space-Track. Un TIP est une PRÉVISION
de rentrée : la position `LAT`/`LON` est le point de passage à 10 km
d'altitude, pas le point d'impact. Les messages le disent explicitement.

Cadence :
  - 1 cycle par heure (`scheduler.rentrees` dans config.yaml) ;
  - sous 12 h d'une rentrée, un one-shot relance le module toutes les
    10 min. Il est réarmé au boot depuis l'état BDD, pas par un cron
    `*/10` permanent (économie de quota Space-Track).

Une seule alerte par objet (24/11/2026) : la carte part au premier cycle
où la rentrée est à moins de 6 h. Les paliers T-24 h puis T-1 h ont été
retirés — Space-Track publie des dizaines de TIP de débris par jour et
trois messages par objet noyaient le salon #geocroiseurs (11 alertes le
24/11 pour 6 objets, dont 5 Starlink). Un objet découvert à 30 min de sa
rentrée reçoit quand même sa carte, avec le délai réel restant dans le
texte : pas de silence pour les découvertes tardives.

Le nom et le type de l'objet viennent de `satcat` (cache 24 h) : TIP ne
les fournit pas.

La carte ajoute une **visibilité potentielle** (heure solaire locale,
hauteur du Soleil au point TIP, corridor indicatif autour de la trace) :
un repère, jamais une garantie d'observation.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone

import requests

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.embed_builder import EmbedBuilder
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.utils.time_utils import formater_date_fr_long

from . import gp as gp_client
from . import lifecycle
from . import visibilite

logger = logging.getLogger(__name__)

ETAT_MODULE = "rentrees"
SOURCE = "space-track-tip"
CATEGORIE_DISCORD = "geocroiseurs"

BASE_URL_DEFAUT = "https://www.space-track.org"
FENETRE_TIP_JOURS = 0.042          # INSERT_EPOCH > now-1 h (marge de 2 min)
SATCAT_TTL_S = 24 * 3600            # cache demandé : 24 h
SATCAT_RETRY_S = 3600               # SATCAT en panne : nouvel essai dans 1 h
PRUNE_HEURES = 48                   # on garde un TIP passé 48 h pour l'historique
SEUIL_IMMINENT_H = 12.0
INTERVALLE_IMMINENT_MIN = 10
ZONE_KM = 10.0

# ── P09-C2 : analyse locale, GP et cycle de vie ─────────────────
GP_CACHE_TTL_S = 3600               # une requête GP groupée par heure maximum
GP_HORIZON_H = 12.0                 # objets analysés avant leur rentrée
GP_MAX_OBJETS = 12                  # borne d'une requête groupée
PUBLICATION_HORIZON_H = 6.0         # première fiche : sous 6 h, comme avant
# Ne pas republier en boucle après une réponse perdue : une livraison
# ambiguë peut avoir créé le message. On attend, puis on retente une fois.
RETRY_PUBLICATION_MIN = 15
RETRY_AMBIGUE_MIN = 60
AGE_REPUBLICATION_H = 12.0          # filet de sécurité d'accessibilité
FLUX_MAX_MESSAGES = 30              # traces du salon depuis la fiche
NOTIFS_PAR_OBJET_H = 1.0            # notification ordinaire par heure
NOTIFS_PAR_CYCLE = 2                # plafond du cycle
REVISIONS_MAX = 20                  # historique borné par objet
SUIVI_MAX_JOURS = 7                 # rétention après clôture
WEBHOOK_RETRY_H = 6.0               # webhook inconnu/permissions : pause
HISTORIQUE_SCIENTIFIQUE_MAX = 40    # historique durable compact par événement
CRITIQUE_COOLDOWN_H = 2.0           # anti-oscillation des exceptions critiques
CRITIQUES_MAX = 8                   # signatures critiques mémorisées
# Une rafale de confirmations finales ne doit pas produire une rafale
# Discord : au-delà de 4 critiques dans le MÊME cycle, les suivantes
# restent en attente (aucune perte) et partent au cycle suivant.
CRITIQUES_PAR_CYCLE = 4
GP_ABSENT_RETRY_S = 6 * 3600        # un GP absent n'est pas redemandé avant 6 h
GP_SLOTS_URGENTS = 8                # priorité aux plus imminents dans un lot de 12

#: Statuts finaux que le module ne doit jamais rouvrir ni écraser.
#: C'est une GARDE OPÉRATIONNELLE contre les alertes tardives, pas une
#: vérité scientifique irrévocable : une rectification documentaire
#: ultérieure (SATCAT, opérateur) reste possible. On ne refond pas la
#: machine d'états pour ce cas rare.
STATUTS_TERMINAUX = frozenset({"termine", "annule"})
#: Demi-largeur indicative du couloir de visibilité d'une rentrée lumineuse.
#: Une rentrée vue de loin reste un phénomène brillant, mais la météo,
#: l'extinction et la luminosité du ciel ne sont pas modélisées ici :
#: c'est un repère de bonne visibilité, pas une limite physique.
CORRIDOR_DEMI_LARGEUR_KM = 300.0

#: Palier unique. Volontairement UN SEUL : les trois paliers d'origine
#: (T-24 h, T-6 h, T-1 h) produisaient 3 cartes par objet et saturaient
#: le salon — 11 messages le 24/11 pour 6 objets, tous des débris ou des
#: Starlink. La carte part au premier cycle sous 6 h, une fois par objet.
PALIERS: tuple[tuple[str, float], ...] = (
    ("T-6h", 6.0),
)

COULEURS = {
    "T-6h": 0xFB923C,
}

#: Force du signal affichée dans le bandeau de la carte.
SIGNAUX_PALIER = {
    "T-6h": "📶📶",
}

TYPES_OBJET = {
    "PAYLOAD": "Charge utile (satellite)",
    "ROCKET BODY": "Étage de lanceur",
    "DEBRIS": "Débris spatial",
    "UNKNOWN": "Objet non identifié",
    "TBA": "Type à confirmer",
}


# ════════════════════════════════════════════════════════════════
# Client HTTP Space-Track
# ════════════════════════════════════════════════════════════════

def _base_url() -> str:
    return (getattr(config, "SPACETRACK_BASE_URL", None) or BASE_URL_DEFAUT).rstrip("/")


def _identifiants() -> tuple[str | None, str | None]:
    """Lit les identifiants au moment de l'appel (patchables en test)."""
    return (
        getattr(config, "SPACETRACK_IDENTITY", None),
        getattr(config, "SPACETRACK_PASSWORD", None),
    )


def creer_session(timeout: int = 30) -> requests.Session:
    """Ouvre une session Space-Track authentifiée (cookie de session).

    Space-Track n'utilise pas de clé API : un POST sur `/ajaxauth/login`
    avec `identity`/`password`, puis le cookie de session suffit.
    """
    identity, password = _identifiants()
    if not identity or not password:
        raise RuntimeError(
            "SPACETRACK_IDENTITY / SPACETRACK_PASSWORD absents du .env"
        )

    session = requests.Session()
    try:
        reponse = session.post(
            f"{_base_url()}/ajaxauth/login",
            data={"identity": identity, "password": password},
            timeout=timeout,
        )
        reponse.raise_for_status()
        texte = (reponse.text or "").lower()
        if "failed" in texte or "invalid" in texte:
            raise RuntimeError("Space-Track a refusé les identifiants")
        return session
    except Exception:
        session.close()
        raise


def deconnexion(session: requests.Session, timeout: int = 10) -> None:
    """Ferme proprement la session (best effort, jamais bloquant)."""
    try:
        session.get(f"{_base_url()}/ajaxauth/logout", timeout=timeout)
    except requests.RequestException:
        pass
    finally:
        session.close()


def _get_json(session: requests.Session, url: str, timeout: int = 30):
    reponse = session.get(url, timeout=timeout)
    reponse.raise_for_status()
    donnees = reponse.json()
    if isinstance(donnees, dict):
        if donnees.get("error"):
            raise RuntimeError(f"Space-Track : {donnees['error']}")
        return [donnees]
    return donnees or []


def fetch_tips(session: requests.Session, bootstrap: bool = False) -> list[dict]:
    """Récupère les TIP.

    `bootstrap=True` liste toutes les rentrées encore à venir (premier
    passage ou état vide). Ensuite, seuls les TIP insérés depuis moins
    d'une heure sont demandés : l'état BDD conserve les autres et évite
    de retélécharger tout le catalogue à chaque cycle.
    """
    if bootstrap:
        requete = "DECAY_EPOCH/>now/orderby/DECAY_EPOCH/format/json"
    else:
        requete = (
            f"INSERT_EPOCH/>now-{FENETRE_TIP_JOURS}/"
            "orderby/DECAY_EPOCH/format/json"
        )
    return _get_json(
        session,
        f"{_base_url()}/basicspacedata/query/class/tip/{requete}",
    )


def fetch_satcat(session: requests.Session, norads: list[str]) -> dict[str, dict]:
    """Nom et type des objets demandés (une seule requête SATCAT)."""
    ids = ",".join(sorted({str(n) for n in norads if str(n).strip()}))
    if not ids:
        return {}
    fiches = _get_json(
        session,
        f"{_base_url()}/basicspacedata/query/class/satcat/"
        f"NORAD_CAT_ID/{ids}/format/json",
    )
    resultat: dict[str, dict] = {}
    for fiche in fiches:
        norad = str(fiche.get("NORAD_CAT_ID") or "").strip()
        if not norad:
            continue
        resultat[norad] = {
            "nom": (fiche.get("OBJECT_NAME") or f"NORAD {norad}").strip(),
            "type": (fiche.get("OBJECT_TYPE") or "").strip(),
            "decay_date": fiche.get("DECAY_DATE"),
        }
    return resultat


# ════════════════════════════════════════════════════════════════
# Normalisation
# ════════════════════════════════════════════════════════════════

def _parse_datetime(valeur) -> datetime | None:
    if valeur in (None, ""):
        return None
    if isinstance(valeur, datetime):
        dt = valeur
    else:
        texte = str(valeur).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(texte)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _float_ou_none(valeur) -> float | None:
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return None


def normaliser_tip(brut: dict) -> dict | None:
    """Normalise une ligne TIP, ou None si NORAD/date de rentrée manque."""
    norad = str(brut.get("NORAD_CAT_ID") or "").strip()
    decay = _parse_datetime(brut.get("DECAY_EPOCH"))
    if not norad or decay is None:
        return None

    tip_id = str(brut.get("ID") or brut.get("OBJECT_NUMBER") or "").strip()
    return {
        "norad": norad,
        "tip_id": tip_id,
        "msg_epoch": _parse_datetime(brut.get("MSG_EPOCH")),
        "insert_epoch": _parse_datetime(brut.get("INSERT_EPOCH")),
        "decay_epoch": decay,
        "window": brut.get("WINDOW"),
        "direction": brut.get("DIRECTION"),
        "lat": _float_ou_none(brut.get("LAT")),
        "lon": _float_ou_none(brut.get("LON")),
        "incl": _float_ou_none(brut.get("INCL")),
        # NEXT_REPORT est un nombre d'heures avant le prochain message
        # (documentation TIP), pas un instant ISO.
        "next_report_h": _float_ou_none(brut.get("NEXT_REPORT")),
        "high_interest": str(brut.get("HIGH_INTEREST") or "").upper() in {
            "Y", "YES", "TRUE", "1",
        },
    }


def nom_objet(tip: dict, satcat: dict) -> str:
    fiche = satcat.get(str(tip["norad"])) or {}
    return fiche.get("nom") or f"NORAD {tip['norad']}"


def type_objet(tip: dict, satcat: dict) -> str:
    fiche = satcat.get(str(tip["norad"])) or {}
    code = str(fiche.get("type") or "").strip().upper()
    if not code:
        return "Type non renseigné (SATCAT indisponible)"
    return TYPES_OBJET.get(code, code)


def _format_direction(valeur) -> str:
    texte = str(valeur or "").strip()
    if not texte:
        return "non précisée"
    return {
        "ascending": "ascendante",
        "descending": "descendante",
        "asc": "ascendante",
        "desc": "descendante",
    }.get(texte.lower(), texte)


def _format_fenetre(valeur) -> str:
    if valeur in (None, ""):
        return "non précisée"
    try:
        return f"± {int(float(valeur))} min"
    except (TypeError, ValueError):
        return str(valeur)


def _minutes_fenetre(tip: dict) -> float | None:
    """Incertitude temporelle WINDOW, en minutes, ou None si illisible."""
    valeur = _float_ou_none(tip.get("window"))
    if valeur is None or valeur < 0:
        return None
    return valeur


def _date_decroissance_satcat(tip: dict, satcat: dict) -> datetime | None:
    """DECAY_DATE SATCAT : date de rentrée documentée, pas une prévision TIP."""
    fiche = satcat.get(str(tip.get("norad"))) or {}
    return _parse_datetime(fiche.get("decay_date"))


def qualifier_rentree(
    tip: dict, satcat: dict, maintenant: datetime,
) -> tuple[str, str]:
    """Qualifie une rentrée sans transformer une prévision en confirmation.

    Une date TIP dépassée ne prouve pas une rentrée effective. Seule une
    `DECAY_DATE` SATCAT documentée (date de rentrée au catalogue) permet
    de qualifier la rentrée de renseignée au catalogue ; les messages TIP
    restent des prévisions, même lorsqu'ils sont récents ou « finaux ».
    Le code interne `confirmee` est conservé pour compatibilité, mais le
    texte affiché ne prétend pas à une confirmation physique irrévocable.
    """
    decay_satcat = _date_decroissance_satcat(tip, satcat)
    if decay_satcat is not None and decay_satcat <= maintenant:
        return (
            "confirmee",
            "Rentrée renseignée dans le catalogue SATCAT (Space-Track), "
            "sous réserve de rectification ultérieure. Cette inscription "
            "documentaire n'est pas une observation physique indépendante.",
        )

    decay = _parse_datetime(tip.get("decay_epoch"))
    if decay is None:
        return (
            "donnees_insuffisantes",
            "Données insuffisantes : heure de rentrée prévue absente.",
        )
    fenetre = _minutes_fenetre(tip)
    if fenetre is None:
        return (
            "donnees_insuffisantes",
            "Données insuffisantes : incertitude temporelle WINDOW absente "
            "ou invalide.",
        )
    debut = decay - timedelta(minutes=fenetre)
    fin = decay + timedelta(minutes=fenetre)
    if maintenant < debut:
        return (
            "prevue",
            "Prévision TIP : la fenêtre d'incertitude n'est pas encore "
            "commencée. Rentrée non confirmée.",
        )
    if maintenant <= fin:
        return (
            "fenetre_en_cours",
            "Fenêtre prévisionnelle en cours. Rentrée non confirmée par un "
            "message TIP.",
        )
    return (
        "fenetre_depassee",
        "Fenêtre prévisionnelle dépassée. Aucune confirmation documentée : "
        "une date dépassée ne prouve pas une rentrée effective.",
    )
def _format_zone(lat: float | None, lon: float | None) -> str:
    if lat is None or lon is None:
        return (
            "Non communiquée par Space-Track — la prévision reste un passage "
            "à 10 km d'altitude, pas un point d'impact."
        )
    lat_dir = "N" if lat >= 0 else "S"
    lon_dir = "E" if lon >= 0 else "O"
    return (
        f"{abs(lat):.2f}°{lat_dir}, {abs(lon):.2f}°{lon_dir} — point de passage "
        f"à 10 km d'altitude. Zone indicative d'environ {ZONE_KM:g} km de rayon, "
        "sans ellipse d'incertitude : ce n'est PAS le point d'impact."
    )


def _heure_solaire_locale(longitude: float | None, quand: datetime | None) -> str | None:
    """Heure solaire locale (UTC + longitude/15), pas le fuseau civil.

    Un TIP peut tomber n'importe où sur Terre ; sans base de fuseaux
    embarquée, l'heure solaire est le seul repère local reproductible.
    """
    if longitude is None or quand is None:
        return None
    try:
        lon = float(longitude)
    except (TypeError, ValueError):
        return None
    quand = _parse_datetime(quand)
    if quand is None:
        return None
    lon = ((lon + 180.0) % 360.0) - 180.0
    minutes = int(round(
        quand.hour * 60 + quand.minute + quand.second / 60.0 + lon * 4.0
    )) % 1440
    return f"{minutes // 60:02d}h{minutes % 60:02d}"


def _azimut_trace(tip: dict) -> float | None:
    """Cap moyen de la trace au point TIP, en degrés depuis le nord.

    Approximation de grand cercle à partir de la latitude, de
    l'inclinaison et du sens de passage. La rotation terrestre et les
    irrégularités de la trajectoire ne sont pas modélisées.
    """
    lat = _float_ou_none(tip.get("lat"))
    incl = _float_ou_none(tip.get("incl"))
    direction = str(tip.get("direction") or "").strip().lower()
    if lat is None or incl is None:
        return None
    if not 0.0 <= incl <= 180.0 or abs(lat) >= 89.9:
        return None
    if direction in {"descending", "desc", "d"}:
        descendant = True
    elif direction in {"ascending", "asc", "a"}:
        descendant = False
    else:
        return None

    cos_lat = math.cos(math.radians(lat))
    if abs(cos_lat) < 1e-9:
        return None
    ratio = math.cos(math.radians(incl)) / cos_lat
    if ratio < -1.0 - 1e-9 or ratio > 1.0 + 1e-9:
        return None
    angle = math.degrees(math.asin(max(-1.0, min(1.0, ratio))))
    if descendant:
        angle = 180.0 - angle
    return angle % 360.0


CARDINAUX = ("N", "NE", "E", "SE", "S", "SO", "O", "NO")


def _cardinal(azimut: float) -> str:
    return CARDINAUX[int(((azimut % 360.0) + 22.5) // 45.0) % 8]


def _hauteur_soleil(
    latitude: float | None,
    longitude: float | None,
    quand: datetime | None,
) -> float | None:
    """Hauteur géométrique du Soleil au point TIP, en degrés.

    Calcul local Skyfield/DE421, sans appel réseau. Toute indisponibilité
    (éphémérides absentes, import cassé…) laisse la carte partir sans ce
    chiffre plutôt que de bloquer l'alerte.
    """
    if latitude is None or longitude is None or quand is None:
        return None
    quand = _parse_datetime(quand)
    if quand is None:
        return None
    try:
        from skyfield.api import wgs84

        from sentinelle.core.skyfield_engine import _get_ephemerides, _get_ts

        eph = _get_ephemerides()
        ts = _get_ts()
        lon = ((float(longitude) + 180.0) % 360.0) - 180.0
        observateur = eph["earth"] + wgs84.latlon(float(latitude), lon)
        altitude, _azimut, _distance = (
            observateur.at(ts.from_datetime(quand))
            .observe(eph["sun"])
            .apparent()
            .altaz()
        )
        return float(altitude.degrees)
    except Exception as exc:  # jamais bloquant pour une alerte
        logger.debug("Hauteur du Soleil non calculée : %s", exc)
        return None


def _etat_ciel(hauteur: float | None) -> str:
    if hauteur is None:
        return "hauteur non calculée"
    if hauteur <= -18.0:
        return "nuit noire"
    if hauteur <= -12.0:
        return "nuit"
    if hauteur <= 0.0:
        return "crépuscule"
    if hauteur <= 6.0:
        return "Soleil rasant"
    return "jour"


def _format_visibilite(tip: dict) -> str:
    """Champ « visibilité potentielle » : heure locale, Soleil, corridor.

    Tout est indicatif. La position TIP elle-même est une prévision et le
    corridor ne tient compte ni de la météo ni de la luminosité exacte.
    """
    lat = _float_ou_none(tip.get("lat"))
    lon = _float_ou_none(tip.get("lon"))
    quand = _parse_datetime(tip.get("decay_epoch"))
    lignes: list[str] = []

    if lat is None or lon is None or quand is None:
        lignes.append("Non estimée : coordonnées ou heure TIP absentes.")
    else:
        heure = _heure_solaire_locale(lon, quand)
        lignes.append(
            f"Heure locale (solaire) : **{heure}**"
            if heure else "Heure locale (solaire) : non calculée"
        )
        hauteur = _hauteur_soleil(lat, lon, quand)
        if hauteur is None:
            lignes.append("Soleil au point : hauteur non calculée")
        else:
            lignes.append(
                f"Hauteur du Soleil : **{hauteur:.0f}°** ({_etat_ciel(hauteur)})"
            )

        azimut = _azimut_trace(tip)
        if azimut is None:
            lignes.append(
                "Corridor : non estimé (inclinaison ou direction absente)."
            )
        else:
            lignes.append(
                f"Corridor : **~{2 * CORRIDOR_DEMI_LARGEUR_KM:g} km de large** "
                f"(±{CORRIDOR_DEMI_LARGEUR_KM:g} km) autour de la trace "
                f"nominale orientée **{_cardinal(azimut)}**."
            )

    lignes.append(
        "⚠️ Visibilité potentielle, **non garantie** : heure exacte, météo "
        "et luminosité ne sont pas modélisées."
    )
    return "\n".join(lignes)


def _delai_fr(secondes: float) -> str:
    minutes = max(1, int(round(secondes / 60)))
    jours, reste = divmod(minutes, 1440)
    heures, minutes = divmod(reste, 60)
    if jours:
        return f"{jours} j {heures} h"
    if heures:
        return f"{heures} h {minutes:02d} min"
    return f"{minutes} min"


# ════════════════════════════════════════════════════════════════
# Paliers et état
# ════════════════════════════════════════════════════════════════

def _paliers_a_envoyer(
    tip: dict,
    sent: dict,
    maintenant: datetime,
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Paliers à envoyer et paliers à marquer comme dépassés.

    Si aucun palier n'a encore été envoyé pour cet objet, on n'envoie
    QUE le plus urgent déjà applicable et on marque les paliers plus
    larges comme dépassés. Découverte à 5 h : T-6 h seulement, jamais
    un T-24 h rétroactif. Découverte à 30 min : T-1 h seulement.
    """
    secondes = (tip["decay_epoch"] - maintenant).total_seconds()
    if secondes <= 0:
        return [], []

    dus = [p for p in PALIERS if secondes <= p[1] * 3600]
    if not dus:
        return [], []
    if not sent:
        return [dus[-1]], dus[:-1]
    return [p for p in dus if p[0] not in sent], []


def _charger_etat() -> dict:
    brut = db.charger_state(ETAT_MODULE) or {}
    etat = brut.get("donnees_etat") or {}
    if not isinstance(etat, dict):
        etat = {}
    for cle in ("tips", "sent", "satcat", "events", "suivi", "gp"):
        if not isinstance(etat.get(cle), dict):
            etat[cle] = {}
    # Les dates sont stockées en ISO dans SQLite ; le cycle travaille avec
    # des datetimes aware. Sans cette réhydratation, le premier cycle après
    # un redémarrage planterait sur `decay_epoch - maintenant`.
    for tip in etat["tips"].values():
        if not isinstance(tip, dict):
            continue
        for cle in ("msg_epoch", "insert_epoch", "decay_epoch", "next_report"):
            tip[cle] = _parse_datetime(tip.get(cle))
    return etat


def _serialiser_etat(valeur):
    """Convertit récursivement les datetimes en ISO pour `json.dumps`."""
    if isinstance(valeur, datetime):
        return valeur.isoformat()
    if isinstance(valeur, dict):
        return {cle: _serialiser_etat(v) for cle, v in valeur.items()}
    if isinstance(valeur, (list, tuple)):
        return [_serialiser_etat(v) for v in valeur]
    return valeur


def _graver_etat(etat: dict) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat=_serialiser_etat(etat),
    )


def _noter_echec(signature: str) -> None:
    try:
        from sentinelle.core import superviseur

        superviseur.noter_execution(ETAT_MODULE, "echec", signature=signature)
    except Exception:  # la supervision ne doit pas casser le module
        logger.debug("Note d'échec rentrees impossible", exc_info=True)


def _signature_panne(exc: Exception) -> str:
    if isinstance(exc, requests.HTTPError):
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return f"Space-Track HTTP {code}" if code else "Space-Track HTTP"
    if isinstance(exc, requests.Timeout):
        return "Space-Track timeout"
    if isinstance(exc, requests.ConnectionError):
        return "Space-Track réseau"
    message = str(exc).lower()
    if isinstance(exc, RuntimeError) and (
        "identifiants" in message
        or "spacetrack_identity" in message
        or "spacetrack_password" in message
    ):
        return "Space-Track identifiants"
    return f"Space-Track {type(exc).__name__}"


# ════════════════════════════════════════════════════════════════
# SATCAT (nom + type, cache 24 h)
# ════════════════════════════════════════════════════════════════

def _completer_satcat(
    session: requests.Session,
    etat: dict,
    tips: dict[str, dict],
    maintenant: datetime,
) -> None:
    cache = etat["satcat"]
    retry_after = _parse_datetime(etat.get("satcat_retry_after"))
    if retry_after and retry_after > maintenant:
        return

    manquants = []
    for norad in tips:
        fiche = cache.get(norad)
        vu = _parse_datetime((fiche or {}).get("fetched_at"))
        if not fiche or not vu or (maintenant - vu).total_seconds() >= SATCAT_TTL_S:
            manquants.append(norad)
    if not manquants:
        return

    try:
        fiches = fetch_satcat(session, manquants)
    except requests.RequestException as exc:
        etat["satcat_retry_after"] = (
            maintenant + timedelta(seconds=SATCAT_RETRY_S)
        ).isoformat()
        _graver_etat(etat)
        logger.warning("SATCAT indisponible (types en repli) : %s", exc)
        return
    except Exception as exc:
        etat["satcat_retry_after"] = (
            maintenant + timedelta(seconds=SATCAT_RETRY_S)
        ).isoformat()
        _graver_etat(etat)
        logger.warning("SATCAT illisible (types en repli) : %s", exc)
        return

    etat.pop("satcat_retry_after", None)
    horodatage = maintenant.isoformat()
    for norad in manquants:
        fiche = fiches.get(norad)
        if fiche:
            cache[norad] = {**fiche, "fetched_at": horodatage}
        else:
            # Un objet absent de SATCAT ne doit pas être redemandé à chaque
            # cycle : on mémorise le vide 24 h, le type restera explicite.
            cache[norad] = {
                "nom": f"NORAD {norad}",
                "type": "",
                "fetched_at": horodatage,
            }
    # Persistance immédiate : un redémarrage ne doit pas redemander le
    # SATCAT avant l'échéance de 24 h.
    _graver_etat(etat)


# ════════════════════════════════════════════════════════════════
# P09-C2 — configuration, sites, GP et filtrage
# ════════════════════════════════════════════════════════════════

def config_rentrees() -> dict:
    return getattr(config, "RENTREES_ALERTES", {}) or {}


def seuils_actuels() -> visibilite.Seuils:
    return visibilite.seuils_depuis_config((config_rentrees().get("seuils") or {}))


def _sites_config() -> dict[str, dict]:
    resultat: dict[str, dict] = {}
    for cle, fiche in (getattr(config, "LIEUX", {}) or {}).items():
        if not isinstance(fiche, dict):
            continue
        try:
            resultat[str(cle)] = {
                "nom": str(fiche.get("nom") or cle),
                "latitude": float(fiche["latitude"]),
                "longitude": float(fiche["longitude"]),
            }
        except (KeyError, TypeError, ValueError):
            continue
    return resultat


def limites_cycle() -> dict:
    """Limites de communication configurables (défauts P09-C2)."""
    brut = config_rentrees().get("cycle_de_vie") or {}

    def _f(cle: str, defaut: float) -> float:
        try:
            return float(brut.get(cle, defaut))
        except (TypeError, ValueError):
            return defaut

    return {
        "age_republication_h": _f("age_republication_h", AGE_REPUBLICATION_H),
        "flux_max_messages": int(_f("flux_max_messages", FLUX_MAX_MESSAGES)),
        "notifs_objet_h": _f("notifications_par_objet_h", NOTIFS_PAR_OBJET_H),
        "notifs_cycle": int(_f("notifications_par_cycle", NOTIFS_PAR_CYCLE)),
    }


def _objets_remarquables() -> set[str]:
    brut = (config_rentrees().get("publication") or {}).get(
        "objets_remarquables", []
    )
    if isinstance(brut, str):
        brut = [brut]
    return {str(v).strip() for v in (brut or []) if str(v).strip()}


def _delai_heures(tip: dict, maintenant: datetime) -> float | None:
    decay = _parse_datetime(tip.get("decay_epoch"))
    if decay is None:
        return None
    return (decay - maintenant).total_seconds() / 3600.0


def _gp_pour(etat: dict, norad: str) -> dict | None:
    fiche = (etat.get("gp") or {}).get(str(norad))
    if not isinstance(fiche, dict) or fiche.get("absent"):
        return None
    return fiche


def _completer_gp(
    session: requests.Session,
    etat: dict,
    maintenant: datetime,
    dry_run: bool = False,
) -> None:
    """Une requête GP groupée par heure, cache persistant, jamais en dry-run.

    Le one-shot de 10 min réutilise ce cache : même s'il arrive après une
    heure, la garde `gp_next_allowed` l'empêche de consommer un second slot
    GP. Le GP est optionnel : son échec ne bloque jamais le TIP.
    """
    prochain = _parse_datetime(etat.get("gp_next_allowed"))
    if prochain is not None and prochain > maintenant:
        return

    epoque_vide = datetime(1970, 1, 1, tzinfo=timezone.utc)
    candidats: list[dict] = []
    for norad, tip in etat.get("tips", {}).items():
        delai = _delai_heures(tip, maintenant)
        if delai is None or not (0 < delai <= GP_HORIZON_H):
            continue
        fiche = etat["gp"].get(str(norad)) or {}
        vu = _parse_datetime(fiche.get("fetched_at"))
        # Un objet sans GP n'est pas un objet à interroger à chaque cycle :
        # après une absence, on laisse passer 6 h avant de le redemander.
        # Sinon les absents affameraient les objets réellement analysables.
        if (
            fiche.get("absent")
            and vu is not None
            and (maintenant - vu).total_seconds() < GP_ABSENT_RETRY_S
        ):
            continue
        candidats.append({
            "delai": delai,
            "norad": str(norad),
            "vu": vu or epoque_vide,
        })
    if not candidats:
        return

    # Priorité absolue aux objets les plus imminents (8 places), puis
    # rotation par ancienneté de couverture (4 places) : au-delà de 12
    # objets, les moins proches ne sont pas affamés et les GP anciens
    # reviennent. Un objet absent récent est déjà écarté ci-dessus.
    candidats.sort(key=lambda c: (c["delai"], c["norad"]))
    selection = candidats[:min(GP_SLOTS_URGENTS, GP_MAX_OBJETS)]
    choisis = {c["norad"] for c in selection}
    restants = [c for c in candidats if c["norad"] not in choisis]
    restants.sort(key=lambda c: (c["vu"], c["delai"], c["norad"]))
    for candidat in restants:
        if len(selection) >= GP_MAX_OBJETS:
            break
        selection.append(candidat)
    norads = [c["norad"] for c in selection]

    if dry_run:
        logger.info(
            "[DRY-RUN] GP non interrogé pour %d objet(s) — cache seul",
            len(norads),
        )
        return

    # Écrit AVANT la requête : une coupure pendant l'appel ne doit pas
    # autoriser un second slot GP immédiat au redémarrage. C'est un verrou
    # de cadence, pas une confirmation de succès.
    etat["gp_next_allowed"] = (
        maintenant + timedelta(seconds=GP_CACHE_TTL_S)
    ).isoformat()
    _graver_etat(etat)

    try:
        fiches = gp_client.fetch_gp(session, norads, _base_url())
    except Exception as exc:
        etat["gp_derniere_erreur"] = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning(
            "GP Space-Track indisponible (analyse géographique seule) : %s",
            exc,
        )
        _graver_etat(etat)
        return

    horodatage = maintenant.isoformat()
    for norad in norads:
        fiche = fiches.get(norad)
        if fiche:
            etat["gp"][norad] = {
                **fiche,
                "fetched_at": horodatage,
                "absent": False,
            }
        else:
            etat["gp"][norad] = {
                "norad": norad,
                "absent": True,
                "fetched_at": horodatage,
            }
    etat.pop("gp_derniere_erreur", None)
    # Persistance immédiate : un redémarrage ne doit pas rejouer la requête
    # GP (quota 1/h) avant l'échéance.
    _graver_etat(etat)


def _analyser_objet(
    tip: dict,
    satcat: dict,
    etat: dict,
    maintenant: datetime,
    seuils: visibilite.Seuils,
) -> dict:
    analyse = visibilite.analyser_rentree(
        tip,
        gp=_gp_pour(etat, str(tip.get("norad"))),
        sites=_sites_config(),
        maintenant=maintenant,
        seuils=seuils,
    )
    analyse["qualification"], analyse["qualification_txt"] = qualifier_rentree(
        tip, satcat, maintenant
    )
    # Version et seuils réellement utilisés : une analyse historique doit
    # rester interprétable après un ajustement de configuration.
    analyse["modele_version"] = "p09c2-1"
    analyse["seuils"] = {
        "corridor_km": seuils.corridor_km,
        "elevation_min_deg": seuils.elevation_min_deg,
        "hauteur_soleil_max_deg": seuils.hauteur_soleil_max_deg,
        "altitude_min_km": seuils.altitude_min_km,
        "age_gp_max_h": seuils.age_gp_max_h,
        "pas_s": seuils.pas_s,
        "fenetre_max_min": seuils.fenetre_max_min,
    }
    analyse["motifs_publication"] = _motifs_publication(tip, analyse)
    return analyse


def _motifs_publication(tip: dict, analyse: dict) -> list[str]:
    """Motifs objectifs autorisant une PREMIÈRE publication.

    Aucun objet n'est publié « parce que sa fenêtre est courte » : ce n'est
    pas un critère scientifique. Les objets ordinaires restent en base.
    """
    motifs: list[str] = []
    if tip.get("high_interest"):
        motifs.append("HIGH_INTEREST Space-Track")
    sites = analyse.get("motifs_geographiques") or []
    if sites:
        motifs.append("proximité TIP avec " + ", ".join(sites))
    if analyse.get("passage_local_pertinent"):
        passages = analyse.get("passages") or []
        noms = sorted({p.get("site_nom") or p.get("site") for p in passages})
        motifs.append("passage orbital local au-dessus de " + ", ".join(noms))
    if str(tip.get("norad")) in _objets_remarquables():
        motifs.append("objet remarquable configuré")
    return motifs


def _messages_apres(fiche_message: dict | None) -> int:
    """Traces du même salon depuis la fiche, sans lire l'historique Discord."""
    if not isinstance(fiche_message, dict):
        return 0
    cree = fiche_message.get("created_at")
    if not cree:
        return 0
    try:
        return int(db.compter_messages_apres(CATEGORIE_DISCORD, str(cree)))
    except Exception:
        return 0


def _lien_fiche(message: dict | None) -> str | None:
    if not isinstance(message, dict):
        return None
    url = message.get("url") or message.get("jump_url")
    if url:
        return str(url)
    guild = message.get("guild_id")
    channel = message.get("channel_id")
    message_id = message.get("message_id") or message.get("id")
    if guild and channel and message_id:
        return f"https://discord.com/channels/{guild}/{channel}/{message_id}"
    return None


CONTENU_FICHE = (
    "decay_epoch", "window_min", "lat", "lon", "high_interest",
    "qualification", "statut_local", "gp_statut", "passage_local",
    "visibilite_optique", "fenetre_tronquee", "site", "elevation_max_deg",
    "azimut_deg", "heure_passage", "intervalles_optiques", "nb_passages",
)


def _meme_fiche(a: dict | None, b: dict | None) -> bool:
    if not a or not b:
        return False
    return all(a.get(cle) == b.get(cle) for cle in CONTENU_FICHE)


def _messages_cycle(etat: dict, maintenant: datetime) -> int:
    """Compte les notifications du cycle courant (état volatil, non gravé)."""
    cle = maintenant.strftime("%Y-%m-%dT%H:%M")
    if etat.get("_cycle_notifications") != cle:
        etat["_cycle_notifications"] = cle
        etat["_cycle_notifications_n"] = 0
        etat["_cycle_critiques_n"] = 0
    return int(etat.get("_cycle_notifications_n") or 0)


def _critiques_cycle(etat: dict, maintenant: datetime) -> int:
    _messages_cycle(etat, maintenant)  # initialise aussi le compteur critique
    return int(etat.get("_cycle_critiques_n") or 0)


def _notifier_cycle(etat: dict, *, critique: bool = False) -> None:
    etat["_cycle_notifications_n"] = int(
        etat.get("_cycle_notifications_n") or 0
    ) + 1
    if critique:
        etat["_cycle_critiques_n"] = int(
            etat.get("_cycle_critiques_n") or 0
        ) + 1


# ════════════════════════════════════════════════════════════════
# Fusion de l'état
# ════════════════════════════════════════════════════════════════

def _reference_tip(tip: dict) -> datetime:
    """Horodatage de la prévision : le dernier message TIP fait foi."""
    return (
        tip.get("msg_epoch")
        or tip.get("insert_epoch")
        or datetime.min.replace(tzinfo=timezone.utc)
    )


def _fusionner_tips(etat: dict, bruts: list[dict], maintenant: datetime) -> None:
    """Garde UN TIP par NORAD : le plus récemment publié.

    Space-Track renvoie plusieurs prévisions pour un même objet (ex. 44927 :
    04:33 puis 02:11). Trier par DECAY_EPOCH ne dit pas laquelle est la
    plus récente : c'est `MSG_EPOCH` (à défaut `INSERT_EPOCH`) qui fait foi.
    Une ligne plus ancienne déjà présente en BDD ne remplace donc jamais
    une prévision plus récente.
    """
    tips = etat["tips"]
    for brut in bruts:
        tip = normaliser_tip(brut)
        if not tip:
            continue
        norad = tip["norad"]
        ancien = tips.get(norad) or {}
        if ancien and _reference_tip(tip) < _reference_tip(ancien):
            continue
        tip["premier_vu"] = ancien.get("premier_vu") or maintenant.isoformat()
        tips[norad] = tip


def _fermer_tips_passes(etat: dict, maintenant: datetime) -> None:
    """Retire les TIP périmés et clôt leur événement (historique).

    `passe` signifie ici « fenêtre prévisionnelle dépassée, sans
    confirmation documentée ». Un statut terminal (`termine`, `annule`) ne
    doit jamais être écrasé par cette clôture automatique.
    """
    limite = maintenant - timedelta(hours=PRUNE_HEURES)
    for norad, tip in list(etat["tips"].items()):
        decay = _parse_datetime(tip.get("decay_epoch"))
        if not decay or decay >= limite:
            continue
        event_id = (etat.get("events") or {}).get(norad)
        if event_id:
            try:
                evenement = db.get_event(int(event_id))
            except Exception:
                evenement = None
            if evenement and evenement.get("statut") in STATUTS_TERMINAUX:
                logger.info(
                    "Rentrée %s : statut terminal %s conservé",
                    norad, evenement.get("statut"),
                )
            else:
                description = (evenement or {}).get("description") or ""
                if description and "confirmation" not in description.lower():
                    description = (
                        f"{description} — Fenêtre prévisionnelle dépassée ; "
                        "rentrée non confirmée par la source."
                    )
                try:
                    champs = {"statut": "passe"}
                    if description:
                        champs["description"] = description
                    db.maj_event(int(event_id), **champs)
                except Exception:
                    logger.debug("Clôture event rentree %s impossible", event_id)
                # Même après la purge opérationnelle, l'événement doit
                # conserver la qualification finale dans son historique
                # scientifique durable (aucune migration de schéma).
                fiche = (etat.get("suivi") or {}).get(norad)
                snapshot = (fiche or {}).get("derniere_fiche") or {}
                if fiche is not None and snapshot:
                    fiche["event_id"] = int(event_id)
                    final = {
                        **snapshot,
                        "qualification": "fenetre_depassee",
                        "qualification_txt": (
                            "Fenêtre TIP dépassée : aucune confirmation "
                            "documentée."
                        ),
                    }
                    _maj_suivi_event(
                        fiche, tip, {"modele_version": "p09c2-1"}, final,
                        [], maintenant,
                    )
        etat["tips"].pop(norad, None)
        etat["sent"].pop(norad, None)
        etat.get("events", {}).pop(norad, None)


# ════════════════════════════════════════════════════════════════
# Événement, embed et envoi
# ════════════════════════════════════════════════════════════════

def _assurer_event(tip: dict, satcat: dict, etat: dict) -> int | None:
    norad = str(tip["norad"])
    nom = nom_objet(tip, satcat)[:80]
    titre = f"Rentrée atmosphérique — {nom}"[:250]
    description = (
        f"NORAD {norad} · type : {type_objet(tip, satcat)} · "
        f"rentrée prévue le {tip['decay_epoch'].isoformat()}"
    )
    external_id = f"tip|{norad}"
    events = etat.setdefault("events", {})
    event_id = events.get(norad)
    # `events.donnees_brutes` est un champ JSON : les datetimes du TIP
    # doivent être convertis AVANT l'appel à creer_event/maj_event.
    donnees = _serialiser_etat({**tip, "satcat": satcat.get(norad)})

    if event_id:
        try:
            actuel = db.get_event(int(event_id))
        except Exception:
            actuel = None
        if actuel and actuel.get("statut") in STATUTS_TERMINAUX:
            # Une alerte tardive ne doit pas rouvrir un événement déjà clos.
            logger.info(
                "Rentrée %s : événement %s au statut terminal %s, pas de réouverture",
                norad, event_id, actuel.get("statut"),
            )
            return None
        try:
            db.maj_event(
                int(event_id),
                titre=titre,
                description=description,
                date_evenement=tip["decay_epoch"].isoformat(),
                statut="a_venir",
                # Ne jamais écraser l'historique scientifique déjà écrit
                # dans l'événement : on fusionne le nouvel instantané TIP
                # avec les clés existantes (dont historique_scientifique).
                donnees_brutes={
                    **((actuel or {}).get("donnees_brutes") or {}),
                    **donnees,
                },
            )
            _graver_etat(etat)
            return int(event_id)
        except Exception:
            logger.debug("Mise à jour event rentree %s impossible", event_id)

    existant = db.get_event_par_source(SOURCE, external_id)
    if existant:
        events[norad] = existant["id"]
        if existant.get("statut") in STATUTS_TERMINAUX:
            logger.info(
                "Rentrée %s : événement existant %s terminal, pas de réouverture",
                norad, existant["id"],
            )
            return None
        _graver_etat(etat)
        return int(existant["id"])

    event_id = db.creer_event(
        categorie=CATEGORIE_DISCORD,
        titre=titre,
        sous_categorie="rentree_atmospherique",
        description=description,
        date_evenement=tip["decay_epoch"].isoformat(),
        statut="a_venir",
        donnees_brutes=donnees,
        source=SOURCE,
        external_id=external_id,
    )
    events[norad] = int(event_id)
    # Le mapping NORAD → event est critique avant l'envoi Discord : s'il
    # manquait au redémarrage, une seconde publication pourrait être créée.
    _graver_etat(etat)
    return int(event_id)


def construire_payload(
    tip: dict,
    satcat: dict,
    palier: str,
    maintenant: datetime,
) -> dict:
    """Carte d'un palier, au gabarit visuel commun des alertes.

    La zone à 10 km est annoncée SANS ellipse. Le titre, l'auteur, les
    bandeaux et l'horodatage viennent d'`EmbedBuilder` : les cartes de
    rentrée restent ainsi cohérentes avec les autres alertes privées.
    """
    nom = nom_objet(tip, satcat)[:80]
    type_libelle = type_objet(tip, satcat)
    secondes = max(0.0, (tip["decay_epoch"] - maintenant).total_seconds())
    ref = ref_evenement(
        CATEGORIE_DISCORD,
        tip["decay_epoch"],
        f"TIP{tip['norad']}",
    )

    alerte = ""
    if tip.get("high_interest"):
        alerte = (
            "⚠️ **Objet à fort intérêt** — Space-Track le place sous "
            "surveillance.\n\n"
        )
    qualification, qualification_txt = qualifier_rentree(tip, satcat, maintenant)
    if qualification == "confirmee":
        entete = (
            f"{alerte}**{nom}** : rentrée renseignée dans le catalogue "
            "SATCAT (Space-Track). Cette inscription documentaire peut "
            "être rectifiée ultérieurement ; elle ne constitue pas une "
            "observation physique indépendante.\n\n"
        )
    elif qualification == "fenetre_depassee":
        entete = (
            f"{alerte}**{nom}** : la fenêtre prévisionnelle est dépassée. "
            "Aucune rentrée effective n'est confirmée par le TIP.\n\n"
        )
    elif qualification == "fenetre_en_cours":
        entete = (
            f"{alerte}**{nom}** : la fenêtre prévisionnelle est en cours. "
            "La rentrée reste une prévision.\n\n"
        )
    elif qualification == "donnees_insuffisantes":
        entete = (
            f"{alerte}**{nom}** : prévision TIP insuffisamment documentée "
            "pour qualifier la fenêtre.\n\n"
        )
    else:
        entete = (
            f"{alerte}**{nom}** : rentrée atmosphérique prévue dans "
            f"**{_delai_fr(secondes)}**.\n\n"
        )
    description = (
        f"{entete}"
        "Le point indiqué est le passage prévu à **10 km d'altitude**, "
        "pas le point d'impact. La zone est indicative, sans ellipse."
    )

    champs = [
        ("🛰️", "Objet", f"**{nom}**\nNORAD {tip['norad']}"),
        ("🏷️", "Type", type_libelle),
        ("🕒", "Rentrée prévue", formater_date_fr_long(tip["decay_epoch"])),
        (
            "⏳",
            "Incertitude temporelle",
            f"{_format_fenetre(tip.get('window'))} (WINDOW Space-Track) · "
            f"trajectoire {_format_direction(tip.get('direction'))}",
        ),
        ("📊", "Qualification", qualification_txt),
        (
            "📍",
            "Zone à 10 km",
            _format_zone(tip.get("lat"), tip.get("lon")),
        ),
        (
            "👁️",
            "Visibilité potentielle",
            _format_visibilite(tip),
        ),
    ]
    if tip.get("incl") is not None:
        champs.append(("📐", "Inclinaison", f"{tip['incl']:.2f}°"))
    if tip.get("next_report_h") is not None:
        heures = float(tip["next_report_h"])
        champs.append((
            "📡",
            "Prochain TIP",
            (
                f"dans {heures:g} h (NEXT_REPORT Space-Track)"
                if heures > 0 else
                "valeur source 0 h (aucun délai annoncé)"
            ),
        ))

    payload = EmbedBuilder(
        category=CATEGORIE_DISCORD,
        subcategory="rentree_atmospherique",
        signal_label="RENTRÉE",
        event_title=f"🛬 {nom} · RENTRÉE {palier}",
        narrative=description,
        fields=champs,
        signal_level=SIGNAUX_PALIER.get(palier, "📶"),
        timestamp_text=f"{formater_date_fr_long(maintenant)} (heure de Paris)",
        ref_id=ref,
        imminent=(palier == "T-1h"),
        attention=1 if palier == "T-6h" else 0,
        couleur=COULEURS.get(palier),
    ).to_dict()
    payload["footer"]["text"] = (
        f"SENTINELLE SPATIALE · Space-Track TIP · Réf. {ref}"
    )
    payload["timestamp"] = maintenant.isoformat()
    return payload


def _envoyer(
    payload: dict,
    event_id: int,
    palier: str,
    *,
    message_meta: dict | None = None,
    diagnostic: dict | None = None,
    identite_rejeu: str | None = None,
) -> str | None:
    message_id = asyncio.run(
        discord_sender.send_embed(
            CATEGORIE_DISCORD,
            payload,
            message_meta=message_meta,
            diagnostic=diagnostic,
            identite_rejeu=identite_rejeu,
        )
    )
    if message_id:
        db.enregistrer_message_discord(
            event_id, palier, message_id, CATEGORIE_DISCORD
        )
    return message_id


def _satcat_objet(satcat: dict, tip: dict) -> dict:
    """Le cache SATCAT est indexé par NORAD ; la fiche attend l'objet."""
    if not isinstance(satcat, dict):
        return {}
    objet = satcat.get(str(tip.get("norad")))
    return objet if isinstance(objet, dict) else satcat


def _message_depuis_meta(meta: dict | None, message_id: str, maintenant: datetime) -> dict:
    meta = meta or {}
    url = meta.get("jump_url")
    if not url and meta.get("guild_id") and meta.get("channel_id"):
        url = (
            f"https://discord.com/channels/{meta['guild_id']}/"
            f"{meta['channel_id']}/{message_id}"
        )
    return {
        "message_id": str(message_id),
        "channel_id": meta.get("channel_id"),
        "guild_id": meta.get("guild_id"),
        "url": url,
        "created_at": maintenant.isoformat(),
        "revision": 1,
        "absent": False,
    }


def _historiser(fiche: dict, tip: dict, snapshot: dict, maintenant: datetime) -> None:
    """Conserve les révisions significatives, sans croissance illimitée."""
    revisions = fiche.setdefault("revisions", [])
    compact = {
        "at": maintenant.isoformat(),
        "tip_id": tip.get("tip_id"),
        "msg_epoch": _serialiser_etat(tip.get("msg_epoch")),
        "decay_epoch": snapshot.get("decay_epoch"),
        "window_min": snapshot.get("window_min"),
        "lat": snapshot.get("lat"),
        "lon": snapshot.get("lon"),
        "statut_local": snapshot.get("statut_local"),
        "gp_statut": snapshot.get("gp_statut"),
        "direction": tip.get("direction"),
        "high_interest": tip.get("high_interest"),
    }
    if revisions and all(
        revisions[-1].get(cle) == compact.get(cle)
        for cle in (
            "tip_id", "msg_epoch", "decay_epoch", "window_min", "lat", "lon",
            "statut_local", "gp_statut", "direction", "high_interest",
        )
    ):
        return
    revisions.append(compact)
    del revisions[:-REVISIONS_MAX]


def _publier_initial(
    tip: dict,
    satcat: dict,
    etat: dict,
    fiche: dict,
    analyse: dict,
    snapshot: dict,
    maintenant: datetime,
    motifs: list[str],
) -> int:
    norad = str(tip["norad"])
    event_id = _assurer_event(tip, satcat, etat)
    if event_id is None:
        return 0
    fiche["event_id"] = int(event_id)
    # Le lien fiche → événement doit survivre à une coupure avant l'envoi.
    _graver_etat(etat)
    revision = int(fiche.get("revision") or 0) + 1
    payload = lifecycle.payload_fiche(
        tip, _satcat_objet(satcat, tip), analyse, snapshot,
        maintenant=maintenant,
        motif=" · ".join(motifs),
        revision=revision,
    )
    meta: dict = {}
    diag: dict = {}
    message_id = _envoyer(
        payload, event_id, "T-6h",
        message_meta=meta, diagnostic=diag,
        identite_rejeu=f"rentrees:{norad}:fiche:{revision}",
    )
    if not message_id:
        ambigu = diag.get("livraison") in {"ambigue", "incertaine"}
        delai = RETRY_AMBIGUE_MIN if ambigu else RETRY_PUBLICATION_MIN
        fiche["publication_en_attente"] = {
            **snapshot,
            "retry_apres": (maintenant + timedelta(minutes=delai)).isoformat(),
            "livraison": diag.get("livraison") or "inconnue",
        }
        logger.warning(
            "Rentrée %s : première fiche non confirmée (%s) — retry après %d min",
            norad, diag.get("livraison") or "inconnue", delai,
        )
        _graver_etat(etat)
        return 0
    fiche["message"] = _message_depuis_meta(meta, message_id, maintenant)
    fiche["revision"] = revision
    fiche["derniere_fiche"] = snapshot
    fiche["derniere_notification"] = {**snapshot, "at": maintenant.isoformat()}
    fiche.pop("publication_en_attente", None)
    fiche.pop("notification_en_attente", None)
    etat.setdefault("sent", {}).setdefault(norad, {})["T-6h"] = {
        "message_id": message_id,
        "at": maintenant.isoformat(),
    }
    # Persistance AVANT l'écriture de l'historique : le message existe et
    # son identifiant est connu ; un redémarrage ne doit pas le republier.
    _graver_etat(etat)
    _maj_suivi_event(fiche, tip, analyse, snapshot, motifs, maintenant)
    logger.info(
        "🛬 RENTRÉE %s (%s) — fiche initiale envoyée (message %s, motifs : %s)",
        nom_objet(tip, satcat), norad, message_id, ", ".join(motifs),
    )
    return 1


def _classer_echec_edition(
    fiche: dict,
    diag: dict,
    maintenant: datetime,
    existe: bool | None = None,
) -> str:
    """Distingue absence réelle, ancien webhook, permissions et transitoire.

    G02-B3 : avec le webhook ACTUEL, un `404/10008` ne prouve plus que le
    message a été supprimé — après une rotation, le message appartient à
    l'ancien webhook et répond exactement pareil. Sans cette distinction,
    la fiche était marquée absente puis **republiée** au prochain diff
    important (doublon). `existe` vient d'une vérification bot :

    - `True`  → ancien propriétaire : fiche conservée, aucune republication ;
    - `False` → absence réelle : comportement historique conservé ;
    - `None`  → vérification impossible : rien n'est détruit, on réessaie.
    """
    statut = diag.get("statut")
    code = diag.get("code")
    if statut == 404 and code == 10008:
        if existe is True:
            message = fiche.setdefault("message", {})
            message["non_editable"] = True
            message["absent"] = False
            fiche["message_ancien_webhook_at"] = maintenant.isoformat()
            return "ancien_webhook"
        if existe is False:
            fiche.setdefault("message", {})["absent"] = True
            fiche["message_absent_at"] = maintenant.isoformat()
            return "message_supprime"
        fiche["verification_edition_at"] = maintenant.isoformat()
        return "verification_impossible"
    if statut == 404 and code == 10015:
        fiche["webhook_invalide_at"] = maintenant.isoformat()
        return "webhook_inconnu"
    if statut in (401, 403):
        fiche["permissions_refusees_at"] = maintenant.isoformat()
        return "permissions"
    if statut == 429:
        fiche["limite_http_at"] = maintenant.isoformat()
        return "limite_429"
    if statut is not None and int(statut) >= 500:
        fiche["erreur_transitoire_at"] = maintenant.isoformat()
        return "transitoire"
    if statut is None:
        fiche["livraison_ambigue_at"] = maintenant.isoformat()
        return "ambigue"
    return "definitive"


def _pause_webhook(fiche: dict, maintenant: datetime) -> bool:
    for cle in ("webhook_invalide_at", "permissions_refusees_at"):
        quand = _parse_datetime(fiche.get(cle))
        if quand and (maintenant - quand) < timedelta(hours=WEBHOOK_RETRY_H):
            return True
    return False


def _publication_differable(fiche: dict, maintenant: datetime) -> bool:
    """Empêche un repost immédiat après une réponse Discord perdue."""
    for cle in ("publication_en_attente", "republication_en_attente"):
        attente = fiche.get(cle)
        if not isinstance(attente, dict):
            continue
        retry = _parse_datetime(attente.get("retry_apres")) or _parse_datetime(attente.get("at"))
        if retry and maintenant < retry:
            return True
    return False


def _editer_fiche(
    tip: dict,
    satcat: dict,
    fiche: dict,
    analyse: dict,
    snapshot: dict,
    maintenant: datetime,
    diff: dict | None,
    closure: bool,
    etat: dict | None = None,
) -> bool:
    message = fiche.get("message") or {}
    message_id = message.get("message_id")
    if not message_id or message.get("absent"):
        return False
    if message.get("non_editable"):
        # Fiche publiée par un webhook remplacé : aucun PATCH possible.
        # La fiche reste en ligne et l'état est conservé ; on n'insiste pas
        # à chaque cycle (aucun appel réseau inutile, aucun repost).
        return False
    revision = int(fiche.get("revision") or 1)
    payload = lifecycle.payload_fiche(
        tip, _satcat_objet(satcat, tip), analyse, snapshot,
        maintenant=maintenant,
        lien=_lien_fiche(message),
        diff=diff if (diff and diff.get("important") and not closure) else None,
        revision=revision,
        closure=closure,
    )
    diag: dict = {}
    ok = asyncio.run(discord_sender.edit_embed(
        CATEGORIE_DISCORD, str(message_id), payload, diagnostic=diag,
    ))
    if ok:
        fiche["derniere_fiche"] = snapshot
        fiche["derniere_edition"] = {"at": maintenant.isoformat(), "revision": revision}
        message["revision"] = revision
        if etat is not None:
            _graver_etat(etat)
        return True
    existe = None
    if diag.get("statut") == 404 and diag.get("code") != 10015:
        # Un 404 ne dit pas si le message existe encore : le bot le vérifie.
        existe = asyncio.run(continuite.message_existe(
            str(message_id), config.get_webhook(CATEGORIE_DISCORD) or "",
        ))
    nature = _classer_echec_edition(fiche, diag, maintenant, existe)
    logger.warning(
        "Rentrée %s : édition de la fiche impossible (%s, HTTP %s, code %s) — aucun repost aveugle",
        tip.get("norad"), nature, diag.get("statut"), diag.get("code"),
    )
    if etat is not None:
        _graver_etat(etat)
    return False


def _pendre_notification(fiche: dict, snapshot: dict, diff: dict, maintenant: datetime) -> None:
    ancien = fiche.get("notification_en_attente") or {}
    raisons = list(dict.fromkeys(
        (ancien.get("diff", {}).get("raisons") or []) + (diff.get("raisons") or [])
    ))
    fiche["notification_en_attente"] = {
        "snapshot": snapshot,
        "diff": {
            "important": True,
            "critique": bool(ancien.get("diff", {}).get("critique") or diff.get("critique")),
            "raisons": raisons,
        },
        "depuis": ancien.get("depuis") or maintenant.isoformat(),
    }


def _cle_critique(diff: dict) -> str | None:
    """Clé anti-oscillation d'une exception critique.

    Une confirmation finale (SATCAT) n'est jamais supprimée : c'est un fait
    irréversible qui doit passer, même après une alerte rapprochée. Les
    autres exceptions (passage local, visibilité, qualification encore
    provisoire, horaire) sont dédupliquées pendant deux heures.
    """
    raisons = [str(r) for r in (diff.get("raisons") or [])]
    texte = " | ".join(raisons)
    if any(
        "Qualification" in r
        and any(final in r for final in ("confirmee", "termine", "annule"))
        for r in raisons
    ):
        return None
    if "Passage local" in texte:
        return "passage_local"
    if "Visibilité optique" in texte:
        return "visibilite_optique"
    if "Qualification" in texte:
        return "qualification"
    if "HIGH_INTEREST" in texte:
        return "high_interest"
    if "Décalage temporel" in texte:
        return "horaire"
    return "critique"


def _critique_recente(fiche: dict, diff: dict, maintenant: datetime) -> bool:
    cle = _cle_critique(diff)
    if cle is None:
        return False
    memoire = fiche.get("critiques_notifiees")
    if not isinstance(memoire, dict):
        return False
    vu = _parse_datetime(memoire.get(cle))
    return bool(vu and (maintenant - vu) < timedelta(hours=CRITIQUE_COOLDOWN_H))


def _noter_critique(fiche: dict, diff: dict, maintenant: datetime) -> None:
    cle = _cle_critique(diff)
    if cle is None:
        return
    memoire = fiche.get("critiques_notifiees")
    memoire = dict(memoire) if isinstance(memoire, dict) else {}
    memoire[cle] = maintenant.isoformat()
    # Borne la mémoire : les clés expirées ne servent plus.
    limite = maintenant - timedelta(hours=CRITIQUE_COOLDOWN_H * 4)
    memoire = {
        k: v for k, v in memoire.items()
        if (_parse_datetime(v) or limite) >= limite
    }
    fiche["critiques_notifiees"] = dict(list(memoire.items())[-CRITIQUES_MAX:])


def _notifier(
    tip: dict,
    satcat: dict,
    fiche: dict,
    snapshot: dict,
    diff: dict,
    maintenant: datetime,
    etat: dict,
) -> bool:
    norad = str(tip.get("norad"))
    if _pause_webhook(fiche, maintenant):
        _pendre_notification(fiche, snapshot, diff, maintenant)
        return False
    if diff.get("critique") and _critique_recente(fiche, diff, maintenant):
        # Oscillation déjà annoncée récemment : on met à jour la fiche sans
        # renvoyer une seconde notification. L'éventuelle attente est
        # CONSERVÉE : elle pourra partir après le délai, avec les autres
        # évolutions différées, au lieu d'être silencieusement perdue.
        _graver_etat(etat)
        logger.info(
            "Rentrée %s : exception critique déjà notifiée récemment — "
            "notification dédupliquée",
            norad,
        )
        return True
    derniere = fiche.get("derniere_notification") or {}
    dernier_at = _parse_datetime(derniere.get("at"))
    limites = limites_cycle()
    if (
        dernier_at is not None
        and not diff.get("critique")
        and (maintenant - dernier_at) < timedelta(hours=limites["notifs_objet_h"])
    ):
        _pendre_notification(fiche, snapshot, diff, maintenant)
        return False
    if (
        _messages_cycle(etat, maintenant) >= limites["notifs_cycle"]
        and not diff.get("critique")
    ):
        _pendre_notification(fiche, snapshot, diff, maintenant)
        return False
    if (
        diff.get("critique")
        and _critiques_cycle(etat, maintenant) >= CRITIQUES_PAR_CYCLE
    ):
        # File différée bornée : la confirmation n'est pas perdue, elle
        # repart au cycle suivant (10 min sous 12 h, sinon cycle horaire).
        _pendre_notification(fiche, snapshot, diff, maintenant)
        logger.info(
            "Rentrée %s : confirmation critique mise en file "
            "(plafond %d/cycle atteint)",
            norad, CRITIQUES_PAR_CYCLE,
        )
        return False

    message = fiche.get("message") or {}
    lien = _lien_fiche(message)
    payload = lifecycle.payload_notification(
        nom_objet(tip, satcat), norad, diff, snapshot, lien,
        maintenant=maintenant,
    )
    meta: dict = {}
    diag: dict = {}
    identite = (
        f"rentrees:{norad}:notif:{snapshot.get('decay_epoch')}:"
        f"{snapshot.get('window_min')}:{snapshot.get('statut_local')}"
    )
    message_id = asyncio.run(discord_sender.send_embed(
        CATEGORIE_DISCORD, payload,
        message_meta=meta, diagnostic=diag, identite_rejeu=identite,
    ))
    if not message_id:
        _pendre_notification(fiche, snapshot, diff, maintenant)
        logger.warning(
            "Rentrée %s : notification importante non confirmée (%s) — conservée en attente",
            norad, diag.get("livraison") or "inconnue",
        )
        _graver_etat(etat)
        return False
    fiche["derniere_notification"] = {**snapshot, "at": maintenant.isoformat()}
    fiche["notification_message_id"] = message_id
    fiche.pop("notification_en_attente", None)
    _noter_critique(fiche, diff, maintenant)
    _notifier_cycle(etat, critique=bool(diff.get("critique")))
    _graver_etat(etat)
    logger.info(
        "🔔 Rentrée %s : notification importante envoyée (message %s)",
        norad, message_id,
    )
    return True


def _republication(
    tip: dict,
    satcat: dict,
    etat: dict,
    fiche: dict,
    analyse: dict,
    snapshot: dict,
    maintenant: datetime,
    diff: dict,
    closure: bool,
) -> int:
    norad = str(tip["norad"])
    event_id = fiche.get("event_id")
    if not event_id:
        event_id = _assurer_event(tip, satcat, etat)
    if event_id is None:
        return 0
    fiche["event_id"] = int(event_id)
    ancienne = fiche.get("message") or {}
    revision = int(fiche.get("revision") or 1) + 1
    payload = lifecycle.payload_fiche(
        tip, _satcat_objet(satcat, tip), analyse, snapshot,
        maintenant=maintenant,
        diff=diff if not closure else None,
        revision=revision,
        closure=closure,
    )
    meta: dict = {}
    diag: dict = {}
    message_id = _envoyer(
        payload, int(event_id), "T-6h",
        message_meta=meta, diagnostic=diag,
        identite_rejeu=f"rentrees:{norad}:fiche:{revision}",
    )
    if not message_id:
        _pendre_notification(fiche, snapshot, diff, maintenant)
        ambigu = diag.get("livraison") in {"ambigue", "incertaine"}
        delai = RETRY_AMBIGUE_MIN if ambigu else RETRY_PUBLICATION_MIN
        fiche["republication_en_attente"] = {
            "at": maintenant.isoformat(),
            "retry_apres": (maintenant + timedelta(minutes=delai)).isoformat(),
            "livraison": diag.get("livraison") or "inconnue",
        }
        logger.warning(
            "Rentrée %s : republication non confirmée (%s) — retry après %d min, "
            "aucune ancienne fiche modifiée",
            norad, diag.get("livraison") or "inconnue", delai,
        )
        _graver_etat(etat)
        return 0
    nouvelle = _message_depuis_meta(meta, message_id, maintenant)
    nouvelle["revision"] = revision
    fiche["message"] = nouvelle
    fiche["revision"] = revision
    fiche["derniere_fiche"] = snapshot
    fiche["derniere_notification"] = {**snapshot, "at": maintenant.isoformat()}
    if closure:
        fiche["cloture"] = {
            "at": maintenant.isoformat(),
            "qualification": snapshot.get("qualification"),
        }
        if fiche.get("event_id"):
            try:
                db.maj_event(
                    int(fiche["event_id"]),
                    statut=(
                        "termine" if snapshot.get("qualification") == "confirmee"
                        else "passe"
                    ),
                    description="Rentrée clôturée : " + (
                        snapshot.get("qualification_txt") or "statut documenté"
                    ),
                )
            except Exception:
                logger.debug("Clôture event rentrée impossible", exc_info=True)
    fiche.pop("notification_en_attente", None)
    fiche.pop("publication_en_attente", None)
    fiche.pop("republication_en_attente", None)
    # Le nouvel identifiant est gravé AVANT de marquer l'ancienne fiche :
    # une coupure ne doit pas laisser deux fiches actives sans le savoir.
    _graver_etat(etat)
    if ancienne and not ancienne.get("absent"):
        lien = _lien_fiche(nouvelle)
        texte = "Cette fiche a été remplacée par une version plus récente."
        if lien:
            texte += f"\n[Nouvelle fiche]({lien})"
        payload_ancienne = {
            "title": "Fiche remplacée",
            "description": texte,
            "color": 0x6B7280,
        }
        try:
            asyncio.run(discord_sender.edit_embed(
                CATEGORIE_DISCORD, str(ancienne.get("message_id")), payload_ancienne,
            ))
        except Exception:
            logger.debug("Marquage de l'ancienne fiche impossible", exc_info=True)
        ancienne["remplace_par"] = message_id
        _graver_etat(etat)
    logger.info(
        "🛬 RENTRÉE %s : nouvelle fiche %s (ancienne %s remplacée)",
        norad, message_id, ancienne.get("message_id"),
    )
    return 1


def _mettre_a_jour(
    tip: dict,
    satcat: dict,
    etat: dict,
    fiche: dict,
    analyse: dict,
    snapshot: dict,
    maintenant: datetime,
    seuils: visibilite.Seuils,
) -> int:
    norad = str(tip.get("norad"))
    message = fiche.get("message") or {}
    if message.get("absent") or not message.get("message_id"):
        diff = lifecycle.comparer(
            fiche.get("derniere_notification") or fiche.get("derniere_fiche"),
            snapshot, seuils,
        )
        if diff.get("important") and not _pause_webhook(fiche, maintenant):
            return _republication(
                tip, satcat, etat, fiche, analyse, snapshot, maintenant, diff,
                lifecycle.est_cloture(snapshot),
            )
        return 0

    if _pause_webhook(fiche, maintenant):
        return 0

    closure = lifecycle.est_cloture(snapshot)
    limites = limites_cycle()
    if closure:
        if fiche.get("cloture") and _meme_fiche(fiche.get("derniere_fiche"), snapshot):
            return 0
        diff = lifecycle.comparer(fiche.get("derniere_fiche"), snapshot, seuils)
        trop_loin = lifecycle.message_trop_eloigne(
            message, _messages_apres(message), maintenant,
            limites["age_republication_h"], limites["flux_max_messages"],
        )
        if trop_loin:
            return _republication(
                tip, satcat, etat, fiche, analyse, snapshot, maintenant, diff, True,
            )
        if _editer_fiche(
            tip, satcat, fiche, analyse, snapshot, maintenant, diff, closure=True,
            etat=etat,
        ):
            fiche["cloture"] = {
                "at": maintenant.isoformat(),
                "qualification": snapshot.get("qualification"),
            }
            fiche["derniere_notification"] = {
                **snapshot, "at": maintenant.isoformat(),
            }
            fiche.pop("notification_en_attente", None)
            if fiche.get("event_id"):
                statut = (
                    "termine" if snapshot.get("qualification") == "confirmee"
                    else "passe"
                )
                try:
                    db.maj_event(
                        int(fiche["event_id"]), statut=statut,
                        description="Rentrée clôturée : " + (
                            snapshot.get("qualification_txt") or "statut documenté"
                        ),
                    )
                except Exception:
                    logger.debug("Clôture event rentrée impossible", exc_info=True)
            _graver_etat(etat)
            return 1
        return 0

    diff = lifecycle.comparer(
        fiche.get("derniere_notification") or fiche.get("derniere_fiche"),
        snapshot, seuils,
    )
    en_attente = fiche.get("notification_en_attente")
    if en_attente:
        diff = {
            "important": True,
            "critique": bool(
                en_attente.get("diff", {}).get("critique") or diff.get("critique")
            ),
            "raisons": list(dict.fromkeys(
                (en_attente.get("diff", {}).get("raisons") or [])
                + (diff.get("raisons") or [])
            )),
        }

    if not diff.get("important"):
        if _meme_fiche(fiche.get("derniere_fiche"), snapshot):
            return 0
        if _editer_fiche(
            tip, satcat, fiche, analyse, snapshot, maintenant, None, closure=False,
            etat=etat,
        ):
            return 1
        return 0

    trop_loin = lifecycle.message_trop_eloigne(
        message, _messages_apres(message), maintenant,
        limites["age_republication_h"], limites["flux_max_messages"],
    )
    if trop_loin:
        return _republication(
            tip, satcat, etat, fiche, analyse, snapshot, maintenant, diff, False,
        )

    if not _meme_fiche(fiche.get("derniere_fiche"), snapshot):
        if message.get("non_editable"):
            # La fiche ne peut plus être éditée, mais la NOTIFICATION est un
            # message séparé qui part avec le webhook courant : ne pas la
            # perdre. Aucune republication de la fiche n'est déclenchée.
            pass
        elif not _editer_fiche(
            tip, satcat, fiche, analyse, snapshot, maintenant, diff, closure=False,
            etat=etat,
        ):
            _pendre_notification(fiche, snapshot, diff, maintenant)
            return 0
    if _notifier(tip, satcat, fiche, snapshot, diff, maintenant, etat):
        return 1
    return 1


# ════════════════════════════════════════════════════════════════
# Planification fine (10 min sous 12 h)
# ════════════════════════════════════════════════════════════════

def trouver_rentree_imminente(
    tips: dict[str, dict],
    maintenant: datetime,
) -> dict | None:
    candidates = []
    for tip in tips.values():
        decay = _parse_datetime(tip.get("decay_epoch"))
        if not decay:
            continue
        secondes = (decay - maintenant).total_seconds()
        if 0 < secondes <= SEUIL_IMMINENT_H * 3600:
            candidates.append((decay, tip))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def planifier_prochain_passage(
    tips: dict[str, dict] | None = None,
    maintenant: datetime | None = None,
) -> bool:
    """Planifie un one-shot à +10 min si une rentrée est sous 12 h.

    Idempotent par tranche de 10 min : deux appels dans la même tranche
    ne créent pas deux jobs. Le job relance le module, qui reprogramme
    la tranche suivante tant que la rentrée reste imminente.
    """
    maintenant = maintenant or datetime.now(timezone.utc)
    if tips is None:
        tips = _charger_etat()["tips"]
    if not trouver_rentree_imminente(tips, maintenant):
        return False

    from sentinelle.core import scheduler as scheduler_mod

    sched = scheduler_mod.SCHEDULER_ACTIF
    if sched is None or not getattr(sched.scheduler, "running", False):
        return False

    job_id = f"rentrees_imminent_{int(maintenant.timestamp() // 600)}"
    if sched.get_job(job_id):
        return False

    from sentinelle import main as main_mod

    sched.schedule_one_time_task(
        module_name=ETAT_MODULE,
        task_func=lambda: main_mod.executer_module(ETAT_MODULE),
        run_at=maintenant + timedelta(minutes=INTERVALLE_IMMINENT_MIN),
        task_id=job_id,
    )
    logger.info(
        "⏰ Rentrée imminente : prochain passage rentrees dans %d min",
        INTERVALLE_IMMINENT_MIN,
    )
    return True


def planifier_si_imminent() -> bool:
    """Hook de boot : réarme le one-shot depuis l'état BDD, sans réseau."""
    try:
        return planifier_prochain_passage()
    except Exception:
        logger.exception("Réarmement du suivi imminents impossible (non bloquant)")
        return False


# ════════════════════════════════════════════════════════════════
# Cycle
# ════════════════════════════════════════════════════════════════

def _assurer_cles_etat(etat: dict) -> None:
    for cle in ("tips", "sent", "satcat", "events", "suivi", "gp"):
        if not isinstance(etat.get(cle), dict):
            etat[cle] = {}


def _hydrater_suivi_legacy(
    etat: dict, tip: dict, snapshot: dict, maintenant: datetime,
) -> dict:
    """Reprend une carte publiée par l'ancien code sans la réémettre."""
    _assurer_cles_etat(etat)
    norad = str(tip["norad"])
    fiche = etat["suivi"].setdefault(norad, {})
    if fiche.get("message"):
        return fiche
    ancien = (etat.get("sent") or {}).get(norad) or {}
    message_id = (ancien.get("T-6h") or {}).get("message_id")
    if not message_id:
        return fiche
    fiche["message"] = {
        "message_id": str(message_id),
        "created_at": (ancien.get("T-6h") or {}).get("at") or maintenant.isoformat(),
        "url": None,
        "revision": 1,
        "absent": False,
    }
    fiche["event_id"] = (etat.get("events") or {}).get(norad)
    fiche["revision"] = 1
    fiche["derniere_fiche"] = snapshot
    fiche["derniere_notification"] = {**snapshot, "at": maintenant.isoformat()}
    return fiche


def _entree_historique(
    tip: dict, analyse: dict, snapshot: dict, motifs: list[str],
    maintenant: datetime,
) -> dict:
    """Une évolution scientifique compacte, sans résultats de propagation.

    L'historique durable ne doit contenir ni les passages calculés ni les
    tableaux SGP4 : seuls les faits interprétables et leurs sources restent.
    """
    return {
        "at": maintenant.isoformat(),
        "source": "Space-Track TIP",
        "tip_id": tip.get("tip_id"),
        "msg_epoch": _serialiser_etat(tip.get("msg_epoch")),
        "decay_epoch": snapshot.get("decay_epoch"),
        "window_min": snapshot.get("window_min"),
        "lat": snapshot.get("lat"),
        "lon": snapshot.get("lon"),
        "qualification": snapshot.get("qualification"),
        "qualification_txt": str(snapshot.get("qualification_txt") or "")[:300],
        "statut_local": snapshot.get("statut_local"),
        "gp_statut": snapshot.get("gp_statut"),
        "gp_age_h": snapshot.get("gp_age_h"),
        "passage_local": bool(snapshot.get("passage_local")),
        "visibilite_optique": bool(snapshot.get("visibilite_optique")),
        "fenetre_tronquee": bool(snapshot.get("fenetre_tronquee")),
        "high_interest": bool(snapshot.get("high_interest")),
        "motifs": list(motifs or []),
        "modele_version": analyse.get("modele_version"),
        "seuils": analyse.get("seuils"),
    }


_CHAMPS_SIGNATURE_HISTORIQUE = (
    "tip_id", "msg_epoch", "decay_epoch", "window_min", "lat", "lon",
    "qualification", "statut_local", "gp_statut", "passage_local",
    "visibilite_optique", "fenetre_tronquee", "high_interest", "motifs",
)


def _signature_historique(entree: dict) -> tuple:
    valeurs = []
    for cle in _CHAMPS_SIGNATURE_HISTORIQUE:
        valeur = entree.get(cle)
        if isinstance(valeur, list):
            valeur = tuple(valeur)
        valeurs.append(valeur)
    return tuple(valeurs)


def _maj_suivi_event(
    fiche: dict, tip: dict, analyse: dict, snapshot: dict, motifs: list[str],
    maintenant: datetime | None = None,
) -> None:
    maintenant = maintenant or datetime.now(timezone.utc)
    event_id = fiche.get("event_id")
    if not event_id:
        return
    try:
        actuel = db.get_event(int(event_id)) or {}
        donnees = actuel.get("donnees_brutes")
        donnees = dict(donnees) if isinstance(donnees, dict) else {}
        historique = donnees.get("historique_scientifique")
        historique = list(historique) if isinstance(historique, list) else []
        entree = _entree_historique(
            tip, analyse, snapshot, motifs, maintenant
        )
        derniere = historique[-1] if historique else None
        if (
            not isinstance(derniere, dict)
            or _signature_historique(derniere) != _signature_historique(entree)
        ):
            historique.append(entree)
            del historique[:-HISTORIQUE_SCIENTIFIQUE_MAX]
        # On conserve les clés existantes (migration douce, anciens
        # champs), mais on n'ajoute PAS les résultats de propagation
        # volumineux : `analyse_resume` suffit pour l'historique.
        analyse_resume = {
            cle: analyse.get(cle) for cle in (
                "qualification", "statut", "gp_statut", "gp_age_h",
                "fenetre_tronquee", "passage_local_pertinent",
                "visibilite_optique", "motifs_geographiques",
                "modele_version", "seuils",
            ) if cle in analyse
        }
        donnees.update(_serialiser_etat({
            **tip,
            "analyse_resume": analyse_resume,
            "snapshot": snapshot,
            "motifs_publication": motifs,
            "revision": fiche.get("revision"),
            "historique_scientifique": historique,
        }))
        db.maj_event(
            int(event_id),
            donnees_brutes=donnees,
            date_evenement=tip["decay_epoch"].isoformat(),
        )
    except Exception:
        logger.warning(
            "Mise à jour de l'historique scientifique rentrée impossible",
            exc_info=True,
        )


def _prune_suivi(etat: dict, maintenant: datetime) -> None:
    """Rétention bornée : 7 jours après clôture, et pas de GP orphelin."""
    _assurer_cles_etat(etat)
    limite = maintenant - timedelta(days=SUIVI_MAX_JOURS)
    for norad, fiche in list(etat["suivi"].items()):
        if norad in etat["tips"]:
            fiche["revisions"] = (fiche.get("revisions") or [])[-REVISIONS_MAX:]
            continue
        cloture = _parse_datetime((fiche.get("cloture") or {}).get("at"))
        derniere = _parse_datetime((fiche.get("derniere_fiche") or {}).get("at"))
        reference = cloture or derniere
        if reference is None or reference < limite:
            etat["suivi"].pop(norad, None)
    for norad, fiche in list(etat["gp"].items()):
        if norad in etat["tips"]:
            continue
        vu = _parse_datetime(fiche.get("fetched_at"))
        if vu is None or vu < limite:
            etat["gp"].pop(norad, None)


def _traiter_objet(
    tip: dict,
    satcat: dict,
    etat: dict,
    maintenant: datetime,
    seuils: visibilite.Seuils,
    dry_run: bool,
) -> int:
    norad = str(tip.get("norad"))
    etat.setdefault("sent", {}).setdefault(norad, {})
    analyse = _analyser_objet(tip, satcat, etat, maintenant, seuils)
    snapshot = lifecycle.instantane(tip, analyse, seuils, maintenant)
    motifs = analyse.get("motifs_publication") or []
    fiche = _hydrater_suivi_legacy(etat, tip, snapshot, maintenant)
    _historiser(fiche, tip, snapshot, maintenant)
    if _publication_differable(fiche, maintenant):
        return 0

    if not fiche.get("message"):
        delai = _delai_heures(tip, maintenant)
        if delai is None or delai <= 0 or delai > PUBLICATION_HORIZON_H:
            return 0
        if not motifs:
            return 0
        if dry_run:
            logger.info(
                "[DRY-RUN] Rentrée %s (%s) publiable : %s",
                nom_objet(tip, satcat), norad, ", ".join(motifs),
            )
            return 1
        if _pause_webhook(fiche, maintenant):
            return 0
        return _publier_initial(
            tip, satcat, etat, fiche, analyse, snapshot, maintenant, motifs,
        )

    if dry_run:
        return 0
    actions = _mettre_a_jour(
        tip, satcat, etat, fiche, analyse, snapshot, maintenant, seuils,
    )
    if fiche.get("event_id"):
        _maj_suivi_event(fiche, tip, analyse, snapshot, motifs, maintenant)
    return actions


def _executer_cycle(dry_run: bool, maintenant: datetime) -> int:
    etat = _charger_etat()
    _assurer_cles_etat(etat)
    actions: list[int] = []
    session = None
    try:
        session = creer_session()
        bruts = fetch_tips(session, bootstrap=not etat["tips"])
        _fusionner_tips(etat, bruts, maintenant)
        _completer_satcat(session, etat, etat["tips"], maintenant)
        _completer_gp(session, etat, maintenant, dry_run=dry_run)
    except Exception as exc:
        logger.warning("Space-Track indisponible (non bloquant) : %s", exc)
        _noter_echec(_signature_panne(exc))
        return 0
    finally:
        if session is not None:
            try:
                deconnexion(session)
            except Exception:
                logger.debug("Déconnexion Space-Track impossible", exc_info=True)

    seuils = seuils_actuels()
    for norad in sorted(
        etat["tips"],
        key=lambda n: _parse_datetime(etat["tips"][n]["decay_epoch"]) or maintenant,
    ):
        try:
            actions.append(_traiter_objet(
                etat["tips"][norad], etat["satcat"], etat, maintenant, seuils, dry_run,
            ))
        except Exception:
            logger.exception(
                "Traitement de la rentrée %s impossible (non bloquant)", norad
            )

    if not dry_run:
        _fermer_tips_passes(etat, maintenant)
        _prune_suivi(etat, maintenant)
        etat.pop("_cycle_notifications", None)
        etat.pop("_cycle_notifications_n", None)
        _graver_etat(etat)
        planifier_prochain_passage(etat["tips"], maintenant)
    return sum(actions)


def run_rentrees(dry_run: bool = False, maintenant: datetime | None = None) -> int:
    """Cycle rentrées. Retourne le nombre d'actions Discord."""
    return _executer_cycle(
        dry_run=dry_run,
        maintenant=maintenant or datetime.now(timezone.utc),
    )
