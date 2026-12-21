"""Train and benchmark the HMS Jazzy heading policy with episodic policy search."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from hms_jazzy.autopilot import RLHeadingHold, load_weights
from hms_jazzy.config import SimulationConfig
from hms_jazzy.controllers import Controller, HeadingHold
from hms_jazzy.navigation import heading_error
from hms_jazzy.physics import Simulator

POLICY_PATH = (
    Path(__file__).resolve().parents[2] / "hms-jazzy/src/hms_jazzy/heading_policy.json"
)


@dataclass(frozen=True)
class Trial:
    config: SimulationConfig
    target: float
    throttle: float


def sample_trials(seed: int, count: int) -> list[Trial]:
    rng = np.random.default_rng(seed)
    trials = []
    for index in range(count):
        heading = float(rng.uniform(0, 360))
        offset = rng.uniform(20, 110) * rng.choice([-1, 1])
        config = SimulationConfig(
            initial_heading_deg=heading, seed=seed + index,
            wave_height_m=float(rng.uniform(0.15, 0.45)),
            wave_period_s=float(rng.uniform(2, 3.2)),
            wave_direction_deg=float(rng.uniform(0, 360)),
        )
        trials.append(Trial(config, float((heading + offset) % 360), float(rng.uniform(0.2, 0.6))))
    return trials


def rollout(trial: Trial, controller: Controller, seconds: int) -> tuple[float, float, float]:
    sim = Simulator(trial.config)
    dt = 1 / trial.config.sensor_hz
    substeps = round(dt / trial.config.timestep_s)
    errors, effort = [], []
    for _ in range(round(seconds / dt)):
        command = controller.update(sim.navigation, dt)
        sim.step(command, substeps)
        errors.append(abs(heading_error(trial.target, sim.truth.heading_deg)))
        effort.append(((command.port - command.starboard) / 2) ** 2)
    return float(np.mean(errors)), float(np.mean(errors[len(errors) // 2:])), float(np.mean(effort))


def evaluate(job):
    weights, trials, seconds = job
    metrics = []
    for trial in trials:
        actor = (
            HeadingHold(trial.target, trial.throttle) if weights is None
            else RLHeadingHold(trial.target, trial.throttle, weights)
        )
        metrics.append(rollout(trial, actor, seconds))
    return np.mean(metrics, axis=0)


def train(pool: ProcessPoolExecutor, seed: int) -> tuple[float, float]:
    """Cross-entropy RL: fit a search distribution to the highest-return actors."""
    rng = np.random.default_rng(seed)
    trials = sample_trials(seed, 4)
    mean = np.log([1.0, 1.0])
    std = np.full(2, 0.85)
    best_cost, best = float("inf"), tuple(np.exp(mean))
    for generation in range(6):
        population = rng.normal(mean, std, size=(14, 2)).clip(-3, 3)
        population[0] = np.log(best)
        weights = [tuple(row) for row in np.exp(population)]
        metrics = np.array(list(pool.map(evaluate, [(w, trials, 10) for w in weights])))
        # Negative cost is the episodic reward: favor acquisition and sustained
        # heading, with a penalty for differential thrust.
        costs = metrics @ [1, 1, 4]
        elite = np.argsort(costs)[:4]
        if costs[elite[0]] < best_cost:
            best_cost, best = float(costs[elite[0]]), weights[elite[0]]
        mean = population[elite].mean(axis=0)
        std = np.maximum(population[elite].std(axis=0), 0.12)
        print(f"Generation {generation + 1}: best return {-best_cost:.2f}", flush=True)
    return best


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--eval-only", action="store_true", help="benchmark bundled weights")
    args = parser.parse_args()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        if args.eval_only:
            weights = load_weights()
        else:
            weights = train(pool, seed=42)
            POLICY_PATH.write_text(
                json.dumps({"version": 1, "weights": weights}, indent=2) + "\n", encoding="utf-8",
            )
        print(f"Weights: {weights}", flush=True)
        trials = sample_trials(2027, 8)
        for label, actor in [("PD baseline", None), ("RL heading", weights)]:
            results = pool.map(evaluate, [(actor, [trial], 14) for trial in trials])
            error, late_error, effort = np.mean(list(results), axis=0)
            print(
                f"{label}: mean absolute heading error {error:.2f}°, "
                f"second half {late_error:.2f}°, squared differential effort {effort:.3f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
