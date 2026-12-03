"""Santé des destinations webhook (P07, 28/11/2026).

Les modules savent déjà qu'un envoi a échoué (code retour, trace locale),
mais aucune mémoire ne distinguait un 503 passager d'un webhook mort
depuis plusieurs cycles. Ce module tient un compteur par destination
LOGIQUE (`prive:apod`, `public:logs`, …), jamais par URL : aucune valeur
du `.env` ne peut donc apparaître dans un message ou un journal.

Le superviseur consulte ces compteurs à son battement de 15 min. Il est
le seul à envoyer les alertes et les rétablissements, ce qui évite les
boucles : `discord_sender` ne poste jamais une alerte de santé
directement, sauf le signal immédiat d'un 401/403/404 déjà historique.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

#: Trois échecs consécutifs, ou 15 min de panne, suffisent pour parler.
SEUIL_ECHECS = 3
SEUIL_DUREE = timedelta(minutes=15)

#: Un webhook révoqué, supprimé ou sans droits ne guérira pas seul.
STATUTS_DEFINITIFS = frozenset({401, 403, 404})

_VERROU = threading.Lock()


@dataclass
class _EtatWebhook:
    echecs_consecutifs: int = 0
    premier_echec: datetime | None = None
    dernier_echec: datetime | None = None
    dernier_statut: int | None = None
    dernier_type: str = ""
    alerte_envoyee: bool = False
    retabli: bool = False
    dernier_succes: datetime | None = None


_ETATS: dict[str, _EtatWebhook] = {}


def _maintenant(maintenant: datetime | None) -> datetime:
    return maintenant or datetime.now(timezone.utc)


def etiquette(categorie: str, public: bool = False) -> str:
    """Nom logique d'une destination, sans URL ni identifiant de webhook."""
    nom = (categorie or "inconnu").strip().lower().replace(" ", "_")
    return f"{'public' if public else 'prive'}:{nom or 'inconnu'}"


def _etat(destination: str) -> _EtatWebhook:
    return _ETATS.setdefault(destination, _EtatWebhook())


def _durable(etat: _EtatWebhook, maintenant: datetime) -> bool:
    if etat.echecs_consecutifs <= 0:
        return False
    if etat.dernier_statut in STATUTS_DEFINITIFS:
        return True
    if etat.echecs_consecutifs >= SEUIL_ECHECS:
        return True
    if etat.premier_echec is not None:
        return (maintenant - etat.premier_echec) >= SEUIL_DUREE
    return False


def enregistrer_echec(
    destination: str,
    *,
    statut: int | None = None,
    erreur: str = "",
    maintenant: datetime | None = None,
) -> bool:
    """Compte un échec et retourne True si la panne est déjà durable."""
    instant = _maintenant(maintenant)
    with _VERROU:
        etat = _etat(destination)
        etat.echecs_consecutifs += 1
        etat.retabli = False
        if etat.premier_echec is None:
            etat.premier_echec = instant
        etat.dernier_echec = instant
        etat.dernier_statut = statut
        # On ne conserve que le type d'erreur : jamais l'URL, jamais le corps.
        etat.dernier_type = str(erreur or "")[:120]
        return _durable(etat, instant)


def enregistrer_succes(destination: str, maintenant: datetime | None = None) -> bool:
    """Remet le compteur à zéro ; True si une alerte était active."""
    instant = _maintenant(maintenant)
    with _VERROU:
        etat = _ETATS.get(destination)
        if etat is None:
            return False
        alerte_active = bool(etat.alerte_envoyee)
        etat.echecs_consecutifs = 0
        etat.premier_echec = None
        etat.dernier_echec = None
        etat.dernier_statut = None
        etat.dernier_type = ""
        etat.dernier_succes = instant
        etat.retabli = alerte_active
        return alerte_active


def marquer_alerte(destination: str) -> None:
    """Empêche le superviseur de répéter l'alerte pendant le même incident."""
    with _VERROU:
        _etat(destination).alerte_envoyee = True


def marquer_retablissement(destination: str) -> None:
    """Acquitte le message de rétablissement après son envoi."""
    with _VERROU:
        etat = _ETATS.get(destination)
        if etat is not None:
            etat.alerte_envoyee = False
            etat.retabli = False


def etat(destination: str, maintenant: datetime | None = None) -> dict:
    """Photographie sérialisable d'une destination."""
    instant = _maintenant(maintenant)
    with _VERROU:
        etat = _ETATS.get(destination)
        if etat is None:
            return {
                "destination": destination,
                "echecs": 0,
                "duree_s": 0,
                "statut": None,
                "type": "",
                "durable": False,
                "alerte_envoyee": False,
                "retabli": False,
            }
        duree = (
            max(timedelta(0), instant - etat.premier_echec)
            if etat.premier_echec is not None
            else timedelta(0)
        )
        return {
            "destination": destination,
            "echecs": etat.echecs_consecutifs,
            "duree_s": int(duree.total_seconds()),
            "statut": etat.dernier_statut,
            "type": etat.dernier_type,
            "durable": _durable(etat, instant),
            "alerte_envoyee": etat.alerte_envoyee,
            "retabli": etat.retabli,
        }


def etats(maintenant: datetime | None = None) -> dict[str, dict]:
    """Toutes les destinations connues, sans exposer les URL."""
    with _VERROU:
        destinations = list(_ETATS)
    return {destination: etat(destination, maintenant) for destination in destinations}


def reinitialiser() -> None:
    """Réinitialise tous les compteurs — réservé aux tests."""
    with _VERROU:
        _ETATS.clear()
