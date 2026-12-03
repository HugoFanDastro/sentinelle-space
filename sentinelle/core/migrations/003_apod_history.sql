CREATE TABLE IF NOT EXISTS apod_history (
    apod_date TEXT PRIMARY KEY,
    url TEXT,
    sent_at TEXT NOT NULL
);