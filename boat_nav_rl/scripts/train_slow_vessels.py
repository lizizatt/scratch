#!/usr/bin/env python3
"""Fine-tune a schema-v8 navigation checkpoint on a slow-hull training mixture."""

from __future__ import annotations

import argparse
import json
import math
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
from slow_hull_policy import SlowHullPolicy


def enable_cargo_updates(model: PPO, learning_rate) -> None:
    policy = model.policy
    if not isinstance(policy, SlowHullPolicy) or not policy.refine_jitter or not policy.freeze_adapted:
        return
    policy.action_net.adapted.requires_grad_(True)
    policy.freeze_adapted = False
    model.policy_kwargs = dict(model.policy_kwargs, freeze_adapted=False)
    policy.optimizer = policy.optimizer_class(
        (p for p in policy.parameters() if p.requires_grad), lr=learning_rate(1), **policy.optimizer_kwargs,
    )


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
    parser.add_argument("--cargo-focus", action="store_true", help="Favor cargo while rehearsing every vessel class")
    parser.add_argument("--ent-coef", type=float, help="Override the checkpoint's entropy coefficient")
    parser.add_argument("--stall-penalty", type=float, default=0.0, help="Penalize slow-hull stalls near but outside the arrival zone")
    parser.add_argument("--protect-freighter-and-faster", action="store_true",
                        help="Freeze the reference action head for freighter and faster plants")
    parser.add_argument("--adapted-checkpoint", type=Path, help="Initialize the slow head from a separate PPO run")
    parser.add_argument("--jitter-refine", action="store_true",
                        help="Refine intermediate slow plants while retaining the fixed-hull policies")
    args = parser.parse_args()
    sections = 2 if args.refine and not args.jitter_refine else 3
    updates = args.updates if args.updates is not None else 100 * sections
    if updates <= 0 or updates % sections:
        parser.error(f"--updates must be a positive multiple of {sections}")
    if args.adapted_checkpoint is not None and not args.protect_freighter_and_faster:
        parser.error("--adapted-checkpoint requires --protect-freighter-and-faster")
    if args.jitter_refine and (not args.refine or not args.cargo_focus or args.protect_freighter_and_faster):
        parser.error("--jitter-refine requires --refine and --cargo-focus, without --protect-freighter-and-faster")
    for flag, value in (("--ent-coef", args.ent_coef), ("--stall-penalty", args.stall_penalty)):
        if value is not None and (not math.isfinite(value) or value < 0):
            parser.error(f"{flag} must be finite and nonnegative")
    if not torch.cuda.is_available():
        parser.error("CUDA is required")

    configure_training_backend("cuda")
    reward_config = replace(get_reward_config(), w_approach_slow=0.0)
    fractions = None
    if args.cargo_focus:
        fractions = {
            "cargo_ship": 0.35 if args.refine else 0.45,
            "freighter": 0.15,
            "nominal_usv": 0.15 if args.refine else 0.10,
            "patrol_craft": 0.075,
            "jetski": 0.075,
        }
    if args.jitter_refine:
        fractions = {"cargo_ship": 0.15, "freighter": 0.10, "nominal_usv": 0.10, "patrol_craft": 0.05, "jetski": 0.05}
    cfg = BatchedBoatSimConfig(
        mode="navigate", n_envs=512, train_seeds=train_seeds_for_mode("navigate"),
        dynamics_jitter=True, slow_hull_fraction=0.0 if fractions else (0.4 if args.refine else 0.5),
        nominal_hull_fraction=0.15 if args.refine and not fractions else 0.0,
        reward_config=reward_config, vessel_hull_fractions=fractions, stall_penalty=args.stall_penalty,
        slow_jitter_fraction=0.75 if args.jitter_refine else 0.0,
    )
    env = BatchedBoatVecEnv(cfg, device="cuda", seed=args.seed)
    lr_start, lr_end = (5e-5, 1e-5) if args.refine else (1.5e-4, 3e-5)
    if args.cargo_focus and not args.refine:
        lr_start, lr_end = 1e-4, 1e-5
    try:
        def learning_rate(remaining):
            return lr_end + remaining * (lr_start - lr_end)

        if args.protect_freighter_and_faster or args.jitter_refine:
            parent = PPO.load(str(args.checkpoint), device="cpu")
            if isinstance(parent.policy, SlowHullPolicy) != args.jitter_refine:
                parser.error("protected adaptation requires standard PPO; jitter refinement requires a protected checkpoint")
            if args.jitter_refine and parent.policy.refine_jitter:
                parser.error("--jitter-refine requires a protected checkpoint without a jitter head")
            model = PPO(
                SlowHullPolicy, env, device="cuda", seed=args.seed, learning_rate=learning_rate,
                n_steps=parent.n_steps, batch_size=parent.batch_size, n_epochs=parent.n_epochs,
                gamma=parent.gamma, gae_lambda=parent.gae_lambda, vf_coef=parent.vf_coef,
                max_grad_norm=parent.max_grad_norm, clip_range=parent.clip_range,
                ent_coef=parent.ent_coef if args.ent_coef is None else args.ent_coef,
                policy_kwargs=dict(parent.policy_kwargs, refine_jitter=args.jitter_refine),
            )
            adapted = None
            if args.adapted_checkpoint is not None:
                adapted = PPO.load(str(args.adapted_checkpoint), device="cpu").policy
                if isinstance(adapted, SlowHullPolicy):
                    parser.error("--adapted-checkpoint requires a standard PPO policy")
            model.policy.initialize_from(parent.policy, adapted)
            parent_timesteps = parent.num_timesteps
        else:
            model = PPO.load(
                str(args.checkpoint), env=env, device="cuda", seed=args.seed, learning_rate=learning_rate,
                **({"ent_coef": args.ent_coef} if args.ent_coef is not None else {}),
            )
            enable_cargo_updates(model, learning_rate)
            parent_timesteps = model.num_timesteps
        steps = updates * cfg.n_envs * model.n_steps
        run_dir = P.RUNS_DIR / datetime.now(timezone.utc).strftime("slow_vessels_%Y%m%d_%H%M%S")
        run_dir.mkdir()
        print(f"Training {run_dir.name} for {steps:,} steps on {torch.cuda.get_device_name()}", flush=True)
        milestones = Milestones(run_dir, {
            "mode": "navigate", "seed": args.seed,
            "parent_checkpoint": str(args.checkpoint), "parent_timesteps": parent_timesteps,
            "slow_hull_fraction": cfg.slow_hull_fraction, "n_envs": cfg.n_envs,
            "nominal_hull_fraction": cfg.nominal_hull_fraction,
            "vessel_hull_fractions": cfg.vessel_hull_fractions,
            "stall_penalty": cfg.stall_penalty,
            "slow_jitter_fraction": cfg.slow_jitter_fraction,
            "jitter_refine": args.jitter_refine,
            "protect_freighter_and_faster": args.protect_freighter_and_faster or isinstance(model.policy, SlowHullPolicy),
            "adapted_checkpoint": str(args.adapted_checkpoint) if args.adapted_checkpoint is not None else None,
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
