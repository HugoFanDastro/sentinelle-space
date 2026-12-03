-- ============================================
-- Sentinelle Spatiale — Migration 017
-- Sélection IA de la saison suivante (22/11/2026)
--
-- Chaque changement de saison reçoit TROIS propositions générées par
-- Gemini : nom, thème, badge et multiplicateur. Le code fixe les dates
-- (42 jours) et les paliers ; l'IA ne touche jamais aux récompenses.
--
-- `saisons_catalogues` fige les trois candidates d'une période (date de
-- début de la saison proposée). `saisons_selections` mémorise le choix
-- du staff, ou la rotation automatique, puis la saison réellement ouverte.
-- Une seule ligne par période et par environnement.
-- ============================================

CREATE TABLE IF NOT EXISTS saisons_catalogues (
    periode TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    candidats TEXT NOT NULL,
    source TEXT NOT NULL,
    genere_le TEXT NOT NULL,
    PRIMARY KEY (periode, environnement)
);

CREATE TABLE IF NOT EXISTS saisons_selections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    periode TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    candidat_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'rotation',
    statut TEXT NOT NULL DEFAULT 'en_attente',
    choisie_par TEXT,
    date_choix TEXT,
    date_verrouillage TEXT,
    saison_id INTEGER,
    date_annonce TEXT,
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    date_maj TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(periode, environnement),
    FOREIGN KEY (saison_id) REFERENCES saisons(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_saisons_selections_statut
    ON saisons_selections(environnement, statut, periode);
