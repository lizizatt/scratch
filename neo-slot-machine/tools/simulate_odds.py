#!/usr/bin/env python3
"""Simulate the slot-machine mockup's reward curve.

Mirrors the win logic in mockups/slot_machine_mockup.src.html: each spin's
*outcome tier* (major jackpot / secondary jackpot / normal corp-match win /
no win) is rolled directly against designed probabilities -- it is not
derived from reel symbol frequency, since squeezing a 1-in-250 jackpot and
a 1-in-10 corp match out of only 5 icons via independent-reel-match math
would require per-icon weights that can't coexist (their implied
probabilities would sum past 1). Lucky Mode has no "no win" bucket: it
guarantees at least a normal corp-match win, with a chance to upgrade to
either jackpot tier.

Reports, for normal play and for Lucky Mode, the probability of each
outcome per spin, a Monte Carlo simulation to cross-check the designed
odds are actually what's rolled, and the expected score per spin.

IMPORTANT: SPIN_ODDS / POINTS below must be kept in sync by hand with the
matching constants in mockups/slot_machine_mockup.src.html -- there's no
shared source of truth between the JS mockup and this tool.

Usage:
    python tools/simulate_odds.py [--spins 500000]
"""
from __future__ import annotations

import argparse
import random

# Keep in sync with mockups/slot_machine_mockup.src.html
SPIN_ODDS = {
    "normal": {"major": 1 / 250, "secondary": 1 / 50, "corp": 1 / 10},
    "lucky": {"major": 1 / 25, "secondary": 1 / 5},  # "corp" is a guaranteed floor
}
POINTS = {"major": 250, "secondary": 50, "corp": 10, "none": 0}
LABELS = {
    "major": "GOLD JACKPOT (neotropolis)",
    "secondary": "SILVER JACKPOT (resistance)",
    "corp": "NORMAL WIN (corp match)",
    "none": "no win",
}


def roll_outcome(odds: dict[str, float], lucky: bool, rng: random.Random) -> str:
    roll = rng.random()
    if roll < odds["major"]:
        return "major"
    if roll < odds["major"] + odds["secondary"]:
        return "secondary"
    if lucky:
        return "corp"  # guaranteed win floor
    if roll < odds["major"] + odds["secondary"] + odds["corp"]:
        return "corp"
    return "none"


def simulate(odds: dict[str, float], lucky: bool, spins: int, rng: random.Random) -> dict:
    counts = {"major": 0, "secondary": 0, "corp": 0, "none": 0}
    last_seen: dict[str, int | None] = {k: None for k in counts}
    gaps: dict[str, list[int]] = {k: [] for k in counts}
    total_score = 0

    for spin_i in range(1, spins + 1):
        outcome = roll_outcome(odds, lucky, rng)
        counts[outcome] += 1
        total_score += POINTS[outcome]
        if last_seen[outcome] is not None:
            gaps[outcome].append(spin_i - last_seen[outcome])
        last_seen[outcome] = spin_i

    avg_gap = {k: (sum(g) / len(g) if g else None) for k, g in gaps.items()}
    return {"counts": counts, "total_score": total_score, "avg_gap": avg_gap}


def format_spins(x: float | None) -> str:
    if x is None:
        return "n/a (0 hits)"
    if x >= 1000:
        return f"~{x:,.0f}"
    return f"~{x:.2f}"


def report(mode_label: str, odds: dict[str, float], lucky: bool, spins: int, rng: random.Random) -> None:
    print(f"\n=== {mode_label} ({spins:,} simulated spins) ===")
    sim = simulate(odds, lucky, spins, rng)
    counts = sim["counts"]

    tiers = ["major", "secondary", "corp"]
    header = f"{'Outcome':<30}{'Designed P':<18}{'1/p (spins)':<14}{'Sim hits':<10}{'Sim avg gap':<14}"
    print(header)
    print("-" * len(header))
    for tier in tiers:
        if lucky and tier == "corp":
            p = 1 - odds["major"] - odds["secondary"]
            p_label = f"{p:.6f} (floor)"
        else:
            p = odds[tier]
            p_label = f"{p:.6f}"
        one_in = (1 / p) if p > 0 else float("inf")
        print(
            f"{LABELS[tier]:<30}{p_label:<18}{format_spins(one_in):<14}"
            f"{counts[tier]:<10}{format_spins(sim['avg_gap'][tier]):<14}"
        )
    if not lucky:
        none_p = 1 - odds["major"] - odds["secondary"] - odds["corp"]
        print(f"{LABELS['none']:<30}{none_p:<18.6f}{'n/a':<14}{counts['none']:<10}{'n/a':<14}")
    else:
        print(f"{LABELS['none']:<30}{'0.000000 (never)':<18}{'n/a':<14}{counts['none']:<10}{'n/a':<14}")

    expected_score = odds["major"] * POINTS["major"] + odds["secondary"] * POINTS["secondary"]
    if lucky:
        expected_score += (1 - odds["major"] - odds["secondary"]) * POINTS["corp"]
    else:
        expected_score += odds["corp"] * POINTS["corp"]
    sim_score_per_spin = sim["total_score"] / spins
    print("-" * len(header))
    print(
        f"Expected score/spin = {expected_score:.4f}  "
        f"(simulated = {sim_score_per_spin:.4f}, total over run = {sim['total_score']:,})"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--spins", type=int, default=200_000,
        help="Number of spins to simulate per mode (default: 200000)",
    )
    parser.add_argument("--seed", type=int, default=None, help="Optional RNG seed for reproducibility")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    report("Normal mode", SPIN_ODDS["normal"], False, args.spins, rng)
    report("Lucky mode", SPIN_ODDS["lucky"], True, args.spins, rng)


if __name__ == "__main__":
    main()
