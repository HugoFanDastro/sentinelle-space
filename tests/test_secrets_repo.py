"""
Sentinelle Spatiale · Garde-fou ANTI-FUITE DE SECRETS (incident 02/10)

Le dump `architecture_projet.txt` — généré par `generer_architecture.py`
— avait embarqué le `.env` EN CLAIR : clé NASA, clé Gemini et les 13
tokens de webhooks Discord. Le fichier étant SUIVI par git, ces 15
secrets ont fini sur GitHub (dépôt privé, donc pas d'exposition
publique — mais les webhooks sont des équivalents de mot de passe :
quiconque a le dépôt peut poster dans les salons).

Ce test échoue si un secret réapparaît dans un fichier suivi.

Faux positifs : on n'analyse que les fichiers suivis, et on exige une
valeur « dense » (≥ 20 car., sans espace / guillemet / parenthèse) —
`os.getenv("NASA_API_KEY")`, `DISCORD_API_BASE = "https://discord.com/
api/webhooks"`, les URLs de test (`/webhooks/1234567890/jeton`) et les
placeholders (`....`) ne sont jamais signalés. Le motif de rédaction
dans generer_architecture.py applique exactement les mêmes règles.
"""

import re
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent

# Mêmes règles que generer_architecture.rediger_secrets
MOT_AFFECTATION = re.compile(
    r"(?im)^[ \t]*(?:[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)[A-Z0-9_]*"
    r"|WEBHOOK_[A-Z0-9_]+)[ \t]*=[ \t]*"
    r"([^\s\"'()<>]{20,})"
)
MOT_TOKEN_WEBHOOK = re.compile(
    r"discord(?:app)?\.com/api/webhooks/\d+/([A-Za-z0-9_-]{20,})"
)
MARQUEURS_FAUSSE_POSITIVE = ("....", "…", "xxxx", "exemple", "votre_", "placeholder")

IGNORES = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules",
           ".cache", ".freebuff", ".idea"}


def _semble_reel(valeur: str) -> bool:
    if any(m in valeur.lower() for m in MARQUEURS_FAUSSE_POSITIVE):
        return False
    return any(c.isdigit() for c in valeur) and any(c.isalpha() for c in valeur)


def _fichiers_suivis() -> list[Path]:
    """Fichiers suivis par git (le périmètre qui part sur GitHub)."""
    try:
        sortie = subprocess.run(
            ["git", "ls-files"], cwd=RACINE, capture_output=True, text=True, timeout=30
        )
        if sortie.returncode == 0 and sortie.stdout.strip():
            return [RACINE / ligne for ligne in sortie.stdout.splitlines()]
    except (OSError, subprocess.SubprocessError):
        pass  # pas de git (copie de travail) → on parcourt l'arborescence
    return [
        p for p in RACINE.rglob("*")
        if p.is_file() and not any(part in IGNORES for part in p.parts)
    ]


def _secret_dans(texte: str) -> list[str]:
    trouves = []
    for numero, ligne in enumerate(texte.splitlines(), 1):
        m = MOT_AFFECTATION.search(ligne) or MOT_TOKEN_WEBHOOK.search(ligne)
        if m and _semble_reel(m.group(1)):
            trouves.append(numero)
    return trouves


def test_gitignore_protege_variantes_sensibles():
    """Les variantes de .env, bundles et clés OpenSSH par défaut doivent
    être ignorées ; les modèles, ZIP et clés publiques ne doivent pas
    l'être aveuglément."""
    if not (RACINE / ".git").exists():
        pytest.skip("pas de dépôt git dans cette copie de travail")

    ignores = [
        ".env",
        ".env.local",
        ".env.production",
        ".env.bak-20261126",
        "dev.env",
        "deploy-test.bundle",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "cle-test.key",
        "cle-test.pem",
        "keystore-test.p12",
        "config-test.secret",
        "secrets/fichier-test",
        ".ssh/id_test",
    ]
    suivis = [
        ".env.example",
        ".env.sample",
        ".env.template",
        ".env.local.example",
        "archive-test.zip",
        "cle-publique-test.pub",
        "id_rsa.pub",
        "id_ed25519.pub",
        "README.md",
    ]

    for nom in ignores:
        resultat = subprocess.run(
            ["git", "check-ignore", "-q", nom],
            cwd=RACINE,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert resultat.returncode == 0, f"{nom} devrait être ignoré"

    for nom in suivis:
        resultat = subprocess.run(
            ["git", "check-ignore", "-q", nom],
            cwd=RACINE,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert resultat.returncode == 1, f"{nom} ne doit pas être ignoré"


def test_aucun_secret_dans_les_fichiers_suivis():
    """Aucun secret en clair dans un fichier suivi par git.

    Si ce test échoue : (1) faire tourner la clé/le webhook concerné,
    (2) assainir le fichier, (3) NE PAS contourner le test.
    """
    coupables: list[str] = []
    for chemin in _fichiers_suivis():
        try:
            texte = chemin.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for numero in _secret_dans(texte):
            rel = chemin.relative_to(RACINE).as_posix()
            coupables.append(f"{rel}:{numero}")
    assert not coupables, (
        "Secret en clair dans un/des fichier(s) suivi(s) — à tourner puis "
        f"assainir : {coupables}"
    )
