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
        promoted = PPO.load(checkpoint, device="cpu")
        model = PPO(
            SlowHullPolicy, BoatNavEnv(current_enabled=False), device="cpu", n_steps=4, batch_size=4,
            policy_kwargs=dict(promoted.policy_kwargs, freeze_adapted=True),
        )
        model.policy.initialize_from(promoted.policy)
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

    def test_freighter_refinement_warm_starts_without_changing_faster_actors(self):
        env = BoatNavEnv(current_enabled=False)
        kwargs = {"n_steps": 4, "batch_size": 4, "device": "cpu"}
        arch = {"net_arch": {"pi": [8], "vf": [8]}, "refine_jitter": True}
        baseline = PPO(SlowHullPolicy, env, policy_kwargs=arch, **kwargs)
        refined = PPO(
            SlowHullPolicy, env, policy_kwargs=dict(arch, refine_freighter=True, freeze_adapted=False), **kwargs,
        )
        refined.policy.initialize_from(baseline.policy)

        yaws = [3.5, 4.5, 6.0, 9.0, 15.0, 22.0, 45.0]
        rows = torch.zeros(len(yaws), P.OBS_DIM)
        for row, yaw in zip(rows, yaws):
            row[P.OBS_PLANT_OFFSET:] = torch.as_tensor(P.encode_plant_obs(12, 15, np.radians(yaw)))
        with torch.no_grad():
            initial = refined.policy.get_distribution(rows).mode()
            torch.testing.assert_close(initial, baseline.policy.get_distribution(rows).mode(), atol=0, rtol=0)
            refined.policy.action_net.freighter[-1].bias.add_(0.2)
            changed = refined.policy.get_distribution(rows).mode()
        torch.testing.assert_close(changed[[0, 4, 5, 6]], initial[[0, 4, 5, 6]], atol=0, rtol=0)
        torch.testing.assert_close(changed[2] - initial[2], torch.full((2,), 0.2))
        self.assertTrue(((changed[[1, 3]] - initial[[1, 3]]) > 0).all())
        self.assertFalse(any(p.requires_grad for p in refined.policy.action_net.reference.parameters()))

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "refined.zip"
            refined.save(path)
            restored = PPO.load(path, device="cpu")
            self.assertTrue(restored.policy.refine_freighter)
            torch.testing.assert_close(restored.policy.get_distribution(rows).mode(), changed, atol=0, rtol=0)

    def test_approach_assist_only_recovers_aligned_slow_hulls_in_clear_water(self):
        env = BoatNavEnv(current_enabled=False)
        policy = PPO(
            SlowHullPolicy, env, device="cpu", n_steps=4, batch_size=4,
            policy_kwargs={"net_arch": {"pi": [8], "vf": [8]}, "refine_jitter": True,
                           "refine_freighter": True, "arrival_assist": True},
        ).policy
        obs = torch.zeros(7, P.OBS_DIM)
        obs[:, P.OBS_GOAL_OFFSET + 1] = 1.0
        obs[:, P.OBS_GOAL_OFFSET + 2] = 100 / P.RANGE_SCALE_M
        obs[:, P.OBS_HAS_GOAL_OFFSET] = 1.0
        obs[:, P.OBS_PLANT_OFFSET + 2] = -0.5
        obs[1, 0] = 1.0
        obs[2, P.OBS_HAS_GOAL_OFFSET] = 0.0
        obs[3, P.OBS_MASK_OFFSET] = 1.0
        obs[4, P.OBS_PLANT_OFFSET + 2] = 0.0
        obs[5, P.OBS_GOAL_OFFSET + 2] = 10 / P.RANGE_SCALE_M
        obs[6, P.OBS_GOAL_OFFSET + 2] = 49 / P.RANGE_SCALE_M
        action = torch.tensor([[0.5, -1.0]]).expand(len(obs), 2)
        log_yaw = obs[:, P.OBS_PLANT_OFFSET + 2:P.OBS_PLANT_OFFSET + 3]
        assisted = policy.action_net._assist_approach(obs, action, log_yaw)
        torch.testing.assert_close(assisted[0], torch.tensor([0.0, 2 * 5.0 / P.V_MAX_MPS - 1.0]))
        torch.testing.assert_close(assisted[1], torch.tensor([0.0, -1.0]))
        torch.testing.assert_close(assisted[2:], action[2:], atol=0, rtol=0)
