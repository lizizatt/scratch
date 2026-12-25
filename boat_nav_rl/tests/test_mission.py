"""NavigationMission controller tests."""

import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
import scenarios as SC
from exercise import ExerciseSession
from mission import NavigationMission, scenario_waypoint_events


class TestNavigationMission(unittest.TestCase):
    def test_legacy_relocate_events(self):
        seed = SC.generate_goal_relocate_scenarios()[0]
        events = scenario_waypoint_events(seed)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].trigger, "start")
        self.assertEqual(events[1].trigger, "delay_sec")

    def test_delay_fires_and_resets_hold(self):
        seed = SC.generate_goal_relocate_scenarios()[0]
        mission = NavigationMission.from_scenario(seed, np.random.default_rng(0), dt_s=P.DT_S)
        self.assertFalse(mission.is_on_final_leg())

        tr = None
        for step in range(1, 50):
            tr = mission.check_scheduled(
                step,
                0.0,
                0.0,
                curr_goal_range=10.0,
                initial_goal_range=10.0,
                goal_range_fn=P.goal_range_xy,
            )
            if tr is not None:
                break
        self.assertIsNotNone(tr)
        assert tr is not None
        self.assertGreater(math.hypot(tr.goal_x, tr.goal_y), 100.0)
        self.assertTrue(mission.is_on_final_leg())

    def test_set_goal_ignores_duplicate(self):
        mission = NavigationMission.single_goal(100.0, 200.0, np.random.default_rng(0))
        tr = mission.set_goal(0.0, 0.0, 100.0, 200.0, 100.0, 200.0, P.goal_range_xy)
        self.assertIsNone(tr)
        tr2 = mission.set_goal(0.0, 0.0, 400.0, 0.0, 100.0, 200.0, P.goal_range_xy)
        self.assertIsNotNone(tr2)
        assert tr2 is not None
        self.assertAlmostEqual(tr2.leg_start_x, 0.0)
        self.assertAlmostEqual(tr2.goal_x, 400.0)
        self.assertEqual(mission.destination(), (400.0, 0.0))

    def test_multi_leg_hold_advance(self):
        seeds = SC.generate_multi_leg_scenarios()
        two_leg = next(s for s in seeds if s.name.startswith("multi_leg_2x"))
        mission = NavigationMission.from_scenario(two_leg, np.random.default_rng(1), dt_s=P.DT_S)
        destination = mission.destination()
        self.assertNotEqual(mission.initial_goal(), destination)
        self.assertEqual(len(mission.pending), 1)
        tr = mission.check_hold_advance(
            0.0,
            0.0,
            in_goal_zone=True,
            goal_hold_steps=30,
            goal_hold_steps_required=30,
            goal_range_fn=P.goal_range_xy,
        )
        self.assertIsNotNone(tr)
        self.assertTrue(mission.is_on_final_leg())
        self.assertEqual(mission.destination(), destination)

    def test_exercise_updates_destination_when_external_goal_changes(self):
        with patch("exercise._load_run_metrics", return_value={}), patch("exercise.load_policy"):
            session = ExerciseSession("test", current_enabled=False)
        self.assertTrue(session.set_goal(25.0, 200.0))
        self.assertEqual(session.mission.destination(), (25.0, 200.0))
        for env in session.vessels:
            self.assertEqual((env.dest_x, env.dest_y), (25.0, 200.0))
            np.testing.assert_array_equal(
                env._last_obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET],
                env._last_obs[P.OBS_DEST_OFFSET:P.OBS_PLANT_OFFSET],
            )

    def test_exercise_rejects_legacy_checkpoint_at_initialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "20261225_120606"
            run_dir.mkdir()
            (run_dir / "metrics.json").write_text("{}", encoding="utf-8")
            (run_dir / "model.zip").touch()
            with patch("exercise.RUNS_DIR", Path(tmp)), patch.dict("exercise._model_cache", clear=True):
                with patch("exercise.PPO.load") as load:
                    load.return_value.observation_space.shape = (89,)
                    with self.assertRaisesRegex(ValueError, r"\(89,\).*schema v7 \(92,\)"):
                        ExerciseSession(run_dir.name)


if __name__ == "__main__":
    unittest.main()
