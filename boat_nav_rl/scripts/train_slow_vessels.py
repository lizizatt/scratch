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
from mission import scenario_waypoint_events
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


def weight_intermediate_waypoints(seeds: list[P.ScenarioSeed], weight: int) -> list[P.ScenarioSeed]:
    weighted = list(seeds)
    for seed in seeds:
        if any(event.trigger == "hold_complete" for event in scenario_waypoint_events(seed)[1:]):
            weighted.extend([seed] * (weight - 1))
    return weighted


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
    parser.add_argument("--stall-penalty", type=float, help="Penalize slow-hull stalls near but outside the arrival zone")
    parser.add_argument("--protect-freighter-and-faster", action="store_true",
                        help="Freeze the reference action head for freighter and faster plants")
    parser.add_argument("--adapted-checkpoint", type=Path, help="Initialize the slow head from a separate PPO run")
    parser.add_argument("--jitter-refine", action="store_true",
                        help="Refine intermediate slow plants while retaining the fixed-hull policies")
    parser.add_argument("--slow-hull-refine", action="store_true",
                        help="Adapt cargo, freighter and intermediate plants from a jitter-refined checkpoint")
    parser.add_argument("--arrival-assist", action="store_true",
                        help="Enable low-speed waypoint approach assistance on clear water during slow-hull refinement")
    parser.add_argument("--stall-range", type=float, help="Maximum range in meters for the stall penalty")
    parser.add_argument("--waypoint-weight", type=int, help="Relative sampling weight for intermediate hold waypoints")
    args = parser.parse_args()
    sections = 2 if args.refine and not (args.jitter_refine or args.slow_hull_refine) else 3
    updates = args.updates if args.updates is not None else 100 * sections
    if updates <= 0 or updates % sections:
        parser.error(f"--updates must be a positive multiple of {sections}")
    if args.adapted_checkpoint is not None and not args.protect_freighter_and_faster:
        parser.error("--adapted-checkpoint requires --protect-freighter-and-faster")
    if args.jitter_refine and (not args.refine or not args.cargo_focus or args.protect_freighter_and_faster):
        parser.error("--jitter-refine requires --refine and --cargo-focus, without --protect-freighter-and-faster")
    if args.slow_hull_refine and (args.jitter_refine or args.protect_freighter_and_faster):
        parser.error("--slow-hull-refine cannot be combined with --jitter-refine or --protect-freighter-and-faster")
    if args.arrival_assist and not args.slow_hull_refine:
        parser.error("--arrival-assist requires --slow-hull-refine")
    waypoint_weight = args.waypoint_weight if args.waypoint_weight is not None else (6 if args.slow_hull_refine else 1)
    if waypoint_weight < 1:
        parser.error("--waypoint-weight must be positive")
    stall_range = args.stall_range if args.stall_range is not None else (600.0 if args.slow_hull_refine else None)
    if stall_range is not None and (not math.isfinite(stall_range) or stall_range <= P.GOAL_SUCCESS_RANGE_M):
        parser.error("--stall-range must be finite and larger than the arrival zone")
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
    if args.slow_hull_refine:
        fractions = {"cargo_ship": 0.30, "freighter": 0.25, "nominal_usv": 0.05, "patrol_craft": 0.025, "jetski": 0.025}
    stall_penalty = args.stall_penalty if args.stall_penalty is not None else (2.0 if args.slow_hull_refine else 0.0)
    seeds = train_seeds_for_mode("navigate")
    cfg = BatchedBoatSimConfig(
        mode="navigate", n_envs=512, train_seeds=weight_intermediate_waypoints(seeds, waypoint_weight),
        dynamics_jitter=True, slow_hull_fraction=0.0 if fractions else (0.4 if args.refine else 0.5),
        nominal_hull_fraction=0.15 if args.refine and not fractions else 0.0,
        reward_config=reward_config, vessel_hull_fractions=fractions, stall_penalty=stall_penalty,
        slow_jitter_fraction=0.75 if args.jitter_refine or args.slow_hull_refine else 0.0,
        stall_penalty_range_m=stall_range,
    )
    env = BatchedBoatVecEnv(cfg, device="cuda", seed=args.seed)
    lr_start, lr_end = (5e-5, 1e-5) if args.refine or args.slow_hull_refine else (1.5e-4, 3e-5)
    if args.cargo_focus and not (args.refine or args.slow_hull_refine):
        lr_start, lr_end = 1e-4, 1e-5
    try:
        def learning_rate(remaining):
            return lr_end + remaining * (lr_start - lr_end)

        if args.protect_freighter_and_faster or args.jitter_refine or args.slow_hull_refine:
            parent = PPO.load(str(args.checkpoint), device="cpu")
            if isinstance(parent.policy, SlowHullPolicy) != (args.jitter_refine or args.slow_hull_refine):
                parser.error("protected adaptation requires standard PPO; jitter refinement requires a protected checkpoint")
            if args.jitter_refine and parent.policy.refine_jitter:
                parser.error("--jitter-refine requires a protected checkpoint without a jitter head")
            if args.slow_hull_refine and not parent.policy.refine_jitter:
                parser.error("--slow-hull-refine requires a jitter-refined checkpoint")
            policy_kwargs = dict(parent.policy_kwargs, refine_jitter=args.jitter_refine or args.slow_hull_refine)
            if args.slow_hull_refine:
                policy_kwargs.update(
                    refine_freighter=True, freeze_adapted=False,
                    arrival_assist=args.arrival_assist or parent.policy.arrival_assist,
                )
            model = PPO(
                SlowHullPolicy, env, device="cuda", seed=args.seed, learning_rate=learning_rate,
                n_steps=parent.n_steps, batch_size=parent.batch_size, n_epochs=parent.n_epochs,
                gamma=parent.gamma, gae_lambda=parent.gae_lambda, vf_coef=parent.vf_coef,
                max_grad_norm=parent.max_grad_norm, clip_range=parent.clip_range,
                ent_coef=parent.ent_coef if args.ent_coef is None else args.ent_coef,
                policy_kwargs=policy_kwargs,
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
            "stall_penalty_range_m": cfg.stall_penalty_range_m,
            "waypoint_weight": waypoint_weight,
            "slow_hull_refine": args.slow_hull_refine,
            "arrival_assist": isinstance(model.policy, SlowHullPolicy) and model.policy.arrival_assist,
            "slow_jitter_fraction": cfg.slow_jitter_fraction,
            "jitter_refine": args.jitter_refine,
            "protect_freighter_and_faster": isinstance(model.policy, SlowHullPolicy) and not model.policy.refine_freighter,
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
