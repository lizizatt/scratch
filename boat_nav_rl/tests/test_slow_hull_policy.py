import tempfile
import unittest
from pathlib import Path

import numpy as np
import torch
from stable_baselines3 import PPO

import prepare as P
from env import BoatNavEnv
from scripts.train_slow_vessels import enable_cargo_updates
from slow_hull_policy import SlowHullPolicy


class TestSlowHullPolicy(unittest.TestCase):
    def test_warm_start_rehearsal_and_checkpoint_round_trip(self):
        env = BoatNavEnv(current_enabled=False)
        kwargs = {"n_steps": 4, "batch_size": 4, "device": "cpu",
                  "policy_kwargs": {"net_arch": {"pi": [8], "vf": [8]}}}
        baseline = PPO("MlpPolicy", env, **kwargs)
        cargo = PPO("MlpPolicy", env, **kwargs)
        protected = PPO(SlowHullPolicy, env, **kwargs)
        protected.policy.initialize_from(baseline.policy)
        cargo.policy.load_state_dict(baseline.policy.state_dict())
        obs, _ = env.reset(seed=42)
        rows = []
        for params in P.VESSEL_CLASS_PLANTS.values():
            plant = P.plant_from_dict(params)
            row = obs.copy()
            row[P.OBS_PLANT_OFFSET:] = P.encode_plant_obs(
                plant.tau_heading_s, plant.tau_speed_s, plant.max_yaw_rate_rps,
            )
            rows.append(row)
        intermediate = rows[0].copy()
        intermediate[P.OBS_PLANT_OFFSET + 2] = P.encode_plant_obs(12.0, 15.0, np.radians(5.0))[2]
        rows.append(intermediate)
        rows = np.stack(rows)
        with torch.no_grad():
            base = baseline.policy.get_distribution(torch.from_numpy(rows)).mode().clone()
            initial = protected.policy.get_distribution(torch.from_numpy(rows)).mode()
            torch.testing.assert_close(initial, base, atol=0, rtol=0)
            cargo.policy.action_net.bias.add_(0.2)
            protected.policy.initialize_from(baseline.policy, cargo.policy)
            changed = protected.policy.get_distribution(torch.from_numpy(rows)).mode().clone()
        self.assertFalse(any(p.requires_grad for p in protected.policy.action_net.reference.parameters()))
        torch.testing.assert_close(changed[0] - base[0], torch.full((2,), 0.2))
        torch.testing.assert_close(changed[1:5], base[1:5], atol=0, rtol=0)
        self.assertTrue(((changed[-1] > base[-1]) & (changed[-1] < base[-1] + 0.2)).all())
        jitter = PPO(
            SlowHullPolicy, env, **(kwargs | {
                "policy_kwargs": kwargs["policy_kwargs"] | {"refine_jitter": True},
            }),
        )
        jitter.policy.initialize_from(protected.policy)
        self.assertFalse(any(p.requires_grad for p in jitter.policy.action_net.adapted.parameters()))
        with torch.no_grad():
            initial_jitter = jitter.policy.get_distribution(torch.from_numpy(rows)).mode()
            torch.testing.assert_close(initial_jitter, changed, atol=0, rtol=0)
            jitter.policy.action_net.jitter[-1].bias.add_(0.2)
            changed_jitter = jitter.policy.get_distribution(torch.from_numpy(rows)).mode()
        torch.testing.assert_close(changed_jitter[:-1], changed[:-1], atol=0, rtol=0)
        self.assertTrue((changed_jitter[-1] > changed[-1]).all())
        expected, _ = jitter.predict(rows, deterministic=True)
        with tempfile.TemporaryDirectory() as temp:
            model_path = Path(temp) / "model.zip"
            jitter.save(model_path)
            restored = PPO.load(model_path, device="cpu")
            actual, _ = restored.predict(rows, deterministic=True)
            np.testing.assert_array_equal(actual, expected)

    def test_resume_promoted_checkpoint_updates_cargo_and_round_trips(self):
        checkpoint = Path(__file__).resolve().parents[1] / "models/vessels/model.zip"
        model = PPO.load(checkpoint, device="cpu")
        policy = model.policy
        self.assertIsInstance(policy, SlowHullPolicy)
        self.assertTrue(policy.refine_jitter)
        self.assertTrue(policy.freeze_adapted)
        self.assertFalse(any(p.requires_grad for p in policy.action_net.adapted.parameters()))

        rows = torch.zeros(len(P.VESSEL_CLASS_PLANTS), P.OBS_DIM)
        for row, params in zip(rows, P.VESSEL_CLASS_PLANTS.values()):
            plant = P.plant_from_dict(params)
            row[P.OBS_PLANT_OFFSET:] = torch.as_tensor(P.encode_plant_obs(
                plant.tau_heading_s, plant.tau_speed_s, plant.max_yaw_rate_rps,
            ))
        cargo = list(P.VESSEL_CLASS_PLANTS).index("cargo_ship")
        faster = [i for i in range(len(rows)) if i != cargo]
        before = policy.get_distribution(rows).mode().detach()

        enable_cargo_updates(model, lambda _: 1e-4)
        self.assertTrue(all(p.requires_grad for p in policy.action_net.adapted.parameters()))
        self.assertFalse(any(p.requires_grad for p in policy.action_net.reference.parameters()))
        policy.optimizer.zero_grad()
        policy.get_distribution(rows).mode()[cargo].sum().backward()
        policy.optimizer.step()
        after = policy.get_distribution(rows).mode().detach()
        self.assertFalse(torch.equal(after[cargo], before[cargo]))
        torch.testing.assert_close(after[faster], before[faster], atol=0, rtol=0)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "model.zip"
            model.save(path)
            restored = PPO.load(path, device="cpu")
            self.assertFalse(restored.policy.freeze_adapted)
            self.assertTrue(all(p.requires_grad for p in restored.policy.action_net.adapted.parameters()))
            torch.testing.assert_close(restored.policy.get_distribution(rows).mode(), after, atol=0, rtol=0)
