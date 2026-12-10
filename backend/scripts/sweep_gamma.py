"""Parameter E sweep: class-test penalty multiplier gamma on simulated test takers.

Writes results to backend/scripts/out/sweep_gamma.csv and prints a simulated-data summary.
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


def _pearson_corr(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    den_x = math.sqrt(sum((xs[i] - mx) ** 2 for i in range(n)))
    den_y = math.sqrt(sum((ys[i] - my) ** 2 for i in range(n)))
    return 0.0 if den_x == 0.0 or den_y == 0.0 else num / (den_x * den_y)


def run_sweep() -> list[dict[str, float]]:
    rng = random.Random(42)
    n_students = 250
    n_items = 25
    guess_rate = 0.25

    abilities = [rng.gauss(0.0, 1.0) for _ in range(n_students)]
    # Include very hard items (up to b=3.5) so pass rates approach the 0.25 guessing floor.
    difficulties = [rng.uniform(-1.5, 3.5) for _ in range(n_items)]

    # Simulate 3PL-style item responses with guessing floor 0.25 and random skipping.
    responses_matrix: list[list[str | None]] = []
    correct_counts = [0] * n_items
    attempt_counts = [0] * n_items

    for theta in abilities:
        student_ans: list[str | None] = []
        for idx, b in enumerate(difficulties):
            p_know = 1.0 / (1.0 + math.exp(-(theta - b)))
            p_correct = guess_rate + (1.0 - guess_rate) * p_know
            if rng.random() < 0.08 * max(0.0, b - theta):
                student_ans.append(None)
            else:
                attempt_counts[idx] += 1
                if rng.random() < p_correct:
                    correct_counts[idx] += 1
                    student_ans.append("A")
                else:
                    student_ans.append("B")
        responses_matrix.append(student_ans)

    gammas = [round(0.2 + 0.1 * i, 1) for i in range(24)]  # 0.2 .. 2.5
    rows: list[dict[str, float]] = []

    for gamma in gammas:
        weights = [
            engine.test_weight(correct_counts[i], attempt_counts[i], gamma=gamma)
            for i in range(n_items)
        ]
        near_guess_share = sum(
            1 for w in weights if abs(float(w["p"]) - guess_rate) <= 0.05
        ) / n_items
        items = [(i, "A", weights[i]) for i in range(n_items)]

        scores: list[float] = []
        for ans_list in responses_matrix:
            ans_dict = {i: ans_list[i] for i in range(n_items)}
            total, _ = engine.score_test(items, ans_dict)
            scores.append(total)

        corr = _pearson_corr(scores, abilities)
        rows.append(
            {
                "gamma": gamma,
                "score_ability_corr": round(corr, 4),
                "near_guessing_share": round(near_guess_share, 4),
            }
        )

    out_dir = Path(__file__).resolve().parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "sweep_gamma.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["gamma", "score_ability_corr", "near_guessing_share"]
        )
        writer.writeheader()
        writer.writerows(rows)

    best = max(rows, key=lambda r: float(r["score_ability_corr"]))
    print(
        f"Simulated gamma sweep across {n_students} synthetic students and {n_items} items: "
        f"score-to-ability correlation peaked at r={best['score_ability_corr']} for gamma={best['gamma']}, "
        f"with {best['near_guessing_share']:.2%} of items having smoothed pass rates within 0.05 of the 0.25 guessing floor; "
        f"all figures are from simulated data saved to {out_path}."
    )
    return rows


if __name__ == "__main__":
    run_sweep()