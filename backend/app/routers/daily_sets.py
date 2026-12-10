"""Daily 10-question practice sets, server-side per-question timers, and integrity logging."""

from __future__ import annotations

import json
import math
import random
import sqlite3
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ai_agent import propose_essay_grade
from ai_agent.utils.llm_client import LLMUnavailable
from app import engine
from app.dependencies import get_clock, get_current_user, get_db, require_instructor
from app.routers.pools import TIME_LIMITS_S, _balanced_sample, _resolve_concept_id
from app.schemas import UserPublic
from app.security import VIETNAM_TZ, format_iso, parse_iso
from app.study_ai import get_slide

router = APIRouter(tags=["daily-sets"])

GRACE_PERIOD_S = 2.0
DAILY_SET_SIZE = 10


class DailySetStartRequest(BaseModel):
    course: str = Field(default="CSC10007", min_length=1, max_length=32)
    concept: str = Field(default="ALL_COURSE", min_length=1, max_length=120)


class DailySetSubmitItemRequest(BaseModel):
    answer: str = Field(..., max_length=4000)
    confidence: str = Field(default="LOW", max_length=16)
    timed_out: bool = False


class IntegrityEventRequest(BaseModel):
    item_position: int | None = Field(default=None, ge=1, le=10)
    event_type: str = Field(..., pattern=r"^(tab_blur|visibility_hidden|paste_blocked|copy_blocked)$")


def _end_of_day_iso(now: datetime) -> str:
    local_dt = now.astimezone(VIETNAM_TZ)
    eod = local_dt.replace(hour=23, minute=59, second=59, microsecond=0)
    return format_iso(eod)


def _sync_set_expiry(conn: sqlite3.Connection, set_row: sqlite3.Row, now: datetime) -> sqlite3.Row:
    """Expire open sets past 23:59 Asia/Ho_Chi_Minh without modifying student mastery."""
    if set_row["status"] == "open" and now > parse_iso(set_row["closes_at"]).replace(microsecond=999999):
        now_iso = format_iso(now)
        with conn:
            conn.execute(
                """
                UPDATE daily_set_items
                SET status = 'timed_out', submitted_at = COALESCE(submitted_at, ?)
                WHERE set_id = ? AND status = 'pending'
                """,
                (now_iso, int(set_row["id"])),
            )
            conn.execute(
                "UPDATE daily_sets SET status = 'expired' WHERE id = ?",
                (int(set_row["id"]),),
            )
        refreshed = conn.execute("SELECT * FROM daily_sets WHERE id = ?", (int(set_row["id"]),)).fetchone()
        return refreshed or set_row
    return set_row


def _serialize_active_item(
    conn: sqlite3.Connection, item_row: sqlite3.Row, now: datetime
) -> dict:
    q = conn.execute(
        """
        SELECT q.id, q.question_type, q.concept_id, c.label AS concept_label,
               q.difficulty, q.stem, q.options_json, q.cited_page, d.filename
        FROM questions q
        JOIN concepts c ON c.id = q.concept_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        JOIN documents d ON d.id = sc.document_id
        WHERE q.id = ?
        """,
        (int(item_row["question_id"]),),
    ).fetchone()
    started_at = parse_iso(item_row["started_at"]) if item_row["started_at"] else now
    elapsed = max(0.0, (now - started_at).total_seconds())
    remaining_s = max(0, math.ceil(int(item_row["time_limit_s"]) - elapsed))
    choices = json.loads(q["options_json"]) if q["question_type"] == "mcq" else None
    return {
        "position": int(item_row["position"]),
        "total_items": DAILY_SET_SIZE,
        "item_id": int(q["id"]),
        "question_type": q["question_type"],
        "concept_id": q["concept_id"],
        "concept": q["concept_label"],
        "difficulty": q["difficulty"],
        "title": q["stem"],
        "choices": choices,
        "citation": f"{q['filename']} p. {q['cited_page']}",
        "time_limit_s": int(item_row["time_limit_s"]),
        "remaining_s": remaining_s,
    }


def _build_set_payload(conn: sqlite3.Connection, set_row: sqlite3.Row, now: datetime) -> dict:
    set_id = int(set_row["id"])
    items = conn.execute(
        "SELECT * FROM daily_set_items WHERE set_id = ? ORDER BY position",
        (set_id,),
    ).fetchall()
    ev_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM integrity_events WHERE set_id = ?",
        (set_id,),
    ).fetchone()
    event_count = int(ev_row["cnt"]) if ev_row else 0

    next_item = next((it for it in items if it["status"] == "pending"), None)
    if next_item is not None and set_row["status"] == "open" and next_item["started_at"] is None:
        now_iso = format_iso(now)
        with conn:
            conn.execute(
                "UPDATE daily_set_items SET started_at = ? WHERE id = ?",
                (now_iso, int(next_item["id"])),
            )
        next_item = conn.execute(
            "SELECT * FROM daily_set_items WHERE id = ?",
            (int(next_item["id"]),),
        ).fetchone()

    review_count = sum(1 for it in items if it["needs_instructor_review"])
    answered_count = sum(1 for it in items if it["status"] == "answered")
    timed_out_count = sum(1 for it in items if it["status"] == "timed_out")
    correct_count = sum(1 for it in items if it["is_correct"] == 1)

    return {
        "set_id": set_id,
        "course_code": set_row["course_code"],
        "concept_id": set_row["concept_id"],
        "set_date": set_row["set_date"],
        "closes_at": set_row["closes_at"],
        "status": set_row["status"],
        "resolved_count": int(set_row["resolved_count"]),
        "total_items": DAILY_SET_SIZE,
        "answered_count": answered_count,
        "review_count": review_count,
        "timed_out_count": timed_out_count,
        "correct_count": correct_count,
        "integrity_events": event_count,
        "flagged": event_count >= 3,
        "current_item": (
            _serialize_active_item(conn, next_item, now)
            if (next_item is not None and set_row["status"] == "open")
            else None
        ),
    }


@router.post("/daily-sets/start")
def start_or_resume_daily_set(
    payload: DailySetStartRequest,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Resume an open daily set for today or create a new 10-question set closing at 23:59 Asia/Ho_Chi_Minh."""
    now = clock()
    today_str = now.astimezone(VIETNAM_TZ).date().isoformat()
    concept_id = _resolve_concept_id(conn, payload.course, payload.concept)

    existing = conn.execute(
        """
        SELECT * FROM daily_sets
        WHERE student_id = ? AND course_code = ? AND concept_id = ? AND set_date = ?
        ORDER BY id DESC LIMIT 1
        """,
        (user.id, payload.course, concept_id, today_str),
    ).fetchone()
    if existing is not None:
        existing = _sync_set_expiry(conn, existing, now)
        res = _build_set_payload(conn, existing, now)
        res["resumed"] = True
        return res

    closes_at = _end_of_day_iso(now)

    pool_id = conn.execute(
        """SELECT id FROM daily_question_pools
           WHERE course_code = ? AND concept_id = ? AND pool_date = ? AND status = 'READY'""",
        (payload.course, concept_id, today_str),
    ).fetchone()
    pool_id = pool_id["id"] if pool_id else None
    candidates = conn.execute(
        """
        SELECT q.id, q.question_type, q.difficulty, EXISTS (
            SELECT 1 FROM pool_questions pq JOIN daily_question_pools p ON p.id = pq.pool_id
            WHERE pq.question_id = q.id AND p.course_code = q.course_code
              AND p.pool_date = ? AND p.status = 'READY'
        ) AS from_today_pool
        FROM questions q
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        JOIN documents d ON d.id = sc.document_id
        WHERE q.course_code = ?
          AND q.citation_ok = 1
          AND d.course_code = q.course_code
          AND d.scope = 'course_shared'
          AND d.owner_id IS NULL
          AND d.sha256 = q.cited_sha256
          AND sc.page_number = q.cited_page
          AND (? = 'ALL_COURSE' OR q.concept_id = ?)
          AND (? IS NULL OR EXISTS (
              SELECT 1 FROM pool_questions WHERE pool_id = ? AND question_id = q.id
          ))
        ORDER BY q.id
        """,
        (today_str, payload.course, concept_id, concept_id, pool_id, pool_id),
    ).fetchall()

    todays_questions = [row for row in candidates if row["from_today_pool"]]
    if len(todays_questions) >= DAILY_SET_SIZE:
        candidates = todays_questions

    if len(candidates) < DAILY_SET_SIZE:
        raise HTTPException(
            status_code=409,
            detail=f"At least {DAILY_SET_SIZE} verified shared questions are required to start a daily set.",
        )

    chosen = _balanced_sample(candidates, DAILY_SET_SIZE, random.SystemRandom())
    now_iso = format_iso(now)

    conn.execute("BEGIN IMMEDIATE")
    with conn:
        existing = conn.execute(
            """SELECT * FROM daily_sets
               WHERE student_id = ? AND course_code = ? AND concept_id = ? AND set_date = ?
               ORDER BY id DESC LIMIT 1""",
            (user.id, payload.course, concept_id, today_str),
        ).fetchone()
        if existing is not None:
            res = _build_set_payload(conn, existing, now)
            res["resumed"] = True
            return res

        cur = conn.execute(
            """
            INSERT INTO daily_sets (student_id, course_code, concept_id, pool_id, set_date, closes_at, status, resolved_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'open', 0, ?)
            """,
            (user.id, payload.course, concept_id, pool_id, today_str, closes_at, now_iso),
        )
        set_id = int(cur.lastrowid)
        for pos, q_row in enumerate(chosen, start=1):
            q_type = str(q_row["question_type"])
            limit_s = TIME_LIMITS_S.get(q_type, 60)
            conn.execute(
                """
                INSERT INTO daily_set_items (set_id, position, question_id, time_limit_s, started_at, status)
                VALUES (?, ?, ?, ?, ?, 'pending')
                """,
                (set_id, pos, int(q_row["id"]), limit_s, now_iso if pos == 1 else None),
            )

    created = conn.execute("SELECT * FROM daily_sets WHERE id = ?", (set_id,)).fetchone()
    res = _build_set_payload(conn, created, now)
    res["resumed"] = False
    return res


@router.get("/daily-sets/{set_id}")
def get_daily_set(
    set_id: int,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    now = clock()
    set_row = conn.execute(
        "SELECT * FROM daily_sets WHERE id = ? AND student_id = ?",
        (set_id, user.id),
    ).fetchone()
    if set_row is None:
        raise HTTPException(status_code=404, detail="Daily set not found.")
    set_row = _sync_set_expiry(conn, set_row, now)
    return _build_set_payload(conn, set_row, now)


@router.post("/daily-sets/{set_id}/items/{position}/submit")
def submit_daily_set_item(
    set_id: int,
    position: int,
    payload: DailySetSubmitItemRequest,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Submit a daily-set question with server-side timer + 2-second grace enforcement."""
    now = clock()
    now_iso = format_iso(now)
    set_row = conn.execute(
        "SELECT * FROM daily_sets WHERE id = ? AND student_id = ?",
        (set_id, user.id),
    ).fetchone()
    if set_row is None:
        raise HTTPException(status_code=404, detail="Daily set not found.")

    set_row = _sync_set_expiry(conn, set_row, now)
    if set_row["status"] != "open":
        raise HTTPException(status_code=409, detail=f"Daily set is {set_row['status']}.")

    item = conn.execute(
        "SELECT * FROM daily_set_items WHERE set_id = ? AND position = ?",
        (set_id, position),
    ).fetchone()
    if item is None:
        raise HTTPException(status_code=404, detail="Daily set item not found.")
    if item["status"] != "pending":
        raise HTTPException(status_code=409, detail="This item has already been resolved.")
    if item["started_at"] is None:
        raise HTTPException(status_code=409, detail="Answer the current item first.")

    q = conn.execute("SELECT * FROM questions WHERE id = ?", (int(item["question_id"]),)).fetchone()
    m_row = conn.execute(
        "SELECT p_learn FROM student_mastery WHERE student_id = ? AND concept_id = ?",
        (user.id, q["concept_id"]),
    ).fetchone()
    prior = float(m_row["p_learn"]) if m_row else 0.30

    started_at = parse_iso(item["started_at"]) if item["started_at"] else now
    elapsed_s = (now - started_at).total_seconds()
    limit_s = int(item["time_limit_s"])
    if payload.timed_out and elapsed_s < limit_s:
        raise HTTPException(status_code=409, detail="This item's timer is still running.")
    timed_out = payload.timed_out or elapsed_s > limit_s + GRACE_PERIOD_S

    conf_upper = "HIGH" if payload.confidence.strip().upper() == "HIGH" else "LOW"

    if timed_out:
        posterior = engine.apply_attempt_to_mastery(prior, False, timed_out=True)
        with conn:
            updated = conn.execute(
                """
                UPDATE daily_set_items
                SET status = 'timed_out', submitted_at = ?, answer_text = ?, confidence = ?, is_correct = NULL, score = 0.0
                WHERE id = ? AND status = 'pending'
                  AND EXISTS (SELECT 1 FROM daily_sets WHERE id = ? AND status = 'open')
                """,
                (now_iso, payload.answer, conf_upper, int(item["id"]), set_id),
            )
            if updated.rowcount != 1:
                raise HTTPException(status_code=409, detail="This item has already been resolved.")
            new_resolved = int(set_row["resolved_count"]) + 1
            new_status = "complete" if new_resolved >= DAILY_SET_SIZE else "open"
            conn.execute(
                "UPDATE daily_sets SET resolved_count = ?, status = ? WHERE id = ?",
                (new_resolved, new_status, set_id),
            )
            if new_status == "open":
                conn.execute(
                    "UPDATE daily_set_items SET started_at = ? WHERE set_id = ? AND position = ?",
                    (now_iso, set_id, position + 1),
                )
        updated_set = conn.execute("SELECT * FROM daily_sets WHERE id = ?", (set_id,)).fetchone()
        return {
            "timed_out": True,
            "correct": False,
            "correct_choice": q["correct_answer"],
            "explanation": q["explanation"] or "Time expired — item recorded as timed out; mastery unchanged.",
            "updated_mastery": {"prior": prior, "posterior": posterior},
            "set": _build_set_payload(conn, updated_set, now),
        }

    q_type = str(q["question_type"])
    feedback = q["explanation"] or ""
    needs_review = False
    if q_type == "mcq":
        correct = engine.grade_mcq(payload.answer, q["correct_answer"]) == 1.0
        score = 1.0 if correct else 0.0
    elif q_type == "fill_blank":
        accepted = json.loads(q["accepted_answers_json"] or "[]") or [q["correct_answer"]]
        correct = engine.grade_fill_blank(payload.answer, accepted) == 1.0
        score = 1.0 if correct else 0.0
    else:
        source = get_slide(conn, q["course_code"], q["chunk_id"])
        if source is None or (source["file_hash"], source["page"]) != (q["cited_sha256"], q["cited_page"]):
            raise HTTPException(status_code=409, detail="The essay's source is no longer verifiable.")
        try:
            proposal = propose_essay_grade(
                question=q["stem"], student_answer=payload.answer,
                rubric=json.loads(q["rubric_json"] or "null"), slides=[source],
                db_records=[source], model_answer=q["correct_answer"],
            )
        except LLMUnavailable:
            proposal = None
        except ValueError as exc:
            raise HTTPException(status_code=409, detail="This essay has an invalid grading rubric.") from exc
        fresh = get_slide(conn, q["course_code"], q["chunk_id"])
        needs_review = bool(not proposal or proposal["needs_instructor_review"]
                            or not proposal["citation_verified"] or fresh != source)
        if needs_review:
            feedback = "Essay submitted for instructor review. Mastery is unchanged."
            score, correct = None, None
        else:
            score, obs = engine.essay_to_observation(proposal["score"])
            correct = obs == 1
            feedback = proposal["comment"]

    posterior = prior if needs_review else engine.apply_attempt_to_mastery(prior, correct, timed_out=False)
    next_started_at = format_iso(clock())
    selected_choice = payload.answer.strip().upper()
    if q_type != "mcq" or selected_choice not in {"A", "B", "C", "D"}:
        selected_choice = None

    with conn:
        updated = conn.execute(
            """
            UPDATE daily_set_items
            SET status = 'answered', submitted_at = ?, answer_text = ?, confidence = ?, is_correct = ?, score = ?,
                grading_comment = ?, needs_instructor_review = ?
            WHERE id = ? AND status = 'pending'
              AND EXISTS (SELECT 1 FROM daily_sets WHERE id = ? AND status = 'open')
            """,
            (now_iso, payload.answer, conf_upper, None if needs_review else int(correct), score,
             feedback if q_type == "short_essay" else None, int(needs_review), int(item["id"]), set_id),
        )
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="This item has already been resolved.")
        if not needs_review:
            cur = conn.execute(
                """
                INSERT INTO answer_logs (student_id, question_id, concept_id, observed_xt, confidence, answered_at, selected_choice)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user.id, int(q["id"]), q["concept_id"], 1 if correct else 0, conf_upper, now_iso, selected_choice),
            )
            log_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO student_mastery (student_id, concept_id, p_learn, consecutive_wrong, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(student_id, concept_id) DO UPDATE SET
                    p_learn = excluded.p_learn,
                    consecutive_wrong = CASE WHEN ? = 1 THEN 0 ELSE student_mastery.consecutive_wrong + 1 END,
                    updated_at = excluded.updated_at
                """,
                (user.id, q["concept_id"], posterior, 0 if correct else 1, now_iso, 1 if correct else 0),
            )
            conn.execute(
                "INSERT INTO mastery_history (log_id, student_id, concept_id, pl_before, pl_after) VALUES (?, ?, ?, ?, ?)",
                (log_id, user.id, q["concept_id"], prior, posterior),
            )
        new_resolved = int(set_row["resolved_count"]) + 1
        new_status = "complete" if new_resolved >= DAILY_SET_SIZE else "open"
        conn.execute(
            "UPDATE daily_sets SET resolved_count = ?, status = ? WHERE id = ?",
            (new_resolved, new_status, set_id),
        )
        if new_status == "open":
            conn.execute(
                "UPDATE daily_set_items SET started_at = ? WHERE set_id = ? AND position = ?",
                (next_started_at, set_id, position + 1),
            )

    updated_set = conn.execute("SELECT * FROM daily_sets WHERE id = ?", (set_id,)).fetchone()
    return {
        "timed_out": False,
        "correct": correct,
        "correct_choice": q["correct_answer"],
        "explanation": feedback,
        "score": score,
        "needs_instructor_review": needs_review,
        "updated_mastery": {"prior": prior, "posterior": posterior},
        "set": _build_set_payload(conn, updated_set, parse_iso(next_started_at)),
    }


@router.post("/daily-sets/{set_id}/integrity")
def record_integrity_event(
    set_id: int,
    payload: IntegrityEventRequest,
    user: UserPublic = Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Record a client integrity event and flag the daily set at >= 3 events."""
    set_row = conn.execute(
        "SELECT id FROM daily_sets WHERE id = ? AND student_id = ?",
        (set_id, user.id),
    ).fetchone()
    if set_row is None:
        raise HTTPException(status_code=404, detail="Daily set not found.")

    item_id = None
    if payload.item_position is not None:
        it = conn.execute(
            "SELECT id FROM daily_set_items WHERE set_id = ? AND position = ?",
            (set_id, payload.item_position),
        ).fetchone()
        item_id = int(it["id"]) if it else None

    now_iso = format_iso(clock())
    with conn:
        conn.execute(
            """
            INSERT INTO integrity_events (student_id, set_id, item_id, event_type, occurred_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user.id, set_id, item_id, payload.event_type, now_iso),
        )
    cnt = int(
        conn.execute("SELECT COUNT(*) AS cnt FROM integrity_events WHERE set_id = ?", (set_id,)).fetchone()["cnt"]
    )
    return {"set_id": set_id, "event_count": cnt, "flagged": cnt >= 3}


@router.get("/integrity/flagged")
def list_flagged_integrity_sets(
    course: str | None = None,
    _instructor=Depends(require_instructor),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Return all daily sets with >= 3 integrity events for instructor audit."""
    query = """
        SELECT
            ds.id AS set_id,
            ds.course_code,
            ds.concept_id,
            ds.set_date,
            ds.status,
            a.id AS student_id,
            a.name AS student_name,
            a.email AS student_email,
            COUNT(ie.id) AS event_count,
            GROUP_CONCAT(ie.event_type, ', ') AS events_summary,
            MAX(ie.occurred_at) AS last_event_at
        FROM integrity_events ie
        JOIN daily_sets ds ON ds.id = ie.set_id
        JOIN accounts a ON a.id = ie.student_id
    """
    params: list[object] = []
    if course:
        query += " WHERE ds.course_code = ?"
        params.append(course)
    query += """
        GROUP BY ds.id, a.id
        HAVING COUNT(ie.id) >= 3
        ORDER BY last_event_at DESC, ds.id DESC
    """
    rows = conn.execute(query, params).fetchall()
    return {
        "flagged_sets": [
            {
                "set_id": int(r["set_id"]),
                "course_code": r["course_code"],
                "concept_id": r["concept_id"],
                "set_date": r["set_date"],
                "status": r["status"],
                "student_id": int(r["student_id"]),
                "student_name": r["student_name"],
                "student_email": r["student_email"],
                "event_count": int(r["event_count"]),
                "events_summary": r["events_summary"],
                "last_event_at": r["last_event_at"],
            }
            for r in rows
        ]
    }