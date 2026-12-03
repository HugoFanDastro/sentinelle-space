"""
Tests de l'alerte rouge 09/10 : alarme #logs temps réel + porte blindée
+ aval (SQL destructeur interdit) dans sentinelle/core/database.py.

Contexte : la BDD prod a été re-vidée dans la nuit du 08 au 09/10
(no such table events/source_state, 881 erreurs, 71 redémarrages) SANS
que personne ne soit alerté. Ces tests verrouillent :
  1. le capteur (≥3 erreurs consécutives → alarme Discord #logs, anti-spam) ;
  2. la porte (jamais de recréation silencieuse d'une base prod absente) ;
  3. l'aval (DROP TABLE / DELETE sans WHERE sur tables critiques = refus).
"""

import sqlite3
import time as _time

import pytest

from sentinelle.core import database as db


@pytest.fixture(autouse=True)
def _compteur_propre(monkeypatch):
    """Chaque test repart d'un capteur remis à zéro (jamais de pollution
    d'un test à l'autre via le compteur module-level)."""
    db.signaler_succes_bdd()
    monkeypatch.setattr(db, "_derniere_alarme", 0.0)
    yield
    db.signaler_succes_bdd()


# ── 1. Capteur — alarme #logs au seuil ──────────────────────────────

def test_pas_d_alarme_sous_le_seuil(monkeypatch):
    """1 ou 2 erreurs isolées : PAS d'alarme (trop de bruit sinon)."""
    envoyes = []
    monkeypatch.setattr(
        "sentinelle.core.discord_log_handler.send_error_to_discord",
        lambda module, msg, tb="": envoyes.append((module, msg)),
    )
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"))
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: source_state"))
    assert envoyes == []  # silence sous 3 erreurs consécutives


def test_alarme_des_3_erreurs_consecutives(monkeypatch):
    """Le cœur de la demande : soi avertri DANS #logs dès qu'une The BDD
    déraille — le 08-09/10, 881 erreurs n'ont produit AUCUN message."""
    import sentinelle.core.discord_log_handler as dlh
    envoyes = []
    seen = []
    monkeypatch.setattr(
        dlh, "send_error_to_discord",
        lambda module, msg, tb="": envoyes.append((module, msg)),
    )
    sentinel_posed = monkeypatch.setattr(
        db, "signaler_succes_bdd", lambda: seen.append(1),
    )
    del sentinel_posed

    for i in range(3):
        db.signaler_erreur_bdd(
            sqlite3.OperationalError("no such table: events"),
            contexte=f"SELECT * FROM events (err {i+1})",
        )

    assert len(envoyes) == 1
    module, msg = envoyes[0]
    assert "ALARME" in module or "BDD" in module
    assert "3 erreurs" in msg
    assert "no such table: events" in msg


def test_anti_spam_15_minutes(monkeypatch):
    """Une vague de 20 erreurs = UNE alarme (pas 20 — leçon du flood
    #logs du 29-30/09). La suivante ne repart qu'après la période."""
    import sentinelle.core.discord_log_handler as dlh
    envoyes = []
    monkeypatch.setattr(
        dlh, "send_error_to_discord",
        lambda module, msg, tb="": envoyes.append((module, msg)),
    )
    fake_cadence = [0.0]

    def faux_horloge():
        return fake_cadence[0]

    real_signal = db.signaler_erreur_bdd.__wrapped__ if hasattr(
        db.signaler_erreur_bdd, "__wrapped__"
    ) else None
    # On ne peut pas monkeypatch time.time importé localement dans le
    # module : la périodicité est testée en manipulant _derniere_alarme.
    for _ in range(10):
        db.signaler_erreur_bdd(sqlite3.OperationalError("boom"), "ctx")
    assert len(envoyes) == 1

    # Positionner la dernière alarme « il y a 16 min » → nouvelle alarme possible
    monkeypatch.setattr(db, "_derniere_alarme", _time.time() - db.PERIODICITE_ALARME - 60
                        if hasattr(db, "PERIODICITE_ALARME") else _time.time() - db._PERIODICITE_ALARME - 60)
    db.signaler_erreur_bdd(sqlite3.OperationalError("boom"), "ctx")
    assert len(envoyes) == 2  # une seconde vague bien après la 1re


def test_erreur_reussie_remet_le_compteur(monkeypatch):
    """Une requête qui marche remet le compteur : 2 erreurs, 1 succès,
    2 erreurs → jamais d'alarme (pas 3 consécutives)."""
    import sentinelle.core.discord_log_handler as dlh
    envoyes = []
    monkeypatch.setattr(
        dlh, "send_error_to_discord",
        lambda module, msg, tb="": envoyes.append((module, msg)),
    )
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"), "a")
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"), "b")
    db.signaler_succes_bdd()
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"), "c")
    db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"), "d")
    assert envoyes == []  # jamais 3 consécutives, pas d'alarme


def test_l_alarme_ne_peut_jamais_planter_l_appelant(monkeypatch):
    """Un webhook logs HS (404, réseau…) ne doit JAMAIS faire remonter une
    exception aux modules : l'alarme rate, le module continue."""
    import sentinelle.core.discord_log_handler as dlh

    def webhocket_powell(module, msg, tb=""):
        raise RuntimeError("webhook HS (simulation)")

    monkeypatch.setattr(dlh, "send_error_to_discord", webhocket_powell)
    for _ in range(3):
        db.signaler_erreur_bdd(sqlite3.OperationalError("no such table: events"), "ctx")
    # signaler_erreur_bdd n'a JAMAIS levé : le compteur/état reste sain
    assert db.etat_sante_bdd()["erreurs_consecutives"] >= 3


# ── 2. La porte — jamais recréer une base prod absente ──────────────

def test_refus_silencieux_base_prod_absente(monkeypatch, tmp_path):
    """Le mécanisme du 09/10 : prod vidée → sqlite3.connect recrée VIDE.
    Désormais : alarme + refus explicite."""
    prod_absente = tmp_path / "sentinelle.db"
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", prod_absente)
    # ne PAS créer le fichier : elle est « absente »
    with pytest.raises(RuntimeError, match="N'EXISTE PLUS|restaurer"):
        db.get_connection()
    assert not prod_absente.exists()  # RIEN n'a été recréé


def test_base_test_inexistante_create_normale(monkeypatch, tmp_path):
    """L'anti-régression : les TESTS créent leur base jetable hors prod
    (tmp_path) — ça doit continuer de marcher tel quel."""
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable_test.db")
    conn = db.get_connection()
    assert conn is not None
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()


def test_base_prod_existante_est_ouverte(monkeypatch, tmp_path):
    prod = tmp_path / "sentinelle.db"
    prod.write_bytes(b"")  # exists() → sqlite l'ouvre (0 octet OK en test)
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", prod)
    conn = db.get_connection()
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()


# ── 3. L'aval — SQL destructeur interdit ────────────────────────────

def test_drop_table_critique_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    conn = db.get_connection()
    with pytest.raises(sqlite3.IntegrityError, match="REFUS"):
        conn.execute("DROP TABLE events")
    conn.close()


def test_delete_sans_where_critique_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    conn = db.get_connection()
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY)")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="REFUS"):
        conn.execute("DELETE FROM events")
    conn.close()


def test_update_sans_where_critique_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    conn = db.get_connection()
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, statut TEXT)")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="REFUS"):
        conn.execute("UPDATE events SET statut = 'x'")
    conn.close()


def test_delete_cible_passe(tmp_path, monkeypatch):
    """Le code de prod a besoin de deletes ciblés (supprimer_event) :
    avec WHERE ça passe."""
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    conn = db.get_connection()
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO events (id) VALUES (1), (2)")
    conn.commit()
    conn.execute("DELETE FROM events WHERE id = 1")
    conn.commit()
    restants = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    assert restants == 1
    conn.close()


def test_table_non_critique_delete_global_passe(tmp_path, monkeypatch):
    """Les tables accessoire (ex : schema_migrations, cacheucci…) ne
    sont pas sous verrou : un DELETE global y reste possible."""
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    conn = db.get_connection()
    conn.execute("CREATE TABLE schema_migrations (nom TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO schema_migrations (nom) VALUES ('x')")
    conn.commit()
    conn.execute("DELETE FROM schema_migrations")
    conn.commit()
    conn.close()


def test_crud_evenements_toujours_operant(tmp_path, monkeypatch):
    """Anti-régression bout en bout : les fonctions CRUD continuent de
    marcher À TRAVERS le wrapper blindé (row_factory sqlite3.Row…)."""
    monkeypatch.setattr(db, "BASE_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "jetable.db")
    db.appliquer_migrations()
    event_id = db.creer_event(
        "lancements", "Falcon 9 — Starlink", source="ll2", external_id="abc",
    )
    event = db.get_event(event_id)
    assert event["titre"] == "Falcon 9 — Starlink"
    assert event["categorie"] == "lancements"
    db.maj_event(event_id, statut="reporte")
    assert db.get_event(event_id)["statut"] == "reporte"
    db.sauvegarder_state("lancements", dernier_id_traite="abc")
    assert db.get_dernier_id_traite("lancements") == "abc"
    db.supprimer_event(event_id)
    assert db.get_event(event_id) is None
