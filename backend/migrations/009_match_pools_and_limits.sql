CREATE TABLE IF NOT EXISTS match_daily_pools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL,
    pool_date TEXT NOT NULL,
    question_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(course_code, pool_date)
);

ALTER TABLE active_matches ADD COLUMN match_date TEXT;