-- ============================================
-- Sentinelle Spatiale — Migration 014
-- Mémoire du quiz par membre (17/11/2026)
--
-- Objectif : ne plus reposer une question déjà réussie, et reprogrammer
-- une question ratée quelques jours plus tard (DELAI_REVISION_JOURS).
--
-- `quiz_sessions` fige les questions servies à un membre pour une journée :
-- répondre à la première ne doit pas changer les deux autres en cours de
-- route (les boutons portent seulement l'index et le choix).
--
-- `quiz_questions` accueille les questions générées par Gemini, en plus
-- des 42 questions statiques de `core/quiz.py`. La banque est partagée
-- entre les membres ; `quiz_etats` porte la progression de chacun.
-- ============================================

CREATE TABLE IF NOT EXISTS quiz_questions (
    id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    choix TEXT NOT NULL,
    bonne INTEGER NOT NULL,
    explication TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'ia',
    active INTEGER NOT NULL DEFAULT 1,
    date_creation TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS quiz_etats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    correct INTEGER NOT NULL DEFAULT 0,
    tentatives INTEGER NOT NULL DEFAULT 0,
    derniere_pose TEXT,
    derniere_reponse TEXT,
    prochaine_pose TEXT,
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    date_maj TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, question_id, environnement)
);

CREATE INDEX IF NOT EXISTS idx_quiz_etats_user_env
    ON quiz_etats(user_id, environnement, correct, prochaine_pose);

CREATE TABLE IF NOT EXISTS quiz_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    jour TEXT NOT NULL,
    environnement TEXT NOT NULL DEFAULT 'prod',
    question_ids TEXT NOT NULL,
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(user_id, jour, environnement)
);

-- Reprise de l'historique existant : une question déjà réussie au moins
-- une fois est maîtrisée ; une question seulement ratée devient révisable
-- trois jours après sa dernière tentative.
INSERT OR IGNORE INTO quiz_etats
    (user_id, question_id, environnement, correct, tentatives,
     derniere_pose, derniere_reponse, prochaine_pose)
SELECT
    user_id,
    question_id,
    environnement,
    MAX(correct),
    COUNT(*),
    MAX(jour),
    MAX(jour),
    CASE WHEN MAX(correct) = 0
         THEN date(MAX(jour), '+3 day')
         ELSE NULL
    END
FROM quiz_reponses
GROUP BY user_id, question_id, environnement;
