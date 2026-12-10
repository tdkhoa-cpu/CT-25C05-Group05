"""Pure mathematical and deterministic grading functions for Marginalia.

Implements Bayesian Knowledge Tracing (BKT), prerequisite DAG ancestor search,
root-cause diagnosis, Laplace-smoothed class-test weighting and scoring, Elo
rating updates and half-life decay, and deterministic item grading.

Standard library only; no FastAPI, database, or app.* imports.
"""

from __future__ import annotations

import math
import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^\w\s]+|_", re.UNICODE)


def bkt_update(
    p_prior: float,
    correct: bool,
    g: float = 0.25,
    s: float = 0.10,
    t: float = 0.15,
) -> float:
    """Update concept mastery probability using standard Bayesian Knowledge Tracing.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        If correct (x_t = 1):
            P(L_t | 1) = (P(L_t) * (1 - s)) / (P(L_t) * (1 - s) + (1 - P(L_t)) * g)
        If wrong (x_t = 0):
            P(L_t | 0) = (P(L_t) * s) / (P(L_t) * s + (1 - P(L_t)) * (1 - g))
        Posterior transition:
            P(L_{t+1}) = P(L_t | x_t) + (1 - P(L_t | x_t)) * t
    """
    p = max(0.0, min(1.0, float(p_prior)))
    if correct:
        num = p * (1.0 - s)
        denom = num + (1.0 - p) * g
    else:
        num = p * s
        denom = num + (1.0 - p) * (1.0 - g)

    p_given_obs = p if denom == 0.0 else num / denom
    p_next = p_given_obs + (1.0 - p_given_obs) * t
    return max(0.0, min(1.0, p_next))

def count_complete_days(day_records: list[dict[str, int | str]], set_size: int = 10) -> int:
    """Count distinct calendar dates with at least `set_size` resolved items."""
    by_day: dict[str, int] = {}
    for rec in day_records:
        day = str(rec["day"])
        by_day[day] = max(by_day.get(day, 0), int(rec["resolved"]))
    return sum(1 for resolved in by_day.values() if resolved >= set_size)


def mastery_status(
    p_learn: float,
    complete_days: int,
    tau_mastery: float = 0.85,
    tau_gap: float = 0.50,
    min_days: int = 4,
) -> dict[str, object]:
    """Evaluate concept mastery status using threshold 0.85 and the 4-day gate."""
    days_completed = max(0, min(int(complete_days), min_days))
    if p_learn < tau_gap:
        label = "Needs Review"
        mastered = False
    elif p_learn >= tau_mastery and complete_days >= min_days:
        label = "Mastered"
        mastered = True
    else:
        label = "Developing"
        mastered = False
    return {
        "status": label,
        "mastered": mastered,
        "days_completed": days_completed,
        "days_required": min_days,
    }


def apply_attempt_to_mastery(
    p_prior: float,
    correct: bool,
    *,
    timed_out: bool = False,
    g: float = 0.25,
    s: float = 0.10,
    t: float = 0.15,
) -> float:
    """Update BKT mastery only if the item did not time out."""
    if timed_out:
        return float(p_prior)
    return bkt_update(p_prior, correct, g=g, s=s, t=t)

def ancestors(edges: list[tuple[str, str]], node: str) -> list[str]:
    """Return all prerequisite ancestors of `node` via DFS over reversed edges.

    Formula / Algorithm (Proposal Sections 3.1.4 and 3.2.4):
        Given directed prerequisite edges (prereq, concept), reverse edges to
        concept -> prereq and perform depth-first search with a visited set so
        traversal terminates on any graph (including cyclic inputs).
    """
    reverse_adj: dict[str, list[str]] = {}
    for prereq, concept in edges:
        reverse_adj.setdefault(concept, []).append(prereq)

    visited: set[str] = set()
    result: list[str] = []
    stack: list[str] = list(reverse_adj.get(node, ()))

    while stack:
        curr = stack.pop()
        if curr == node or curr in visited:
            continue
        visited.add(curr)
        result.append(curr)
        for parent in reverse_adj.get(curr, ()):
            if parent != node and parent not in visited:
                stack.append(parent)

    return result


def diagnose(
    failed: str,
    ancestor_mastery: dict[str, float],
    tau_slip: float = 0.70,
    tau_gap: float = 0.50,
) -> tuple[str, str, float | None]:
    """Diagnose whether an incorrect response stems from a prerequisite gap or slip.

    Formula / Decision Rule (Proposal Sections 3.1.4 and 3.2.4):
        - If `ancestor_mastery` is empty: ("UNCERTAIN_GAP", failed, None).
        - Let root_id = argmin_{a in ancestors} P(L_a) and p_root = P(L_{root_id}).
        - If p_root < tau_gap: ("CONFIRMED_GAP", root_id, p_root).
        - Else if all P(L_a) >= tau_slip: ("SLIP_NOISE", root_id, p_root).
        - Else: ("UNCERTAIN_GAP", root_id, p_root).
    """
    if not ancestor_mastery:
        return ("UNCERTAIN_GAP", failed, None)

    root_id, p_root_raw = min(ancestor_mastery.items(), key=lambda kv: kv[1])
    p_root = float(p_root_raw)

    if p_root < tau_gap:
        return ("CONFIRMED_GAP", root_id, p_root)
    if all(float(val) >= tau_slip for val in ancestor_mastery.values()):
        return ("SLIP_NOISE", root_id, p_root)
    return ("UNCERTAIN_GAP", root_id, p_root)


def test_weight(
    correct: int,
    responses: int,
    gamma: float = 1.0,
    base: float = 10.0,
    n_min: int = 20,
) -> dict[str, float | bool]:
    """Compute Laplace-smoothed item reward and penalty weights for a class test.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        Smoothed pass rate: p = (c + 1) / (n + 2), difficulty d = 1 - p.
        If n < n_min (uniform fallback):
            reward = B, penalty = -gamma * B
        If n >= n_min (difficulty-weighted):
            reward = B * (1 + d), penalty = -gamma * B * (1 + p)
    """
    p = (correct + 1) / (responses + 2)
    if responses < n_min:
        return {
            "reward": float(base),
            "penalty": float(-gamma * base),
            "uniform": True,
            "p": p,
        }

    d = 1.0 - p
    return {
        "reward": float(base * (1.0 + d)),
        "penalty": float(-gamma * base * (1.0 + p)),
        "uniform": False,
        "p": p,
    }


def score_test(
    items: list[tuple[int | str, str, dict[str, float | bool]]],
    answers: dict[int | str, str | None],
) -> tuple[float, list[dict[str, str | float]]]:
    """Score a class test submission with per-item breakdown rounded to 1 decimal place.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        For each item (question_id, correct_letter, weight):
            - Skipped (None or blank) -> 0.0
            - Right (case-insensitive trimmed match) -> round(weight["reward"], 1)
            - Wrong -> round(weight["penalty"], 1)
        Total = round(sum(item_points), 1).
    """
    rows: list[dict[str, str | float]] = []
    for qid, correct_letter, weight in items:
        if qid in answers:
            submitted = answers[qid]
        else:
            submitted = answers.get(str(qid))

        weight_mode = "Equal" if bool(weight.get("uniform")) else "Difficulty"
        if submitted is None or str(submitted).strip() == "":
            status = "Skipped"
            points = 0.0
        elif grade_mcq(str(submitted), str(correct_letter)) == 1.0:
            status = "Right"
            points = round(float(weight["reward"]), 1)
        else:
            status = "Wrong"
            points = round(float(weight["penalty"]), 1)

        rows.append(
            {
                "item_id": str(qid),
                "status": status,
                "weight_mode": weight_mode,
                "points": points,
            }
        )

    total = round(sum(float(r["points"]) for r in rows), 1)
    return total, rows


def expected_score(r_a: float, r_b: float) -> float:
    """Compute expected Elo score for player A against player B.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        E_A = 1 / (1 + 10 ** ((R_B - R_A) / 400))
    """
    return 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / 400.0))


def elo_delta(r_a: float, r_b: float, score: float, k: float = 16) -> int:
    """Compute rounded integer Elo rating change after a match.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        Delta = round(K * (S_A - E_A))
    """
    return round(k * (score - expected_score(r_a, r_b)))


def apply_elo(rating: float, delta: float, floor: float = 1000) -> float | int:
    """Apply an Elo delta while enforcing a minimum rating floor.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        R_new = max(floor, R + Delta)
    """
    return max(floor, rating + delta)


def decay_elo(
    rating: float,
    idle_days: float,
    half_life_days: float = 30.0,
    baseline: float = 1500.0,
) -> float:
    """Decay an inactive student's Elo rating exponentially toward baseline R_0.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        R(Delta_t) = R_0 + (R - R_0) * 0.5 ** (max(0.0, Delta_t) / half_life_days)
    """
    if half_life_days <= 0:
        raise ValueError("half_life_days must be positive")
    effective_idle = max(0.0, float(idle_days))
    return baseline + (rating - baseline) * (0.5 ** (effective_idle / half_life_days))


def essay_to_observation(score: float) -> tuple[float, int]:
    """Convert a rubric/essay score into a clamped score and binary BKT observation.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        Clamp score s to [0.0, 1.0]; x_t = 1 if s_clamped >= 0.70 else 0.
        Raises ValueError for non-numeric inputs or NaN/infinite values.
    """
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ValueError("Essay score must be numeric.")
    numeric = float(score)
    if math.isnan(numeric) or math.isinf(numeric):
        raise ValueError("Essay score must be a finite number.")

    clamped = max(0.0, min(1.0, numeric))
    obs = 1 if clamped >= 0.70 else 0
    return (clamped, obs)


def grade_mcq(choice: str, correct: str) -> float:
    """Grade a multiple-choice response case-insensitively after trimming.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        1.0 if choice.strip().lower() == correct.strip().lower() else 0.0
    """
    return 1.0 if choice.strip().lower() == correct.strip().lower() else 0.0


def normalise_text(s: str) -> str:
    """Normalise short-answer text for deterministic fill-in-the-blank comparison.

    Rule (Proposal Sections 3.1.4 and 3.2.4):
        Apply NFC Unicode normalization, lowercase, replace punctuation and
        non-alphanumeric characters (preserving Unicode letters/digits) with
        single spaces, collapse internal whitespace, and trim leading/trailing spaces.
    """
    cleaned = unicodedata.normalize("NFC", s).lower()
    cleaned = _NON_ALNUM_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def grade_fill_blank(answer: str, accepted: list[str]) -> float:
    """Grade a fill-in-the-blank response against accepted canonical strings.

    Formula (Proposal Sections 3.1.4 and 3.2.4):
        1.0 if normalise_text(answer) matches normalise_text(a) for any accepted a,
        else 0.0.
    """
    norm_answer = normalise_text(answer)
    return 1.0 if any(norm_answer == normalise_text(item) for item in accepted) else 0.0