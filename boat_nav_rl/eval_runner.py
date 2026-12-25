"""Policy evaluation rollouts and metric aggregation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
from stable_baselines3 import PPO

import prepare as P
import train_config as C
from eval_parallel import (
    EvalResult,
    aggregate_eval_metrics,
    colregs_enabled_for_mode,
    rollout_episodes,
)
from runs_util import score_key_for_mode
from scenario_seeds import eval_seeds_for_mode, train_seeds_for_mode


def run_eval(
    model: PPO,
    mode: str,
    max_scenarios: Optional[int] = None,
    sample_seed: Optional[int] = None,
    eval_plant: Optional[P.PlantParams] = None,
    dynamics_jitter: Optional[bool] = None,
    current_enabled: Optional[bool] = None,
    collect_traces: bool = True,
    collect_breakdown: bool = True,
    workers: Optional[int] = None,
) -> EvalResult:
    seeds = eval_seeds_for_mode(mode)
    if max_scenarios is not None and max_scenarios < len(seeds):
        rng = np.random.default_rng(sample_seed if sample_seed is not None else 0)
        picks = rng.choice(len(seeds), size=max_scenarios, replace=False)
        seeds = [seeds[i] for i in sorted(int(x) for x in picks)]
    cur_enabled = C.CURRENT_ENABLED if current_enabled is None else current_enabled
    if eval_plant is not None:
        plant_jitter = False
        nominal_plant = eval_plant
    else:
        nominal_plant = C.NOMINAL_PLANT
        plant_jitter = False
    if dynamics_jitter is not None:
        plant_jitter = dynamics_jitter

    episode_results = rollout_episodes(
        model,
        seeds,
        mode=mode,
        goal_hold_sec=C.GOAL_HOLD_SEC,
        max_episode_steps=C.MAX_EPISODE_STEPS,
        current_enabled=cur_enabled,
        plant_jitter=plant_jitter,
        nominal_plant=nominal_plant,
        collect_trace=collect_traces,
        collect_breakdown=collect_breakdown,
        workers=workers,
    )
    return aggregate_eval_metrics(
        episode_results,
        seeds,
        mode,
        eval_seed_list_count=len(eval_seeds_for_mode(mode)),
        train_scenario_count=len(train_seeds_for_mode(mode)),
        plant_jitter=plant_jitter,
        current_enabled=cur_enabled,
        nominal_plant=nominal_plant,
        collect_traces=collect_traces,
        colregs_enabled=colregs_enabled_for_mode(mode),
    )


def run_robust_eval(model: PPO, mode: str) -> Dict[str, Any]:
    """Sample random plants (agile↔freighter) and score on eval scenario subsets."""
    score_key = score_key_for_mode(mode)
    scores: List[float] = []
    plant_records: List[Dict[str, float]] = []
    for i in range(C.ROBUST_EVAL_SAMPLES):
        rng = np.random.default_rng(9001 + i)
        plant = P.sample_plant_params(rng)
        metrics = run_eval(
            model,
            mode,
            max_scenarios=C.ROBUST_EVAL_SCENARIOS,
            sample_seed=8000 + i,
            eval_plant=plant,
            collect_traces=False,
        ).metrics
        scores.append(float(metrics[score_key]))
        plant_records.append(plant.to_dict())
    arr = np.array(scores, dtype=np.float64)
    return {
        "robust_eval_score": round(float(arr.mean()), 4),
        "robust_eval_worst": round(float(arr.min()), 4),
        "robust_eval_samples": C.ROBUST_EVAL_SAMPLES,
        "robust_eval_scenarios_per_sample": C.ROBUST_EVAL_SCENARIOS,
        "robust_eval_plants": plant_records,
    }


def run_vessel_generalization_eval(
    model: PPO,
    mode: str = "navigate",
    *,
    mc_samples: int = 10,
    mc_scenarios: int = 40,
    workers: Optional[int] = None,
    current_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """Score fixed vessel classes and seeded plant draws on held-out scenarios."""
    if mc_samples < 0:
        raise ValueError("mc_samples must be nonnegative")
    if mc_scenarios < 1:
        raise ValueError("mc_scenarios must be positive")

    per_class: Dict[str, Dict[str, Any]] = {}
    for name, params in P.VESSEL_CLASS_PLANTS.items():
        metrics = run_eval(
            model, mode, eval_plant=P.plant_from_dict(params), current_enabled=current_enabled,
            collect_traces=False, workers=workers,
        ).metrics
        per_class[name] = {
            "plant": dict(params),
            "mission_score": metrics["mean_mission_score"],
            "nav_score_strict": metrics["nav_score_strict"],
            "success_rate": metrics["success_rate"],
            "successful_episodes": metrics["successful_episodes"],
            "eval_scenarios": metrics["eval_scenarios"],
            "collision_rate": metrics["collision_rate"],
            "cpa_unsafe_rate": metrics["cpa_unsafe_rate"],
            "mean_final_range_m": metrics["avg_final_goal_range_m"],
            "mean_speed_mps": metrics["mean_speed_mps"],
            "energy_score": metrics["mean_energy_score"],
            "directness_score": metrics["directness_score"],
        }

    nominal = per_class["nominal_usv"]
    mean_mission = float(np.mean([row["mission_score"] for row in per_class.values()]))
    mean_success = float(np.mean([row["success_rate"] for row in per_class.values()]))
    worst_name, worst = min(
        per_class.items(), key=lambda item: (item[1]["mission_score"], item[1]["success_rate"]),
    )
    draws = []
    for i in range(mc_samples):
        plant = P.sample_plant_params(np.random.default_rng(9100 + i))
        metrics = run_eval(
            model, mode, max_scenarios=mc_scenarios, sample_seed=8100 + i, eval_plant=plant,
            current_enabled=current_enabled, collect_traces=False, workers=workers,
        ).metrics
        draws.append({
            "plant": plant.to_dict(),
            "mission_score": metrics["mean_mission_score"],
            "success_rate": metrics["success_rate"],
        })

    monte_carlo: Dict[str, Any] = {
        "samples": mc_samples,
        "scenarios_per_sample": mc_scenarios,
        "draws": draws,
    }
    for key in ("mission_score", "success_rate"):
        values = [row[key] for row in draws]
        monte_carlo[f"mean_{key}"] = round(float(np.mean(values)), 4) if values else None
        monte_carlo[f"std_{key}"] = round(float(np.std(values)), 4) if values else None
        monte_carlo[f"p10_{key}"] = round(float(np.percentile(values, 10)), 4) if values else None
    monte_carlo["min_success_rate"] = min(row["success_rate"] for row in draws) if draws else None

    return {
        "per_class": per_class,
        "nominal_mission_score": nominal["mission_score"],
        "nominal_success_rate": nominal["success_rate"],
        "mean_class_mission_score": round(mean_mission, 4),
        "mean_class_success_rate": round(mean_success, 4),
        "worst_class": {
            "name": worst_name, "mission_score": worst["mission_score"], "success_rate": worst["success_rate"],
        },
        "robustness_gap_mission_score": round(nominal["mission_score"] - mean_mission, 4),
        "robustness_gap_success_rate": round(nominal["success_rate"] - mean_success, 4),
        "monte_carlo": monte_carlo,
        "tail_risk": {
            "p10_success_rate": monte_carlo["p10_success_rate"],
            "p10_mission_score": monte_carlo["p10_mission_score"],
            "worst_class_name": worst_name,
            "worst_class_success_rate": worst["success_rate"],
            "worst_class_mission_score": worst["mission_score"],
        },
    }
