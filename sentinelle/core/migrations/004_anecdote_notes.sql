-- ============================================
-- Sentinelle Spatiale — Migration 004
-- Notes des anecdotes (demande 30/09) : les
-- deux lecteurs notent sur 5 chaque anecdote
-- par réaction Discord (⭐1..5). Gemini reçoit
-- la liste des anecdotes + notes à chaque
-- requête de réapprovisionnement hebdo.
-- ============================================

CREATE TABLE IF NOT EXISTS anecdote_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    index_anecdote INTEGER NOT NULL,      -- index dans le pool (graines 0..41, générées ensuite)
    note INTEGER NOT NULL,                -- 1 à 5
    auteur_discord_id TEXT,               -- qui a réagi (info, pas de contrainte)
    message_id_discord TEXT,              -- message du matin où la réaction a été trouvée
    date_note TEXT NOT NULL DEFAULT (datetime('now')),

    UNIQUE (index_anecdote, auteur_discord_id)  -- 1 note par personne ; la dernière gagne (upsert)
);

CREATE INDEX IF NOT EXISTS idx_notes_anecdote ON anecdote_notes(index_anecdote);

-- État du réappro hebdo (une ligne dans source_state, module 'anecdotes' :
-- clé 'reappro_hebdo' du JSON donnees_etat)
-- { "derniere_generation": "2026-10-03T05:00:00+00:00", ... }
