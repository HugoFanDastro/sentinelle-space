-- ============================================
-- Sentinelle Spatiale — Migration 018
-- Fiabilité communautaire (P10-B, 03/12/2026)
--
-- 1) `annonces_niveaux` : marqueur PERSISTANT d'une annonce de palier.
--    Clé métier : (environnement, membre, niveau). Il distingue une annonce
--    déjà livrée, une livraison en cours, une livraison incertaine et un
--    échec définitif. Aucun historique n'est fabriqué pour les membres
--    existants : la table démarre vide et une annonce n'est créée que sur
--    une vraie montée ou la toute première attribution du niveau 1.
--
-- 2) `journal_suppressions` : trace minimale des suppressions de messages
--    communautaires (identifiants, type, période, origine, motif, résultat).
--    Aucun contenu, aucun token, aucun auteur inventé. Rétention bornée.
-- ============================================

CREATE TABLE IF NOT EXISTS annonces_niveaux (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    environnement TEXT NOT NULL DEFAULT 'prod',
    user_id TEXT NOT NULL,
    niveau INTEGER NOT NULL,
    statut TEXT NOT NULL DEFAULT 'en_cours',
    tentatives INTEGER NOT NULL DEFAULT 1,
    message_id TEXT,
    derniere_erreur TEXT,
    -- Retry-After explicite de Discord (secondes), respecté avant reprise.
    retry_apres REAL,
    date_creation TEXT NOT NULL,
    date_maj TEXT NOT NULL,
    UNIQUE(environnement, user_id, niveau)
);

CREATE INDEX IF NOT EXISTS idx_annonces_niveaux_statut
    ON annonces_niveaux(statut, date_maj);

CREATE TABLE IF NOT EXISTS journal_suppressions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL,
    salon_id TEXT,
    guild_id TEXT,
    type_message TEXT NOT NULL DEFAULT 'message_communautaire',
    periode TEXT,
    origine TEXT NOT NULL,
    motif TEXT NOT NULL,
    resultat TEXT NOT NULL,
    acteur_id TEXT,
    evenement_gateway TEXT,
    date_evenement TEXT NOT NULL,
    date_creation TEXT NOT NULL,
    date_confirmation TEXT
);

CREATE INDEX IF NOT EXISTS idx_journal_suppressions_message
    ON journal_suppressions(message_id, date_creation);

CREATE INDEX IF NOT EXISTS idx_journal_suppressions_date
    ON journal_suppressions(date_creation);
