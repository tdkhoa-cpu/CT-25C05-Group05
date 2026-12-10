ALTER TABLE answer_logs ADD COLUMN selected_choice TEXT
    CHECK (selected_choice IN ('A', 'B', 'C', 'D'));
