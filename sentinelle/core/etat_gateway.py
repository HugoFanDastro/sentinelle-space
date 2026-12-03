"""État de connexion de la gateway Discord (P07, 28/11/2026).

discord.py gère déjà la reconnexion native et les événements `on_disconnect`
/ `on_resumed`. Ce module ne reconnecte RIEN : il ne fait que dater les
transitions afin que le superviseur puisse distinguer un hoquet temporaire
d'une déconnexion durable, sans ajouter une seconde boucle concurrente.

L'état est volontairement en mémoire : un redémarrage du processus recrée
la gateway et repart d'un état neuf. Le watchdog applique un délai de
grâce, puis alerte une seule fois ; le retour est annoncé par le
superviseur.

Délai réel de détection : la déconnexion doit durer au moins 10 min,
mais le superviseur ne la lit qu'à son battement de 15 min. Selon la
position du battement, l'alerte arrive donc normalement entre 10 et
25 min après le début de la panne. Ce n'est pas un second mécanisme de
reconnexion : discord.py reste seul responsable de la reprise.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

#: Une déconnexion n'est « durable » qu'après ce délai. Les reconnexions
#: observées en production (13:09:45 le 28/11) ont duré moins d'une seconde.
SEUIL_DECONNEXION = timedelta(minutes=10)

_VERROU = threading.Lock()
_ETAT: dict = {
    "configuree": False,
    "connectee": False,
    "depuis": None,
    "derniere_connexion": None,
    "derniere_deconnexion": None,
    "raison": "",
}


def _maintenant(maintenant: datetime | None) -> datetime:
    return maintenant or datetime.now(timezone.utc)


def configurer(active: bool, maintenant: datetime | None = None) -> None:
    """Déclare la gateway configurée (token + serveur) ou désactivée.

    Le premier appel arme le chronomètre de démarrage : si la gateway ne
    se connecte jamais, le watchdog pourra le signaler après le seuil.
    """
    instant = _maintenant(maintenant)
    with _VERROU:
        if not active:
            _ETAT.update(
                configuree=False,
                connectee=False,
                depuis=None,
                derniere_connexion=None,
                derniere_deconnexion=None,
                raison="",
            )
            return
        deja_configuree = _ETAT["configuree"]
        _ETAT["configuree"] = True
        if not deja_configuree:
            _ETAT.update(
                connectee=False,
                depuis=instant,
                derniere_connexion=None,
                derniere_deconnexion=None,
                raison="démarrage de la gateway",
            )


def connectee(maintenant: datetime | None = None) -> None:
    """Marque la gateway connectée (on_ready / on_resumed)."""
    instant = _maintenant(maintenant)
    with _VERROU:
        if not _ETAT["configuree"]:
            return
        _ETAT.update(
            connectee=True,
            depuis=instant,
            derniere_connexion=instant,
            raison="",
        )


def deconnectee(raison: str = "", maintenant: datetime | None = None) -> None:
    """Marque la gateway déconnectée sans toucher à la reconnexion native."""
    instant = _maintenant(maintenant)
    with _VERROU:
        if not _ETAT["configuree"]:
            return
        if _ETAT["connectee"] or _ETAT["depuis"] is None:
            _ETAT.update(
                connectee=False,
                depuis=instant,
                derniere_deconnexion=instant,
            )
        _ETAT["raison"] = str(raison or "")[:200]


def etat(maintenant: datetime | None = None) -> dict:
    """Photographie de l'état, avec la durée et le verdict « durable »."""
    instant = _maintenant(maintenant)
    with _VERROU:
        copie = dict(_ETAT)
    depuis = copie["depuis"]
    duree = timedelta(0)
    if depuis is not None:
        duree = max(timedelta(0), instant - depuis)
    durable = bool(
        copie["configuree"]
        and not copie["connectee"]
        and depuis is not None
        and duree >= SEUIL_DECONNEXION
    )
    copie["deconnectee_depuis_s"] = int(duree.total_seconds())
    copie["durable"] = durable
    return copie


def reinitialiser() -> None:
    """Réinitialise l'état — réservé aux tests."""
    with _VERROU:
        _ETAT.update(
            configuree=False,
            connectee=False,
            depuis=None,
            derniere_connexion=None,
            derniere_deconnexion=None,
            raison="",
        )
