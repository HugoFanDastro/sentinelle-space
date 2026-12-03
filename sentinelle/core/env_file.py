"""Chargement du fichier d'environnement de Sentinelle.

Par défaut, le comportement historique est conservé : le `.env` de la
racine du projet est chargé s'il existe, silencieusement absent sinon.

La variable ``SENTINELLE_ENV_FILE`` permet de désigner un fichier hors du
projet (par exemple un secret local hors OneDrive). Quand elle est définie,
le fichier doit exister et être lisible : aucun repli silencieux vers
l'ancien `.env` n'est effectué. Les valeurs ne sont jamais journalisées ni
affichées par ce module.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

#: Racine du projet (sentinelle/core/env_file.py -> remonte de 3 niveaux).
BASE_DIR = Path(__file__).resolve().parents[2]

#: Nom de la variable qui choisit le fichier d'environnement.
VARIABLE_ENV_FILE = "SENTINELLE_ENV_FILE"


def _chemin_env(
    valeur: str | Path | None = None,
    defaut: str | Path | None = None,
) -> tuple[Path, bool]:
    """Retourne (chemin, explicite) sans lire le fichier."""
    if valeur is None:
        explicite = VARIABLE_ENV_FILE in os.environ
        brute = os.environ.get(VARIABLE_ENV_FILE)
    else:
        explicite = True
        brute = valeur
    if isinstance(brute, Path):
        return brute.expanduser(), explicite
    if brute is None:
        return Path(defaut).expanduser() if defaut is not None else BASE_DIR / ".env", explicite
    texte = str(brute).strip()
    if not texte:
        raise RuntimeError(
            f"{VARIABLE_ENV_FILE} est défini mais vide : configuration invalide"
        )
    return Path(texte).expanduser(), explicite


def charger_env(
    valeur: str | Path | None = None,
    *,
    defaut: str | Path | None = None,
) -> Path:
    """Charge l'environnement et retourne le chemin utilisé.

    - sans ``SENTINELLE_ENV_FILE`` : ``.env`` du projet, comportement
      historique (absent = pas d'erreur) ;
    - avec ``SENTINELLE_ENV_FILE`` : le fichier doit exister et être
      lisible, sinon une erreur explicite est levée sans repli ;
    - une variable définie mais vide est une configuration invalide :
      aucun repli silencieux vers le ``.env`` du projet ;
    - ``override=False`` : une variable déjà présente dans l'environnement
      garde sa priorité, comme avec ``load_dotenv`` auparavant.
    """
    chemin, explicite = _chemin_env(valeur, defaut)

    if explicite:
        try:
            if not chemin.is_file():
                raise FileNotFoundError(chemin)
            if not os.access(chemin, os.R_OK):
                raise PermissionError(chemin)
        except OSError:
            raise RuntimeError(
                f"{VARIABLE_ENV_FILE} est défini mais le fichier est "
                f"introuvable ou inaccessible : {chemin}"
            ) from None

    try:
        load_dotenv(chemin, override=False)
    except (OSError, UnicodeError):
        if explicite:
            raise RuntimeError(
                f"{VARIABLE_ENV_FILE} est défini mais le fichier est "
                f"illisible : {chemin}"
            ) from None
        raise

    return chemin
