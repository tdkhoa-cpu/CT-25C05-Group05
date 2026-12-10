"""Protected course catalog, concept map, and AI tutor endpoints."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, status

from app.dependencies import AuthenticatedSession, get_current_session, get_db
from app.schemas import ConceptItem, CourseItem, TutorAskRequest, TutorAskResponse

router = APIRouter(
    tags=["courses"],
    dependencies=[Depends(get_current_session)],
)


@router.get("/courses", response_model=list[CourseItem])
def list_courses(conn: sqlite3.Connection = Depends(get_db)) -> list[CourseItem]:
    """Return available courses for the signed-in user."""
    rows = conn.execute("SELECT code, title FROM courses ORDER BY code").fetchall()
    return [CourseItem(code=row["code"], title=row["title"]) for row in rows]


@router.get("/courses/{course_code}/concepts", response_model=list[ConceptItem])
def list_course_concepts(
    course_code: str,
    conn: sqlite3.Connection = Depends(get_db),
) -> list[ConceptItem]:
    """Return concepts belonging to a course for the signed-in user."""
    course = conn.execute(
        "SELECT code FROM courses WHERE code = ?",
        (course_code,),
    ).fetchone()
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="course not found",
        )
    rows = conn.execute(
        """
        SELECT id, course_code, label, description, slides
        FROM concepts
        WHERE course_code = ?
        ORDER BY id
        """,
        (course_code,),
    ).fetchall()
    return [
        ConceptItem(
            id=row["id"],
            course_code=row["course_code"],
            label=row["label"],
            description=row["description"],
            slides=row["slides"],
        )
        for row in rows
    ]

@router.delete("/courses/{course_code}/documents/{document_id:path}")
def delete_course_document(
    course_code: str,
    document_id: str,
    session: AuthenticatedSession = Depends(get_current_session),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, object]:
    """Delete a course document if no student answer logs or class test responses cite it."""
    user_obj = getattr(session, "user", None) or getattr(session, "account", None)
    role = getattr(session, "role", None) or getattr(user_obj, "role", "")
    if str(role).lower() != "instructor":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Instructor role required.",
        )

    course = conn.execute(
        "SELECT code FROM courses WHERE code = ?",
        (course_code,),
    ).fetchone()
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found.",
        )

    doc = conn.execute(
        "SELECT id, filename FROM documents WHERE id = ? AND course_code = ?",
        (document_id, course_code),
    ).fetchone()
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found in this course.",
        )

    # 1. Block deletion if immutable student answer logs or class test responses cite this document
    logged = conn.execute(
        """
        SELECT 1 FROM answer_logs al
        JOIN questions q ON q.id = al.question_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        WHERE sc.document_id = ?
        LIMIT 1
        """,
        (document_id,),
    ).fetchone()
    if logged is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete: student answer logs already cite this document.",
        )

    tested = conn.execute(
        """
        SELECT 1 FROM test_responses tr
        JOIN questions q ON q.id = tr.question_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        WHERE sc.document_id = ?
        LIMIT 1
        """,
        (document_id,),
    ).fetchone()
    if tested is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete: submitted class test responses already cite this document.",
        )

    # 2. Remove unattempted class test items, pool entries, and questions tied to this document's chunks
    q_subquery = """
        SELECT q.id FROM questions q
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        WHERE sc.document_id = ?
    """
    conn.execute(f"DELETE FROM test_items WHERE question_id IN ({q_subquery})", (document_id,))
    conn.execute(f"DELETE FROM pool_questions WHERE question_id IN ({q_subquery})", (document_id,))
    conn.execute(f"DELETE FROM questions WHERE id IN ({q_subquery})", (document_id,))

    # 3. Delete document (cascades to slide_chunks, slide_chunks_fts, and concept_slide_links)
    conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
    conn.commit()

    return {"deleted": True, "document_id": document_id, "title": doc["filename"]}