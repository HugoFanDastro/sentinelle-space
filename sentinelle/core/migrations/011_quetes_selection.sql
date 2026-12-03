-- ============================================
-- Sentinelle Spatiale — Migration 011
-- Sélection des quêtes par le staff (16/11/2026)
--
-- Une ligne par portée et par période (semaine ISO ou mois), séparée par
-- environnement. La ligne existe dès qu'un admin choisit, puis elle est
-- verrouillée à J-24 ; si personne ne choisit, une ligne `rotation` est
-- créée au même moment pour que le repli soit explicite et auditable.
-- ============================================

CREATE TABLE IF NOT EXISTS quetes_selections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portee TEXT NOT NULL CHECK (portee IN ('hebdo', 'mensuel')),
    periode TEXT NOT NULL,
    quete_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'admin'
        CHECK (source IN ('admin', 'rotation')),
    statut TEXT NOT NULL DEFAULT 'en_attente'
        CHECK (statut IN ('en_attente', 'verrouillee')),
    choisie_par TEXT,
    date_choix TEXT NOT NULL DEFAULT (datetime('now')),
    date_echeance TEXT NOT NULL,
    date_verrouillage TEXT,
    date_annonce TEXT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    UNIQUE(portee, periode, environnement)
);

CREATE INDEX IF NOT EXISTS idx_quetes_selections_periode
    ON quetes_selections(environnement, portee, periode);
