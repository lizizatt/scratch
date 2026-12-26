#!/usr/bin/env python3
"""Fine-tune a schema-v8 navigation checkpoint on a slow-hull training mixture."""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import torch
from stable_baselines3 import PPO
from stable_baselines3.common.callbacks import BaseCallback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
from batched_boat_vecenv import BatchedBoatVecEnv
from device_util import configure_training_backend
from rewards import RewardConfig, get_reward_config
from scenario_seeds import train_seeds_for_mode
from sim_torch import BatchedBoatSimConfig


class Milestones(BaseCallback):
    def __init__(
        self, run_dir: Path, metadata: dict, steps: int, sections: int, *,
        current_enabled: bool, reward_config: RewardConfig,
    ) -> None:
        super().__init__()
        self.run_dir = run_dir
        self.metadata = dict(metadata, current_enabled=current_enabled, config={
            "current_enabled": current_enabled,
            "reward_weights": reward_config.to_weights_dict(),
            "gated_hold": reward_config.gated_hold,
        })
        self.started = time.monotonic()
        self.checkpoints = {i * (steps // sections) for i in range(1, sections)}

    def save_checkpoint(self, directory: Path) -> None:
        directory.mkdir(exist_ok=True)
        self.model.save(directory / "model")
        metrics = dict(self.metadata, total_timesteps=self.model.num_timesteps,
                       train_elapsed_sec=round(time.monotonic() - self.started, 1))
        (directory / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        print(f"Saved {directory.relative_to(P.RUNS_DIR)} at {self.model.num_timesteps:,} steps", flush=True)

    def _on_rollout_start(self) -> None:
        if self.num_timesteps in self.checkpoints:
            self.save_checkpoint(self.run_dir / f"step-{self.num_timesteps}")

    def _on_step(self) -> bool:
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "models/vessels/model.zip")
    parser.add_argument("--updates", type=int, help="PPO rollouts (pilot: 300, refinement: 200)")
    parser.add_argument("--seed", type=int, default=24)
    parser.add_argument("--refine", action="store_true", help="Add nominal USV samples and lower learning rate")
    args = parser.parse_args()
    sections = 2 if args.refine else 3
    updates = args.updates if args.updates is not None else 100 * sections
    if updates <= 0 or updates % sections:
        parser.error(f"--updates must be a positive multiple of {sections}")
    if not torch.cuda.is_available():
        parser.error("CUDA is required")

    configure_training_backend("cuda")
    reward_config = replace(get_reward_config(), w_approach_slow=0.0)
    cfg = BatchedBoatSimConfig(
        mode="navigate", n_envs=512, train_seeds=train_seeds_for_mode("navigate"),
        dynamics_jitter=True, slow_hull_fraction=0.4 if args.refine else 0.5,
        nominal_hull_fraction=0.15 if args.refine else 0.0,
        reward_config=reward_config,
    )
    env = BatchedBoatVecEnv(cfg, device="cuda", seed=args.seed)
    lr_start, lr_end = (5e-5, 1e-5) if args.refine else (1.5e-4, 3e-5)
    try:
        model = PPO.load(
            str(args.checkpoint), env=env, device="cuda", seed=args.seed,
            learning_rate=lambda remaining: lr_end + remaining * (lr_start - lr_end),
        )
        steps = updates * cfg.n_envs * model.n_steps
        run_dir = P.RUNS_DIR / datetime.now(timezone.utc).strftime("slow_vessels_%Y%m%d_%H%M%S")
        run_dir.mkdir()
        print(f"Training {run_dir.name} for {steps:,} steps on {torch.cuda.get_device_name()}", flush=True)
        milestones = Milestones(run_dir, {
            "mode": "navigate", "seed": args.seed,
            "parent_checkpoint": str(args.checkpoint), "parent_timesteps": model.num_timesteps,
            "slow_hull_fraction": cfg.slow_hull_fraction, "n_envs": cfg.n_envs,
            "nominal_hull_fraction": cfg.nominal_hull_fraction,
            "device": "cuda", "gpu": torch.cuda.get_device_name(), "torch_version": torch.__version__,
            "learning_rate_start": lr_start, "learning_rate_end": lr_end, "ent_coef": model.ent_coef,
            "obs_schema_version": P.OBS_SCHEMA_VERSION,
        }, steps, sections, current_enabled=cfg.current_enabled, reward_config=reward_config)
        model.learn(total_timesteps=steps, callback=milestones, log_interval=25)
        milestones.save_checkpoint(run_dir)
    finally:
        env.close()


if __name__ == "__main__":
    main()
