"""Résolution des sites d'observation configurés.

La production privée utilise historiquement les clés ``site_alpha`` et
``site_beta``. Elles restent prioritaires lorsqu'elles existent, afin que
le comportement déployé soit strictement inchangé. Un déploiement neuf peut
nommer ses sites librement : les calculs topocentriques utilisent alors les
deux premiers sites déclarés dans ``config.yaml``.

Le module ne fixe aucune coordonnée : tout vient de ``config.LIEUX`` et de son
champ ``nom``. Les clés restent des identifiants techniques stables (elles sont
stockées en base) ; les noms ne servent qu'à l'affichage.
"""

from __future__ import annotations

from sentinelle.core.config import config

CLE_PRINCIPALE_HISTORIQUE = "site_alpha"
CLE_SECONDAIRE_HISTORIQUE = "site_beta"
# Fiches de transit héritées : même point que le site principal historique.
HERITAGE = {"montpellier": CLE_PRINCIPALE_HISTORIQUE}


def cles_lieux() -> list[str]:
    """Clés des sites déclarés, site principal et secondaire en tête.

    L'ordre est déterministe : ``site_alpha`` puis ``site_beta`` s'ils existent,
    sinon les deux premiers sites du fichier de configuration. Les autres
    sites suivent dans leur ordre de déclaration.
    """
    lieux = config.LIEUX or {}
    cles = list(lieux)
    if not cles:
        return []

    if CLE_PRINCIPALE_HISTORIQUE in lieux:
        principal = CLE_PRINCIPALE_HISTORIQUE
    else:
        principal = cles[0]

    reste = [cle for cle in cles if cle != principal]
    if CLE_SECONDAIRE_HISTORIQUE in reste:
        secondaire = CLE_SECONDAIRE_HISTORIQUE
    elif reste:
        secondaire = reste[0]
    else:
        secondaire = None

    ordonnees = [principal]
    if secondaire:
        ordonnees.append(secondaire)
    ordonnees.extend(cle for cle in cles if cle not in ordonnees)
    return ordonnees


def cle_principale() -> str:
    """Clé du site principal (``site_alpha`` en production historique)."""
    cles = cles_lieux()
    return cles[0] if cles else CLE_PRINCIPALE_HISTORIQUE


def cle_secondaire() -> str | None:
    """Clé du site secondaire, ou ``None`` si un seul site est configuré."""
    cles = cles_lieux()
    return cles[1] if len(cles) > 1 else None


def nom_lieu(cle) -> str:
    """Nom affichable d'un lieu, sans jamais exposer de coordonnée.

    Les fiches héritées ``montpellier`` désignent le site principal historique.
    À défaut de ``nom`` dans la configuration, la clé est humanisée.
    """
    texte = str(cle or "")
    texte = HERITAGE.get(texte, texte)
    infos = (config.LIEUX or {}).get(texte) or {}
    nom = infos.get("nom")
    if nom:
        return str(nom)
    return texte.replace("_", " ") or "Site"
