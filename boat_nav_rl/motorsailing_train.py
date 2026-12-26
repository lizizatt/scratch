"""PPO training and efficiency evaluation for `train.py --mode motorsailing`."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import torch
from stable_baselines3 import PPO

import motorsailing as M
import sailing as S
from callbacks import TimeBudgetCallback
from device_util import configure_training_backend, resolve_device, torch_device_info
from sailing_train import DEFAULT_N_ENVS, EVAL_CURRENT_MPS, SailingVecEnv, make_model, policy_controller
from train_job_state import RUNS_DIR, clear_stale_cancel_flag

CHECKPOINT_NAME = "motorsailing_model"


class MotorsailingVecEnv(SailingVecEnv):
    SIM_CLASS = M.MotorsailingSim
    ACTION_DIM = M.MOTORSAILING_ACTION_DIM


def evaluate_report(model: PPO) -> Dict[str, Any]:
    calm = S.build_eval_cases()
    drifting = S.build_eval_cases(current_mps=EVAL_CURRENT_MPS)
    act = policy_controller(model)
    policy = M.evaluate(act, calm)
    baselines = {
        "pure_motor": M.evaluate(M.pure_motor_controller, calm),
        "scripted_motorsail": M.evaluate(M.scripted_motorsail_controller, calm),
        "pure_sail_layline": M.evaluate(M.pure_sail_layline_controller, calm),
    }
    motor = baselines["pure_motor"]["overall"]
    efficiency = {}
    for name, report in {"policy": policy, **baselines}.items():
        if name == "pure_motor":
            continue
        row = report["overall"]
        motor_energy = motor["mean_energy_wh"]
        efficiency[name] = {
            "energy_savings_vs_pure_motor_pct": round(100.0 * (1.0 - row["mean_energy_wh"] / motor_energy), 2)
            if motor_energy else None,
            "success_rate": row["success_rate"],
            "mean_course_vmg_mps": row["mean_course_vmg_mps"],
        }
    return {
        "eval_scenarios": len(calm),
        "arrival_radius_m": S.ARRIVAL_RADIUS_M,
        "max_episode_steps": S.MAX_STEPS,
        "policy": policy,
        "policy_with_current": {"current_mps": EVAL_CURRENT_MPS, **M.evaluate(act, drifting)},
        "baselines": baselines,
        "efficiency_vs_pure_motor": efficiency,
    }


def train(
    *,
    budget_sec: float,
    n_envs: int = DEFAULT_N_ENVS,
    device: str = "auto",
    resume: Optional[str] = None,
    notes: str = "motorsailing",
    seed: int = 0,
    runs_dir: Path = RUNS_DIR,
) -> Path:
    device = resolve_device(device)
    configure_training_backend(device)
    run_dir = runs_dir / datetime.now().strftime("%Y%m%d_%H%M%S_motorsailing")
    run_dir.mkdir(parents=True, exist_ok=True)
    clear_stale_cancel_flag()
    env = MotorsailingVecEnv(n_envs, device, seed=seed)
    if resume:
        model = PPO.load(str(runs_dir / resume / CHECKPOINT_NAME), env=env, device=device)
    else:
        model = make_model(env, device, seed=seed, verbose=1)
    print(f"[motorsailing] budget={budget_sec}s n_envs={n_envs} device={device} run={run_dir.name}", flush=True)
    start = time.time()
    model.learn(total_timesteps=int(1e10), callback=TimeBudgetCallback(budget_sec), log_interval=20)
    wall = time.time() - start
    model.save(str(run_dir / CHECKPOINT_NAME))

    report = evaluate_report(model)
    payload = {
        "mode": "motorsailing",
        "run_id": run_dir.name,
        "parent_run_id": resume,
        "notes": notes,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "obs_schema_version": M.MOTORSAILING_SCHEMA_VERSION,
        "obs_dim": M.MOTORSAILING_OBS_DIM,
        "action_dim": M.MOTORSAILING_ACTION_DIM,
        "training": {
            "device": device,
            "gpu": torch_device_info().get("cuda_device") if device == "cuda" else None,
            "torch_version": torch.__version__,
            "budget_sec": budget_sec,
            "wall_time_sec": round(wall, 1),
            "total_timesteps": int(model.num_timesteps),
            "n_envs": n_envs,
            "seed": seed,
        },
        "evaluation": report,
    }
    (run_dir / "motorsailing_metrics.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for name, row in [("overall", report["policy"]["overall"]), *report["policy"]["per_category"].items()]:
        print(
            f"[motorsailing] {name:<17} success={row['success_rate']:.3f} "
            f"vmg={row['mean_course_vmg_mps']:.2f} energy={row['mean_energy_wh']:.2f} Wh "
            f"motor={row['mean_motor_fraction']:.3f}"
        )
    print(f"[motorsailing] run={run_dir}")
    return run_dir
