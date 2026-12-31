"""Tests for slow-vessel checkpoint metadata and Exercise replay."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import exercise
import prepare as P
from rewards import RewardConfig
from scripts.train_slow_vessels import Milestones, weight_intermediate_waypoints


class TestSlowVesselRunMetadata(unittest.TestCase):
    def test_weights_only_intermediate_hold_waypoints(self):
        start = {"goal_x_m": 0, "goal_y_m": 200, "trigger": "start"}
        hold = {"goal_x_m": 500, "goal_y_m": 0, "trigger": "hold_complete"}
        move = dict(hold, trigger="delay_sec")
        single = P.ScenarioSeed("single", "navigate", 1, 0, 0, 0, 0, 0, 200)
        multi = P.ScenarioSeed("multi", "navigate", 2, 0, 0, 0, 0, 0, 200, waypoint_events=[start, hold])
        relocate = P.ScenarioSeed("relocate", "navigate", 3, 0, 0, 0, 0, 0, 200, waypoint_events=[start, move])
        cases = [single, multi, relocate]
        self.assertEqual(weight_intermediate_waypoints(cases, 1), cases)
        self.assertEqual(weight_intermediate_waypoints(cases, 3), cases + [multi, multi])
        self.assertEqual(weight_intermediate_waypoints([], 3), [])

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
