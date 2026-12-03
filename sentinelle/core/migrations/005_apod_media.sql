-- Phase 7 / demande 01/10 : les IMAGES APOD sont archivées dans la BDD.
-- Jusqu'ici apod_history ne gardait que l'URL (anti-doublon) : si NASA
-- déplace l'image, l'historique n'est plus qu'une liste de liens morts.
CREATE TABLE IF NOT EXISTS apod_media (
    apod_date   TEXT PRIMARY KEY,      -- date APOD (clé naturelle)
    url         TEXT,                  -- URL d'origine (traçabilité)
    hd_url      TEXT,                  -- URL HD d'origine si fournie
    titre       TEXT,
    media_type  TEXT,                  -- image | video
    fichier     TEXT,                  -- nom du fichier téléchargé (images/)
    octets      INTEGER,               -- taille du téléchargement
    telecharge_at TEXT NOT NULL        -- ISO UTC du téléchargement
);
