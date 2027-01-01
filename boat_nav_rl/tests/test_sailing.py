"""Sailing mode: polar, dynamics, observation ABI, metrics, training and ONNX export."""

from __future__ import annotations

import json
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
        np.testing.assert_allclose(speed.numpy(), [3.05, 0.65, 4.7], atol=1e-4)

    def test_calm_wind_and_light_air_across_headings(self) -> None:
        twa = torch.linspace(-math.pi, math.pi, 361)
        speeds = [S.polar_speed(twa, torch.full_like(twa, wind)) for wind in (0, 1, 2, 3, 4)]
        self.assertEqual(S.TWS_MIN_MPS, 0.0)
        self.assertEqual(S.POLAR_TWS_MPS, (0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0))
        for wind, speed in enumerate(speeds):
            torch.testing.assert_close(speed, speeds[-1] * (wind / 4))
        self.assertEqual(S.optimal_vmg_mps(0.0, 0.0), 0.0)
        self.assertEqual(S.optimal_vmg_mps(math.pi, 0.0), 0.0)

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
        self.assertEqual(S.SAILING_SCHEMA_VERSION, 2)
        self.assertEqual(S.SAILING_POLICY_FEATURES, S.SAILING_OBS_DIM - 2)
        self.assertIn("#define BNRL_SAILING_POLICY_FEATURES (BNRL_SAILING_OBS_FLAT_LEN - 2)", text)
        for name in ("HEEL_SCALE", "PITCH_SCALE", "HEEL_RATE_SCALE", "PITCH_RATE_SCALE", "WAVE_HEIGHT_SCALE"):
            scale = float(re.search(rf"#define BNRL_SAILING_{name} (\S+)", text).group(1))
            self.assertEqual(scale, getattr(S, name))
        struct = text.split("} bnrl_sailing_observation_t;")[0].rsplit("typedef struct {", 1)[-1]
        self.assertEqual(
            re.findall(r"double (\w+);", struct)[-6:],
            ["heel_rad", "pitch_rad", "heel_rate_rps", "pitch_rate_rps", "wave_height_m", "wave_from_rad"],
        )

    def test_golden_vector(self) -> None:
        obs = S.pack_sailing_obs(
            x=t(0), y=t(0), heading=t(math.pi / 2), speed=t(4), yaw_rate=t(0),
            wind_from=t(0), tws=t(8), wp_x=t(100), wp_y=t(0), dest_x=t(0), dest_y=t(-400),
            current_x=t(0), current_y=t(0.25),
            heel=t(S.HEEL_SCALE / 2), pitch=t(-S.PITCH_SCALE / 4), heel_rate=t(0.4), pitch_rate=t(-0.3),
            wave_height=t(0.8), wave_from=t(math.pi / 2),
        )[0].numpy()
        aws = math.hypot(4, 8)
        expected = [
            1, 0, 8 / aws, 4 / aws, aws / 16, 0.5, 0.5, 0,
            1, 0, 0.05, 0.5, 0, -1, 0.2, 0.5, 0,
            0.5, -0.25, 0.4, -0.3, 0.4, 1, 0, 0, 1,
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

    def test_policy_features_are_rotation_invariant(self) -> None:
        angle = math.pi / 2
        sim = S.SailingSim(2, gusts_enabled=False, turbulence_enabled=False)
        sim.reset_to([
            case(current_x=0.2, current_y=0.3, wave_height=1.0, wave_from=0.4, wave_phase=0.0),
            case(
                wind_from=angle, heading=2 * angle, wp_x=300.0, wp_y=0.0, dest_x=300.0, dest_y=0.0,
                current_x=0.3, current_y=-0.2, wave_height=1.0, wave_from=0.4 + angle, wave_phase=0.0,
            ),
        ])
        sim.sail(t(angle, 2 * angle), t(1.0, 1.0))
        obs = sim.observe()
        n = S.SAILING_POLICY_FEATURES
        torch.testing.assert_close(obs[0, :n], obs[1, :n], atol=1e-6, rtol=1e-6)
        self.assertFalse(torch.allclose(obs[0, n:], obs[1, n:]))


class DynamicsTests(unittest.TestCase):
    def test_calm_wind_stalls_without_environmental_forcing(self) -> None:
        sim = S.SailingSim(2)
        sim.reset_to([case(tws=0.0), case(tws=0.0, speed=0.0)])
        for _ in range(90):
            sim.sail(t(math.pi / 2, math.pi / 2), t(1.0, 1.0))
        self.assertTrue(bool(torch.isfinite(sim.observe()).all()))
        for state in (sim.tws, sim.wave_height, sim.heel, sim.sway, sim.surge_turbulence):
            torch.testing.assert_close(state, t(0.0, 0.0))
        self.assertLess(float(sim.speed[0]), 1e-4)
        self.assertEqual(float(sim.speed[1]), 0.0)

    def test_heel_leeway_and_weather_helm_reverse_with_tack(self) -> None:
        angle = math.pi / 2
        sim = S.SailingSim(3, gusts_enabled=False, waves_enabled=False, turbulence_enabled=False)
        sim.reset_to([case(), case(heading=-angle), case(heading=0.0)])
        for _ in range(25):
            sim.sail(t(angle, -angle, 0.0), t(1.0, 1.0, 1.0))
        self.assertGreater(float(sim.heel[0]), 0.1)
        self.assertLessEqual(float(sim.heel.abs().max()), S.MAX_HEEL)
        self.assertGreater(float(sim.sway[0]), 0.1)
        self.assertLess(float(sim.y[0]), -1.0)
        self.assertLess(float(sim.heading[0]), angle)
        self.assertLess(float(sim.speed[0]), 4.0)
        self.assertAlmostEqual(float(sim.heel[0]), -float(sim.heel[1]), places=5)
        self.assertAlmostEqual(float(sim.sway[0]), -float(sim.sway[1]), places=5)
        self.assertEqual(float(sim.heel[2]), 0.0)
        self.assertEqual(float(sim.sway[2]), 0.0)

    def test_waves_drive_pitch_and_head_seas_slow_the_boat(self) -> None:
        angle = math.pi / 2
        sim = S.SailingSim(3, gusts_enabled=False, turbulence_enabled=False)
        sim.reset_to([
            case(wave_height=1.5, wave_period=4.0, wave_from=angle, wave_phase=0.0),
            case(wave_height=1.5, wave_period=4.0, wave_from=-angle, wave_phase=0.0),
            case(wave_height=0.0, wave_period=4.0, wave_from=angle, wave_phase=0.0),
        ])
        pitches, rates = [], []
        for _ in range(30):
            sim.sail(t(angle, angle, angle), t(1.0, 1.0, 1.0))
            pitches.append(sim.pitch.clone())
            rates.append(sim.pitch_rate.clone())
        pitch = torch.stack(pitches)
        self.assertGreater(float(pitch[:, 0].abs().max()), 0.03)
        self.assertGreater(float(torch.stack(rates)[:, 0].abs().max()), 0.03)
        self.assertLessEqual(float(pitch.abs().max()), S.MAX_PITCH)
        self.assertGreater(float(pitch[:, 0].abs().max()), float(pitch[:, 2].abs().max()))
        self.assertLess(float(sim.speed[0]), float(sim.speed[1]))
        self.assertLess(float(sim.speed[1]), float(sim.speed[2]))
        self.assertNotAlmostEqual(float(sim.wave_phase[0]), float(sim.wave_phase[1]))

    def test_weather_noise_is_seeded_and_can_be_disabled(self) -> None:
        def history(gusts: bool, turbulence: bool) -> torch.Tensor:
            sim = S.SailingSim(
                2, waves_enabled=False, gusts_enabled=gusts, turbulence_enabled=turbulence, seed=42,
            )
            sim.reset_to([case(), case(gust_speed_fraction=0.0, wind_shift_std_rad=0.0)])
            steps = []
            for _ in range(12):
                sim.sail(t(math.pi / 2, math.pi / 2), t(1.0, 1.0))
                steps.append(torch.stack((
                    sim.tws, sim.wind_from, sim.surge_turbulence, sim.sway_turbulence, sim.yaw_turbulence,
                )))
            return torch.stack(steps)

        both = history(True, True)
        torch.testing.assert_close(both, history(True, True))
        self.assertTrue(bool((both[:, :, 0].std(dim=0) > 0.0).all()))
        self.assertTrue(bool((both[:, :2, 1] == t(8.0, 0.0)).all()))
        self.assertTrue(bool((history(True, False)[:, 2:, :] == 0.0).all()))
        disabled = history(False, True)
        self.assertTrue(bool((disabled[:, :2, 0] == t(8.0, 0.0)).all()))
        self.assertTrue(bool((disabled[:, 2:, 0].std(dim=0) > 0.0).all()))

    def test_invalid_wave_period_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid wave_period"):
            S.SailingSim(1).reset_to([case(wave_period=0.0)])

    def test_stalls_in_no_go_zone(self) -> None:
        sim = S.SailingSim(1, gusts_enabled=False, waves_enabled=False, turbulence_enabled=False)
        sim.reset_to([case(heading=0.0)])
        for _ in range(60):
            sim.sail(t(0.0), t(1.0))
        self.assertLess(float(sim.speed), 0.01)

    def test_tack_and_gybe_are_distinguished(self) -> None:
        for start, target, expect_tack in ((-50, 50, True), (-160, 160, False)):
            sim = S.SailingSim(1, gusts_enabled=False, waves_enabled=False, turbulence_enabled=False)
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
    def test_calm_wind_metrics_are_finite_even_if_current_reaches_mark(self) -> None:
        course = case(category="calm_wind", tws=0.0, speed=0.0, wp_y=52.0, dest_y=52.0, current_y=0.5)
        down = case(category="calm_wind", tws=0.0, speed=0.0, wp_y=-300.0, dest_y=-300.0)
        report = S.evaluate(S.direct_controller, [course, down], max_steps=10)
        row = report["per_category"]["calm_wind"]
        self.assertEqual(row["success_rate"], 0.5)
        for metric in ("vmg_efficiency", "upwind_vmg_efficiency", "downwind_vmg_efficiency"):
            self.assertEqual(row[f"mean_{metric}"], 0.0)
        json.dumps(report, allow_nan=False)

    def test_evaluate_empty_cases(self) -> None:
        self.assertEqual(S.evaluate(S.direct_controller, []), {"overall": {"episodes": 0}, "per_category": {}})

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


class TrainingMixTests(unittest.TestCase):
    def test_each_regime_keeps_its_own_weather(self) -> None:
        sim = sailing_train.MixedRegimeSailingSim(8, seed=3)
        sim.reset()
        regimes = [sailing_train.TRAIN_REGIMES[i] for i in sim.regime.tolist()]
        for _ in range(20):
            sim.sail(torch.full((8,), math.pi / 2), torch.ones(8))
        sim.reset_indices(torch.arange(8))
        for _ in range(20):
            sim.sail(torch.full((8,), math.pi / 2), torch.ones(8))
        for i, regime in enumerate(regimes):
            with self.subTest(regime=regime, env=i):
                current = math.hypot(float(sim.current_x[i]), float(sim.current_y[i]))
                disturbed = regime in ("realistic", "calm_wind")
                self.assertEqual(current > 0.0, regime in ("steady_current", "realistic"))
                self.assertEqual(float(sim.tws[i]) == 0.0, regime == "calm_wind")
                self.assertEqual(float(sim.wave_height[i]) > 0.0, regime == "realistic")
                self.assertEqual(float(sim.surge_turbulence[i]) != 0.0, regime == "realistic")
                self.assertEqual(float(sim.gust_speed_fraction[i]) > 0.0, disturbed)

    def test_strong_current_mixture_only_applies_to_drifting_regimes(self) -> None:
        sim = sailing_train.MixedRegimeSailingSim(512, seed=3, strong_current_fraction=0.5)
        sim.reset()
        current = torch.hypot(sim.current_x, sim.current_y)
        for name in ("steady_current", "realistic"):
            speeds = current[sim.regime == sailing_train.TRAIN_REGIMES.index(name)]
            self.assertTrue(bool((speeds < P.CURRENT_MAX_MPS).any()))
            self.assertTrue(bool((speeds > P.CURRENT_MAX_MPS).any()))
            self.assertLessEqual(float(speeds.max()), 1.6)
        self.assertTrue(bool((current[~sim.drifting] == 0.0).all()))
        sim.reset_indices(torch.empty(0, dtype=torch.long))
        torch.testing.assert_close(torch.hypot(sim.current_x, sim.current_y), current)
        with self.assertRaisesRegex(ValueError, "strong_current_fraction"):
            sailing_train.MixedRegimeSailingSim(4, strong_current_fraction=1.1)

    def test_maneuver_penalty_only_changes_reward_on_the_crossing(self) -> None:
        cases = [case(heading=math.radians(2))]
        regular = sailing_train.MixedRegimeSailingSim(1)
        tuned = sailing_train.MixedRegimeSailingSim(1, maneuver_penalty=0.5)
        regular.reset_to(cases)
        tuned.reset_to(cases)
        for turn, expected_delta in ((0.0, 0.0), (-90.0, 0.2)):
            heading = torch.deg2rad(t(turn))
            regular_out = regular._advance(heading, t(1), t(0))
            tuned_out = tuned._advance(heading, t(1), t(0))
            self.assertEqual(bool(regular_out["tacked"][0]), turn != 0.0)
            self.assertAlmostEqual(float(regular_out["reward"] - tuned_out["reward"]), expected_delta, places=5)
        with self.assertRaisesRegex(ValueError, "maneuver_penalty"):
            sailing_train.MixedRegimeSailingSim(4, maneuver_penalty=-0.1)


class TrainExportTests(unittest.TestCase):
    def test_fine_tune_evaluates_all_conditions_and_checks_calm_setpoints(self) -> None:
        conditions = []

        def evaluate(controller, cases, **physics):
            conditions.append((math.hypot(cases[0].current_x, cases[0].current_y), bool(physics)))
            if cases[0].tws == 0.0:
                controller(S.SailingSim(len(cases)).reset_to(cases))
            return {"overall": {}}

        with patch.object(S, "evaluate", side_effect=evaluate):
            report = sailing_train.evaluate_fine_tune(S.direct_controller)
        self.assertEqual(
            list(report), ["steady", "steady_0.4", "realistic", "calm", "realistic_1.0", "realistic_1.5"]
        )
        np.testing.assert_allclose([mps for mps, _ in conditions], [0, 0.4, 0, 0, 1, 1.5])
        self.assertEqual([weather for _, weather in conditions], [False, False, True, True, True, True])
        self.assertTrue(report["calm"]["finite"])
        self.assertEqual(report["calm"]["max_speed_setpoint"], 0.0)

        def invalid_controller(obs):
            return torch.full((len(obs), 2), float("nan"))

        with patch.object(S, "evaluate", side_effect=evaluate):
            report = sailing_train.evaluate_fine_tune(invalid_controller)
        self.assertFalse(report["calm"]["finite"])

    def test_selection_requires_completion_and_calm_safety(self) -> None:
        row = dict(episodes=155, success_rate=1.0, mean_vmg_efficiency=0.8, mean_upwind_vmg_efficiency=0.7)
        report = {
            name: {"overall": row.copy()} for name in (
                "steady", "steady_0.4", "realistic", "realistic_1.0", "realistic_1.5",
            )
        }
        report["calm"] = dict(finite=True, max_speed_setpoint=0.0)
        score = sailing_train.selection_score(report)
        self.assertAlmostEqual(score, 0.825)
        report["realistic_1.5"]["overall"]["success_rate"] = 0.8
        self.assertLess(sailing_train.selection_score(report), score)
        report["calm"]["max_speed_setpoint"] = 0.01
        self.assertIsNone(sailing_train.selection_score(report))
        report["calm"]["max_speed_setpoint"] = 0.0
        report["realistic"]["overall"]["success_rate"] = 154 / 155
        self.assertIsNone(sailing_train.selection_score(report))

    def test_fine_tune_loads_and_saves_a_gate_passing_checkpoint(self) -> None:
        env = sailing_train.SailingVecEnv(4, "cpu")
        model = sailing_train.make_model(env, "cpu", n_steps=2, batch_size=8, n_epochs=1, seed=3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            parent = path / "parent.zip"
            model.save(parent)
            kwargs = dict(checkpoint=parent, total_timesteps=16, eval_interval=8, n_envs=4,
                          device="cpu", start_lr=1e-4, end_lr=5e-5, ent_coef=0.0005, runs_dir=path)
            with self.assertRaisesRegex(ValueError, "must be positive"):
                sailing_train.fine_tune(**{**kwargs, "total_timesteps": 0})
            with patch.object(sailing_train, "evaluate_fine_tune", return_value={}), patch.object(
                sailing_train, "selection_score", side_effect=[0.9, None],
            ):
                run = sailing_train.fine_tune(**kwargs)
            payload = json.loads((run / "sailing_metrics.json").read_text())
            self.assertEqual(payload["selected_timesteps"], 8)
            self.assertEqual(len(payload["evaluations"]), 2)
            selected = sailing_train.PPO.load(run / "sailing_model.zip")
            self.assertEqual(selected.num_timesteps, 8)
            self.assertAlmostEqual(selected.ent_coef, 0.0005)
            self.assertAlmostEqual(selected.learning_rate(1.0), 1e-4)
            self.assertAlmostEqual(selected.learning_rate(0.0), 5e-5)

    def test_report_separates_calm_wind_and_realistic_weather(self) -> None:
        with patch.object(S, "evaluate", return_value={"overall": {}}) as evaluate:
            report = sailing_train.evaluate_report(None)
        self.assertIn("calm_wind", report)
        self.assertIn("realistic", report)
        calm = evaluate.call_args_list[2].args[1]
        self.assertTrue(calm)
        self.assertTrue(all(c.tws == 0.0 and c.category == "calm_wind" for c in calm))
        realistic = evaluate.call_args_list[3]
        self.assertTrue(all(c.tws > 0.0 for c in realistic.args[1]))
        self.assertEqual(realistic.kwargs, dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True))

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
        obs[0] = S.SailingSim(1).reset_to([case(tws=0.0)]).numpy()[0]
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
        self.assertEqual(actual[0, 1], -1.0)
        self.assertIn('"training_mode": "sailing"', meta)
        self.assertEqual(json.loads(meta)["obs_schema_version"], 2)
        self.assertEqual(json.loads(meta)["obs_dim"], S.SAILING_OBS_DIM)

    def test_export_rejects_schema_v1_sailing_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            (runs / f"{sailing_train.CHECKPOINT_NAME}.zip").touch()
            with patch.object(export_onnx, "RUNS_DIR", runs), patch.object(export_onnx.PPO, "load") as load:
                load.return_value.observation_space.shape = (19,)
                with self.assertRaisesRegex(ValueError, "sailing schema v2"):
                    export_onnx.export_onnx("", runs / "sail.onnx")


if __name__ == "__main__":
    unittest.main()
