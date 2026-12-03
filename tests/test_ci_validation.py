"""Garde-fous statiques du workflow CI public.

Ces tests ne déclenchent rien : ils relisent le YAML et vérifient les
propriétés qui ne doivent pas dériver (déclencheurs, permissions minimales,
actions épinglées, aucun secret, aucun déploiement, contrôles attendus).

Le fichier est présent sous deux formes selon le dépôt :

* ``.github/workflows/ci.yml`` dans le candidat public ;
* ``publication/templates/ci.yml`` dans le dépôt privé, d'où il est exporté.

Les deux formes doivent satisfaire exactement les mêmes garde-fous.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

RACINE = Path(__file__).resolve().parent.parent
CANDIDATS = (
    RACINE / ".github" / "workflows" / "ci.yml",
    RACINE / "publication" / "templates" / "ci.yml",
)
WORKFLOW = next((chemin for chemin in CANDIDATS if chemin.is_file()), None)


@pytest.fixture(scope="module")
def texte() -> str:
    assert WORKFLOW is not None, "workflow CI introuvable (public ou template)"
    return WORKFLOW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def donnees(texte: str) -> dict:
    return yaml.safe_load(texte)


def _declencheurs(donnees: dict) -> dict:
    # PyYAML (YAML 1.1) lit la clé « on » comme le booléen True.
    return donnees.get("on", donnees.get(True))


def _etapes(donnees: dict) -> list[dict]:
    return donnees["jobs"]["test"]["steps"]


def test_declencheurs_push_pr_et_manuel(donnees: dict):
    declencheurs = _declencheurs(donnees)

    assert set(declencheurs) == {"push", "pull_request", "workflow_dispatch"}
    assert declencheurs["push"]["branches"] == ["main"]
    assert "pull_request_target" not in declencheurs


def test_permissions_minimales(donnees: dict):
    assert donnees["permissions"] == {"contents": "read"}


def test_concurrence_annule_les_runs_inutiles(donnees: dict):
    assert donnees["concurrency"] == {
        "group": "ci-${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": True,
    }


def test_job_linux_python_310_et_timeout(donnees: dict):
    job = donnees["jobs"]["test"]

    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == 25
    etapes = {etape.get("name", ""): etape for etape in job["steps"]}
    installation = next(
        etape for etape in etapes.values() if "actions/setup-python@" in str(etape.get("uses", ""))
    )
    assert installation["with"]["python-version"] == "3.10"


def test_actions_epinglees_par_sha(texte: str):
    actions = re.findall(
        r"^\s*uses:\s*(\S+)@([0-9a-f]{40})\s*(?:#.*)?$",
        texte,
        re.MULTILINE,
    )

    assert [nom for nom, _ in actions] == [
        "actions/checkout",
        "actions/setup-python",
    ]
    assert len({sha for _, sha in actions}) == 2


def test_aucun_secret_ni_deploiement(texte: str):
    minuscules = texte.lower()

    # La chaîne détect-secrets.json contient « secrets. » : on ne cible que
    # les expressions GitHub « ${{ secrets.… }} », jamais un nom de fichier.
    assert not re.search(r"\$\{\{\s*secrets\s*\.", texte)
    for interdit in (
        "pull_request_target",
        "git push",
        "git commit",
        "systemctl",
        "scp ",
        "ssh ",
        "sites_deploy",
        "upload-artifact",
    ):
        assert interdit not in minuscules, interdit


def test_installation_compilation_et_tests_cibles(texte: str):
    assert "requirements-dev.txt" in texte
    assert "--only-binary=:all:" in texte
    assert "pip check" in texte
    assert "compileall -q sentinelle" in texte
    assert "python -m pytest" in texte
    for test in (
        "test_events.py",
        "test_alert_schedule.py",
        "test_posted_messages.py",
        "test_ci_validation.py",
        "test_cometes.py",
        "test_secrets_repo.py",
    ):
        assert test in texte, test


def test_controles_secrets_et_perimetre_presents(texte: str):
    assert "detect-secrets==1.5.0" in texte
    assert "detect-secrets scan" in texte
    assert "git ls-files -z" in texte
    assert "--all-files" not in texte
    assert "MANIFEST_PUBLIC\\.json" in texte
    assert "secret-like assignment found" in texte
    assert "publishable perimeter" in texte
    assert "forbidden directory" in texte
    assert "cp config.example.yaml config.yaml" in texte
