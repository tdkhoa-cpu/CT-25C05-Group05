"""Parameter C sweep: diagnosis thresholds (tau_slip, tau_gap) on simulated chains.

Writes results to backend/scripts/out/sweep_diagnosis.csv and prints a simulated-data summary.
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

DEFAULT_TAU_SLIP = 0.70
DEFAULT_TAU_GAP = 0.50

def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def run_sweep() -> list[dict[str, float | int]]:
    rng = random.Random(42)
    edges = [("c0", "c1"), ("c1", "c2"), ("c2", "c3")]
    failed_node = "c3"
    anc_nodes = engine.ancestors(edges, failed_node)
    n_trials = 2000
    est_noise_sd = 0.08

    # Generate synthetic prerequisite chains with latent ground-truth failure cause,
    # then perturb observed BKT mastery estimates with estimation noise so borderline
    # gap and slip cases overlap across threshold pairs.
    trials: list[tuple[dict[str, float], str]] = []
    for _ in range(n_trials):
        mode = rng.random()
        if mode < 0.45:
            latent = {a: rng.uniform(0.50, 0.98) for a in anc_nodes}
            weak = rng.choice(anc_nodes)
            latent[weak] = rng.uniform(0.10, 0.39)
            truth = "true_gap"
        elif mode < 0.80:
            latent = {a: rng.uniform(0.85, 0.99) for a in anc_nodes}
            truth = "true_slip"
        else:
            latent = {a: rng.uniform(0.42, 0.84) for a in anc_nodes}
            truth = "true_ambiguous"

        observed = {
            a: _clamp01(val + rng.gauss(0.0, est_noise_sd))
            for a, val in latent.items()
        }
        trials.append((observed, truth))

    tau_slips = [round(0.50 + 0.05 * i, 2) for i in range(10)]  # 0.50 .. 0.95
    tau_gaps = [round(0.25 + 0.05 * i, 2) for i in range(9)]    # 0.25 .. 0.65
    rows: list[dict[str, float | int]] = []

    total_true_slips = sum(1 for _, t in trials if t == "true_slip")
    total_true_gaps = sum(1 for _, t in trials if t == "true_gap")

    for tau_slip in tau_slips:
        for tau_gap in tau_gaps:
            if tau_gap >= tau_slip:
                continue
            false_gaps = 0
            missed_gaps = 0
            missed_slips = 0
            for mastery, truth in trials:
                label, _, _ = engine.diagnose(
                    failed_node, mastery, tau_slip=tau_slip, tau_gap=tau_gap
                )
                if truth == "true_slip" and label == "CONFIRMED_GAP":
                    false_gaps += 1
                if truth == "true_slip" and label != "SLIP_NOISE":
                    missed_slips += 1
                if truth == "true_gap" and label != "CONFIRMED_GAP":
                    missed_gaps += 1

            false_gap_rate = false_gaps / total_true_slips if total_true_slips else 0.0
            missed_slip_rate = (
                missed_slips / total_true_slips if total_true_slips else 0.0
            )
            missed_gap_rate = missed_gaps / total_true_gaps if total_true_gaps else 0.0
            combined_error = round(
                false_gap_rate + missed_gap_rate + 0.5 * missed_slip_rate, 4
            )
            rows.append(
                {
                    "tau_slip": tau_slip,
                    "tau_gap": tau_gap,
                    "false_gaps": false_gaps,
                    "false_gap_rate": round(false_gap_rate, 4),
                    "missed_gaps": missed_gaps,
                    "missed_gap_rate": round(missed_gap_rate, 4),
                    "missed_slips": missed_slips,
                    "missed_slip_rate": round(missed_slip_rate, 4),
                    "combined_error": combined_error,
                }
            )

    out_dir = Path(__file__).resolve().parent / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "sweep_diagnosis.csv"
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "tau_slip",
                "tau_gap",
                "false_gaps",
                "false_gap_rate",
                "missed_gaps",
                "missed_gap_rate",
                "missed_slips",
                "missed_slip_rate",
                "combined_error",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)

    # Break ties toward the default thresholds (0.70, 0.50).
    best = min(
        rows,
        key=lambda r: (
            float(r["combined_error"]),
            round(
                abs(float(r["tau_slip"]) - DEFAULT_TAU_SLIP)
                + abs(float(r["tau_gap"]) - DEFAULT_TAU_GAP),
                6,
            ),
        ),
    )
    print(
        f"Simulated diagnosis threshold sweep over {n_trials} noisy prerequisite chains (sd={est_noise_sd}): "
        f"lowest combined error ({best['combined_error']}) occurred at tau_slip={best['tau_slip']} "
        f"and tau_gap={best['tau_gap']} (false-gap rate={best['false_gap_rate']}, "
        f"missed-gap rate={best['missed_gap_rate']}, missed-slip rate={best['missed_slip_rate']}); "
        f"all results are from simulated data saved to {out_path}."
    )
    return rows


if __name__ == "__main__":
    run_sweep()