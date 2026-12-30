#!/usr/bin/env python3
"""Train a COLREGs heading-commitment curriculum for clear Rule 8 turns (schema v8)."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass, replace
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


@dataclass(frozen=True)
class StagePreset:
    name: str
    updates: int
    sections: int
    lr_start: float
    lr_end: float
    w_cpa: float
    w_cpa_soft: float
    w_collision: float
    colregs_heading_commit_weight: float
    colregs_turn_reversal_weight: float
    colregs_head_on_starboard_weight: float
    colregs_meander_scale: float
    colregs_give_way_range_mult: float
    init_log_std: float | None = None
    ent_coef: float = 0.0
    colregs_overtaking_commit: bool = True
    colregs_cross_track_relief: bool = True
    colregs_encounter_window: bool = False
    colregs_clear_outcome_weight: float = 0.0


STAGES = {
    "commit": StagePreset(
        name="commit",
        updates=240,
        sections=4,
        lr_start=1.5e-4,
        lr_end=3e-5,
        w_cpa=48.0,
        w_cpa_soft=15.0,
        w_collision=160.0,
        colregs_heading_commit_weight=0.8,
        colregs_turn_reversal_weight=0.4,
        colregs_head_on_starboard_weight=1.5,
        colregs_meander_scale=2.5,
        colregs_give_way_range_mult=5.0,
        init_log_std=-1.2,
        ent_coef=0.002,
    ),
    "refine": StagePreset(
        name="refine",
        updates=60,
        sections=6,
        lr_start=1.5e-5,
        lr_end=2e-6,
        w_cpa=55.0,
        w_cpa_soft=16.0,
        w_collision=200.0,
        colregs_heading_commit_weight=0.15,
        colregs_turn_reversal_weight=0.5,
        colregs_head_on_starboard_weight=0.8,
        colregs_meander_scale=4.0,
        colregs_give_way_range_mult=2.5,
        init_log_std=None,
        ent_coef=0.0,
        colregs_overtaking_commit=True,
        colregs_cross_track_relief=False,
    ),
}

# Short PPO polish of a distilled actor (`distill_colregs_clear_turn.py`): near-deterministic
# exploration, evaluator-matched encounter windows, and a terminal clear-turn outcome term.
STAGES["polish"] = replace(
    STAGES["refine"],
    name="polish",
    updates=160,
    sections=8,
    init_log_std=-3.5,
    lr_start=2e-5,
    lr_end=2e-6,
    colregs_cross_track_relief=True,
    colregs_encounter_window=True,
    colregs_meander_scale=1.0,
    colregs_heading_commit_weight=0.0,
    colregs_clear_outcome_weight=10.0,
)
STAGES["polish_safety"] = replace(
    STAGES["polish"],
    name="polish_safety",
    updates=120,
    sections=12,
    lr_start=1.5e-5,
    w_cpa=80.0,
    w_collision=600.0,
)


class Anchor(BaseCallback):
    """Add a KL-style pull toward a frozen clear-turn actor to every PPO optimizer step."""

    def __init__(self, path: Path, weight: float, batch: int = 2048) -> None:
        super().__init__()
        self.path = path
        self.weight = weight
        self.batch = batch

    def _on_training_start(self) -> None:
        anchor = PPO.load(str(self.path), device=self.model.device).policy.eval().requires_grad_(False)
        policy = self.model.policy
        step = policy.optimizer.step

        def anchored_step(*args, **kwargs):
            index = torch.randint(len(self.obs), (self.batch,), device=self.obs.device)
            obs = self.obs[index]
            still = obs.clone()  # the anchor was trained without current
            still[:, P.OBS_OWN_DIM : P.OBS_OWN_DIM + 2] = 0.0
            still[:, P.OBS_OWN_DIM + 2] = 1.0
            error = policy.get_distribution(obs).distribution.mean - anchor._predict(still, deterministic=True)
            # The heading residual is an angle: +1 and -1 are the same command.
            heading = 2.0 * (1.0 - torch.cos(math.pi * error[:, 0])) / math.pi**2
            (self.weight * (4.0 * heading + 0.25 * error[:, 1] ** 2).mean()).backward()
            return step(*args, **kwargs)

        policy.optimizer.step = anchored_step
        self._restore = step

    def _on_rollout_end(self) -> None:
        observations = self.model.rollout_buffer.observations
        self.obs = torch.as_tensor(observations, device=self.model.device).reshape(-1, P.OBS_DIM)

    def _on_training_end(self) -> None:
        self.model.policy.optimizer.step = self._restore

    def _on_step(self) -> bool:
        return True


class Milestones(BaseCallback):
    def __init__(
        self,
        run_dir: Path,
        metadata: dict,
        steps: int,
        sections: int,
        *,
        current_enabled: bool,
        reward_config: RewardConfig,
    ) -> None:
        super().__init__()
        self.run_dir = run_dir
        self.metadata = dict(
            metadata,
            current_enabled=current_enabled,
            config={
                "current_enabled": current_enabled,
                "reward_weights": reward_config.to_weights_dict(),
                "gated_hold": reward_config.gated_hold,
            },
        )
        self.started = time.monotonic()
        self.checkpoints = {i * (steps // sections) for i in range(1, sections)}

    def save_checkpoint(self, directory: Path) -> None:
        directory.mkdir(exist_ok=True)
        self.model.save(directory / "model")
        metrics = dict(
            self.metadata,
            total_timesteps=self.model.num_timesteps,
            train_elapsed_sec=round(time.monotonic() - self.started, 1),
        )
        (directory / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        print(f"Saved {directory.relative_to(P.RUNS_DIR)} at {self.model.num_timesteps:,} steps", flush=True)

    def _on_rollout_start(self) -> None:
        if self.num_timesteps in self.checkpoints:
            self.save_checkpoint(self.run_dir / f"step-{self.num_timesteps}")

    def _on_step(self) -> bool:
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=tuple(STAGES), default="commit")
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "models/colregs/model.zip")
    parser.add_argument("--updates", type=int, default=None, help="Override PPO rollout count")
    parser.add_argument("--n-envs", type=int, default=512)
    parser.add_argument("--seed", type=int, default=28)
    parser.add_argument("--current", action="store_true", help="train under random water current")
    parser.add_argument("--current-fraction", type=float, default=1.0, help="share of episodes with a current")
    parser.add_argument("--clear-weight", type=float, default=None, help="Override the clear-turn outcome reward")
    parser.add_argument("--anchor", type=Path, default=None, help="actor the policy is regularized toward")
    parser.add_argument("--anchor-weight", type=float, default=100.0)
    args = parser.parse_args()

    preset = STAGES[args.stage]
    if args.clear_weight is not None:
        preset = replace(preset, colregs_clear_outcome_weight=args.clear_weight)
    updates = args.updates if args.updates is not None else preset.updates
    sections = preset.sections if updates % preset.sections == 0 else 1
    if updates <= 0:
        parser.error("--updates must be positive")
    if not torch.cuda.is_available():
        parser.error("CUDA is required")

    configure_training_backend("cuda")
    reward_config = replace(
        get_reward_config(),
        w_approach_slow=0.0,
        w_cpa=preset.w_cpa,
        w_cpa_soft=preset.w_cpa_soft,
        w_collision=preset.w_collision,
    )
    cfg = BatchedBoatSimConfig(
        mode="avoid",
        n_envs=args.n_envs,
        train_seeds=train_seeds_for_mode("avoid"),
        dynamics_jitter=False,
        current_enabled=args.current,
        current_fraction=args.current_fraction,
        reward_config=reward_config,
        colregs_heading_commit_weight=preset.colregs_heading_commit_weight,
        colregs_turn_reversal_weight=preset.colregs_turn_reversal_weight,
        colregs_head_on_starboard_weight=preset.colregs_head_on_starboard_weight,
        colregs_meander_scale=preset.colregs_meander_scale,
        colregs_give_way_range_mult=preset.colregs_give_way_range_mult,
        colregs_overtaking_commit=preset.colregs_overtaking_commit,
        colregs_cross_track_relief=preset.colregs_cross_track_relief,
        colregs_encounter_window=preset.colregs_encounter_window,
        colregs_clear_outcome_weight=preset.colregs_clear_outcome_weight,
    )
    env = BatchedBoatVecEnv(cfg, device="cuda", seed=args.seed)
    try:
        model = PPO.load(
            str(args.checkpoint),
            env=env,
            device="cuda",
            seed=args.seed,
            learning_rate=lambda remaining: preset.lr_end + remaining * (preset.lr_start - preset.lr_end),
            ent_coef=preset.ent_coef,
        )
        if preset.init_log_std is not None and hasattr(model.policy, "log_std"):
            with torch.no_grad():
                model.policy.log_std.fill_(float(preset.init_log_std))
        steps = updates * cfg.n_envs * model.n_steps
        run_dir = P.RUNS_DIR / datetime.now(timezone.utc).strftime(f"colregs_{preset.name}_%Y%m%d_%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"Training {run_dir.name} ({preset.name}) for {steps:,} steps ({updates} updates) "
            f"on {torch.cuda.get_device_name()}",
            flush=True,
        )
        milestones = Milestones(
            run_dir,
            {
                "mode": "avoid",
                "stage": preset.name,
                "seed": args.seed,
                "parent_checkpoint": str(args.checkpoint),
                "parent_timesteps": model.num_timesteps,
                "n_envs": cfg.n_envs,
                "device": "cuda",
                "gpu": torch.cuda.get_device_name(),
                "torch_version": torch.__version__,
                "learning_rate_start": preset.lr_start,
                "learning_rate_end": preset.lr_end,
                "ent_coef": model.ent_coef,
                "current_fraction": cfg.current_fraction,
                "anchor_checkpoint": None if args.anchor is None else str(args.anchor),
                "anchor_weight": None if args.anchor is None else args.anchor_weight,
                "obs_schema_version": P.OBS_SCHEMA_VERSION,
                "colregs_shaping": {
                    "heading_commit_weight": preset.colregs_heading_commit_weight,
                    "turn_reversal_weight": preset.colregs_turn_reversal_weight,
                    "head_on_starboard_weight": preset.colregs_head_on_starboard_weight,
                    "meander_scale": preset.colregs_meander_scale,
                    "give_way_range_mult": preset.colregs_give_way_range_mult,
                    "overtaking_commit": preset.colregs_overtaking_commit,
                    "cross_track_relief": preset.colregs_cross_track_relief,
                    "encounter_window": preset.colregs_encounter_window,
                    "clear_outcome_weight": preset.colregs_clear_outcome_weight,
                },
            },
            steps,
            sections,
            current_enabled=cfg.current_enabled,
            reward_config=reward_config,
        )
        callbacks = [milestones]
        if args.anchor is not None:
            callbacks.append(Anchor(args.anchor, args.anchor_weight))
        model.learn(total_timesteps=steps, callback=callbacks, log_interval=25)
        milestones.save_checkpoint(run_dir)
    finally:
        env.close()


if __name__ == "__main__":
    main()
