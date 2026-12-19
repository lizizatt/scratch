import math
import unittest

import torch

from dynamics import PlanarDynamicsPlant, coeffs_from_plant, step_dynamics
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
