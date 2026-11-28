#!/usr/bin/env python3
"""Simulate the slot-machine mockup's reward curve.

Mirrors the win logic in mockups/slot_machine_mockup.src.html: each spin
independently picks a weighted icon for each of the 3 reels, and a win is
3-of-a-kind. Reports, for normal play and for Lucky Mode, the probability
of each outcome per spin, the analytic expected number of spins between
occurrences (1/p, geometric distribution), a Monte Carlo simulation to
cross-check that, and the expected score earned per spin.

IMPORTANT: ICON_WEIGHTS / JACKPOT_TIERS / NORMAL_WIN_POINTS below must be
kept in sync by hand with the matching constants in
mockups/slot_machine_mockup.src.html -- there's no shared source of truth
between the JS mockup and this Python tool.

Usage:
    python tools/simulate_odds.py [--spins 500000]
"""
from __future__ import annotations

import argparse
import random
from dataclasses import dataclass

# Keep in sync with mockups/slot_machine_mockup.src.html
ICON_NAMES = ["reboot", "resistance", "helix", "endline", "neotropolis"]

# icon name -> (tier label, score points), only for jackpot icons.
JACKPOT_TIERS = {
    "neotropolis": ("GOLD JACKPOT", 100),
    "resistance": ("SILVER JACKPOT", 50),
}
NORMAL_WIN_POINTS = 10

BASE_WEIGHTS = [1 if name in JACKPOT_TIERS else 5 for name in ICON_NAMES]
LUCKY_WEIGHTS = [9 if name in JACKPOT_TIERS else 5 for name in ICON_NAMES]


@dataclass
class Outcome:
    label: str
    points: int


def outcome_for(icon_name: str) -> Outcome:
    if icon_name in JACKPOT_TIERS:
        label, points = JACKPOT_TIERS[icon_name]
        return Outcome(label, points)
    return Outcome("NORMAL WIN", NORMAL_WIN_POINTS)


def weighted_pick(weights: list[int], rng: random.Random) -> int:
    total = sum(weights)
    roll = rng.uniform(0, total)
    for i, w in enumerate(weights):
        roll -= w
        if roll <= 0:
            return i
    return len(weights) - 1


def analytic_probabilities(weights: list[int]) -> dict[str, float]:
    total = sum(weights)
    icon_p = [w / total for w in weights]
    probs: dict[str, float] = {}
    for name, p in zip(ICON_NAMES, icon_p):
        probs[name] = p ** 3  # 3 independent reels landing on the same icon
    return probs


def simulate(weights: list[int], spins: int, rng: random.Random) -> dict:
    counts = {name: 0 for name in ICON_NAMES}
    counts["NO_WIN"] = 0
    total_score = 0
    last_seen = {name: None for name in ICON_NAMES}
    gaps: dict[str, list[int]] = {name: [] for name in ICON_NAMES}

    for spin_i in range(1, spins + 1):
        chosen = [weighted_pick(weights, rng) for _ in range(3)]
        if chosen[0] == chosen[1] == chosen[2]:
            name = ICON_NAMES[chosen[0]]
            counts[name] += 1
            total_score += outcome_for(name).points
            if last_seen[name] is not None:
                gaps[name].append(spin_i - last_seen[name])
            last_seen[name] = spin_i
        else:
            counts["NO_WIN"] += 1

    avg_gap = {
        name: (sum(g) / len(g) if g else None) for name, g in gaps.items()
    }
    return {
        "counts": counts,
        "total_score": total_score,
        "avg_gap": avg_gap,
    }


def format_spins(x: float | None) -> str:
    if x is None:
        return "n/a (0 hits)"
    if x >= 1000:
        return f"~{x:,.0f}"
    return f"~{x:.1f}"


def report(mode_label: str, weights: list[int], spins: int, rng: random.Random) -> None:
    print(f"\n=== {mode_label} ({spins:,} simulated spins) ===")
    analytic = analytic_probabilities(weights)
    sim = simulate(weights, spins, rng)
    counts = sim["counts"]

    header = f"{'Icon':<12}{'Tier':<16}{'P(spin)':<12}{'1/p (spins)':<14}{'Sim hits':<10}{'Sim avg gap':<14}"
    print(header)
    print("-" * len(header))
    for name in ICON_NAMES:
        p = analytic[name]
        outcome = outcome_for(name)
        one_in = (1 / p) if p > 0 else float("inf")
        hits = counts[name]
        sim_gap = sim["avg_gap"][name]
        print(
            f"{name:<12}{outcome.label:<16}{p:<12.6f}{format_spins(one_in):<14}"
            f"{hits:<10}{format_spins(sim_gap):<14}"
        )

    any_win_p = sum(analytic.values())
    no_win = counts["NO_WIN"]
    print("-" * len(header))
    print(f"P(any win) = {any_win_p:.6f}  (1 in {format_spins(1 / any_win_p)} spins)")
    print(f"Simulated: {spins - no_win:,} wins / {spins:,} spins ({(spins - no_win) / spins:.4%})")

    expected_score_per_spin = sum(
        analytic[name] * outcome_for(name).points for name in ICON_NAMES
    )
    sim_score_per_spin = sim["total_score"] / spins
    print(
        f"Expected score/spin = {expected_score_per_spin:.4f}  "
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
    report("Normal mode", BASE_WEIGHTS, args.spins, rng)
    report("Lucky mode", LUCKY_WEIGHTS, args.spins, rng)


if __name__ == "__main__":
    main()
