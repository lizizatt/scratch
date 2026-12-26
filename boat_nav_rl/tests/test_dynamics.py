import math
import unittest

import numpy as np
import torch

from dynamics import PlanarDynamicsPlant, coeffs_from_plant, step_dynamics
import prepare as P
from prepare import PlantParams, VesselState


class TestPlanarDynamics(unittest.TestCase):
    def test_scalar_and_batched_plant_match_across_envelope(self):
        params = [PlantParams(1.5, 2.0, 22), PlantParams(8, 10, 6)]
        states = [
            VesselState(x_m=10, heading_rad=3.0, speed_mps=4),
            VesselState(y_m=-5, heading_rad=-3.0, speed_mps=2),
        ]
        plants = [
            PlanarDynamicsPlant(p.tau_heading_s, p.tau_speed_s, p.max_yaw_rate_rps)
            for p in params
        ]

        def tensor(values):
            return torch.tensor(values, dtype=torch.float64)

        attrs = ("x_m", "y_m", "heading_rad", "speed_mps", "sway_mps", "yaw_rate_rps")
        batch = [tensor([getattr(s, name) for s in states]) for name in attrs]
        coeffs = coeffs_from_plant(
            tensor([p.tau_heading_s for p in params]),
            tensor([p.tau_speed_s for p in params]),
            tensor([p.max_yaw_rate_rps for p in params]),
        )
        targets = [-2.0, 2.0]
        speeds = [0.0, 6.0]
        for plant, state, target, speed in zip(plants, states, targets, speeds):
            plant.apply_command(state, target, speed)
        for _ in range(15):
            for plant, state in zip(plants, states):
                plant.step(state, 1.0)
            batch = step_dynamics(coeffs, *batch, tensor(targets), tensor(speeds), dt=1.0)
            for name, actual in zip(attrs, batch):
                torch.testing.assert_close(actual, tensor([getattr(s, name) for s in states]))
        self.assertLess(states[0].speed_mps, 0.01)
        self.assertTrue(-math.pi <= states[0].heading_rad < 0)
        self.assertNotEqual(states[1].sway_mps, 0.0)


class TestSpeedEnvelope(unittest.TestCase):
    def _steady_turn(self, plant, speed):
        state = VesselState(speed_mps=speed)
        for _ in range(60):
            plant.apply_command(state, state.heading_rad + 2.0, speed)
            plant.step(state, 1.0)
        return state

    def test_speed_limit_is_30_knots(self):
        self.assertAlmostEqual(P.V_MAX_MPS * 3600.0 / 1852.0, 30.0)
        self.assertEqual(P.action_to_command(np.array([0.0, 1.0]))[1], P.V_MAX_MPS)
        for cls in (PlanarDynamicsPlant, P.TransferFunctionPlant):
            plant, state = cls(), VesselState()
            plant.apply_command(state, 0.0, 100.0)
            for _ in range(60):
                plant.step(state, 1.0)
            self.assertAlmostEqual(state.speed_mps, P.V_MAX_MPS, places=3)

    def test_turning_radius_grows_with_speed(self):
        r_max = P.MAX_YAW_RATE_RPS
        for cls in (PlanarDynamicsPlant, P.TransferFunctionPlant):
            for speed in (4.0, 8.0, 12.0, P.V_MAX_MPS):
                state = self._steady_turn(cls(), speed)
                # The plant cap up to 8 m/s, then constant lateral acceleration.
                expected = r_max * min(1.0, 8.0 / state.speed_mps)
                self.assertAlmostEqual(state.yaw_rate_rps, expected, places=3)

    def test_batched_limit_matches_scalar_above_reference_speed(self):
        plant = PlanarDynamicsPlant()
        state = VesselState(speed_mps=P.V_MAX_MPS)
        batch = [torch.tensor([v], dtype=torch.float64) for v in (0, 0, 0, P.V_MAX_MPS, 0, 0)]
        coeffs = coeffs_from_plant(*(
            torch.tensor([v], dtype=torch.float64)
            for v in (P.TAU_HEADING_S, P.TAU_SPEED_S, P.MAX_YAW_RATE_RPS)
        ))
        plant.apply_command(state, 2.0, P.V_MAX_MPS)
        for _ in range(10):
            plant.step(state, 1.0)
            batch = step_dynamics(
                coeffs, *batch, torch.tensor([2.0], dtype=torch.float64),
                torch.tensor([P.V_MAX_MPS], dtype=torch.float64), dt=1.0,
            )
            self.assertAlmostEqual(float(batch[5]), state.yaw_rate_rps, places=9)
            self.assertAlmostEqual(float(batch[3]), state.speed_mps, places=9)
