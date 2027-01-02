"""GPU batched sim parity and smoke tests."""

import math
import sys
import unittest
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import prepare as P
from colregs.clear_turn_teacher import TeacherConfig, teacher_actions
from env import BoatNavEnv
from rewards import StepRewardInput, compute_step_reward, reward_config_from_overrides
from sim_torch import COLREGS_TURN_WEIGHT, BatchedBoatSim, BatchedBoatSimConfig


def _clear_navigate_seed():
    seeds = P.load_eval_seeds(P.EVAL_SEEDS_PATH)
    for s in seeds:
        if s.mode == "navigate" and not s.contacts and s.category.startswith("clear/"):
            if not s.waypoint_events and s.goal_relocate_x_m is None:
                return s
    return seeds[0]


def _traffic_seed():
    seeds = P.load_eval_seeds(P.EVAL_SEEDS_PATH)
    for s in seeds:
        if s.contacts and s.mode == "navigate":
            return s
    raise unittest.SkipTest("no traffic seed")


def _relocate_seed():
    seeds = P.load_eval_seeds(P.EVAL_SEEDS_PATH)
    for s in seeds:
        if s.goal_relocate_x_m is not None:
            return s
    raise unittest.SkipTest("no goal-relocate seed")


def _multi_leg_seed():
    seeds = P.load_eval_seeds(P.EVAL_SEEDS_PATH)
    for s in seeds:
        if s.waypoint_events and len(s.waypoint_events) >= 2:
            return s
    raise unittest.SkipTest("no multi-leg seed")


class TestSimTorchParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not P.EVAL_SEEDS_PATH.exists():
            P.write_scenario_splits()

    def _make_pair(self, scenario, mode="navigate"):
        cpu = BoatNavEnv(
            mode=mode,
            scenario=scenario,
            training_randomize=False,
            current_enabled=False,
            dynamics_jitter=False,
            goal_hold_sec=0,
            max_episode_steps=600,
        )
        obs, _ = cpu.reset(seed=scenario.seed)
        cfg = BatchedBoatSimConfig(
            mode=mode,
            n_envs=1,
            max_episode_steps=600,
            goal_hold_sec=0,
            current_enabled=False,
            auto_reset=False,
        )
        gpu = BatchedBoatSim(cfg, device="cpu")
        gpu.sync_from_cpu_env(cpu)
        gpu_obs = gpu._pack_obs().cpu().numpy()[0]
        np.testing.assert_allclose(obs, gpu_obs, rtol=1e-4, atol=1e-4)
        return cpu, gpu

    def test_reset_obs_parity_navigate(self):
        seed = _clear_navigate_seed()
        self._make_pair(seed)

    def test_non_nominal_plant_obs_parity_on_reset_and_step(self):
        seed = _clear_navigate_seed()
        for preset in (P.PLANT_JETSKI, P.PLANT_CARGO_SHIP):
            plant = P.plant_from_dict(preset)
            cpu = BoatNavEnv(scenario=seed, current_enabled=False, nominal_plant=plant)
            cfg = BatchedBoatSimConfig(n_envs=1, current_enabled=False, nominal_plant=plant)
            sim = BatchedBoatSim(cfg, device="cpu")
            obs, _ = cpu.reset(seed=seed.seed)
            batched = sim.reset_to_scenarios([seed], seed=seed.seed)
            expected = P.encode_plant_obs(plant.tau_heading_s, plant.tau_speed_s, plant.max_yaw_rate_rps)
            self.assertTrue(all(expected))
            np.testing.assert_allclose(obs[P.OBS_PLANT_OFFSET:], expected, atol=1e-7)
            np.testing.assert_allclose(batched.numpy()[0], obs, atol=1e-6)
            action = np.array([0.2, 0.5], dtype=np.float32)
            obs, *_ = cpu.step(action)
            batched, *_ = sim.step(torch.from_numpy(action[None, :]))
            np.testing.assert_allclose(obs[P.OBS_PLANT_OFFSET:], expected, atol=1e-7)
            np.testing.assert_allclose(batched.numpy()[0], obs, atol=1e-6)

    def test_step_obs_reward_parity_navigate(self):
        seed = _clear_navigate_seed()
        cpu, gpu = self._make_pair(seed)
        rng = np.random.default_rng(42)
        for _ in range(30):
            action = rng.uniform(-1, 1, size=2).astype(np.float32)
            cpu_obs, cpu_r, term, trunc, _ = cpu.step(action)
            gpu_obs, gpu_r, term_t, trunc_t = gpu.step(
                __import__("torch").as_tensor(action.reshape(1, 2), dtype=__import__("torch").float32)
            )
            self.assertFalse(bool(term) or bool(trunc), "episode ended early in parity test")
            np.testing.assert_allclose(
                cpu_obs, gpu_obs.cpu().numpy()[0], rtol=2e-3, atol=2e-3,
                err_msg="obs drift",
            )
            self.assertAlmostEqual(cpu_r, float(gpu_r[0]), places=3, msg="reward drift")

    def test_step_parity_with_contacts(self):
        seed = _traffic_seed()
        cpu, gpu = self._make_pair(seed, mode="navigate")
        rng = np.random.default_rng(7)
        for _ in range(20):
            action = rng.uniform(-1, 1, size=2).astype(np.float32)
            cpu_obs, cpu_r, term, trunc, _ = cpu.step(action)
            import torch

            gpu_obs, gpu_r, _, _ = gpu.step(torch.as_tensor(action.reshape(1, 2)))
            if term or trunc:
                break
            np.testing.assert_allclose(cpu_obs, gpu_obs.cpu().numpy()[0], rtol=5e-3, atol=5e-3)
            self.assertAlmostEqual(cpu_r, float(gpu_r[0]), places=2)

    def test_hold_uses_ground_speed_in_current(self):
        for speed, expected_hold in ((0.0, 0), (8.0, 1)):
            with self.subTest(through_water_speed=speed):
                scenario = P.ScenarioSeed("hold", "navigate", 0, 0.0, speed, 0.0, -10.0, 0.0, 0.0)
                cpu, gpu = self._make_pair(scenario)
                cpu.water_current = P.WaterCurrent(vy_mps=-8.0)
                gpu.sync_from_cpu_env(cpu)
                action = np.array([0.0, 2 * speed / P.V_MAX_MPS - 1.0], dtype=np.float32)
                cpu_obs, cpu_reward, cpu_done, _, info = cpu.step(action)
                gpu_obs, gpu_reward, gpu_done, _ = gpu.step(torch.from_numpy(action[None, :]))
                self.assertTrue(info["in_goal_zone"])
                self.assertEqual(info["goal_hold_steps"], expected_hold)
                self.assertEqual(float(gpu.goal_hold_steps[0]), expected_hold)
                self.assertEqual(cpu_done, bool(expected_hold))
                self.assertEqual(bool(gpu_done[0]), cpu_done)
                self.assertAlmostEqual(float(gpu_reward[0]), cpu_reward, places=4)
                np.testing.assert_allclose(gpu_obs.numpy()[0], cpu_obs, atol=1e-6)
                self.assertEqual(cpu_obs[6], 10.0)

    def test_current_mixture_preserves_observation_scale(self):
        kwargs = dict(current_enabled=True, current_max_mps=10.0, current_prob=0.6)
        scenario = _clear_navigate_seed()
        cpu = BoatNavEnv(scenario=scenario, **kwargs)
        cpu_obs = np.stack([cpu.reset(seed=s)[0].copy() for s in range(128)])
        sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=128, **kwargs), device="cpu")
        gpu_obs = sim.reset(seed=0).numpy()
        for obs in (cpu_obs, gpu_obs):
            calm = obs[:, 6] == 0.0
            self.assertGreater(int(calm.sum()), 24)
            self.assertLess(int(calm.sum()), 80)
            np.testing.assert_array_equal(obs[calm, 7:9], np.tile([0, 1], (calm.sum(), 1)))
            self.assertEqual(obs[:, 6].max(), 10.0)

    def test_dense_sog_reward_matches_cpu_and_respects_zone_and_safety(self):
        ranges = torch.tensor([10.0, 10.0, 60.0, 10.0])
        speeds = torch.tensor([0.5, 2.0, 0.5, 0.5])
        in_goal = ranges < P.GOAL_SUCCESS_RANGE_M
        unsafe = torch.tensor([0.0, 0.0, 0.0, 1.0])
        sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=4), device="cpu")
        sim.speed[:] = speeds
        sim.cur_speed.fill_(2.0)
        sim.cur_cos.fill_(-1.0)
        sim.prev_goal_range[:] = ranges
        actions = torch.zeros(4, 2)
        zeros = torch.zeros(4)
        expected = torch.tensor([0.3 * math.exp(-1), 0.3, 0.0, 0.0])
        values = []
        for weight in (0.0, 0.3):
            sim.goal_hold_steps.fill_(1)
            cfg = reward_config_from_overrides({"in_zone_sog_shaping": weight})
            sim.reward_cfg = cfg
            batch, _ = sim._compute_rewards(
                actions, ranges, in_goal, zeros, zeros, zeros.bool(), unsafe, zeros,
            )
            cpu = []
            for i, distance in enumerate(ranges.tolist()):
                inp = StepRewardInput(
                    own=P.VesselState(speed_mps=float(speeds[i])), goal_x=0, goal_y=distance,
                    water_current=P.WaterCurrent(vy_mps=-2.0), curr_goal_range=distance,
                    initial_goal_range=distance, prev_goal_range=distance, goal_hold_steps=1,
                    step_count=1, max_steps=330, action=actions[i].numpy(),
                    prev_action=actions[i].numpy(), in_goal_zone=bool(in_goal[i]),
                    threat=0, cpa_penalty=0, collision=False, cpa_unsafe=bool(unsafe[i]),
                )
                out = compute_step_reward(inp, reward_config=cfg, include_breakdown=True)
                self.assertEqual("in_zone_sog_shaping" in out.breakdown, bool(weight and expected[i]))
                cpu.append(out.reward)
            values.append((torch.tensor(cpu), batch))
        for on, off in zip(values[1], values[0]):
            torch.testing.assert_close(on - off, expected, atol=1e-6, rtol=0)

    def test_current_mixture_rejects_invalid_parameters(self):
        for kwargs in ({"current_max_mps": float("inf")}, {"current_prob": 1.1}):
            with self.subTest(**kwargs):
                with self.assertRaisesRegex(ValueError, next(iter(kwargs))):
                    BoatNavEnv(**kwargs)
                with self.assertRaisesRegex(ValueError, next(iter(kwargs))):
                    BatchedBoatSim(BatchedBoatSimConfig(**kwargs), device="cpu")


class TestSlowHullSampling(unittest.TestCase):
    def test_mixture_overrepresents_slow_presets_without_losing_coverage(self):
        for slow, nominal in ((0.0, 0.0), (0.5, 0.0), (0.4, 0.15)):
            sim = BatchedBoatSim(BatchedBoatSimConfig(
                n_envs=2048, dynamics_jitter=True, slow_hull_fraction=slow, nominal_hull_fraction=nominal,
            ), device="cpu")
            sim.reset(seed=42)
            observed = torch.stack((sim.tau_h, sim.tau_s, sim.max_yaw), dim=1)
            for preset, expected_share in ((P.PLANT_FREIGHTER, slow / 2),
                                           (P.PLANT_CARGO_SHIP, slow / 2),
                                           (P.PLANT_NOMINAL, nominal)):
                p = P.plant_from_dict(preset)
                target = torch.tensor([p.tau_heading_s, p.tau_speed_s, p.max_yaw_rate_rps])
                share = torch.isclose(observed, target).all(dim=1).float().mean().item()
                self.assertLess(abs(share - expected_share), 0.05)
            self.assertTrue((sim.tau_h < 1).any())
            self.assertTrue(((sim.tau_h > 3) & (sim.tau_h < 4)).any())

    def test_rejects_invalid_mixture(self):
        for fraction in (-0.1, 1.0, float("nan")):
            with self.assertRaisesRegex(ValueError, "must be in"):
                BatchedBoatSim(BatchedBoatSimConfig(
                    dynamics_jitter=True, slow_hull_fraction=fraction,
                ), device="cpu")
        with self.assertRaisesRegex(ValueError, "requires dynamics_jitter"):
            BatchedBoatSim(BatchedBoatSimConfig(slow_hull_fraction=0.5), device="cpu")
        with self.assertRaisesRegex(ValueError, "leave continuous coverage"):
            BatchedBoatSim(BatchedBoatSimConfig(
                dynamics_jitter=True, slow_hull_fraction=0.5, nominal_hull_fraction=0.5,
            ), device="cpu")

    def test_explicit_mixture_rehearses_all_five_vessels(self):
        fractions = dict(cargo_ship=0.45, freighter=0.15, nominal_usv=0.10, patrol_craft=0.075, jetski=0.075)
        sim = BatchedBoatSim(BatchedBoatSimConfig(
            n_envs=4096, dynamics_jitter=True, vessel_hull_fractions=fractions,
        ), device="cpu")
        sim.reset(seed=42)
        observed = torch.stack((sim.tau_h, sim.tau_s, sim.max_yaw), dim=1)
        exact_hull = torch.zeros(sim.n, dtype=torch.bool)
        for name, fraction in fractions.items():
            plant = P.plant_from_dict(P.VESSEL_CLASS_PLANTS[name])
            target = torch.tensor([plant.tau_heading_s, plant.tau_speed_s, plant.max_yaw_rate_rps])
            exact = torch.isclose(observed, target).all(dim=1)
            self.assertAlmostEqual(exact.float().mean().item(), fraction, delta=0.03, msg=name)
            exact_hull |= exact
        self.assertAlmostEqual((~exact_hull).float().mean().item(), 1.0 - sum(fractions.values()), delta=0.03)

    def test_zero_explicit_mixture_matches_continuous_jitter(self):
        baseline = BatchedBoatSim(BatchedBoatSimConfig(n_envs=16, dynamics_jitter=True), device="cpu")
        zero_mix = BatchedBoatSim(BatchedBoatSimConfig(
            n_envs=16, dynamics_jitter=True, vessel_hull_fractions={"cargo_ship": 0.0},
        ), device="cpu")
        torch.testing.assert_close(baseline.reset(seed=42), zero_mix.reset(seed=42))

    def test_rejects_invalid_explicit_mixture(self):
        for kwargs, error in (
            ({"vessel_hull_fractions": {"cargo": 0.2}}, "unknown vessel class"),
            ({"vessel_hull_fractions": {"cargo_ship": -0.1}}, "nonnegative"),
            ({"vessel_hull_fractions": {"cargo_ship": float("nan")}}, "nonnegative"),
            ({"vessel_hull_fractions": {"cargo_ship": 0.8, "freighter": 0.2}}, "continuous coverage"),
            ({"vessel_hull_fractions": {"cargo_ship": 0.2}, "slow_hull_fraction": 0.5}, "cannot be combined"),
            ({"vessel_hull_fractions": {"cargo_ship": 0.2}, "dynamics_jitter": False}, "requires dynamics_jitter"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, error):
                BatchedBoatSim(BatchedBoatSimConfig(**({"dynamics_jitter": True} | kwargs)), device="cpu")

    def test_slow_jitter_bias_increases_intermediate_hull_coverage(self):
        sizes = []
        for bias in (0.0, 0.75):
            sim = BatchedBoatSim(BatchedBoatSimConfig(
                n_envs=4096, dynamics_jitter=True, slow_jitter_fraction=bias,
            ), device="cpu")
            sim.reset(seed=42)
            yaw = torch.rad2deg(sim.max_yaw)
            sizes.append(int(((yaw > 3.5) & (yaw < 6.0)).sum()))
            self.assertTrue((yaw > 22.0).any())
        self.assertGreater(sizes[1], 2 * sizes[0])

    def test_slow_jitter_requires_enabled_dynamics_and_a_valid_fraction(self):
        with self.assertRaisesRegex(ValueError, "requires dynamics_jitter"):
            BatchedBoatSim(BatchedBoatSimConfig(slow_jitter_fraction=0.75), device="cpu")
        for bias in (-0.1, 1.01, float("nan")):
            with self.subTest(bias=bias), self.assertRaisesRegex(ValueError, "slow_jitter_fraction"):
                BatchedBoatSim(BatchedBoatSimConfig(dynamics_jitter=True, slow_jitter_fraction=bias), device="cpu")


class TestStallPenalty(unittest.TestCase):
    def test_reward_config_penalizes_nominal_hull_stall(self):
        def reward(weight):
            cfg = reward_config_from_overrides({"stall_penalty": weight})
            sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=1, reward_config=cfg), device="cpu")
            sim.reset(seed=0)
            sim.speed.zero_()
            sim.cmd_speed.zero_()
            sim.prev_goal_range.fill_(75.0)
            zeros = torch.zeros(1)
            return float(sim._compute_rewards(
                torch.zeros(1, 2), torch.tensor([75.0]), zeros.bool(),
                zeros, zeros, zeros.bool(), zeros, zeros,
            )[0][0])

        self.assertAlmostEqual(reward(0.1) - reward(0.0), -0.1, places=5)

    def test_reward_config_stall_penalty_matches_cpu(self):
        ranges = torch.tensor([75.0, 49.0, 200.0, 75.0, 75.0])
        speeds = torch.tensor([0.0, 0.0, 0.0, 1.0, 0.0])
        commands = torch.tensor([0.0, 0.0, 0.0, 0.0, 1.0])
        in_goal = ranges < P.GOAL_SUCCESS_RANGE_M
        sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=len(ranges)), device="cpu")
        sim.speed[:] = speeds
        sim.cmd_speed[:] = commands
        sim.prev_goal_range[:] = ranges
        zeros = torch.zeros_like(ranges)
        actions = torch.zeros(len(ranges), 2)
        expected = torch.tensor([-0.25, 0.0, 0.0, 0.0, 0.0])
        rewards = []
        for weight in (0.0, 0.25):
            cfg = reward_config_from_overrides({"stall_penalty": weight})
            sim.reward_cfg = cfg
            sim.goal_hold_steps.zero_()
            batch, _ = sim._compute_rewards(
                actions, ranges, in_goal, zeros, zeros, zeros.bool(), zeros, zeros,
            )
            cpu = []
            for i, distance in enumerate(ranges.tolist()):
                inp = StepRewardInput(
                    own=P.VesselState(speed_mps=float(speeds[i]), cmd_speed_mps=float(commands[i])),
                    goal_x=0, goal_y=distance, water_current=P.WaterCurrent(),
                    curr_goal_range=distance, initial_goal_range=distance, prev_goal_range=distance,
                    goal_hold_steps=0, step_count=1, max_steps=330, action=actions[i].numpy(),
                    prev_action=actions[i].numpy(), in_goal_zone=bool(in_goal[i]),
                    threat=0, cpa_penalty=0, collision=False,
                )
                out = compute_step_reward(inp, reward_config=cfg)
                self.assertEqual(out.breakdown.get("stall_penalty", 0.0), float(expected[i]) if weight else 0.0)
                cpu.append(out.reward)
            rewards.append((torch.tensor(cpu), batch))
        for on, off in zip(rewards[1], rewards[0]):
            torch.testing.assert_close(on - off, expected, atol=1e-6, rtol=0)

    def test_penalty_only_applies_to_stopped_slow_hulls_commanding_stop_near_goal(self):
        ranges = torch.tensor([75.0, 49.0, 201.0, 75.0, 75.0, 75.0])
        n = len(ranges)
        actions = torch.zeros(n, 2)
        zeros = torch.zeros(n)

        def rewards(weight):
            sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=n, stall_penalty=weight), device="cpu")
            sim.speed[3] = 1.0
            sim.cmd_speed[4] = 1.0
            sim.max_yaw[:] = math.radians(P.PLANT_CARGO_SHIP["max_yaw_rate_deg_s"])
            sim.max_yaw[-1] = math.radians(P.PLANT_NOMINAL["max_yaw_rate_deg_s"])
            return sim._compute_rewards(
                actions, ranges, ranges < P.GOAL_SUCCESS_RANGE_M, zeros, zeros, zeros.bool(), zeros, zeros,
            )[0]

        torch.testing.assert_close(rewards(0.6) - rewards(0.0), torch.tensor([-0.6, 0, 0, 0, 0, 0]))

    def test_rejects_invalid_penalty(self):
        for weight in (-0.1, float("inf"), float("nan")):
            with self.subTest(weight=weight), self.assertRaisesRegex(ValueError, "stall_penalty"):
                BatchedBoatSim(BatchedBoatSimConfig(stall_penalty=weight), device="cpu")


class TestColregsShaping(unittest.TestCase):
    def test_turn_shaping_direction_and_threat_gates(self):
        cases = (
            (0, 100, 180, 4, True),     # head-on
            (60, 60, -90, 4, True),    # crossing starboard
            (-60, 60, 90, 4, True),    # crossing port
            (60, 60, 45, 8, True),     # opening
            (0, 1000, 180, 4, True),   # beyond TCPA horizon
            (400, 120, -90, 4, True),  # outside CPA warning range
            (0, 100, 180, 4, False),   # masked contact
            (30, 100, 0, 0, True),     # stationary contact
        )
        sim = BatchedBoatSim(BatchedBoatSimConfig(mode="all", n_envs=len(cases)), device="cpu")
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.c_active.zero_()
        for i, (x, y, cog, sog, active) in enumerate(cases):
            sim.c_x[i, 0] = x
            sim.c_y[i, 0] = y
            sim.c_cog[i, 0] = math.radians(cog)
            sim.c_sog[i, 0] = sog
            sim.c_radius[i, 0] = P.OWN_RADIUS_M
            sim.c_active[i, 0] = active

        sim.yaw_rate.copy_(sim.max_yaw)
        starboard = sim._contact_metrics()[-1]
        self.assertTrue(torch.all(starboard[:2] > 0.0))
        self.assertTrue(torch.all(starboard[:2] <= COLREGS_TURN_WEIGHT))
        torch.testing.assert_close(starboard[2:], torch.zeros_like(starboard[2:]))
        sim.yaw_rate.neg_()
        port = sim._contact_metrics()[-1]
        sim.yaw_rate.zero_()
        delay = sim._contact_metrics()[-1]
        self.assertTrue(torch.all(delay[:2] < 0.0))
        torch.testing.assert_close(delay[2:], torch.zeros_like(delay[2:]))
        torch.testing.assert_close(port, delay - starboard)
        sim.c_active.zero_()
        sim.yaw_rate.copy_(sim.max_yaw)
        self.assertFalse(bool(sim._contact_metrics()[-1].any()))

    def test_clear_turn_is_awarded_once_in_starboard_direction_across_wrap(self):
        sim = BatchedBoatSim(BatchedBoatSimConfig(mode="avoid", n_envs=2), device="cpu")
        sim.reset(seed=0)
        give_way = torch.zeros_like(sim.c_active)
        give_way[:, 0] = True
        severity = torch.ones(2)

        sim.heading = torch.deg2rad(torch.tensor([179.0, -179.0]))
        initial = sim.heading.clone()
        sim._clear_turn_reward(give_way, severity, initial)
        sim.heading = torch.deg2rad(torch.tensor([-175.0, 175.0]))
        first_turn = sim._clear_turn_reward(give_way, severity, initial)
        self.assertGreater(float(first_turn[0]), 0.0)
        self.assertLess(float(first_turn[1]), 0.0)
        torch.testing.assert_close(torch.rad2deg(sim._turn_peak), torch.full((2,), 6.0))

        repeated = sim._clear_turn_reward(give_way, severity, sim.heading)
        self.assertEqual(float(repeated[0]), 0.0)
        sim._finalize_reset(torch.tensor([0]))
        self.assertFalse(bool(sim._give_way_contacts[0].any()))
        self.assertEqual(float(sim._turn_sweep[0]), 0.0)
        self.assertGreater(float(sim._clear_turn_reward(give_way, severity, initial)[0]), 0.0)

        inactive = torch.zeros_like(give_way)
        self.assertFalse(bool(sim._clear_turn_reward(inactive, severity, sim.heading).any()))
        self.assertFalse(bool(sim._turn_made.any()))
        self.assertFalse(bool(sim._turn_sweep.any()))

    def test_meander_penalizes_excess_reversals_and_wide_monotonic_turn(self):
        sim = BatchedBoatSim(BatchedBoatSimConfig(mode="avoid", n_envs=2), device="cpu")
        sim.reset(seed=0)
        give_way = torch.zeros_like(sim.c_active)
        give_way[:, 0] = True
        severity = torch.ones(2)
        sim.heading.zero_()
        sim._clear_turn_reward(give_way, severity, sim.heading)
        for angle in (15.0, 30.0):
            previous = sim.heading
            sim.heading = torch.full((2,), math.radians(angle))
            sim._clear_turn_reward(give_way, severity, previous)
        previous = sim.heading
        sim.heading = torch.deg2rad(torch.tensor([10.0, 55.0]))
        self.assertFalse(bool(sim._clear_turn_reward(give_way, severity, previous).any()))
        previous = sim.heading
        sim.heading = torch.deg2rad(torch.tensor([0.0, 65.0]))
        self.assertTrue(bool((sim._clear_turn_reward(give_way, severity, previous) < 0.0).all()))
        torch.testing.assert_close(torch.rad2deg(sim._turn_sweep), torch.tensor([60.0, 65.0]))
        self.assertFalse(bool(sim._clear_turn_reward(give_way, severity, sim.heading).any()))

    def test_encounter_stays_active_after_projected_risk_clears_until_opening(self):
        sim = BatchedBoatSim(BatchedBoatSimConfig(mode="avoid", n_envs=1), device="cpu")
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 0.0
        sim.c_y[:, 0] = 100.0
        sim.c_sog[:, 0] = 4.0
        sim.c_cog[:, 0] = math.pi
        sim.c_radius[:, 0] = P.OWN_RADIUS_M
        self.assertGreater(float(sim._contact_metrics()[0][0]), 0.0)
        sim.c_x[:, 0] = 600.0
        sim.heading.fill_(math.radians(6.0))
        cpa_penalty, _, _, _, shaping = sim._contact_metrics()
        self.assertEqual(float(cpa_penalty[0]), 0.0)
        self.assertGreater(float(shaping[0]), 0.0)
        sim.c_y[:, 0] = -200.0
        self.assertEqual(float(sim._contact_metrics()[-1][0]), 0.0)
        self.assertFalse(bool(sim._give_way_contacts.any()))

    def test_encounter_window_holds_until_closest_approach_and_does_not_relatch(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=1, colregs_encounter_window=True), device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 0.0
        sim.c_y[:, 0] = 300.0
        sim.c_sog[:, 0] = 4.0
        sim.c_cog[:, 0] = math.pi
        sim.c_radius[:, 0] = P.OWN_RADIUS_M
        sim._contact_metrics()
        self.assertTrue(bool(sim._give_way_contacts[0, 0]))

        sim.c_x[:, 0] = 200.0
        sim.c_y[:, 0] = 150.0
        sim._contact_metrics()
        self.assertTrue(bool(sim._give_way_contacts[0, 0]))
        sim.c_y[:, 0] = -300.0
        sim._contact_metrics()
        self.assertFalse(bool(sim._give_way_contacts.any()))

        sim.c_x[:, 0] = 0.0
        sim.c_y[:, 0] = 300.0
        sim._contact_metrics()
        self.assertFalse(bool(sim._give_way_contacts.any()))
        sim._finalize_reset(torch.tensor([0]))
        self.assertFalse(bool(sim._encounter_done.any()))

    def test_clear_outcome_is_scored_when_the_encounter_ends(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=2, colregs_clear_outcome_weight=10.0), device="cpu",
        )
        sim.reset(seed=0)
        give_way = torch.zeros_like(sim.c_active)
        give_way[:, 0] = True
        severity = torch.ones(2)
        sim.heading.zero_()
        sim.yaw_rate.zero_()
        sim._clear_turn_reward(give_way, severity, sim.heading)
        previous = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([15.0, 2.0]))
        sim._clear_turn_reward(give_way, severity, previous)

        inactive = torch.zeros_like(give_way)
        ended = sim._clear_turn_reward(inactive, severity, sim.heading)
        torch.testing.assert_close(ended, torch.tensor([10.0, -10.0]))
        self.assertFalse(bool(sim._clear_turn_reward(inactive, severity, sim.heading).any()))

    def test_teacher_overrides_only_give_way_and_overtaking_contacts(self):
        cases = (
            (0.0, 400.0, 180.0, 8.0, True),    # head-on
            (0.0, 200.0, 0.0, 2.0, True),      # overtaking
            (0.0, 400.0, 180.0, 8.0, False),   # masked contact
            (0.0, 2000.0, 180.0, 8.0, True),   # beyond the avoidance range
        )
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=len(cases), current_enabled=False), device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.goal_x.zero_()
        sim.goal_y.fill_(3000.0)
        sim.speed.fill_(8.0)
        sim.c_active.zero_()
        for i, (x, y, cog, sog, active) in enumerate(cases):
            sim.c_x[i, 0] = x
            sim.c_y[i, 0] = y
            sim.c_cog[i, 0] = math.radians(cog)
            sim.c_sog[i, 0] = sog
            sim.c_radius[i, 0] = P.OWN_RADIUS_M
            sim.c_active[i, 0] = active
        cfg = TeacherConfig()
        base = torch.full((len(cases), 2), 0.5)

        actions = teacher_actions(sim._pack_obs(), base, cfg)

        self.assertAlmostEqual(float(actions[0, 0]), cfg.crossing_offset_deg / 180.0)
        self.assertAlmostEqual(float(actions[0, 1]), 0.5)
        self.assertAlmostEqual(float(actions[1, 0]), cfg.overtaking_offset_deg / 180.0)
        speed = P.V_MIN_MPS + (float(actions[1, 1]) + 1.0) / 2.0 * (P.V_MAX_MPS - P.V_MIN_MPS)
        self.assertAlmostEqual(speed, cfg.overtaking_speed_mps, places=5)
        torch.testing.assert_close(actions[2:], base[2:])

    def test_overtaking_off_starboard_bow_does_not_shape_turns(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=2, current_enabled=False), device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 40.0
        sim.c_y[:, 0] = 120.0
        sim.c_cog[:, 0] = 0.0
        sim.c_sog[:, 0] = 2.0
        sim.c_radius[:, 0] = P.OWN_RADIUS_M
        sim.yaw_rate.copy_(sim.max_yaw)
        sim.yaw_rate[1].neg_()

        cpa_penalty, _, _, _, shaping = sim._contact_metrics()
        self.assertTrue(torch.all(cpa_penalty > 0.0))
        torch.testing.assert_close(shaping, torch.zeros_like(shaping))

    def test_heading_commitment_rewards_hold_and_penalizes_reversal(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(
                mode="avoid",
                n_envs=2,
                colregs_heading_commit_weight=0.5,
                colregs_turn_reversal_weight=0.2,
            ),
            device="cpu",
        )
        sim.reset(seed=0)
        give_way = torch.zeros_like(sim.c_active)
        give_way[:, 0] = True
        severity = torch.ones(2)
        sim.heading.zero_()
        sim.yaw_rate.zero_()
        sim._clear_turn_reward(give_way, severity, sim.heading)

        # Both envs make a clear 15-deg starboard turn.
        previous = sim.heading.clone()
        sim.heading.fill_(math.radians(15.0))
        first = sim._clear_turn_reward(give_way, severity, previous)
        self.assertTrue(bool((first > 0.0).all()))

        # Env 0 holds steady at 15 deg; env 1 reverses back to 8 deg.
        previous = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([15.0, 8.0]))
        sim.yaw_rate = torch.tensor([0.0, -0.1])
        follow = sim._clear_turn_reward(give_way, severity, previous)
        self.assertGreater(float(follow[0]), 0.0)
        self.assertLess(float(follow[1]), 0.0)

    def test_head_on_starboard_bias_rewards_starboard_and_penalizes_port(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(
                mode="avoid",
                n_envs=2,
                colregs_head_on_starboard_weight=1.0,
            ),
            device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 0.0
        sim.c_y[:, 0] = 150.0
        sim.c_cog[:, 0] = math.pi
        sim.c_sog[:, 0] = 4.0
        sim.c_radius[:, 0] = P.OWN_RADIUS_M

        sim.yaw_rate = torch.tensor([float(sim.max_yaw[0]), -float(sim.max_yaw[1])])
        shaping = sim._contact_metrics(sim.heading.clone())[-1]
        self.assertGreater(float(shaping[0]), COLREGS_TURN_WEIGHT)
        self.assertLess(float(shaping[1]), -COLREGS_TURN_WEIGHT)

    def test_overtaking_commit_accepts_either_side_and_penalizes_reversal(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(
                mode="avoid",
                n_envs=2,
                current_enabled=False,
                colregs_overtaking_commit=True,
                colregs_heading_commit_weight=0.4,
                colregs_turn_reversal_weight=0.2,
            ),
            device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(6.0)
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 10.0
        sim.c_y[:, 0] = 120.0
        sim.c_cog[:, 0] = 0.0
        sim.c_sog[:, 0] = 2.0
        sim.c_radius[:, 0] = P.OWN_RADIUS_M

        # Initial detection: symmetric, no directional starboard bias while waiting.
        sim.yaw_rate = torch.tensor([float(sim.max_yaw[0]), -float(sim.max_yaw[1])])
        initial_r = sim._contact_metrics(sim.heading.clone())[-1]
        torch.testing.assert_close(initial_r[0], initial_r[1])

        # Env 0 commits starboard (+10 deg), env 1 commits port (-10 deg): both get clear-turn bonus.
        prev = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([10.0, -10.0]))
        sim.yaw_rate.zero_()
        commit_r = sim._contact_metrics(prev)[-1]
        self.assertTrue(bool((commit_r > 0.0).all()))
        torch.testing.assert_close(sim._turn_commit_sign, torch.tensor([1.0, -1.0]))

        # Env 0 holds (+10 deg); env 1 reverses toward 0 (-4 deg).
        prev = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([10.0, -4.0]))
        follow_r = sim._contact_metrics(prev)[-1]
        self.assertGreater(float(follow_r[0]), 0.0)
        self.assertLess(float(follow_r[1]), 0.0)

    def test_starboard_crossing_resets_prior_port_overtake_commit(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(
                mode="avoid",
                n_envs=1,
                current_enabled=False,
                colregs_overtaking_commit=True,
                colregs_turn_reversal_weight=0.4,
            ),
            device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(6.0)
        sim.c_active.zero_()
        # Slot 0: overtaken vessel ahead; ownship commits to a port overtake (-10 deg).
        sim.c_active[0, 0] = True
        sim.c_x[0, 0] = 0.0
        sim.c_y[0, 0] = 120.0
        sim.c_cog[0, 0] = 0.0
        sim.c_sog[0, 0] = 2.0
        sim.c_radius[0, 0] = P.OWN_RADIUS_M
        sim._contact_metrics(sim.heading.clone())
        prev = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([-10.0]))
        sim._contact_metrics(prev)
        self.assertEqual(float(sim._turn_commit_sign[0]), -1.0)

        # Slot 1: starboard crossing contact enters while port overtake is still active.
        sim.c_active[0, 1] = True
        sim.c_x[0, 1] = 120.0
        sim.c_y[0, 1] = 120.0
        sim.c_cog[0, 1] = -math.pi / 2
        sim.c_sog[0, 1] = 6.0
        sim.c_radius[0, 1] = P.OWN_RADIUS_M
        prev = sim.heading.clone()
        sim.heading = torch.deg2rad(torch.tensor([-2.0]))  # +8 deg starboard turn
        sim.yaw_rate = torch.tensor([float(sim.max_yaw[0])])
        r = sim._contact_metrics(prev)[-1]
        self.assertGreater(float(r[0]), 0.0)
        self.assertEqual(float(sim._turn_commit_sign[0]), 1.0)

    def test_head_on_beyond_900m_still_activates_give_way_shaping(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=1, current_enabled=False),
            device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(10.0)
        sim.c_active.zero_()
        sim.c_active[0, 0] = True
        sim.c_x[0, 0] = 0.0
        sim.c_y[0, 0] = 1100.0
        sim.c_cog[0, 0] = math.pi
        sim.c_sog[0, 0] = 10.0
        sim.c_radius[0, 0] = P.OWN_RADIUS_M
        sim.yaw_rate = torch.tensor([float(sim.max_yaw[0])])
        r = sim._contact_metrics(sim.heading.clone())[-1]
        self.assertTrue(bool(sim._give_way_contacts[0, 0]))
        self.assertGreater(float(r[0]), 0.0)

    def test_step_reward_favors_starboard_in_head_on(self):
        sim = BatchedBoatSim(
            BatchedBoatSimConfig(mode="avoid", n_envs=2, current_enabled=False), device="cpu",
        )
        sim.reset(seed=0)
        sim.x.zero_()
        sim.y.zero_()
        sim.heading.zero_()
        sim.speed.fill_(4.0)
        sim.goal_x.zero_()
        sim.goal_y.fill_(500.0)
        sim._finalize_reset(torch.arange(2))
        sim.c_active.zero_()
        sim.c_active[:, 0] = True
        sim.c_x[:, 0] = 0.0
        sim.c_y[:, 0] = 100.0
        sim.c_cog[:, 0] = math.pi
        sim.c_sog[:, 0] = 4.0
        sim.c_radius[:, 0] = P.OWN_RADIUS_M

        _, rewards, _, _ = sim.step(torch.tensor([[0.03, 0.0], [-0.03, 0.0]]))
        self.assertGreater(float(rewards[0]), float(rewards[1]))


class TestMissionParity(unittest.TestCase):
    """GPU mission machinery vs CPU NavigationMission on seeded scenarios."""

    @classmethod
    def setUpClass(cls):
        if not P.EVAL_SEEDS_PATH.exists():
            P.write_scenario_splits()

    def _run_paired(self, scenario, steps=120, goal_hold_sec=5):
        cpu = BoatNavEnv(
            mode="navigate",
            scenario=scenario,
            training_randomize=False,
            current_enabled=False,
            dynamics_jitter=False,
            goal_hold_sec=goal_hold_sec,
            max_episode_steps=600,
        )
        cpu.reset(seed=scenario.seed)
        cfg = BatchedBoatSimConfig(
            mode="navigate",
            n_envs=1,
            max_episode_steps=600,
            goal_hold_sec=goal_hold_sec,
            current_enabled=False,
            auto_reset=False,
        )
        gpu = BatchedBoatSim(cfg, device="cpu")
        gpu.sync_from_cpu_env(cpu)
        rng = np.random.default_rng(scenario.seed)
        saw_goal_change = False
        for _ in range(steps):
            action = rng.uniform(-1, 1, size=2).astype(np.float32)
            cpu_obs, cpu_r, term, trunc, info = cpu.step(action)
            gpu_obs, gpu_r, term_t, trunc_t = gpu.step(
                torch.as_tensor(action.reshape(1, 2), dtype=torch.float32)
            )
            saw_goal_change = saw_goal_change or bool(info.get("goal_changed"))
            np.testing.assert_allclose(
                cpu_obs, gpu_obs.cpu().numpy()[0], rtol=5e-3, atol=5e-3,
                err_msg="obs drift across mission boundary",
            )
            self.assertAlmostEqual(cpu_r, float(gpu_r[0]), places=2)
            self.assertEqual(bool(term), bool(term_t[0]))
            self.assertEqual(bool(trunc), bool(trunc_t[0]))
            if term or trunc:
                break
        return saw_goal_change

    def test_goal_relocate_parity(self):
        seed = _relocate_seed()
        saw_change = self._run_paired(seed, steps=200)
        self.assertTrue(saw_change, "relocate trigger never fired in parity window")

    def test_multi_leg_parity(self):
        seed = _multi_leg_seed()
        self._run_paired(seed, steps=200)

    def test_destination_parity_on_exact_reset_and_waypoint_transition(self):
        multi_leg = P.ScenarioSeed(
            "two_targets", "navigate", 3, 0.0, 0.0, 0.0, 0.0, 0.0, 100.0,
            waypoint_events=[
                {"goal_x_m": 0.0, "goal_y_m": 100.0, "trigger": "start"},
                {"goal_x_m": 200.0, "goal_y_m": 0.0, "trigger": "delay_sec",
                 "delay_sec_min": 2.0, "delay_sec_max": 2.0},
            ],
        )
        single_leg = P.ScenarioSeed("one_target", "navigate", 4, 0.0, 0.0, 0.0, 0.0, 0.0, 400.0)
        cpu = BoatNavEnv(scenario=multi_leg, training_randomize=False, current_enabled=False)
        sim = BatchedBoatSim(BatchedBoatSimConfig(n_envs=2, auto_reset=False), device="cpu")
        scalar_obs, _ = cpu.reset(seed=multi_leg.seed)
        batched_obs = sim.reset_to_scenarios([multi_leg, single_leg], seed=multi_leg.seed).numpy()
        np.testing.assert_allclose(scalar_obs, batched_obs[0], atol=1e-6)
        np.testing.assert_allclose(scalar_obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], [0, 1, 0.05, 1])
        dest = slice(P.OBS_DEST_OFFSET, P.OBS_PLANT_OFFSET)
        np.testing.assert_allclose(scalar_obs[dest], [1, 0, 0.1, 1], atol=1e-7)
        np.testing.assert_array_equal(
            batched_obs[1, P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], batched_obs[1, dest]
        )
        destination = scalar_obs[dest].copy()
        action = np.array([0.0, -1.0], dtype=np.float32)
        for _ in range(2):
            scalar_obs, _, _, _, info = cpu.step(action)
            batched_obs, _, _, _ = sim.step(torch.tensor([action.tolist()] * 2))
            np.testing.assert_allclose(scalar_obs, batched_obs[0].numpy(), atol=1e-6)
        self.assertTrue(info["goal_changed"])
        np.testing.assert_array_equal(scalar_obs[dest], destination)
        np.testing.assert_array_equal(scalar_obs[P.OBS_GOAL_OFFSET:P.OBS_DEST_OFFSET], destination)


class TestTrainingFeatures(unittest.TestCase):
    """Batched training features: seeds, jitter, noise, contact diversity."""

    @classmethod
    def setUpClass(cls):
        if not P.TRAIN_SEEDS_PATH.exists():
            P.write_scenario_splits()
        cls.train_seeds = P.load_train_seeds()

    def _make(self, **kwargs):
        defaults = dict(
            mode="avoid",
            n_envs=64,
            max_episode_steps=300,
            goal_hold_sec=0,
            current_enabled=False,
        )
        defaults.update(kwargs)
        cfg = BatchedBoatSimConfig(**defaults)
        return BatchedBoatSim(cfg, device="cpu")

    def test_seed_bank_spawns_match_scenarios(self):
        avoid_seeds = [s for s in self.train_seeds if s.contacts][:50]
        sim = self._make(train_seeds=avoid_seeds)
        sim.reset(seed=123)
        own_xy = {(round(s.own_x_m, 3), round(s.own_y_m, 3)) for s in avoid_seeds}
        for i in range(sim.n):
            key = (round(float(sim.x[i]), 3), round(float(sim.y[i]), 3))
            self.assertIn(key, own_xy, f"env {i} spawned off-bank at {key}")

    def test_contact_count_in_train_range(self):
        avoid_seeds = [s for s in self.train_seeds if s.contacts][:50]
        sim = self._make(train_seeds=avoid_seeds, train_max_contacts=4)
        sim.reset(seed=7)
        counts = sim.c_active.sum(dim=1)
        self.assertTrue(bool((counts >= 1).all()))
        self.assertTrue(bool((counts <= 4).all()))

    def test_dynamics_jitter_varies_plant(self):
        sim = self._make(mode="navigate", dynamics_jitter=True, n_envs=1024)
        sim.reset(seed=3)
        self.assertGreater(float(sim.tau_h.std()), 0.1)
        lo, hi = P.PLANT_JETSKI["tau_heading_s"], P.PLANT_CARGO_SHIP["tau_heading_s"]
        self.assertTrue(bool((sim.tau_h >= lo).all() and (sim.tau_h <= hi).all()))
        speed_lo, speed_hi = P.PLANT_JETSKI["tau_speed_s"], P.PLANT_CARGO_SHIP["tau_speed_s"]
        self.assertTrue(bool((sim.tau_s >= speed_lo).all() and (sim.tau_s <= speed_hi).all()))
        yaw_lo = math.radians(P.PLANT_CARGO_SHIP["max_yaw_rate_deg_s"])
        yaw_hi = math.radians(P.PLANT_JETSKI["max_yaw_rate_deg_s"])
        self.assertTrue(bool((sim.max_yaw >= yaw_lo - 1e-6).all()))
        self.assertTrue(bool((sim.max_yaw <= yaw_hi + 1e-6).all()))
        for samples, lower, upper in (
            (sim.tau_h, lo, hi),
            (sim.tau_s, speed_lo, speed_hi),
            (sim.max_yaw, yaw_lo, yaw_hi),
        ):
            self.assertAlmostEqual(
                float(samples.log().mean()), math.log(math.sqrt(lower * upper)), delta=0.08,
            )

    def test_dynamics_jitter_matches_correlated_formula(self):
        sim = self._make(mode="navigate", dynamics_jitter=True)
        sim.reset(seed=19)
        generator = torch.Generator().manual_seed(19)
        scale = torch.rand(sim.n, generator=generator)
        for samples, jetski, cargo in (
            (sim.tau_h, 0.6, 12.0),
            (sim.tau_s, 0.8, 15.0),
            (torch.rad2deg(sim.max_yaw), 45.0, 3.5),
        ):
            perturbation = torch.rand(sim.n, generator=generator) * 0.4 - 0.2
            expected = (jetski * (cargo / jetski) ** scale * perturbation.exp()).clamp(
                min(jetski, cargo), max(jetski, cargo),
            )
            torch.testing.assert_close(samples, expected)

    def test_no_jitter_uses_nominal_plant(self):
        sim = self._make(mode="navigate")
        sim.reset(seed=3)
        self.assertAlmostEqual(float(sim.tau_h[0]), P.TAU_HEADING_S, places=5)
        self.assertAlmostEqual(float(sim.tau_s[0]), P.TAU_SPEED_S, places=5)

    def test_contact_obs_noise_perturbs_range(self):
        sim_clean = self._make()
        sim_noisy = self._make(contact_obs_noise_m=20.0)
        obs_c = sim_clean.reset(seed=11).cpu().numpy()
        obs_n = sim_noisy.reset(seed=11).cpu().numpy()
        base = P.OBS_OWN_DIM + P.OBS_CURRENT_DIM
        rng_cols = [base + k * P.OBS_CONTACT_DIM + 2 for k in range(P.N_MAX_CONTACTS)]
        mask = obs_c[:, P.OBS_MASK_OFFSET : P.OBS_MASK_OFFSET + P.N_MAX_CONTACTS] > 0
        diff = np.abs(obs_c[:, rng_cols] - obs_n[:, rng_cols])[mask]
        self.assertGreater(float(diff.max()), 1e-4)

    def test_vessel_class_diversity_random_contacts(self):
        sim = self._make()
        sim.reset(seed=5)
        radii = sim.c_radius[sim.c_active].cpu().numpy()
        self.assertGreater(len(np.unique(np.round(radii, 2))), 1)

    def test_stretch_goals_present_with_bank(self):
        nav_seeds = [
            s
            for s in self.train_seeds
            if not s.contacts and not s.waypoint_events and s.goal_relocate_x_m is None
        ][:30]
        if not nav_seeds:
            raise unittest.SkipTest("no plain navigate train seeds")
        sim = self._make(mode="navigate", train_seeds=nav_seeds, n_envs=256)
        sim.reset(seed=9)
        seed_goals = {(round(s.goal_x_m, 3), round(s.goal_y_m, 3)) for s in nav_seeds}
        off_bank = 0
        for i in range(sim.n):
            key = (round(float(sim.goal_x[i]), 3), round(float(sim.goal_y[i]), 3))
            if key not in seed_goals:
                off_bank += 1
        frac = off_bank / sim.n
        self.assertGreater(frac, 0.05, "stretch goal resampling never triggered")
        self.assertLess(frac, 0.5, "too many goals resampled (expected ~20%)")

    def test_training_resets_load_waypoint_missions(self):
        multi = P.ScenarioSeed(
            "two_targets", "navigate", 3, 0.0, 0.0, 0.0, 0.0, 0.0, 100.0,
            waypoint_events=[
                {"goal_x_m": 0.0, "goal_y_m": 100.0, "trigger": "start"},
                {"goal_x_m": 200.0, "goal_y_m": 0.0, "trigger": "hold_complete"},
            ],
        )
        sim = self._make(train_seeds=[multi], n_envs=8)
        sim.reset(seed=0)
        self.assertEqual(sim.m_count.tolist(), [2] * 8)
        self.assertEqual(sim.goal_y.tolist(), [100.0] * 8)
        self.assertEqual(sim.dest_x.tolist(), [200.0] * 8)

        cpu = BoatNavEnv(train_seeds=[multi], current_enabled=False, goal_hold_sec=0)
        cpu.reset(seed=0)
        self.assertFalse(cpu.mission.is_on_final_leg())
        self.assertEqual((cpu.goal_x, cpu.goal_y), (0.0, 100.0))
        self.assertEqual((cpu.dest_x, cpu.dest_y), (200.0, 0.0))
        self.assertEqual(cpu.max_steps, int(sim.max_steps_t[0]))

    def test_stretch_reset_replaces_mission_goal(self):
        single = P.ScenarioSeed("one_target", "navigate", 4, 0.0, 0.0, 0.0, 0.0, 0.0, 400.0)
        sim = self._make(train_seeds=[single], n_envs=256)
        sim.reset(seed=0)
        self.assertTrue(bool((sim.goal_y != 400.0).any()))
        torch.testing.assert_close(sim.m_goal_x[:, 0], sim.goal_x)
        torch.testing.assert_close(sim.m_goal_y[:, 0], sim.goal_y)
        torch.testing.assert_close(sim.dest_x, sim.goal_x)
        torch.testing.assert_close(sim.dest_y, sim.goal_y)

    def test_zero_heading_offset_steers_at_goal(self):
        seed = P.ScenarioSeed("east", "navigate", 5, 0.0, 0.0, 0.0, 0.0, 400.0, 0.0)
        cpu = BoatNavEnv(scenario=seed, training_randomize=False, current_enabled=False)
        cpu.reset(seed=seed.seed)
        gpu = self._make(mode="navigate", n_envs=1)
        gpu.sync_from_cpu_env(cpu)
        action = np.array([0.0, 0.0], dtype=np.float32)
        cpu.step(action)
        gpu.step(torch.as_tensor(action.reshape(1, 2)))
        self.assertAlmostEqual(cpu.own.cmd_heading_rad, math.pi / 2, places=5)
        self.assertAlmostEqual(float(gpu.cmd_heading[0]), math.pi / 2, places=5)

    def test_autoreset_returns_fresh_obs(self):
        sim = self._make(mode="navigate", n_envs=4, max_episode_steps=3)
        sim.reset(seed=1)
        actions = torch.zeros(4, 2)
        for _ in range(3):
            obs, _, term, trunc = sim.step(actions)
        done = (term | trunc).cpu().numpy()
        self.assertTrue(done.all(), "expected truncation at max steps")
        self.assertIsNotNone(sim.last_terminal_obs)
        # After reset, step_count restarts and obs reflects new episode start.
        self.assertTrue(bool((sim.step_count == 0).all()))
        term_obs = sim.last_terminal_obs.cpu().numpy()
        fresh = obs.cpu().numpy()
        self.assertFalse(np.allclose(term_obs, fresh), "obs not repacked after reset")


class TestBatchedVecEnv(unittest.TestCase):
    def test_sb3_vecenv_smoke(self):
        from batched_boat_vecenv import make_gpu_vec_env

        env = make_gpu_vec_env(n_envs=8, mode="navigate", device="cpu", goal_hold_sec=0)
        obs = env.reset()
        self.assertEqual(obs.shape, (8, P.OBS_DIM))
        import numpy as np

        actions = np.zeros((8, 2), dtype=np.float32)
        env.step_async(actions)
        obs2, rews, dones, infos = env.step_wait()
        self.assertEqual(obs2.shape, (8, P.OBS_DIM))
        self.assertEqual(rews.shape, (8,))
        self.assertEqual(dones.shape, (8,))
        self.assertEqual(len(infos), 8)
        env.close()

    def test_done_infos_have_sb3_keys(self):
        from batched_boat_vecenv import make_gpu_vec_env

        env = make_gpu_vec_env(
            n_envs=4, mode="navigate", device="cpu", goal_hold_sec=0, max_episode_steps=3
        )
        env.reset()
        import numpy as np

        actions = np.zeros((4, 2), dtype=np.float32)
        infos = None
        for _ in range(4):
            env.step_async(actions)
            _, _, dones, infos = env.step_wait()
            if dones.any():
                break
        self.assertTrue(dones.all())
        for info in infos:
            self.assertIn("terminal_observation", info)
            self.assertIn("TimeLimit.truncated", info)
            self.assertIn("episode", info)
            self.assertEqual(info["episode"]["l"], 3)
            self.assertTrue(info["TimeLimit.truncated"])
        env.close()


class TestVecenvBackend(unittest.TestCase):
    def test_gpu_backend_resolves(self):
        from vecenv_util import resolve_vecenv_backend

        self.assertEqual(resolve_vecenv_backend(32, "gpu"), "gpu")
        self.assertEqual(resolve_vecenv_backend(1, "subproc"), "dummy")


if __name__ == "__main__":
    unittest.main()
