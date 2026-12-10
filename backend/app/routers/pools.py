"""Daily question pool inspection and repeat-free student draw endpoints."""

from __future__ import annotations

import json
import random
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ai_agent.modules import quiz_maker
from ai_agent.utils.llm_client import LLMUnavailable

from app.dependencies import get_clock, get_current_user, get_db, require_instructor
from app.schemas import (
    PoolDrawHistoryItem,
    PoolDrawRequest,
    PoolDrawResponse,
    PoolQuestionChoice,
    PoolQuestionItem,
    PoolSummaryItem,
    UserPublic,
)
from app.security import VIETNAM_TZ, format_iso
from app.study_ai import reload_slides, retrieve_slides

router = APIRouter(prefix="/pools", tags=["pools"])

TIME_LIMITS_S: dict[str, int] = {
    "mcq": 60,
    "fill_blank": 90,
    "short_essay": 300,
}


def _resolve_concept_id(conn: sqlite3.Connection, course_code: str, concept: str) -> str:
    """Resolve a concept id or case-insensitive label within a course, or ALL_COURSE."""
    cleaned = concept.strip()
    if cleaned.upper() == "ALL_COURSE":
        return "ALL_COURSE"
    row = conn.execute(
        """
        SELECT id
        FROM concepts
        WHERE course_code = ? AND (id = ? OR label = ? COLLATE NOCASE)
        """,
        (course_code, cleaned, cleaned),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Concept not found in this course.",
        )
    return str(row["id"])


def _balanced_sample(
    candidates: list[sqlite3.Row],
    count: int,
    rng: random.Random,
) -> list[sqlite3.Row]:
    """Sample distinct questions balanced across question_type and difficulty."""
    if len(candidates) <= count:
        chosen = list(candidates)
        rng.shuffle(chosen)
        return chosen

    by_type_diff: dict[str, dict[str, list[sqlite3.Row]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in candidates:
        by_type_diff[str(row["question_type"])][str(row["difficulty"])].append(row)

    type_keys = list(by_type_diff.keys())
    rng.shuffle(type_keys)

    type_queues: dict[str, list[sqlite3.Row]] = {}
    for q_type in type_keys:
        diff_map = by_type_diff[q_type]
        diff_keys = list(diff_map.keys())
        rng.shuffle(diff_keys)
        for d_key in diff_keys:
            rng.shuffle(diff_map[d_key])

        interleaved: list[sqlite3.Row] = []
        while any(diff_map[d_key] for d_key in diff_keys):
            for d_key in diff_keys:
                if diff_map[d_key]:
                    interleaved.append(diff_map[d_key].pop())
        type_queues[q_type] = interleaved

    chosen: list[sqlite3.Row] = []
    while len(chosen) < count and any(type_queues[q_type] for q_type in type_keys):
        for q_type in type_keys:
            if len(chosen) >= count:
                break
            if type_queues[q_type]:
                chosen.append(type_queues[q_type].pop(0))

    rng.shuffle(chosen)
    return chosen


def _format_pool_item(row: sqlite3.Row) -> PoolQuestionItem:
    """Serialize a question row for delivery without exposing answer keys or rubrics."""
    q_type = str(row["question_type"])
    choices: list[PoolQuestionChoice] | None = None
    if q_type == "mcq":
        raw_choices = json.loads(row["options_json"])
        choices = [
            PoolQuestionChoice(id=str(opt["id"]), text=str(opt["text"]))
            for opt in raw_choices
        ]
    return PoolQuestionItem(
        item_id=int(row["id"]),
        question_type=q_type,  # type: ignore[arg-type]
        concept_id=str(row["concept_id"]),
        concept=str(row["concept_label"]),
        difficulty=str(row["difficulty"]),  # type: ignore[arg-type]
        title=str(row["stem"]),
        choices=choices,
        time_limit_s=TIME_LIMITS_S[q_type],
        citation=f"{row['filename']} p. {row['cited_page']}",
    )


class PoolGenerateRequest(BaseModel):
    course: str = Field(min_length=1, max_length=32)
    concept: str = Field(min_length=1, max_length=120)


@router.post("/generate")
def generate_daily_pool(
    payload: PoolGenerateRequest,
    _auth=Depends(require_instructor),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Generate and publish one verified pool per concept and Vietnam study day."""
    concept_id = _resolve_concept_id(conn, payload.course, payload.concept)
    if concept_id == "ALL_COURSE":
        raise HTTPException(status_code=422, detail="Select a specific concept to generate its pool.")
    now = clock()
    pool_date = now.astimezone(VIETNAM_TZ).date().isoformat()
    key = f"{payload.course}:{concept_id}:{pool_date}"

    def existing_pool():
        return conn.execute(
            """
            SELECT p.pool_key, p.status, COUNT(pq.question_id) AS question_count
            FROM daily_question_pools p LEFT JOIN pool_questions pq ON pq.pool_id = p.id
            WHERE p.course_code = ? AND p.concept_id = ? AND p.pool_date = ?
            GROUP BY p.id
            """,
            (payload.course, concept_id, pool_date),
        ).fetchone()

    pool = existing_pool()
    if pool:
        if pool["status"] != "READY":
            raise HTTPException(status_code=409, detail="A pool already exists but is not ready.")
        return {"pool_id": pool["pool_key"], "pool_date": pool_date,
                "question_count": pool["question_count"], "reused": True}

    label = conn.execute("SELECT label FROM concepts WHERE id = ?", (concept_id,)).fetchone()["label"]
    slides = retrieve_slides(conn, payload.course, f"{label} {concept_id.replace('_', ' ')}")
    if not slides:
        raise HTTPException(status_code=409, detail="Upload shared slides for this concept first.")
    try:
        generated = quiz_maker.generate_question_pool(
            slides=slides, concept=label, db_records=reload_slides(conn, payload.course, slides),
        )
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail="Gemini is unavailable. Try again later.") from exc

    conn.execute("BEGIN IMMEDIATE")
    with conn:
        pool = existing_pool()
        if pool:
            if pool["status"] != "READY":
                raise HTTPException(status_code=409, detail="A pool already exists but is not ready.")
            return {"pool_id": pool["pool_key"], "pool_date": pool_date,
                    "question_count": pool["question_count"], "reused": True}

        current_slides = reload_slides(conn, payload.course, slides)
        valid_items = []
        stems = set()
        for raw in generated["items"]:
            try:
                item = quiz_maker.validate_quiz_payload(raw, slides, current_slides)
            except ValueError:
                continue
            stem = item["question"].casefold()
            if stem not in stems:
                valid_items.append(item)
                stems.add(stem)
            if len(valid_items) == quiz_maker.DEFAULT_POOL_TARGET_SIZE:
                break
        if len(valid_items) < quiz_maker.DEFAULT_POOL_MIN_ACCEPTABLE:
            raise HTTPException(status_code=502, detail="Fewer than 40 verified questions. Retry generation.")

        pool_id = conn.execute(
            """INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (key, payload.course, concept_id, pool_date, format_iso(now)),
        ).lastrowid
        source_by_id = {slide["slide_id"]: slide for slide in slides}
        for item in valid_items:
            source = source_by_id[item["slide_id"]]
            choices = [{"id": letter, "text": text} for letter, text in (item["options"] or {}).items()]
            question_id = conn.execute(
                """
                INSERT INTO questions (course_code, concept_id, chunk_id, stem, options_json, correct_answer,
                                       explanation, cited_sha256, cited_page, question_type, difficulty,
                                       accepted_answers_json, rubric_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (payload.course, concept_id, int(source["slide_id"]), item["question"], json.dumps(choices),
                 item["correct_answer"], item["explanation"], source["file_hash"], item["page"],
                 item["question_type"], item["difficulty"], json.dumps(item["accepted_answers"]),
                 json.dumps(item["rubric"])),
            ).lastrowid
            conn.execute("INSERT INTO pool_questions (pool_id, question_id) VALUES (?, ?)", (pool_id, question_id))

    return {"pool_id": key, "pool_date": pool_date, "question_count": len(valid_items), "reused": False}


@router.post("/draw", response_model=PoolDrawResponse)
def draw_from_pool(
    payload: PoolDrawRequest,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> PoolDrawResponse:
    """Draw up to `count` unseen verified questions for the authenticated user without repeats."""
    now = clock()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        if payload.pool_id is not None:
            pool_key = payload.pool_id.strip()
            if pool_key.isdigit():
                pool = conn.execute(
                    """
                    SELECT *
                    FROM daily_question_pools
                    WHERE (pool_key = ? OR id = ?) AND status = 'READY'
                    """,
                    (pool_key, int(pool_key)),
                ).fetchone()
            else:
                pool = conn.execute(
                    """
                    SELECT *
                    FROM daily_question_pools
                    WHERE pool_key = ? AND status = 'READY'
                    """,
                    (pool_key,),
                ).fetchone()
        else:
            course_row = conn.execute(
                "SELECT code FROM courses WHERE code = ?",
                (payload.course,),
            ).fetchone()
            if course_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Course not found.",
                )
            concept_id = _resolve_concept_id(conn, payload.course, payload.concept)
            effective_date = payload.pool_date or now.astimezone(VIETNAM_TZ).date().isoformat()
            pool = conn.execute(
                """
                SELECT *
                FROM daily_question_pools
                WHERE course_code = ? AND concept_id = ? AND pool_date = ? AND status = 'READY'
                """,
                (payload.course, concept_id, effective_date),
            ).fetchone()

        if pool is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Daily question pool not found.",
            )

        
        unseen = conn.execute(
            """
            SELECT q.id, q.question_type, q.concept_id, c.label AS concept_label,
                   q.difficulty, q.stem, q.options_json, q.cited_page, d.filename
            FROM pool_questions pq
            JOIN questions q ON q.id = pq.question_id
            JOIN concepts c ON c.id = q.concept_id
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            JOIN documents d ON d.id = sc.document_id
            WHERE pq.pool_id = ?
              AND q.course_code = ?
              AND q.citation_ok = 1
              AND d.course_code = q.course_code
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
              AND d.sha256 = q.cited_sha256
              AND sc.page_number = q.cited_page
              AND (? = 'ALL_COURSE' OR q.concept_id = ?)
              AND NOT EXISTS (
                  SELECT 1
                  FROM pool_draw_items pdi
                  WHERE pdi.pool_id = pq.pool_id
                    AND pdi.student_id = ?
                    AND pdi.question_id = pq.question_id
              )
            ORDER BY q.id
            """,
            (
                int(pool["id"]),
                pool["course_code"],
                pool["concept_id"],
                pool["concept_id"],
                user.id,
            ),
        ).fetchall()

        if not unseen:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="All verified questions in this pool have already been drawn.",
            )

        chosen = _balanced_sample(
            unseen, min(payload.count, len(unseen)), random.SystemRandom()
        )
        drawn_ids = [int(row["id"]) for row in chosen]
        drawn_at = format_iso(now)

        cursor = conn.execute(
            """
            INSERT INTO pool_draws (pool_id, student_id, question_ids_json, drawn_at)
            VALUES (?, ?, ?, ?)
            """,
            (int(pool["id"]), user.id, json.dumps(drawn_ids), drawn_at),
        )
        draw_id = int(cursor.lastrowid)

        conn.executemany(
            """
            INSERT INTO pool_draw_items (draw_id, pool_id, student_id, question_id, position)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (draw_id, int(pool["id"]), user.id, qid, idx)
                for idx, qid in enumerate(drawn_ids, start=1)
            ],
        )
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        raise

    return PoolDrawResponse(
        pool_id=str(pool["pool_key"]),
        draw_id=draw_id,
        course_code=str(pool["course_code"]),
        concept_id=str(pool["concept_id"]),
        pool_date=str(pool["pool_date"]),
        draw=drawn_ids,
        items=[_format_pool_item(row) for row in chosen],
        remaining_unseen=len(unseen) - len(chosen),
    )


@router.get("", response_model=list[PoolSummaryItem])
def list_pools(
    course: str | None = None,
    concept: str | None = None,
    pool_date: str | None = None,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[PoolSummaryItem]:
    """List ready daily question pools with per-user seen and remaining counts."""
    filters = ["p.status = 'READY'"]
    params: list[object] = []

    if course:
        filters.append("p.course_code = ?")
        params.append(course)
    if concept:
        clean_concept = concept.strip()
        if clean_concept.upper() == "ALL_COURSE":
            filters.append("p.concept_id = 'ALL_COURSE'")
        elif course:
            filters.append("p.concept_id = ?")
            params.append(_resolve_concept_id(conn, course, clean_concept))
        else:
            filters.append("p.concept_id = ?")
            params.append(clean_concept)
    if pool_date:
        filters.append("p.pool_date = ?")
        params.append(pool_date)

    where_sql = " AND ".join(filters)
    
    rows = conn.execute(
        f"""
        SELECT
            p.pool_key,
            p.course_code,
            p.concept_id,
            p.pool_date,
            p.target_size,
            p.status,
            COUNT(verified.question_id) AS total_questions,
            COUNT(pdi.question_id) AS seen_verified_count,
            (
                SELECT COUNT(*)
                FROM pool_draw_items s_pdi
                WHERE s_pdi.pool_id = p.id AND s_pdi.student_id = ?
            ) AS seen_count
        FROM daily_question_pools p
        LEFT JOIN (
            SELECT pq.pool_id, pq.question_id
            FROM pool_questions pq
            JOIN daily_question_pools dp ON dp.id = pq.pool_id
            JOIN questions q ON q.id = pq.question_id
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            JOIN documents d ON d.id = sc.document_id
            WHERE q.course_code = dp.course_code
              AND q.citation_ok = 1
              AND d.course_code = q.course_code
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
              AND d.sha256 = q.cited_sha256
              AND sc.page_number = q.cited_page
              AND (dp.concept_id = 'ALL_COURSE' OR q.concept_id = dp.concept_id)
        ) verified ON verified.pool_id = p.id
        LEFT JOIN pool_draw_items pdi
            ON pdi.pool_id = p.id
           AND pdi.student_id = ?
           AND pdi.question_id = verified.question_id
        WHERE {where_sql}
        GROUP BY p.id
        ORDER BY p.pool_date DESC, p.course_code, p.concept_id
        """,
        [user.id, user.id, *params],
    ).fetchall()

    return [
        PoolSummaryItem(
            pool_id=str(row["pool_key"]),
            course_code=str(row["course_code"]),
            concept_id=str(row["concept_id"]),
            pool_date=str(row["pool_date"]),
            target_size=int(row["target_size"]),
            status=str(row["status"]),
            total_questions=int(row["total_questions"]),
            seen_count=int(row["seen_count"]),
            remaining_unseen=max(
                0, int(row["total_questions"]) - int(row["seen_verified_count"])
            ),
        )
        for row in rows
    ]


@router.get("/draws", response_model=list[PoolDrawHistoryItem])
def list_my_draws(
    pool_id: str | None = None,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> list[PoolDrawHistoryItem]:
    """List past pool draws belonging to the authenticated user."""
    query = """
        SELECT pd.id AS draw_id, p.pool_key, p.course_code, p.concept_id,
               p.pool_date, pd.question_ids_json, pd.drawn_at
        FROM pool_draws pd
        JOIN daily_question_pools p ON p.id = pd.pool_id
        WHERE pd.student_id = ?
    """
    params: list[object] = [user.id]
    if pool_id:
        query += " AND p.pool_key = ?"
        params.append(pool_id.strip())
    query += " ORDER BY pd.drawn_at DESC, pd.id DESC"

    rows = conn.execute(query, params).fetchall()
    return [
        PoolDrawHistoryItem(
            draw_id=int(row["draw_id"]),
            pool_id=str(row["pool_key"]),
            course_code=str(row["course_code"]),
            concept_id=str(row["concept_id"]),
            pool_date=str(row["pool_date"]),
            draw=json.loads(row["question_ids_json"]),
            drawn_at=str(row["drawn_at"]),
        )
        for row in rows
    ]
