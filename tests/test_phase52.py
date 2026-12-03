"""
Sentinelle Spatiale · Tests Phase 5.2
5.2.2 : mode test (routage global WEBHOOK_TEST), bannière CLI ;
timezone scheduler (préparation 5.3 : crons = heure de Paris partout).
"""

import os
from unittest.mock import patch

import pytest

from sentinelle.core.config import Config


@pytest.fixture
def config_isolee(monkeypatch, tmp_path):
    """Une Config FRAÎCHE (le singleton est déjà instancié ailleurs) sans
    webhooks, avec config.yaml du repo (scheduler/catégories requis)."""
    monkeypatch.setenv("MODE_TEST", "0")
    monkeypatch.delenv("WEBHOOK_TEST", raising=False)
    for k in list(os.environ):
        if k.startswith("WEBHOOK_"):
            monkeypatch.delenv(k, raising=False)
    fresh = object.__new__(Config)
    fresh._load()
    return fresh


# ── 5.2.2 : mode test ─────────────────────────────────────────────

def test_mode_test_desactive_par_defaut(config_isolee):
    assert config_isolee.MODE_TEST is False
    # Sans le mode : routage normal (échec clair car aucun webhook défini)
    with pytest.raises(ValueError):
        config_isolee.get_webhook("cometes")


def test_mode_test_route_tout_vers_webhook_test(config_isolee, monkeypatch):
    monkeypatch.setenv("WEBHOOK_TEST", "https://discord.com/api/webhooks/test/abc")
    monkeypatch.setenv("MODE_TEST", "1")
    fresh = object.__new__(Config)
    fresh._load()

    # TOUTES les catégories routent vers le salon de test
    for cat in ("cometes", "lancements", "exoplanetes", "cosmos_violent"):
        assert fresh.get_webhook(cat) == "https://discord.com/api/webhooks/test/abc"


def test_mode_test_ne_pique_pas_les_logs(config_isolee, monkeypatch):
    """Les erreurs système restent dans le VRAI salon #logs même en test."""
    monkeypatch.setenv("WEBHOOK_TEST", "https://discord.com/api/webhooks/test/abc")
    monkeypatch.setenv("MODE_TEST", "1")
    monkeypatch.setenv("WEBHOOK_LOGS", "https://discord.com/api/webhooks/logs/vrai")
    fresh = object.__new__(Config)
    fresh._load()

    assert fresh.get_webhook("logs") == "https://discord.com/api/webhooks/logs/vrai"
    assert fresh.get_webhook("cometes") == "https://discord.com/api/webhooks/test/abc"


def test_mode_test_sans_webhook_test_refuse(config_isolee, monkeypatch):
    """MODE_TEST=1 sans WEBHOOK_TEST : erreur explicite (pas de routage vers rien)."""
    monkeypatch.setenv("MODE_TEST", "1")
    fresh = object.__new__(Config)
    fresh._load()

    assert fresh.MODE_TEST is False  # auto-désactivé
    with pytest.raises(ValueError):
        fresh.get_webhook("cometes")


# ── Préparation 5.3 : timezone des crons ─────────────────────────

def test_scheduler_timezone_paris_explicite():
    """Les crons doivent suivre l'heure de Paris MÊME sur un serveur UTC
    (VM Oracle 5.3) — sinon tous les horaires glissent de 1-2 h."""
    from sentinelle.core import scheduler as sched

    assert sched.TIMEZONE_SCHEDULER == "Europe/Paris"


def test_scheduler_cree_job_avec_timezone():
    """Un job cron est bien créé AVEC la timezone explicite."""
    from sentinelle.core.scheduler import AlertScheduler, TIMEZONE_SCHEDULER

    s = AlertScheduler()
    s.schedule_recurring_task(
        module_name="test_mod",
        task_func=lambda: None,
        cron_expression="0 21 * * *",
        task_id="recurring_test_mod",
    )
    job = s.scheduler.get_job("recurring_test_mod")
    assert job is not None
    tz = str(getattr(job.trigger, "timezone", ""))
    assert "Paris" in tz or "Europe" in tz, tz


# ── CLI : vérification du mode test ──────────────────────────────

def test_cli_mode_test_affiche_etat(capsys):
    """--mode-test rapporte l'état sans rien envoyer."""
    import subprocess, sys
    from pathlib import Path

    racine = Path(__file__).resolve().parent.parent
    # L'interpréteur qui exécute pytest est celui du venv actif (Windows/Linux).
    python = sys.executable
    proc = subprocess.run(
        [python, "-m", "sentinelle.main", "--mode-test"],
        cwd=racine, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60,
    )
    assert proc.returncode == 0
    sortie = proc.stdout + proc.stderr
    assert ("mode test" in sortie.lower()) or ("MODE TEST" in sortie)
