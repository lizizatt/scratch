import importlib.util
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from stable_baselines3 import PPO

import prepare as P
from env import BoatNavEnv
from scripts import export_onnx


@unittest.skipUnless(
    all(importlib.util.find_spec(name) for name in ("onnx", "onnxruntime")),
    "ONNX export verification requires onnx and onnxruntime",
)
class TestExportOnnx(unittest.TestCase):
    def test_schema_and_deterministic_runtime_parity(self):
        import onnx
        import onnxruntime

        env = BoatNavEnv(current_enabled=False)
        model = PPO("MlpPolicy", env, n_steps=4, batch_size=4, device="cpu", seed=0,
                    policy_kwargs={"net_arch": [8]})
        with torch.no_grad():
            model.policy.action_net.bias[1] = 2.0
        obs, _ = env.reset(seed=0)
        observations = [obs, np.zeros(P.OBS_DIM, dtype=np.float32)]
        cargo = P.plant_from_dict(P.PLANT_CARGO_SHIP)
        conditioned = obs.copy()
        conditioned[P.OBS_PLANT_OFFSET:] = P.encode_plant_obs(
            cargo.tau_heading_s, cargo.tau_speed_s, cargo.max_yaw_rate_rps,
        )
        observations.append(conditioned)
        # Goal bearings on both sides of the +-pi seam.
        for bearing_deg in (90.0, 179.0, -179.0, -90.0):
            rotated = obs.copy()
            rotated[P.OBS_GOAL_OFFSET] = np.sin(np.radians(bearing_deg))
            rotated[P.OBS_GOAL_OFFSET + 1] = np.cos(np.radians(bearing_deg))
            observations.append(rotated)
        observations = np.stack(observations)
        actions, _ = model.predict(observations, deterministic=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir = tmp_path / "test-run"
            run_dir.mkdir()
            model.save(run_dir / "model")
            with patch.object(export_onnx, "RUNS_DIR", tmp_path):
                output = export_onnx.export_onnx(run_dir.name, run_dir / "policy.onnx")
            onnx.checker.check_model(str(output))
            meta = json.loads(output.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["obs_schema_version"], 7)
            self.assertEqual(meta["obs_dim"], 92)
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 1
            session = onnxruntime.InferenceSession(
                str(output), sess_options=options, providers=["CPUExecutionProvider"],
            )
            self.assertEqual(session.get_inputs()[0].shape, ["batch", 92])
            self.assertEqual(session.get_outputs()[0].shape, ["batch", 2])
            actual, = session.run(["action"], {"obs": observations})
            self.assertTrue(np.all(np.abs(actual) <= 1.0))
            for row, action, exported in zip(observations, actions, actual):
                bearing = math.atan2(row[P.OBS_GOAL_OFFSET], row[P.OBS_GOAL_OFFSET + 1])
                heading, speed = P.action_to_command(action, bearing)
                onnx_heading, onnx_speed = P.action_to_command(exported)
                self.assertAlmostEqual(P.wrap_angle(onnx_heading - heading), 0.0, places=5)
                self.assertAlmostEqual(onnx_speed, speed, places=5)
            single, = session.run(["action"], {"obs": observations[:1]})
            np.testing.assert_allclose(single, actual[:1], rtol=1e-5, atol=1e-6)

    def test_rejects_legacy_observation_width(self):
        from gymnasium import spaces

        env = BoatNavEnv()
        env.observation_space = spaces.Box(-np.inf, np.inf, shape=(89,), dtype=np.float32)
        model = PPO("MlpPolicy", env, n_steps=4, batch_size=4, device="cpu")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir = tmp_path / "legacy"
            run_dir.mkdir()
            model.save(run_dir / "model")
            with patch.object(export_onnx, "RUNS_DIR", tmp_path):
                with self.assertRaisesRegex(ValueError, "does not match schema v7"):
                    export_onnx.export_onnx(run_dir.name, run_dir / "policy.onnx")
