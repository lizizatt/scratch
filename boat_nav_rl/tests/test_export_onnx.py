import importlib.util
import json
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
        observations = np.stack([obs, np.zeros(P.OBS_DIM, dtype=np.float32)])
        expected, _ = model.predict(observations, deterministic=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir = tmp_path / "test-run"
            run_dir.mkdir()
            model.save(run_dir / "model")
            with patch.object(export_onnx, "RUNS_DIR", tmp_path):
                output = export_onnx.export_onnx(run_dir.name, run_dir / "policy.onnx")
            onnx.checker.check_model(str(output))
            meta = json.loads(output.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["obs_schema_version"], 6)
            self.assertEqual(meta["obs_dim"], 89)
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 1
            session = onnxruntime.InferenceSession(
                str(output), sess_options=options, providers=["CPUExecutionProvider"],
            )
            self.assertEqual(session.get_inputs()[0].shape, ["batch", 89])
            self.assertEqual(session.get_outputs()[0].shape, ["batch", 2])
            actual, = session.run(["action"], {"obs": observations})
            np.testing.assert_allclose(actual, expected, rtol=1e-5, atol=1e-6)
            single, = session.run(["action"], {"obs": observations[:1]})
            np.testing.assert_allclose(single, expected[:1], rtol=1e-5, atol=1e-6)

    def test_rejects_legacy_observation_width(self):
        from gymnasium import spaces

        env = BoatNavEnv()
        env.observation_space = spaces.Box(-np.inf, np.inf, shape=(85,), dtype=np.float32)
        model = PPO("MlpPolicy", env, n_steps=4, batch_size=4, device="cpu")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            run_dir = tmp_path / "legacy"
            run_dir.mkdir()
            model.save(run_dir / "model")
            with patch.object(export_onnx, "RUNS_DIR", tmp_path):
                with self.assertRaisesRegex(ValueError, "does not match schema v6"):
                    export_onnx.export_onnx(run_dir.name, run_dir / "policy.onnx")
