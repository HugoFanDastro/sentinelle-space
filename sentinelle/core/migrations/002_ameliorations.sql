-- Migration 002 : amélioration de l'identification des événements et des alertes.
-- Les colonnes et les index sont ajoutés séparément pour rester strictement additif.

ALTER TABLE events ADD COLUMN source TEXT;
ALTER TABLE events ADD COLUMN external_id TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS ux_events_source_external_id
    ON events(source, external_id);

CREATE UNIQUE INDEX IF NOT EXISTS ux_alert_schedule_event_palier
    ON alert_schedule(event_id, palier);
