"""First-time database initialisation (G04).

A fresh installation must be able to create its database, while a production
instance whose database disappeared must still refuse to recreate it
silently. The only escape hatch is the explicit ``SENTINELLE_INIT_DB=1``
environment variable.
"""

from __future__ import annotations

import pytest

from sentinelle.core import database as db


def test_missing_production_database_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.delenv("SENTINELLE_INIT_DB", raising=False)
    with pytest.raises(RuntimeError, match="N'EXISTE PLUS"):
        db._verifier_chemin_autorise(tmp_path / "sentinelle.db")


def test_explicit_first_install_is_allowed(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setenv("SENTINELLE_INIT_DB", "1")
    db._verifier_chemin_autorise(tmp_path / "sentinelle.db")


def test_explicit_opt_in_does_not_change_the_default(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setenv("SENTINELLE_INIT_DB", "0")
    with pytest.raises(RuntimeError):
        db._verifier_chemin_autorise(tmp_path / "sentinelle.db")
