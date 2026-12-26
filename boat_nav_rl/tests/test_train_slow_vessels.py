"""Tests for slow-vessel checkpoint metadata and Exercise replay."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import exercise
from rewards import RewardConfig
from scripts.train_slow_vessels import Milestones


class TestSlowVesselRunMetadata(unittest.TestCase):
    def test_exercise_uses_the_saved_current_and_reward_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs_dir = Path(tmp)
            run_dir = runs_dir / "slow_vessels_test"
            rewards = RewardConfig(w_approach_slow=0.0)
            milestone = Milestones(
                run_dir, {"mode": "navigate"}, 2, 2,
                current_enabled=False, reward_config=rewards,
            )
            milestone.model = Mock(num_timesteps=2)
            with patch("prepare.RUNS_DIR", runs_dir):
                milestone.save_checkpoint(run_dir)

            metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
            self.assertIs(metrics["current_enabled"], False)
            self.assertEqual(metrics["config"]["reward_weights"], rewards.to_weights_dict())
            with patch.object(exercise, "RUNS_DIR", runs_dir), patch.object(exercise, "load_policy"):
                session = exercise.ExerciseSession(run_dir.name)
                overridden = exercise.ExerciseSession(run_dir.name, current_enabled=True)
            self.assertTrue(all(not v.current_enabled for v in session.vessels))
            self.assertTrue(all(v.reward_config.w_approach_slow == 0.0 for v in session.vessels))
            self.assertTrue(all(v.current_enabled for v in overridden.vessels))
            for vessel in session.vessels + overridden.vessels:
                vessel.close()
