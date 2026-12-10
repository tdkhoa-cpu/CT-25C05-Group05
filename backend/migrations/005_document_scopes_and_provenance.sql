-- Migration 005: Document Scopes (course_shared vs student_private) and Concept Provenance Links

ALTER TABLE documents ADD COLUMN scope TEXT NOT NULL DEFAULT 'course_shared'
    CHECK (scope IN ('course_shared', 'student_private'));

ALTER TABLE documents ADD COLUMN owner_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE;

-- Enforce invariant: course_shared rows must have owner_id IS NULL;
-- student_private rows must have owner_id IS NOT NULL.
CREATE TRIGGER IF NOT EXISTS trg_documents_scope_insert
BEFORE INSERT ON documents
BEGIN
    SELECT RAISE(ABORT, 'course_shared documents must have owner_id IS NULL')
    WHERE NEW.scope = 'course_shared' AND NEW.owner_id IS NOT NULL;

    SELECT RAISE(ABORT, 'student_private documents must have owner_id IS NOT NULL')
    WHERE NEW.scope = 'student_private' AND NEW.owner_id IS NULL;
END;

CREATE TRIGGER IF NOT EXISTS trg_documents_scope_update
BEFORE UPDATE OF scope, owner_id ON documents
BEGIN
    SELECT RAISE(ABORT, 'course_shared documents must have owner_id IS NULL')
    WHERE NEW.scope = 'course_shared' AND NEW.owner_id IS NOT NULL;

    SELECT RAISE(ABORT, 'student_private documents must have owner_id IS NOT NULL')
    WHERE NEW.scope = 'student_private' AND NEW.owner_id IS NULL;
END;

CREATE INDEX IF NOT EXISTS idx_documents_course_scope_owner
    ON documents (course_code, scope, owner_id);

-- Provenance links between concepts and slide chunks
CREATE TABLE IF NOT EXISTS concept_slide_links (
    concept_id  TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    PRIMARY KEY (concept_id, document_id, page_number)
);