"""Rotation contrôlée des webhooks Discord (G02-B3).

Ce module ne fait AUCUN appel réseau : il porte la logique vérifiable de
l'outil (`scripts/rotation_webhooks.py`), pour qu'elle soit testable sans
Discord ni SSH.

Principes :

- **Deux lots** décidés en G02-B2 : socle/trafic rapide, puis éditoriaux.
- **Journal sans secret** : il ne contient que des catégories, des états,
  des horodatages et des empreintes SHA-256 tronquées. Une URL n'y entre
  jamais — le journal peut donc être relu, copié ou audité sans risque.
- **Idempotence** : une reprise après coupure ne recrée pas un webhook
  déjà créé. L'URL réellement créée est écrite immédiatement dans un
  fichier de staging protégé sur la VM ; le journal ne stocke que son
  empreinte. La reprise compare l'empreinte de la valeur présente dans le
  `.env` à celle du journal.
- **Réécriture atomique** : le `.env` est réécrit ligne par ligne, les
  variables hors périmètre sont conservées telles quelles, puis remplacé
  par `os.replace` (jamais d'écriture en place).
- **ACL Windows réelles** : `icacls` (héritage coupé, utilisateur + SYSTEM
  + Administrateurs). `chmod 600` ne suffit pas sur NTFS.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

#: Lots validés en G02-B2 (socle/trafic rapide, puis éditoriaux).
LOTS: dict[int, tuple[str, ...]] = {
    1: (
        "logs",
        "apod",
        "ciel_du_jour",
        "lancements",
        "aurores",
        "geocroiseurs",
        "transits",
    ),
    2: (
        "missions",
        "exoplanetes",
        "cosmos_violent",
        "cometes",
        "meteores",
        "eclipses",
    ),
}

#: Catégories historiques hors lots (jamais touchées par cet outil).
HORS_LOTS = ("anecdotes",)

ETATS = (
    "a_creer",
    "cree",
    "ecrit_oracle",
    "ecrit_local",
    "valide",
    "echec",
    "ambigu",
    "intervention",
    "restaure",
)

#: Variable qui désigne le fichier de secrets hors du projet.
VARIABLE_ENV_FILE = "SENTINELLE_ENV_FILE"

MOTIF_WEBHOOK = re.compile(
    r"^https://discord(?:app)?\.com/api/webhooks/(\d+)/([A-Za-z0-9_-]{20,})$"
)

JOURNAL_VERSION = 1


def variable(categorie: str) -> str:
    return f"WEBHOOK_{categorie.upper()}"


def empreinte(valeur: str) -> str:
    """Empreinte courte d'une valeur — jamais la valeur elle-même."""
    return hashlib.sha256((valeur or "").encode("utf-8")).hexdigest()[:16]


def url_valide(url: str) -> bool:
    return bool(MOTIF_WEBHOOK.match((url or "").strip()))


def chemin_env(defaut: Path) -> Path:
    """Fichier de secrets réellement utilisé, sans repli silencieux.

    Même règle que `sentinelle.core.env_file` :

    - variable absente → fichier par défaut (racine du projet) ;
    - variable définie → ce chemin, qu'il existe ou non ;
    - variable définie mais vide → configuration invalide.
    """
    if VARIABLE_ENV_FILE not in os.environ:
        return Path(defaut).expanduser()
    brute = (os.environ.get(VARIABLE_ENV_FILE) or "").strip()
    if not brute:
        raise ValueError(
            f"{VARIABLE_ENV_FILE} est défini mais vide : configuration invalide"
        )
    return Path(brute).expanduser()


def cle_gemini_valide(cle: str) -> bool:
    """Forme minimale d'une clé : non vide, sans espace, longueur bornée."""
    texte = (cle or "").strip()
    return 20 <= len(texte) <= 512 and not any(c.isspace() for c in texte)


def maintenant_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Journal ──────────────────────────────────────────────────────

def journal_vide(lot: int) -> dict:
    return {
        "version": JOURNAL_VERSION,
        "lot": int(lot),
        "demarre": maintenant_iso(),
        "categories": {},
    }


def charger_journal(chemin: Path) -> dict:
    """Journal existant, ou journal vide. Jamais d'exception de format."""
    try:
        donnees = json.loads(Path(chemin).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}
    if not isinstance(donnees, dict) or donnees.get("version") != JOURNAL_VERSION:
        return {}
    if not isinstance(donnees.get("categories"), dict):
        return {}
    return donnees


def sauver_journal(chemin: Path, journal: dict) -> None:
    """Écriture atomique, mode 600 — le journal ne contient aucun secret."""
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_suffix(".tmp")
    temporaire.write_text(
        json.dumps(journal, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8",
    )
    try:
        os.chmod(temporaire, 0o600)
    except OSError:
        pass
    os.replace(temporaire, chemin)


def noter(journal: dict, categorie: str, etat: str, **details) -> None:
    if etat not in ETATS:
        raise ValueError(f"état inconnu : {etat}")
    entree = dict(journal.setdefault("categories", {}).get(categorie) or {})
    entree["etat"] = etat
    entree["at"] = maintenant_iso()
    for cle, valeur in details.items():
        if cle in ("url", "token", "secret", "valeur"):
            raise ValueError("le journal ne doit contenir aucun secret")
        entree[cle] = valeur
    journal["categories"][categorie] = entree


def prochaine_action(journal: dict, categorie: str, empreinte_env: str) -> str:
    """Action idempotente à mener pour une catégorie.

    - `creer` : rien de connu ;
    - `finaliser` : un webhook a été créé mais le `.env` porte encore
      l'ancienne valeur — on réutilise le staging, sans recréer ;
    - `valider` : le `.env` porte déjà la nouvelle valeur ;
    - `rien` : lot terminé.
    """
    entree = (journal.get("categories") or {}).get(categorie) or {}
    etat = entree.get("etat")
    nouveau = entree.get("nouveau_sha")
    if etat == "valide":
        return "rien"
    if etat == "intervention":
        # L'incertitude a persisté : aucune création automatique. Seule
        # une autorisation humaine explicite (`--autoriser-creation`) peut
        # ramener la catégorie à `a_creer`.
        return "intervention"
    if etat == "ambigu":
        # Création peut-être aboutie sans réponse : jamais recréer à
        # l'aveugle. `reconcilier` cherche un candidat unique créé après
        # le début du lot ; sinon seulement, la création est permise.
        return "reconcilier"
    if etat in ("cree", "ecrit_oracle", "ecrit_local"):
        return "valider" if (nouveau and empreinte_env == nouveau) else "finaliser"
    if etat == "echec" and nouveau and empreinte_env == nouveau:
        return "valider"
    return "creer"


# ── Fichier .env ─────────────────────────────────────────────────

def lire_env(texte: str) -> dict[str, str]:
    valeurs: dict[str, str] = {}
    for ligne in (texte or "").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, _, valeur = ligne.partition("=")
        valeurs[cle.strip()] = valeur.strip().strip('"').strip("'")
    return valeurs


def reecrire_env(texte: str, remplacements: dict[str, str]) -> str:
    """Réécrit UNIQUEMENT les clés demandées, dans l'ordre du fichier.

    Les commentaires, les lignes vides, l'ordre et toutes les variables
    hors périmètre sont conservés à l'identique. Une clé absente est
    ajoutée en fin de fichier (jamais de perte silencieuse).
    """
    restants = dict(remplacements)
    lignes: list[str] = []
    for brute in (texte or "").splitlines():
        ligne = brute
        nu = brute.strip()
        if nu and not nu.startswith("#") and "=" in nu:
            cle = nu.partition("=")[0].strip()
            if cle in restants:
                ligne = f"{cle}={restants.pop(cle)}"
        lignes.append(ligne)
    for cle, valeur in restants.items():
        lignes.append(f"{cle}={valeur}")
    fin = "\n" if lignes else ""
    return "\n".join(lignes) + fin


def ecrire_env_atomique(chemin: Path, texte: str) -> None:
    """Remplacement atomique + permissions restrictives best-effort."""
    chemin = Path(chemin)
    temporaire = chemin.with_name(chemin.name + ".tmp-rotation")
    temporaire.write_text(texte, encoding="utf-8")
    try:
        os.chmod(temporaire, 0o600)
    except OSError:
        pass
    os.replace(temporaire, chemin)


def valider_env(texte: str, categories: tuple[str, ...]) -> list[str]:
    """Erreurs bloquantes avant redémarrage (aucune valeur affichée)."""
    valeurs = lire_env(texte)
    erreurs: list[str] = []
    vus: set[str] = set()
    for ligne in (texte or "").splitlines():
        nu = ligne.strip()
        if nu and not nu.startswith("#") and "=" in nu:
            cle = nu.partition("=")[0].strip()
            if cle in vus:
                erreurs.append(f"clé dupliquée : {cle}")
            vus.add(cle)
    for categorie in categories:
        cle = variable(categorie)
        valeur = valeurs.get(cle, "")
        if not valeur:
            erreurs.append(f"{cle} absente")
        elif not url_valide(valeur):
            erreurs.append(f"{cle} n'a pas la forme d'une URL de webhook")
    # Les variables hors périmètre ne doivent pas disparaître.
    for cle in ("WEBHOOK_ANECDOTES", "DISCORD_TOKEN", "GEMINI_API_KEY"):
        if cle in valeurs and not valeurs[cle]:
            erreurs.append(f"{cle} vidée par erreur")
    return erreurs


# ── ACL Windows ──────────────────────────────────────────────────

def commande_acl(chemin: Path, utilisateur: str) -> list[str]:
    """Commande `icacls` : héritage coupé, trois principals seulement."""
    return [
        "icacls",
        str(chemin),
        "/inheritance:r",
        "/grant:r",
        f"{utilisateur}:F",
        # SID indépendants de la langue de Windows : SYSTEM et Administrateurs.
        "*S-1-5-18:F",
        "*S-1-5-32-544:F",
    ]


def restreindre_acl(chemin: Path, *, runner=subprocess.run) -> bool:
    """Applique une ACL réelle sur Windows ; `600` ailleurs.

    Sur NTFS, `os.chmod` ne restreint pas réellement l'accès : sans
    `icacls`, un autre compte local pourrait lire le fichier de secrets.
    """
    chemin = Path(chemin)
    if os.name != "nt":
        try:
            os.chmod(chemin, 0o600)
            return True
        except OSError:
            return False
    utilisateur = os.environ.get("USERNAME") or ""
    if not utilisateur:
        return False
    try:
        resultat = runner(
            commande_acl(chemin, utilisateur),
            capture_output=True,
            text=True,
        )
    except Exception:
        return False
    return getattr(resultat, "returncode", 1) == 0


def resume_lot(lot: int) -> dict:
    """Description lisible d'un lot — aucune valeur de secret."""
    categories = LOTS.get(int(lot))
    if not categories:
        raise ValueError(f"lot inconnu : {lot}")
    return {
        "lot": int(lot),
        "categories": list(categories),
        "variables": [variable(c) for c in categories],
    }


def est_windows() -> bool:
    return sys.platform.startswith("win")
