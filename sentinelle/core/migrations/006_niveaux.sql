-- ============================================
-- Sentinelle Spatiale — Migration 006
-- Niveaux communautaires (14/11/2026)
--
-- Un check-in quotidien explicite, aucune lecture de message.
-- `derniere_quotidien` est une date UTC (AAAA-MM-JJ) : elle garantit
-- l'idempotence même si une interaction est rejouée par Discord.
-- ============================================

CREATE TABLE IF NOT EXISTS membres_niveaux (
    user_id TEXT PRIMARY KEY,
    nom TEXT,
    xp INTEGER NOT NULL DEFAULT 0,
    serie INTEGER NOT NULL DEFAULT 0,
    total_quotidiens INTEGER NOT NULL DEFAULT 0,
    derniere_quotidien TEXT,
    date_maj TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_niveaux_xp
    ON membres_niveaux(xp DESC, total_quotidiens DESC);
