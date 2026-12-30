"""Anchored COLREGs PPO polish and wider distilled actors."""

import sys
import tempfile
import unittest
from pathlib import Path

import torch
from stable_baselines3 import PPO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from batched_boat_vecenv import BatchedBoatVecEnv
from distill_colregs_clear_turn import widen_actor
from sim_torch import BatchedBoatSimConfig
from train_colregs_clear_turn import Anchor


class TestColregsAnchor(unittest.TestCase):
    def setUp(self):
        self.env = BatchedBoatVecEnv(BatchedBoatSimConfig(mode="avoid", n_envs=4), device="cpu", seed=0)
        self.addCleanup(self.env.close)

    def _model(self, seed):
        return PPO(
            "MlpPolicy", self.env, n_steps=16, batch_size=16, n_epochs=4,
            learning_rate=3e-3, seed=seed, device="cpu",
        )

    def test_anchor_pulls_the_actor_toward_the_frozen_policy(self):
        anchor, model = self._model(1), self._model(2)
        obs = torch.as_tensor(self.env.reset())

        def gap():
            with torch.no_grad():
                return float((model.policy._predict(obs, True) - anchor.policy._predict(obs, True)).abs().mean())

        with torch.no_grad():
            anchor.policy.action_net.bias += 0.5
        with tempfile.TemporaryDirectory() as tmp:
            anchor.save(Path(tmp) / "model")
            before = gap()
            step = model.policy.optimizer.step
            model.learn(total_timesteps=256, callback=Anchor(Path(tmp) / "model", weight=1e4, batch=16))
        self.assertLess(gap(), 0.5 * before)
        self.assertEqual(model.policy.optimizer.step, step)

    def test_widen_actor_keeps_the_critic(self):
        model = self._model(0)
        obs = torch.as_tensor(self.env.reset())
        with torch.no_grad():
            value = model.policy.predict_values(obs)
        widen_actor(model, 128)
        self.assertEqual(model.policy.mlp_extractor.policy_net[0].out_features, 128)
        with torch.no_grad():
            torch.testing.assert_close(model.policy.predict_values(obs), value)


if __name__ == "__main__":
    unittest.main()
