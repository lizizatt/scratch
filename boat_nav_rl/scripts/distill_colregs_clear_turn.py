#!/usr/bin/env python3
"""DAgger-distill the scripted give-way teacher into a warm-started COLREGs actor on train seeds."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import asdict, fields, replace
from datetime import datetime, timezone
from pathlib import Path

import torch
from stable_baselines3 import PPO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
import train_config as C
from colregs.clear_turn_teacher import TeacherConfig, teacher_actions
from eval_parallel import aggregate_eval_metrics, rollout_episodes_sequential
from scenario_seeds import train_seeds_for_mode
from sim_torch import BatchedBoatSim, BatchedBoatSimConfig

# No single overtaking manoeuvre is both clear and well scored on every geometry, so each
# overtaking train seed is labelled with whichever of these does best on it.
OVERTAKING_PORTFOLIO = (
    {"overtaking_range_m": 0.0},
    {"overtaking_offset_deg": 6.0, "overtaking_speed_mps": 6.0, "hold_m": 0.0},
    {"overtaking_offset_deg": -6.0, "overtaking_speed_mps": 15.0},
    {"overtaking_offset_deg": -6.0, "overtaking_speed_mps": 6.0, "hold_m": 0.0},
    {"overtaking_offset_deg": -3.0, "overtaking_speed_mps": 11.5, "overtaking_side_m": -30.0},
    {"overtaking_offset_deg": -12.0, "overtaking_speed_mps": 15.0, "overtaking_goal_relative": False, "hold_m": 0.0},
    {"overtaking_offset_deg": 30.0, "overtaking_speed_mps": 10.0, "overtaking_goal_relative": False, "hold_m": 0.0},
    {"overtaking_offset_deg": 6.0, "overtaking_speed_mps": 10.0, "hold_m": 0.0},
)
OVERTAKING_REPEATS = 4


def actor(model: PPO, obs: torch.Tensor) -> torch.Tensor:
    policy = model.policy
    return policy.action_net(policy.mlp_extractor.forward_actor(obs))


def without_current(obs: torch.Tensor) -> torch.Tensor:
    """The observation as the still-water base policy was trained to see it."""
    start = P.OBS_OWN_DIM
    still = obs.clone()
    still[:, start : start + P.OBS_CURRENT_DIM] = obs.new_tensor((0.0, 0.0, 1.0))
    return still


class TeacherPolicy:
    def __init__(self, base: PPO, cfg: TeacherConfig):
        self.base, self.cfg = base, cfg

    def predict(self, obs, deterministic: bool = True):
        batch = torch.as_tensor(obs, dtype=torch.float32).reshape(-1, P.OBS_DIM)
        with torch.no_grad():
            base = actor(self.base, without_current(batch)).clamp(-1.0, 1.0)
        action = teacher_actions(batch, base, self.cfg).numpy()
        return (action[0] if obs.ndim == 1 else action), None


def choose_overtaking(base: PPO, teacher: TeacherConfig, seeds: list[P.ScenarioSeed]) -> list[TeacherConfig]:
    """Per seed, the portfolio config that arrives safely, turns clearly, then scores highest on R13."""
    configs = [replace(teacher, **override) for override in OVERTAKING_PORTFOLIO]
    best: dict[str, tuple] = {}
    for cfg in configs:
        episodes = rollout_episodes_sequential(
            TeacherPolicy(base, cfg), seeds, mode="avoid", goal_hold_sec=C.GOAL_HOLD_SEC,
            max_episode_steps=C.MAX_EPISODE_STEPS, current_enabled=False, plant_jitter=False,
            nominal_plant=C.NOMINAL_PLANT, collect_trace=True, collect_breakdown=False,
        )
        result = aggregate_eval_metrics(
            episodes, seeds, "avoid", eval_seed_list_count=len(seeds), train_scenario_count=len(seeds),
            plant_jitter=False, current_enabled=False, nominal_plant=C.NOMINAL_PLANT,
            collect_traces=True, colregs_enabled=True,
        )
        for trace in result.traces:
            encounters = [e for e in trace["colregs"]["encounters"] if e["rule_id"] == "R13/16"]
            rank = (
                bool(trace["success"]) and not any(e["collision"] for e in encounters),
                -sum(e["breakdown"]["unclear_turn"] for e in encounters),
                sum(min(e["safety_S"], 50.0) for e in encounters),
            )
            name = trace["scenario_name"]
            if name not in best or rank > best[name][0]:
                best[name] = (rank, cfg)
    ranks = [rank for rank, _ in best.values()]
    print(
        f"overtaking search: {len(seeds)} seeds, {sum(r[0] for r in ranks)} arrive safely, "
        f"{sum(r[1] < 0 for r in ranks)} unclear, mean R13 {2 * sum(r[2] for r in ranks) / len(ranks):.1f}",
        flush=True,
    )
    return [best[seed.name][1] for seed in seeds]


def widen_actor(model: PPO, width: int) -> None:
    """Swap in a freshly initialised wider actor, keeping the critic weights."""
    old = model.policy
    model.policy_kwargs = {**model.policy_kwargs, "net_arch": {"pi": [width, width], "vf": old.net_arch["vf"]}}
    model.policy = model.policy_class(
        model.observation_space, model.action_space, model.lr_schedule, **model.policy_kwargs,
    ).to(model.device)
    critic = {k: v for k, v in old.state_dict().items() if "value" in k}
    model.policy.load_state_dict(critic, strict=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=ROOT / "models/colregs/model.zip")
    parser.add_argument("--teacher", type=json.loads, default={}, help="TeacherConfig overrides as JSON")
    parser.add_argument("--iterations", type=int, default=250)
    parser.add_argument("--n-envs", type=int, default=512)
    parser.add_argument("--seed", type=int, default=28)
    parser.add_argument("--current", action="store_true", help="distill under random water current")
    parser.add_argument("--current-fraction", type=float, default=1.0, help="share of episodes with a current")
    parser.add_argument("--width", type=int, default=None, help="replace the actor with two layers this wide")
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
    if args.width is not None:
        widen_actor(student, args.width)
    seeds = train_seeds_for_mode("avoid")
    overtaking = [s for s in seeds if s.category == "traffic/overtaking"]
    chosen = dict(zip(
        (s.name for s in overtaking),
        choose_overtaking(PPO.load(str(args.checkpoint), device="cpu"), teacher, overtaking),
    ))
    bank = seeds + overtaking * (OVERTAKING_REPEATS - 1)
    configs = list(dict.fromkeys([teacher, *chosen.values()]))
    config_of_seed = torch.tensor([configs.index(chosen.get(s.name, teacher)) for s in bank], device="cuda")
    env = BatchedBoatSim(
        BatchedBoatSimConfig(
            mode="avoid",
            n_envs=args.n_envs,
            train_seeds=bank,
            dynamics_jitter=False,
            current_enabled=args.current,
            current_fraction=args.current_fraction,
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
                base_action = actor(base, without_current(obs)).clamp(-1.0, 1.0)
                labels = torch.stack([teacher_actions(obs, base_action, cfg) for cfg in configs])
                label = labels[config_of_seed[env.bank_index], torch.arange(len(obs), device="cuda")]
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
            error = actor(student, buffer_obs[index]) - buffer_act[index]
            # The heading residual is an angle: +1 and -1 are the same command.
            heading_error = 2.0 * (1.0 - torch.cos(math.pi * error[:, 0])) / math.pi**2
            weighted = buffer_weight[index] * (4.0 * heading_error + 0.25 * error[:, 1] ** 2)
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
                "overtaking_portfolio": OVERTAKING_PORTFOLIO,
                "config": {"current_enabled": args.current},
                "current_fraction": args.current_fraction,
                "policy_net_arch": student.policy.net_arch,
            }
            (directory / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
            print(f"iter {iteration} loss {total / updates:.5f} saved {directory.relative_to(P.RUNS_DIR)}", flush=True)


if __name__ == "__main__":
    main()
