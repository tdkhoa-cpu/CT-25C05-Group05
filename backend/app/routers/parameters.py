from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from app.dependencies import get_current_user, require_instructor, get_db
from app.security import format_iso, utc_now

router = APIRouter(prefix="/parameters", tags=["parameters"])


class ParameterUpdate(BaseModel):
    K: float | None = None
    halfLife: float | None = None
    tauSlip: float | None = None
    tauGap: float | None = None
    gamma: float | None = None
    tau: float | None = None
    tauMastery: float | None = Field(default=None, ge=0, le=1)
    display_policy: str | None = None
    max_daily_matches: int | None = Field(default=None, ge=1, le=20)
    match_question_count: int | None = Field(default=None, ge=5, le=10)


def _ensure_match_param_cols(conn) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(model_parameters)").fetchall()}
    if "max_daily_matches" not in cols:
        conn.execute("ALTER TABLE model_parameters ADD COLUMN max_daily_matches INTEGER NOT NULL DEFAULT 3")
    if "match_question_count" not in cols:
        conn.execute("ALTER TABLE model_parameters ADD COLUMN match_question_count INTEGER NOT NULL DEFAULT 5")


def _serialize_params(row) -> dict:
    keys = row.keys()
    return {
        "K": row["k_factor"],
        "halfLife": row["half_life_days"],
        "tau": row["tau"],
        "tauMastery": row["tau_mastery"],
        "tauSlip": row["tau_slip"],
        "tauGap": row["tau_gap"],
        "gamma": row["gamma"],
        "display_policy": row["display_policy"],
        "max_daily_matches": int(row["max_daily_matches"]) if "max_daily_matches" in keys and row["max_daily_matches"] is not None else 3,
        "match_question_count": int(row["match_question_count"]) if "match_question_count" in keys and row["match_question_count"] is not None else 5,
    }


@router.get("")
def read_parameters(user=Depends(get_current_user), conn=Depends(get_db)):
    _ensure_match_param_cols(conn)
    row = conn.execute("SELECT * FROM model_parameters WHERE id = 1").fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Parameters not initialized.")
    return _serialize_params(row)


@router.post("")
@router.put("")
def update_parameters(
    payload: ParameterUpdate,
    instructor=Depends(require_instructor),
    conn=Depends(get_db),
):
    _ensure_match_param_cols(conn)
    row = conn.execute("SELECT * FROM model_parameters WHERE id = 1").fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Parameters not initialized.")

    k_val = payload.K if payload.K is not None else row["k_factor"]
    hl_val = payload.halfLife if payload.halfLife is not None else row["half_life_days"]
    tau_val = payload.tau if payload.tau is not None else row["tau"]
    mastery_val = payload.tauMastery if payload.tauMastery is not None else row["tau_mastery"]
    slip_val = payload.tauSlip if payload.tauSlip is not None else row["tau_slip"]
    gap_val = payload.tauGap if payload.tauGap is not None else row["tau_gap"]
    gamma_val = payload.gamma if payload.gamma is not None else row["gamma"]
    policy_val = payload.display_policy if payload.display_policy is not None else row["display_policy"]
    max_matches_val = payload.max_daily_matches if payload.max_daily_matches is not None else (row["max_daily_matches"] or 3)
    match_q_val = payload.match_question_count if payload.match_question_count is not None else (row["match_question_count"] or 5)

    if not (8 <= k_val <= 64):
        raise HTTPException(status_code=400, detail="K must be between 8 and 64.")
    if not (7 <= hl_val <= 30):
        raise HTTPException(status_code=400, detail="halfLife must be between 7 and 30.")
    if not (0.50 <= slip_val <= 0.99) or not (0.05 <= gap_val <= 0.60) or gap_val >= slip_val:
        raise HTTPException(status_code=400, detail="Invalid thresholds: require 0.05 <= tauGap < tauSlip <= 0.99.")
    if mastery_val <= gap_val:
        raise HTTPException(status_code=400, detail="tauMastery must be above tauGap.")
    if policy_val not in ("relative", "absolute"):
        raise HTTPException(status_code=400, detail="display_policy must be 'relative' or 'absolute'.")

    with conn:
        conn.execute(
            """
            UPDATE model_parameters
            SET k_factor = ?, half_life_days = ?, tau = ?, tau_mastery = ?, tau_slip = ?, tau_gap = ?,
                gamma = ?, display_policy = ?, max_daily_matches = ?, match_question_count = ?,
                updated_by = ?, updated_at = ?
            WHERE id = 1
            """,
            (
                k_val, hl_val, tau_val, mastery_val, slip_val, gap_val, gamma_val, policy_val,
                int(max_matches_val), int(match_q_val), instructor.user.id, format_iso(utc_now()),
            ),
        )
    updated = conn.execute("SELECT * FROM model_parameters WHERE id = 1").fetchone()
    return _serialize_params(updated)