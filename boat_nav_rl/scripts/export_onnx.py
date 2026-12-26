#!/usr/bin/env python3
"""Export a trained PPO checkpoint to ONNX plus a metadata sidecar."""

from __future__ import annotations

import argparse
import inspect
import json
import math
import sys
from pathlib import Path

import torch
from stable_baselines3 import PPO

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import motorsailing as M
import prepare as P
import sailing as S
from motorsailing_train import CHECKPOINT_NAME as MOTORSAILING_CHECKPOINT_NAME
from sailing_train import CHECKPOINT_NAME as SAILING_CHECKPOINT_NAME

RUNS_DIR = ROOT / "runs"


class _OnnxPolicy(torch.nn.Module):
    """Adds the observed goal bearing so the graph outputs absolute heading / pi."""

    def __init__(self, policy: torch.nn.Module) -> None:
        super().__init__()
        self.policy = policy

    def forward(self, obs: torch.Tensor) -> torch.Tensor:
        action = self.policy.get_distribution(obs).mode().clamp(-1.0, 1.0)
        # Without a goal both terms are zero, and the exported atan2(0, 0) is NaN.
        goal_bearing = torch.atan2(
            obs[:, P.OBS_GOAL_OFFSET],
            obs[:, P.OBS_GOAL_OFFSET + 1] + (1.0 - obs[:, P.OBS_HAS_GOAL_OFFSET]),
        )
        turns = goal_bearing / math.pi + action[:, 0]
        heading = turns - 2.0 * torch.floor((turns + 1.0) / 2.0)
        return torch.stack([heading, action[:, 1]], dim=1)


class _SailingOnnxPolicy(torch.nn.Module):
    """Sailing actions -> absolute heading / pi and speed setpoint in [-1, 1]."""

    def __init__(self, policy: torch.nn.Module) -> None:
        super().__init__()
        self.policy = policy

    def forward(self, obs: torch.Tensor) -> torch.Tensor:
        action = self.policy.get_distribution(obs).mode().clamp(-1.0, 1.0)
        heading, speed, _ = S.action_to_setpoints(obs, action)
        speed_action = 2.0 * (speed - P.V_MIN_MPS) / (S.SPEED_SCALE_MPS - P.V_MIN_MPS) - 1.0
        return torch.stack([heading / math.pi, speed_action], dim=1)


class _MotorsailingOnnxPolicy(_SailingOnnxPolicy):
    """Sailing-format setpoints plus motor throttle in [0, 1]."""

    def forward(self, obs: torch.Tensor) -> torch.Tensor:
        action = self.policy.get_distribution(obs).mode().clamp(-1.0, 1.0)
        heading, speed, _, throttle = M.action_to_setpoints(obs, action)
        speed_action = 2.0 * (speed - P.V_MIN_MPS) / (P.V_MAX_MPS - P.V_MIN_MPS) - 1.0
        return torch.stack([heading / math.pi, speed_action, throttle], dim=1)


def export_onnx(run_id: str, output_path: Path) -> Path:
    run_dir = RUNS_DIR / run_id
    ckpt = next(
        (run_dir / name for name in (MOTORSAILING_CHECKPOINT_NAME, SAILING_CHECKPOINT_NAME)
         if (run_dir / f"{name}.zip").exists()),
        run_dir / "model",
    )
    if not (ckpt.with_suffix(".zip").exists() or ckpt.exists()):
        raise FileNotFoundError(f"No checkpoint for run {run_id}")

    model = PPO.load(str(ckpt), device="cpu")
    motorsailing = ckpt.name == MOTORSAILING_CHECKPOINT_NAME
    sailing = not motorsailing and (
        ckpt.name == SAILING_CHECKPOINT_NAME or model.observation_space.shape == (S.SAILING_OBS_DIM,)
    )
    if motorsailing:
        obs_dim, schema, action_dim = M.MOTORSAILING_OBS_DIM, M.MOTORSAILING_SCHEMA_VERSION, M.MOTORSAILING_ACTION_DIM
        wrapper = _MotorsailingOnnxPolicy
    elif sailing:
        obs_dim, schema, action_dim = S.SAILING_OBS_DIM, S.SAILING_SCHEMA_VERSION, 2
        wrapper = _SailingOnnxPolicy
    else:
        obs_dim, schema, action_dim = P.OBS_DIM, P.OBS_SCHEMA_VERSION, 2
        wrapper = _OnnxPolicy
    if model.observation_space.shape != (obs_dim,):
        mode = "motorsailing " if motorsailing else "sailing " if sailing else ""
        raise ValueError(
            f"Checkpoint observation shape {model.observation_space.shape} does not match "
            f"{mode}schema v{schema} ({obs_dim},)"
        )
    if model.action_space.shape != (action_dim,):
        raise ValueError(f"Checkpoint action shape {model.action_space.shape} does not match ({action_dim},)")
    onnxable = wrapper(model.policy)
    onnxable.eval()
    dummy = torch.zeros(1, obs_dim, dtype=torch.float32)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    export_options = {}
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_options["dynamo"] = False
    torch.onnx.export(
        onnxable,
        dummy,
        str(output_path),
        input_names=["obs"],
        output_names=["action"],
        dynamic_axes={"obs": {0: "batch"}, "action": {0: "batch"}},
        opset_version=17,
        **export_options,
    )

    meta_path = output_path.with_suffix(".metadata.json")
    meta = {
        "obs_schema_version": schema,
        "obs_dim": obs_dim,
        "action_dim": action_dim,
        "action_space": "box[-1,1] -> absolute heading/pi (0 = north, +CW), speed v_min..v_max",
        "v_min_mps": P.V_MIN_MPS,
        "v_max_mps": S.SPEED_SCALE_MPS if sailing else P.V_MAX_MPS,
        "run_id": run_id,
    }
    metrics_path = run_dir / "metrics.json"
    if motorsailing:
        meta["training_mode"] = "motorsailing"
        meta["action_space"] += ", motor throttle in [0,1]"
    elif sailing:
        meta["training_mode"] = "sailing"
    elif metrics_path.exists():
        meta["training_mode"] = json.loads(metrics_path.read_text(encoding="utf-8")).get("mode")
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Export boat_nav_rl PPO checkpoint to ONNX")
    parser.add_argument("run_id", help="Run id under runs/")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output .onnx path (default: runs/<run_id>/policy.onnx)",
    )
    args = parser.parse_args()
    out = args.output or (RUNS_DIR / args.run_id / "policy.onnx")
    path = export_onnx(args.run_id, out)
    print(f"[onnx] wrote {path}")
    print(f"[onnx] metadata {path.with_suffix('.metadata.json')}")


if __name__ == "__main__":
    main()
