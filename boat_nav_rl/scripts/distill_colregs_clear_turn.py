#!/usr/bin/env python3
"""DAgger-distill the scripted give-way teacher into a warm-started COLREGs actor on train seeds."""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path

import torch
from stable_baselines3 import PPO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
from colregs.clear_turn_teacher import TeacherConfig, teacher_actions
from scenario_seeds import train_seeds_for_mode
from sim_torch import BatchedBoatSim, BatchedBoatSimConfig


def actor(model: PPO, obs: torch.Tensor) -> torch.Tensor:
    policy = model.policy
    return policy.action_net(policy.mlp_extractor.forward_actor(obs))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "models/colregs/model.zip")
    parser.add_argument("--teacher", type=json.loads, default={}, help="TeacherConfig overrides as JSON")
    parser.add_argument("--iterations", type=int, default=250)
    parser.add_argument("--n-envs", type=int, default=512)
    parser.add_argument("--seed", type=int, default=28)
    args = parser.parse_args()
    unknown = set(args.teacher) - {f.name for f in fields(TeacherConfig)}
    if unknown:
        parser.error(f"unknown teacher fields: {sorted(unknown)}")
    if not torch.cuda.is_available():
        parser.error("CUDA is required")

    torch.manual_seed(args.seed)
    teacher = TeacherConfig(**args.teacher)
    student = PPO.load(str(args.checkpoint), device="cuda")
    base = PPO.load(str(args.checkpoint), device="cuda")
    env = BatchedBoatSim(
        BatchedBoatSimConfig(
            mode="avoid",
            n_envs=args.n_envs,
            train_seeds=train_seeds_for_mode("avoid"),
            dynamics_jitter=False,
            current_enabled=False,
        ),
        device="cuda",
    )
    params = [
        *student.policy.mlp_extractor.policy_net.parameters(),
        *student.policy.action_net.parameters(),
    ]
    optimizer = torch.optim.Adam(params, lr=1e-3)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, args.iterations, eta_min=2e-5)

    steps, batch, updates, capacity = 64, 4096, 400, 3_000_000
    buffer_obs = torch.empty((capacity, P.OBS_DIM), device="cuda")
    buffer_act = torch.empty((capacity, 2), device="cuda")
    buffer_weight = torch.empty(capacity, device="cuda")
    size = head = 0

    run_dir = P.RUNS_DIR / datetime.now(timezone.utc).strftime("colregs_distill_%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    obs = env.reset(seed=args.seed)
    for iteration in range(1, args.iterations + 1):
        teacher_share = max(0.0, 1.0 - iteration / 20.0)
        with torch.no_grad():
            for _ in range(steps):
                base_action = actor(base, obs).clamp(-1.0, 1.0)
                label = teacher_actions(obs, base_action, teacher)
                action = actor(student, obs).clamp(-1.0, 1.0)
                pick = torch.rand(len(obs), device="cuda") < teacher_share
                action = torch.where(pick[:, None], label, action)
                slot = (torch.arange(len(obs), device="cuda") + head) % capacity
                buffer_obs[slot] = obs
                buffer_act[slot] = label
                buffer_weight[slot] = 1.0 + 3.0 * (label != base_action).any(dim=1)
                head = (head + len(obs)) % capacity
                size = min(size + len(obs), capacity)
                obs = env.step(action)[0]
        total = 0.0
        for _ in range(updates):
            index = torch.randint(size, (batch,), device="cuda")
            error = (actor(student, buffer_obs[index]) - buffer_act[index]) ** 2
            weighted = buffer_weight[index] * (4.0 * error[:, 0] + 0.25 * error[:, 1])
            loss = weighted.sum() / buffer_weight[index].sum()
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            total += float(loss.detach())
        schedule.step()
        if iteration % 50 == 0 or iteration == args.iterations:
            directory = run_dir if iteration == args.iterations else run_dir / f"step-{iteration * steps * args.n_envs}"
            directory.mkdir(exist_ok=True)
            student.save(directory / "model")
            metrics = {
                "mode": "avoid",
                "stage": "distill",
                "seed": args.seed,
                "parent_checkpoint": str(args.checkpoint),
                "parent_timesteps": base.num_timesteps,
                "total_timesteps": student.num_timesteps,
                "distill_iterations": iteration,
                "distill_env_steps": iteration * steps * args.n_envs,
                "teacher": asdict(teacher),
                "n_envs": args.n_envs,
                "device": "cuda",
                "gpu": torch.cuda.get_device_name(),
                "torch_version": torch.__version__,
                "obs_schema_version": P.OBS_SCHEMA_VERSION,
                "train_elapsed_sec": round(time.monotonic() - started, 1),
                "config": {"current_enabled": False},
            }
            (directory / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
            print(f"iter {iteration} loss {total / updates:.5f} saved {directory.relative_to(P.RUNS_DIR)}", flush=True)


if __name__ == "__main__":
    main()
