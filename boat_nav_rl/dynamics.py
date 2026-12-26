"""Planar surge, sway and yaw plant, shared by scalar and batched simulation."""

from __future__ import annotations

import math
from typing import NamedTuple

from prepare import (
    MAX_YAW_RATE_RPS,
    TAU_HEADING_S,
    TAU_SPEED_S,
    TURN_REF_SPEED_MPS,
    V_MAX_MPS,
    V_MIN_MPS,
    TransferFunctionPlant,
    VesselState,
    yaw_rate_limit,
)


class PlantCoefficients(NamedTuple):
    tau_heading: float
    tau_speed: float
    max_yaw_rate: float


def coeffs_from_plant(tau_heading, tau_speed, max_yaw_rate):
    # Values can be scalars or tensors with one value per environment.
    return PlantCoefficients(tau_heading, tau_speed, max_yaw_rate)


def _scalar_clamp(value, low, high):
    return min(high, max(low, value))


def _wrap_angle(angle):
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _advance(coeffs, x, y, heading, u, v, r, cmd_heading, cmd_speed, dt, clamp, sin, cos):
    substeps = max(1, math.ceil(dt / 0.1))
    h = dt / substeps
    tau_h = clamp(coeffs.tau_heading, 1e-3, math.inf)
    tau_s = clamp(coeffs.tau_speed, 1e-3, math.inf)
    max_r = coeffs.max_yaw_rate
    max_thrust = 0.16 * V_MAX_MPS + 0.035 * V_MAX_MPS**2 + V_MAX_MPS / tau_s
    for _ in range(substeps):
        surge_drag = (0.16 + 0.035 * abs(u)) * u
        sway_drag = (0.8 + 0.15 * abs(v)) * v
        yaw_drag = (0.6 + 0.4 * abs(r)) * r
        turn_limit = yaw_rate_limit(max_r, u, clamp)
        desired_r = clamp(_wrap_angle(cmd_heading - heading) / tau_h, -turn_limit, turn_limit)

        # Thrust and rudder invert the axial drag and track the legacy setpoints,
        # subject to finite reverse thrust and reduced steering authority at low flow.
        thrust = clamp(surge_drag + (cmd_speed - u) / tau_s, -0.35 * max_thrust, max_thrust)
        rudder_limit = max_r * (0.8 + 3.0 * u / TURN_REF_SPEED_MPS)
        rudder = clamp(yaw_drag + (desired_r - r) / 0.35, -rudder_limit, rudder_limit)
        u, v, r = (
            clamp(u + h * (thrust - surge_drag + v * r), V_MIN_MPS, V_MAX_MPS),
            v + h * (-sway_drag - u * r),
            r + h * (rudder - yaw_drag),
        )
        turn_limit = yaw_rate_limit(max_r, u, clamp)
        r = clamp(r, -turn_limit, turn_limit)
        heading = _wrap_angle(heading + h * r)
        sh, ch = sin(heading), cos(heading)
        x = x + h * (u * sh + v * ch)
        y = y + h * (u * ch - v * sh)
    return x, y, heading, u, v, r


def step_dynamics(coeffs, x, y, heading, u, v, r, cmd_heading, cmd_speed, *, dt):
    """Step a batch of water-relative states without changing the input tensors."""
    import torch

    def clamp(value, low, high):
        if isinstance(low, torch.Tensor) != isinstance(high, torch.Tensor):
            if isinstance(low, torch.Tensor):
                return torch.maximum(value, low).clamp(max=high)
            return torch.minimum(value, high).clamp(min=low)
        return torch.clamp(value, low, high)

    return _advance(
        coeffs, x, y, heading, u, v, r, cmd_heading, cmd_speed, dt, clamp, torch.sin, torch.cos,
    )


class PlanarDynamicsPlant(TransferFunctionPlant):
    def __init__(
        self,
        tau_heading_s: float = TAU_HEADING_S,
        tau_speed_s: float = TAU_SPEED_S,
        max_yaw_rate_rps: float = MAX_YAW_RATE_RPS,
    ) -> None:
        super().__init__(tau_heading_s, tau_speed_s, max_yaw_rate_rps)
        self.coeffs = coeffs_from_plant(tau_heading_s, tau_speed_s, max_yaw_rate_rps)

    def step(self, state: VesselState, dt: float) -> None:
        (
            state.x_m, state.y_m, state.heading_rad, state.speed_mps,
            state.sway_mps, state.yaw_rate_rps,
        ) = _advance(
            self.coeffs, state.x_m, state.y_m, state.heading_rad, state.speed_mps,
            state.sway_mps, state.yaw_rate_rps, state.cmd_heading_rad, state.cmd_speed_mps,
            dt, _scalar_clamp, math.sin, math.cos,
        )
