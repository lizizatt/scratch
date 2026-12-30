"""PPO training and efficiency evaluation for `train.py --mode motorsailing`."""

from __future__ import annotations

import json
import math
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
METRICS_NAME = "motorsailing_metrics.json"


class MotorsailingVecEnv(SailingVecEnv):
    SIM_CLASS = M.MotorsailingSim
    SIM_KWARGS = {"regime_mixture": True}
    ACTION_DIM = M.MOTORSAILING_ACTION_DIM

    def __init__(
        self, n_envs: int, device: str, seed: int = 0, *, motor_energy_penalty: float = M.W_ENERGY,
    ) -> None:
        self.SIM_KWARGS = {**self.SIM_KWARGS, "motor_energy_penalty": motor_energy_penalty}
        super().__init__(n_envs, device, seed=seed)


def evaluate_report(model: PPO) -> Dict[str, Any]:
    steady = S.build_eval_cases()
    drifting = S.build_eval_cases(current_mps=EVAL_CURRENT_MPS)
    calm_wind = S.build_eval_cases(calm_wind=True)
    act = policy_controller(model)
    realistic = dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True)
    policy = M.evaluate(act, steady)
    policy_realistic = M.evaluate(act, steady, **realistic)
    policy_with_current = {"current_mps": EVAL_CURRENT_MPS, **M.evaluate(act, drifting)}
    policy_calm = M.evaluate(act, calm_wind, **realistic)
    baselines = {
        "pure_motor": M.evaluate(M.pure_motor_controller, steady),
        "scripted_motorsail": M.evaluate(M.scripted_motorsail_controller, steady),
        "pure_sail_layline": M.evaluate(M.pure_sail_layline_controller, steady),
        "pure_motor_realistic": M.evaluate(M.pure_motor_controller, steady, **realistic),
        "pure_motor_with_current": M.evaluate(M.pure_motor_controller, drifting),
        "pure_motor_calm_wind": M.evaluate(M.pure_motor_controller, calm_wind, **realistic),
    }
    efficiency = {}
    for name, (report, reference) in {
        "policy": (policy, "pure_motor"),
        "scripted_motorsail": (baselines["scripted_motorsail"], "pure_motor"),
        "pure_sail_layline": (baselines["pure_sail_layline"], "pure_motor"),
        "realistic": (policy_realistic, "pure_motor_realistic"),
        "policy_with_current": (policy_with_current, "pure_motor_with_current"),
        "calm_wind": (policy_calm, "pure_motor_calm_wind"),
    }.items():
        row = report["overall"]
        motor_energy = baselines[reference]["overall"]["mean_energy_wh"]
        motor_intensity = baselines[reference]["overall"]["mean_energy_per_km_wh"]
        efficiency[name] = {
            "energy_savings_vs_pure_motor_pct": round(100.0 * (1.0 - row["mean_energy_wh"] / motor_energy), 2)
            if motor_energy else None,
            "energy_per_km_savings_vs_pure_motor_pct": round(
                100.0 * (1.0 - row["mean_energy_per_km_wh"] / motor_intensity), 2
            ) if motor_intensity else None,
            "success_rate": row["success_rate"],
            "mean_course_vmg_mps": row["mean_course_vmg_mps"],
        }
    return {
        "eval_scenarios": len(steady),
        "arrival_radius_m": S.ARRIVAL_RADIUS_M,
        "max_episode_steps": S.MAX_STEPS,
        "policy": policy,
        "policy_with_current": policy_with_current,
        "calm_wind": policy_calm,
        "realistic": policy_realistic,
        "baselines": baselines,
        "efficiency_vs_pure_motor": efficiency,
    }


def train(
    *,
    budget_sec: float,
    n_envs: int = DEFAULT_N_ENVS,
    device: str = "auto",
    resume: Optional[str] = None,
    init_model: Optional[Path] = None,
    motor_energy_penalty: Optional[float] = None,
    learning_rate: Optional[float] = None,
    notes: str = "motorsailing",
    seed: int = 0,
    runs_dir: Path = RUNS_DIR,
) -> Path:
    if resume and init_model is not None:
        raise ValueError("resume and init_model are mutually exclusive")
    if learning_rate is not None and (not math.isfinite(learning_rate) or learning_rate <= 0.0):
        raise ValueError("learning_rate must be finite and positive")
    if motor_energy_penalty is None and resume:
        for name in ("metrics.json", METRICS_NAME):
            parent_metrics = runs_dir / resume / name
            if parent_metrics.is_file():
                training = json.loads(parent_metrics.read_text(encoding="utf-8")).get("training", {})
                motor_energy_penalty = training.get("motor_energy_penalty")
                if motor_energy_penalty is not None:
                    break
    if motor_energy_penalty is None:
        motor_energy_penalty = M.W_ENERGY
    device = resolve_device(device)
    configure_training_backend(device)
    run_dir = runs_dir / datetime.now().strftime("%Y%m%d_%H%M%S_motorsailing")
    run_dir.mkdir(parents=True, exist_ok=True)
    clear_stale_cancel_flag()
    env = MotorsailingVecEnv(n_envs, device, seed=seed, motor_energy_penalty=motor_energy_penalty)
    overrides = {} if learning_rate is None else {"learning_rate": learning_rate}
    if resume:
        model = PPO.load(str(runs_dir / resume / CHECKPOINT_NAME), env=env, device=device, custom_objects=overrides)
    else:
        model = make_model(env, device, seed=seed, verbose=1, **overrides)
        if init_model is not None:
            source = PPO.load(init_model, env=env, device="cpu")
            model.policy.load_state_dict(source.policy.state_dict())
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
            "init_model": str(init_model) if init_model is not None else None,
            "motor_energy_penalty": motor_energy_penalty,
            "learning_rate": model.lr_schedule(1.0),
            "regime_mixture": M.TRAINING_REGIME_MIX,
        },
        "evaluation": report,
    }
    (run_dir / METRICS_NAME).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for name, row in [("overall", report["policy"]["overall"]), *report["policy"]["per_category"].items()]:
        print(
            f"[motorsailing] {name:<17} success={row['success_rate']:.3f} "
            f"vmg={row['mean_course_vmg_mps']:.2f} energy={row['mean_energy_wh']:.2f} Wh "
            f"motor={row['mean_motor_fraction']:.3f}"
        )
    print(f"[motorsailing] run={run_dir}")
    return run_dir
