-- ============================================
-- Sentinelle Spatiale — Schéma de base de données
-- SQLite
-- ============================================

-- Table principale : tous les événements spatiaux détectés
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    categorie TEXT NOT NULL,              -- ex: 'lancement', 'exoplanete', 'eclipse'...
    sous_categorie TEXT,                  -- ex: 'SpaceX', 'NASA', 'Ariane'...
    titre TEXT NOT NULL,
    description TEXT,
    date_evenement TEXT,                  -- UTC, format ISO 8601 (peut être NULL si inconnue, ex: découverte)
    statut TEXT NOT NULL DEFAULT 'a_venir',  -- 'a_venir', 'reporte', 'termine', 'annule'
    donnees_brutes TEXT,                  -- JSON complet de la source (pour debug / réutilisation)
    date_creation TEXT NOT NULL DEFAULT (datetime('now')),
    date_maj TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_events_categorie ON events(categorie);
CREATE INDEX IF NOT EXISTS idx_events_statut ON events(statut);
CREATE INDEX IF NOT EXISTS idx_events_date ON events(date_evenement);


-- Table des paliers d'alerte programmés pour chaque événement
CREATE TABLE IF NOT EXISTS alert_schedule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    palier TEXT NOT NULL,                 -- ex: '7j', '1j', 'T-15min', '1an', '1mois'
    date_prevue_envoi TEXT NOT NULL,      -- UTC, ISO 8601
    envoye INTEGER NOT NULL DEFAULT 0,    -- 0 = false, 1 = true
    date_envoi_reel TEXT,                 -- NULL tant que non envoyé

    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_alert_event ON alert_schedule(event_id);
CREATE INDEX IF NOT EXISTS idx_alert_envoye ON alert_schedule(envoye);
CREATE INDEX IF NOT EXISTS idx_alert_date_prevue ON alert_schedule(date_prevue_envoi);


-- Table de trace des messages Discord réellement envoyés (pour édition future)
CREATE TABLE IF NOT EXISTS posted_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    palier TEXT NOT NULL,
    message_id_discord TEXT NOT NULL,     -- ID renvoyé par Discord (pour PATCH plus tard)
    webhook_utilise TEXT NOT NULL,        -- catégorie du webhook (ex: 'lancements')
    date_envoi TEXT NOT NULL DEFAULT (datetime('now')),

    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_posted_event ON posted_messages(event_id);


-- Table de curseur/état par module (évite de retraiter les mêmes données)
CREATE TABLE IF NOT EXISTS source_state (
    module TEXT PRIMARY KEY,              -- ex: 'apod', 'exoplanetes', 'actus_rss'
    dernier_id_traite TEXT,               -- dernier identifiant externe déjà traité
    derniere_execution TEXT,              -- UTC, ISO 8601
    donnees_etat TEXT                     -- JSON libre si besoin de stocker plus d'infos
);