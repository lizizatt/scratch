"""PPO training and evaluation for the sailing mode (`train.py --mode sailing`)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import torch
from gymnasium import spaces
from stable_baselines3 import PPO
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

    def __init__(self, n_envs: int, device: str = "cpu", **kwargs: Any) -> None:
        super().__init__(n_envs, device, **kwargs)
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

    def __init__(self, n_envs: int, device: str, seed: int = 0) -> None:
        self.sim = self.SIM_CLASS(n_envs, device, seed=seed, **self.SIM_KWARGS)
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
