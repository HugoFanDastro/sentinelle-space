"""
Sentinelle Spatiale — Envoi de messages Discord via Webhooks
Gère l'envoi, la modification et la suppression de messages,
avec identité personnalisée (nom + avatar) par sous-catégorie.
"""

import asyncio
import hashlib
import json
import logging
import threading
import time
import uuid
from typing import Optional

import aiohttp

from sentinelle.core import continuite_discord as continuite
from sentinelle.core import database as db
from sentinelle.core import sante_webhooks
from sentinelle.core.config import config
from sentinelle.core.identity import IdentityManager
from sentinelle.core.discord_log_handler import send_error_to_discord

logger = logging.getLogger("discord_sender")

#: Une requête webhook ne doit jamais immobiliser un cycle indéfiniment.
TIMEOUT_S = 20
#: Un Retry-After plus long est un abandon contrôlé : on ne dort pas une
#: heure dans le scheduler et on ne retente surtout pas avant l'échéance
#: imposée par Discord. Le prochain cycle naturel reprendra l'envoi.
RETRY_AFTER_MAX_S = 60

#: Durée pendant laquelle une livraison incertaine (timeout, 5xx ambigu,
#: 200 illisible) interdit un rejeu automatique de la même publication. Ce
#: délai est volontairement court : il évite le doublon immédiat sans perdre
#: définitivement l'alerte. Les échéances sont désormais AUSSI persistées
#: dans `source_state` (clé `gardes_livraison`) : un redémarrage ne rouvre
#: plus la porte à un renvoi aveugle.
RETRY_INCERTAIN_S = 3600

#: Durée d'une réservation d'envoi concurrent. Elle est RENOUVELÉE avant
#: chaque tentative réseau : un envoi multi-tentatives (429 courts) peut
#: durer plus de 60 s sans que sa réservation expire sous ses pieds.
RESERVATION_S = 60.0

#: Nombre maximal d'échéances conservées de part et d'autre. Borne la
#: croissance de la ligne JSON : les plus proches sont gardées.
PERSISTANCE_MAX_ENTREES = 100

#: Clé `source_state` dédiée aux garde-fous de livraison. Aucune migration
#: de schéma : l'ancien code ignore simplement cette clé inconnue, donc un
#: rollback de code n'a rien à défaire.
PERSISTANCE_MODULE = "gardes_livraison"

#: Garde de rejeu : empreinte -> expiration monotone. Le verrou protège les
#: lectures/écritures entre les threads qui appellent asyncio.run().
_VERROU_LIVRAISON = threading.Lock()
_LIVRAISONS_INCERTAINES: dict[str, float] = {}
#: empreinte -> {"expiration": monotone, "jeton": propriétaire}
_ENVOIS_EN_COURS: dict[str, dict] = {}
_PERSISTANCE_CHARGEE = False

#: Attentes 429 par webhook (clé = empreinte de l'URL, jamais l'URL en clair
#: dans les logs). Une attente est partagée par tous les modules qui visent
#: la même destination, y compris entre deux cycles et après redémarrage.
_VERROU_ATTENTE = threading.Lock()
_ATTENTES_WEBHOOK: dict[str, float] = {}
_ATTENTE_GLOBALE: float = 0.0


def _horloge() -> float:
    """Horloge monotone isolée pour les tests à horloge fictive."""
    return time.monotonic()


def _cle_webhook(url: str) -> str:
    return hashlib.sha256((url or "").encode("utf-8")).hexdigest()[:24]


def _attente_restante(url: str, maintenant: float | None = None) -> float:
    _charger_gardes_persistees()
    instant = _horloge() if maintenant is None else maintenant
    with _VERROU_ATTENTE:
        expiration = max(
            _ATTENTE_GLOBALE,
            _ATTENTES_WEBHOOK.get(_cle_webhook(url), 0.0),
        )
        if expiration <= instant:
            _ATTENTES_WEBHOOK.pop(_cle_webhook(url), None)
            return 0.0
        return expiration - instant


def _programmer_attente(
    url: str,
    secondes: float,
    maintenant: float | None = None,
    *,
    globale: bool = False,
) -> None:
    global _ATTENTE_GLOBALE
    instant = _horloge() if maintenant is None else maintenant
    expiration = instant + max(0.0, secondes)
    with _VERROU_ATTENTE:
        if globale:
            _ATTENTE_GLOBALE = max(_ATTENTE_GLOBALE, expiration)
        else:
            _ATTENTES_WEBHOOK[_cle_webhook(url)] = max(
                expiration,
                _ATTENTES_WEBHOOK.get(_cle_webhook(url), 0.0),
            )
    _sauvegarder_gardes(instant)


def _instant_mural() -> float:
    """Horodatage « temps réel » : seul repère comparable après redémarrage.

    Les garde-fous vivent en mémoire sur `time.monotonic()` (insensible aux
    sauts d'horloge). La persistance convertit les échéances en epoch mural
    au moment d'écrire, puis les reconvertit en monotone au chargement.
    """
    return time.time()


def _charger_gardes_persistees() -> None:
    """Charge UNE fois les échéances survivantes d'un redémarrage.

    Aucune erreur SQLite ne remonte : le sender retombe alors sur sa mémoire
    de processus, exactement comme avant la persistance.
    """
    global _PERSISTANCE_CHARGEE, _ATTENTE_GLOBALE
    if _PERSISTANCE_CHARGEE:
        return
    _PERSISTANCE_CHARGEE = True
    try:
        etat = db.charger_state(PERSISTANCE_MODULE)
    except Exception as exc:
        logger.warning(
            "Garde-fous de livraison : persistance illisible (%s) — mémoire seule",
            type(exc).__name__,
        )
        return
    donnees = (etat or {}).get("donnees_etat") or {}
    if not isinstance(donnees, dict):
        return
    maintenant = _horloge()
    mural = _instant_mural()

    def _restant(expiration) -> float:
        try:
            restant = float(expiration) - mural
        except (TypeError, ValueError):
            return 0.0
        return restant if restant > 0 else 0.0

    attentes = {}
    for cle, expiration in (donnees.get("attentes") or {}).items():
        restant = _restant(expiration)
        if restant:
            attentes[str(cle)] = maintenant + min(restant, 86_400.0)
    globale = _restant(donnees.get("attente_globale"))
    incertaines = {}
    for cle, expiration in (donnees.get("incertaines") or {}).items():
        restant = _restant(expiration)
        if restant:
            incertaines[str(cle)] = maintenant + min(restant, RETRY_INCERTAIN_S)
    if attentes:
        with _VERROU_ATTENTE:
            for cle, expiration in attentes.items():
                _ATTENTES_WEBHOOK[cle] = max(
                    expiration, _ATTENTES_WEBHOOK.get(cle, 0.0)
                )
    if globale:
        with _VERROU_ATTENTE:
            _ATTENTE_GLOBALE = max(_ATTENTE_GLOBALE, globale)
    if incertaines:
        with _VERROU_LIVRAISON:
            for cle, expiration in incertaines.items():
                _LIVRAISONS_INCERTAINES[cle] = max(
                    expiration, _LIVRAISONS_INCERTAINES.get(cle, 0.0)
                )
    if attentes or incertaines or globale:
        logger.info(
            "Garde-fous de livraison restaurés : %d attente(s), "
            "%d livraison(s) incertaine(s)",
            len(attentes), len(incertaines),
        )


def _sauvegarder_gardes(maintenant: float | None = None) -> None:
    """Persiste les échéances encore utiles, bornées et sans aucun secret.

    Aucune URL : les clés sont des empreintes SHA-256 tronquées. Une erreur
    SQLite est un WARNING et laisse les garde-fous mémoire actifs — jamais
    de crash du scheduler pour un confort de rejeu.
    """
    instant = _horloge() if maintenant is None else maintenant
    mural = _instant_mural()
    with _VERROU_ATTENTE:
        attentes = {
            cle: mural + max(0.0, expiration - instant)
            for cle, expiration in _ATTENTES_WEBHOOK.items()
            if expiration > instant
        }
        globale = _ATTENTE_GLOBALE
    with _VERROU_LIVRAISON:
        incertaines = {
            cle: mural + max(0.0, expiration - instant)
            for cle, expiration in _LIVRAISONS_INCERTAINES.items()
            if expiration > instant
        }
    attentes = dict(
        sorted(attentes.items(), key=lambda kv: kv[1])[:PERSISTANCE_MAX_ENTREES]
    )
    incertaines = dict(
        sorted(incertaines.items(), key=lambda kv: kv[1])[-PERSISTANCE_MAX_ENTREES:]
    )
    try:
        db.sauvegarder_state(
            PERSISTANCE_MODULE,
            donnees_etat={
                "version": 1,
                "attentes": attentes,
                "attente_globale": (
                    mural + max(0.0, globale - instant)
                    if globale > instant else 0.0
                ),
                "incertaines": incertaines,
            },
        )
    except Exception as exc:
        logger.warning(
            "Garde-fous de livraison : écriture impossible (%s) — mémoire seule",
            type(exc).__name__,
        )


def _oublier_memoire_gardes() -> None:
    """Vide la mémoire SANS toucher la persistance (simule un redémarrage)."""
    global _PERSISTANCE_CHARGEE, _ATTENTE_GLOBALE
    with _VERROU_LIVRAISON:
        _LIVRAISONS_INCERTAINES.clear()
        _ENVOIS_EN_COURS.clear()
    with _VERROU_ATTENTE:
        _ATTENTES_WEBHOOK.clear()
        _ATTENTE_GLOBALE = 0.0
    _PERSISTANCE_CHARGEE = False


def _reinitialiser_garde_fous() -> None:
    """Réinitialise la mémoire des garde-fous — réservé aux tests.

    Ne touche PAS la base : la fixture autouse s'exécute avant que le test
    n'ait redirigé `DB_PATH` vers sa base jetable. On empêche simplement le
    chargement paresseux de la persistance pendant la durée du test.
    """
    global _PERSISTANCE_CHARGEE
    _oublier_memoire_gardes()
    _PERSISTANCE_CHARGEE = True


def _empreinte_message(
    categorie: str,
    payload: dict,
    public: bool,
    subcategory: str | None = None,
    destination: str = "",
) -> str:
    """Empreinte de REPLI, fondée sur le contenu du message.

    Réservée aux appelants qui n'ont pas d'identité métier. Le titre, la
    description et le contenu identifient l'alerte ; les timestamps d'embed
    changent à chaque reconstruction et ne doivent pas rendre un rejeu
    invisible. La destination réelle et le drapeau public séparent deux
    publications distinctes. Une empreinte ne contient jamais d'URL.
    """
    embeds = payload.get("embeds") or []
    premier = embeds[0] if embeds and isinstance(embeds[0], dict) else {}
    matiere = {
        "schema": "contenu-v1",
        "categorie": categorie,
        "public": bool(public),
        "subcategory": subcategory or "",
        "destination": destination,
        "titre": premier.get("title") or "",
        "description": premier.get("description") or "",
        "contenu": payload.get("content") or "",
    }
    return hashlib.sha256(
        json.dumps(matiere, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def empreinte_livraison(
    categorie: str,
    identite: str,
    *,
    public: bool = False,
    subcategory: str | None = None,
    webhook_url: str = "",
) -> str:
    """Empreinte STABLE d'une publication, fondée sur son identité métier.

    `identite` désigne la publication elle-même — identifiant d'événement,
    palier, date APOD — jamais son texte. Une correction scientifique ou
    éditoriale ne change donc PAS la clé : un rejeu reste bloqué tant que
    la livraison précédente est incertaine.

    La destination TECHNIQUE (empreinte de l'URL, jamais l'URL elle-même)
    est incluse : deux webhooks distincts ne partagent jamais la même
    réservation concurrente.
    """
    matiere = {
        "schema": "identite-v1",
        "categorie": categorie,
        "public": bool(public),
        "subcategory": subcategory or "",
        "destination": _cle_webhook(webhook_url),
        "identite": str(identite),
    }
    return hashlib.sha256(
        json.dumps(matiere, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _destination_logique(
    categorie: str,
    public: bool,
    subcategory: str | None,
    override: bool = False,
) -> str:
    """Destination LOGIQUE, indépendante de l'URL du webhook (G02-B3).

    Rotation d'un secret : l'URL change, la publication reste la même.
    Cette clé permet à une livraison incertaine de survivre au remplacement
    du webhook, sans transférer pour autant une limitation HTTP (429)
    propre à l'ancien token — celle-ci reste indexée par URL.

    `override` distingue un envoi sur le webhook de la catégorie d'un envoi
    sur une destination explicite (miroir public, `WEBHOOK_TEST`) : deux
    destinations réellement différentes ne partagent pas leur incertitude.
    """
    nature = "override" if override else "config"
    return (
        f"{'public' if public else 'prive'}:"
        f"{categorie}:{(subcategory or '').strip().lower()}:{nature}"
    )


def empreinte_livraison_logique(
    categorie: str,
    identite: str,
    *,
    public: bool = False,
    subcategory: str | None = None,
    override: bool = False,
) -> str:
    """Empreinte d'une publication SANS l'identité technique du webhook."""
    matiere = {
        "schema": "identite-logique-v1",
        "destination": _destination_logique(
            categorie, public, subcategory, override
        ),
        "identite": str(identite),
    }
    return hashlib.sha256(
        json.dumps(matiere, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _empreinte_message_logique(
    categorie: str,
    payload: dict,
    public: bool,
    subcategory: str | None = None,
    override: bool = False,
) -> str:
    """Repli de contenu, sans l'identité technique de la destination."""
    embeds = payload.get("embeds") or []
    premier = embeds[0] if embeds and isinstance(embeds[0], dict) else {}
    matiere = {
        "schema": "contenu-logique-v1",
        "destination": _destination_logique(
            categorie, public, subcategory, override
        ),
        "titre": premier.get("title") or "",
        "description": premier.get("description") or "",
        "contenu": payload.get("content") or "",
    }
    return hashlib.sha256(
        json.dumps(matiere, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _reserver_livraison(
    empreinte: str,
    maintenant: float | None = None,
    *,
    logique: str | None = None,
) -> tuple[bool, str, str | None]:
    """Réserve une empreinte ; refuse un rejeu incertain ou concurrent.

    Retourne `(autorisé, raison, jeton)`. Le jeton identifie CE propriétaire :
    une réservation expirée puis reprise par un autre envoi ne peut plus être
    acquittée par le premier.
    """
    _charger_gardes_persistees()
    instant = _horloge() if maintenant is None else maintenant
    with _VERROU_LIVRAISON:
        for cle, expiration in list(_LIVRAISONS_INCERTAINES.items()):
            if expiration <= instant:
                _LIVRAISONS_INCERTAINES.pop(cle, None)
        for cle, entree in list(_ENVOIS_EN_COURS.items()):
            if entree.get("expiration", 0.0) <= instant:
                _ENVOIS_EN_COURS.pop(cle, None)
        if _LIVRAISONS_INCERTAINES.get(empreinte, 0.0) > instant:
            return False, "incertaine", None
        # La rotation d'un webhook ne doit pas rouvrir la porte à un rejeu :
        # l'empreinte logique survit au changement d'URL.
        if logique and _LIVRAISONS_INCERTAINES.get(logique, 0.0) > instant:
            return False, "incertaine", None
        entree = _ENVOIS_EN_COURS.get(empreinte)
        if entree and entree.get("expiration", 0.0) > instant:
            return False, "en_cours", None
        jeton = uuid.uuid4().hex
        _ENVOIS_EN_COURS[empreinte] = {
            "expiration": instant + RESERVATION_S,
            "jeton": jeton,
        }
        return True, "", jeton


def _renouveler_reservation(
    empreinte: str, jeton: str, maintenant: float | None = None
) -> bool:
    """Prolonge la réservation d'un envoi TOUJOURS en cours.

    Appelée avant chaque tentative réseau : une séquence timeout + plusieurs
    429 peut dépasser 60 s sans que la réservation expire.
    """
    instant = _horloge() if maintenant is None else maintenant
    with _VERROU_LIVRAISON:
        entree = _ENVOIS_EN_COURS.get(empreinte)
        if not entree or entree.get("jeton") != jeton:
            return False
        entree["expiration"] = instant + RESERVATION_S
        return True


def _finaliser_livraison(
    empreinte: str,
    etat: str,
    maintenant: float | None = None,
    jeton: str | None = None,
    logique: str | None = None,
) -> None:
    """Acquitte une réservation et mémorise seulement l'incertitude.

    Avec un jeton, seule la réservation de CE propriétaire est libérée :
    un envoi périmé ne peut pas effacer celle d'un envoi plus récent.
    """
    instant = _horloge() if maintenant is None else maintenant
    modifie = False
    with _VERROU_LIVRAISON:
        if jeton is not None:
            entree = _ENVOIS_EN_COURS.get(empreinte)
            if not entree or entree.get("jeton") != jeton:
                return
        _ENVOIS_EN_COURS.pop(empreinte, None)
        if etat == "incertaine":
            _LIVRAISONS_INCERTAINES[empreinte] = instant + RETRY_INCERTAIN_S
            if logique:
                _LIVRAISONS_INCERTAINES[logique] = instant + RETRY_INCERTAIN_S
            modifie = True
        else:
            if _LIVRAISONS_INCERTAINES.pop(empreinte, None) is not None:
                modifie = True
            if logique and _LIVRAISONS_INCERTAINES.pop(logique, None) is not None:
                modifie = True
    if modifie:
        # Un succès nominal ne change RIEN à la persistance : aucune
        # écriture SQLite sur le chemin courant du scheduler.
        _sauvegarder_gardes(instant)

def _renseigner(diagnostic: dict | None, livraison: str, statut: int | None = None) -> None:
    """Renseigne le diagnostic optionnel sans changer le contrat de retour.

    Valeurs : `confirmee`, `echouee`, `incertaine`. Un timeout ou un 200
    illisible ne prouve pas l'absence de message : l'appelant doit pouvoir
    éviter un renvoi aveugle s'il choisit d'exploiter ce détail.
    """
    if diagnostic is None:
        return
    diagnostic.clear()
    diagnostic.update({"livraison": livraison, "statut": statut})


# Anti-flood #logs : en cas de payload invalide répété (ex : un bug de
# module), on ne signale Discord qu'UNE fois par module — sinon chaque
# tentative plante 24 messages d'erreur dans #logs (le cas du 29/09).
_ERREURS_SIGNALLEES: set[str] = set()


class DiscordSender:
    """
    Envoie des embeds Discord via webhook, avec possibilité de :
    - personnaliser l'identité (username, avatar_url)
    - récupérer l'ID du message envoyé (pour modification future)
    - modifier un message existant
    """

    def __init__(self):
        self.config = config
        self.identity_manager = IdentityManager("config.yaml")

    async def send_embed(
        self,
        categorie: str,
        embed: dict = None,
        subcategory: Optional[str] = None,
        username: Optional[str] = None,
        avatar_url: Optional[str] = None,
        webhook_url_override: Optional[str] = None,
        content: Optional[str] = None,
        allowed_mentions: Optional[dict] = None,
        public: bool = False,
        *,
        statut_http: list[int] | None = None,
        diagnostic: dict | None = None,
        identite_rejeu: str | None = None,
        message_meta: dict | None = None,
    ) -> Optional[str]:
        """
        Envoie un embed sur le webhook correspondant à la catégorie.
        Retourne l'ID du message Discord si succès, None sinon.

        `webhook_url_override` (retour 07/10) : destination alternative
        — même identité, même couleur, même catégorie (BDD, anti-doublon
        du récap), SEUL le webhook change. Ex : les anecdotes migrent
        vers leur propre salon sans réinitialiser le module.

        `public=True` verrouille la destination : un envoi du serveur
        communautaire DOIT fournir son webhook public. Sans override, il
        est annulé — jamais de repli silencieux sur `WEBHOOKS` privé.

        `statut_http` (optionnel) reçoit le code de la dernière réponse :
        il permet à l'appelant de distinguer un refus définitif d'un 429
        ou d'une erreur serveur transitoire.

        `diagnostic` (optionnel, P08) reçoit `{"livraison": ...}` :
        `confirmee`, `echouee` ou `incertaine`. Le retour reste `str | None`
        pour ne pas casser les appelants existants ; ceux qui en ont besoin
        peuvent ainsi ne pas rejouer une livraison incertaine.

        `identite_rejeu` (optionnel) est l'identité MÉTIER de la publication
        (« lancements:42:J-1 », « apod:2026-11-29 »…). Quand elle est fournie,
        le garde-fou de rejeu ne dépend plus du titre ni de la description :
        une correction ne peut pas contourner une livraison incertaine. Sans
        elle, l'empreinte de contenu historique reste le repli.
        """
        _renseigner(diagnostic, "inconnue")
        if message_meta is not None:
            message_meta.clear()
        # Récupérer l'identité (nom, couleur, avatar) depuis IdentityManager
        identity = (
            self.identity_manager.get_sub_category(categorie, subcategory)
            if subcategory
            else self.identity_manager.get_category(categorie)
        )

        if public:
            webhook_url = webhook_url_override
            if not webhook_url:
                logger.error(
                    "❌ send_embed(%s) : envoi public sans webhook public — annulé",
                    categorie,
                )
                _renseigner(diagnostic, "echouee")
                return None
            # Même avec un override, on refuse une URL privée connue :
            # le public ne peut pas être redirigé vers le #logs privé par
            # une erreur d'appel.
            if self.config.est_webhook_prive(webhook_url):
                logger.error(
                    "❌ send_embed(%s) : webhook public pointant vers le privé — annulé",
                    categorie,
                )
                _renseigner(diagnostic, "echouee")
                return None
        else:
            webhook_url = webhook_url_override or self.config.get_webhook(categorie)
        if not webhook_url:
            logger.error(
                "❌ send_embed(%s) : aucun webhook (catégorie %s) — envoi annulé",
                categorie, categorie,
            )
            _renseigner(diagnostic, "echouee")
            return None

        # Garde-fou 1.7.4 : un payload invalide (embed None/dict vide, champs
        # manquants) est rejeté AVANT l'appel réseau — sinon Discord renvoie
        # 400 et chaque retry du module pollue #logs.
        if embed is not None and not isinstance(embed, dict):
            logger.error("❌ send_embed(%s) : embed invalide (%s) — envoi annulé",
                         categorie, type(embed).__name__)
            _renseigner(diagnostic, "echouee")
            return None
        if embed is not None and not (embed.get("title") or embed.get("description")):
            logger.error("❌ send_embed(%s) : embed sans titre ni description — envoi annulé",
                         categorie)
            _renseigner(diagnostic, "echouee")
            return None

        payload = {
            "embeds": [embed] if embed else [],
            "username": username or identity.name,
            "avatar_url": avatar_url or identity.avatar_url,
        }
        # `content` porte les mentions de rôle : une mention placée dans un
        # EMBED ne déclenche AUCUNE notification (retour 05/11). Il faut un
        # vrai contenu de message + `allowed_mentions` pour que le ping part.
        if content:
            payload["content"] = content
        if allowed_mentions:
            payload["allowed_mentions"] = allowed_mentions

        # ?wait=true pour récupérer l'objet message (avec son ID) en retour
        url = f"{webhook_url}?wait=true"
        destination = sante_webhooks.etiquette(categorie, public=public)

        # Un Retry-After long déjà connu pour cette destination est respecté
        # même si un autre module (ou le cycle suivant) arrive ici : aucun
        # appel réseau avant l'échéance.
        attente = _attente_restante(webhook_url)
        if attente > 0:
            logger.warning(
                "⏳ Envoi '%s' reporté : rate limit encore actif pendant %.0fs",
                categorie, attente,
            )
            _renseigner(diagnostic, "echouee", 429)
            return None

        # Un timeout/5xx ambigu ne doit pas être rejoué aveuglément. Quand
        # l'appelant fournit une identité métier (événement + palier, date
        # APOD…), la clé ne dépend plus du texte : une correction éditoriale
        # ne peut pas contourner le garde-fou.
        if identite_rejeu:
            empreinte = empreinte_livraison(
                categorie,
                identite_rejeu,
                public=public,
                subcategory=subcategory,
                webhook_url=webhook_url,
            )
            logique = empreinte_livraison_logique(
                categorie, identite_rejeu, public=public,
                subcategory=subcategory,
                override=bool(webhook_url_override),
            )
        else:
            empreinte = _empreinte_message(
                categorie,
                payload,
                public,
                subcategory,
                destination=_cle_webhook(webhook_url),
            )
            logique = _empreinte_message_logique(
                categorie, payload, public, subcategory,
                override=bool(webhook_url_override),
            )
        autorise, raison, jeton = _reserver_livraison(
            empreinte, logique=logique
        )
        if not autorise:
            logger.error(
                "❌ Envoi '%s' bloqué : livraison %s récente, rejeu automatique "
                "refusé (aucune confirmation gravée)",
                categorie, raison,
            )
            _renseigner(diagnostic, "incertaine")
            return None

        # 1.3.4 — Rate limit : Discord renvoie 429 avec retry_after (secondes).
        # On attend la durée demandée et on retente, max 3 fois.
        MAX_TENTATIVES = 3
        derniere_limite_globale = False
        acquittee = False

        def _acquitter(etat: str, statut: int | None = None) -> None:
            """Libère la réservation et publie le diagnostic, une seule fois."""
            nonlocal acquittee
            _finaliser_livraison(empreinte, etat, jeton=jeton, logique=logique)
            acquittee = True
            _renseigner(diagnostic, etat, statut)

        try:
            async with aiohttp.ClientSession() as session:
                for tentative in range(MAX_TENTATIVES):
                    # Un envoi peut dépasser 60 s (timeouts + attentes 429) :
                    # la réservation est renouvelée AVANT chaque tentative,
                    # sinon un second cycle pourrait la croire abandonnée.
                    _renouveler_reservation(empreinte, jeton)
                    try:
                        async with session.post(
                            url, json=payload, timeout=TIMEOUT_S
                        ) as resp:
                            if statut_http is not None:
                                statut_http.append(resp.status)
                            if resp.status in (200, 201):
                                try:
                                    data = await resp.json()
                                    message_id = data.get("id")
                                except Exception:
                                    # 200 mais corps illisible : le message a pu
                                    # partir. On ne rejoue JAMAIS (risque de doublon).
                                    logger.error(
                                        "❌ Réponse 200 illisible sur '%s' — "
                                        "livraison incertaine, aucun renvoi",
                                        categorie,
                                    )
                                    sante_webhooks.enregistrer_echec(
                                        destination, statut=200,
                                        erreur="réponse 200 illisible",
                                    )
                                    _acquitter("incertaine", 200)
                                    return None
                                if message_meta is not None:
                                    message_meta.update({
                                        "id": message_id,
                                        "channel_id": data.get("channel_id"),
                                        "guild_id": data.get("guild_id"),
                                        "jump_url": data.get("jump_url"),
                                    })
                                logger.info(
                                    f"✅ Message envoyé sur '{categorie}' (ID: {message_id})"
                                )
                                sante_webhooks.enregistrer_succes(destination)
                                _acquitter("confirmee", resp.status)
                                return message_id

                            if resp.status == 429:
                                try:
                                    data = await resp.json()
                                    retry_after = float(data.get("retry_after", 1.0))
                                    derniere_limite_globale = bool(data.get("global", False))
                                except Exception:
                                    retry_after = 1.0
                                    derniere_limite_globale = False
                                if not (0 <= retry_after <= RETRY_AFTER_MAX_S):
                                    logger.error(
                                        "⏳ Retry-After de %.0fs sur '%s' > %ss — "
                                        "abandon contrôlé, aucun renvoi avant l'échéance",
                                        retry_after, categorie, RETRY_AFTER_MAX_S,
                                    )
                                    sante_webhooks.enregistrer_echec(
                                        destination, statut=429,
                                        erreur="Retry-After trop long",
                                    )
                                    _programmer_attente(
                                        webhook_url, retry_after,
                                        globale=derniere_limite_globale,
                                    )
                                    _acquitter("echouee", 429)
                                    return None
                                logger.warning(
                                    f"⏳ Rate limit Discord sur '{categorie}' — attente "
                                    f"de {retry_after:.2f}s (tentative {tentative + 1}/{MAX_TENTATIVES})"
                                )
                                await asyncio.sleep(retry_after)
                                continue

                            text = await resp.text()
                            logger.error(f"❌ Discord retourne {resp.status}: {text}")
                            sante_webhooks.enregistrer_echec(
                                destination,
                                statut=resp.status,
                                erreur=f"HTTP {resp.status}",
                            )
                            if resp.status >= 500:
                                # Un 5xx n'est pas une preuve de non-livraison :
                                # Discord a pu créer le message avant de répondre
                                # en erreur. On le traite comme ambigu.
                                logger.warning(
                                    "⚠️ Discord retourne %s sur '%s' — livraison "
                                    "incertaine, rejeu automatique retardé",
                                    resp.status, categorie,
                                )
                                _acquitter("incertaine", resp.status)
                            else:
                                _acquitter("echouee", resp.status)
                            # 1.7.4 : un 401/403/404 est une configuration cassée,
                            # pas un réseau capricieux : on garde le signal immédiat
                            # historique, une seule fois par catégorie/statut.
                            cle_flood = f"{categorie}:{resp.status}"
                            if (
                                resp.status in sante_webhooks.STATUTS_DEFINITIFS
                                and cle_flood not in _ERREURS_SIGNALLEES
                            ):
                                _ERREURS_SIGNALLEES.add(cle_flood)
                                if send_error_to_discord(
                                    "discord_sender",
                                    f"Envoi impossible sur '{categorie}' "
                                    f"(HTTP {resp.status}) : {text[:300]}",
                                    public=public,
                                ):
                                    sante_webhooks.marquer_alerte(destination)
                            return None
                    except asyncio.TimeoutError:
                        logger.error(
                            "❌ Timeout webhook sur '%s' (%ss) — livraison "
                            "incertaine, aucun renvoi",
                            categorie, TIMEOUT_S,
                        )
                        sante_webhooks.enregistrer_echec(
                            destination, erreur="timeout"
                        )
                        _acquitter("incertaine")
                        return None
                    except aiohttp.ClientError as exc:
                        logger.error(
                            "❌ Erreur réseau webhook sur '%s' : %s — livraison "
                            "incertaine, aucun renvoi",
                            categorie, type(exc).__name__,
                        )
                        sante_webhooks.enregistrer_echec(
                            destination, erreur=type(exc).__name__
                        )
                        _acquitter("incertaine")
                        return None

            logger.error(f"❌ Rate limit Discord persistant sur '{categorie}' après {MAX_TENTATIVES} tentatives")
            sante_webhooks.enregistrer_echec(
                destination, statut=429, erreur="429 persistant"
            )
            _programmer_attente(
                webhook_url, RETRY_AFTER_MAX_S,
                globale=derniere_limite_globale,
            )
            _acquitter("echouee", 429)
            send_error_to_discord(
                "discord_sender",
                f"Rate limit persistant sur '{categorie}' après {MAX_TENTATIVES} tentatives",
                public=public,
            )
            return None
        finally:
            # Succès, échec OU exception inattendue : la réservation ne doit
            # jamais survivre à l'envoi. Une exception non classée laisse la
            # livraison incertaine — aucune confirmation n'est inventée.
            if not acquittee:
                _finaliser_livraison(
                    empreinte, "incertaine", jeton=jeton, logique=logique
                )

    async def send_embed_with_file(
        self,
        categorie: str,
        embed: dict,
        fichier: bytes,
        nom_fichier: str = "carte.png",
        subcategory: Optional[str] = None,
        *,
        diagnostic: dict | None = None,
        identite_rejeu: str | None = None,
    ) -> Optional[str]:
        """Envoie un embed avec une PIÈCE JOINTE (l'image en grand format,
        sous l'embed — demande 07/10 pour les cartes de transit).

        Même garde-fous et rate-limit que send_embed. L'image est passée
        en multipart : `image` n'a PAS besoin d'être déclarée dans l'embed,
        Discord l'affiche automatiquement comme grande image unique.
        Retourne l'ID du message, None si échec (l'appelant dégrade sans
        image en re-postant l'embed seul).

        `diagnostic` (optionnel, P08) suit le même contrat que `send_embed`.
        `identite_rejeu` aussi : le repli texte + image d'une même annonce
        partage ainsi la même clé de rejeu.
        """
        _renseigner(diagnostic, "inconnue")
        identity = (
            self.identity_manager.get_sub_category(categorie, subcategory)
            if subcategory
            else self.identity_manager.get_category(categorie)
        )
        webhook_url = self.config.get_webhook(categorie)
        destination = sante_webhooks.etiquette(categorie)
        if not webhook_url:
            logger.error(
                "❌ send_embed_with_file(%s) : aucun webhook — envoi annulé",
                categorie,
            )
            _renseigner(diagnostic, "echouee")
            return None
        if not isinstance(embed, dict) or not (embed.get("title") or embed.get("description")):
            logger.error("❌ send_embed_with_file(%s) : embed invalide — envoi annulé", categorie)
            _renseigner(diagnostic, "echouee")
            return None

        # Grande image INTÉGRÉE à l'embed, à la fin du message (retour
        # 07/10 : « comme dans les messages du #lancements ») — la pièce
        # jointe est consommée par l'embed au lieu de flotter au-dessus.
        embed.setdefault("image", {"url": f"attachment://{nom_fichier}"})

        form = aiohttp.FormData()
        form.add_field("payload_json",
                       json.dumps({
                           "embeds": [embed],
                           "username": identity.name,
                           "avatar_url": identity.avatar_url,
                           "attachments": [{"id": 0, "filename": nom_fichier}],
                       }),
                       content_type="application/json")
        form.add_field("files[0]", fichier,
                       filename=nom_fichier,
                       content_type="image/png")

        url = f"{webhook_url}?wait=true"
        attente = _attente_restante(webhook_url)
        if attente > 0:
            logger.warning(
                "⏳ Envoi multipart '%s' reporté : rate limit encore actif "
                "pendant %.0fs",
                categorie, attente,
            )
            _renseigner(diagnostic, "echouee", 429)
            return None
        if identite_rejeu:
            empreinte = empreinte_livraison(
                categorie,
                identite_rejeu,
                subcategory=subcategory,
                webhook_url=webhook_url,
            )
            logique = empreinte_livraison_logique(
                categorie, identite_rejeu, subcategory=subcategory,
            )
        else:
            empreinte = _empreinte_message(
                categorie,
                {"embeds": [embed], "username": identity.name},
                False,
                subcategory,
                destination=_cle_webhook(webhook_url),
            )
            logique = _empreinte_message_logique(
                categorie,
                {"embeds": [embed], "username": identity.name},
                False,
                subcategory,
            )
        autorise, raison, jeton = _reserver_livraison(
            empreinte, logique=logique
        )
        if not autorise:
            logger.error(
                "❌ Envoi multipart '%s' bloqué : livraison %s récente, "
                "rejeu automatique refusé (aucune confirmation gravée)",
                categorie, raison,
            )
            _renseigner(diagnostic, "incertaine")
            return None
        MAX_TENTATIVES = 3
        acquittee = False

        def _acquitter(etat: str, statut: int | None = None) -> None:
            """Libère la réservation et publie le diagnostic, une seule fois."""
            nonlocal acquittee
            _finaliser_livraison(empreinte, etat, jeton=jeton, logique=logique)
            acquittee = True
            _renseigner(diagnostic, etat, statut)

        try:
            async with aiohttp.ClientSession() as session:
                for tentative in range(MAX_TENTATIVES):
                    # Même renouvellement que pour l'envoi simple : une carte
                    # multipart peut dépasser 60 s sans perdre sa réservation.
                    _renouveler_reservation(empreinte, jeton)
                    try:
                        async with session.post(
                            url, data=form, timeout=TIMEOUT_S
                        ) as resp:
                            if resp.status in (200, 201):
                                try:
                                    data = await resp.json()
                                    message_id = data.get("id")
                                except Exception:
                                    logger.error(
                                        "❌ Réponse 200 illisible (multipart) sur '%s' — "
                                        "livraison incertaine, aucun renvoi",
                                        categorie,
                                    )
                                    sante_webhooks.enregistrer_echec(
                                        destination, statut=200,
                                        erreur="réponse 200 illisible (multipart)",
                                    )
                                    _acquitter("incertaine", 200)
                                    return None
                                logger.info("✅ Message + image envoyé sur '%s' (ID: %s)",
                                            categorie, message_id)
                                sante_webhooks.enregistrer_succes(destination)
                                _acquitter("confirmee", resp.status)
                                return message_id
                            if resp.status == 429:
                                try:
                                    data = await resp.json()
                                    retry_after = float(data.get("retry_after", 1.0))
                                except Exception:
                                    retry_after = 1.0
                                if not (0 <= retry_after <= RETRY_AFTER_MAX_S):
                                    logger.error(
                                        "⏳ Retry-After de %.0fs (multipart) sur '%s' > %ss "
                                        "— abandon contrôlé, aucun renvoi avant l'échéance",
                                        retry_after, categorie, RETRY_AFTER_MAX_S,
                                    )
                                    sante_webhooks.enregistrer_echec(
                                        destination, statut=429,
                                        erreur="Retry-After trop long (multipart)",
                                    )
                                    _programmer_attente(webhook_url, retry_after)
                                    _acquitter("echouee", 429)
                                    return None
                                logger.warning(
                                    "⏳ Rate limit Discord sur '%s' — attente de %.2fs "
                                    "(tentative %d/%d)", categorie, retry_after,
                                    tentative + 1, MAX_TENTATIVES,
                                )
                                await asyncio.sleep(retry_after)
                                continue
                            text = await resp.text()
                            logger.error("❌ Discord retourne %s: %s", resp.status, text)
                            sante_webhooks.enregistrer_echec(
                                destination, statut=resp.status,
                                erreur=f"HTTP {resp.status}",
                            )
                            if resp.status >= 500:
                                logger.warning(
                                    "⚠️ Discord retourne %s (multipart) sur '%s' — "
                                    "livraison incertaine, rejeu automatique retardé",
                                    resp.status, categorie,
                                )
                                _acquitter("incertaine", resp.status)
                            else:
                                _acquitter("echouee", resp.status)
                            return None
                    except asyncio.TimeoutError:
                        logger.error(
                            "❌ Timeout multipart sur '%s' — livraison incertaine, "
                            "aucun renvoi", categorie,
                        )
                        sante_webhooks.enregistrer_echec(
                            destination, erreur="timeout multipart"
                        )
                        _acquitter("incertaine")
                        return None
                    except aiohttp.ClientError as exc:
                        logger.error("❌ Envoi multipart impossible sur '%s' : %s", categorie, exc)
                        sante_webhooks.enregistrer_echec(
                            destination, erreur=type(exc).__name__
                        )
                        _acquitter("incertaine")
                        return None

            logger.error("❌ Rate limit persistant (multipart) sur '%s'", categorie)
            sante_webhooks.enregistrer_echec(
                destination, statut=429, erreur="429 persistant multipart"
            )
            _programmer_attente(webhook_url, RETRY_AFTER_MAX_S)
            _acquitter("echouee", 429)
            return None
        finally:
            if not acquittee:
                _finaliser_livraison(
                    empreinte, "incertaine", jeton=jeton, logique=logique
                )

    async def edit_embed(
        self,
        categorie: str,
        message_id: str,
        embed: dict,
        webhook_url_override: str | None = None,
        *,
        statut_http: list[int] | None = None,
        diagnostic: dict | None = None,
    ) -> bool:
        """
        Modifie un message existant envoyé via webhook.

        `webhook_url_override` permet d'éditer un message du serveur
        public (le message privé et son miroir public n'ont pas le même
        webhook). Sans override, comportement historique inchangé.

        `statut_http` (optionnel) reçoit le code de réponse Discord : il
        permet à l'appelant de distinguer un message disparu (404) ou des
        droits perdus (403) d'une panne transitoire (5xx, réseau).

        `diagnostic` (optionnel, P09-C2) ajoute le code d'erreur Discord
        (`code`) et la nature de la livraison (`confirmee`, `echouee`,
        `incertaine`). Un 404 avec `code=10015` est un webhook inconnu, pas
        un message supprimé (`code=10008`).
        """
        if diagnostic is not None:
            diagnostic.clear()
            diagnostic.update({"livraison": "inconnue", "statut": None, "code": None})
        webhook_url = webhook_url_override or self.config.get_webhook(categorie)
        url = f"{webhook_url}/messages/{message_id}"
        payload = {"embeds": [embed]}

        try:
            async with aiohttp.ClientSession() as session:
                async with session.patch(
                    url, json=payload, timeout=TIMEOUT_S
                ) as resp:
                    if statut_http is not None:
                        statut_http.append(resp.status)
                    if resp.status in (200, 204):
                        if diagnostic is not None:
                            diagnostic.update({
                                "livraison": "confirmee", "statut": resp.status,
                            })
                        logger.info(f"✅ Message {message_id} modifié sur '{categorie}'")
                        return True
                    text = await resp.text()
                    code = None
                    try:
                        # On réutilise le corps déjà lu : `resp.json()` peut
                        # refuser un content-type non JSON alors que Discord
                        # renvoie bien un code dans le corps.
                        data = json.loads(text)
                        code = data.get("code") if isinstance(data, dict) else None
                    except Exception:
                        code = None
                    if diagnostic is not None:
                        diagnostic.update({
                            "livraison": (
                                "incertaine" if resp.status >= 500 or resp.status == 429
                                else "echouee"
                            ),
                            "statut": resp.status,
                            "code": code,
                        })
                    logger.error(f"❌ Discord retourne {resp.status}: {text}")
                    return False
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            if diagnostic is not None:
                diagnostic.update({"livraison": "incertaine", "statut": None})
            logger.error(
                "❌ Modification du message %s impossible sur '%s' : %s",
                message_id, categorie, type(exc).__name__,
            )
            return False

    async def delete_embed(
        self,
        categorie: str,
        message_id: str,
        webhook_url_override: str | None = None,
        *,
        diagnostic: dict | None = None,
    ) -> bool:
        """
        Supprime un message existant envoyé via webhook.

        `webhook_url_override` permet de retirer le miroir public (autre
        webhook que le message privé).

        Un 404 n'est plus un succès par défaut (G02-B3) : après une rotation
        de webhook, un message appartenant à l'ancien propriétaire répond
        exactement comme un message supprimé. Le 404 est donc qualifié par
        `continuite_discord` (présence réelle via le bot) : `absent` =
        succès idempotent, `ancien_proprietaire`/`indetermine` = échec — la
        trace BDD ne doit disparaître que sur une absence PROUVÉE.

        `diagnostic` reçoit `statut`, `code` et `etat` (valeurs de
        `continuite_discord`).
        """
        if diagnostic is not None:
            diagnostic.clear()
            diagnostic.update({"statut": None, "code": None, "etat": "inconnu"})
        webhook_url = webhook_url_override or self.config.get_webhook(categorie)
        if not webhook_url:
            logger.error(
                "❌ delete_embed(%s) : aucun webhook — retrait annulé", categorie
            )
            return False
        url = f"{webhook_url}/messages/{message_id}"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.delete(url, timeout=TIMEOUT_S) as resp:
                    if resp.status in (200, 204):
                        if diagnostic is not None:
                            diagnostic.update({
                                "statut": resp.status, "etat": continuite.EDITE,
                            })
                        logger.info(f"🗑️  Message {message_id} supprimé sur '{categorie}'")
                        return True
                    text = await resp.text()
                    code = None
                    try:
                        donnees = json.loads(text)
                        code = (
                            donnees.get("code")
                            if isinstance(donnees, dict) else None
                        )
                    except Exception:
                        code = None
                    if resp.status == 404:
                        etat = await continuite.qualifier_echec(
                            message_id, webhook_url,
                            statut=404, code=code,
                        )
                        if diagnostic is not None:
                            diagnostic.update({
                                "statut": 404, "code": code, "etat": etat,
                            })
                        if etat == continuite.ABSENT:
                            logger.info(
                                "🗑️  Message %s déjà absent sur '%s' — retrait confirmé",
                                message_id, categorie,
                            )
                            return True
                        logger.warning(
                            "⚠️  Message %s NON retiré sur '%s' (%s, code %s) — "
                            "trace conservée",
                            message_id, categorie, etat, code,
                        )
                        return False
                    logger.error(f"❌ Discord retourne {resp.status}: {text}")
                    if diagnostic is not None:
                        diagnostic.update({"statut": resp.status, "code": code})
                    return False
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            if diagnostic is not None:
                diagnostic.update({"etat": continuite.TEMPORAIRE})
            logger.error(
                "❌ Suppression du message %s impossible sur '%s' : %s",
                message_id, categorie, type(exc).__name__,
            )
            return False

# Instance unique importable : `from sentinelle.core.discord_sender import discord_sender`
discord_sender = DiscordSender()
