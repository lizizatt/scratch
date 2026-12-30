"""Motorsailing propulsion, efficiency metrics, training and ONNX ABI."""

from __future__ import annotations

import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from stable_baselines3 import PPO

import exercise as EX
import motorsailing as M
import motorsailing_train as MT
import prepare as P
import sailing as S
import sailing_train
import serve
import train
from env import BoatNavEnv
from scripts import export_onnx

HEADER = Path(__file__).resolve().parents[1] / "interface" / "boat_nav_rl_interface.h"


class MotorsailingPhysicsTests(unittest.TestCase):
    def test_training_mixture_applies_and_resamples_per_episode(self) -> None:
        sim = M.MotorsailingSim(2048, regime_mixture=True, seed=5)
        sim.reset()
        wind = sim.base_tws > 0.0
        current = (sim.current_x != 0.0) | (sim.current_y != 0.0)
        realistic = sim.wave_height > 0.0
        masks = {
            "steady": wind & ~current & ~realistic,
            "steady_with_current": wind & current & ~realistic,
            "realistic": wind & current & realistic,
            "calm_wind": ~wind & ~realistic,
        }
        for name, mask in masks.items():
            with self.subTest(regime=name):
                self.assertAlmostEqual(float(mask.float().mean()), M.TRAINING_REGIME_MIX[name], delta=0.04)
        sim.step(M.pure_motor_controller(sim.observe()))
        self.assertTrue(torch.equal(sim.tws[~realistic], sim.base_tws[~realistic]))
        for field in ("gust_speed", "wind_shift", "surge_turbulence", "sway_turbulence", "yaw_turbulence"):
            self.assertTrue(torch.equal(getattr(sim, field) != 0, realistic), field)

        first_half_tws = sim.base_tws[:1024].clone()
        sim.reset_indices(torch.arange(1024, sim.n))
        torch.testing.assert_close(sim.base_tws[:1024], first_half_tws)
        self.assertTrue(torch.any((sim.wave_height[1024:] > 0) != realistic[1024:]))

    def test_explicit_cases_override_training_mixture(self) -> None:
        case = replace(S.build_eval_cases(current_mps=0.4)[0], wave_height=0.75, gust_speed_fraction=0.25)
        sim = M.MotorsailingSim(1, regime_mixture=True)
        sim.reset()
        with self.assertRaisesRegex(ValueError, "expected 1 cases"):
            sim.reset_to([])
        sim.reset_to([case])
        self.assertAlmostEqual(float(sim.base_tws[0]), case.tws)
        self.assertAlmostEqual(float(sim.current_x[0]), case.current_x)
        self.assertAlmostEqual(float(sim.current_y[0]), case.current_y)
        self.assertEqual(float(sim.wave_height[0]), case.wave_height)
        self.assertEqual(float(sim.gust_speed_fraction[0]), case.gust_speed_fraction)
        sim.step(M.pure_motor_controller(sim.observe()))
        self.assertNotEqual(float(sim.surge_turbulence[0]), 0.0)

    def test_setpoints_mix_propulsion_and_motor_through_no_go(self) -> None:
        cases = [
            S.SailingCase("beam", 0.0, 8.0, math.pi / 2, 0.0, 300.0, 0.0, 300.0, 0.0),
            S.SailingCase("upwind", 0.0, 8.0, 0.0, 0.0, 0.0, 300.0, 0.0, 300.0),
        ]
        sim = M.MotorsailingSim(len(cases))
        obs = sim.reset_to(cases)
        action = torch.tensor([[0.0, 1.0, -0.5]] * len(cases))
        heading, speed, trim, throttle = M.action_to_setpoints(obs, action)
        torch.testing.assert_close(heading, torch.tensor([math.pi / 2, 0.0]))
        torch.testing.assert_close(trim, torch.ones(2))
        torch.testing.assert_close(throttle, torch.full((2,), 0.25))
        torch.testing.assert_close(speed, torch.tensor([math.hypot(4.0, 2.5), 2.5]))

        action[:, 2] = -1.0
        torch.testing.assert_close(M.action_to_setpoints(obs, action)[1], torch.tensor([4.0, 0.0]))
        action[:, 2] = 1.0
        torch.testing.assert_close(
            M.combined_speed(torch.tensor([math.pi / 2]), torch.tensor([12.0]),
                             torch.tensor([1.0]), torch.tensor([1.0])),
            torch.tensor([math.hypot(4.7, 5.0)]),
        )
        sim.step(action)
        self.assertGreater(float(sim.y[1]), 0.0)
        self.assertGreater(float(sim.speed[1]), 0.0)

    def test_motor_power_reward_and_energy_reset(self) -> None:
        torch.testing.assert_close(
            M.motor_power_kw(torch.tensor([-1.0, 0.0, 0.25, 1.0, 2.0])),
            torch.tensor([0.0, 0.0, 2.5, 20.0, 20.0]),
        )
        base = S.SailingCase("upwind", 0.0, 8.0, 0.0, 0.0, 0.0, 300.0, 0.0, 300.0)
        weather = dict(gusts_enabled=False, waves_enabled=False, turbulence_enabled=False)
        sim = M.MotorsailingSim(2, **weather)
        obs = sim.reset_to([base, base])
        sailing = S.SailingSim(1, **weather)
        sailing_obs = sailing.reset_to([base])
        torch.testing.assert_close(obs[0], sailing_obs[0])
        out = sim.step(torch.tensor([[0.0, 1.0, -1.0], [0.0, 1.0, -0.5]]))
        torch.testing.assert_close(sim.energy_wh, torch.tensor([0.0, 2.5 * P.DT_S / 3.6]))
        torch.testing.assert_close(sim.motor_steps, torch.tensor([0, 1]))
        torch.testing.assert_close(out["reward"][0], sailing.step(torch.tensor([[0.0, 1.0]]))["reward"][0])
        expected_motor_reward = S.W_PROGRESS_PER_M * sim.y[1] - S.W_TIME - M.W_ENERGY * 0.25**1.5
        torch.testing.assert_close(out["reward"][1], expected_motor_reward, atol=1e-5, rtol=0)
        sim.reset_indices(torch.tensor([1]))
        torch.testing.assert_close(sim.energy_wh, torch.zeros(2))
        torch.testing.assert_close(sim.motor_steps, torch.zeros(2, dtype=torch.long))

    def test_motor_energy_penalty_only_changes_reward(self) -> None:
        case = S.build_eval_cases()[0]
        action = torch.tensor([[0.0, 1.0, 0.0]])
        default = M.MotorsailingSim(1)
        default.reset_to([case])
        reference = default.step(action)
        for weight in (0.0, 0.9):
            with self.subTest(weight=weight):
                sim = M.MotorsailingSim(1, motor_energy_penalty=weight)
                sim.reset_to([case])
                out = sim.step(action)
                torch.testing.assert_close(out["energy_wh"], reference["energy_wh"])
                torch.testing.assert_close(sim.observe(), default.observe())
                torch.testing.assert_close(
                    out["reward"], reference["reward"] - (weight - M.W_ENERGY) * 0.5**1.5,
                )
        for weight in (-1.0, math.nan):
            with self.subTest(weight=weight), self.assertRaisesRegex(ValueError, "motor_energy_penalty"):
                M.MotorsailingSim(1, motor_energy_penalty=weight)

    def test_only_motor_produces_thrust_in_calm_wind(self) -> None:
        case = S.SailingCase("calm_wind", 0.0, 0.0, 0.0, 0.0, 0.0, 300.0, 0.0, 300.0)
        sim = M.MotorsailingSim(2)
        obs = sim.reset_to([case, case])
        actions = torch.tensor([[0.0, 1.0, -1.0], [0.0, 1.0, 1.0]])
        self.assertEqual(obs.shape, (2, S.SAILING_OBS_DIM))
        torch.testing.assert_close(M.action_to_setpoints(obs, actions)[1], torch.tensor([0.0, M.MOTOR_MAX_SPEED_MPS]))
        for _ in range(20):
            sim.step(actions)
        torch.testing.assert_close(sim.tws, torch.zeros(2))
        self.assertEqual(float(sim.speed[0]), 0.0)
        self.assertEqual(float(sim.energy_wh[0]), 0.0)
        self.assertGreater(float(sim.speed[1]), 4.0)
        self.assertGreater(float(sim.energy_wh[1]), 0.0)


class MotorsailingMetricsTests(unittest.TestCase):
    def test_weather_evaluation_changes_wind_and_attitude(self) -> None:
        case = replace(S.build_eval_cases()[0], wave_height=1.0)
        samples = []

        def controller(obs: torch.Tensor) -> torch.Tensor:
            samples.append(obs.clone())
            return M.pure_motor_controller(obs)

        weather = dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True)
        report = M.evaluate(controller, [case], **weather)
        self.assertEqual(report["overall"]["success_rate"], 1.0)
        self.assertGreater(float(samples[0][0, 21]), 0.0)
        self.assertNotEqual(float(samples[1][0, 5]), float(samples[0][0, 5]))
        self.assertTrue(bool(samples[1][0, 17:21].abs().any()))
        with self.assertRaisesRegex(ValueError, "invalid wave_height"):
            M.evaluate(controller, [replace(case, wave_height=-1.0)], **weather)

    def test_calm_evaluation_requires_motor_for_route_completion(self) -> None:
        cases = S.build_eval_cases(calm_wind=True)
        weather = dict(gusts_enabled=True, waves_enabled=True, turbulence_enabled=True)
        motor = M.evaluate(M.pure_motor_controller, cases, **weather)["overall"]
        sail = M.evaluate(M.pure_sail_layline_controller, cases, **weather)["overall"]
        self.assertEqual(motor["success_rate"], 1.0)
        self.assertGreater(motor["mean_energy_wh"], 0.0)
        self.assertGreater(motor["mean_time_s"], 0.0)
        self.assertGreater(motor["mean_speed_over_ground_mps"], 0.0)
        self.assertEqual(sail["success_rate"], 0.0)
        self.assertEqual(sail["mean_energy_wh"], 0.0)
        self.assertEqual(sail["mean_time_s"], S.MAX_STEPS * P.DT_S)

    def test_scripted_motorsail_uses_less_energy_without_losing_arrivals(self) -> None:
        cases = S.build_eval_cases()
        motor = M.evaluate(M.pure_motor_controller, cases)
        hybrid = M.evaluate(M.scripted_motorsail_controller, cases)
        sail = M.evaluate(M.pure_sail_layline_controller, cases)
        self.assertEqual(hybrid["overall"]["success_rate"], motor["overall"]["success_rate"])
        self.assertEqual(motor["overall"]["success_rate"], 1.0)
        self.assertEqual(sail["overall"]["mean_energy_wh"], 0.0)
        self.assertLess(hybrid["overall"]["mean_energy_wh"], motor["overall"]["mean_energy_wh"])
        self.assertLess(hybrid["overall"]["mean_energy_per_km_wh"], motor["overall"]["mean_energy_per_km_wh"])
        self.assertGreater(hybrid["overall"]["mean_motor_fraction"], 0.0)
        self.assertLess(hybrid["overall"]["mean_motor_fraction"], 1.0)
        self.assertEqual(set(hybrid["per_category"]), {case.category for case in cases})

    def test_report_compares_wh_and_wh_per_km_against_matching_baselines(self) -> None:
        with patch.object(MT, "policy_controller", return_value=M.scripted_motorsail_controller):
            report = MT.evaluate_report(None)
        for regime, baseline in (
            ("policy", "pure_motor"),
            ("policy_with_current", "pure_motor_with_current"),
            ("realistic", "pure_motor_realistic"),
            ("calm_wind", "pure_motor_calm_wind"),
        ):
            with self.subTest(regime=regime):
                actual = report["efficiency_vs_pure_motor"][regime]
                policy = report[regime]["overall"]
                motor = report["baselines"][baseline]["overall"]
                for metric, key in (
                    ("mean_energy_wh", "energy_savings_vs_pure_motor_pct"),
                    ("mean_energy_per_km_wh", "energy_per_km_savings_vs_pure_motor_pct"),
                ):
                    self.assertEqual(actual[key], round(100.0 * (1.0 - policy[metric] / motor[metric]), 2))

    def test_empty_and_invalid_eval(self) -> None:
        self.assertEqual(
            M.evaluate(M.pure_motor_controller, []), {"overall": {"episodes": 0}, "per_category": {}}
        )
        with self.assertRaisesRegex(ValueError, "max_steps must be positive"):
            M.evaluate(M.pure_motor_controller, S.build_eval_cases(), max_steps=0)


class TrainExportTests(unittest.TestCase):
    def test_header_matches_shared_observation_and_action(self) -> None:
        self.assertEqual((M.MOTORSAILING_SCHEMA_VERSION, M.MOTORSAILING_OBS_DIM, M.MOTORSAILING_ACTION_DIM),
                         (2, 26, 3))
        text = HEADER.read_text(encoding="utf-8")
        self.assertIn("#define BNRL_MOTORSAILING_OBS_FLAT_LEN BNRL_SAILING_OBS_FLAT_LEN", text)
        self.assertRegex(text, rf"#define BNRL_SAILING_OBS_FLAT_LEN {M.MOTORSAILING_OBS_DIM}\b")
        self.assertIn("#define BNRL_MOTORSAILING_SCHEMA_VERSION BNRL_SAILING_SCHEMA_VERSION", text)
        self.assertEqual(M.MOTORSAILING_SCHEMA_VERSION, S.SAILING_SCHEMA_VERSION)
        self.assertRegex(text, rf"#define BNRL_MOTORSAILING_ACTION_DIM {M.MOTORSAILING_ACTION_DIM}\b")
        self.assertIn("double motor_throttle;", text)
        self.assertIn("bnrl_motorsailing_action_from_flat(", text)

    def test_vecenv_autoreset_and_shapes(self) -> None:
        env = MT.MotorsailingVecEnv(3, "cpu")
        self.assertTrue(env.sim.regime_mixture)
        env.sim.max_steps = 1
        self.assertEqual(env.reset().shape, (3, M.MOTORSAILING_OBS_DIM))
        self.assertEqual(env.action_space.shape, (M.MOTORSAILING_ACTION_DIM,))
        obs, reward, done, infos = env.step(np.zeros((3, M.MOTORSAILING_ACTION_DIM), dtype=np.float32))
        self.assertEqual(obs.shape, (3, M.MOTORSAILING_OBS_DIM))
        self.assertTrue(np.isfinite(reward).all())
        self.assertTrue(done.all())
        self.assertTrue(infos[0]["TimeLimit.truncated"])
        self.assertEqual(infos[0]["terminal_observation"].shape, (M.MOTORSAILING_OBS_DIM,))
        torch.testing.assert_close(env.sim.energy_wh, torch.zeros(3))

    def test_train_dispatch(self) -> None:
        args = ["train.py", "--mode", "motorsailing", "--n-envs", "8"]
        with patch.object(sys, "argv", args), patch.multiple(
            train.C, MODE=train.C.MODE, N_ENVS=train.C.N_ENVS
        ), patch.object(MT, "train") as run:
            train.main()
        self.assertEqual(run.call_args.kwargs["n_envs"], 8)
        self.assertIsNone(run.call_args.kwargs["motor_energy_penalty"])
        with patch.object(sys, "argv", args + ["--motor-energy-penalty", "0.9"]), patch.multiple(
            train.C, MODE=train.C.MODE, N_ENVS=train.C.N_ENVS
        ), patch.object(MT, "train") as run:
            train.main()
        self.assertEqual(run.call_args.kwargs["motor_energy_penalty"], 0.9)

    def test_resume_inherits_parent_motor_energy_penalty_unless_overridden(self) -> None:
        source = MT.make_model(MT.MotorsailingVecEnv(2, "cpu"), "cpu")
        overall = dict(success_rate=0.0, mean_course_vmg_mps=0.0, mean_energy_wh=0.0, mean_motor_fraction=0.0)
        evaluation = {"policy": {"overall": overall, "per_category": {}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            MT, "evaluate_report", return_value=evaluation,
        ), patch.object(MT, "clear_stale_cancel_flag"), patch.object(PPO, "load", wraps=PPO.load) as load:
            for label, filename, stored, override, expected in (
                ("generic", "metrics.json", 0.9, None, 0.9),
                ("native", MT.METRICS_NAME, 0.8, None, 0.8),
                ("override", "metrics.json", 0.9, 0.0, 0.0),
                ("missing", None, None, None, M.W_ENERGY),
                ("legacy", "metrics.json", None, None, M.W_ENERGY),
            ):
                with self.subTest(label=label):
                    runs_dir = Path(tmp) / label
                    parent = runs_dir / "previous"
                    parent.mkdir(parents=True)
                    source.save(parent / MT.CHECKPOINT_NAME)
                    if filename:
                        training = {} if stored is None else {"motor_energy_penalty": stored}
                        (parent / filename).write_text(json.dumps({"training": training}), encoding="utf-8")
                    kwargs = {} if override is None else {"motor_energy_penalty": override}
                    run = MT.train(budget_sec=0, n_envs=2, device="cpu", resume=parent.name, runs_dir=runs_dir, **kwargs)
                    self.assertEqual(load.call_args.kwargs["env"].sim.motor_energy_penalty, expected)
                    training = json.loads((run / MT.METRICS_NAME).read_text(encoding="utf-8"))["training"]
                    self.assertEqual(training["motor_energy_penalty"], expected)

    def test_warm_start_preserves_initial_weights_and_uses_run_hyperparameters(self) -> None:
        env = MT.MotorsailingVecEnv(2, "cpu", seed=9)
        source = MT.make_model(env, "cpu", seed=9)
        overall = dict(success_rate=0.0, mean_course_vmg_mps=0.0, mean_energy_wh=0.0, mean_motor_fraction=0.0)
        evaluation = {"policy": {"overall": overall, "per_category": {}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            MT, "evaluate_report", return_value=evaluation,
        ), patch.object(MT, "clear_stale_cancel_flag"):
            checkpoint = Path(tmp) / "source.zip"
            source.save(checkpoint)
            run = MT.train(
                budget_sec=0, n_envs=2, device="cpu", init_model=checkpoint,
                motor_energy_penalty=0.9, learning_rate=3e-4, runs_dir=Path(tmp),
            )
            restored = PPO.load(run / MT.CHECKPOINT_NAME, device="cpu")
            for name, value in source.policy.state_dict().items():
                torch.testing.assert_close(restored.policy.state_dict()[name], value)
            training = json.loads((run / "motorsailing_metrics.json").read_text(encoding="utf-8"))["training"]
            self.assertEqual(training["init_model"], str(checkpoint))
            self.assertEqual(training["motor_energy_penalty"], 0.9)
            self.assertEqual(restored.lr_schedule(1.0), 3e-4)
            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                MT.train(budget_sec=0, resume="previous", init_model=checkpoint)

    def test_onnx_matches_policy_commands_and_rejects_wrong_action_dim(self) -> None:
        try:
            import onnx
            import onnxruntime as ort
        except ImportError:
            self.skipTest("ONNX verification requires onnx and onnxruntime")
        env = MT.MotorsailingVecEnv(6, "cpu", seed=9)
        model = MT.make_model(env, "cpu", n_steps=4, batch_size=24, n_epochs=1, seed=9)
        model.learn(total_timesteps=24)
        obs = env.reset()
        env.sim.set_wind(0.0, 0.0)
        obs[0] = env.sim.observe()[0].numpy()
        cases = S.build_eval_cases()[:2]
        realistic = M.MotorsailingSim(len(cases))
        realistic.reset_to(cases)
        realistic.step(M.pure_motor_controller(realistic.observe()))
        self.assertTrue(torch.all(realistic.wave_height > 0.0))
        obs = np.concatenate((obs, realistic.observe().numpy()))
        actions, _ = model.predict(obs, deterministic=True)
        heading, speed, _, throttle = M.action_to_setpoints(torch.from_numpy(obs), torch.from_numpy(actions))

        with tempfile.TemporaryDirectory() as tmp, patch.object(export_onnx, "RUNS_DIR", Path(tmp)):
            run_dir = Path(tmp) / "hybrid"
            model.save(run_dir / MT.CHECKPOINT_NAME)
            out = export_onnx.export_onnx(run_dir.name, run_dir / "policy.onnx")
            onnx.checker.check_model(str(out))
            meta = json.loads(out.with_suffix(".metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["training_mode"], "motorsailing")
            self.assertEqual(meta["obs_dim"], M.MOTORSAILING_OBS_DIM)
            self.assertEqual(meta["obs_schema_version"], M.MOTORSAILING_SCHEMA_VERSION)
            self.assertEqual(meta["action_dim"], M.MOTORSAILING_ACTION_DIM)
            self.assertEqual(meta["v_max_mps"], P.V_MAX_MPS)
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            session = ort.InferenceSession(str(out), sess_options=options, providers=["CPUExecutionProvider"])
            self.assertEqual(session.get_outputs()[0].shape, ["batch", M.MOTORSAILING_ACTION_DIM])
            actual, = session.run(None, {"obs": obs})
            single, = session.run(None, {"obs": obs[:1]})
            np.testing.assert_allclose(single, actual[:1], atol=1e-5)
            torch.testing.assert_close(
                S.wrap(torch.from_numpy(actual[:, 0]) * math.pi - heading), torch.zeros_like(heading),
                atol=1e-5, rtol=0,
            )
            np.testing.assert_allclose(actual[:, 1], 2.0 * (speed - P.V_MIN_MPS) / (P.V_MAX_MPS - P.V_MIN_MPS) - 1.0,
                                       atol=1e-5)
            np.testing.assert_allclose(actual[:, 2], throttle, atol=1e-5)

            invalid = sailing_train.make_model(sailing_train.SailingVecEnv(2, "cpu"), "cpu")
            invalid.save(run_dir / MT.CHECKPOINT_NAME)
            with self.assertRaisesRegex(ValueError, "action shape"):
                export_onnx.export_onnx(run_dir.name, out)


class MotorsailingExerciseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.runs = Path(tmp.name)
        cls.hybrid_id = "20261226_000002_motorsailing"
        cls.powered_id = "20261226_000001"
        hybrid = cls.runs / cls.hybrid_id
        powered = cls.runs / cls.powered_id
        hybrid.mkdir()
        powered.mkdir()
        env = MT.MotorsailingVecEnv(2, "cpu")
        model = MT.make_model(env, "cpu", n_steps=2, batch_size=4, seed=0)
        with torch.no_grad():
            model.policy.action_net.weight.zero_()
            model.policy.action_net.bias.copy_(torch.tensor([0.0, 1.0, 2.0 * M.PURE_MOTOR_THROTTLE - 1.0]))
        model.save(hybrid / MT.CHECKPOINT_NAME)
        (hybrid / "motorsailing_metrics.json").write_text(json.dumps({
            "mode": "motorsailing", "evaluation": {"policy": {"overall": {"success_rate": 1.0}}},
        }), encoding="utf-8")
        PPO("MlpPolicy", BoatNavEnv(), n_steps=2, batch_size=2, device="cpu").save(powered / "model")
        (powered / "metrics.json").write_text('{"mode": "navigate", "nav_score": 0.75}', encoding="utf-8")
        orphan = cls.runs / "orphan"
        orphan.mkdir()
        (orphan / "motorsailing_metrics.json").write_text("{}", encoding="utf-8")

        server = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.base = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def setUp(self) -> None:
        self.enterContext(patch.object(serve, "RUNS_DIR", self.runs))
        self.enterContext(patch.object(EX, "RUNS_DIR", self.runs))
        self.enterContext(patch.object(EX, "_session", None))
        self.enterContext(patch.dict(EX._model_cache, clear=True))
        self.enterContext(patch.dict("os.environ", {"BOAT_NAV_QUIET": "1"}))

    def request(self, path: str, payload: dict | None = None, status: int = 200) -> dict:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.code, status)
            return json.load(response)

    def test_run_listing_preserves_powered_latest_and_train_history(self) -> None:
        default = self.request("/api/runs")
        self.assertEqual([run["id"] for run in default["runs"]], [self.powered_id])
        self.assertEqual(default["latest"], self.powered_id)
        listing = self.request("/api/runs?include_motorsailing=1")
        self.assertEqual(listing["latest"], self.powered_id)
        hybrid, powered = listing["runs"]
        self.assertEqual((hybrid["id"], hybrid["mode"], hybrid["has_checkpoint"], hybrid["success_rate"]),
                         (self.hybrid_id, "motorsailing", True, 1.0))
        self.assertEqual((powered["id"], powered["mode"], powered["has_checkpoint"], powered["score"]),
                         (self.powered_id, "navigate", True, 0.75))
        self.assertEqual(self.request(f"/api/runs/{self.hybrid_id}")["metrics"]["mode"], "motorsailing")
        with patch.object(serve.TJ, "RUNS_DIR", self.runs):
            self.assertEqual([row["run_id"] for row in self.request("/api/history")["runs"]], [self.powered_id])

    def test_exercise_lifecycle(self) -> None:
        init = self.request("/api/exercise/init", {"run_id": self.hybrid_id})
        self.assertEqual(init["mode"], "motorsailing")
        self.assertEqual(init["wind"], dict(zip(("from_deg", "tws_mps"), EX.DEFAULT_WIND)))
        self.assertEqual([(v["x"], v["y"]) for v in init["vessels"]], EX.DEFAULT_STARTS)
        self.assertTrue(all(v["energy_per_km_wh"] is None for v in init["vessels"]))
        session = EX.get_session()
        self.assertIsInstance(session.sim, M.MotorsailingSim)
        self.assertEqual(session.sim.device.type, "cpu")

        wind = self.request("/api/exercise/wind", {"from_deg": -90.0, "tws_mps": 23.0})["wind"]
        self.assertEqual(wind, {"from_deg": 270.0, "tws_mps": S.TWS_MAX_MPS})
        torch.testing.assert_close(session.sim.tws, torch.full((3,), S.TWS_MAX_MPS))
        torch.testing.assert_close(session.sim.wind_from, torch.full((3,), 1.5 * math.pi))

        stepped = self.request("/api/exercise/step", {"steps": 6})
        self.assertEqual(self.request("/api/exercise/state"), stepped)
        self.assertEqual(stepped["wind"], wind)
        power = M.MOTOR_MAX_POWER_KW * M.PURE_MOTOR_THROTTLE**1.5
        cruise_speed = M.MOTOR_MAX_SPEED_MPS * math.sqrt(M.PURE_MOTOR_THROTTLE)
        baseline = power * 1000 / (3.6 * cruise_speed)
        for vessel in stepped["vessels"]:
            self.assertTrue(0.0 <= vessel["heading_deg"] <= 360.0)
            self.assertGreater(vessel["speed_mps"], 0.0)
            self.assertEqual(vessel["sail_trim"], 1.0)
            self.assertEqual(vessel["motor_throttle"], M.PURE_MOTOR_THROTTLE)
            self.assertAlmostEqual(vessel["power_kw"], power, places=3)
            self.assertAlmostEqual(vessel["energy_wh"], power * 6 * P.DT_S / 3.6, places=3)
            self.assertGreater(vessel["distance_m"], 0.0)
            self.assertEqual(vessel["pure_motor_wh_per_km"], round(baseline, 2))
            self.assertAlmostEqual(
                vessel["energy_savings_pct"], 100.0 * (1.0 - vessel["energy_per_km_wh"] / baseline), places=1,
            )
        center = stepped["vessels"][1]
        goal = self.request("/api/exercise/goal", {"x_m": center["x"], "y_m": center["y"]})
        self.assertTrue(goal["vessels"][1]["in_goal_zone"])
        frozen = self.request("/api/exercise/step", {"steps": 2})["vessels"][1]
        for key in ("x", "y", "distance_m", "energy_wh"):
            self.assertEqual(frozen[key], center[key])
        self.assertEqual(frozen["power_kw"], 0.0)
        spawned = self.request("/api/exercise/intruder", {"x_m": 10.0, "y_m": 20.0})
        self.assertEqual(spawned["contacts"], [])
        self.assertEqual(self.request("/api/exercise/intruders/clear", {})["contacts"], [])
        reset = self.request("/api/exercise/reset", {})
        self.assertEqual(reset["goal"], goal["goal"])
        self.assertEqual(reset["wind"], wind)
        self.assertEqual([(v["x"], v["y"]) for v in reset["vessels"]], EX.DEFAULT_STARTS)
        self.assertTrue(all(v["energy_wh"] == v["distance_m"] == 0.0 for v in reset["vessels"]))

    def test_wind_input_errors_and_powered_payload(self) -> None:
        wind = {"from_deg": 0.0, "tws_mps": 8.0}
        self.assertFalse(self.request("/api/exercise/wind", wind, status=409)["ok"])
        powered = self.request("/api/exercise/init", {"run_id": self.powered_id, "current_enabled": False})
        self.assertEqual(powered["mode"], "navigate")
        self.assertNotIn("wind", powered)
        self.assertNotIn("motor_throttle", powered["vessels"][0])
        self.assertIn("speed", powered["vessels"][0])
        self.assertIn("colregs", powered)
        self.assertFalse(self.request("/api/exercise/wind", wind, status=400)["ok"])

        self.request("/api/exercise/init", {"run_id": self.hybrid_id})
        for payload in ({}, {"from_deg": "north", "tws_mps": 8.0},
                        {"from_deg": 0.0, "tws_mps": "nan"}, {"from_deg": True, "tws_mps": 8.0}):
            with self.subTest(payload=payload):
                self.assertFalse(self.request("/api/exercise/wind", payload, status=400)["ok"])
        self.assertEqual(self.request("/api/exercise/state")["wind"], wind)


if __name__ == "__main__":
    unittest.main()
