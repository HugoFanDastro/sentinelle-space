"""
📡 SENTINELLE SPATIALE — Digest public hebdomadaire (05/11/2026)

Le serveur communautaire ne doit PAS recevoir les 11 messages quotidiens du
serveur privé. Décision du 05/11 : **un digest le dimanche à 20h**, et
seulement l'ESSENTIEL — un message de 80 lignes ne serait pas lu.

Pourquoi ce module est séparé de `ciel_du_jour` :

  - `ciel_du_jour` poste à minuit dans le salon du serveur PRIVÉ et résume
    la journée de minuit à minuit ;
  - ici, le message part le dimanche soir et couvre les **7 derniers jours**.

Règles de conception :

  - AUCUN appel API : tout vient de `posted_messages` (déjà rempli par les
    modules). Le budget LL2/CNEOS reste intact — c'est la raison d'être de
    l'approche « un collecteur, deux sorties ».
  - DÉDUPLICATION PAR ÉVÉNEMENT : un lancement qui a reçu T-7j, 1j,
    T-15min et un résultat ne produit qu'UNE ligne (la dernière trace
    PUBLIQUE ; une trace privée ne sert jamais de source au digest).
  - SÉLECTION COURTE : 10 événements maximum, 2 par catégorie, choisis
    par priorité éditoriale puis par date publique décroissante.
  - SEUILS PUBLICS : Kp ≥ 7 (G3 ; le privé alerte dès G1 en observé),
    géocroiseur < 0,3 LD (privé 1,0), comète ≤ 6,5, ou priorité publique
    (`priorite_publique` : ≤ 9,0 ou top 3 du cycle ; privé plus large).
    Un seuil illisible ne fait JAMAIS disparaître l'événement : mieux vaut
    une ligne de trop qu'un trou silencieux.
  - ÉRUPTIONS : une seule ligne par éruption — le début (`flare_debut`)
    est ignoré, seule la fin (`flare`) est relayée (retour 07/11).
  - LANCEMENTS : seuls le RÉSULTAT et un REPORT méritent une ligne — les
    rappels T-7j/T-1j/T-15min n'ont plus de sens une semaine après.
  - OPÉRATEURS PUBLICS (arbitrage utilisateur du 07/11) : le public ne
    relaie que SpaceX (Starlink COMPRIS — « on garde les starlink »),
    Arianespace, Rocket Lab, Avio (Vega), Blue Origin et la NASA. ULA, les
    agences chinoise/indienne/japonaise et tout autre opérateur restent
    dans le privé. Les dates vagues sont conservées (choix 07/11).
  - AGENCES PUBLIQUES : missions NASA et ESA seulement. Les flux actuels
    ne publient qu'elles — le garde-fou empêche une source ajoutée demain
    de partir automatiquement sur le public.
  - `enabled: false` par défaut : tant que le serveur communautaire n'a pas
    ses webhooks, le module ne tourne pas et ne déclenche aucune alerte.
  - Anti-doublon par semaine ISO : `diffusion_publique: {"semaine": ...}`.
  - Un dry-run ne poste rien et ne marque rien.
"""

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core.libelles_evenements import titre_evenement_lisible
from sentinelle.core import superviseur
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core.roles_publics import mention_role
from sentinelle.utils.time_utils import formater_ecart_horaire

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")
ETAT_MODULE = "diffusion_publique"

#: Fenêtre du digest : 7 jours (dimanche 20h → dimanche 20h).
FENETRE_H = 168
#: Plafond de lignes : 10 événements maximum, dont 2 par catégorie.
#: Retour 16/11 : 18 lignes noyaient les signaux importants ; on garde
#: une sélection courte et diversifiée plutôt qu'un journal exhaustif.
MAX_LIGNES = 10
MAX_PAR_CATEGORIE = 2

# ── Seuils PUBLICS (décision 05/11, seuil Kp ajusté le 07/11) ────
# Demande 07/11 : les tempêtes G3 (Kp 7) doivent aussi partir dans
# #alertes — le seuil de 8 ne laissait passer que les G4/G5.
SEUIL_KP = 7.0
SEUIL_DISTANCE_LD = 0.3
#: 1 LD = 384 400 km ; 1 UA = 149 597 870,7 km (CNEOS). Le seuil public
#: des géocroiseurs s'applique à la distance BRUTE en UA : `distance_ld`
#: est arrondi à 2 décimales, donc 0,304 LD y ressemble à « 0,30 LD ».
LD_AU = 384_400 / 149_597_870.7
SEUIL_MAGNITUDE = 6.5
#: Seuil public des ÉRUPTIONS solaires (demande 05/11) : classe M et +.
#: Les classes C (même C7) restent dans le privé : trop fréquentes.
SEUIL_CLASSE_ERUPTION = "M"
SEUIL_FLUX_ERUPTION = 1e-5  # W/m² — définition NOAA de la classe M

#: Catégories qui méritent une ligne dans le digest.
CATEGORIES_ESSENTIELLES = {
    "lancements", "eclipses", "aurores", "meteores", "cometes",
    "geocroiseurs", "exoplanetes", "cosmos_violent", "missions", "transits",
}
#: Jamais dans le digest : technique, anecdotes (pool séparé), récap
#: privé. APOD a désormais son salon public (#apod) mais reste hors digest :
#: il n'est pas dans CATEGORIES_ESSENTIELLES.
CATEGORIES_EXCLUES = {"logs", "anecdotes", "ciel_du_jour"}

#: Paliers de lancement qui restent pertinents une semaine après.
PALIERS_LANCEMENT_ESSENTIELS = {"resultat", "report"}

#: Priorité éditoriale pour choisir les 10 événements les plus importants.
#: À priorité égale, la trace publique la plus récente gagne.
PRIORITE_CATEGORIES = {
    "lancements": 100,
    "eclipses": 95,
    "aurores": 90,
    "geocroiseurs": 85,
    "cometes": 80,
    "exoplanetes": 70,
    "cosmos_violent": 65,
    "missions": 60,
    "meteores": 55,
    "transits": 50,
}

MOIS_FR = {
    1: "janvier", 2: "février", 3: "mars", 4: "avril", 5: "mai", 6: "juin",
    7: "juillet", 8: "août", 9: "septembre", 10: "octobre", 11: "novembre",
    12: "décembre",
}


def fenetre(now_utc: datetime | None = None) -> tuple[datetime, datetime]:
    """Les 7 jours qui précèdent `now_utc` (UTC, aware)."""
    fin = now_utc or datetime.now(timezone.utc)
    return fin - timedelta(hours=FENETRE_H), fin


def _donnees(message: dict) -> dict:
    """`donnees_brutes` en dict — la colonne peut être NULL ou du JSON."""
    brut = message.get("donnees_brutes")
    if isinstance(brut, dict):
        return brut
    if not brut:
        return {}
    try:
        valeur = json.loads(brut)
        return valeur if isinstance(valeur, dict) else {}
    except (TypeError, ValueError):
        return {}


def _nombre(valeur) -> float | None:
    """Premier nombre d'une valeur ('0.8 LD', '7.3 (MESURÉ)', 6.5…)."""
    if valeur is None:
        return None
    if isinstance(valeur, (int, float)):
        return float(valeur)
    try:
        return float(str(valeur).replace(",", ".").split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def _transit_important(message: dict) -> bool:
    """Un transit n'est diffusé sur le public que s'il est rare.

    Demande 05/11 : seuls Mercure et Vénus intéressent le grand public ;
    les passages ISS/Tiangong ne sont PAS diffusés (le privé les garde).
    La décision sert au temps réel ET au digest hebdomadaire.
    """
    donnees = _donnees(message)
    cible = " ".join(
        str(donnees.get(cle) or "") for cle in ("planete", "corps", "cible")
    )
    titre = str(message.get("titre") or "")
    texte = f"{cible} {titre}".lower()
    return "mercure" in texte or "venus" in texte or "vénus" in texte


#: Opérateurs retenus pour le PUBLIC (arbitrage utilisateur du 07/11).
#: Comparaison en minuscules : LL2 écrit tantôt « NASA », tantôt
#: « National Aeronautics and Space Administration ». `spacex` couvre
#: volontairement Starlink : « on garde les starlink » (07/11).
OPERATEURS_PUBLICS = (
    "spacex",
    "arianespace",
    "rocket lab",
    "avio",
    "blue origin",
    "national aeronautics and space administration",
)

#: Agences retenues pour le PUBLIC (07/11) : NASA et ESA.
AGENCES_PUBLIQUES = ("nasa", "esa")

#: Exception du 23/11 : les missions Soyouz et les ravitaillements de l'ISS
#: restent publics même quand leur opérateur (Roscosmos, Northrop Grumman)
#: ou leur agence ne figure pas dans les listes retenues le 07/11. Le motif
#: couvre aussi les noms LL2 (« Soyuz MS-29 », « Progress MS-32 »,
#: « Cygnus CRS-11 », « Dragon CRS-33 », « HTV-X1 »).
_MOTIF_SOYOUZ_RAVITAILLEMENT = re.compile(
    r"\bsoy(?:uz|ouz)\b"
    r"|\bresupply\b"
    r"|\bravitaillement\b"
    r"|\bcygnus\b"
    r"|\b(?:cargo\s+dragon|dragon\s+cargo)\b"
    r"|\bprogress\s+ms\b"
    r"|\b(?:htv|kounotori)\b"
    r"|\bcrs[-\s]?\d+\b"
)


def _soyouz_ou_ravitaillement(message: dict) -> bool:
    """Mission Soyouz ou ravitaillement de l'ISS, quel que soit l'opérateur.

    Décision utilisateur du 23/11 : ces vols ne doivent jamais être
    filtrés du serveur public. On lit le titre, les champs de la fiche de
    lancement et les blocs RSS des missions, pour que l'exception marche
    aussi bien en temps réel que dans le digest.
    """
    donnees = _donnees(message)
    morceaux = [message.get("titre")]
    for cle in (
        "mission", "mission_name", "payload", "rocket", "mission_type",
        "mission_description",
    ):
        morceaux.append(donnees.get(cle))
    for bloc in donnees.get("blocs") or []:
        if isinstance(bloc, dict):
            morceaux.extend(
                (bloc.get("titre"), bloc.get("resume"), bloc.get("description"))
            )
    texte = " ".join(str(m) for m in morceaux if m).lower()
    return bool(_MOTIF_SOYOUZ_RAVITAILLEMENT.search(texte))


def _operateur_public(donnees: dict) -> bool:
    """Le tir vient-il d'un opérateur retenu pour le serveur public ?

    Champ lu : `operator`, posé par `launch_service._normaliser`. Opérateur
    illisible → True : on ne fait jamais disparaître un événement parce que
    son payload a changé de forme (même règle que les seuils).
    """
    operateur = str(donnees.get("operator") or "").strip().lower()
    if not operateur:
        return True
    return any(nom in operateur for nom in OPERATEURS_PUBLICS)


def _agence_publique(donnees: dict) -> bool:
    """Au moins une source du message vient-elle de la NASA ou de l'ESA ?

    Les news d'une mission sont stockées dans `blocs` (chacune avec son
    `agence` de flux). Un message mixte NASA/JAXA reste publié : on ne
    supprime que ce qui n'a AUCUNE source retenue.
    """
    agences = [
        str(bloc.get("agence") or "")
        for bloc in (donnees.get("blocs") or [])
        if isinstance(bloc, dict)
    ]
    if not agences:
        return True
    return any(
        any(nom in agence.lower() for nom in AGENCES_PUBLIQUES)
        for agence in agences
    )


def _classe_eruption(message: dict) -> str:
    """Classe GOES d'une éruption (« M1.3 »), ou "" si elle est illisible.

    Trois formats coexistent : `donnees_brutes.classe`, le titre des
    événements (« … classe M2.4 ») et celui des embeds privés
    (« ÉRUPTION SOLAIRE NOTABLE (M1.3) DÉTECTÉE »). Le public s'en sert
    pour FILTRER (M et +) et pour RÉDIGER son embed.
    """
    donnees = _donnees(message)
    classe = str(donnees.get("classe") or "").strip().upper()
    if classe:
        return classe
    titre = str(message.get("titre") or "").upper()
    for motif in (r"CLASSE\s+([AXMC]\d+(?:\.\d+)?)",
                  r"\(([AXMC]\d+(?:\.\d+)?)\)"):
        trouve = re.search(motif, titre)
        if trouve:
            return trouve.group(1)
    return ""


def _est_rentree_atmospherique(message: dict) -> bool:
    """Vrai pour une carte de rentrée atmosphérique Space-Track.

    Le titre sert de repli pour les événements créés avant l'ajout de la
    sous-catégorie : le digest ne doit jamais relayer une rentrée tant que
    sa diffusion publique n'est pas autorisée.
    """
    sous_categorie = str(message.get("sous_categorie") or "").strip().lower()
    titre = str(message.get("titre") or "").strip()
    return (
        sous_categorie == "rentree_atmospherique"
        or titre.startswith("Rentrée atmosphérique")
    )


def _est_evenement_gw(message: dict, donnees: dict) -> bool:
    """Reconnaît une fiche GraceDB, y compris les anciens payloads.

    On ne se fie ni au seul titre ni à un champ nouveau : `sous_categorie`
    et la présence du FAR suffisent pour les payloads historiques. Les
    télégrammes ATel/TNS ne portent ni FAR ni sous-catégorie `gw`.
    """
    if str(message.get("sous_categorie") or "").strip().lower() == "gw":
        return True
    if donnees.get("source") == "gracedb" or "far" in donnees:
        return True
    titre = str(message.get("titre") or "").lower()
    return "ondes gravitationnelles" in titre or "fusion compacte" in titre


def _a_deja_une_trace_publique(event_id) -> bool:
    """Une actualisation d'un événement déjà public reste publiable."""
    if event_id is None:
        return False
    try:
        return any(
            _trace_publique(message)
            for message in db.get_messages_par_event(int(event_id))
        )
    except (TypeError, ValueError):
        return False


def _passe_le_seuil(message: dict) -> bool:
    """Applique le seuil PUBLIC de la catégorie.

    Seuil illisible → True : on ne supprime jamais un événement parce que
    son payload a changé de forme.
    """
    categorie = message.get("categorie")
    donnees = _donnees(message)

    # Demande 22/11 : les rentrées atmosphériques restent privées. Le
    # filtre est volontairement AVANT le seuil géocroiseur : un TIP sans
    # distance CNEOS serait sinon considéré comme « seuil illisible » et
    # pourrait repartir dans le digest.
    if _est_rentree_atmospherique(message):
        return False

    # Alertes météo spatiale du privé : le relais SWPC est PRIVÉ par
    # décision utilisateur (13/11). Sans ce garde-fou, un event `aurores`
    # sans pic Kp retombait dans le cas « seuil illisible → True » et
    # pouvait partir dans #detections du serveur public.
    if donnees.get("prive_only"):
        return False

    if categorie == "cosmos_violent" and _est_evenement_gw(message, donnees):
        # Politique publique P09 (superviseur) : Radar Céleste ne relaie pas
        # automatiquement les candidats préliminaires. Seuls un GW reconnu
        # par GraceDB (`gw_id`), une significativité explicitement fournie
        # (`significant`), ou une actualisation d'un événement déjà public
        # passent. Une rétractation n'est PUBLIQUE que si le candidat avait
        # réellement une trace publique : elle ne sert jamais à introduire
        # un candidat resté privé. Aucun seuil FAR n'est inventé : l'absence
        # de `significant` n'est pas convertie en « non significatif ».
        if donnees.get("retracte"):
            return _a_deja_une_trace_publique(message.get("event_id"))
        if donnees.get("gw_confirme") or donnees.get("gw_id"):
            return True
        if donnees.get("significant") is True:
            return True
        return _a_deja_une_trace_publique(message.get("event_id"))

    if categorie == "aurores":
        # Depuis le 19/11, le privé n'envoie qu'UNE alerte finale (type
        # `flare`), après confirmation du maximum — aucun message de début
        # n'est édité. Le filtre ci-dessous garde la compatibilité avec
        # les anciens events `flare_debut` déjà en BDD : le public ne doit
        # pas les relayer.
        if donnees.get("type") == "flare_debut":
            return False
        kp = _nombre(donnees.get("pic_kp"))
        if kp is None:
            kp = _nombre(donnees.get("kp_index"))
        if kp is not None:
            return kp >= SEUIL_KP

        # Éruption solaire : `donnees_brutes` ne porte que `type` et la
        # description — la CLASSE est dans le TITRE (« … classe M2.4 »).
        # Demande 05/11 : seules les classes M et X intéressent le public ;
        # les C (même C7) restent dans le privé.
        classe = _classe_eruption(message)
        if classe:
            return classe.startswith((SEUIL_CLASSE_ERUPTION, "X"))
        flux = _nombre(donnees.get("flux"))
        if flux is not None:
            return flux >= SEUIL_FLUX_ERUPTION
        return True

    if categorie == "geocroiseurs":
        # Priorité à la distance brute en UA (événements récents). Repli sur
        # l'ancien champ formaté pour les événements déjà en BDD.
        distance_au = _nombre(donnees.get("distance_au"))
        if distance_au is not None:
            return distance_au <= SEUIL_DISTANCE_LD * LD_AU
        distance = _nombre(donnees.get("distance_ld"))
        if distance is None:
            distance = _nombre(donnees.get("dist"))
        if distance is None:
            return True
        # Repli sur un arrondi à 2 décimales : si l'intervalle d'arrondi
        # chevauche le seuil, la décision est indécidable. On exclut plutôt
        # que de publier sur une valeur qui pourrait être 0,304 LD.
        if distance - 0.005 < SEUIL_DISTANCE_LD < distance + 0.005:
            return False
        return distance <= SEUIL_DISTANCE_LD

    if categorie == "cometes":
        # Le module comètes marque les cibles « belles aux jumelles ».
        # Ce drapeau est prioritaire sur le seuil général : une comète à
        # 7–9 ne doit plus rester privée par accident. Les autres comètes
        # gardent le seuil 6,5 et les payloads illisibles passent toujours.
        if donnees.get("priorite_publique") is True:
            return True
        magnitude = _nombre(donnees.get("magnitude"))
        return magnitude is None or magnitude <= SEUIL_MAGNITUDE

    if categorie == "transits":
        return _transit_important(message)

    # Filtres par OPÉRATEUR / AGENCE (07/11) : le privé garde tout, le public
    # ne relaie que ce qui a été choisi à la main.
    if categorie == "lancements":
        return _operateur_public(donnees) or _soyouz_ou_ravitaillement(message)

    if categorie == "missions":
        return _agence_publique(donnees) or _soyouz_ou_ravitaillement(message)

    return True


#: Ordre éditorial du digest : les lancements d'abord, les signaux rares
#: ensuite, les missions et transits en fin de lettre.
ORDRE_SECTIONS_DIGEST = (
    "lancements", "eclipses", "aurores", "meteores", "cometes",
    "geocroiseurs", "exoplanetes", "cosmos_violent", "missions", "transits",
)


def _trace_publique(message: dict) -> bool:
    """Le message a-t-il réellement été livré au serveur public ?"""
    return str(message.get("webhook_utilise") or "").startswith("public:")


def _palier_sans_prefixe(palier: str | None) -> str:
    """`public:resultat` → `resultat` pour les règles métier."""
    return str(palier or "").removeprefix("public:")


def _messages_essentiels(
    messages: list[dict],
    limite: int = MAX_LIGNES,
    max_par_categorie: int = MAX_PAR_CATEGORIE,
) -> list[dict]:
    """Les événements retenus, une ligne par événement public.

    On ne lit QUE les traces réellement publiques : une trace privée ne
    doit jamais servir de source au digest du serveur communautaire. Si
    un événement a plusieurs traces publiques (rappel puis résultat), la
    plus récente gagne.

    Sélection : priorité éditoriale de la catégorie, puis date publique
    décroissante, avec au plus `max_par_categorie` lignes par catégorie et
    au plus `limite` lignes au total.
    """
    par_event: dict[int, dict] = {}
    for message in messages:
        if not _trace_publique(message):
            continue
        categorie = message.get("categorie") or message.get("webhook_utilise")
        if categorie in CATEGORIES_EXCLUES or categorie not in CATEGORIES_ESSENTIELLES:
            continue
        if (
            categorie == "lancements"
            and _palier_sans_prefixe(message.get("palier"))
            not in PALIERS_LANCEMENT_ESSENTIELS
        ):
            continue
        if not _passe_le_seuil(message):
            continue
        ancien = par_event.get(message["event_id"])
        if ancien is None or (
            message.get("date_envoi") or ""
        ) >= (ancien.get("date_envoi") or ""):
            par_event[message["event_id"]] = message

    candidats = sorted(
        par_event.values(),
        key=lambda m: (
            PRIORITE_CATEGORIES.get(str(m.get("categorie") or ""), 0),
            m.get("date_envoi") or "",
        ),
        reverse=True,
    )
    retenus: list[dict] = []
    par_categorie: Counter = Counter()
    for message in candidats:
        categorie = str(message.get("categorie") or "")
        if par_categorie[categorie] >= max_par_categorie:
            continue
        retenus.append(message)
        par_categorie[categorie] += 1
        if len(retenus) >= limite:
            break
    return sorted(retenus, key=lambda m: m.get("date_envoi") or "")


def _ligne_essentielle(message: dict) -> str:
    """« JJ/MM — titre », dans le fuseau de Paris."""
    env = datetime.fromisoformat(str(message["date_envoi"]))
    if env.tzinfo is None:
        env = env.replace(tzinfo=timezone.utc)
    local = env.astimezone(PARIS)
    titre = titre_evenement_lisible(message.get("titre")) or "Événement"
    if len(titre) > 80:
        titre = titre[:79].rstrip() + "…"
    if _palier_sans_prefixe(message.get("palier")) == "report":
        # Demande 23/11 : même une ligne de digest dit la durée du report.
        donnees = _donnees(message)
        ecart = formater_ecart_horaire(
            donnees.get("report_de"), donnees.get("net_utc")
        )
        if ecart:
            titre = f"{titre} (reporté de {ecart})"
    return f"{local.day:02d}/{local.month:02d} — {titre}"


def lignes_essentielles(messages: list[dict], limite: int = MAX_LIGNES) -> list[str]:
    """Transforme les messages d'une semaine en lignes « JJ/MM — titre ».

    Une seule ligne par ÉVÉNEMENT : on garde la PLUS RÉCENTE (le résultat
    d'un tir plutôt que son rappel). Les `limite` plus récentes sont
    conservées quand la semaine est chargée.
    """
    return [_ligne_essentielle(m) for m in _messages_essentiels(messages, limite)]


def sections_essentielles(
    messages: list[dict], limite: int = MAX_LIGNES
) -> list[tuple[str, list[str]]]:
    """Regroupe les lignes du digest par catégorie, dans l'ordre éditorial."""
    par_categorie: dict[str, list[str]] = {}
    for message in _messages_essentiels(messages, limite):
        categorie = str(
            message.get("categorie") or message.get("webhook_utilise") or "autres"
        )
        par_categorie.setdefault(categorie, []).append(_ligne_essentielle(message))

    sections = [
        (categorie, par_categorie[categorie])
        for categorie in ORDRE_SECTIONS_DIGEST
        if categorie in par_categorie
    ]
    sections.extend(
        (categorie, lignes)
        for categorie, lignes in par_categorie.items()
        if categorie not in ORDRE_SECTIONS_DIGEST
    )
    return sections


def image_du_digest(messages: list[dict]) -> str | None:
    """Visuel de la semaine : la première image directe disponible."""
    for message in reversed(_messages_essentiels(messages)):
        url = public_style.image_evenement(_donnees(message))
        if url:
            return url
    return None


def semaine_cle(now_utc: datetime | None = None) -> str:
    """Semaine ISO courante (clé d'idempotence du digest)."""
    instant = now_utc or datetime.now(timezone.utc)
    annee, semaine, _ = instant.astimezone(PARIS).isocalendar()
    return f"{annee}-S{semaine:02d}"


def _deja_envoye(semaine: str) -> bool:
    etat = db.charger_state(ETAT_MODULE)
    return bool(etat and (etat.get("donnees_etat") or {}).get("semaine") == semaine)


def _marquer_envoye(semaine: str) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=semaine,
        donnees_etat={"semaine": semaine},
    )


def _libelle_periode(debut: datetime, fin: datetime) -> str:
    d = debut.astimezone(PARIS)
    f = fin.astimezone(PARIS)
    if d.month == f.month:
        return f"du {d.day} au {f.day} {MOIS_FR[f.month]}"
    return f"du {d.day} {MOIS_FR[d.month]} au {f.day} {MOIS_FR[f.month]}"


def run_diffusion_publique(dry_run: bool = False) -> bool:
    """Le digest hebdomadaire du serveur communautaire.

    Retourne True si un message a été livré (ou si le module est désactivé :
    absence de webhook = état normal, pas un échec à signaler au superviseur).
    """
    url = config.get_webhook_public("recap")
    if not url:
        logger.debug("Diffusion publique désactivée (WEBHOOK_PUBLIC_RECAP absent)")
        return True

    semaine = semaine_cle()
    # Le dry-run reste un outil de diagnostic même après l'envoi : il doit
    # pouvoir montrer la sélection courante sans reposter ni marquer.
    if _deja_envoye(semaine) and not dry_run:
        logger.info("Digest public de la semaine %s déjà envoyé — rien à faire", semaine)
        return True

    debut, fin = fenetre()
    messages = db.get_messages_par_periode(debut.isoformat(), fin.isoformat())
    sections = sections_essentielles(messages)
    lignes = [ligne for _, lignes_section in sections for ligne in lignes_section]

    if not lignes:
        # Semaine calme : on ne poste pas un embed vide (retour 30/09 sur le
        # récap privé), mais on marque pour ne pas re-tenter toute la semaine.
        logger.info("Digest public %s : semaine sans événement essentiel", semaine)
        if not dry_run:
            _marquer_envoye(semaine)
        return True

    # La mention vit DANS l'embed (demande 16/11) : plus de ligne de rôle
    # détachée au-dessus du message. Discord ne ping pas un rôle placé dans
    # un embed ; le digest reste un rendez-vous visuel hebdomadaire.
    mention = mention_role("recap")
    payload = public_style.digest_embed(
        sections,
        _libelle_periode(debut, fin),
        ref_evenement("ciel_du_jour", fin, "HEBDO"),
        image_du_digest(messages),
        mention=mention,
    )

    if dry_run:
        logger.info(
            "[DRY-RUN] Digest public %s — %d ligne(s) :\n%s",
            semaine,
            len(lignes),
            "\n".join(f"• {ligne}" for ligne in lignes),
        )
        return True

    message_id = asyncio.run(
        discord_sender.send_embed(
            "ciel_du_jour",
            payload,
            username=public_style.PUBLIC_NAME,
            avatar_url=public_style.PUBLIC_AVATAR,
            webhook_url_override=url,
            allowed_mentions={"parse": ["roles"]} if mention else None,
            public=True,
        )
    )
    if not message_id:
        logger.error("Échec de l'envoi du digest public (retry au prochain cycle)")
        # Le wrapper `executer_module` note « ok » quand un module renvoie
        # simplement False. Sans cette note explicite, un échec d'envoi du
        # digest restait invisible dans #logs (retour 15/11). Le superviseur
        # programme alors son retry automatique et alerte le salon privé.
        try:
            superviseur.noter_execution(ETAT_MODULE, "echec")
        except Exception:
            logger.exception("Signalement superviseur du digest impossible")
        return False

    _marquer_envoye(semaine)
    logger.info("Digest public %s envoyé (%d ligne(s))", semaine, len(lignes))
    return True
