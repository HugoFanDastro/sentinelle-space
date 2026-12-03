-- ============================================
-- Sentinelle Spatiale — Migration 008
-- Journal XP, Éclats et mode test (15/11/2026)
--
-- Pourquoi un journal : le plafond quotidien (150 XP à 100 %, puis 50 %
-- jusqu'à 200, puis 0) doit survivre à un redémarrage. Un simple compteur
-- en mémoire repartirait de zéro à chaque déploiement et offrirait 200 XP
-- supplémentaires aux membres les plus actifs.
--
-- `environnement = 'test'` isole les essais faits dans #tests : ils ne
-- touchent ni `xp`, ni le classement, ni les rôles. La commande
-- /test_reset efface uniquement ces lignes et les colonnes `*_test`.
-- ============================================

ALTER TABLE membres_niveaux ADD COLUMN eclats INTEGER NOT NULL DEFAULT 0;
ALTER TABLE membres_niveaux ADD COLUMN xp_test INTEGER NOT NULL DEFAULT 0;
ALTER TABLE membres_niveaux ADD COLUMN eclats_test INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS xp_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    nom TEXT,
    source TEXT NOT NULL,
    xp_demande INTEGER NOT NULL DEFAULT 0,
    xp_credite INTEGER NOT NULL DEFAULT 0,
    eclats INTEGER NOT NULL DEFAULT 0,
    soumis_plafond INTEGER NOT NULL DEFAULT 1,
    environnement TEXT NOT NULL DEFAULT 'prod',
    reference TEXT,
    jour TEXT NOT NULL,
    semaine TEXT NOT NULL,
    mois TEXT NOT NULL,
    date_creation TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_xp_journal_jour
    ON xp_journal(environnement, jour, user_id);

CREATE INDEX IF NOT EXISTS idx_xp_journal_utilisateur
    ON xp_journal(user_id, date_creation DESC);

-- Une référence (message Discord, interaction, quête…) ne peut être
-- créditée qu'UNE fois, même si la gateway rejoue l'événement.
CREATE UNIQUE INDEX IF NOT EXISTS idx_xp_journal_reference
    ON xp_journal(reference)
    WHERE reference IS NOT NULL;
