-- Migration 002: Shared Math, Parameter, and Course Tables (linked by account.id)

CREATE TABLE IF NOT EXISTS courses (
    code TEXT PRIMARY KEY,
    title TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS concepts (
    id TEXT PRIMARY KEY,
    course_code TEXT NOT NULL REFERENCES courses(code) ON DELETE CASCADE,
    label TEXT NOT NULL,
    description TEXT NOT NULL,
    slides TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_parameters (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    k_factor REAL NOT NULL CHECK (k_factor BETWEEN 1 AND 100),
    half_life_days REAL NOT NULL CHECK (half_life_days > 0),
    tau REAL NOT NULL CHECK (tau BETWEEN 0.0 AND 1.0),
    tau_slip REAL NOT NULL CHECK (tau_slip BETWEEN 0.0 AND 1.0),
    tau_gap REAL NOT NULL CHECK (tau_gap BETWEEN 0.0 AND 1.0 AND tau_gap < tau_slip),
    gamma REAL NOT NULL CHECK (gamma >= 0.0),
    updated_by INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS student_elo (
    student_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    elo REAL NOT NULL DEFAULT 1500.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS student_mastery (
    student_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    concept_id TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    p_learn REAL NOT NULL DEFAULT 0.30 CHECK (p_learn >= 0.0 AND p_learn <= 1.0),
    consecutive_wrong INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_wrong >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (student_id, concept_id)
);

CREATE TABLE IF NOT EXISTS match_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    opponent_label TEXT NOT NULL,
    student_score INTEGER NOT NULL,
    opponent_score INTEGER NOT NULL,
    elo_before REAL NOT NULL,
    elo_after REAL NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('win', 'draw', 'loss')),
    played_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_match_history_student_id ON match_history (student_id);

CREATE TABLE IF NOT EXISTS class_test_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    test_name TEXT NOT NULL,
    total_score REAL NOT NULL,
    breakdown_json TEXT NOT NULL,
    submitted_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_class_test_scores_student_id ON class_test_scores (student_id);

-- Reference catalog seed (idempotent)
INSERT OR IGNORE INTO courses (code, title) VALUES
    ('CSC10007', 'Operating Systems'),
    ('CSC10002', 'Data Structures & Algorithms'),
    ('CSC10008', 'Computer Networks');

INSERT OR IGNORE INTO concepts (id, course_code, label, description, slides) VALUES
    ('phys_mem', 'CSC10007', 'Physical Memory', 'Hardware RAM framing and memory addresses.', 'Lec 01 (Slides 4-12)'),
    ('paging', 'CSC10007', 'Paging & Tables', 'Translation of logical to physical page numbers.', 'Lec 03 (Slides 8-24)'),
    ('tlb', 'CSC10007', 'TLB Hardware Cache', 'MMU hardware lookaside buffer cache.', 'Lec 03 (Slides 25-34)'),
    ('virtual_mem', 'CSC10007', 'Virtual Memory', 'Abstraction isolating logical memory from RAM.', 'Lec 04 (Slides 12-19)'),
    ('page_faults', 'CSC10007', 'Page Fault Handler', 'Trap handler fetching missing pages from disk.', 'Lec 04 (Slides 20-28)'),
    ('page_repl', 'CSC10007', 'Page Replacement', 'Eviction algorithms under memory pressure.', 'Lec 04 (Slides 22-38)'),
    ('pointers', 'CSC10002', 'Pointers & Memory', 'Direct RAM reference management.', 'Lec 01 (Slides 2-15)'),
    ('trees', 'CSC10002', 'Binary Search Trees', 'Ordered dynamic search structures.', 'Lec 03 (Slides 1-20)'),
    ('avl', 'CSC10002', 'AVL Rotations', 'Self-balancing height constraints.', 'Lec 03 (Slides 21-40)'),
    ('graphs', 'CSC10002', 'Graph Adjacency', 'Node-edge representations.', 'Lec 06 (Slides 5-18)'),
    ('dag_sort', 'CSC10002', 'Topological Sort', 'Linear ordering of DAG dependencies.', 'Lec 06 (Slides 19-35)'),
    ('ip_address', 'CSC10008', 'IP Addressing', 'Network layer logical addressing.', 'Lec 02 (Slides 1-18)'),
    ('tcp_handshake', 'CSC10008', 'TCP 3-Way Handshake', 'SYN, SYN-ACK, ACK connection state.', 'Lec 04 (Slides 10-25)'),
    ('congestion', 'CSC10008', 'TCP Congestion Control', 'AIMD and slow start windowing.', 'Lec 05 (Slides 12-30)');

INSERT OR IGNORE INTO model_parameters (
    id, k_factor, half_life_days, tau, tau_slip, tau_gap, gamma, updated_by, updated_at
) VALUES (
    1, 16.0, 30.0, 0.60, 0.70, 0.50, 1.0, NULL, '2026-01-01T00:00:00+00:00'
);