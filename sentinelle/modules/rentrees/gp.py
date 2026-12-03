"""Acquisition GP Space-Track pour les rentrées — TLE ou OMM.

Une seule requête groupée par heure au maximum. Le cache persistant vit dans
`source_state` du module `rentrees` ; ce module ne fait que parler HTTP et
normaliser. Il ne décide pas de la cadence : le service la contrôle avant de
l'appeler.

La classe `gp` de Space-Track expose les derniers éléments orbitaux. Selon la
réponse, les champs utiles sont `TLE_LINE1`/`TLE_LINE2` ou les champs OMM.
Aucun secret n'est journalisé.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

BASE_URL_DEFAUT = "https://www.space-track.org"


def _parse_datetime(valeur: Any) -> datetime | None:
    if isinstance(valeur, datetime):
        return valeur if valeur.tzinfo else valeur.replace(tzinfo=timezone.utc)
    if not valeur:
        return None
    try:
        texte = str(valeur).replace("Z", "+00:00")
        date = datetime.fromisoformat(texte)
    except (TypeError, ValueError):
        return None
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


def _norad_depuis_ligne2(ligne2: str) -> str:
    texte = str(ligne2 or "").strip()
    if len(texte) >= 7:
        return texte[2:7].strip()
    return ""


def normaliser_gp(brut: dict, norad_demande: str | None = None) -> dict | None:
    """Normalise une ligne GP, ou None si elle n'est pas exploitable.

    Le NORAD demandé sert de garde : une réponse intervertie ne doit jamais
    être attribuée au mauvais objet. Le TLE est préféré à l'OMM lorsque les
    deux sont présents.
    """
    if not isinstance(brut, dict):
        return None
    norad = str(brut.get("NORAD_CAT_ID") or "").strip()
    l1 = str(brut.get("TLE_LINE1") or brut.get("LINE1") or "").strip()
    l2 = str(brut.get("TLE_LINE2") or brut.get("LINE2") or "").strip()
    if l1 and l2:
        norad_l2 = _norad_depuis_ligne2(l2)
        if not norad:
            norad = norad_l2
        if norad_demande and str(norad) != str(norad_demande):
            logger.warning(
                "GP ignoré : NORAD réponse %s != demandé %s", norad, norad_demande
            )
            return None
        if norad_l2 and str(norad_l2) != str(norad):
            logger.warning(
                "GP ignoré : NORAD ligne 2 %s != champ %s", norad_l2, norad
            )
            return None
        if len(l1) < 60 or len(l2) < 60:
            logger.warning("GP ignoré : lignes TLE trop courtes pour %s", norad)
            return None
        epoque = _parse_datetime(brut.get("EPOCH"))
        return {
            "norad": str(norad),
            "l1": l1,
            "l2": l2,
            "omm": None,
            "epoch": epoque.isoformat() if epoque else None,
            "source": "space-track-gp-tle",
        }

    champs_omm = (
        "EPOCH", "MEAN_MOTION", "ECCENTRICITY", "INCLINATION",
        "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY",
        "EPHEMERIS_TYPE", "CLASSIFICATION_TYPE", "NORAD_CAT_ID",
        "ELEMENT_SET_NO", "REV_AT_EPOCH", "BSTAR",
        "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
    )
    if not norad or not all(brut.get(champ) not in (None, "") for champ in champs_omm):
        return None
    if norad_demande and str(norad) != str(norad_demande):
        logger.warning(
            "GP OMM ignoré : NORAD réponse %s != demandé %s", norad, norad_demande
        )
        return None
    omm = {}
    for champ in champs_omm:
        valeur = brut.get(champ)
        if champ == "NORAD_CAT_ID":
            omm[champ] = int(float(valeur))
        elif champ in ("CLASSIFICATION_TYPE",):
            omm[champ] = str(valeur)
        elif champ in ("EPOCH",):
            omm[champ] = str(valeur)
        else:
            try:
                omm[champ] = float(valeur)
            except (TypeError, ValueError):
                omm[champ] = valeur
    epoque = _parse_datetime(brut.get("EPOCH"))
    if epoque is not None:
        # Skyfield/sgp4 attend des microsecondes explicites.
        omm["EPOCH"] = epoque.strftime("%Y-%m-%dT%H:%M:%S.%f")
    omm["OBJECT_ID"] = str(
        brut.get("OBJECT_ID") or brut.get("INTLDESG") or ""
    )
    omm["OBJECT_NAME"] = str(brut.get("OBJECT_NAME") or f"NORAD {norad}")
    return {
        "norad": str(norad),
        "l1": None,
        "l2": None,
        "omm": omm,
        "epoch": epoque.isoformat() if epoque else None,
        "source": "space-track-gp-omm",
    }


def fetch_gp(
    session: requests.Session,
    norads: list[str],
    base_url: str = BASE_URL_DEFAUT,
    timeout: int = 30,
) -> dict[str, dict]:
    """UNE requête GP groupée. Lève en cas d'échec HTTP/global.

    Un objet absent de la réponse n'est pas une erreur : le service le note
    comme absent pour ne pas le redemander avant la prochaine fenêtre horaire.
    """
    ids = ",".join(sorted({str(n).strip() for n in norads if str(n).strip()}))
    if not ids:
        return {}
    url = (
        f"{base_url.rstrip('/')}/basicspacedata/query/class/gp/"
        f"NORAD_CAT_ID/{ids}/format/json"
    )
    reponse = session.get(url, timeout=timeout)
    reponse.raise_for_status()
    donnees = reponse.json()
    if isinstance(donnees, dict):
        if donnees.get("error"):
            raise RuntimeError(f"Space-Track GP : {donnees['error']}")
        donnees = [donnees]
    resultat: dict[str, dict] = {}
    for brut in donnees or []:
        norad = str((brut or {}).get("NORAD_CAT_ID") or "").strip()
        fiche = normaliser_gp(brut, norad_demande=norad or None)
        if fiche:
            resultat[fiche["norad"]] = fiche
    return resultat
