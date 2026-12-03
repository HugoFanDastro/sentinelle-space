"""
📖 SENTINELLE SPATIALE — ANECDOTES du serveur communautaire (05/11/2026)

Décision du 05/11 : « on fera une liste propre au nouveau serveur : mets-y
déjà l'entièreté des 42 anecdotes en cours de diffusion / déjà diffusées ».

Ce module tient donc un pool **SÉPARÉ** de celui du privé :

  - à la première exécution, il COPIE les 42 graines (+ les anecdotes déjà
    générées par Gemini côté privé) dans son propre état ;
  - il n'appelle JAMAIS Gemini : zéro API, zéro coût, et le pool public ne
    peut pas épuiser le stock privé ;
  - le pool épuisé → rotation (les vues repartent à zéro), jamais de trou ;
  - un seul envoi par SEMAINE (lundi 07h), dans `WEBHOOK_PUBLIC_ANECDOTES`
    — décision 05/11 : le public reçoit UNE anecdote par semaine, pas une
    par jour comme le privé ;
  - l'image n'est jointe que si `anecdote_images` contient une association
    pour CE titre (demande 16/11) ; sinon la carte reste sans image.

Pourquoi ne pas réutiliser `anecdotes_service` : son état (`vues`, `generes`,
`memoire_init`) est la mémoire du serveur privé. Écrire dedans depuis le public
mélangerait les deux rotations — exactement le bug « compteur bloqué à 1/42 »
du 02/10, en pire.
"""

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sentinelle.core import database as db
from sentinelle.core import public_style
from sentinelle.core.config import config
from sentinelle.core.discord_sender import discord_sender
from sentinelle.core.ref_generator import ref_evenement
from sentinelle.modules.anecdotes.anecdotes_service import toutes_les_anecdotes

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")
ETAT_MODULE = "anecdotes_public"


def _etat() -> dict:
    etat = db.charger_state(ETAT_MODULE)
    return (etat.get("donnees_etat") or {}) if etat else {}


def semaine_cle() -> str:
    """Clé de la semaine ISO (ex. « 2026-W45 ») : verrou hebdomadaire."""
    return datetime.now(timezone.utc).astimezone(PARIS).strftime("%G-W%V")


def _sauver(donnees: dict) -> None:
    db.sauvegarder_state(
        module=ETAT_MODULE,
        dernier_id_traite=datetime.now(timezone.utc).isoformat(),
        donnees_etat=donnees,
    )


def _initialiser() -> dict:
    """Copie le pool du privé dans un état PROPRE au serveur public."""
    pool = [
        {
            "titre": a["titre"],
            "texte": a["texte"],
            **({"source": a["source"]} if a.get("source") else {}),
        }
        for a in toutes_les_anecdotes()
        if a.get("titre") and a.get("texte")
    ]
    donnees = {"pool": pool, "vues": [], "derniere_semaine": None}
    _sauver(donnees)
    logger.info("Pool public d'anecdotes initialisé : %d transmission(s)", len(pool))
    return donnees


def _prochaine(pool: list[dict], vues: list[int]) -> tuple[int, dict] | None:
    if not pool:
        return None
    vus = set(vues)
    restants = [i for i in range(len(pool)) if i not in vus]
    if not restants:
        # Pool épuisé : rotation, pas de génération (zéro appel API).
        restants = list(range(len(pool)))
    index = restants[0]
    return index, pool[index]


def run_anecdotes_public(dry_run: bool = False) -> int:
    """Une transmission cosmique par SEMAINE (lundi 07h). 1 = envoyée."""
    url = config.get_webhook_public("anecdotes")
    if not url:
        return 0

    etat = _etat()
    if not etat.get("pool"):
        if dry_run:
            return 0
        etat = _initialiser()

    semaine = semaine_cle()
    if etat.get("derniere_semaine") == semaine:
        logger.info("Transmission publique déjà envoyée cette semaine (%s)", semaine)
        return 0

    pool = etat["pool"]
    vues = [i for i in etat.get("vues", []) if isinstance(i, int)]
    choix = _prochaine(pool, vues)
    if choix is None:
        logger.warning("Pool public vide — aucune transmission")
        return 0

    index, anecdote = choix
    deja_vues = len(vues)
    if deja_vues >= len(pool):
        vues = []          # rotation : on repart de zéro
        deja_vues = 0

    reference = ref_evenement(
        "anecdotes",
        datetime.now(timezone.utc),
        f"PUB{index + 1}",
    )
    image = db.get_anecdote_image(anecdote["titre"])
    payload = public_style.anecdote_embed(
        anecdote["titre"],
        anecdote["texte"],
        deja_vues + 1,
        len(pool),
        reference,
        image_url=image["image_url"] if image else None,
        image_credit=image.get("credit") if image else None,
        source=anecdote.get("source"),
    )

    if dry_run:
        logger.info("[DRY-RUN] Anecdote publique : %s", anecdote["titre"])
        return 1

    from sentinelle.core.roles_publics import mention_role

    mention = mention_role("anecdotes")
    message_id = asyncio.run(
        discord_sender.send_embed(
            "anecdotes",
            payload,
            username=public_style.PUBLIC_NAME,
            avatar_url=public_style.PUBLIC_AVATAR,
            webhook_url_override=url,
            content=mention,
            allowed_mentions={"parse": ["roles"]} if mention else None,
            public=True,
        )
    )
    if not message_id:
        logger.error("Échec de la transmission publique (retry au prochain cycle)")
        return 0

    vues.append(index)
    etat["vues"] = vues
    etat["derniere_semaine"] = semaine
    _sauver(etat)
    logger.info("Transmission publique envoyée : %s", anecdote["titre"])
    return 1
