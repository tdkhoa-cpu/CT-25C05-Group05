"""Parameter J sweep: minimum sample size n_min error vs. true difficulty weight.

Writes results to backend/scripts/out/sweep_nmin.csv and prints a simulated-data summary.
"""

from __future__ import annotations

import csv
from pathlib import Path
import random
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import engine  # noqa: E402


def run_sweep() -> list[dict[str, float | int]]:
    rng = random.Random(42)
    sample_sizes = [5, 10, 15, 20, 30, 50]
    true_pass_rates = [0.25, 0.35, 0.55, 0.75, 0.85]
    n_trials = 2000
    base = 10.0
    rows: list[dict[str, float | int]] = []

    for n in sample_sizes:
        err_raw: list[float] = []
        err_laplace_nmin1: list[float] = []
        err_rule_nmin20: list[float] = []

        for p_true in true_pass_rates:
            w_true = base * (2.0 - p_true)
            for _ in range(n_trials):
                c = sum(1 for _ in range(n) if rng.random() < p_true)

                w_raw = base * (2.0 - (c / n))
                w_nmin1 = float(engine.test_weight(c, n, base=base, n_min=1)["reward"])
                w_nmin20 = float(engine.test_weight(c, n, base=base, n_min=20)["reward"])

                err_raw.append(abs(w_raw - w_true))
                err_laplace_nmin1.append(abs(w_nmin1 - w_true))
                err_rule_nmin20.append(abs(w_nmin20 - w_true))

        rows.append(
            {
                "sample_size_n": n,
                "mae_raw_unsmoothed": round(sum(err_raw) / len(err_raw), 4),
                "mae_laplace_nmin1": round(
                    sum(err_laplace_nmin1) / len(err_laplace_nmin1), 4
                ),
                "mae_laplace_nmin20": round(
                    sum(err_rule_nmin20) / len(err_rule_nmin20), 4
                ),
            }
        )

    out_dir = Path(__file__).resolve().parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "sweep_nmin.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "sample_size_n",
                "mae_raw_unsmoothed",
                "mae_laplace_nmin1",
                "mae_laplace_nmin20",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)

    r5 = next(r for r in rows if r["sample_size_n"] == 5)
    r15 = next(r for r in rows if r["sample_size_n"] == 15)
    r20 = next(r for r in rows if r["sample_size_n"] == 20)
    print(
        f"Simulated sample-size error sweep across n in {sample_sizes} ({n_trials} trials per pass rate): "
        f"at n=5, MAE vs. true oracle reward is {r5['mae_raw_unsmoothed']} (raw unsmoothed), "
        f"{r5['mae_laplace_nmin1']} (Laplace n_min=1), and {r5['mae_laplace_nmin20']} (uniform fallback n_min=20); "
        f"by n=15, Laplace n_min=1 reaches MAE {r15['mae_laplace_nmin1']} vs. {r15['mae_laplace_nmin20']} for uniform fallback, "
        f"and at n=20 both adaptive rules achieve MAE {r20['mae_laplace_nmin20']} (vs. {r20['mae_raw_unsmoothed']} raw); "
        f"all results are from simulated data saved to {out_path}."
    )
    return rows


if __name__ == "__main__":
    run_sweep()