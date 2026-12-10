"""Protected student math data endpoints (ownership-checked)."""

from __future__ import annotations

import sqlite3

from app import engine
from app.security import parse_iso, utc_now
from datetime import datetime
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, status

from app.dependencies import (
    AuthenticatedSession,
    get_clock,
    get_current_session,
    get_db,
    require_student_access,
)
from app.schemas import (
    ClassTestScoreRecord,
    ConceptMasteryItem,
    MatchRecord,
    StudentEloResponse,
    StudentMasteryResponse,
    StudentMatchesResponse,
    StudentTestScoresResponse,
)

router = APIRouter(
    prefix="/students",
    tags=["students"],
    dependencies=[Depends(get_current_session)],
)


def _ensure_student_exists(conn: sqlite3.Connection, student_id: int) -> None:
    row = conn.execute(
        "SELECT id FROM accounts WHERE id = ? AND role = 'student'",
        (student_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="student not found",
        )


@router.get("/{student_id}/mastery", response_model=StudentMasteryResponse)
def get_student_mastery(
    student_id: int,
    _auth: AuthenticatedSession = Depends(require_student_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> StudentMasteryResponse:
    """Return concept BKT mastery probabilities, labels, and complete-day counts."""
    _ensure_student_exists(conn, student_id)
    params = conn.execute(
        "SELECT tau_mastery, tau_gap FROM model_parameters WHERE id = 1"
    ).fetchone()
    tau_mastery = float(params["tau_mastery"]) if params and params["tau_mastery"] is not None else 0.85
    tau_gap = float(params["tau_gap"]) if params and params["tau_gap"] is not None else 0.50

    rows = conn.execute(
        """
        SELECT sm.concept_id, c.course_code, c.label, sm.p_learn, sm.updated_at
        FROM student_mastery sm
        JOIN concepts c ON c.id = sm.concept_id
        WHERE sm.student_id = ?
        ORDER BY c.course_code, sm.concept_id
        """,
        (student_id,),
    ).fetchall()

    items: list[ConceptMasteryItem] = []
    for row in rows:
        day_rows = conn.execute(
            """
            SELECT set_date AS day, MAX(resolved_count) AS resolved
            FROM daily_sets
            WHERE student_id = ?
              AND course_code = ?
              AND (concept_id = ? OR concept_id = 'ALL_COURSE')
              AND resolved_count >= 10
            GROUP BY set_date
            """,
            (student_id, row["course_code"], row["concept_id"]),
        ).fetchall()
        complete_days = engine.count_complete_days([dict(d) for d in day_rows], set_size=10)
        gate = engine.mastery_status(
            float(row["p_learn"]),
            complete_days,
            tau_mastery=tau_mastery,
            tau_gap=tau_gap,
        )
        items.append(
            ConceptMasteryItem(
                concept_id=row["concept_id"],
                course_code=row["course_code"],
                label=row["label"],
                p_learn=float(row["p_learn"]),
                mastery_label=gate["status"],
                complete_days=gate["days_completed"],
                days_required=gate["days_required"],
                updated_at=row["updated_at"],
            )
        )

    return StudentMasteryResponse(
        student_id=student_id,
        mastery=items,
    )


@router.get("/{student_id}/elo", response_model=StudentEloResponse)
def get_student_elo(
    student_id: int,
    _auth: AuthenticatedSession = Depends(require_student_access),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> StudentEloResponse:
    """Return decayed Elo rating for the authorized student."""
    _ensure_student_exists(conn, student_id)
    row = conn.execute(
        "SELECT elo, updated_at FROM student_elo WHERE student_id = ?",
        (student_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="student Elo record not found",
        )

    params = conn.execute(
        "SELECT half_life_days FROM model_parameters WHERE id = 1"
    ).fetchone()
    half_life = (
        float(params["half_life_days"])
        if params and params["half_life_days"] is not None
        else 30.0
    )
    now = clock()
    idle_days = max(0.0, (now - parse_iso(row["updated_at"])).total_seconds() / 86400.0)
    decayed_elo = engine.decay_elo(
        float(row["elo"]),
        idle_days,
        half_life_days=half_life,
    )

    return StudentEloResponse(
        student_id=student_id,
        elo=decayed_elo,
        updated_at=row["updated_at"],
    )


@router.get("/{student_id}/matches", response_model=StudentMatchesResponse)
def get_student_matches(
    student_id: int,
    _auth: AuthenticatedSession = Depends(require_student_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> StudentMatchesResponse:
    """Return private head-to-head match history for the authorized student."""
    _ensure_student_exists(conn, student_id)
    rows = conn.execute(
        """
        SELECT id, opponent_label, student_score, opponent_score,
               elo_before, elo_after, outcome, played_at
        FROM match_history
        WHERE student_id = ?
        ORDER BY played_at DESC, id DESC
        """,
        (student_id,),
    ).fetchall()
    return StudentMatchesResponse(
        student_id=student_id,
        matches=[
            MatchRecord(
                id=int(row["id"]),
                opponent_label=row["opponent_label"],
                student_score=int(row["student_score"]),
                opponent_score=int(row["opponent_score"]),
                elo_before=float(row["elo_before"]),
                elo_after=float(row["elo_after"]),
                outcome=row["outcome"],
                played_at=row["played_at"],
            )
            for row in rows
        ],
    )


@router.get("/{student_id}/test-scores", response_model=StudentTestScoresResponse)
def get_student_test_scores(
    student_id: int,
    _auth: AuthenticatedSession = Depends(require_student_access),
    conn: sqlite3.Connection = Depends(get_db),
) -> StudentTestScoresResponse:
    """Return class-wide test scores for the authorized student."""
    _ensure_student_exists(conn, student_id)
    rows = conn.execute(
        """
        SELECT id, test_name, total_score, breakdown_json, submitted_at
        FROM class_test_scores
        WHERE student_id = ?
        ORDER BY submitted_at DESC, id DESC
        """,
        (student_id,),
    ).fetchall()
    return StudentTestScoresResponse(
        student_id=student_id,
        test_scores=[
            ClassTestScoreRecord(
                id=int(row["id"]),
                test_name=row["test_name"],
                total_score=float(row["total_score"]),
                breakdown_json=row["breakdown_json"],
                submitted_at=row["submitted_at"],
            )
            for row in rows
        ],
    )
