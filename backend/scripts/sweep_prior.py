"""Parameter F sweep: starting prior P(L_0) sensitivity on simulated BKT trajectories.

Evaluates P(L_0) in {0.00, 0.10, 0.30} with G=0.25, S=0.10, T=0.15, tau_mastery=0.85,
and writes results to backend/scripts/out/sweep_prior.csv.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path
import random
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import engine  # noqa: E402


def run_sweep() -> list[dict[str, float | int]]:
    rng = random.Random(42)
    n_students = 500
    n_attempts = 12
    g, s, t = 0.25, 0.10, 0.15
    tau_mastery = 0.85

    # 60% truly learned the concept during practice; 40% remain unmastered guessers
    trajectories: list[tuple[bool, list[bool]]] = []
    for _ in range(n_students):
        truly_mastered = rng.random() < 0.60
        p_correct = (1.0 - s) if truly_mastered else g
        outcomes = [rng.random() < p_correct for _ in range(n_attempts)]
        trajectories.append((truly_mastered, outcomes))

    priors = [0.00, 0.10, 0.30]
    rows: list[dict[str, float | int]] = []

    for p0 in priors:
        attempts_to_master: list[int] = []
        false_mastery_count = 0
        true_mastery_count = 0
        total_mastered = 0
        total_unmastered = 0
        sq_errors: list[float] = []

        for truly_mastered, outcomes in trajectories:
            p = p0
            reached_step: int | None = None
            for step, correct in enumerate(outcomes, start=1):
                p = engine.bkt_update(p, correct, g=g, s=s, t=t)
                if reached_step is None and p >= tau_mastery:
                    reached_step = step
                target = 1.0 if truly_mastered else 0.0
                sq_errors.append((p - target) ** 2)

            if truly_mastered:
                total_mastered += 1
                if reached_step is not None:
                    true_mastery_count += 1
                    attempts_to_master.append(reached_step)
            else:
                total_unmastered += 1
                if p >= tau_mastery:
                    false_mastery_count += 1

        mean_steps = (
            sum(attempts_to_master) / len(attempts_to_master)
            if attempts_to_master
            else float(n_attempts)
        )
        recall_rate = true_mastery_count / total_mastered if total_mastered else 0.0
        false_mastery_rate = (
            false_mastery_count / total_unmastered if total_unmastered else 0.0
        )
        rmse = math.sqrt(sum(sq_errors) / len(sq_errors))

        rows.append(
            {
                "p_prior": round(p0, 2),
                "mean_attempts_to_0_85": round(mean_steps, 4),
                "mastery_recall_12_steps": round(recall_rate, 4),
                "false_mastery_rate": round(false_mastery_rate, 4),
                "trajectory_rmse": round(rmse, 4),
            }
        )

    out_dir = Path(__file__).resolve().parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "sweep_prior.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "p_prior",
                "mean_attempts_to_0_85",
                "mastery_recall_12_steps",
                "false_mastery_rate",
                "trajectory_rmse",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)

    best = min(rows, key=lambda r: float(r["trajectory_rmse"]))
    print(
        f"Simulated starting-prior sweep across {n_students} students ({n_attempts} attempts): "
        f"lowest trajectory RMSE ({best['trajectory_rmse']}) occurred at P(L_0)={best['p_prior']} "
        f"(mean attempts to 0.85={best['mean_attempts_to_0_85']}, recall={best['mastery_recall_12_steps']}, "
        f"false-mastery rate={best['false_mastery_rate']}); saved to {out_path}."
    )
    return rows


if __name__ == "__main__":
    run_sweep()