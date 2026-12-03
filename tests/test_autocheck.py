"""
Sentinelle Spatiale · Tests AUTO-CHECK (5.3)
Secrets, webhooks, BDD, éphémérides — bloquant vs avertissement.
"""

import sqlite3
from unittest.mock import patch

import pytest

from sentinelle.core import autocheck as ac
from sentinelle.core.config import Config


@pytest.fixture
def config_minimale(monkeypatch, tmp_path):
    """Config fraîche SANS secrets (base de départ des tests)."""
    for k in list(__import__("os").environ):
        if k.startswith(("WEBHOOK_", "NASA_API_KEY", "GEMINI_API_KEY")):
            monkeypatch.delenv(k, raising=False)
    fresh = object.__new__(Config)
    fresh._load()
    return fresh


def test_config_vide_est_bloquante(config_minimale):
    """Sans secrets ni webhooks : démarrage REFUSÉ (et raison listée)."""
    ok, problemes = ac.executer_autocheck(config_minimale)
    assert ok is False
    texte = " ".join(problemes)
    assert "GEMINI_API_KEY" in texte
    assert "WEBHOOK_" in texte


def test_config_complete_passe(config_minimale, monkeypatch):
    """Tout présent → OK (avertissement mode test listé s'il est actif)."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in config_minimale.WEBHOOKS:
        monkeypatch.setenv(f"WEBHOOK_{nom.upper()}", "https://discord.com/api/webhooks/x/y")
    fresh = object.__new__(Config)
    fresh._load()

    ok, avert = ac.executer_autocheck(fresh)
    assert ok is True
    # Mode test inactif ici : pas d'avertissement lié
    assert all("MODE_TEST" not in a for a in avert)


def test_ephemerides_absentes_non_bloquant(config_minimale, monkeypatch, caplog):
    """Pas de DE421 : avertissement (téléchargement auto), PAS un échec."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in config_minimale.WEBHOOKS:
        monkeypatch.setenv(f"WEBHOOK_{nom.upper()}", "https://x")
    fresh = object.__new__(Config)
    fresh._load()

    with patch.object(ac, "EPHEMERIDES", ac.Path("inexistant/de421.bsp")):
        ok, erreurs = ac.executer_autocheck(fresh)
    assert ok is True
    assert not erreurs  # non bloquant
    assert any("DE421" in r.message for r in caplog.records)


def test_bdd_manquante_declenche_migrations(config_minimale, monkeypatch, tmp_path):
    """BDD vierge (zéro table) → migrations appliquées automatiquement."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in config_minimale.WEBHOOKS:
        monkeypatch.setenv(f"WEBHOOK_{nom.upper()}", "https://x")
    monkeypatch.setattr(
        __import__("sentinelle.core.database", fromlist=["DB_PATH"]),
        "DB_PATH", tmp_path / "vierge.db",
    )
    fresh = object.__new__(Config)
    fresh._load()

    ok, _ = ac.executer_autocheck(fresh)
    assert ok is True
    # Les tables sont créées
    conn = sqlite3.connect(tmp_path / "vierge.db")
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert {"events", "alert_schedule", "posted_messages"} <= tables


def test_migration_recente_est_appliquee_sans_table_core_manquante(
    config_minimale, monkeypatch, tmp_path, caplog
):
    """Une nouvelle migration doit partir même si les 4 tables cœur existent.

    Incident 14/11 : la migration 006 (niveaux) n'était pas appliquée au
    boot parce que l'auto-check ne regardait que les tables critiques.
    """
    from sentinelle.core import database as db

    monkeypatch.setenv("NASA_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in config_minimale.WEBHOOKS:
        monkeypatch.setenv(f"WEBHOOK_{nom.upper()}", "https://x")
    chemin = tmp_path / "ancienne.db"
    monkeypatch.setattr(db, "DB_PATH", chemin)
    db.appliquer_migrations()
    conn = sqlite3.connect(chemin)
    conn.execute("DROP TABLE membres_niveaux")
    conn.execute("DELETE FROM schema_migrations WHERE nom = '006_niveaux.sql'")
    conn.commit()
    conn.close()

    fresh = object.__new__(Config)
    fresh._load()
    ok, avertissements = ac.executer_autocheck(fresh)

    assert ok is True
    conn = sqlite3.connect(chemin)
    tables = {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    conn.close()
    assert "membres_niveaux" in tables
    assert any("006_niveaux.sql" in r.message for r in caplog.records)


def test_mode_test_averti(config_minimale, monkeypatch, caplog):
    """MODE_TEST actif → avertissement (pas une erreur)."""
    monkeypatch.setenv("NASA_API_KEY", "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    for nom in config_minimale.WEBHOOKS:
        monkeypatch.setenv(f"WEBHOOK_{nom.upper()}", "https://x")
    monkeypatch.setenv("WEBHOOK_TEST", "https://discord.com/api/webhooks/test/t")
    monkeypatch.setenv("MODE_TEST", "1")
    fresh = object.__new__(Config)
    fresh._load()

    ok, erreurs = ac.executer_autocheck(fresh)
    assert ok is True
    assert not erreurs
    assert any("MODE_TEST" in r.message for r in caplog.records)
