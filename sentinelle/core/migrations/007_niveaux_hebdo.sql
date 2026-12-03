-- ============================================
-- Sentinelle Spatiale — Migration 007
-- XP hebdomadaire (14/11/2026)
--
-- L'XP n'est plus gagnée par un check-in quotidien : elle vient des
-- messages et des interactions. Cette table conserve le gain par semaine
-- ISO (Europe/Paris) pour le récap du lundi et le top 5 hebdomadaire.
-- ============================================

CREATE TABLE IF NOT EXISTS membres_niveaux_hebdo (
    user_id TEXT NOT NULL,
    semaine TEXT NOT NULL,
    nom TEXT,
    xp_gagne INTEGER NOT NULL DEFAULT 0,
    date_maj TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, semaine)
);

CREATE INDEX IF NOT EXISTS idx_niveaux_hebdo_semaine
    ON membres_niveaux_hebdo(semaine, xp_gagne DESC);
