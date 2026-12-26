"""Sailing mode: polar, dynamics, observation ABI, metrics, training and ONNX export."""

from __future__ import annotations

import math
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch

import prepare as P
import sailing as S
import sailing_train
import train
from scripts import export_onnx

HEADER = Path(__file__).resolve().parents[1] / "interface" / "boat_nav_rl_interface.h"


def t(*values: float) -> torch.Tensor:
    return torch.tensor(values, dtype=torch.float32)


def case(**kwargs) -> S.SailingCase:
    base = dict(
        category="x", wind_from=0.0, tws=8.0, heading=math.pi / 2, speed=3.0,
        wp_x=0.0, wp_y=300.0, dest_x=0.0, dest_y=300.0,
    )
    base.update(kwargs)
    return S.SailingCase(**base)


class PolarTests(unittest.TestCase):
    def test_no_go_zone_nodes_and_symmetry(self) -> None:
        twa = torch.deg2rad(t(0, 39, -39, 40, 90, -90, 180))
        speed = S.polar_speed(twa, torch.full((7,), 8.0))
        np.testing.assert_allclose(speed.numpy(), [0, 0, 0, 2.6, 4.0, 4.0, 2.8], atol=1e-4)

    def test_interpolates_and_clamps_wind_speed(self) -> None:
        twa = torch.deg2rad(t(90, 90, 90))
        speed = S.polar_speed(twa, t(5.0, 1.0, 30.0))
        np.testing.assert_allclose(speed.numpy(), [3.05, 2.6, 4.7], atol=1e-4)

    def test_dead_upwind_needs_two_headings(self) -> None:
        vmg = S.optimal_vmg_mps(0.0, 8.0)
        self.assertGreater(vmg, 1.5)
        self.assertLess(vmg, 4.0 * math.cos(math.radians(40)))
        self.assertAlmostEqual(S.optimal_vmg_mps(math.pi / 2, 8.0), 4.0, delta=0.2)


class ObservationTests(unittest.TestCase):
    def test_header_matches_layout(self) -> None:
        text = HEADER.read_text(encoding="utf-8")

        def macro(name: str) -> int:
            return int(re.search(rf"#define {name} (\d+)", text).group(1))

        self.assertEqual(macro("BNRL_SAILING_SCHEMA_VERSION"), S.SAILING_SCHEMA_VERSION)
        self.assertEqual(macro("BNRL_SAILING_OBS_FLAT_LEN"), S.SAILING_OBS_DIM)
        self.assertEqual(macro("BNRL_SAILING_OBS_WAYPOINT_OFFSET"), S.SAILING_OBS_WAYPOINT_OFFSET)
        self.assertEqual(macro("BNRL_SAILING_OBS_DEST_OFFSET"), S.SAILING_OBS_DEST_OFFSET)
        self.assertEqual(macro("BNRL_SAILING_OBS_WIND_FROM_OFFSET"), S.SAILING_OBS_WIND_FROM_OFFSET)
        self.assertEqual(macro("BNRL_SAILING_NO_GO_DEG"), S.NO_GO_DEG)
        self.assertEqual(macro("BNRL_SCHEMA_VERSION"), P.OBS_SCHEMA_VERSION)

    def test_golden_vector(self) -> None:
        obs = S.pack_sailing_obs(
            x=t(0), y=t(0), heading=t(math.pi / 2), speed=t(4), yaw_rate=t(0),
            wind_from=t(0), tws=t(8), wp_x=t(100), wp_y=t(0), dest_x=t(0), dest_y=t(-400),
            current_x=t(0), current_y=t(0.25),
        )[0].numpy()
        aws = math.hypot(4, 8)
        expected = [
            1, 0, 8 / aws, 4 / aws, aws / 16, 0.5, 0.5, 0,
            1, 0, 0.05, 0.5, 0, -1, 0.2, 0.5, 0, 0, 1,
        ]
        np.testing.assert_allclose(obs, expected, atol=1e-6)

    def test_action_is_offset_from_waypoint_bearing(self) -> None:
        obs = S.SailingSim(1).reset_to([case(wind_from=1.0, wp_x=300.0, wp_y=0.0, dest_x=300.0, dest_y=0.0)])
        heading, speed, trim = S.action_to_setpoints(obs, torch.tensor([[0.25, 1.0]]))
        self.assertAlmostEqual(float(heading), math.pi * 0.75, places=5)
        self.assertEqual(float(trim), 1.0)
        self.assertAlmostEqual(
            float(speed), float(S.polar_speed(heading - 1.0, t(8.0))), places=5
        )


class DynamicsTests(unittest.TestCase):
    def test_stalls_in_no_go_zone(self) -> None:
        sim = S.SailingSim(1)
        sim.reset_to([case(heading=0.0)])
        for _ in range(60):
            sim.sail(t(0.0), t(1.0))
        self.assertLess(float(sim.speed), 0.01)

    def test_tack_and_gybe_are_distinguished(self) -> None:
        for start, target, expect_tack in ((-50, 50, True), (-160, 160, False)):
            sim = S.SailingSim(1)
            sim.reset_to([case(heading=math.radians(start))])
            tacks = gybes = 0
            for _ in range(20):
                tacked, gybed = sim.sail(t(math.radians(target)), t(1.0))
                tacks += int(tacked)
                gybes += int(gybed)
            self.assertEqual((tacks, gybes), (1, 0) if expect_tack else (0, 1))
            self.assertAlmostEqual(math.degrees(float(sim.heading)), target, delta=0.5)

    def test_rounding_waypoint_switches_to_destination(self) -> None:
        sim = S.SailingSim(1)
        sim.reset_to([case(wp_x=60.0, wp_y=0.0, dest_x=60.0, dest_y=-400.0)])
        for _ in range(10):
            out = sim.step(torch.tensor([[0.0, 1.0]]))
            if bool(out["arrived"]):
                break
        self.assertTrue(bool(out["arrived"]))
        self.assertFalse(bool(out["terminated"]))
        self.assertEqual(float(sim.wp_y), -400.0)
        self.assertTrue(bool(sim.on_final))


class EvaluationTests(unittest.TestCase):
    def test_direct_controller_cannot_beat_but_layline_can(self) -> None:
        cases = [case(category="upwind", heading=math.radians(50))]
        direct = S.evaluate(S.direct_controller, cases, max_steps=300)["per_category"]["upwind"]
        layline = S.evaluate(S.layline_controller, cases, max_steps=300)["per_category"]["upwind"]
        self.assertEqual(direct["success_rate"], 0.0)
        self.assertEqual(layline["success_rate"], 1.0)
        self.assertGreaterEqual(layline["mean_tacks"], 1.0)
        self.assertGreater(layline["mean_upwind_vmg_mps"], 1.5)
        self.assertGreater(layline["mean_vmg_efficiency"], 0.7)

    def test_reference_time_turns_back_at_the_arrival_circle(self) -> None:
        course = case(category="wl", dest_x=0.0, dest_y=0.0, heading=math.radians(50))
        row = S.evaluate(S.layline_controller, [course], max_steps=400)["per_category"]["wl"]
        ideal_s = 250.0 / S.optimal_vmg_mps(0.0, 8.0) + 200.0 / S.optimal_vmg_mps(math.pi, 8.0)
        self.assertAlmostEqual(
            row["mean_vmg_efficiency"], ideal_s / row["mean_time_sec"], delta=1e-3
        )

    def test_timeout_after_rounding_keeps_completed_leg(self) -> None:
        course = case(category="wl", wp_x=300.0, wp_y=0.0, dest_x=0.0, dest_y=0.0)
        row = S.evaluate(S.direct_controller, [course], max_steps=90)["per_category"]["wl"]
        self.assertEqual(row["success_rate"], 0.0)
        self.assertGreater(row["mean_course_vmg_mps"] * 90, 250.0)

    def test_eval_cases_cover_points_of_sail_deterministically(self) -> None:
        cases = S.build_eval_cases()
        self.assertEqual(cases, S.build_eval_cases())
        self.assertEqual(
            {c.category for c in cases}, set(S.EVAL_LEG_ANGLES) | {S.COURSE_CATEGORY}
        )


class TrainExportTests(unittest.TestCase):
    def test_vecenv_reports_terminal_observation_on_truncation(self) -> None:
        env = sailing_train.SailingVecEnv(3, "cpu")
        env.sim.max_steps = 2
        env.reset()
        env.step(np.zeros((3, 2), dtype=np.float32))
        _, _, done, infos = env.step(np.zeros((3, 2), dtype=np.float32))
        self.assertTrue(done.all())
        self.assertTrue(infos[0]["TimeLimit.truncated"])
        self.assertEqual(infos[0]["terminal_observation"].shape, (S.SAILING_OBS_DIM,))

    def test_train_cli_honors_configured_n_envs(self) -> None:
        with patch.object(sys, "argv", ["train.py", "--mode", "sailing"]), patch.multiple(
            train.C, MODE=train.C.MODE, N_ENVS=64
        ), patch.object(sailing_train, "train") as run:
            train.main()
        self.assertEqual(run.call_args.kwargs["n_envs"], 64)

    def test_onnx_export_matches_policy(self) -> None:
        try:
            import onnxruntime as ort
        except ImportError:
            self.skipTest("onnxruntime not installed")
        env = sailing_train.SailingVecEnv(8, "cpu", seed=3)
        model = sailing_train.make_model(env, "cpu", n_steps=8, batch_size=32, n_epochs=1)
        model.learn(total_timesteps=64)
        obs = env.reset()
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "runs"
            model.save(str(runs / "sail" / sailing_train.CHECKPOINT_NAME))
            out = Path(tmp) / "sail.onnx"
            with patch.object(export_onnx, "RUNS_DIR", runs):
                export_onnx.export_onnx("sail", out)
            session = ort.InferenceSession(str(out), providers=["CPUExecutionProvider"])
            actual = session.run(None, {"obs": obs})[0]
            meta = out.with_suffix(".metadata.json").read_text(encoding="utf-8")
        action, _ = model.predict(obs, deterministic=True)
        heading, speed, _ = S.action_to_setpoints(torch.as_tensor(obs), torch.as_tensor(action))
        heading_error = S.wrap(torch.as_tensor(actual[:, 0]) * math.pi - heading)
        np.testing.assert_allclose(heading_error.numpy(), 0.0, atol=1e-4)
        expected_speed = 2.0 * speed.numpy() / S.SPEED_SCALE_MPS - 1.0
        np.testing.assert_allclose(actual[:, 1], expected_speed, atol=1e-4)
        self.assertIn('"training_mode": "sailing"', meta)


if __name__ == "__main__":
    unittest.main()
