"""PPO training and evaluation for the sailing mode (`train.py --mode sailing`)."""

from __future__ import annotations

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import torch
from gymnasium import spaces
from stable_baselines3 import PPO
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.torch_layers import BaseFeaturesExtractor
from stable_baselines3.common.vec_env import VecEnv

import sailing as S
from callbacks import TimeBudgetCallback
from device_util import configure_training_backend, resolve_device, torch_device_info
from train_job_state import RUNS_DIR, clear_stale_cancel_flag

# Not "model": the powered-boat UI and exercise mode load any runs/*/model.zip.
CHECKPOINT_NAME = "sailing_model"
DEFAULT_N_ENVS = 2048
ROLLOUT_STEPS_PER_ENV = 64
BATCH_SIZE = 8192
GAMMA = 0.995
LEARNING_RATE = 5e-4
EVAL_CURRENT_MPS = 0.4
STRONG_EVAL_CURRENTS_MPS = (1.0, 1.5)
TRAIN_REGIMES = ("steady", "steady_current", "realistic", "calm_wind")


class WindFrameExtractor(BaseFeaturesExtractor):
    """Hide the absolute wind direction so the policy is rotation invariant."""

    def __init__(self, observation_space: spaces.Box) -> None:
        super().__init__(observation_space, observation_space.shape[-1] - 2)

    def forward(self, observations: torch.Tensor) -> torch.Tensor:
        return observations[:, : self.features_dim]


class MixedRegimeSailingSim(S.SailingSim):
    """Training sim with an equal share of environments in each of TRAIN_REGIMES.

    Regimes are fixed per environment so that long calm episodes, which never
    arrive, still get only their share of the samples.
    """

    def __init__(
        self, n_envs: int, device: str = "cpu", *,
        strong_current_fraction: float = 0.0, maneuver_penalty: float = S.W_MANEUVER,
        **kwargs: Any,
    ) -> None:
        super().__init__(n_envs, device, **kwargs)
        if not 0.0 <= strong_current_fraction <= 1.0:
            raise ValueError("strong_current_fraction must be between 0 and 1")
        if not math.isfinite(maneuver_penalty) or maneuver_penalty < 0:
            raise ValueError("maneuver_penalty must be finite and nonnegative")
        self.strong_current_fraction = strong_current_fraction
        self.maneuver_penalty = maneuver_penalty
        self.regime = torch.arange(self.n, device=self.device) % len(TRAIN_REGIMES)
        self.calm = self.regime == TRAIN_REGIMES.index("calm_wind")
        self.sea = self.calm | (self.regime == TRAIN_REGIMES.index("realistic"))
        self.drifting = (self.regime == TRAIN_REGIMES.index("steady_current")) | (
            self.regime == TRAIN_REGIMES.index("realistic")
        )

    def reset_indices(self, idx: torch.Tensor) -> None:
        super().reset_indices(idx)
        still = idx[~self.drifting[idx]]
        self.current_x[still] = 0.0
        self.current_y[still] = 0.0
        if self.current_enabled and self.strong_current_fraction:
            drift = idx[self.drifting[idx]]
            strong = drift[self._uniform(drift.numel(), 0.0, 1.0) < self.strong_current_fraction]
            speed = self._uniform(strong.numel(), S.P.CURRENT_MAX_MPS, 1.6)
            direction = self._uniform(strong.numel(), -math.pi, math.pi)
            self.current_x[strong] = speed * torch.sin(direction)
            self.current_y[strong] = speed * torch.cos(direction)

    def _reset_weather(self, idx: torch.Tensor) -> None:
        self.base_tws[idx[self.calm[idx]]] = 0.0
        super()._reset_weather(idx)
        flat = idx[~self.sea[idx]]
        self.gust_speed_fraction[flat] = 0.0
        self.wind_shift_std_rad[flat] = 0.0
        self.wave_height[flat] = 0.0
        self.wave_from[flat] = self.base_wind_from[flat]
        self.wave_phase[flat] = 0.0

    def _advance_weather(self) -> None:
        super()._advance_weather()
        for name in ("surge_turbulence", "sway_turbulence", "yaw_turbulence"):
            setattr(self, name, getattr(self, name) * self.sea)


class SailingVecEnv(VecEnv):
    SIM_CLASS = MixedRegimeSailingSim
    SIM_KWARGS: Dict[str, Any] = {}
    ACTION_DIM = 2

    def __init__(self, n_envs: int, device: str, seed: int = 0, **sim_kwargs: Any) -> None:
        self.sim = self.SIM_CLASS(n_envs, device, seed=seed, **{**self.SIM_KWARGS, **sim_kwargs})
        super().__init__(
            n_envs,
            spaces.Box(-np.inf, np.inf, shape=(S.SAILING_OBS_DIM,), dtype=np.float32),
            spaces.Box(-1.0, 1.0, shape=(self.ACTION_DIM,), dtype=np.float32),
        )
        self._actions: Optional[torch.Tensor] = None
        self._returns = np.zeros(n_envs)

    def reset(self) -> np.ndarray:
        self._returns[:] = 0.0
        return self.sim.reset().cpu().numpy()

    def step_async(self, actions: np.ndarray) -> None:
        self._actions = torch.as_tensor(actions, dtype=torch.float32, device=self.sim.device)

    def step_wait(self):
        out = self.sim.step(self._actions)
        done_t = out["terminated"] | out["truncated"]
        obs = self.sim.observe()
        reward = out["reward"].cpu().numpy()
        done = done_t.cpu().numpy()
        self._returns += reward
        infos: List[Dict[str, Any]] = [{} for _ in range(self.num_envs)]
        if done.any():
            idx = torch.nonzero(done_t).flatten()
            terminal = obs[idx].cpu().numpy()
            truncated = out["truncated"][idx].cpu().numpy()
            success = out["terminated"][idx].cpu().numpy()
            lengths = self.sim.step_count[idx].cpu().numpy()
            for row, i in enumerate(idx.tolist()):
                infos[i] = {
                    "terminal_observation": terminal[row],
                    "TimeLimit.truncated": bool(truncated[row]),
                    "is_success": bool(success[row]),
                    "episode": {"r": float(self._returns[i]), "l": int(lengths[row])},
                }
            self._returns[done] = 0.0
            self.sim.reset_indices(idx)
            obs = self.sim.observe()
        return obs.cpu().numpy(), reward, done, infos

    def close(self) -> None:
        pass

    def get_attr(self, attr_name, indices=None):
        return [getattr(self, attr_name, None) for _ in self._get_indices(indices)]

    def set_attr(self, attr_name, value, indices=None):
        raise NotImplementedError("SailingVecEnv does not support set_attr")

    def env_method(self, method_name, *method_args, indices=None, **method_kwargs):
        raise NotImplementedError("SailingVecEnv does not support env_method")

    def env_is_wrapped(self, wrapper_class, indices=None):
        return [False for _ in self._get_indices(indices)]


def make_model(env: VecEnv, device: str, **overrides: Any) -> PPO:
    kwargs: Dict[str, Any] = dict(
        learning_rate=LEARNING_RATE,
        n_steps=ROLLOUT_STEPS_PER_ENV,
        batch_size=BATCH_SIZE,
        gamma=GAMMA,
        ent_coef=0.003,
        max_grad_norm=0.5,
        device=device,
        policy_kwargs={
            "net_arch": dict(pi=[256, 256], vf=[256, 256]),
            "features_extractor_class": WindFrameExtractor,
        },
    )
    kwargs.update(overrides)
    return PPO("MlpPolicy", env, **kwargs)


def policy_controller(model: PPO) -> S.Controller:
    def act(obs: torch.Tensor) -> torch.Tensor:
        action, _ = model.predict(obs.numpy(), deterministic=True)
        return torch.as_tensor(action, dtype=torch.float32)

    return act


def evaluate_report(model: PPO) -> Dict[str, Any]:
    """Held-out metrics for the policy, plus scripted baselines on the same cases."""
    steady = S.build_eval_cases()
    drifting = S.build_eval_cases(current_mps=EVAL_CURRENT_MPS)
    calm_wind = S.build_eval_cases(calm_wind=True)
    controller = policy_controller(model)
    realistic = dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True)
    return {
        "eval_scenarios": len(steady),
        "arrival_radius_m": S.ARRIVAL_RADIUS_M,
        "max_episode_steps": S.MAX_STEPS,
        "policy": S.evaluate(controller, steady),
        "policy_with_current": {"current_mps": EVAL_CURRENT_MPS, **S.evaluate(controller, drifting)},
        "calm_wind": S.evaluate(controller, calm_wind, **realistic),
        "realistic": S.evaluate(controller, steady, **realistic),
        "baselines": {
            "layline": S.evaluate(S.layline_controller, steady),
            "direct_to_mark": S.evaluate(S.direct_controller, steady),
        },
    }


def evaluate_fine_tune(controller: S.Controller) -> Dict[str, Any]:
    realistic = dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True)
    finite = True
    max_speed_setpoint = 0.0

    def calm_controller(obs: torch.Tensor) -> torch.Tensor:
        nonlocal finite, max_speed_setpoint
        action = controller(obs)
        setpoints = S.action_to_setpoints(obs, action)
        finite &= all(bool(torch.isfinite(x).all()) for x in (obs, action, *setpoints))
        max_speed_setpoint = max(max_speed_setpoint, float(setpoints[1].abs().max()))
        return action

    steady = S.build_eval_cases()
    report = {
        "steady": S.evaluate(controller, steady),
        "steady_0.4": S.evaluate(controller, S.build_eval_cases(current_mps=EVAL_CURRENT_MPS)),
        "realistic": S.evaluate(controller, steady, **realistic),
        "calm": S.evaluate(calm_controller, S.build_eval_cases(calm_wind=True), **realistic),
    }
    report["calm"].update(finite=finite, max_speed_setpoint=max_speed_setpoint)
    for current in STRONG_EVAL_CURRENTS_MPS:
        report[f"realistic_{current:.1f}"] = S.evaluate(
            controller, S.build_eval_cases(current_mps=current), **realistic
        )
    return report


def selection_score(report: Dict[str, Any]) -> Optional[float]:
    standard = [report[name]["overall"] for name in ("steady", "steady_0.4", "realistic")]
    calm = report["calm"]
    if (
        any(row["episodes"] != 155 or row["success_rate"] != 1.0 for row in standard)
        or not calm["finite"]
        or calm["max_speed_setpoint"] != 0.0
    ):
        return None
    strong = [report[f"realistic_{current:.1f}"]["overall"] for current in STRONG_EVAL_CURRENTS_MPS]
    components = (
        np.mean([row["mean_vmg_efficiency"] for row in standard]),
        np.mean([row["mean_upwind_vmg_efficiency"] for row in standard]),
        np.mean([row["success_rate"] for row in strong]),
        np.mean([row["mean_vmg_efficiency"] for row in strong]),
    )
    return float(np.mean(components)) if all(map(math.isfinite, components)) else None


def fine_tune(
    *, checkpoint: Path, total_timesteps: int, eval_interval: int,
    n_envs: int = 4096, device: str = "cuda", seed: int = 0,
    start_lr: float = 1.5e-4, end_lr: float = 3e-5, ent_coef: float = 0.001,
    strong_current_fraction: float = 0.5, maneuver_penalty: float = S.W_MANEUVER,
    runs_dir: Path = RUNS_DIR,
) -> Path:
    if total_timesteps <= 0 or eval_interval <= 0:
        raise ValueError("total_timesteps and eval_interval must be positive")
    if not 0 < end_lr <= start_lr or not math.isfinite(start_lr) or not math.isfinite(ent_coef) or ent_coef < 0:
        raise ValueError("expected finite 0 < end_lr <= start_lr and ent_coef >= 0")
    device = resolve_device(device)
    configure_training_backend(device)
    env = SailingVecEnv(n_envs, device, seed=seed, strong_current_fraction=strong_current_fraction,
                        maneuver_penalty=maneuver_penalty)

    def learning_rate(progress: float) -> float:
        return end_lr + (start_lr - end_lr) * max(0.0, min(1.0, progress))

    model = PPO.load(checkpoint, env=env, device=device, learning_rate=learning_rate,
                     ent_coef=ent_coef, seed=seed, verbose=1)
    parent_steps = model.num_timesteps
    run_dir = runs_dir / datetime.now().strftime("%Y%m%d_%H%M%S_sailing")
    run_dir.mkdir(parents=True)
    evaluations = []
    best_score = -math.inf
    best_steps = None
    start = time.monotonic()
    print(f"[sailing] fine-tuning {checkpoint} on {device}; run={run_dir}", flush=True)

    def evaluate_candidate(path: Path, steps: int) -> None:
        nonlocal best_score, best_steps

        evaluation = evaluate_fine_tune(policy_controller(PPO.load(path, device="cpu", seed=None)))
        score = selection_score(evaluation)
        evaluations.append({"timesteps": steps, "score": score, "evaluation": evaluation})
        summary = {
            name: tuple(result["overall"][key] for key in (
                "success_rate", "mean_vmg_efficiency", "mean_upwind_vmg_efficiency",
            ))
            for name, result in evaluation.items()
        }
        print(f"[sailing] steps={steps} score={score} {summary}", flush=True)
        if score is not None and score > best_score:
            best_score, best_steps = score, steps
            path.replace(run_dir / f"{CHECKPOINT_NAME}.zip")
        else:
            path.unlink()
        (run_dir / "sailing_metrics.json").write_text(json.dumps({
            "mode": "sailing",
            "run_id": run_dir.name,
            "obs_schema_version": S.SAILING_SCHEMA_VERSION,
            "obs_dim": S.SAILING_OBS_DIM,
            "parent_checkpoint": str(checkpoint),
            "parent_timesteps": parent_steps,
            "selected_timesteps": best_steps,
            "training": {
                "device": device, "gpu": torch_device_info().get("cuda_device") if device == "cuda" else None,
                "torch_version": torch.__version__, "n_envs": n_envs, "seed": seed,
                "start_lr": start_lr, "end_lr": end_lr, "ent_coef": ent_coef,
                "strong_current_fraction": strong_current_fraction, "regimes": list(TRAIN_REGIMES),
                "maneuver_penalty": maneuver_penalty,
                "eval_interval": eval_interval, "requested_timesteps": total_timesteps,
                "elapsed_sec": round(time.monotonic() - start, 1),
            },
            "evaluations": evaluations,
        }, indent=2), encoding="utf-8")

    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = None
        last = 0

        def submit(steps: int) -> None:
            nonlocal pending, last
            if pending is not None:
                pending.result()
            path = run_dir / f"candidate_{steps}.zip"
            model.save(path)
            pending = worker.submit(evaluate_candidate, path, steps)
            last = steps

        class EvaluateRollouts(BaseCallback):
            def _on_step(self) -> bool:
                return True

            def _on_rollout_start(self) -> None:
                steps = self.num_timesteps
                if steps > 0 and steps - last >= eval_interval and (pending is None or pending.done()):
                    submit(steps)

        model.learn(total_timesteps=total_timesteps, callback=EvaluateRollouts(), log_interval=10)
        if model.num_timesteps != last:
            submit(model.num_timesteps)
        pending.result()
    if best_steps is None:
        print("[sailing] no checkpoint passed all promotion gates", flush=True)
    return run_dir


def train(
    *,
    budget_sec: float,
    n_envs: int = DEFAULT_N_ENVS,
    device: str = "auto",
    resume: Optional[str] = None,
    notes: str = "sailing",
    seed: int = 0,
    runs_dir: Path = RUNS_DIR,
) -> Path:
    device = resolve_device(device)
    configure_training_backend(device)
    run_dir = runs_dir / datetime.now().strftime("%Y%m%d_%H%M%S_sailing")
    run_dir.mkdir(parents=True, exist_ok=True)
    clear_stale_cancel_flag()
    env = SailingVecEnv(n_envs, device, seed=seed)
    if resume:
        model = PPO.load(str(runs_dir / resume / CHECKPOINT_NAME), env=env, device=device)
    else:
        model = make_model(env, device, seed=seed, verbose=1)
    print(f"[sailing] budget={budget_sec}s n_envs={n_envs} device={device} run={run_dir.name}", flush=True)
    start = time.time()
    model.learn(total_timesteps=int(1e10), callback=TimeBudgetCallback(budget_sec), log_interval=20)
    wall = time.time() - start
    model.save(str(run_dir / CHECKPOINT_NAME))

    report = evaluate_report(model)
    payload = {
        "mode": "sailing",
        "run_id": run_dir.name,
        "parent_run_id": resume,
        "notes": notes,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "obs_schema_version": S.SAILING_SCHEMA_VERSION,
        "obs_dim": S.SAILING_OBS_DIM,
        "training": {
            "device": device,
            "gpu": torch_device_info().get("cuda_device") if device == "cuda" else None,
            "torch_version": torch.__version__,
            "budget_sec": budget_sec,
            "wall_time_sec": round(wall, 1),
            "total_timesteps": int(model.num_timesteps),
            "n_envs": n_envs,
            "seed": seed,
            "regimes": list(TRAIN_REGIMES),
        },
        "evaluation": report,
    }
    (run_dir / "sailing_metrics.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    for name, row in [("overall", report["policy"]["overall"]), *report["policy"]["per_category"].items()]:
        print(
            f"[sailing] {name:<17} success={row['success_rate']:.3f} "
            f"vmg={row['mean_course_vmg_mps']:.2f} eff={row['mean_vmg_efficiency']:.3f} "
            f"tacks={row['mean_tacks']:.2f} gybes={row['mean_gybes']:.2f}"
        )
    print(f"[sailing] run={run_dir}")
    return run_dir


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fine-tune a schema v2 sailing PPO checkpoint")
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--total-timesteps", required=True, type=int)
    parser.add_argument("--eval-interval", default=4_000_000, type=int)
    parser.add_argument("--n-envs", default=4096, type=int)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--seed", default=0, type=int)
    parser.add_argument("--start-lr", default=1.5e-4, type=float)
    parser.add_argument("--end-lr", default=3e-5, type=float)
    parser.add_argument("--ent-coef", default=0.001, type=float)
    parser.add_argument("--strong-current-fraction", default=0.5, type=float)
    parser.add_argument("--maneuver-penalty", default=S.W_MANEUVER, type=float)
    fine_tune(**vars(parser.parse_args()))
