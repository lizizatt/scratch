#!/usr/bin/env python3
"""Evaluate a saved policy across vessel classes and sampled dynamics."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from stable_baselines3 import PPO

import prepare as P
from eval_runner import run_vessel_generalization_eval


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="Run with model.zip")
    parser.add_argument("--mode", choices=("navigate", "avoid", "all"))
    parser.add_argument("--mc-samples", type=int, default=10)
    parser.add_argument("--mc-scenarios", type=int, default=40)
    parser.add_argument("--workers", type=int)
    args = parser.parse_args()

    run_dir = P.RUNS_DIR / args.run_id
    metrics_path = run_dir / "metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.exists() else {}
    mode = args.mode or metrics.get("mode", P.DEFAULT_MODE)
    model = PPO.load(str(run_dir / "model"), device="cpu")
    report = run_vessel_generalization_eval(
        model, mode, mc_samples=args.mc_samples, mc_scenarios=args.mc_scenarios, workers=args.workers,
        current_enabled=metrics.get("current_enabled"),
    )
    output = run_dir / "vessel_generalization.json"
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    print(f"{'Vessel class':<16} {'Mission':>8} {'Success':>9} {'Episodes':>10}")
    for name, row in report["per_class"].items():
        episodes = f"{row['successful_episodes']}/{row['eval_scenarios']}"
        print(f"{name:<16} {row['mission_score']:>8.4f} {row['success_rate']:>9.2%} {episodes:>10}")
    print(
        f"Nominal − class mean: mission {report['robustness_gap_mission_score']:+.4f}, "
        f"success {100 * report['robustness_gap_success_rate']:+.2f} pp"
    )
    tail = report["tail_risk"]
    if tail["p10_success_rate"] is not None:
        print(f"Monte Carlo p10: mission {tail['p10_mission_score']:.4f}, success {tail['p10_success_rate']:.2%}")
    print(f"Report: {output}")


if __name__ == "__main__":
    main()
