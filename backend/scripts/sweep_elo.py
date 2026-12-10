"""Parameter A sweep: Elo K-factor and inactivity half-life on simulated students.

Writes results to backend/scripts/out/sweep_elo.csv and prints a simulated-data summary.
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


def _average_ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda kv: kv[1])
    ranks = [0.0] * len(values)
    i = 0
    n = len(indexed)
    while i < n:
        j = i + 1
        while j < n and indexed[j][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        for pos in range(i, j):
            ranks[indexed[pos][0]] = avg_rank
        i = j
    return ranks


def _spearman_corr(xs: list[float], ys: list[float]) -> float:
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    n = len(rx)
    mean_x = sum(rx) / n
    mean_y = sum(ry) / n
    num = sum((rx[i] - mean_x) * (ry[i] - mean_y) for i in range(n))
    den_x = math.sqrt(sum((rx[i] - mean_x) ** 2 for i in range(n)))
    den_y = math.sqrt(sum((ry[i] - mean_y) ** 2 for i in range(n)))
    return 0.0 if den_x == 0.0 or den_y == 0.0 else num / (den_x * den_y)


def run_sweep() -> list[dict[str, float | int]]:
    rng = random.Random(42)
    n_students = 200
    n_rounds = 30
    questions_per_match = 3
    true_ratings = [rng.gauss(1500.0, 200.0) for _ in range(n_students)]
    idle_schedule = [rng.choice([0, 0, 1, 3, 7, 14]) for _ in range(n_rounds)]

    k_values = [8, 16, 24, 32, 48, 64]
    half_lives = [7, 14, 30, 45, 60, 90, 120]
    rows: list[dict[str, float | int]] = []

    for k in k_values:
        for half_life in half_lives:
            sim_rng = random.Random(1000 + k * 31 + half_life)
            ratings = [1500.0 for _ in range(n_students)]
            abs_changes: list[float] = []

            for rnd in range(n_rounds):
                idle = idle_schedule[rnd]
                if idle > 0:
                    ratings = [
                        engine.decay_elo(r, idle_days=idle, half_life_days=half_life)
                        for r in ratings
                    ]

                order = list(range(n_students))
                sim_rng.shuffle(order)
                for idx in range(0, n_students, 2):
                    a, b = order[idx], order[idx + 1]
                    p_win_q = engine.expected_score(true_ratings[a], true_ratings[b])
                    score_a = sum(1 for _ in range(questions_per_match) if sim_rng.random() < p_win_q)
                    score_b = questions_per_match - score_a
                    if score_a > score_b:
                        s_a, s_b = 1.0, 0.0
                    elif score_b > score_a:
                        s_a, s_b = 0.0, 1.0
                    else:
                        s_a, s_b = 0.5, 0.5

                    r_a_old, r_b_old = ratings[a], ratings[b]
                    d_a = engine.elo_delta(r_a_old, r_b_old, s_a, k=k)
                    d_b = engine.elo_delta(r_b_old, r_a_old, s_b, k=k)
                    r_a_new = float(engine.apply_elo(r_a_old, d_a))
                    r_b_new = float(engine.apply_elo(r_b_old, d_b))
                    ratings[a], ratings[b] = r_a_new, r_b_new
                    abs_changes.append(abs(r_a_new - r_a_old))
                    abs_changes.append(abs(r_b_new - r_b_old))

            rho = _spearman_corr(ratings, true_ratings)
            volatility = sum(abs_changes) / len(abs_changes)
            rows.append(
                {
                    "K": k,
                    "half_life_days": half_life,
                    "spearman_rho": round(rho, 4),
                    "round_volatility": round(volatility, 4),
                }
            )

    out_dir = Path(__file__).resolve().parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "sweep_elo.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["K", "half_life_days", "spearman_rho", "round_volatility"]
        )
        writer.writeheader()
        writer.writerows(rows)

    best = max(rows, key=lambda r: float(r["spearman_rho"]))
    print(
        f"Simulated Elo sweep across 200 synthetic students and 30 rounds (3-question matches): "
        f"the highest Spearman rank correlation with true latent ratings was rho={best['spearman_rho']} "
        f"at K={best['K']} and half-life={best['half_life_days']} days with mean round-to-round volatility "
        f"{best['round_volatility']} rating points; all figures come from simulated data written to {out_path}."
    )
    return rows


if __name__ == "__main__":
    run_sweep()