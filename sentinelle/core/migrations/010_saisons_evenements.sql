-- ============================================
-- Sentinelle Spatiale — Migration 010
-- Saisons et événements ponctuels (15/11/2026)
--
-- Tables séparées par environnement (`prod` / `test`) pour que les essais
-- de #tests ne touchent jamais une saison, un événement ou un badge réels.
-- Les contraintes UNIQUE portent les récompenses : un membre ne peut
-- recevoir qu'une fois un palier de saison et qu'une fois la récompense
-- d'un événement.
-- ============================================

ALTER TABLE xp_journal ADD COLUMN fil_id TEXT;

CREATE INDEX IF NOT EXISTS idx_xp_journal_fil
    ON xp_journal(environnement, fil_id, jour);

CREATE TABLE IF NOT EXISTS saisons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nom TEXT NOT NULL,
    theme TEXT,
    date_debut TEXT NOT NULL,
    date_fin TEXT NOT NULL,
    date_cloture TEXT,
    multiplicateur REAL NOT NULL DEFAULT 1.0,
    statut TEXT NOT NULL DEFAULT 'active',
    badge_id TEXT,
    badge_nom TEXT,
    badge_emoji TEXT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    cree_par TEXT,
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    date_maj TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(nom, environnement)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_saison_active
    ON saisons(environnement) WHERE statut = 'active';

CREATE TABLE IF NOT EXISTS saison_paliers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    saison_id INTEGER NOT NULL,
    palier INTEGER NOT NULL,
    seuil_xp INTEGER NOT NULL,
    recompense_xp INTEGER NOT NULL DEFAULT 0,
    eclats INTEGER NOT NULL DEFAULT 0,
    badge_id TEXT,
    UNIQUE(saison_id, palier),
    FOREIGN KEY (saison_id) REFERENCES saisons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS badges_catalogue (
    badge_id TEXT PRIMARY KEY,
    nom TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '🏅',
    description TEXT,
    source TEXT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS badges_membres (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    badge_id TEXT NOT NULL,
    source TEXT NOT NULL,
    saison_id INTEGER,
    evenement_id INTEGER,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, badge_id, environnement)
);

CREATE INDEX IF NOT EXISTS idx_badges_membres_user
    ON badges_membres(user_id, environnement);

CREATE TABLE IF NOT EXISTS saison_recompenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    saison_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    palier INTEGER NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    eclats INTEGER NOT NULL DEFAULT 0,
    badge_id TEXT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(saison_id, user_id, palier, environnement),
    FOREIGN KEY (saison_id) REFERENCES saisons(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evenements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nom TEXT NOT NULL,
    description TEXT,
    objectif_metric TEXT NOT NULL,
    objectif_valeur INTEGER NOT NULL,
    date_debut TEXT NOT NULL,
    date_fin TEXT NOT NULL,
    date_cloture TEXT,
    statut TEXT NOT NULL DEFAULT 'brouillon',
    recompense_xp INTEGER NOT NULL DEFAULT 0,
    recompense_eclats INTEGER NOT NULL DEFAULT 0,
    role_id TEXT,
    role_nom TEXT,
    fil_id TEXT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    cree_par TEXT,
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    date_maj TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(nom, environnement)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_evenement_actif
    ON evenements(environnement) WHERE statut = 'actif';

CREATE TABLE IF NOT EXISTS evenements_recompenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evenement_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    eclats INTEGER NOT NULL DEFAULT 0,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(evenement_id, user_id, environnement),
    FOREIGN KEY (evenement_id) REFERENCES evenements(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evenements_roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evenement_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_attribution TEXT NOT NULL DEFAULT (datetime('now')),
    date_retrait TEXT,
    UNIQUE(evenement_id, user_id, environnement),
    FOREIGN KEY (evenement_id) REFERENCES evenements(id) ON DELETE CASCADE
);
