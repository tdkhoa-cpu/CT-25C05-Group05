-- Migration 005: Multi-type question columns and daily question pools

ALTER TABLE questions ADD COLUMN question_type TEXT NOT NULL DEFAULT 'mcq'
    CHECK (question_type IN ('mcq', 'fill_blank', 'short_essay'));
ALTER TABLE questions ADD COLUMN accepted_answers_json TEXT;
ALTER TABLE questions ADD COLUMN rubric_json TEXT;
ALTER TABLE questions ADD COLUMN difficulty TEXT NOT NULL DEFAULT 'medium'
    CHECK (difficulty IN ('easy', 'medium', 'hard'));

CREATE TABLE IF NOT EXISTS daily_question_pools (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_key    TEXT NOT NULL UNIQUE,
    course_code TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    concept_id  TEXT NOT NULL,
    pool_date   TEXT NOT NULL,
    target_size INTEGER NOT NULL DEFAULT 50 CHECK (target_size >= 1),
    status      TEXT NOT NULL DEFAULT 'READY' CHECK (status IN ('BUILDING', 'READY', 'EXHAUSTED', 'ARCHIVED')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (course_code, concept_id, pool_date)
);

CREATE TRIGGER IF NOT EXISTS trg_daily_question_pools_concept
BEFORE INSERT ON daily_question_pools
WHEN new.concept_id <> 'ALL_COURSE'
 AND NOT EXISTS (
     SELECT 1 FROM concepts c
     WHERE c.id = new.concept_id AND c.course_code = new.course_code
 )
BEGIN
    SELECT RAISE(ABORT, 'daily_question_pools.concept_id must exist in concepts for course_code or equal ALL_COURSE');
END;

CREATE TRIGGER IF NOT EXISTS trg_daily_question_pools_concept_upd
BEFORE UPDATE OF course_code, concept_id ON daily_question_pools
WHEN new.concept_id <> 'ALL_COURSE'
 AND NOT EXISTS (
     SELECT 1 FROM concepts c
     WHERE c.id = new.concept_id AND c.course_code = new.course_code
 )
BEGIN
    SELECT RAISE(ABORT, 'daily_question_pools.concept_id must exist in concepts for course_code or equal ALL_COURSE');
END;

CREATE TABLE IF NOT EXISTS pool_questions (
    pool_id     INTEGER NOT NULL REFERENCES daily_question_pools(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    added_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (pool_id, question_id)
);

CREATE TRIGGER IF NOT EXISTS trg_pool_questions_verified
BEFORE INSERT ON pool_questions
WHEN NOT EXISTS (
    SELECT 1
    FROM daily_question_pools p
    JOIN questions q ON q.id = new.question_id
    JOIN slide_chunks sc ON sc.id = q.chunk_id
    JOIN documents d ON d.id = sc.document_id
    WHERE p.id = new.pool_id
      AND q.course_code = p.course_code
      AND (p.concept_id = 'ALL_COURSE' OR q.concept_id = p.concept_id)
      AND q.citation_ok = 1
      AND d.course_code = q.course_code
      AND d.sha256 = q.cited_sha256
      AND sc.page_number = q.cited_page
)
BEGIN
    SELECT RAISE(ABORT, 'Question failed course, concept, or citation verification for this pool');
END;

CREATE TABLE IF NOT EXISTS pool_draws (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_id           INTEGER NOT NULL REFERENCES daily_question_pools(id) ON DELETE CASCADE,
    student_id        INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    question_ids_json TEXT NOT NULL,
    drawn_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_pool_draws_student_pool ON pool_draws (student_id, pool_id);

CREATE TABLE IF NOT EXISTS pool_draw_items (
    draw_id     INTEGER NOT NULL REFERENCES pool_draws(id) ON DELETE CASCADE,
    pool_id     INTEGER NOT NULL REFERENCES daily_question_pools(id) ON DELETE CASCADE,
    student_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL CHECK (position >= 1),
    PRIMARY KEY (pool_id, student_id, question_id)
);

CREATE INDEX IF NOT EXISTS idx_pool_draw_items_draw ON pool_draw_items (draw_id, position);
