ALTER TABLE model_parameters ADD COLUMN tau_mastery REAL NOT NULL DEFAULT 0.85
    CHECK (tau_mastery BETWEEN 0.0 AND 1.0);

ALTER TABLE daily_set_items ADD COLUMN grading_comment TEXT;
ALTER TABLE daily_set_items ADD COLUMN needs_instructor_review INTEGER NOT NULL DEFAULT 0
    CHECK (needs_instructor_review IN (0, 1));

-- Keep timestamps in UTC and use the Ho Chi Minh City calendar for open sets.
UPDATE daily_sets
SET set_date = date(created_at, '+7 hours'),
    closes_at = date(created_at, '+7 hours') || 'T16:59:59+00:00'
WHERE status = 'open';
