-- Migration 003: Prerequisite DAG, Slide Citations, Append-Only Logs, and Test Snapshots

-- 1. Prerequisite DAG (edges between concepts.id)
CREATE TABLE IF NOT EXISTS concept_prerequisites (
    prereq_id  TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    concept_id TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    PRIMARY KEY (prereq_id, concept_id),
    CHECK (prereq_id <> concept_id)
);

CREATE TRIGGER IF NOT EXISTS trg_prereq_acyclic BEFORE INSERT ON concept_prerequisites
BEGIN
    SELECT RAISE(ABORT, 'Cycle detected: prerequisite graph must remain a DAG')
    WHERE EXISTS (
        WITH RECURSIVE anc(id) AS (
            SELECT new.prereq_id
            UNION
            SELECT p.prereq_id FROM concept_prerequisites p JOIN anc ON p.concept_id = anc.id
        )
        SELECT 1 FROM anc WHERE id = new.concept_id
    );
END;

CREATE TRIGGER IF NOT EXISTS trg_prereq_no_update BEFORE UPDATE ON concept_prerequisites
BEGIN
    SELECT RAISE(ABORT, 'Edit prerequisite edges via DELETE and INSERT');
END;

-- 2. Documents, Slide Chunks & FTS5 Hybrid Retrieval
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    uploaded_by INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    filename    TEXT NOT NULL,
    file_type   TEXT NOT NULL CHECK (file_type IN ('PDF','PPTX','SYLLABUS')),
    sha256      TEXT NOT NULL CHECK (length(sha256) = 64),
    page_count  INTEGER,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (course_code, sha256)
);

CREATE TABLE IF NOT EXISTS slide_chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    chunk_index INTEGER NOT NULL DEFAULT 0,
    content     TEXT NOT NULL,
    chroma_id   TEXT UNIQUE,
    UNIQUE (document_id, page_number, chunk_index)
);

CREATE VIRTUAL TABLE IF NOT EXISTS slide_chunks_fts USING fts5(
    content,
    content='slide_chunks',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS slide_chunks_ai AFTER INSERT ON slide_chunks BEGIN
    INSERT INTO slide_chunks_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS slide_chunks_ad AFTER DELETE ON slide_chunks BEGIN
    INSERT INTO slide_chunks_fts(slide_chunks_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
END;

CREATE TRIGGER IF NOT EXISTS slide_chunks_au AFTER UPDATE OF content ON slide_chunks BEGIN
    INSERT INTO slide_chunks_fts(slide_chunks_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
    INSERT INTO slide_chunks_fts(rowid, content) VALUES (new.id, new.content);
END;

-- 3. Question Bank with Enforced Slide Citations
CREATE TABLE IF NOT EXISTS questions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code    TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    concept_id     TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    chunk_id       INTEGER NOT NULL REFERENCES slide_chunks(id),
    stem           TEXT NOT NULL,
    options_json   TEXT NOT NULL,
    correct_answer TEXT NOT NULL,
    explanation    TEXT,
    cited_sha256   TEXT NOT NULL CHECK (length(cited_sha256) = 64),
    cited_page     INTEGER NOT NULL,
    citation_ok    INTEGER NOT NULL DEFAULT 1 CHECK (citation_ok = 1),
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TRIGGER IF NOT EXISTS trg_questions_citation_ins BEFORE INSERT ON questions
WHEN NOT EXISTS (
    SELECT 1
    FROM slide_chunks c
    JOIN documents d ON d.id = c.document_id
    WHERE c.id = new.chunk_id
      AND d.course_code = new.course_code
      AND d.sha256 = new.cited_sha256
      AND c.page_number = new.cited_page
)
BEGIN
    SELECT RAISE(ABORT, 'Citation check failed: chunk_id, sha256, or page_number does not match source slide');
END;

-- 4. Append-Only Practice Logs & Root-Cause Diagnoses
CREATE TABLE IF NOT EXISTS answer_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    question_id   INTEGER NOT NULL REFERENCES questions(id),
    concept_id    TEXT NOT NULL REFERENCES concepts(id),
    observed_xt   INTEGER NOT NULL CHECK (observed_xt IN (0, 1)),
    confidence    TEXT NOT NULL CHECK (confidence IN ('HIGH', 'LOW')),
    delta_t_days  REAL,
    pattern_flag  INTEGER NOT NULL DEFAULT 0 CHECK (pattern_flag IN (0, 1)),
    answered_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TRIGGER IF NOT EXISTS trg_answer_logs_no_update BEFORE UPDATE ON answer_logs
BEGIN SELECT RAISE(ABORT, 'answer_logs is append-only'); END;

CREATE TRIGGER IF NOT EXISTS trg_answer_logs_no_delete BEFORE DELETE ON answer_logs
BEGIN SELECT RAISE(ABORT, 'answer_logs is append-only'); END;

CREATE TABLE IF NOT EXISTS diagnoses (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    log_id               INTEGER NOT NULL UNIQUE REFERENCES answer_logs(id) ON DELETE CASCADE,
    failed_concept_id    TEXT NOT NULL REFERENCES concepts(id),
    root_concept_id      TEXT REFERENCES concepts(id),
    diagnosis_type       TEXT NOT NULL CHECK (diagnosis_type IN ('SLIP_NOISE', 'CONFIRMED_GAP', 'UNCERTAIN_GAP')),
    pl_failed            REAL,
    pl_root              REAL,
    remediation_chunk_id INTEGER REFERENCES slide_chunks(id),
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 5. Class Tests with Snapshot Weights & Skipped-Item Support
CREATE TABLE IF NOT EXISTS class_tests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    opens_at    TEXT NOT NULL,
    closes_at   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'SCHEDULED' CHECK (status IN ('SCHEDULED','OPEN','CLOSED','SCORED')),
    snapshot_at TEXT,
    CHECK (closes_at > opens_at)
);

CREATE TABLE IF NOT EXISTS test_items (
    test_id        INTEGER NOT NULL REFERENCES class_tests(id) ON DELETE CASCADE,
    question_id    INTEGER NOT NULL REFERENCES questions(id),
    position       INTEGER NOT NULL,
    cq             INTEGER NOT NULL DEFAULT 0 CHECK (cq >= 0),
    nq             INTEGER NOT NULL DEFAULT 0 CHECK (nq >= 0),
    p_q            REAL,
    d_q            REAL,
    uniform_weight INTEGER NOT NULL DEFAULT 0 CHECK (uniform_weight IN (0, 1)),
    PRIMARY KEY (test_id, question_id)
);

CREATE TABLE IF NOT EXISTS test_responses (
    score_id    INTEGER NOT NULL REFERENCES class_test_scores(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id),
    answer      TEXT,
    is_correct  INTEGER CHECK (is_correct IN (0, 1)),
    confidence  TEXT CHECK (confidence IN ('HIGH', 'LOW')),
    points      REAL NOT NULL,
    PRIMARY KEY (score_id, question_id),
    CHECK (
        (answer IS NULL AND is_correct IS NULL AND points = 0)
        OR
        (answer IS NOT NULL AND is_correct IS NOT NULL)
    )
);

CREATE TRIGGER IF NOT EXISTS trg_test_resp_no_update BEFORE UPDATE ON test_responses
BEGIN SELECT RAISE(ABORT, 'test_responses is immutable after submit'); END;

CREATE TRIGGER IF NOT EXISTS trg_test_resp_no_delete BEFORE DELETE ON test_responses
BEGIN SELECT RAISE(ABORT, 'test_responses is immutable after submit'); END;

-- 6. Cohort Standing View (Rank 1 => 1/N, never Top 0.0%)
CREATE VIEW IF NOT EXISTS v_cohort_standing AS
SELECT e.student_id,
       e.elo,
       (SELECT COUNT(*) FROM student_elo x WHERE x.elo > e.elo) + 1 AS exact_rank,
       (SELECT COUNT(*) FROM student_elo) AS cohort_size,
       ROUND(
           100.0 * ((SELECT COUNT(*) FROM student_elo x WHERE x.elo > e.elo) + 1)
           / (SELECT COUNT(*) FROM student_elo),
           1
       ) AS top_percent
FROM student_elo e;

-- 1. Add display_policy column to model_parameters (default 'relative')
ALTER TABLE model_parameters ADD COLUMN display_policy TEXT NOT NULL DEFAULT 'relative'
    CHECK (display_policy IN ('relative', 'absolute'));

-- 2. Restore v_citation_check audit view
CREATE VIEW IF NOT EXISTS v_citation_check AS
SELECT q.id AS question_id,
       (d.sha256 = q.cited_sha256 AND c.page_number = q.cited_page) AS passed
FROM questions q
JOIN slide_chunks c ON c.id = q.chunk_id
JOIN documents d    ON d.id = c.document_id;

-- 3. BKT posterior history & active head-to-head match state (aligned with Member 4 names)
CREATE TABLE IF NOT EXISTS mastery_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    log_id     INTEGER NOT NULL REFERENCES answer_logs(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    concept_id TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    pl_before  REAL NOT NULL,
    pl_after   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS active_matches (
    match_id       TEXT PRIMARY KEY,
    student_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    course_code    TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    opponent_label TEXT NOT NULL,
    opponent_elo   REAL NOT NULL,
    expected_score REAL NOT NULL,
    question_ids   TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'IN_PROGRESS' CHECK (status IN ('IN_PROGRESS', 'COMPLETED')),
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (abs(opponent_elo - 1500) <= 650)
);

-- 4. Seed DAG prerequisite edges matching 002 concepts
INSERT OR IGNORE INTO concept_prerequisites (prereq_id, concept_id) VALUES
    ('phys_mem', 'paging'),
    ('phys_mem', 'virtual_mem'),
    ('paging', 'tlb'),
    ('paging', 'page_faults'),
    ('virtual_mem', 'page_faults'),
    ('page_faults', 'page_repl'),
    ('pointers', 'trees'),
    ('pointers', 'graphs'),
    ('trees', 'avl'),
    ('graphs', 'dag_sort'),
    ('ip_address', 'tcp_handshake'),
    ('tcp_handshake', 'congestion');

-- 5. Seed initial documents, slide chunks, verified questions & Class Test 3
INSERT OR IGNORE INTO documents (id, course_code, filename, file_type, sha256, page_count) VALUES
    (1, 'CSC10007', 'Lec 04 - Virtual Memory & Paging.pdf', 'PDF',
     'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 48),
    (2, 'CSC10007', 'Lec 03 - Paging & TLB Hardware.pdf', 'PDF',
     '7f83b16587009a008271e1948d39e31d47ae41e4649b934ca495991b7852b855', 36);

INSERT OR IGNORE INTO slide_chunks (id, document_id, page_number, chunk_index, content) VALUES
    (1, 1, 22, 0, 'FIFO page replacement does not satisfy the stack property, producing Belady Anomaly when increasing frames from 3 to 4 on [1,2,3,4,1,2,5,1,2,3,4,5].'),
    (2, 2, 28, 0, 'Effective Memory Access Time (EMAT) with 98% TLB hit rate, 10ns TLB, and 100ns RAM is (10 + 100) + 0.02 * 100 = 112ns.'),
    (3, 1, 14, 0, 'The Memory Management Unit (MMU) checks valid/invalid bits in the page table entry and triggers a page fault trap to the OS.');

INSERT OR IGNORE INTO questions (
    id, course_code, concept_id, chunk_id, stem, options_json, correct_answer, explanation, cited_sha256, cited_page, citation_ok
) VALUES
    (1, 'CSC10007', 'page_repl', 1,
     'Why does increasing page frame allocation from 3 to 4 in a FIFO page replacement scheme sometimes increase total page faults?',
     '[{"id":"A","text":"A. FIFO does not preserve the stack property, meaning 3 frames is not always a subset of 4 frames."},{"id":"B","text":"B. The virtual address translation table overflows at 4 frames."},{"id":"C","text":"C. Dirty pages flush asynchronously causing stalls."},{"id":"D","text":"D. TLB miss penalties compound exponentially."}]',
     'A', 'FIFO is not a stack algorithm, producing Belady’s Anomaly.',
     'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 22, 1),
    (2, 'CSC10007', 'tlb', 2,
     'If a system has a TLB hit rate of 98% (TLB = 10ns, RAM = 100ns), what is the EMAT assuming 1-level paging?',
     '[{"id":"A","text":"A. 110 ns"},{"id":"B","text":"B. 112 ns (10ns + 100ns + 0.02 * 100ns)"},{"id":"C","text":"C. 198 ns"},{"id":"D","text":"D. 210 ns"}]',
     'B', 'EMAT = (10ns + 100ns) + 0.02 * (100ns) = 112 ns.',
     '7f83b16587009a008271e1948d39e31d47ae41e4649b934ca495991b7852b855', 28, 1),
    (3, 'CSC10007', 'virtual_mem', 3,
     'What hardware element triggers a trap to the OS when an invalid page table entry is accessed?',
     '[{"id":"A","text":"A. Memory Management Unit (MMU)"},{"id":"B","text":"B. Disk Controller DMA"},{"id":"C","text":"C. L1 Instruction Cache"},{"id":"D","text":"D. Arithmetic Logic Unit (ALU)"}]',
     'A', 'The MMU inspects the valid/invalid bit and raises a page-fault trap.',
     'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 14, 1);

INSERT OR IGNORE INTO class_tests (id, course_code, title, opens_at, closes_at, status, snapshot_at) VALUES
    (1, 'CSC10007', 'Test 3 — Operating Systems & Virtual Memory', '2026-01-01T00:00:00Z', '2027-01-01T00:00:00Z', 'OPEN', '2026-01-01T00:00:00Z');

INSERT OR IGNORE INTO test_items (test_id, question_id, position, cq, nq, p_q, d_q, uniform_weight) VALUES
    (1, 1, 1, 21, 34, 0.611, 0.389, 0),
    (1, 2, 2, 9,  12, 0.714, 0.286, 1),
    (1, 3, 3, 17, 41, 0.419, 0.581, 0);