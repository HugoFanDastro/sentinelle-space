"""
📡 SENTINELLE SPATIALE — Diffusion TEMPS RÉEL vers le serveur communautaire
(05/11/2026)

Le digest du dimanche ne suffit pas : les salons publics doivent recevoir
les événements au fil de l'eau. Ce module est un **second consommateur** de
`posted_messages` — il ne rappelle AUCUNE API externe, il relit la trace des
envois du serveur privé.

Regroupement (demande 05/11) : cosmos violent, exoplanètes, aurores et
géocroiseurs partagent le salon `detections` ; les tempêtes géomagnétiques
(Kp ≥ 7, seules retenues par le seuil public) vont dans `alertes`. Le
salon `transits` disparaît : seuls Mercure et Vénus sont relayés (dans
`alertes`), les passages ISS/Tiangong sont ignorés. Le routage est
centralisé dans `salon_public()`.

Pourquoi un curseur : le payload Discord n'est pas stocké en BDD. On
reconstruit un embed public à partir de l'événement (`titre`, `description`,
`donnees_brutes`), volontairement plus concis que le privé. Le curseur
`dernier_id` garantit qu'un message n'est diffusé qu'une fois, même après
un redémarrage — et **chaque déploiement est un redémarrage**.

Règles :

  - premier passage : on s'amorce sur la FIN de l'historique (jamais de
    rejeu de tout le passé), sauf rattrapage des trois comètes les plus
    brillantes déjà privées et sans carte publique ;
  - seuls `1j`, `T-15min`, `report` et `resultat` d'un lancement sortent
    (pas T-7j : le public suit le compte à rebours jusqu'au tir) ;
  - les LANCEMENTS MAJEURS (Starship, équipage, Lune, télescopes,
    exploration lointaine) vont dans `alertes` ; les tirs ordinaires
    restent dans `lancements` ;
  - les seuils PUBLICS de `diffusion_publique` s'appliquent (Kp ≥ 7,
    < 0,3 LD, mag ≤ 6,5) ;
  - VISUELS : un lancement reprend la PHOTO LL2 en grande image et
    l'écusson de mission en vignette, comme le privé — les deux URL sont
    déjà dans `donnees_brutes`, donc ZÉRO appel API supplémentaire ;
  - DÉTAILS : les lancements majeurs reprennent toute la description
    traduite, en un ou deux champs selon sa longueur ; les autres gardent
    le résumé court. Le texte vient du CACHE du privé
    (`get_cached_translation`) — zéro appel Gemini supplémentaire ;
  - RATTRAPAGE COMÈTES : une comète détectée avant l'amorçage du curseur
    public (ou avant l'élargissement du seuil) n'est pas perdue. On relit
    les événements récents et on publie les trois plus brillantes qui
    n'ont encore aucune trace publique ; la trace rend l'opération
    idempotente ;
  - échec d'envoi → on s'arrête et on réessaiera au cycle suivant, sans
    perdre le message.
"""

import asyncio
import json
import logging
import random
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.libelles_evenements import titre_evenement_lisible
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.core.roles_publics import mention_role
from sentinelle.core.rss_extract import EXTRAIT_PREFIX, extraire_extrait, lien_source
from sentinelle.modules.diffusion_publique import (
    CATEGORIES_EXCLUES,
    _classe_eruption,
    _donnees,
    _nombre,
    _passe_le_seuil,
    _trace_publique,
    _transit_important,
)
from sentinelle.modules.exoplanetes.exoplanetes_service import score_exoplanete
from sentinelle.modules.lancements.launch_service import decouper_description
from sentinelle.modules.lancements.translation_service import get_cached_translation
from sentinelle.modules.meteores.meteores_service import _nuit_du_pic
from sentinelle.modules.missions.missions_catalogue import contexte_mission
from sentinelle.utils.time_utils import formater_ecart_horaire, vers_paris

logger = logging.getLogger(__name__)

ETAT_MODULE = "diffusion_temps_reel"

#: Marqueur des rejeux manuels APOD (date -> ID du message public).
#: Volontairement séparé du curseur : un rejeu ne doit ni le faire reculer
#: ni le faire avancer, sinon le flux normal sauterait des messages.
ETAT_REJEU_APOD = "diffusion_apod_rejoue"

#: Sous-catégorie des prévisions Space-Track : elle reste PRIVÉE pour
#: l'instant (demande du 22/11), même si sa catégorie parente
#: `geocroiseurs` est diffusée pour les approches d'astéroïdes.
SOUS_CATEGORIE_RENTREE = "rentree_atmospherique"


def _est_rentree_atmospherique(message: dict) -> bool:
    """Vrai pour une carte de rentrée atmosphérique Space-Track.

    Le titre sert de repli pour les événements créés avant l'ajout de la
    sous-catégorie : aucune rentrée ne doit repartir en public par accident.
    """
    sous_categorie = str(message.get("sous_categorie") or "").strip().lower()
    titre = str(message.get("titre") or "").strip()
    return (
        sous_categorie == SOUS_CATEGORIE_RENTREE
        or titre.startswith("Rentrée atmosphérique")
    )


#: Catégories sources diffusées en temps réel (les transverses recap/alertes
#: exclues). Plusieurs peuvent partager le même salon public.
CATEGORIES_PUBLIQUES = {
    "lancements", "eclipses", "aurores", "meteores", "cometes",
    "geocroiseurs", "exoplanetes", "cosmos_violent", "missions", "transits",
    "apod",
}
#: Salon fourre-tout des quatre catégories regroupées le 05/11.
SALON_DETECTIONS = "detections"
#: Catégories qui n'ont plus de salon dédié.
CATEGORIES_REGROUPEES = {"cosmos_violent", "exoplanetes", "geocroiseurs"}
#: Paliers de lancement retenus : J-1, T-15min, report, résultat.
#: Retour 09/11 : le public doit voir le T-15 et son bandeau « ALERTE
#: T-15 MIN », comme le privé — ce n'est plus réservé au direct.
PALIERS_LANCEMENT = {"1j", "T-15min", "report", "resultat"}
#: Météores : seul le palier « matin » est public (demande 16/11).
PALIER_METEORES_PUBLIC = "matin"

#: Comètes déjà annoncées dans le privé mais jamais copiées sur le public
#: (curseur amorcé après leur détection, ou ancien seuil 6,5). On rattrape
#: les trois plus brillantes, une seule fois grâce à la trace publique.
MAX_COMETES_RATTRAPAGE = 3

#: Types de mission LL2 qui méritent #alertes même sans mot-clé dans le
#: titre : équipage, Lune, astrophysique (télescopes) et exploration.
TYPES_LANCEMENTS_IMPORTANTS = {
    "crewed mission",
    "human exploration",
    "lunar science",
    "astrophysics science",
    "planetary science",
    "space science",
    "heliophysics science",
}

#: Demandes 13/11 : les gros lancements ne doivent plus se perdre dans le
#: fil #lancements. On reconnaît les programmes à forte portée (Starship,
#: équipage, Lune, télescopes spatiaux) et les grandes missions
#: d'exploration lointaine. Les tirs commerciaux, Starlink, cargo et
#: observations de la Terre restent dans #lancements.
MOTS_CLES_LANCEMENTS_IMPORTANTS = (
    # Starship
    "starship", "super heavy",
    # Équipage
    "crew", "crewed", "human spaceflight", "equipage", "habite",
    "habitee", "habitees", "astronaut", "astronauts", "astronaute",
    "astronautes", "soyuz", "soyouz", "starliner", "orion",
    "shenzhou", "axiom mission", "polaris dawn",
    # Lune
    "lunar", "lunaire", "lunaires", "lune", "moon", "artemis",
    "gateway", "clps", "hls", "human landing", "chandrayaan",
    "chang e", "luna", "blue ghost", "ispace", "hakuto",
    "intuitive machines", "astrobotic",
    # Télescopes et observatoires spatiaux
    "telescope", "telescopes", "observatory", "observatories",
    "observatoire", "jwst", "james webb", "webb", "hubble", "roman",
    "nancy grace", "euclid", "tess", "spitzer", "chandra", "xmm",
    "gaia", "spektr", "wfirst", "sofia", "cheops", "ariel", "plato",
    "athena", "lynx", "habex",
    # Exploration lointaine (Mars, Vénus, géantes, petits corps…)
    "mars", "martian", "venus", "jupiter", "europa", "titan",
    "enceladus", "saturn", "mercury", "asteroid", "asteroide",
    "asteroides", "comet", "comete", "cometes", "interplanetary",
    "interplanetaire", "deep space", "espace lointain", "sample return",
    "retour d echantillons", "psyche", "dragonfly", "juice", "clipper",
    "new horizons", "voyager", "parker solar probe", "solar orbiter",
    "bepi colombo", "exomars", "osiris", "hayabusa",
)


def _sans_accents(texte) -> str:
    """Texte ASCII pour comparer « lunaire » et « lunaire » sans piège."""
    return (
        unicodedata.normalize("NFKD", str(texte or ""))
        .encode("ascii", "ignore")
        .decode("ascii")
    )


def _lancement_important(message: dict) -> bool:
    """Un lancement à forte portée doit aller dans #alertes.

    Le type LL2 suffit souvent (Crewed Mission, Lunar Science,
    Astrophysics Science…), mais il est parfois absent ou générique : on
    regarde alors le nom de la mission, la charge utile, le lanceur et le
    titre. Le filtre opérateur public reste appliqué AVANT, donc un tir
    important d'un opérateur non retenu ne part toujours pas.
    """
    donnees = _donnees(message)
    type_mission = _normaliser_texte(_sans_accents(donnees.get("mission_type")))
    if type_mission in TYPES_LANCEMENTS_IMPORTANTS:
        return True

    morceaux = (
        message.get("titre"),
        donnees.get("mission_name"),
        donnees.get("payload"),
        donnees.get("rocket"),
        donnees.get("mission_description"),
        donnees.get("orbit"),
    )
    texte = _normaliser_texte(
        _sans_accents(" ".join(str(m) for m in morceaux if m))
    )
    if not texte:
        return False
    return any(
        re.search(rf"\b{re.escape(mot)}\b", texte)
        for mot in MOTS_CLES_LANCEMENTS_IMPORTANTS
    )


#: Suggestion du 18/11 : une actualité de mission qui n'arrive qu'une fois
#: dans une vie ne doit pas se perdre dans le fil #missions. Règles STRICTES
#: et explicites, appliquées uniquement aux missions : on ne déplace pas
#: les alertes SN/géocroiseurs validées dans #detections.
REGLES_EXCEPTIONNELLES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:voyager\s*1|voyager\s*2)\b.{0,140}"
            r"\b(?:one[- ]light[- ]day|journee[- ]lumiere)\b"
            r"|\b(?:one[- ]light[- ]day|journee[- ]lumiere)\b.{0,140}"
            r"\b(?:voyager\s*1|voyager\s*2)\b",
            re.I,
        ),
        "Une sonde atteint une journée-lumière",
    ),
    (
        re.compile(
            r"\b(?:premiere|premier|first)\b.{0,70}"
            r"\b(?:image|photo|survol|flyby|atterrissage|landing|"
            r"echantillon|sample)\b",
            re.I,
        ),
        "Une première historique",
    ),
    (
        re.compile(
            r"\b(?:record|historique|historic|once[- ]in[- ]a[- ]lifetime|"
            r"jamais vu|inedit)\b",
            re.I,
        ),
        "Un événement historique",
    ),
    (
        re.compile(r"\b(?:interstellar|interstellaire)\b", re.I),
        "Un objet interstellaire",
    ),
)


def _texte_evenement(message: dict) -> str:
    """Titre, description et blocs RSS, normalisés pour les règles."""
    donnees = _donnees(message)
    morceaux = [message.get("titre"), message.get("description")]
    for bloc in donnees.get("blocs") or []:
        if isinstance(bloc, dict):
            morceaux.extend(
                [bloc.get("titre"), bloc.get("resume"), bloc.get("description")]
            )
    return _normaliser_texte(
        _sans_accents(" ".join(str(m) for m in morceaux if m))
    )


def raison_evenement_exceptionnel(message: dict) -> str | None:
    """Raison courte si une actualité de mission est réellement rare.

    Retour 18/11 : la suggestion cite Voyager 1 atteignant une
    journée-lumière. On ne veut ni rater ce genre d'événement, ni envoyer
    toutes les actualités de mission dans #alertes : seules les règles
    ci-dessus déclenchent, et seulement pour la catégorie `missions`.
    """
    if message.get("categorie") != "missions":
        return None
    texte = _texte_evenement(message)
    for motif, raison in REGLES_EXCEPTIONNELLES:
        if motif.search(texte):
            return raison
    return None


def _est_evenement_exceptionnel(message: dict) -> bool:
    return raison_evenement_exceptionnel(message) is not None

#: Bandeau d'alerte public : (emoji, libellé, explication courte).
#: Il est rendu en gras, en toute première ligne de la description, pour
#: que le lecteur sache immédiatement s'il lit un J-1, un T-15, un report
#: ou un résultat — et non une fiche de lancement indifférenciée.
BANDEAUX_PALIERS_PUBLICS: dict[str, tuple[str, str, str]] = {
    "7j": ("📅", "ALERTE J-7", "Décollage dans 7 jours."),
    "1j": ("⏰", "ALERTE J-1", "Décollage dans 24 heures."),
    "H-1": ("⏰", "ALERTE H-1", "L'événement commence dans une heure."),
    "T-15min": ("🚨", "ALERTE T-15 MIN", "Décollage dans 15 minutes."),
    "report": ("⏩", "REPORT", "L'horaire du tir a changé."),
    "resultat": ("🏁", "RÉSULTAT", "Le tir est terminé."),
}

#: Mêmes codes couleur que le privé pour les messages « à part » :
#: T-15min en rouge urgence, report en jaune. Les autres paliers gardent
#: la couleur de la catégorie.
COULEURS_PALIERS_PUBLICS = dict(public_style.PALIER_COLORS)
#: Champs de `donnees_brutes` qui n'ont aucun sens pour un lecteur public.
CHAMPS_IGNORES = {"ref_id", "pic_utc", "source", "external_id", "tle_age_j", "dist"}
MAX_CHAMPS = 5

_IDENTITES_PRIVEES = None


def _auteur_prive(categorie: str, sous_categorie: str | None) -> str | None:
    """Nom d'auteur du privé (ex. « ☄️ Pluie majeure »), ou None.

    Le privé a une identité par sous-catégorie (`IdentityManager`). On la
    réutilise pour que la carte publique ait le même en-tête que le privé ;
    si la config est indisponible, `public_style` garde son label éditorial.
    """
    global _IDENTITES_PRIVEES
    try:
        if _IDENTITES_PRIVEES is None:
            from sentinelle.core.identity import IdentityManager
            _IDENTITES_PRIVEES = IdentityManager()
        if categorie.upper() not in _IDENTITES_PRIVEES.categories:
            return None
        if sous_categorie:
            ident = _IDENTITES_PRIVEES.get_sub_category(categorie, sous_categorie)
        else:
            ident = _IDENTITES_PRIVEES.get_category(categorie)
        return ident.name if ident and ident.name else None
    except Exception:
        return None


def curseur() -> int:
    """Dernier id diffusé, ou -1 si le module n'a jamais tourné."""
    etat = db.charger_state(ETAT_MODULE)
    if not etat:
        return -1
    return int((etat.get("donnees_etat") or {}).get("dernier_id", -1))


def _marquer(dernier_id: int) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=str(dernier_id),
        donnees_etat={"dernier_id": int(dernier_id)},
    )


def _rejeux_apod() -> dict[str, str]:
    """Dates APOD déjà rejouées manuellement, avec leur message public."""
    etat = db.charger_state(ETAT_REJEU_APOD) or {}
    dates = (etat.get("donnees_etat") or {}).get("dates") or {}
    return {str(cle): str(valeur) for cle, valeur in dates.items()}


def _marquer_rejeu_apod(date: str, message_id: str) -> None:
    """Marque une date rejouée sans toucher au curseur du flux normal."""
    dates = _rejeux_apod()
    dates[str(date)] = str(message_id)
    db.sauvegarder_state(
        module=ETAT_REJEU_APOD,
        dernier_id_traite=str(message_id),
        donnees_etat={"dates": dates},
    )


def _resume_depuis_description_prive(description: str | None) -> str | None:
    """Extrait le résumé d'une carte APOD privée, sans son gabarit.

    Le post privé contient le bandeau « SIGNAL DÉTECTÉ », le lien article
    et des séparateurs. Le public garde seulement le texte français ; le
    lien et l'image sont reconstruits depuis l'événement. Aucun appel
    NASA/Gemini : on ne lit que l'embed déjà posté.
    """
    if not description:
        return None
    lignes: list[str] = []
    for brute in str(description).splitlines():
        ligne = brute.strip()
        if ligne.startswith("📡 SIGNAL DÉTECTÉ"):
            continue
        if ligne.startswith("🔗 [Article NASA APOD]"):
            continue
        if ligne.startswith("[▶ Voir la vidéo]"):
            continue
        if ligne and set(ligne) <= {"━"}:
            continue
        lignes.append(ligne)
    texte = re.sub(r"\n{3,}", "\n\n", "\n".join(lignes)).strip()
    return texte or None


def _resume_depuis_post_prive(event_id: int) -> str | None:
    """Résumé français lu dans le message APOD privé déjà envoyé.

    L'APOD du 18/11 a été posté avant l'archivage de `summary_fr`. Son
    embed privé contient pourtant déjà la traduction : on le relit via
    l'API du webhook qui l'a posté (pas de téléchargement d'image, pas
    d'appel NASA/Gemini).
    """
    traces = db.get_messages_par_event(event_id)
    trace = next(
        (t for t in traces
         if t.get("palier") == "apod" and t.get("message_id_discord")),
        None,
    )
    if trace is None:
        trace = next(
            (t for t in traces
             if t.get("webhook_utilise") == "apod"
             and t.get("message_id_discord")),
            None,
        )
    if trace is None:
        return None
    webhook = config.get_webhook("apod")
    if not webhook:
        return None
    # G02-B3 : après une rotation, le webhook courant ne peut plus relire un
    # message publié par l'ancien. `lire_message` tente le webhook puis le
    # bot (lecture seule) — aucun appel NASA/Gemini, aucun téléchargement.
    try:
        donnees = asyncio.run(continuite.lire_message(
            str(trace["message_id_discord"]), webhook,
        ))
    except Exception as exc:  # réseau, JSON, etc. — jamais bloquant
        logger.warning(
            "Rejeu APOD : lecture du post privé impossible (%s)",
            type(exc).__name__,
        )
        return None
    if not donnees:
        logger.warning(
            "Rejeu APOD : post privé illisible (ancien webhook, bot "
            "indisponible ou message supprimé)"
        )
        return None
    for embed in donnees.get("embeds") or []:
        resume = _resume_depuis_description_prive(embed.get("description"))
        if resume:
            return resume
    return None


def _event_apod_par_date(date: str) -> dict | None:
    """Événement APOD d'une date, borné aux 60 derniers événements."""
    for event in db.get_events_recents("apod", 60):
        if str(event.get("date_evenement") or "")[:10] == date:
            return event
    return None


def _public_apod_existe(event_id: int) -> bool:
    """Vrai si cet APOD a déjà une trace publique (idempotence)."""
    return any(
        t.get("palier") == "public:apod"
        or t.get("webhook_utilise") == "public:apod"
        for t in db.get_messages_par_event(event_id)
    )


def rejouer_apod_public(date: str, dry_run: bool = False) -> int:
    """Rejoue UN SEUL APOD vers #apod, depuis le post privé existant.

    Sert au rattrapage manuel : `--once diffusion_temps_reel --date
    YYYY-MM-DD`. Le résumé français est repris de `donnees_brutes` ou, à
    défaut, de l'embed privé déjà posté. Aucun appel NASA/Gemini et aucun
    téléchargement d'image : l'URL directe est déjà en base.

    Idempotence à deux niveaux : trace `public:apod` sur l'événement et
    marqueur `diffusion_apod_rejoue` par date. Un second passage ne renvoie
    rien et ne déplace pas le curseur du flux normal.
    """
    date = str(date or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        logger.warning("Rejeu APOD public : date invalide %r", date)
        return 0

    event = _event_apod_par_date(date)
    if event is None:
        logger.warning("Rejeu APOD public : aucun événement pour %s", date)
        return 0

    event_id = int(event["id"])
    if _public_apod_existe(event_id) or date in _rejeux_apod():
        logger.info(
            "Rejeu APOD public %s : déjà publié — aucun doublon", date
        )
        return 0

    donnees = dict(_donnees(event))
    resume = _propre(donnees.get("summary_fr"))
    if not resume:
        resume = _resume_depuis_post_prive(event_id)
        if not resume:
            logger.warning(
                "Rejeu APOD public %s : résumé français introuvable "
                "dans le post privé", date,
            )
            return 0
        donnees["summary_fr"] = resume
        if not dry_run:
            db.maj_event(event_id, donnees_brutes=donnees)

    message = {
        **event,
        "palier": "apod",
        "donnees_brutes": donnees,
    }
    mention = mention_role("apod")
    try:
        embed = _embed_public(message, mention=mention)
    except Exception as exc:
        logger.exception("Rejeu APOD public %s : carte impossible", date)
        return 0

    if dry_run:
        logger.info("[DRY-RUN] Rejeu APOD public %s → %s", date, embed.get("title"))
        return 1

    url = config.get_webhook_public("apod")
    if not url:
        logger.warning("Rejeu APOD public : webhook public apod absent")
        return 0

    message_id = asyncio.run(
        discord_sender.send_embed(
            "apod",
            embed,
            username=public_style.PUBLIC_NAME,
            avatar_url=public_style.PUBLIC_AVATAR,
            webhook_url_override=url,
            allowed_mentions={"parse": ["roles"]} if mention else None,
            public=True,
        )
    )
    if not message_id:
        logger.error(
            "Rejeu APOD public %s : envoi refusé — rien marqué", date
        )
        return 0

    db.enregistrer_message_discord(
        event_id, "public:apod", message_id, "public:apod"
    )
    _marquer_rejeu_apod(date, message_id)
    logger.info(
        "Rejeu APOD public %s : message %s publié", date, message_id
    )
    return 1


def salon_public(message: dict) -> str | None:
    """Salon public d'un message (routage du regroupement 05/11).

    - `aurores` AVEC un `pic_kp` (tempête géomagnétique) → `alertes` ;
    - `aurores` sans `pic_kp` (éruption solaire) → `detections` ;
    - cosmos violent / exoplanètes / géocroiseurs → `detections` ;
    - `transits` : Mercure/Vénus → `alertes`, les autres → `None` (ignorés) ;
    - `lancements` importants (Starship, équipage, Lune, télescopes,
      exploration lointaine) → `alertes` ; les autres → `lancements` ;
    - les autres catégories gardent leur salon.

    Le seuil public (Kp ≥ 7, Mercure/Vénus seuls, opérateurs retenus) est
    appliqué AVANT, donc `alertes` ne reçoit que les gros événements, comme
    demandé.
    """
    categorie = message.get("categorie")
    if categorie == "aurores":
        donnees = _donnees(message)
        if donnees.get("pic_kp") is not None or donnees.get("type") == "kp":
            return "alertes"
        return SALON_DETECTIONS
    if categorie == "transits":
        return "alertes" if _transit_important(message) else None
    if categorie == "lancements":
        return "alertes" if _lancement_important(message) else "lancements"
    if categorie == "missions" and _est_evenement_exceptionnel(message):
        # Suggestion 18/11 : Voyager 1 / première historique → #alertes,
        # avec un bandeau dédié dans la carte. Les autres missions restent
        # dans #missions.
        return "alertes"
    if categorie in CATEGORIES_REGROUPEES:
        return SALON_DETECTIONS
    return categorie


#: Champs publics par catégorie : (clé BDD, étiquette FRANÇAISE).
#: Retour utilisateur du 07/11 : « c'est MOCHE » — les embeds publics
#: affichaient les clés brutes de la base, en anglais (« Launch site »,
#: « Mission name ») et des valeurs de remplissage (« Unknown Payload »,
#: « Details TBD. »). L'ordre de la table est l'ordre d'affichage.
CHAMPS_PUBLICS: dict[str, tuple[tuple[str, str], ...]] = {
    "lancements": (
        ("rocket", "Lanceur"),
        ("operator", "Opérateur"),
        ("launch_site", "Site"),
        ("orbit", "Orbite"),
        ("net_utc", "Décollage"),
    ),
    "eclipses": (
        ("type_eclipse", "Type"),
        ("pic_utc", "Maximum"),
        ("zones", "Visibilité"),
    ),
    "meteores": (
        ("pic_utc", "📅 Nuit du pic"),
        ("zhr", "💫 Météores/heure"),
        ("phase_lune", "🌙 Lune"),
        ("heure_optimale", "⏰ Heure optimale"),
        ("parent", "☄️ Corps parent"),
    ),
    "cometes": (
        ("magnitude", "Magnitude"),
        ("distance_terre_ua", "Distance à la Terre"),
        ("distance_soleil_ua", "Distance au Soleil"),
        ("perihelie", "Périhélie"),
        ("periode", "Période"),
    ),
    "geocroiseurs": (
        ("distance_ld", "Distance (LD)"),
        ("taille", "Taille estimée"),
        ("vitesse", "Vitesse"),
        ("classe", "Classe"),
        ("incertitude", "Incertitude"),
    ),
    "aurores": (("type", "Phénomène"),),
    "transits": (
        ("planete", "Planète"),
        ("pic_utc", "Passage"),
        ("duree_h", "Durée"),
    ),
}

#: Éruptions : ce que le public peut comprendre (retours 07/11). La CLASSE
#: suffit — le flux brut ne parle à personne. Fréquences NOAA (échelle R) :
#: ~2 000 éruptions M et ~175 X par cycle solaire de 11 ans, dont ~8 X10.
CLASSES_ERUPTION_PUBLIQUES: dict[str, tuple[str, str, str]] = {
    # lettre : (qualificatif, échelle relative, rareté)
    "X": (
        "majeure",
        "10 fois plus puissante qu'une éruption M",
        "Rarissime : environ 175 éruptions X par cycle solaire de 11 ans, "
        "et 8 seulement atteignent X10.",
    ),
    "M": (
        "modérée",
        "10 fois plus puissante qu'une éruption C",
        "Ce genre d'éruption n'arrive qu'environ 2 000 fois tous les 11 ans "
        "(= un cycle solaire), soit environ 182 fois par an.",
    ),
    "C": (
        "ordinaire",
        "10 fois plus puissante qu'une éruption B",
        "Des milliers par cycle : trop courantes pour être relayées sur le public.",
    ),
}

#: Retour 12/11 : les cartes temps réel reprennent la grammaire du privé
#: (`core/embed_builder.py`) — auteur de sous-catégorie, titre majuscules,
#: barre + bandeau SIGNAL, champs à emojis. L'ancienne accroche éditoriale
#: (« Levez les yeux cette nuit. ») est supprimée : elle occupait le début
#: de chaque carte sans rien dire de l'événement.

#: Faits « cosmos violent » indexés par TYPE de phénomène. Retour 18/11 :
#: une nova V488 Sge recevait au hasard un fait sur les sursauts gamma —
#: vrai, mais hors sujet. Le fait doit correspondre à ce que le lecteur
#: voit dans le titre (nova, supernova, GRB, TDE, ondes gravitationnelles).
FAITS_COSMOS: dict[str, str] = {
    "atel": (
        "Ces alertes ATel circulent en quelques heures pour que d'autres "
        "observatoires braquent leurs télescopes sur l'objet."
    ),
    "supernova": (
        "Une supernova peut briller brièvement comme une galaxie entière et "
        "disperser des éléments lourds dans l'espace."
    ),
    "grb": (
        "Les sursauts gamma sont parmi les phénomènes les plus énergétiques "
        "de l'Univers ; ils durent de quelques millisecondes à plusieurs minutes."
    ),
    "tde": (
        "Un événement de perturbation par effet de marée se produit quand un "
        "trou noir déchire une étoile qui passe trop près."
    ),
    "gw": (
        "Les ondes gravitationnelles ont été détectées pour la première fois "
        "en 2015 par LIGO."
    ),
    "kilonova": (
        "Une kilonova suit la fusion de deux étoiles à neutrons et fabrique "
        "des éléments lourds comme l'or et le platine."
    ),
    "trou_noir": (
        "Un trou noir stellaire naît de l'effondrement d'une étoile massive ; "
        "les trous noirs supermassifs occupent le cœur des galaxies."
    ),
    "nova": (
        "Une nova est une explosion thermonucléaire à la surface d'une naine "
        "blanche, pas la mort complète de l'étoile."
    ),
    "magnetar": (
        "Les magnétars sont des étoiles à neutrons dotées d'un champ "
        "magnétique extraordinairement intense."
    ),
    "multimessager": (
        "L'astronomie multi-messagers combine lumière, neutrinos et ondes "
        "gravitationnelles pour comprendre un même événement."
    ),
}

#: Le « 💡 À savoir » est pioché au hasard dans une liste par catégorie.
#: Une seule info par message, mais assez de réserve pour que deux cartes
#: successives ne répètent pas la même phrase. Toutes les entrées sont
#: vérifiées : pas de chiffre inventé.
SAVOIRS_PUBLICS: dict[str, tuple[str, ...]] = {
    "lancements": (
        "Les fenêtres de tir dépendent de la météo et du trafic orbital : "
        "un décollage peut être reporté jusqu'à la dernière minute.",
        "Une fusée doit atteindre environ 28 000 km/h pour rester en orbite "
        "basse autour de la Terre.",
        "Les propergols cryogéniques — oxygène et hydrogène liquides — "
        "doivent rester à des températures extrêmes jusqu'au décollage.",
        "Un lancement vers l'est profite de la rotation de la Terre : la "
        "planète tourne déjà à près de 1 670 km/h à l'équateur.",
        "Le retour d'un étage réutilisable se fait par une rentrée contrôlée "
        "puis un atterrissage propulsif très précis.",
        "Un report peut venir de la météo, d'un bateau dans la zone de "
        "retombée ou d'un capteur qui demande une vérification.",
        "La coiffe protège le satellite pendant la traversée des couches "
        "denses de l'atmosphère, puis se sépare.",
        "Plusieurs petits satellites peuvent partager un même lanceur grâce "
        "à un adaptateur de charges utiles multiples.",
        "Une fusée consomme l'essentiel de son carburant dans les premières "
        "minutes du vol, pour arracher sa charge à la gravité.",
        "La vitesse de libération de la Terre est d'environ 40 000 km/h ; "
        "rester en orbite demande moins d'énergie que partir vers Mars.",
    ),
    "eclipses": (
        "Ne regardez jamais une éclipse de Soleil sans filtre certifié ; "
        "une éclipse de Lune se regarde à l'œil nu.",
        "Une éclipse solaire ne peut avoir lieu qu'à la nouvelle Lune ; "
        "une éclipse lunaire, à la pleine Lune.",
        "La bande de totalité d'une éclipse solaire ne mesure souvent que "
        "quelques dizaines à quelques centaines de kilomètres.",
        "Pendant une éclipse solaire totale, la température peut baisser de "
        "quelques degrés en quelques minutes.",
        "La couronne solaire, visible pendant la totalité, est bien plus "
        "chaude que la surface du Soleil.",
        "Si la Lune devient rouge pendant une éclipse lunaire, c'est "
        "l'atmosphère terrestre qui dévie la lumière rouge vers elle.",
        "Les éclipses ne se produisent pas chaque mois : l'orbite de la Lune "
        "est inclinée d'environ 5 degrés par rapport à celle de la Terre.",
        "Le cycle de Saros (~18 ans) fait revenir des éclipses très "
        "semblables, avec un décalage de quelques heures.",
        "Une totalité solaire dure au maximum environ 7 minutes ; une "
        "totalité lunaire peut dépasser une heure.",
        "Certains animaux réagissent à la brusque tombée de la nuit pendant "
        "une éclipse totale.",
    ),
    "aurores": (
        "Une tempête géomagnétique assez forte peut parfois rendre les "
        "aurores visibles depuis des latitudes inhabituellement basses, "
        "sans garantie depuis un site précis.",
        "Les aurores naissent de particules solaires chargées qui entrent "
        "en collision avec l'atmosphère et la font briller.",
        "Le vert vient surtout de l'oxygène vers 100 à 300 km d'altitude ; "
        "le rouge vient de l'oxygène plus haut, le bleu de l'azote.",
        "Jupiter et Saturne ont aussi des aurores, visibles dans "
        "l'ultraviolet et l'infrarouge.",
        "Le meilleur moment se situe souvent autour de minuit, loin des "
        "lumières, en regardant vers le nord.",
        "L'indice Kp va de 0 à 9 : à partir de 7, on parle de tempête "
        "géomagnétique forte.",
        "L'activité solaire suit un cycle d'environ 11 ans, avec un maximum "
        "et un minimum bien marqués.",
        "Les astronautes de la Station spatiale internationale peuvent voir "
        "les aurores depuis l'orbite.",
        "Un appareil photo en pose longue capte souvent des aurores plus "
        "pâles que l'œil nu.",
        "L'ovale auroral n'est pas un anneau fixe : il se déforme et descend "
        "vers le sud quand la tempête forcit.",
    ),
    "meteores": (
        "Comptez vingt minutes dans le noir pour que vos yeux s'habituent, "
        "et éloignez-vous des lumières de la ville.",
        "La plupart des météores sont des grains de poussière, parfois de la "
        "taille d'un petit caillou — pas des étoiles qui tombent.",
        "Les Perséides culminent en août, les Géminides en décembre et les "
        "Léonides en novembre.",
        "Le ZHR est le nombre théorique de météores par heure sous un ciel "
        "parfaitement noir ; le chiffre réel est souvent plus bas.",
        "Une pluie de météores se produit quand la Terre traverse les "
        "poussières laissées par une comète.",
        "Un bolide plus brillant que Vénus peut laisser une traînée "
        "lumineuse visible plusieurs secondes.",
        "Après minuit, la Terre tourne face au flux de poussières : le "
        "nombre de météores augmente souvent.",
        "La Lune peut noyer les météores les plus faibles : choisissez une "
        "nuit sans clair de Lune quand c'est possible.",
        "Un météoroïde qui atteint le sol s'appelle une météorite ; la "
        "plupart brûlent avant.",
        "Certaines pluies connaissent des sursauts spectaculaires, comme les "
        "fameuses tempêtes de Léonides du XIXe siècle.",
    ),
    "cometes": (
        "Une comète devient visible à l'œil nu vers la magnitude 6 ; en "
        "dessous, il faut des jumelles ou un télescope.",
        "Le noyau est un mélange de glace et de roche ; la coma est le nuage "
        "de gaz et de poussière qui l'entoure.",
        "La queue d'une comète pointe toujours à l'opposé du Soleil, à cause "
        "du vent solaire et de la pression de radiation.",
        "Les queues peuvent mesurer des millions de kilomètres tout en "
        "restant extrêmement peu denses.",
        "Une comète à courte période revient en moins de 200 ans ; une comète "
        "à longue période peut venir du nuage de Oort.",
        "Les poussières d'une comète peuvent produire une pluie de météores "
        "quand la Terre traverse leur orbite.",
        "La comète de Halley revient tous les 76 ans environ : passée en "
        "1986, elle reviendra en 2061.",
        "1 UA — unité astronomique — vaut environ 149,6 millions de km, la "
        "distance moyenne Terre-Soleil.",
        "La luminosité d'une comète est difficile à prévoir : elle peut "
        "connaître des sursauts inattendus.",
        "Deux visiteurs interstellaires ont été identifiés : 1I/ʻOumuamua "
        "et 2I/Borisov.",
    ),
    "geocroiseurs": (
        "1 LD = 384 400 km, la distance moyenne Terre-Lune : plus le chiffre "
        "est petit, plus l'objet passe près.",
        "La grande majorité des géocroiseurs sont petits ; les impacts "
        "majeurs restent heureusement très rares.",
        "Les orbites des objets proches de la Terre sont affinées par des "
        "observations optiques et parfois par radar.",
        "La mission DART de la NASA a percuté Dimorphos en 2022 pour tester "
        "une méthode de déviation d'astéroïde.",
        "En 2013, le bolide de Tcheliabinsk a produit un souffle qui a "
        "brisé des vitres à des kilomètres.",
        "L'impact de Chicxulub, il y a environ 66 millions d'années, est "
        "associé à la disparition des dinosaures non aviens.",
        "Les géocroiseurs se classent souvent en familles Apollo, Amor ou "
        "Aten selon la forme de leur orbite.",
        "Un astéroïde d'environ 1 km pourrait avoir des effets à l'échelle "
        "mondiale ; les plus gros sont majoritairement repérés.",
        "Un passage proche annoncé n'est pas une collision : la distance "
        "est calculée par rapport au centre de la Terre.",
        "Plus un objet est observé longtemps, plus sa trajectoire future "
        "est précise — d'où l'intérêt des alertes précoces.",
    ),
    "exoplanetes": (
        "Plus de 5 000 exoplanètes sont aujourd'hui confirmées, et la liste "
        "s'allonge chaque semaine.",
        "La première exoplanète confirmée autour d'une étoile semblable au "
        "Soleil, 51 Pegasi b, a été annoncée en 1995.",
        "La méthode des transits repère une exoplanète quand elle passe "
        "devant son étoile et fait baisser légèrement sa luminosité.",
        "La méthode des vitesses radiales mesure le petit va-et-vient de "
        "l'étoile causé par la gravité de sa planète.",
        "La zone habitable est la région où l'eau liquide peut exister en "
        "surface : ce n'est pas une preuve de vie.",
        "Certaines exoplanètes orbitent autour de deux étoiles à la fois, "
        "comme Tatooine dans Star Wars.",
        "Les Jupiter chauds sont des géantes gazeuses très proches de leur "
        "étoile : une configuration que les astronomes n'attendaient pas.",
        "Proxima Centauri b, autour de l'étoile la plus proche du Soleil, "
        "se trouve à environ 4,2 années-lumière.",
        "Le système TRAPPIST-1 abrite sept planètes de taille proche de la "
        "Terre, autour d'une petite étoile rouge.",
        "Les biosignatures — indices chimiques de vie — ne sont pas encore "
        "confirmées sur une exoplanète ; les futurs télescopes les cherchent.",
    ),
    "cosmos_violent": tuple(FAITS_COSMOS.values()),
    "transits": (
        "Un transit de Mercure revient tous les 7 à 13 ans ; celui de Vénus "
        "est encore plus rare (le prochain en 2117).",
        "Un transit se produit quand une planète passe entre la Terre et le "
        "Soleil, sans l'occulter complètement.",
        "Les transits de Vénus ont servi à mesurer la distance Terre-Soleil "
        "par triangulation au XVIIIe siècle.",
        "Un transit solaire ne s'observe jamais à l'œil nu : il faut un "
        "filtre solaire certifié.",
        "Un transit de Mercure dure environ 5 heures ; un transit de Vénus "
        "environ 6 heures.",
        "Les transits sont rares car la planète doit passer près d'un nœud "
        "de son orbite au bon moment.",
        "Après le couple 2004-2012, le prochain transit de Vénus aura lieu "
        "en 2117.",
        "La méthode des transits sert aussi à étudier l'atmosphère des "
        "exoplanètes.",
        "Mercure apparaît comme un petit disque sombre : sa taille apparente "
        "est bien plus petite que celle de la Lune.",
        "Les transits de Mercure et de Vénus sont les seuls visibles depuis "
        "la Terre pour des planètes du Système solaire.",
    ),
}


def _type_cosmos(message: dict, donnees: dict) -> str:
    """Type de phénomène « cosmos violent » lu dans le titre et les données.

    Sert à choisir un fait VRAIMENT lié à la carte. « Nova » est testé
    APRÈS « supernova » : sinon le mot « supernova » déclencherait le fait
    nova. Les motifs sont normalisés (sans accents, ponctuation neutralisée).
    """
    sous = str(message.get("sous_categorie") or "").strip().lower()
    texte = _normaliser_texte(
        _sans_accents(
            " ".join(
                str(valeur or "")
                for valeur in (
                    sous,
                    message.get("titre"),
                    donnees.get("titre"),
                    donnees.get("nom"),
                )
            )
        )
    )
    if sous == "gw":
        return "gw"
    if "kilonova" in texte:
        return "kilonova"
    if "magnetar" in texte or "magnetare" in texte:
        return "magnetar"
    if "tidal disruption" in texte or re.search(r"\btde\b", texte):
        return "tde"
    if (
        "sursaut gamma" in texte
        or "gamma ray burst" in texte
        or "gamma-ray burst" in texte
        or re.search(r"\bgrb\b", texte)
    ):
        return "grb"
    if (
        "onde gravitationnelle" in texte
        or "ondes gravitationnelles" in texte
        or "gravitational wave" in texte
        or "ligo" in texte
        or "virgo" in texte
        or re.search(r"\bgw\d", texte)
    ):
        return "gw"
    if "supernova" in texte or sous in {"supernova", "supernovae"}:
        return "supernova"
    if "nova" in texte or sous == "nova":
        return "nova"
    if "trou noir" in texte or "black hole" in texte:
        return "trou_noir"
    if "multi messager" in texte or "multi-messager" in texte:
        return "multimessager"
    return "atel"


def _savoir_public(categorie: str, message: dict | None = None) -> str | None:
    """Une info de la catégorie, tirée au hasard à chaque carte.

    Pour `cosmos_violent`, le fait est choisi selon le TYPE de l'événement
    (nova, supernova, GRB…) au lieu d'être tiré au hasard : retour 18/11,
    une nova recevait un fait sur les sursauts gamma.
    """
    if categorie == "cosmos_violent" and message:
        fait = FAITS_COSMOS.get(_type_cosmos(message, _donnees(message)))
        if fait:
            return fait
    faits = SAVOIRS_PUBLICS.get(str(categorie), ())
    return random.choice(faits) if faits else None

#: Libellés publics des éclipses : la source écrit « SOLAIRE PARTIELLE »
#: en majuscules, ce qui ne veut rien dire dans un salon (audit 07/11).
TYPES_ECLIPSE = {
    "SOLAIRE PARTIELLE": "Éclipse solaire partielle",
    "SOLAIRE TOTALE": "Éclipse solaire totale",
    "SOLAIRE ANNULAIRE": "Éclipse solaire annulaire",
    "SOLAIRE HYBRIDE": "Éclipse solaire hybride",
    "LUNAIRE TOTALE": "Éclipse lunaire totale",
    "LUNAIRE PARTIELLE": "Éclipse lunaire partielle",
    "LUNAIRE PENOMBRALE": "Éclipse lunaire pénombrale",
}

#: Valeurs de remplissage de LL2/NASA : jamais affichées au public.
VALEURS_VIDES = {
    "", "n/a", "na", "none", "null", "unknown", "unknown payload",
    "tbd", "details tbd.", "details tbd", "unknown orbit", "-", "—",
}

#: Traductions ponctuelles de valeurs techniques.
LIBELLES_VALEURS = {
    "flare": "Éruption solaire",
    "kp": "Tempête géomagnétique",
    "cmE": "Éjection de masse coronale",
}


def _propre(valeur) -> str | None:
    """Valeur affichable au public, ou None si elle n'apporte rien.

    Traduit les dates ISO en « 11/11/2026 12:40 (heure de Paris) », les
    booléens en « oui/non », les listes en « a · b · c » — et écarte les
    placeholders (« Unknown », « TBD »).
    """
    if valeur is None:
        return None
    if isinstance(valeur, bool):
        return "oui" if valeur else "non"
    if isinstance(valeur, (list, tuple)):
        morceaux = [m for m in (_propre(v) for v in valeur) if m]
        return " · ".join(morceaux[:5]) or None
    if isinstance(valeur, dict):
        return None
    texte = str(valeur).strip()
    # Bruit de source : préfixe APOD des flux NASA, placeholder de LL2 sur
    # le pas de tir (« Unknown Pad — Rocket Lab LC-1 »).
    texte = re.sub(r"^APOD\s*:\s*", "", texte, flags=re.I)
    texte = re.sub(r"^Unknown (?:Pad|Site)\s*[—-]\s*", "", texte, flags=re.I)
    if texte.lower() in VALEURS_VIDES:
        return None
    # Une description stockée en JSON (liste de noms d'exoplanètes, dict de
    # données) sortait telle quelle : `["K2-62 b", "K2-105 c", …]` dans le
    # salon public (capture 06/11). On la rend lisible, ou on l'écarte.
    if texte[:1] in "[{":
        try:
            charge = json.loads(texte)
        except (TypeError, ValueError):
            pass
        else:
            if isinstance(charge, list):
                morceaux = [
                    str(x) for x in charge if isinstance(x, (str, int, float))
                ]
                return (
                    " · ".join(morceaux[:10])
                    + ("…" if len(morceaux) > 10 else "")
                ) or None
            return None
    if len(texte) >= 16 and texte[4] == "-" and texte[10:11] == "T":
        try:
            instant = datetime.fromisoformat(texte.replace("Z", "+00:00"))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            instant = instant.astimezone(timezone.utc)
        except ValueError:
            pass
        else:
            return vers_paris(instant).strftime("%d/%m/%Y %H:%M (heure de Paris)")
    return LIBELLES_VALEURS.get(texte.lower(), texte)


def _normaliser_texte(valeur) -> str:
    """Texte comparable : accents, ponctuation et casse neutralisés."""
    return " ".join(re.sub(r"[^\w]+", " ", str(valeur or "").casefold()).split())


def _deja_dans_titre(valeur, titre) -> bool:
    """Vrai si la valeur est déjà lisible dans le titre."""
    valeur = _normaliser_texte(valeur)
    return bool(valeur) and valeur in _normaliser_texte(titre)


def _nombre_ld(valeur) -> str | None:
    """« 0,64 LD » ou 0.64 → « 0.64 » ; None si non numérique."""
    texte = re.sub(r"\s*LD$", "", str(valeur or "").strip(), flags=re.I)
    try:
        nombre = float(texte.strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f"{nombre:g}" if nombre > 0 else None


def _distance_ld_exacte(donnees: dict) -> float | None:
    """Distance en LD depuis la valeur BRUTE (UA), sinon le champ formaté.

    `distance_ld` est arrondi à 2 décimales (« 0,30 LD ») : pour le seuil
    strict de 0,3 LD et le niveau « passage exceptionnel », on repart de
    `distance_au` quand il existe (événements depuis le 18/11).
    """
    distance_au = _nombre(donnees.get("distance_au"))
    if distance_au is not None:
        return distance_au / (384_400 / 149_597_870.7)
    nombre = _nombre_ld(donnees.get("distance_ld"))
    return float(nombre) if nombre is not None else None


def _distance_ld_km(valeur) -> str | None:
    """Convertit les distances lunaires en km pour expliciter l'unité."""
    nombre = _nombre_ld(valeur)
    if nombre is None:
        return None
    km = float(nombre) * 384_400
    return f"{km:,.0f} km".replace(",", " ")


def _distance_ua_km(valeur) -> str:
    """« 1.2 » → « 1,2 UA (≈ 180 M km) » — jamais une unité nue."""
    texte = re.sub(r"\s*UA$", "", str(valeur or "").strip(), flags=re.I)
    try:
        nombre = float(texte.strip().replace(",", "."))
    except (TypeError, ValueError):
        return str(valeur)
    ua = f"{nombre:g}".replace(".", ",")
    return f"{ua} UA (≈ {nombre * 149.6:.0f} M km)"


def _est_candidat_scout(donnees: dict) -> bool:
    """Fiche Scout, y compris les anciennes fiches qui n'ont que `proba`."""
    return (
        "fraction_solutions" in donnees
        or (
            "nb_impacteurs" in donnees
            and "total_orbites" in donnees
        )
    )


def _champs_publics(categorie: str, donnees: dict, titre: str = "") -> list[dict]:
    """Champs du gabarit public — jamais une clé technique brute."""
    champs: list[dict] = []

    if categorie == "geocroiseurs" and _est_candidat_scout(donnees):
        # Scout : le public voit la fraction ET son caractère préliminaire,
        # jamais une « probabilité d'impact ». Les anciennes fiches n'ont
        # que `proba` : on le lit comme une fraction, pas comme un score.
        fraction = _nombre(donnees.get("fraction_solutions"))
        if fraction is None:
            fraction = _nombre(donnees.get("proba"))
        nb = _nombre(donnees.get("nb_impacteurs"))
        total = _nombre(donnees.get("total_orbites"))
        coherent = (
            fraction is not None and nb is not None and total
            and 0.0 <= fraction <= 1.0
            and 0 <= nb <= total
            and abs(fraction - (nb / total)) <= 1e-9
        )
        if coherent:
            total_int = int(total)
            if total_int > 0:
                pct = f"{fraction * 100:.1f} %".replace(".", ",")
                champs.append({
                    "name": "Fraction de solutions impactrices",
                    "value": f"{pct} ({int(nb)}/{total_int} solutions échantillonnées)",
                    "inline": False,
                })
        else:
            champs.append({
                "name": "Fraction de solutions impactrices",
                "value": "Non déterminée",
                "inline": False,
            })
        if donnees.get("rating"):
            champs.append({
                "name": "Évaluation qualitative Scout",
                "value": str(donnees["rating"]),
                "inline": True,
            })
        if donnees.get("last_run"):
            champs.append({
                "name": "Dernière actualisation (UTC)",
                "value": str(donnees["last_run"]),
                "inline": True,
            })
        if donnees.get("n_obs") is not None:
            champs.append({
                "name": "Observations",
                "value": str(donnees["n_obs"]),
                "inline": True,
            })
        champs.append({
            "name": "Statut",
            "value": "Candidat non confirmé — données orbitales préliminaires",
            "inline": False,
        })
        champs.append({
            "name": "Source officielle",
            "value": "[Page Scout CNEOS](https://cneos.jpl.nasa.gov/scout/)",
            "inline": False,
        })
        return champs

    if categorie == "missions":
        # Le titre porte déjà la mission ; on montre la SOURCE, son
        # contexte factuel, le jalon et les liens des communiqués.
        blocs = [b for b in (donnees.get("blocs") or []) if isinstance(b, dict)]
        agences = sorted({
            str(bloc.get("agence"))
            for bloc in blocs
            if bloc.get("agence")
        })
        if agences:
            champs.append({"name": "Source", "value": " · ".join(agences), "inline": True})

        nom_mission = donnees.get("mission")
        if not nom_mission and titre:
            nom_mission = titre.split("—", 1)[0].strip()
        contexte = contexte_mission(nom_mission)
        if contexte:
            champs.append({
                "name": "🌍 Mission",
                "value": contexte,
                "inline": False,
            })

        jalons = sorted({
            str(bloc.get("jalon"))
            for bloc in blocs
            if bloc.get("jalon")
        })
        if jalons:
            champs.append({
                "name": "🎯 Jalon",
                "value": " · ".join(jalons),
                "inline": True,
            })

        liens = []
        for bloc in blocs:
            url = lien_source(bloc.get("guid"))
            if url:
                liens.append(f"[{bloc.get('agence') or 'article'}]({url})")
        if liens:
            champs.append({
                "name": "🔗 Source",
                "value": " · ".join(liens[:3]),
                "inline": False,
            })

        if len(blocs) > 1:
            champs.append({
                "name": "Publications regroupées",
                "value": str(len(blocs)),
                "inline": True,
            })
        return champs

    if categorie == "exoplanetes":
        noms = [
            str(p.get("pl_name"))
            for p in (donnees.get("planetes") or [])
            if isinstance(p, dict) and p.get("pl_name")
        ]
        if noms:
            liste = ", ".join(noms[:8]) + ("…" if len(noms) > 8 else "")
            champs.append({
                "name": "Planètes",
                "value": liste,
                "inline": False,
            })
        return champs

    if categorie == "cosmos_violent":
        # La source ne donne qu'un numéro d'ATel et un titre : sans ça, le
        # public recevait un embed NU (titre seul), constaté le 07/11.
        # Retour 12/11 (ATel #18151) : la galaxie hôte (NGC 1433) est
        # stockée dans donnees_brutes par cosmos_violent ; elle est utile
        # au public même quand le titre ne la porte pas.
        hote = _propre(donnees.get("galaxie_hote"))
        if hote:
            champs.append({
                "name": "🌌 Galaxie hôte",
                "value": hote,
                "inline": True,
            })
        # Si le titre porte déjà « ATel 18129 », le champ serait un doublon.
        tel = donnees.get("tel")
        if tel and str(tel) not in str(titre):
            champs.append({
                "name": "Publication",
                "value": f"ATel n° {tel}",
                "inline": True,
            })
        if donnees.get("retracte"):
            champs.append({
                "name": "📊 Statut",
                "value": "Rétracté — ne plus considérer comme candidat actif",
                "inline": False,
            })
        elif donnees.get("gw_confirme"):
            champs.append({
                "name": "📊 Statut",
                "value": "Confirmé GW par GraceDB — pas une publication scientifique",
                "inline": False,
            })
        elif donnees.get("advok"):
            champs.append({
                "name": "📊 Statut",
                "value": "Candidat — suivi EM approuvé (ADVOK), pas une confirmation",
                "inline": False,
            })
        return champs

    for cle, libelle in CHAMPS_PUBLICS.get(categorie, ()):
        valeur = _propre(donnees.get(cle))
        if not valeur:
            continue
        if categorie == "lancements" and cle in ("rocket", "operator"):
            if _deja_dans_titre(valeur, titre):
                continue
        # Une date vague ne s'annonce pas comme un décollage.
        if categorie == "lancements" and cle == "net_utc":
            precision = str(donnees.get("net_precision") or "").upper()
            if precision and precision not in PRECISIONS_FERMES:
                libelle = "Prévu (période)"
        if categorie == "eclipses" and cle == "type_eclipse":
            valeur = TYPES_ECLIPSE.get(valeur.upper(), valeur)
            if _deja_dans_titre(valeur, titre):
                continue
        if categorie == "geocroiseurs" and cle == "distance_ld":
            # Le titre porte déjà « 0,64 LD » : on ajoute la conversion km
            # au lieu de répéter la même distance dans un champ.
            km = _distance_ld_km(valeur)
            if km:
                champs.append({
                    "name": "Distance (km)",
                    "value": km,
                    "inline": True,
                })
            continue
        if categorie == "cosmos_violent" and cle == "tel" and str(valeur) in str(titre):
            continue
        if categorie == "cometes" and cle in ("distance_terre_ua", "distance_soleil_ua"):
            valeur = _distance_ua_km(valeur)
        if categorie == "transits" and cle == "duree_h":
            try:
                valeur = f"{float(valeur):.1f} h".replace(".", ",")
            except ValueError:
                pass
        # Décimales à la française pour TOUTES les valeurs : magnitudes,
        # distances, tailles — les sources les écrivent avec un point.
        valeur = _decimal_fr(valeur)
        if len(champs) < MAX_CHAMPS:
            champs.append({"name": libelle, "value": valeur[:200], "inline": True})
    return champs


#: Précisions LL2 qui valent une date FERME : les autres (M/Q4/H2/Y)
#: annoncent une période, pas un décollage — le libellé public le dit.
PRECISIONS_FERMES = {"SEC", "MIN", "HR"}


def _description_matin_meteores(message: dict, donnees: dict) -> str:
    """Annonce explicite : la pluie se déroule dans la nuit À VENIR."""
    nom = str(donnees.get("nom") or "").strip()
    if not nom:
        nom = str(message.get("titre") or "").split("—")[-1].strip()
    nom = nom or "pluie d'étoiles filantes"
    nuit = str(donnees.get("nuit") or "").strip()
    if not nuit:
        try:
            nuit = _nuit_du_pic(datetime.fromisoformat(donnees["pic_utc"]))
        except (KeyError, TypeError, ValueError):
            nuit = "à venir"
    return (
        f"**CETTE NUIT — la pluie des {nom} est à son maximum.**\n"
        f"Elle se déroule dans la nuit à venir ({nuit}). "
        "Le maximum est attendu au cœur de la nuit."
    )


def _titre_public(titre) -> str:
    """Titre public sûr : nettoie LL2 et les anciens libellés Scout.

    Retour du 07/11 : le titre public affichait « Long March 2D | Unknown
    Payload » — le déchet venait du titre lui-même, pas des champs.
    P09-A : un ancien « Impact imminent — … » encore en base ne doit
    jamais être rediffusé tel quel, même si l'événement est ancien.
    """
    texte = titre_evenement_lisible(titre)
    # P09-B3 : un ancien titre « Fusion compacte S… » ne doit jamais
    # redevenir une affirmation catégorique. L'identifiant reste intact.
    texte = re.sub(
        r"Fusion (?:compacte|d'objets compacts|de trous noirs|d'étoiles à neutrons)",
        "Candidat d'ondes gravitationnelles",
        texte,
        flags=re.I,
    )
    for dechet in ("| Unknown Payload", "| Unknown", "— TBD", "- TBD", "(TBD)"):
        texte = texte.replace(dechet, "")
    # Capture 20/11 : LL2 écrit « SatNet LEO Group TBD? » — le « ? » est
    # un placeholder de la source, pas une ponctuation éditoriale.
    texte = re.sub(
        r"\s*[|—–-]?\s*\b(?:TBD|TBC)\s*\?*\s*$", "", texte, flags=re.I
    )
    return " ".join(texte.split()) or "Événement"


#: Longueur max du résumé de mission public : quelques phrases, pas la
#: fiche LL2 complète (le privé garde les 1 000 caractères). Retour 09/11 :
#: à 320, le champ finissait sur « … lancements du… », coupé en pleine
#: phrase. On s'arrête désormais sur une phrase ou une proposition entière.
RESUME_MISSION_MAX = 240


def _resume_mission_public(donnees: dict) -> str | None:
    """Résumé français de la mission, depuis le CACHE du privé.

    LL2 décrit les missions en anglais. Le privé a déjà appelé Gemini pour
    la même description ; on relit UNIQUEMENT sa traduction en cache. Cache
    absent (Gemini KO, vieux message) → None : mieux vaut pas de paragraphe
    qu'un paragraphe anglais dans le salon public.
    """
    texte = _propre(donnees.get("mission_description"))
    if not texte:
        return None
    traduction = get_cached_translation(texte)
    if not traduction:
        return None
    source = " ".join(str(texte).split())
    resume = " ".join(str(traduction).split())
    if not resume or resume.casefold() == source.casefold():
        return None
    if len(resume) > RESUME_MISSION_MAX:
        fenetre = resume[:RESUME_MISSION_MAX]
        fin_phrase = max(
            fenetre.rfind(". "), fenetre.rfind("! "), fenetre.rfind("? ")
        )
        if fin_phrase < 0:
            depouille = fenetre.rstrip()
            if depouille.endswith((".", "!", "?")):
                fin_phrase = len(depouille) - 1
        if fin_phrase >= RESUME_MISSION_MAX // 2:
            resume = fenetre[: fin_phrase + 1]
        else:
            fin_proposition = max(
                fenetre.rfind(", "), fenetre.rfind("; "), fenetre.rfind(": ")
            )
            if fin_proposition >= RESUME_MISSION_MAX // 2:
                resume = fenetre[:fin_proposition].rstrip(" ,;:") + "."
            else:
                coupe = fenetre.rsplit(" ", 1)[0].rstrip(" ,;:.")
                resume = f"{coupe}…"
    return resume


def _description_mission_complete(donnees: dict) -> list[str]:
    """Description française COMPLÈTE, en morceaux de champ Discord.

    Retour 13/11 : les copies publiques des lancements majeurs (Starship
    Flight 15) reprenaient seulement un résumé de 240 caractères. Le privé
    avait déjà traduit toute la description ; on relit le cache et on la
    répartit comme le privé (1 000 caractères max par champ), sans appel
    Gemini supplémentaire. Une traduction absente ou identique au texte
    source (anglais de repli) ne part jamais sur le public.
    """
    texte = _propre(donnees.get("mission_description"))
    if not texte:
        return []
    traduction = get_cached_translation(texte)
    if not traduction:
        return []
    source = " ".join(str(texte).split())
    complet = str(traduction).strip()
    if not complet or " ".join(complet.split()).casefold() == source.casefold():
        return []
    return decouper_description(complet)


def _champs_mission_publics(donnees: dict, complet: bool = False) -> list[dict]:
    """Champs « mission » du public.

    Un lancement majeur garde toute la description, sur un ou deux champs
    selon sa longueur. Un tir ordinaire garde le résumé court existant.
    """
    if complet:
        morceaux = _description_mission_complete(donnees)
        if morceaux:
            total = len(morceaux)
            return [
                {
                    "name": (
                        "📝 La mission"
                        if total == 1 else
                        f"📝 La mission ({index}/{total})"
                    ),
                    "value": morceau,
                    "inline": False,
                }
                for index, morceau in enumerate(morceaux, start=1)
            ]

    resume = _resume_mission_public(donnees)
    if not resume:
        return []
    return [{"name": "🎯 Mission", "value": resume, "inline": False}]


def _reference_publique(message: dict) -> str | None:
    """Référence de l'ÉVÉNEMENT, identique à celle du privé si possible.

    Les lancements stockent `ref_id` dans `donnees_brutes` : la référence
    est stable entre tous les paliers (J-1, T-15, report, résultat),
    exactement comme le footer privé. Pour un vieil événement sans
    `ref_id`, on dérive une référence DÉTERMINISTE de son id BDD — elle
    ne change donc pas entre deux reconstructions du même payload.
    """
    donnees = _donnees(message)
    reference = str(donnees.get("ref_id") or "").strip()
    if reference:
        return reference

    event_id = message.get("event_id")
    quand = donnees.get("net_utc") or message.get("date_evenement")
    if not event_id or not quand:
        return None
    try:
        return ref_evenement(
            str(message.get("categorie") or "evenement"),
            quand,
            f"E{event_id}",
        )
    except (TypeError, ValueError):
        return None


def _bandeau_palier(categorie: str, palier: str | None) -> str | None:
    """Bandeau d'alerte en tête d'un message public de lancement."""
    if categorie != "lancements" or not palier:
        return None
    emoji, libelle, detail = BANDEAUX_PALIERS_PUBLICS.get(
        str(palier),
        ("📣", f"ALERTE {str(palier).upper()}", "Information de lancement."),
    )
    return f"**{emoji} {libelle}** — {detail}"


def _decimal_fr(texte: str) -> str:
    """« 6.2 m » → « 6,2 m » : les tailles CNEOS sont écrites à l'anglaise."""
    return re.sub(r"(\d)\.(\d)", r"\1,\2", texte)


def _planete_vedette(planetes: list[dict]) -> dict | None:
    """La planète la plus intéressante du lot : habitabilité d'abord.

    Même barème que le privé (`score_exoplanete`) : taille terrestre, zone
    tempérée, masse raisonnable, proximité. À score égal, la plus proche.
    """
    if not planetes:
        return None
    return max(
        planetes,
        key=lambda p: (score_exoplanete(p), -(_nombre(p.get("sy_dist")) or 1e9)),
    )


def _phrase_vedette(p: dict) -> str:
    """Courte phrase qui dit pourquoi celle-là sort du lot."""
    morceaux: list[str] = []
    rade = _nombre(p.get("pl_rade"))
    if rade:
        taille = _decimal_fr(f"{rade:.1f}")
        if rade < 1.6:
            morceaux.append(f"une planète de {taille} rayon terrestre")
        elif rade < 3:
            morceaux.append(f"une super-Terre de {taille} rayons terrestres")
        else:
            morceaux.append(f"une planète de {taille} rayons terrestres")
    eqt = _nombre(p.get("pl_eqt"))
    if eqt is not None:
        if 240 <= eqt <= 320:
            morceaux.append(
                "une température d'équilibre tempérée selon un modèle de "
                "corps noir, sans atmosphère ni effet de serre"
            )
        else:
            morceaux.append(
                f"une température d'équilibre estimée d'environ {eqt - 273.15:.0f} °C"
                .replace(".", ",")
            )
    dist = _nombre(p.get("sy_dist"))
    if dist:
        morceaux.append(f"à {dist * 3.26:.0f} années-lumière")
    return ", ".join(morceaux) or "un monde à suivre de près"


def _champs_planete_vedette(p: dict) -> list[dict]:
    """Les trois mesures qui donnent envie de lire, en français."""
    hote = p.get("hostname")
    valeur = f"**{p['pl_name']}**" + (f" · autour de {hote}" if hote else "")
    champs = [{"name": "⭐ Coup de cœur", "value": valeur, "inline": True}]
    rade = _nombre(p.get("pl_rade"))
    if rade:
        champs.append({
            "name": "🪐 Taille",
            "value": f"{_decimal_fr(f'{rade:.1f}')} × la Terre",
            "inline": True,
        })
    eqt = _nombre(p.get("pl_eqt"))
    if eqt is not None:
        champs.append({
            "name": "🌡️ T° d'équilibre",
            "value": (
                f"{eqt:.0f} K ({eqt - 273.15:.0f} °C, modèle de corps noir)"
                .replace(".", ",")
            ),
            "inline": True,
        })
    dist = _nombre(p.get("sy_dist"))
    if dist:
        champs.append({
            "name": "📡 Distance",
            "value": f"{dist * 3.26:.0f} années-lumière",
            "inline": True,
        })
    return champs


def _titre_eclipse(titre) -> str:
    """« SOLAIRE PARTIELLE — 11/07/2029 » → « Éclipse solaire partielle — … »."""
    texte = _titre_public(titre)
    for brut, joli in TYPES_ECLIPSE.items():
        if texte.upper().startswith(brut):
            return joli + texte[len(brut):]
    return texte


def _description_publique(categorie: str, donnees: dict) -> str | None:
    """Phrase française à la place de la ligne technique de la source.

    Audit du 07/11 : « mag 13.7 — 2.82 UA », « ZHR 5 — pic 12/11 » et les
    descriptions anglaises de LL2 partaient telles quelles dans le public.
    """
    if categorie == "transits":
        return (
            "Un passage rare : la planète traverse le disque du Soleil. "
            "À observer avec un filtre solaire certifié — jamais à l'œil nu."
        )

    if categorie == "eclipses":
        nature = str(
            donnees.get("nature") or donnees.get("type_eclipse") or ""
        ).lower()
        if "lunaire" in nature:
            return (
                "La Lune traverse l'ombre de la Terre et prend une teinte "
                "cuivrée."
            )
        return "La Lune masque une partie du Soleil vue depuis la Terre."

    if categorie == "missions":
        blocs = [b for b in (donnees.get("blocs") or []) if isinstance(b, dict)]
        morceaux = []
        plusieurs = len(blocs) > 1
        numero = 0
        for bloc in blocs:
            resume = str(bloc.get("resume") or "").strip()
            if resume:
                texte = resume
            else:
                extrait = extraire_extrait(
                    bloc.get("description"), bloc.get("titre", "")
                )
                texte = f"{EXTRAIT_PREFIX} {extrait}" if extrait else ""
            if not texte:
                continue
            numero += 1
            if plusieurs:
                agence = str(bloc.get("agence") or "Source")
                morceaux.append(f"**{numero}. {agence}** — {texte}")
            else:
                morceaux.append(texte)
        if morceaux:
            return "\n\n".join(morceaux)

    return None


def _description_cosmos_public(
    titre, message: dict | None = None, donnees: dict | None = None
) -> str:
    """Accroche factuelle et VULGARISÉE d'un télégramme ATel.

    Retour 09/11 : « L'Univers ne fait pas dans la dentelle » ne disait rien
    de l'événement. Retour 18/11 : une nova V488 Sge recevait « Observation
    publiée » puis un fait sur les sursauts gamma — incompréhensible pour
    un lecteur non initié. On nomme donc le phénomène et on l'explique.
    """
    texte = _titre_public(titre)
    type_cosmos = _type_cosmos(message or {}, donnees or {})
    motif = re.match(
        r"Détection par (?P<instrument>.+?) d'(?P<signal>.+?)"
        r"(?: provenant de | depuis )(?P<objet>.+)$",
        texte,
        flags=re.I,
    )
    if motif:
        instrument = motif.group("instrument").strip(" .")
        signal = motif.group("signal").strip(" .")
        objet = motif.group("objet").strip(" .")
        return (
            f"**{instrument} a détecté {signal}.**\n"
            f"La source est {objet}."
        )
    if type_cosmos == "gw":
        if (donnees or {}).get("retracte"):
            return (
                "**Candidat d'ondes gravitationnelles rétracté.**\n"
                "La collaboration a retiré ce candidat : il n'est plus "
                "considéré comme un signal astrophysique actif. "
                "L'identifiant est conservé pour la traçabilité."
            )
        if (donnees or {}).get("gw_confirme"):
            return (
                "**Candidat d'ondes gravitationnelles — confirmé GW par "
                "GraceDB.**\n"
                "La base a attribué un identifiant GW à ce superevent. "
                "Cela ne remplace pas une publication scientifique : la "
                "nature des objets reste une inférence probabiliste."
            )
        return (
            "**Candidat d'ondes gravitationnelles — alerte préliminaire.**\n"
            "Les détecteurs ont mesuré un excès cohérent, mais le signal "
            "reste un candidat : les paramètres peuvent être révisés, "
            "voire rétractés."
        )
    if type_cosmos == "nova":
        return (
            "**Une nova vient de s'allumer.**\n"
            "Ce n'est pas la mort d'une étoile : une nova est une explosion "
            "à la surface d'une naine blanche qui aspire de la matière. "
            "Elle peut briller des milliers de fois plus que le Soleil "
            "pendant quelques semaines."
        )
    if type_cosmos == "grb":
        return (
            "**Un sursaut gamma a été détecté.**\n"
            "C'est l'une des explosions les plus violentes de l'Univers : "
            "en quelques secondes, elle libère plus d'énergie que le Soleil "
            "pendant toute sa vie."
        )
    if type_cosmos == "tde":
        return (
            "**Un trou noir a déchiré une étoile.**\n"
            "Quand une étoile passe trop près, la gravité du trou noir "
            "l'étire et l'arrache : une partie de sa matière forme un "
            "disque très chaud qui brille avant d'être avalée."
        )
    return (
        "**Une nouvelle observation a été publiée.**\n"
        "Des astronomes ont observé un objet rare et partagent leurs "
        "mesures avec la communauté. Ces observations aident à comprendre "
        "les phénomènes les plus extrêmes de l'Univers."
    )


def _est_supernova(message: dict, donnees: dict) -> bool:
    """Vrai pour une supernova, quelle que soit sa source (ATel ou TNS)."""
    sous = str(message.get("sous_categorie") or "").strip().lower()
    if sous in {"supernova", "supernovae"}:
        return True
    texte = " ".join(
        str(valeur or "")
        for valeur in (message.get("titre"), donnees.get("titre"), donnees.get("nom"))
    )
    return bool(
        re.search(r"\bsupernova\b", texte, flags=re.I)
        or re.search(r"\bSN\s*\d{4}[a-z]{1,4}\b", texte, flags=re.I)
    )


def _nom_supernova(message: dict, donnees: dict) -> str | None:
    """Nom officiel de la supernova (ex. SN 2016coi), ou None."""
    candidats = (
        donnees.get("nom"),
        message.get("titre"),
        donnees.get("titre"),
    )
    for valeur in candidats:
        texte = str(valeur or "").strip()
        if not texte:
            continue
        motif = re.search(
            r"\b(?:SN|supernova)\s*(\d{4}[a-z]{1,4})\b", texte, flags=re.I
        )
        if motif:
            return f"SN {motif.group(1)}"
    return None


def _carte_publique_apod(
    message: dict, mention: str | None = None
) -> dict:
    """Carte publique de l'APOD : image NASA + résumé français.

    Suggestion 18/11 : ajouter le salon #APOD au serveur public. Le module
    APOD garde son envoi privé ; `diffusion_temps_reel` relaie la même
    image vers #apod à partir de la trace `posted_messages` (palier
    `apod`). Aucun appel NASA/Gemini supplémentaire : le résumé est déjà
    stocké dans `donnees_brutes["summary_fr"]`.
    """
    donnees = _donnees(message)
    titre = (
        _propre(donnees.get("title"))
        or _titre_public(message.get("titre"))
        or "Image du jour"
    )
    resume = (
        _propre(donnees.get("summary_fr"))
        or _propre(donnees.get("explanation"))
        or "L'image astronomique du jour, publiée par la NASA."
    )
    media_type = str(donnees.get("media_type") or "image").strip().lower()
    image = (
        _image_directe(donnees.get("hdurl"))
        or _image_directe(donnees.get("url"))
    )
    if media_type == "video":
        image = _image_directe(donnees.get("thumbnail_url")) or image
    lien = _propre(donnees.get("permalink"))
    # Pas de `style_prive=True` ici : le bandeau « SIGNAL DÉTECTÉ » est
    # réservé aux alertes. Une APOD est une image, pas un signal.
    description = f"**🖼️ IMAGE DU JOUR**\n\n{str(resume).strip()}"
    if media_type == "video":
        video = _propre(donnees.get("url"))
        if video and video.lower().startswith(("http://", "https://")):
            description = f"[▶ Voir la vidéo]({video})\n\n{description}"
    if lien:
        description += f"\n\n🔗 [Voir sur le site NASA]({lien})"
    if mention:
        description = f"{mention}\n\n{description}"

    return public_style.public_embed(
        "apod",
        f"🌌 {titre}",
        description=description,
        fields=[],
        palier=message.get("palier"),
        reference=_reference_publique(message),
        image_url=image,
    )


def _carte_publique_supernova(
    message: dict, mention: str | None = None
) -> dict:
    """Carte publique débutant : une supernova, sans jargon interne.

    Retour 13/11 : la carte SN 2016coi affichait « COSMOS VIOLENT », les
    instruments VLA/ASKAP et un numéro ATel. Le public n'a pas besoin de
    ce vocabulaire : on nomme le phénomène (supernova), on explique ce que
    c'est, et on retire la catégorie interne et les références techniques.
    """
    donnees = _donnees(message)
    nom = _nom_supernova(message, donnees)
    titre = (
        f"LA SUPERNOVA {nom} OBSERVÉE PAR DES ASTRONOMES"
        if nom else
        "UNE SUPERNOVA OBSERVÉE PAR DES ASTRONOMES"
    )
    description = (
        "**Une étoile a explosé en fin de vie.**\n"
        "Des astronomes ont observé cette supernova. Ces observations "
        "aident à mieux comprendre comment les étoiles terminent leur vie."
    )
    if mention:
        description = f"{mention}\n\n{description}"

    champs: list[dict] = []
    if nom:
        champs.append({"name": "📛 Nom", "value": nom, "inline": True})
    champs.append({
        "name": "💡 À savoir",
        "value": (
            "Une supernova est l'explosion d'une étoile en fin de vie. "
            "Elle peut briller autant qu'une galaxie entière."
        ),
        "inline": False,
    })

    cfg = config.get_category_config("cosmos_violent")
    emoji = cfg.get("emoji", "💥")
    return public_style.public_embed(
        "cosmos_violent",
        f"{emoji} {titre}",
        description=description,
        fields=champs,
        palier=message.get("palier"),
        sous_categorie=message.get("sous_categorie") or "supernova",
        # Pas de référence ATel/CSV dans le footer : elle ne parle pas
        # au lecteur débutant.
        reference=None,
        auteur="💥 SUPERNOVA",
        signal_label="SUPERNOVA",
        style_prive=True,
    )


def _image_directe(valeur) -> str | None:
    """URL d'image DIRECTE, ou None.

    Discord affiche un CARRÉ NOIR pour toute URL non-image passée dans
    `image` (leçon des actus du 02/10 : une enclosure YouTube). Les URL
    LL2 sont déjà des images, mais le garde-fou doit survivre à un
    changement de source : extension connue, query string ignorée.
    """
    if not isinstance(valeur, str):
        return None
    url = valeur.strip()
    if not url.lower().startswith(("http://", "https://")):
        return None
    base = url.split("?", 1)[0].split("#", 1)[0].lower()
    if base.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return url
    return None


def _embed_public(message: dict, mention: str | None = None) -> dict:
    """Embed public: titre, description et champs FRANÇAIS par catégorie.

    On ne réutilise volontairement PAS les gabarits du privé (trop détaillés
    pour le public), mais on ne recopie plus `donnees_brutes` tel quel : un
    lecteur public ne doit jamais voir `launch_site` ni « Details TBD. ».

    Retours du 07/11 sur l'embed d'éruption : pas de flux brut (« 1.29e-05
    W/m² » ne parle à personne), « en cours » plutôt que « terminée », pas de
    champ qui répète « éruption solaire », la mention DANS l'embed, et du
    contexte (échelle, effets, rareté) pour donner envie de lire.
    """
    categorie = message["categorie"]
    palier = message.get("palier")
    cfg = config.get_category_config(categorie)
    emoji = cfg.get("emoji", "🛰️")
    donnees = _donnees(message)
    distance_ld_exacte = (
        _distance_ld_exacte(donnees)
        if categorie == "geocroiseurs" else None
    )
    exceptionnel = raison_evenement_exceptionnel(message)
    reference = _reference_publique(message)
    auteur = _auteur_prive(categorie, message.get("sous_categorie"))

    if categorie == "apod":
        # Suggestion 18/11 : l'APOD a désormais son salon public, mais son
        # payload ne ressemble à aucune autre catégorie (image + résumé FR).
        return _carte_publique_apod(message, mention=mention)

    if categorie == "cosmos_violent" and _est_supernova(message, donnees):
        return _carte_publique_supernova(message, mention=mention)

    # Même visuel que le privé : la photo LL2 en grand, l'écusson en
    # vignette. Les URL sont déjà stockées par `launch_service.normaliser`.
    image_url = None
    vignette_url = None
    if categorie == "lancements":
        image_url = (
            _image_directe(donnees.get("image"))
            or _image_directe(donnees.get("infographic"))
        )
        vignette_url = _image_directe(donnees.get("patch"))
    else:
        # Les missions peuvent porter une photo dans leurs blocs ; les
        # autres catégories n'ont souvent qu'un avatar. Aucun appel API.
        image_url = public_style.image_evenement(donnees)

    classe = ""
    if categorie == "aurores" and donnees.get("pic_kp") is None \
            and donnees.get("type") != "kp":
        classe = _classe_eruption(message)
    if classe:
        qualificatif, echelle, rarete = CLASSES_ERUPTION_PUBLIQUES.get(
            classe[0], CLASSES_ERUPTION_PUBLIQUES["C"]
        )
        # Retour réel 07/11 19:15 : « en cours » était écrit en dur, donc le
        # public a reçu « EN COURS (M2.0) » pour une éruption terminée depuis
        # 19:04. « En cours » est réservé au message de DÉBUT.
        en_cours = donnees.get("type") == "flare_debut"
        description = (
            "**Le Soleil vient de libérer un sursaut d'énergie.**\n"
            if en_cours else
            "**Le Soleil a libéré un sursaut d'énergie.**\n"
        )
        description += (
            f"Classée **{classe}**, elle peut brouiller les ondes radio du "
            "côté éclairé de la Terre — et si la matière éjectée nous arrive "
            "dessus, allumer des aurores dans les jours qui viennent."
        )
        if mention:
            description = f"{mention}\n\n{description}"
        return public_style.public_embed(
            categorie,
            (
                f"{emoji} Éruption solaire en cours — classe {classe}"
                if en_cours else
                f"{emoji} Éruption solaire — classe {classe}"
            ),
            description=description,
            fields=[
                {
                    "name": "⚡ Puissance",
                    "value": f"{qualificatif} · {echelle}",
                    "inline": False,
                },
                {
                    "name": "🌍 Effets possibles",
                    "value": (
                        "Coupures radio brèves côté jour · aurores polaires "
                        "possibles sous 1 à 3 jours si l'éjection nous vise."
                    ),
                    "inline": False,
                },
                {"name": "💡 À savoir", "value": rarete, "inline": False},
            ],
            palier=palier,
            reference=reference,
            auteur=auteur,
            style_prive=True,
        )

    if categorie == "exoplanetes":
        planetes = [
            p for p in (donnees.get("planetes") or []) if isinstance(p, dict)
        ]
        noms = [str(p["pl_name"]) for p in planetes if p.get("pl_name")]
        if noms:
            n = len(noms)
            accord = "s" if n > 1 else ""
            description = (
                f"**{n} fiche{accord} planétaire{accord} ajoutée{accord} ou "
                f"actualisée{accord}.** Le catalogue de la NASA a ajouté ou "
                "actualisé ces fiches ; une actualisation n'est pas "
                "nécessairement une nouvelle découverte. La température "
                "affichée est une température d'équilibre issue d'un modèle "
                "simplifié de corps noir ; elle ne décrit pas nécessairement "
                "la température réelle de surface."
            )
            vedette = _planete_vedette(planetes)
            if vedette:
                description += (
                    f"\n\n⭐ **Coup de cœur : {vedette['pl_name']}** — "
                    f"{_phrase_vedette(vedette)}."
                )
            if mention:
                description = f"{mention}\n\n{description}"
            return public_style.public_embed(
                categorie,
                f"{emoji} {n} fiche{accord} d'exoplanète{accord} ajoutée{accord} "
                f"ou actualisée{accord}",
                description=description,
                fields=(
                    (_champs_planete_vedette(vedette) if vedette else [])
                    + _champs_publics(categorie, donnees)
                    + [{
                        "name": "💡 À savoir",
                        "value": _savoir_public("exoplanetes", message),
                        "inline": False,
                    }]
                ),
                palier=palier,
                reference=reference,
                auteur=auteur,
                style_prive=True,
            )

    if categorie == "lancements":
        # Demande 09/11 : ni l'accroche « Le compte à rebours est lancé. »
        # ni la phrase « Falcon 9 … de SpaceX … » — les champs Lanceur /
        # Opérateur / Site juste en dessous les répètent mot pour mot.
        # Le bandeau d'alerte, lui, n'est PAS une phrase de description :
        # il dit en une ligne s'il s'agit d'un J-1, d'un T-15, d'un report
        # ou du résultat. Il est volontairement en gras, en tête.
        phrase = _bandeau_palier(categorie, palier)
        description = phrase or ""
    elif categorie == "cosmos_violent":
        # Remplace l'accroche générique par une phrase tirée de l'ATel :
        # titre complet (relevé à 190 caractères) → instrument, signal, objet.
        phrase = _description_cosmos_public(
            message.get("titre"), message, donnees
        )
        description = phrase
    elif categorie in {"cometes", "meteores", "geocroiseurs"}:
        # Leurs chiffres vivent déjà dans les champs : pas de phrase qui
        # répète magnitude, ZHR ou distance. Plus d'accroche non plus
        # (retour 12/11) : le bandeau SIGNAL suffit.
        # Exception demandée le 16/11 : l'annonce du matin doit dire, en
        # toutes lettres, que la pluie se déroule dans la nuit À VENIR.
        phrase = None
        description = ""
        if categorie == "geocroiseurs" and _est_candidat_scout(donnees):
            description = (
                "**Candidat sous surveillance — données orbitales "
                "préliminaires.** La fraction affichée décrit un échantillon "
                "de trajectoires simulées ; elle ne constitue pas une "
                "probabilité calibrée et ne confirme aucun impact."
            )
        if categorie == "meteores" and palier == "matin":
            phrase = _description_matin_meteores(message, donnees)
            description = phrase
        # Demande 18/11 : les passages sous 0,1 LD sont rares (~10/an) et
        # méritent un traitement visible dans #detections, sans changer le
        # seuil du salon (0,3 LD).
        if (
            categorie == "geocroiseurs"
            and not _est_candidat_scout(donnees)
            and distance_ld_exacte is not None
            and distance_ld_exacte < 0.1
        ):
            km = f"{distance_ld_exacte * 384_400:,.0f}".replace(",", " ")
            description = (
                "🚨 **PASSAGE EXCEPTIONNEL** — moins de 0,1 distance "
                f"lunaire (≈ {km} km)."
            )
    else:
        phrase = (
            _description_publique(categorie, donnees)
            or _propre(message.get("description"))
        )
        description = phrase or ""
    if exceptionnel:
        # Suggestion 18/11 : le lecteur doit voir immédiatement pourquoi
        # cette actualité sort du fil ordinaire — et pourquoi elle est
        # dans #alertes plutôt que dans #missions.
        description = (
            f"**⚡ ÉVÉNEMENT EXCEPTIONNEL** — {exceptionnel}.\n\n"
            f"{description}"
        ).strip()
    titre = (
        _titre_eclipse(message.get("titre"))
        if categorie == "eclipses"
        else _titre_public(message.get("titre"))
    )
    if categorie == "meteores" and palier == "matin":
        nom = str(donnees.get("nom") or "").strip()
        if not nom:
            nom = str(message.get("titre") or "").split("—")[-1].strip()
        titre = f"CETTE NUIT — PLUIE DE MÉTÉORES : {nom}"
    champs = _champs_publics(categorie, donnees, titre)
    if categorie == "lancements":
        if palier == "report":
            # Un report doit rester court : ancienne heure + nouvelle heure,
            # pas la fiche de mission complète (retour 13/11).
            ancien = _propre(donnees.get("report_de"))
            if ancien:
                # Demande 23/11 : la durée du décalage est lisible d'un
                # coup d'œil — « (+2h45min) » — au lieu de laisser le
                # lecteur soustraire les deux horodatages.
                ecart = formater_ecart_horaire(
                    donnees.get("report_de"),
                    donnees.get("net_utc") or message.get("date_evenement"),
                )
                suffixe = f" ({ecart})" if ecart else ""
                champs.append({
                    "name": f"⏩ Report — ancien créneau{suffixe}",
                    "value": ancien,
                    "inline": False,
                })
        else:
            # Demande 09/11 : les détails de mission restent dans un champ
            # à part, pour ne PAS réintroduire la phrase de description
            # redondante. Retour 13/11 : un lancement majeur reprend toute
            # la description traduite, répartie comme sur le privé.
            champs.extend(
                _champs_mission_publics(
                    donnees, complet=_lancement_important(message)
                )
            )
    savoir = _savoir_public(categorie, message)
    # Retour 17/11 : les cartes missions n'ajoutent plus de « À savoir »
    # générique. Le contexte factuel de la mission et les extraits/liens
    # des communiqués occupent déjà cette place.
    if savoir and palier != "report" and categorie != "missions":
        champs = champs + [{
            "name": "💡 À savoir",
            "value": savoir,
            "inline": False,
        }]
    if not champs and not phrase and categorie != "lancements":
        # Jamais d'embed nu : un titre seul ne dit rien au public.
        description += (
            "\nRadar Celeste suit cet événement de près — les détails "
            "arriveront dans les prochaines heures."
        )
    if mention:
        description = f"{mention}\n\n{description}" if description else mention
    if categorie == "geocroiseurs":
        distance = _propre(donnees.get("distance_ld"))
        nombre = _nombre_ld(distance) if distance else None
        if distance_ld_exacte is not None and distance_ld_exacte < 0.1:
            titre = f"PASSAGE EXCEPTIONNEL — {titre}"
        if nombre:
            titre = f"{titre} — {_decimal_fr(nombre)} LD de la Terre"
    return public_style.public_embed(
        categorie,
        f"{emoji} {titre}",
        description=description,
        fields=champs,
        palier=palier,
        sous_categorie=(
            message.get("sous_categorie")
            or donnees.get("sous_categorie")
        ),
        reference=reference,
        image_url=image_url,
        thumbnail_url=vignette_url,
        auteur=(
            "⚡ ÉVÉNEMENT EXCEPTIONNEL" if exceptionnel else auteur
        ),
        signal_label=(
            "ÉVÉNEMENT EXCEPTIONNEL" if exceptionnel else None
        ),
        style_prive=True,
    )


def _cometes_a_rattraper() -> list[dict]:
    """Les comètes déjà privées qui n'ont pas encore de carte publique.

    Le curseur temps réel ne recule jamais : une comète détectée avant son
    amorçage ou avant l'élargissement du seuil n'a aucune chance de passer
    par la boucle normale. On relit les événements récents et on garde les
    trois plus brillantes, dans l'ordre de magnitude. Une trace publique
    existante rend le rattrapage idempotent.
    """
    candidats = []
    for event in db.get_events_recents("cometes", limite=20):
        if event.get("statut") in {"annule", "termine"}:
            continue
        donnees = _donnees(event)
        magnitude = _nombre(donnees.get("magnitude"))
        if magnitude is None:
            continue
        traces = db.get_messages_par_event(event["id"])
        # Il faut une annonce privée réelle : le public est un miroir, pas
        # une source autonome. Une trace publique déjà présente = rien à faire.
        if not any(not _trace_publique(t) for t in traces):
            continue
        candidats.append((magnitude, event, traces))

    candidats.sort(key=lambda item: item[0])
    return [
        event
        for _, event, traces in candidats[:MAX_COMETES_RATTRAPAGE]
        if not any(_trace_publique(t) for t in traces)
    ]


def _envoyer_comete_rattrapage(event: dict, dry_run: bool = False) -> int:
    """Poste la carte publique d'une comète déjà annoncée dans le privé."""
    donnees = _donnees(event)
    message = {
        "event_id": event["id"],
        "categorie": "cometes",
        "titre": event.get("titre"),
        "description": event.get("description"),
        "palier": "detection",
        "sous_categorie": event.get("sous_categorie"),
        "donnees_brutes": donnees,
    }
    salon = salon_public(message)
    if salon is None:
        return 0
    url = config.get_webhook_public(salon)
    if not url:
        logger.warning(
            "Rattrapage comète : webhook '%s' absent — %s laissée en attente",
            salon, event.get("titre"),
        )
        return 0
    if dry_run:
        logger.info(
            "[DRY-RUN] Rattrapage comète → %s : %s (mag %s)",
            salon, event.get("titre"), donnees.get("magnitude"),
        )
        return 1

    mention = mention_role(salon)
    message_id = asyncio.run(
        discord_sender.send_embed(
            "cometes",
            _embed_public(message, mention=mention),
            username=public_style.PUBLIC_NAME,
            avatar_url=public_style.PUBLIC_AVATAR,
            webhook_url_override=url,
            allowed_mentions={"parse": ["roles"]} if mention else None,
            public=True,
        )
    )
    if not message_id:
        logger.error(
            "Rattrapage comète échoué : %s — retry au prochain cycle",
            event.get("titre"),
        )
        return 0

    db.enregistrer_message_discord(
        event["id"], "public:detection", message_id, f"public:{salon}"
    )
    logger.info(
        "Rattrapage comète public : %s (mag %s) → %s",
        event.get("titre"), donnees.get("magnitude"), message_id,
    )
    return 1


def _rattraper_cometes_prioritaires(dry_run: bool = False) -> int:
    """Rattrape les meilleures comètes privées sans carte publique."""
    return sum(
        _envoyer_comete_rattrapage(event, dry_run=dry_run)
        for event in _cometes_a_rattraper()
    )


def run_diffusion_temps_reel(dry_run: bool = False) -> int:
    """Diffuse les nouveaux messages vers les salons publics.

    Retourne le nombre de messages envoyés (0 = rien de neuf ou désactivé).
    """
    if not any(config.WEBHOOKS_PUBLIC.values()):
        return 0

    dernier = curseur()
    if dernier < 0:
        # Premier passage : on ne rejoue PAS l'historique.
        dernier = db.dernier_message_id()
        if not dry_run:
            _marquer(dernier)
        logger.info("Diffusion temps réel amorcée à l'id %s (historique ignoré)", dernier)
        # Même sur un premier passage, les comètes déjà privées méritent
        # leur carte publique : le curseur ne doit pas les rendre invisibles.
        return _rattraper_cometes_prioritaires(dry_run=dry_run)

    envoyes = 0
    for message in db.get_messages_apres_id(dernier):
        categorie = message.get("categorie")
        palier = message.get("palier")

        if str(palier).startswith("public:"):
            # Trace de notre PROPRE envoi public : ne jamais la rediffuser.
            if not dry_run:
                _marquer(message["id"])
            continue

        if categorie not in CATEGORIES_PUBLIQUES or categorie in CATEGORIES_EXCLUES:
            if not dry_run:
                _marquer(message["id"])
            continue
        if _est_rentree_atmospherique(message):
            # Demande 22/11 : les rentrées atmosphériques restent dans le
            # privé #geocroiseurs. On avance le curseur pour ne pas les
            # reprendre à chaque cycle ; les approches d'astéroïdes de la
            # même catégorie continuent, elles, à partir en public.
            if not dry_run:
                _marquer(message["id"])
            logger.info(
                "Diffusion publique : rentrée atmosphérique %s conservée "
                "dans le privé",
                message["id"],
            )
            continue
        if categorie == "apod" and _public_apod_existe(message["event_id"]):
            # Un rejeu manuel a déjà publié cet APOD : même si un curseur
            # était réinitialisé et rescannait l'ancien message privé, on
            # ne doit JAMAIS créer un second message public.
            if not dry_run:
                _marquer(message["id"])
            continue
        if categorie == "meteores" and palier != PALIER_METEORES_PUBLIC:
            # Demande 16/11 : une seule annonce, le matin. Un ancien 7j/1j
            # privé encore en attente de copie ne doit pas être publié
            # après le déploiement (et surtout pas à 03:00).
            if not dry_run:
                _marquer(message["id"])
            continue
        if categorie == "lancements" and palier not in PALIERS_LANCEMENT:
            if not dry_run:
                _marquer(message["id"])
            continue
        if not _passe_le_seuil(message):
            if not dry_run:
                _marquer(message["id"])
            continue

        salon = salon_public(message)
        if salon is None:
            # Transit de station (ISS/Tiangong…) : ignoré sur le public.
            if not dry_run:
                _marquer(message["id"])
            continue
        url = config.get_webhook_public(salon)
        if not url:
            # Ne JAMAIS marquer un message public sans webhook : c'est
            # exactement ce qui a fait disparaître les éruptions M2.4/M1.5
            # du 05/11 (curseur 394→397 sans envoi). On s'arrête ici ; le
            # message sera repris dès que le webhook sera configuré.
            logger.warning(
                "Diffusion publique : webhook '%s' absent — message %s "
                "laissé en attente (curseur non avancé)",
                salon, message["id"],
            )
            return envoyes

        if dry_run:
            logger.info("[DRY-RUN] Public %s → %s", salon, message.get("titre"))
            envoyes += 1
            continue

        # Demande 07/11 : la mention vit DANS l'embed (plus de ligne au-dessus
        # du message). Conséquence assumée : Discord ne notifie pas une
        # mention placée dans un embed — elle reste un raccourci visuel.
        mention = mention_role(salon)
        message_id = asyncio.run(
            discord_sender.send_embed(
                categorie,
                _embed_public(message, mention=mention),
                username=public_style.PUBLIC_NAME,
                avatar_url=public_style.PUBLIC_AVATAR,
                webhook_url_override=url,
                allowed_mentions={"parse": ["roles"]} if mention else None,
                public=True,
            )
        )
        if not message_id:
            # On ne marque PAS : le message sera retenté au prochain cycle.
            logger.error(
                "Diffusion publique : échec sur le message %s — reprise au prochain cycle",
                message["id"],
            )
            return envoyes

        # Référencement BDD du message PUBLIC (le privé garde ses paliers
        # intacts) : event_id + palier public + ID Discord + salon. C'est
        # cette ligne qui permet de retrouver/éditer le message plus tard.
        db.enregistrer_message_discord(
            message["event_id"],
            f"public:{palier or 'message'}",
            message_id,
            f"public:{salon}",
        )
        logger.info(
            "Message public tracé : event %s, palier %s, Discord %s",
            message["event_id"], palier, message_id,
        )
        _marquer(message["id"])
        envoyes += 1

    # Rattrapage après la boucle : une comète envoyée à l'instant possède
    # déjà sa trace publique et ne sera donc pas repostée ici.
    envoyes += _rattraper_cometes_prioritaires(dry_run=dry_run)
    return envoyes
