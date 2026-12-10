-- Migration 007: Daily Sets, Per-Question Timers, Integrity Events, and Concept Map Drafts

CREATE TABLE IF NOT EXISTS daily_sets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    course_code    TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    concept_id     TEXT NOT NULL,
    pool_id        INTEGER REFERENCES daily_question_pools(id) ON DELETE SET NULL,
    set_date       TEXT NOT NULL,
    closes_at      TEXT NOT NULL, -- YYYY-MM-DDT23:59:59+00:00
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'complete', 'expired')),
    resolved_count INTEGER NOT NULL DEFAULT 0 CHECK (resolved_count BETWEEN 0 AND 10),
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_daily_sets_student_date ON daily_sets (student_id, set_date, status);

CREATE TABLE IF NOT EXISTS daily_set_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id          INTEGER NOT NULL REFERENCES daily_sets(id) ON DELETE CASCADE,
    position        INTEGER NOT NULL CHECK (position BETWEEN 1 AND 10),
    question_id     INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    time_limit_s    INTEGER NOT NULL CHECK (time_limit_s > 0),
    started_at      TEXT,
    submitted_at    TEXT,
    answer_text     TEXT,
    confidence      TEXT CHECK (confidence IN ('HIGH', 'LOW')),
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'answered', 'timed_out')),
    is_correct      INTEGER CHECK (is_correct IN (0, 1)),
    score           REAL,
    UNIQUE (set_id, position),
    UNIQUE (set_id, question_id)
);

CREATE TABLE IF NOT EXISTS integrity_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    set_id      INTEGER NOT NULL REFERENCES daily_sets(id) ON DELETE CASCADE,
    item_id     INTEGER REFERENCES daily_set_items(id) ON DELETE SET NULL,
    event_type  TEXT NOT NULL CHECK (event_type IN ('tab_blur', 'visibility_hidden', 'paste_blocked', 'copy_blocked')),
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_integrity_events_set ON integrity_events (set_id, student_id);

CREATE TABLE IF NOT EXISTS concept_map_drafts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    created_by  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    status      TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    draft_json  TEXT NOT NULL,
    diff_json   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    reviewed_at TEXT
);