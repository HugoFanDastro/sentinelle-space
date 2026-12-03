"""
🛰️ SENTINELLE SPATIALE — Santé externe (heartbeat SORTANT)

Décision 05/11/2026 : la Sentinelle ne peut pas s'alerter elle-même
quand elle est morte (VM éteinte, réseau coupé, process tué). Un ping
ENTRANT exigerait en plus d'ouvrir un port HTTP sur la VM — contraire
au principe « 100 % passif, zéro surface d'attaque ».

Le seul modèle qui détecte une VM silencieuse est le **dead man's
switch** externe : on pousse un heartbeat sortant toutes les 5 min vers
un service de surveillance (healthchecks.io ou équivalent). Le service
reste MUET tant que les pings arrivent et alerte dès qu'ils cessent
(period + grace configurés côté service, ex. 5 min + 5 min).

Règles de sûreté :
  - `SANTE_PING_URL` absente du .env → fonctionnalité DÉSACTIVÉE,
    aucun appel réseau, aucun bruit dans les logs ;
  - un échec (timeout, DNS, HTTP 4xx/5xx) est journalisé en DEBUG et
    JAMAIS propagé : couper la boucle de veille parce que le service
    de surveillance est injoignable serait pire que le problème ;
  - aucun message Discord en cas d'échec : si le réseau est coupé, le
    message d'alerte ne partirait pas non plus (le service externe est
    justement là pour ça) ;
  - l'URL de ping est un SECRET (quiconque l'a peut simuler des
    heartbeats) : elle vit dans le .env, jamais dans un fichier suivi.
"""

import logging
import os
import time

import requests

logger = logging.getLogger(__name__)

#: Un heartbeat toutes les 5 min — à faire correspondre au « Period »
#: du service externe (grace 5 min côté service = alerte après 10 min).
INTERVALLE_S = 300
#: Timeout court : on ne bloque jamais la boucle de veille plus de 5 s.
TIMEOUT_S = 5

_dernier_ping = 0.0


def url_ping() -> str:
    """URL de heartbeat configurée ("" si la fonctionnalité est off)."""
    return os.getenv("SANTE_PING_URL", "").strip()


def ping_sante(force: bool = False, maintenant: float | None = None) -> bool:
    """Envoie un heartbeat si l'intervalle est écoulé.

    Retourne True seulement si un ping a été TENTÉ et accepté (< 400).
    False sinon : désactivé, throttlé, ou échec réseau/HTTP.
    Ne lève JAMAIS d'exception (garantie testée).
    """
    global _dernier_ping

    url = url_ping()
    if not url:
        return False

    instant = time.monotonic() if maintenant is None else maintenant
    if not force and (instant - _dernier_ping) < INTERVALLE_S:
        return False
    _dernier_ping = instant

    try:
        reponse = requests.get(url, timeout=TIMEOUT_S)
        if reponse.status_code < 400:
            logger.debug("Heartbeat santé envoyé (HTTP %s)", reponse.status_code)
            return True
        logger.debug("Heartbeat santé refusé (HTTP %s)", reponse.status_code)
    except Exception as exc:  # réseau, DNS, timeout, proxy…
        logger.debug("Heartbeat santé impossible : %s", type(exc).__name__)
    return False


def reinitialiser_throttle() -> None:
    """Remet le chrono interne à zéro — utilisé par les tests."""
    global _dernier_ping
    _dernier_ping = 0.0
