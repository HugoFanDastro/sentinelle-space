-- ============================================
-- Sentinelle Spatiale — Migration 009
-- Progression sociale : daily, quiz, quêtes, boutique (15/11/2026)
--
-- Pourquoi une migration : les récompenses doivent survivre aux
-- redémarrages et aux rejeux de la gateway. Aucune de ces tables ne
-- contient de contenu de message : uniquement l'auteur, la date, la
-- source et le résultat.
--
-- `serie_test` / `derniere_quotidien_test` isolent le /daily de #tests :
-- les essais ne doivent jamais casser la série de production.
-- `badge` / `badge_test` retiennent le cosmétique équipé, vendu par la
-- boutique en Éclats.
-- ============================================

ALTER TABLE membres_niveaux ADD COLUMN badge TEXT;
ALTER TABLE membres_niveaux ADD COLUMN badge_test TEXT;
ALTER TABLE membres_niveaux ADD COLUMN serie_test INTEGER NOT NULL DEFAULT 0;
ALTER TABLE membres_niveaux ADD COLUMN derniere_quotidien_test TEXT;

CREATE TABLE IF NOT EXISTS quiz_reponses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    jour TEXT NOT NULL,
    semaine TEXT NOT NULL,
    mois TEXT NOT NULL,
    question_id TEXT NOT NULL,
    choix INTEGER NOT NULL,
    correct INTEGER NOT NULL DEFAULT 0,
    xp_gagne INTEGER NOT NULL DEFAULT 0,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, jour, question_id, environnement)
);

CREATE INDEX IF NOT EXISTS idx_quiz_reponses_jour
    ON quiz_reponses(user_id, jour, environnement);

CREATE INDEX IF NOT EXISTS idx_quiz_reponses_periode
    ON quiz_reponses(environnement, semaine, mois, correct);

CREATE TABLE IF NOT EXISTS quetes_recompensees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    quete_id TEXT NOT NULL,
    periode TEXT NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    eclats INTEGER NOT NULL DEFAULT 0,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, quete_id, periode, environnement)
);

CREATE INDEX IF NOT EXISTS idx_quetes_recompensees_user
    ON quetes_recompensees(user_id, environnement, periode);

CREATE TABLE IF NOT EXISTS boutique_achats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    article_id TEXT NOT NULL,
    mois TEXT NOT NULL,
    prix INTEGER NOT NULL DEFAULT 0,
    environnement TEXT NOT NULL DEFAULT 'prod',
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, article_id, mois, environnement)
);

CREATE INDEX IF NOT EXISTS idx_boutique_achats_user
    ON boutique_achats(user_id, environnement, mois);
