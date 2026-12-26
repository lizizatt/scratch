"""COLREGS geometry, safety, and trace evaluation tests."""

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
from colregs.config import ColregsConfig, SafetyCombineMode, load_config
from colregs.entry import assign_rule_from_category, assign_rule_from_pose
from colregs.frame_series import frame_score_series
from colregs.geometry import Pose, pose_at, pose_from_track_at_cpa
from colregs.evaluate import evaluate_contact_encounter, evaluate_episode, evaluate_trace, rollup_episodes
from colregs.live import live_status_for_step
from colregs.safety import analyze_safety, safety_range_score


class TestColregsGeometry(unittest.TestCase):
    def test_pose_conventions_fig2(self):
        # Own at origin heading north; contact east on parallel northbound track
        p_parallel = pose_at(0, 0, 0.0, 100, 0, 0.0)
        self.assertAlmostEqual(p_parallel.beta_deg, 90.0, delta=0.5)
        self.assertAlmostEqual(abs(p_parallel.alpha_deg), 90.0, delta=0.5)

        # Contact ahead on same track
        p_ahead = pose_at(0, 0, 0.0, 0, 200, 0.0)
        self.assertAlmostEqual(p_ahead.beta_deg, 0.0, delta=0.5)

    def test_pose_from_track_finds_cpa_step(self):
        steps = []
        for t in range(5):
            steps.append(
                {
                    "t": t,
                    "own": {"x": 0.0, "y": float(t * 10), "heading": 0.0, "speed": 4.0},
                    "contacts": [
                        {
                            "x": 50.0,
                            "y": float(t * 10),
                            "cog": -math.pi / 2,
                            "sog": 4.0,
                            "radius_m": 15.0,
                            "vessel_class": "workboat",
                        }
                    ],
                }
            )
        pose, r_cpa, tcpa, idx = pose_from_track_at_cpa(steps, 0)
        self.assertIsNotNone(pose)
        self.assertLess(r_cpa, 60.0)
        self.assertGreaterEqual(idx, 0)


class TestColregsSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = load_config()

    def test_range_score_anchors(self):
        r_col = self.cfg.R_col_m(15.0, 15.0)
        self.assertAlmostEqual(
            safety_range_score(self.cfg.R_pref_m, self.cfg, contact_radius_m=15.0, own_radius_m=15.0),
            100.0,
        )
        self.assertAlmostEqual(
            safety_range_score(r_col, self.cfg, contact_radius_m=15.0, own_radius_m=15.0),
            self.cfg.S_Rcol,
        )

    def test_bow_aspect_lower_pose_score_than_beam(self):
        cfg = ColregsConfig(safety_combine_mode=SafetyCombineMode.POSE_ONLY)
        bow = analyze_safety(200.0, Pose(alpha_deg=0.0, beta_deg=0.0), cfg, contact_radius_m=15.0, own_radius_m=15.0)
        beam = analyze_safety(200.0, Pose(alpha_deg=90.0, beta_deg=90.0), cfg, contact_radius_m=15.0, own_radius_m=15.0)
        self.assertLess(bow, beam)

    def test_multiplicative_mode(self):
        cfg = ColregsConfig(safety_combine_mode=SafetyCombineMode.MULTIPLICATIVE)
        s = analyze_safety(
            self.cfg.R_pref_m,
            Pose(alpha_deg=90.0, beta_deg=90.0),
            cfg,
            contact_radius_m=15.0,
            own_radius_m=15.0,
        )
        self.assertAlmostEqual(s, 100.0, delta=0.1)


class TestColregsEntry(unittest.TestCase):
    def test_category_maps_head_on(self):
        rule = assign_rule_from_category("traffic/base_t_head_on")
        self.assertIsNotNone(rule)
        assert rule is not None
        self.assertEqual(rule.rule_id, "R14")

    def test_pose_entry_crossing_give_way(self):
        cfg = load_config()
        rule = assign_rule_from_pose(Pose(alpha_deg=5.0, beta_deg=45.0), cfg)
        self.assertEqual(rule.rule_id, "R15/16")

    def test_category_crossing_roles_and_geometry_fallback(self):
        for kind, rule_id, role in (
            ("crossing_port", "R15/17", "stand_on"),
            ("crossing_stbd", "R15/16", "give_way"),
        ):
            with self.subTest(kind=kind):
                rule = assign_rule_from_category(f"traffic/base_t_{kind}")
                self.assertEqual((rule.rule_id, rule.own_role), (rule_id, role))
        for kind in ("multi_2", "high_conflict", "close_quarters"):
            with self.subTest(kind=kind):
                self.assertIsNone(assign_rule_from_category(f"traffic/base_t_{kind}"))


class TestColregsEvaluateTrace(unittest.TestCase):
    @staticmethod
    def _step(t, *contacts, heading_deg=0.0, speed=4.0):
        return {
            "t": t,
            "own": {"x": 0.0, "y": 0.0, "heading": math.radians(heading_deg), "speed": speed},
            "contacts": [
                {"x": x, "y": y, "cog": math.radians(cog), "sog": sog}
                for x, y, cog, sog in contacts
            ],
        }

    def _evaluate(self, category, *steps):
        cfg = ColregsConfig(safety_combine_mode=SafetyCombineMode.RANGE_ONLY)
        return evaluate_contact_encounter(steps, 0, cfg, scenario_category=f"traffic/base_t_{category}")

    def test_clear_turn_wraps_headings_and_stops_at_cpa(self):
        result = self._evaluate(
            "head_on",
            self._step(0, (0, 400, 180, 4), heading_deg=179),
            self._step(1, (0, 300, 180, 4), heading_deg=-178),
            self._step(2, (0, 200, 180, 4), heading_deg=-171),
            self._step(3, (0, 300, 180, 4), heading_deg=90),
        )
        self.assertEqual(result.t_cpa_step, 2)
        self.assertAlmostEqual(result.breakdown["max_heading_change_deg"], 10.0)
        self.assertAlmostEqual(result.breakdown["cumulative_heading_sweep_deg"], 10.0)
        self.assertAlmostEqual(result.breakdown["path_turn_ratio"], 1.0)
        self.assertEqual(result.breakdown["unclear_turn"], 0.0)

    def test_unclear_turn_thresholds(self):
        for headings, max_change, sweep, lacks_clear, meanders in (
            ([0, 0], 0, 0, 1, 0),
            ([0, 4], 4, 4, 1, 0),
            ([0, 5], 5, 5, 0, 0),
            ([0, 10, 0], 10, 20, 0, 1),
            ([0, 65], 65, 65, 0, 1),
            ([0, 4, 0], 4, 8, 1, 1),
        ):
            with self.subTest(headings=headings):
                steps = [
                    self._step(i, (0, 400 - 100 * i, 180, 4), heading_deg=heading)
                    for i, heading in enumerate(headings)
                ]
                result = self._evaluate("crossing_stbd", *steps)
                self.assertAlmostEqual(result.breakdown["max_heading_change_deg"], max_change)
                self.assertAlmostEqual(result.breakdown["cumulative_heading_sweep_deg"], sweep)
                self.assertAlmostEqual(result.breakdown["path_turn_ratio"], sweep / max(max_change, 1e-6))
                self.assertEqual(result.breakdown["lacks_clear_turn"], lacks_clear)
                self.assertEqual(result.breakdown["meanders_wide"], meanders)
                self.assertEqual(result.breakdown["unclear_turn"], int(lacks_clear or meanders))

    def test_clear_turn_rollups_weight_each_give_way_encounter(self):
        no_turn = evaluate_episode({
            "scenario_category": "traffic/crossing_stbd",
            "steps": [self._step(0, (100, 400, -90, 4), (100, 500, -90, 4))],
        })
        clear_turn = evaluate_episode({
            "scenario_category": "traffic/overtaking",
            "steps": [
                self._step(0, (0, 400, 0, 2)),
                self._step(1, (0, 300, 0, 2), heading_deg=10),
            ],
        })
        stand_on = evaluate_episode({
            "scenario_category": "traffic/crossing_port",
            "steps": [self._step(0, (-100, 400, 90, 4))],
        })
        self.assertEqual(no_turn["colregs_give_way_encounters"], 2)
        self.assertEqual(no_turn["colregs_unclear_turn_rate"], 1.0)
        self.assertEqual(clear_turn["colregs_clear_turn_rate"], 1.0)
        self.assertNotIn("unclear_turn", stand_on["encounters"][0]["breakdown"])
        for empty in (stand_on, evaluate_episode({}), rollup_episodes([])):
            self.assertEqual(empty["colregs_give_way_encounters"], 0)
            self.assertIsNone(empty["colregs_unclear_turn_rate"])
            self.assertIsNone(empty["colregs_no_clear_turn_rate"])
            self.assertIsNone(empty["colregs_wide_meander_rate"])
            self.assertIsNone(empty["colregs_clear_turn_rate"])
        combined = rollup_episodes([no_turn, clear_turn, stand_on])
        self.assertEqual(combined["colregs_give_way_encounters"], 3)
        self.assertEqual(combined["colregs_unclear_turn_rate"], 0.6667)
        self.assertEqual(combined["colregs_no_clear_turn_rate"], 0.6667)
        self.assertEqual(combined["colregs_wide_meander_rate"], 0.0)
        self.assertEqual(combined["colregs_clear_turn_rate"], 0.3333)

    def test_head_on_scores_port_to_port_above_starboard_to_starboard(self):
        initial = self._step(0, (0, 400, 180, 4))
        starboard_turn = self._step(1, (-200, 0, 180, 4), heading_deg=25)
        port_turn = self._step(1, (200, 0, 180, 4), heading_deg=-25)
        good = self._evaluate("head_on", initial, starboard_turn)
        bad = self._evaluate("head_on", initial, port_turn)
        self.assertEqual(good.t_cpa_step, 1)
        self.assertEqual(good.r_cpa_m, 200.0)
        self.assertEqual(good.safety_S, bad.safety_S)
        self.assertAlmostEqual(good.breakdown["starboard_turn_deg"], 25.0)
        self.assertEqual(good.breakdown["maneuver_score"], 1.0)
        self.assertEqual(bad.breakdown["maneuver_score"], 0.2)
        self.assertGreater(good.protocol_R, bad.protocol_R)

    def test_replay_uses_trace_maneuver_score_not_instantaneous_safety(self):
        initial = self._step(0, (0, 400, 180, 4))
        port_turn = self._step(1, (200, 0, 180, 4), heading_deg=-25)
        cfg = ColregsConfig(safety_combine_mode=SafetyCombineMode.RANGE_ONLY)
        series = frame_score_series([initial, port_turn], scenario_category="traffic/base_t_head_on", cfg=cfg)
        result = self._evaluate("head_on", initial, port_turn)
        self.assertEqual(series[-1]["encounters"], [result.to_dict()])
        self.assertLess(series[-1]["mean_protocol_R"], series[-1]["mean_safety_S"])
        self.assertIsNone(live_status_for_step(port_turn, cfg)["mean_live_protocol_R"])

    def test_crossing_give_way_scores_pass_astern_above_cutting_bow(self):
        initial = self._step(0, (400, 400, -90, 4))
        astern = self._step(1, (-200, 0, -90, 4))
        bow = self._step(1, (200, 0, -90, 4), heading_deg=-30)
        starboard = self._step(1, (56, 192, -90, 4), heading_deg=30)
        slowed = self._step(1, (56, 192, -90, 4), speed=2)
        good = self._evaluate("crossing_stbd", initial, astern)
        bad = self._evaluate("crossing_stbd", initial, bow)
        self.assertEqual(good.safety_S, bad.safety_S)
        self.assertEqual(good.breakdown["pass_astern"], 1.0)
        self.assertEqual(bad.breakdown["bow_crossing"], 1.0)
        self.assertEqual(bad.breakdown["maneuver_score"], 0.2)
        self.assertGreater(good.protocol_R, bad.protocol_R)
        self.assertEqual(self._evaluate("crossing_stbd", initial, starboard).protocol_R, good.protocol_R)
        self.assertGreater(self._evaluate("crossing_stbd", initial, slowed).protocol_R, bad.protocol_R)

    def test_crossing_give_way_starboard_turn_does_not_excuse_cutting_bow(self):
        initial = self._step(0, (400, 400, -90, 4))
        bow = self._step(1, (200, 0, -90, 4), heading_deg=30)
        result = self._evaluate("crossing_stbd", initial, bow)
        self.assertLessEqual(abs(result.pose_cpa.alpha_deg), 60.0)
        self.assertAlmostEqual(result.breakdown["starboard_turn_deg"], 30.0)
        self.assertEqual(result.breakdown["bow_crossing"], 1.0)
        self.assertEqual(result.breakdown["maneuver_score"], 0.2)

    def test_stand_on_scores_hold_above_unnecessary_turn_or_speed_change(self):
        initial = self._step(0, (-400, 400, 90, 4))
        hold = self._step(1, (-200, 0, 90, 4))
        turn = self._step(1, (-200, 0, 90, 4), heading_deg=35)
        speed_change = self._step(1, (-200, 0, 90, 4), speed=3)
        after_cpa = self._step(2, (300, 0, 90, 4), heading_deg=55)
        for category in ("crossing_port", "overtaken"):
            with self.subTest(category=category):
                good = self._evaluate(category, initial, hold, after_cpa)
                self.assertEqual(good.t_cpa_step, 1)
                self.assertEqual(good.protocol_R, good.safety_S)
                self.assertGreater(good.protocol_R, self._evaluate(category, initial, turn).protocol_R)
                self.assertGreater(good.protocol_R, self._evaluate(category, initial, speed_change).protocol_R)

    def test_stand_on_evasive_turn_excused_in_extremis(self):
        initial = self._step(0, (-400, 400, 90, 4))
        evasive = self._step(1, (-35, 0, 90, 4), heading_deg=35)
        result = self._evaluate("crossing_port", initial, evasive)
        self.assertFalse(result.collision)
        self.assertEqual(result.breakdown["in_extremis"], 1.0)
        self.assertEqual(result.breakdown["maneuver_score"], 1.0)
        self.assertEqual(result.protocol_R, result.safety_S)

    def test_complex_categories_assign_each_contact_from_detection_pose(self):
        step = self._step(0, (400, 400, -90, 4), (-400, 400, 90, 4), (0, 400, 180, 4))
        for category in ("multi_3", "high_conflict", "close_quarters", "unclassified"):
            with self.subTest(category=category):
                results = evaluate_trace([step], scenario_category=f"traffic/base_t_{category}")
                self.assertEqual([e.rule.rule_id for e in results], ["R15/16", "R15/17", "R14"])

    def test_overtaking_needs_clearance_and_general_uses_safety(self):
        clear = self._step(0, (0, 250, 0, 2))
        near = self._step(0, (0, 45, 0, 2))
        good = self._evaluate("overtaking", clear)
        bad = self._evaluate("overtaking", near)
        general = self._evaluate("stationary", near)
        self.assertEqual(good.breakdown["maneuver_score"], 1.0)
        self.assertAlmostEqual(bad.breakdown["maneuver_score"], bad.safety_S / 50.0)
        self.assertEqual(general.protocol_R, general.safety_S)

    def test_collision_zeroes_scores_and_no_contact_has_no_result(self):
        collision = self._step(0, (0, 10, 180, 4))
        result = self._evaluate("head_on", collision)
        self.assertTrue(result.collision)
        self.assertEqual(result.protocol_R, 0.0)
        self.assertEqual(result.breakdown["maneuver_score"], 0.0)
        self.assertIsNone(self._evaluate("head_on", self._step(0)))
        self.assertEqual(evaluate_trace([]), [])

    def test_evaluate_trace_on_synthetic_episode(self):
        contact = P.ContactState(
            x_m=400.0,
            y_m=0.0,
            cog_rad=0.0,
            sog_mps=0.0,
            speed_mps=0.0,
            radius_m=15.0,
            vessel_class="workboat",
        )
        steps = []
        for t in range(10):
            own = P.VesselState(x_m=0.0, y_m=float(t * 20), heading_rad=0.0, speed_mps=4.0)
            steps.append(P.snapshot_step(t, own, 0.0, 1000.0, [contact]))
        encounters = evaluate_trace(steps, scenario_category="traffic/base_t_crossing_stbd")
        self.assertEqual(len(encounters), 1)
        self.assertFalse(encounters[0].collision)
        self.assertGreater(encounters[0].safety_S, 0.0)
        self.assertEqual(encounters[0].rule.rule_id, "R15/16")


if __name__ == "__main__":
    unittest.main()
