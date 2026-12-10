"""Load course- and user-scoped SQLite sources for the AI and assessment modules."""

import re
import sqlite3

from ai_agent.modules.citation_check import extract_cited_pages


_SLIDE_COLUMNS = """
    CAST(sc.id AS TEXT) AS slide_id, sc.page_number AS page,
    sc.content AS text, d.sha256 AS file_hash, d.filename,
    d.scope, d.owner_id
"""
_USABLE_SLIDE = "sc.content <> 'Indexed content from ' || d.filename || '.'"
_STOP_WORDS = {
    "about", "concept", "does", "explain", "from", "have", "some",
    "tell", "that", "their", "this", "what", "with",
}


def _scope_clause(include_private: bool, student_id: int | None) -> tuple[str, tuple]:
    """Return SQL predicate and bind parameters enforcing BR-004 scope isolation."""
    if include_private and student_id is not None:
        return (
            "(d.scope = 'course_shared' OR (d.scope = 'student_private' AND d.owner_id = ?))",
            (int(student_id),),
        )
    return ("d.scope = 'course_shared' AND d.owner_id IS NULL", ())


def get_slide(
    conn: sqlite3.Connection,
    course: str,
    chunk_id: int,
    *,
    include_private: bool = False,
    student_id: int | None = None,
) -> dict | None:
    scope_sql, scope_params = _scope_clause(include_private, student_id)
    row = conn.execute(
        f"""
        SELECT {_SLIDE_COLUMNS}
        FROM slide_chunks sc JOIN documents d ON d.id = sc.document_id
        WHERE d.course_code = ? AND sc.id = ? AND {_USABLE_SLIDE} AND {scope_sql}
        """,
        (course, chunk_id, *scope_params),
    ).fetchone()
    return dict(row) if row else None


def reload_slides(
    conn: sqlite3.Connection,
    course: str,
    slides: list[dict],
    *,
    include_private: bool = False,
    student_id: int | None = None,
) -> list[dict]:
    """Reload each slide from SQLite so verification checks persisted DB state within scope."""
    reloaded = []
    for slide in slides:
        raw_id = slide.get("slide_id")
        try:
            chunk_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        record = get_slide(
            conn, course, chunk_id, include_private=include_private, student_id=student_id
        )
        if record is not None:
            reloaded.append(record)
    return reloaded


def retrieve_slides(
    conn: sqlite3.Connection,
    course: str,
    query: str,
    *,
    uploads_only: bool = False,
    include_private: bool = False,
    student_id: int | None = None,
) -> list[dict]:
    """Single scoped retrieval entrypoint (BR-004).

    - Course features (pools, tests, matches, concept map): include_private=False -> course_shared only.
    - Personal features (tutor, private study): include_private=True -> course_shared U own student_private.
    """
    words = dict.fromkeys(re.findall(r"[^\W_]+", query.lower()))
    terms = [word for word in words if len(word) >= 3 and word not in _STOP_WORDS][:12]
    if not terms:
        return []

    scope_sql, scope_params = _scope_clause(include_private, student_id)
    sources: dict[str, dict] = {}

    # 1. Primary FTS5 search with prefix wildcard so "process" matches "processes"
    fts_query = " OR ".join(f'"{term}"*' for term in terms)
    try:
        rows = conn.execute(
            f"""
            SELECT {_SLIDE_COLUMNS}
            FROM slide_chunks_fts
            JOIN slide_chunks sc ON sc.id = slide_chunks_fts.rowid
            JOIN documents d ON d.id = sc.document_id
            WHERE slide_chunks_fts MATCH ? AND d.course_code = ? AND {_USABLE_SLIDE}
              AND {scope_sql}
              AND (? = 0 OR d.uploaded_by IS NOT NULL)
            ORDER BY rank, sc.id
            LIMIT 12
            """,
            (fts_query, course, *scope_params, uploads_only),
        ).fetchall()
        for row in rows:
            sources.setdefault(str(row["slide_id"]), dict(row))
            if len(sources) == 3:
                return list(sources.values())
    except sqlite3.OperationalError:
        pass

    # 2. Direct LIKE fallback on slide_chunks if FTS5 index is empty/out-of-sync
    like_clauses = " OR ".join("LOWER(sc.content) LIKE ? OR LOWER(d.filename) LIKE ?" for _ in terms)
    like_params = [val for term in terms for val in (f"%{term}%", f"%{term}%")]
    fallback_rows = conn.execute(
        f"""
        SELECT {_SLIDE_COLUMNS}
        FROM slide_chunks sc
        JOIN documents d ON d.id = sc.document_id
        WHERE d.course_code = ? AND {_USABLE_SLIDE}
          AND {scope_sql}
          AND (? = 0 OR d.uploaded_by IS NOT NULL)
          AND ({like_clauses})
        ORDER BY d.uploaded_at DESC, sc.page_number ASC
        LIMIT 12
        """,
        (course, *scope_params, uploads_only, *like_params),
    ).fetchall()

    for row in fallback_rows:
        sources.setdefault(str(row["slide_id"]), dict(row))
        if len(sources) == 3:
            break

    return list(sources.values())


def citations_for_answer(
    conn: sqlite3.Connection,
    course: str,
    answer: str,
    sources: list[dict],
    *,
    include_private: bool = False,
    student_id: int | None = None,
) -> list[str]:
    by_page = {source["page"]: source for source in sources}
    citations = []
    for page in extract_cited_pages(answer):
        source = by_page.get(page)
        if source is None or get_slide(
            conn,
            course,
            int(source["slide_id"]),
            include_private=include_private,
            student_id=student_id,
        ) != source:
            return []
        citations.append(f"{source['filename']} p. {page}")
    return citations