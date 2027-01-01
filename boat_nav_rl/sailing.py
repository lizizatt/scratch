"""Sailing controller mode: wind, polar speeds, no-go zone, tacking/gybing.

One batched Torch simulator serves GPU training and CPU evaluation. The
observation layout is separate from the powered-boat schema and must match the
BNRL_SAILING_* section of interface/boat_nav_rl_interface.h.

Angles are compass style (0 = north, +CW). Wind direction is where it blows from.
TWA = heading - wind_from: positive is starboard of the wind.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch

import prepare as P

SAILING_SCHEMA_VERSION = 2
SAILING_OBS_DIM = 26
SAILING_V1_OBS_DIM = 19
# The trailing absolute wind direction is only used to turn actions into headings.
SAILING_POLICY_FEATURES = SAILING_OBS_DIM - 2
SAILING_OBS_WIND_FROM_OFFSET = SAILING_POLICY_FEATURES
SAILING_OBS_WAYPOINT_OFFSET = 8
SAILING_OBS_DEST_OFFSET = 12

SPEED_SCALE_MPS = 8.0  # speed normalization, independent of the powered-boat limit
WIND_SCALE_MPS = 16.0
TWS_MIN_MPS = 0.0
TWS_MAX_MPS = 12.0
NEAR_RANGE_SCALE_M = 200.0
NO_GO_DEG = 40.0

POLAR_TWA_DEG = (40.0, 45.0, 52.0, 60.0, 75.0, 90.0, 110.0, 120.0, 135.0, 150.0, 165.0, 180.0)
POLAR_TWS_MPS = (0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0)
# Steady-state boat speed (m/s) by [TWS][TWA]; a generic cruising monohull.
POLAR_SPEED_MPS = (
    (0.0,) * len(POLAR_TWA_DEG),
    (0.8, 0.95, 1.05, 1.15, 1.25, 1.3, 1.3, 1.25, 1.1, 0.9, 0.75, 0.65),
    (1.6, 1.9, 2.1, 2.3, 2.5, 2.6, 2.6, 2.5, 2.2, 1.8, 1.5, 1.3),
    (2.2, 2.6, 2.9, 3.1, 3.4, 3.5, 3.6, 3.5, 3.2, 2.7, 2.3, 2.1),
    (2.6, 3.0, 3.4, 3.6, 3.9, 4.0, 4.2, 4.1, 3.9, 3.5, 3.0, 2.8),
    (2.8, 3.3, 3.6, 3.9, 4.2, 4.4, 4.7, 4.7, 4.5, 4.1, 3.7, 3.4),
    (2.9, 3.4, 3.8, 4.0, 4.4, 4.7, 5.1, 5.2, 5.1, 4.7, 4.2, 3.9),
)

TAU_HELM_S = 2.0
TAU_ACCEL_S = 5.0
TAU_DECEL_S = 8.0
MAX_YAW_RATE_RPS = math.radians(15.0)
STEERAGE_SPEED_MPS = 1.5
MIN_STEERAGE = 0.3  # backed sails can always turn a stalled boat slowly
GYBE_SPEED_FACTOR = 0.85
SUBSTEPS = 5
GRAVITY_MPS2 = 9.81
K_HEEL = 1.8
C_HEEL = 1.4
K_PITCH = 2.8
C_PITCH = 1.8
MAX_HEEL = math.pi / 3
MAX_PITCH = math.pi / 6
HEEL_SCALE = MAX_HEEL
PITCH_SCALE = MAX_PITCH
HEEL_RATE_SCALE = 1.0
PITCH_RATE_SCALE = 1.0
WAVE_HEIGHT_SCALE = 2.0
GUST_TAU_S = 8.0
SHIFT_TAU_S = 15.0
TURBULENCE_TAU_S = 2.0
GUST_SPEED_FRACTION = 0.12
WIND_SHIFT_STD_RAD = math.radians(6.0)
ARRIVAL_RADIUS_M = P.GOAL_SUCCESS_RANGE_M
MAX_STEPS = 900

LEG_MIN_M = 150.0
LEG_MAX_M = 700.0

W_PROGRESS_PER_M = 0.1
W_ARRIVAL = 10.0
W_TIME = 0.05
W_SMOOTH = 0.05
W_MANEUVER = 0.3


def wrap(angle: torch.Tensor) -> torch.Tensor:
    return torch.remainder(angle + math.pi, 2.0 * math.pi) - math.pi


def _interp(x: torch.Tensor, nodes: Sequence[float], values: Sequence[torch.Tensor]) -> torch.Tensor:
    """Clamped piecewise-linear interpolation using only ONNX-friendly arithmetic."""
    out = values[0] + 0.0 * x
    for i in range(len(nodes) - 1):
        frac = ((x - nodes[i]) / (nodes[i + 1] - nodes[i])).clamp(0.0, 1.0)
        out = out + (values[i + 1] - values[i]) * frac
    return out


def polar_speed(twa_rad: torch.Tensor, tws_mps: torch.Tensor) -> torch.Tensor:
    """Steady-state boat speed; zero inside the no-go zone."""
    twa_deg = wrap(twa_rad).abs() * (180.0 / math.pi)
    rows = [
        _interp(twa_deg, POLAR_TWA_DEG, [twa_deg.new_tensor(v) for v in row])
        for row in POLAR_SPEED_MPS
    ]
    speed = _interp(tws_mps, POLAR_TWS_MPS, rows)
    return torch.where(twa_deg < NO_GO_DEG - 1e-3, torch.zeros_like(speed), speed)


def apparent_wind(
    twa: torch.Tensor, tws: torch.Tensor, speed: torch.Tensor
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Return (apparent wind angle off the bow, apparent wind speed)."""
    along = tws * torch.cos(twa) + speed
    across = tws * torch.sin(twa)
    return torch.atan2(across, along), torch.hypot(along, across)


def pack_sailing_obs(
    *,
    x: torch.Tensor,
    y: torch.Tensor,
    heading: torch.Tensor,
    speed: torch.Tensor,
    yaw_rate: torch.Tensor,
    wind_from: torch.Tensor,
    tws: torch.Tensor,
    wp_x: torch.Tensor,
    wp_y: torch.Tensor,
    dest_x: torch.Tensor,
    dest_y: torch.Tensor,
    current_x: torch.Tensor,
    current_y: torch.Tensor,
    heel: torch.Tensor,
    pitch: torch.Tensor,
    heel_rate: torch.Tensor,
    pitch_rate: torch.Tensor,
    wave_height: torch.Tensor,
    wave_from: torch.Tensor,
) -> torch.Tensor:
    twa = wrap(heading - wind_from)
    awa, aws = apparent_wind(twa, tws, speed)

    def mark(mx: torch.Tensor, my: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        rel = torch.atan2(mx - x, my - y) - wind_from
        return torch.sin(rel), torch.cos(rel), torch.hypot(mx - x, my - y)

    wp_sin, wp_cos, wp_range = mark(wp_x, wp_y)
    d_sin, d_cos, d_range = mark(dest_x, dest_y)
    ws, wc = torch.sin(wind_from), torch.cos(wind_from)
    scale = max(P.CURRENT_MAX_MPS, 1e-6)
    obs = torch.stack(
        (
            torch.sin(twa),
            torch.cos(twa),
            torch.sin(awa),
            torch.cos(awa),
            aws / WIND_SCALE_MPS,
            tws / WIND_SCALE_MPS,
            speed / SPEED_SCALE_MPS,
            yaw_rate / MAX_YAW_RATE_RPS,
            wp_sin,
            wp_cos,
            (wp_range / P.RANGE_SCALE_M).clamp(max=1.0),
            (wp_range / NEAR_RANGE_SCALE_M).clamp(max=1.0),
            d_sin,
            d_cos,
            (d_range / P.RANGE_SCALE_M).clamp(max=1.0),
            (current_x * ws + current_y * wc) / scale,
            (current_x * wc - current_y * ws) / scale,
            heel / HEEL_SCALE,
            pitch / PITCH_SCALE,
            heel_rate / HEEL_RATE_SCALE,
            pitch_rate / PITCH_RATE_SCALE,
            wave_height / WAVE_HEIGHT_SCALE,
            torch.sin(wave_from - wind_from),
            torch.cos(wave_from - wind_from),
            ws,
            wc,
        ),
        dim=-1,
    )
    return torch.nan_to_num(obs).clamp(-10.0, 10.0)


def policy_observation(obs: torch.Tensor, obs_dim: int) -> torch.Tensor:
    if obs_dim == SAILING_V1_OBS_DIM:
        return torch.cat((obs[..., : SAILING_V1_OBS_DIM - 2], obs[..., -2:]), dim=-1)
    if obs_dim != SAILING_OBS_DIM:
        raise ValueError(f"Unsupported sailing policy observation width: {obs_dim}")
    return obs


def waypoint_bearing_from_obs(obs: torch.Tensor) -> torch.Tensor:
    off, wf = SAILING_OBS_WAYPOINT_OFFSET, SAILING_OBS_WIND_FROM_OFFSET
    return wrap(
        torch.atan2(obs[..., off], obs[..., off + 1]) + torch.atan2(obs[..., wf], obs[..., wf + 1])
    )


def action_to_setpoints(
    obs: torch.Tensor, action: torch.Tensor
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Map policy actions to (absolute heading, speed setpoint, sail trim)."""
    heading = wrap(waypoint_bearing_from_obs(obs) + action[..., 0] * math.pi)
    trim = (action[..., 1] + 1.0) * 0.5
    wf = SAILING_OBS_WIND_FROM_OFFSET
    wind_from = torch.atan2(obs[..., wf], obs[..., wf + 1])
    speed = trim * polar_speed(heading - wind_from, obs[..., 5] * WIND_SCALE_MPS)
    return heading, speed, trim


@dataclass(frozen=True)
class SailingCase:
    """A deterministic course: start at the origin, round the waypoint, finish at dest."""

    category: str
    wind_from: float
    tws: float
    heading: float
    speed: float
    wp_x: float
    wp_y: float
    dest_x: float
    dest_y: float
    current_x: float = 0.0
    current_y: float = 0.0
    wave_height: Optional[float] = None
    wave_period: Optional[float] = None
    wave_from: Optional[float] = None
    wave_phase: Optional[float] = None
    gust_speed_fraction: float = GUST_SPEED_FRACTION
    wind_shift_std_rad: float = WIND_SHIFT_STD_RAD


# Mark direction relative to the wind, in degrees.
EVAL_LEG_ANGLES = {
    "upwind": (0.0, 15.0, -15.0, 30.0, -30.0),
    "close_reach": (60.0, -60.0),
    "beam_reach": (90.0, -90.0),
    "broad_reach": (135.0, -135.0),
    "downwind": (180.0, 165.0, -165.0),
}
EVAL_TWS = (4.0, 6.0, 8.0, 10.0, 12.0)
EVAL_RANGES_M = (300.0, 600.0)
COURSE_CATEGORY = "windward_leeward"
CALM_WIND_CATEGORY = "calm_wind"


def build_eval_cases(
    seed: int = 7100, current_mps: float = 0.0, *, calm_wind: bool = False,
) -> List[SailingCase]:
    rng = np.random.default_rng(seed)
    cases: List[SailingCase] = []

    def add(category: str, first_deg: float, second_deg: Optional[float], tws: float, dist: float) -> None:
        wind_from = float(rng.uniform(-math.pi, math.pi))
        heading = float(rng.uniform(-math.pi, math.pi))
        speed = float(rng.uniform(0.5, 2.5))
        bearing = wind_from + math.radians(first_deg)
        wp = (dist * math.sin(bearing), dist * math.cos(bearing))
        dest = wp
        if second_deg is not None:
            back = wind_from + math.radians(second_deg)
            dest = (wp[0] + dist * math.sin(back), wp[1] + dist * math.cos(back))
        cur_dir = float(rng.uniform(-math.pi, math.pi))
        cases.append(
            SailingCase(
                category, wind_from, tws, heading, speed, wp[0], wp[1], dest[0], dest[1],
                current_mps * math.sin(cur_dir), current_mps * math.cos(cur_dir),
            )
        )

    if calm_wind:
        for angle in (0.0, 90.0, 180.0):
            for dist in EVAL_RANGES_M:
                add(CALM_WIND_CATEGORY, angle, None, 0.0, dist)
        return cases
    for category, angles in EVAL_LEG_ANGLES.items():
        for angle in angles:
            for tws in EVAL_TWS:
                for dist in EVAL_RANGES_M:
                    add(category, angle, None, tws, dist)
    for tws in EVAL_TWS:
        for dist in (300.0, 450.0, 600.0):
            add(COURSE_CATEGORY, 0.0, 180.0, tws, dist)
    return cases


class SailingSim:
    """Batched sailing environment; all state lives on `device`."""

    maneuver_penalty = W_MANEUVER

    def __init__(
        self,
        n_envs: int,
        device: str = "cpu",
        *,
        max_steps: int = MAX_STEPS,
        current_enabled: bool = True,
        gusts_enabled: bool = True,
        waves_enabled: bool = True,
        turbulence_enabled: bool = True,
        seed: int = 0,
    ) -> None:
        self.n = int(n_envs)
        self.device = torch.device(device)
        self.max_steps = int(max_steps)
        self.current_enabled = current_enabled
        self.gusts_enabled = gusts_enabled
        self.waves_enabled = waves_enabled
        self.turbulence_enabled = turbulence_enabled
        self.rng = torch.Generator(device=self.device)
        self.rng.manual_seed(int(seed))
        for name in (
            "x", "y", "heading", "speed", "yaw_rate", "wind_from", "tws", "wp_x", "wp_y",
            "dest_x", "dest_y", "current_x", "current_y", "prev_range", "prev_a0", "tack_side",
            "base_tws", "base_wind_from", "gust_speed", "wind_shift",
            "heel", "heel_rate", "pitch", "pitch_rate", "sway",
            "wave_height", "wave_period", "wave_from", "wave_phase",
            "gust_speed_fraction", "wind_shift_std_rad",
            "surge_turbulence", "sway_turbulence", "yaw_turbulence",
        ):
            setattr(self, name, torch.zeros(self.n, device=self.device))
        self.wave_period.fill_(4.0)
        self.step_count = torch.zeros(self.n, dtype=torch.long, device=self.device)
        self.on_final = torch.ones(self.n, dtype=torch.bool, device=self.device)

    def _uniform(self, m: int, lo: float, hi: float) -> torch.Tensor:
        return torch.rand(m, device=self.device, generator=self.rng) * (hi - lo) + lo

    def reset_indices(self, idx: torch.Tensor) -> None:
        m = idx.numel()
        self.x[idx] = 0.0
        self.y[idx] = 0.0
        self.base_wind_from[idx] = self._uniform(m, -math.pi, math.pi)
        self.base_tws[idx] = self._uniform(m, TWS_MIN_MPS, TWS_MAX_MPS)
        self.heading[idx] = self._uniform(m, -math.pi, math.pi)
        self.speed[idx] = self._uniform(m, 0.0, 3.0)
        bearing = self._uniform(m, -math.pi, math.pi)
        dist = self._uniform(m, LEG_MIN_M, LEG_MAX_M)
        wp_x, wp_y = dist * torch.sin(bearing), dist * torch.cos(bearing)
        self.wp_x[idx] = wp_x
        self.wp_y[idx] = wp_y
        two_leg = self._uniform(m, 0.0, 1.0) < 0.5
        bearing2 = self._uniform(m, -math.pi, math.pi)
        dist2 = self._uniform(m, LEG_MIN_M, LEG_MAX_M)
        self.dest_x[idx] = torch.where(two_leg, wp_x + dist2 * torch.sin(bearing2), wp_x)
        self.dest_y[idx] = torch.where(two_leg, wp_y + dist2 * torch.cos(bearing2), wp_y)
        cur = self._uniform(m, 0.0, P.CURRENT_MAX_MPS if self.current_enabled else 0.0)
        cur_dir = self._uniform(m, -math.pi, math.pi)
        self.current_x[idx] = cur * torch.sin(cur_dir)
        self.current_y[idx] = cur * torch.cos(cur_dir)
        self.on_final[idx] = ~two_leg
        self._start(idx)

    def _start(self, idx: torch.Tensor) -> None:
        for name in ("yaw_rate", "heel", "heel_rate", "pitch", "pitch_rate", "sway"):
            getattr(self, name)[idx] = 0.0
        self.gust_speed_fraction[idx] = GUST_SPEED_FRACTION
        self.wind_shift_std_rad[idx] = WIND_SHIFT_STD_RAD
        self._reset_weather(idx)
        self.step_count[idx] = 0
        self.prev_a0[idx] = float("nan")
        self.prev_range[idx] = torch.hypot(self.wp_x[idx] - self.x[idx], self.wp_y[idx] - self.y[idx])

    def _reset_weather(self, idx: torch.Tensor) -> None:
        for name in ("gust_speed", "wind_shift", "surge_turbulence", "sway_turbulence", "yaw_turbulence"):
            getattr(self, name)[idx] = 0.0
        self.tws[idx] = self.base_tws[idx]
        self.wind_from[idx] = self.base_wind_from[idx]
        self.tack_side[idx] = torch.sign(wrap(self.heading[idx] - self.wind_from[idx]))
        wind = self.base_tws[idx]
        if self.waves_enabled:
            m = idx.numel()
            self.wave_height[idx] = 0.01 * wind.square() * self._uniform(m, 0.7, 1.3)
            self.wave_period[idx] = 3.0 + 0.3 * wind
            self.wave_from[idx] = wrap(self.base_wind_from[idx] + self._uniform(m, -0.45, 0.45))
            self.wave_phase[idx] = self._uniform(m, -math.pi, math.pi)
        else:
            self.wave_height[idx] = 0.0
            self.wave_from[idx] = self.base_wind_from[idx]
            self.wave_phase[idx] = 0.0

    def set_wind(self, wind_from_rad: float, tws_mps: float) -> None:
        self.base_wind_from.fill_(wind_from_rad)
        self.base_tws.fill_(tws_mps)
        self._reset_weather(torch.arange(self.n, device=self.device))

    def reset(self) -> torch.Tensor:
        self.reset_indices(torch.arange(self.n, device=self.device))
        return self.observe()

    def reset_to(self, cases: Sequence[SailingCase]) -> torch.Tensor:
        if len(cases) != self.n:
            raise ValueError(f"expected {self.n} cases, got {len(cases)}")
        for name in (
            "heading", "speed", "wind_from", "tws", "wp_x", "wp_y",
            "dest_x", "dest_y", "current_x", "current_y",
        ):
            state_name = {"tws": "base_tws", "wind_from": "base_wind_from"}.get(name, name)
            getattr(self, state_name)[:] = torch.tensor(
                [getattr(c, name) for c in cases], dtype=torch.float32, device=self.device
            )
        self.x[:] = 0.0
        self.y[:] = 0.0
        self.on_final[:] = (self.wp_x == self.dest_x) & (self.wp_y == self.dest_y)
        self._start(torch.arange(self.n, device=self.device))
        fields = ()
        if self.waves_enabled:
            fields += ("wave_height", "wave_period", "wave_from", "wave_phase")
        if self.gusts_enabled:
            fields += ("gust_speed_fraction", "wind_shift_std_rad")
        for name in fields:
            for i, case in enumerate(cases):
                value = getattr(case, name)
                if value is not None:
                    nonnegative = name in ("wave_height", "gust_speed_fraction", "wind_shift_std_rad")
                    if not math.isfinite(value) or (nonnegative and value < 0.0) or (
                        name == "wave_period" and value <= 0.0
                    ):
                        raise ValueError(f"invalid {name}: {value}")
                    getattr(self, name)[i] = value
        return self.observe()

    def observe(self) -> torch.Tensor:
        return pack_sailing_obs(
            x=self.x, y=self.y, heading=self.heading, speed=self.speed, yaw_rate=self.yaw_rate,
            wind_from=self.wind_from, tws=self.tws, wp_x=self.wp_x, wp_y=self.wp_y,
            dest_x=self.dest_x, dest_y=self.dest_y,
            current_x=self.current_x, current_y=self.current_y,
            heel=self.heel, pitch=self.pitch, heel_rate=self.heel_rate, pitch_rate=self.pitch_rate,
            wave_height=self.wave_height, wave_from=self.wave_from,
        )

    def _ou(self, state: torch.Tensor, sigma: torch.Tensor, tau: float) -> torch.Tensor:
        decay = math.exp(-P.DT_S / tau)
        noise = torch.randn(self.n, device=self.device, generator=self.rng)
        return decay * state + math.sqrt(1.0 - decay**2) * sigma * noise

    def _turbulence_intensity(self, wind_fraction: torch.Tensor) -> torch.Tensor:
        return (wind_fraction + self.wave_height / 2.0).clamp(max=1.0)

    def _advance_weather(self) -> None:
        wind_fraction = (self.base_tws / TWS_MAX_MPS).clamp(0.0, 1.0)
        if self.gusts_enabled:
            self.gust_speed = self._ou(self.gust_speed, self.gust_speed_fraction * self.base_tws, GUST_TAU_S)
            self.wind_shift = self._ou(self.wind_shift, self.wind_shift_std_rad * wind_fraction, SHIFT_TAU_S)
            self.tws = (self.base_tws + self.gust_speed).clamp(min=0.0)
            self.wind_from = wrap(self.base_wind_from + self.wind_shift)
        if self.turbulence_enabled:
            intensity = self._turbulence_intensity(wind_fraction)
            self.surge_turbulence = self._ou(self.surge_turbulence, 0.06 * intensity, TURBULENCE_TAU_S)
            self.sway_turbulence = self._ou(self.sway_turbulence, 0.08 * intensity, TURBULENCE_TAU_S)
            self.yaw_turbulence = self._ou(self.yaw_turbulence, 0.012 * intensity, TURBULENCE_TAU_S)

    @staticmethod
    def _attitude(
        angle: torch.Tensor, rate: torch.Tensor, accel: torch.Tensor, limit: float, dt: float,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        rate = rate + dt * accel
        angle = angle + dt * rate
        rate = torch.where((angle.abs() >= limit) & (angle * rate > 0.0), 0.0, rate)
        return angle.clamp(-limit, limit), rate

    def _target_speed(
        self, twa: torch.Tensor, trim: torch.Tensor, throttle: Optional[torch.Tensor]
    ) -> torch.Tensor:
        return trim * polar_speed(twa, self.tws)

    def sail(
        self, cmd_heading: torch.Tensor, trim: torch.Tensor, throttle: Optional[torch.Tensor] = None
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        """Advance one DT_S toward a commanded heading; return (tacked, gybed) flags."""
        h = P.DT_S / SUBSTEPS
        tacked = torch.zeros(self.n, dtype=torch.bool, device=self.device)
        gybed = tacked.clone()
        self._advance_weather()
        if self.waves_enabled:
            omega = 2 * math.pi / self.wave_period
            wave_number = omega.square() / GRAVITY_MPS2
            steepness = 0.5 * self.wave_height * wave_number
        for _ in range(SUBSTEPS):
            steerage = (MIN_STEERAGE + self.speed / STEERAGE_SPEED_MPS).clamp(max=1.0)
            max_r = MAX_YAW_RATE_RPS * steerage
            err = wrap(cmd_heading - self.heading)
            weather_helm = -0.015 * torch.sin(self.heel)
            helm_rate = err / TAU_HELM_S + weather_helm + self.yaw_turbulence
            self.yaw_rate = helm_rate.clamp(-max_r, max_r)
            self.heading = wrap(self.heading + h * self.yaw_rate)
            twa = wrap(self.heading - self.wind_from)
            side = torch.sign(twa)
            crossed = (side * self.tack_side < 0) & (self.tws > 0.0)
            through_bow = twa.abs() < math.pi / 2
            tacked |= crossed & through_bow
            gybe = crossed & ~through_bow
            gybed |= gybe
            self.speed = torch.where(gybe, self.speed * GYBE_SPEED_FACTOR, self.speed)
            self.tack_side = torch.where(side != 0, side, self.tack_side)
            awa, aws = apparent_wind(twa, self.tws, self.speed)
            loaded = twa.abs() >= math.radians(NO_GO_DEG - 1e-3)
            lateral_load = torch.where(loaded, aws.square() * torch.sin(awa) * trim, 0.0)
            wave_roll = wave_pitch = wave_drag = 0.0
            if self.waves_enabled:
                wave_rel = self.heading - self.wave_from
                head, beam = torch.cos(wave_rel), torch.sin(wave_rel)
                # Boat velocity toward the wave source increases encounter frequency.
                encounter = omega + wave_number * (self.speed * head - self.sway * beam)
                self.wave_phase = wrap(self.wave_phase + h * encounter)
                slope = steepness * torch.cos(self.wave_phase)
                wave_roll = slope * beam
                wave_pitch = slope * head
                wave_drag = steepness * (0.7 + 2.5 * head.clamp(min=0.0).square()) * (
                    1.0 + 2.0 * self.pitch.abs()
                )
            self.heel, self.heel_rate = self._attitude(
                self.heel, self.heel_rate,
                0.006 * lateral_load - K_HEEL * torch.sin(self.heel) - C_HEEL * self.heel_rate + wave_roll,
                MAX_HEEL, h,
            )
            target = self._target_speed(twa, trim * torch.cos(self.heel), throttle) / (1.0 + wave_drag)
            tau = torch.where(target > self.speed, TAU_ACCEL_S, TAU_DECEL_S)
            accel = (target - self.speed) / tau + self.surge_turbulence
            speed = (self.speed + h * accel).clamp(0.0, SPEED_SCALE_MPS)
            self.pitch, self.pitch_rate = self._attitude(
                self.pitch, self.pitch_rate,
                K_PITCH * (wave_pitch - torch.sin(self.pitch)) - C_PITCH * self.pitch_rate
                + 0.15 * (speed - self.speed) / h,
                MAX_PITCH, h,
            )
            self.speed = speed
            self.sway = 0.25 * torch.sin(self.heel) + 0.003 * lateral_load + self.sway_turbulence
            sn, cs = torch.sin(self.heading), torch.cos(self.heading)
            self.x = self.x + h * (self.speed * sn + self.sway * cs + self.current_x)
            self.y = self.y + h * (self.speed * cs - self.sway * sn + self.current_y)
        return tacked, gybed

    def _advance(
        self, heading: torch.Tensor, trim: torch.Tensor, heading_action: torch.Tensor,
        throttle: Optional[torch.Tensor] = None,
    ) -> Dict[str, torch.Tensor]:
        tacked, gybed = self.sail(heading, trim, throttle)
        self.step_count += 1

        rng = torch.hypot(self.wp_x - self.x, self.wp_y - self.y)
        arrived = rng < ARRIVAL_RADIUS_M
        success = arrived & self.on_final
        rounded = arrived & ~self.on_final
        turn = heading_action - self.prev_a0
        turn = torch.nan_to_num(torch.remainder(turn + 1.0, 2.0) - 1.0)
        reward = (
            W_PROGRESS_PER_M * (self.prev_range - rng)
            + W_ARRIVAL * arrived.float()
            - W_TIME
            - W_SMOOTH * turn.abs()
            - self.maneuver_penalty * (tacked | gybed).float()
        )
        self.prev_a0 = heading_action.clone()

        self.wp_x = torch.where(rounded, self.dest_x, self.wp_x)
        self.wp_y = torch.where(rounded, self.dest_y, self.wp_y)
        self.on_final = self.on_final | rounded
        self.prev_range = torch.hypot(self.wp_x - self.x, self.wp_y - self.y)
        return {
            "reward": reward,
            "terminated": success,
            "truncated": (self.step_count >= self.max_steps) & ~success,
            "arrived": arrived,
            "tacked": tacked,
            "gybed": gybed,
        }

    def step(self, actions: torch.Tensor) -> Dict[str, torch.Tensor]:
        """Apply actions without autoreset; observations come from `observe()`."""
        actions = actions.to(self.device, dtype=torch.float32).clamp(-1.0, 1.0)
        heading, _, trim = action_to_setpoints(self.observe(), actions)
        return self._advance(heading, trim, actions[:, 0])


@lru_cache(maxsize=4096)
def optimal_vmg_mps(mark_angle_rad: float, tws: float) -> float:
    """Best sustained speed toward a direction, mixing two headings when that is faster."""
    if tws <= 0.0:
        return 0.0
    heads = torch.deg2rad(torch.arange(-180.0, 180.0, 1.0, dtype=torch.float64))
    speeds = polar_speed(heads, torch.full_like(heads, float(tws)))
    keep = speeds > 0
    vx = (speeds * torch.sin(heads))[keep]
    vy = (speeds * torch.cos(heads))[keep]
    ux, uy = math.sin(mark_angle_rad), math.cos(mark_angle_rad)
    # Solve a*v_i + b*v_j = u; the leg takes (a + b) seconds per metre.
    det = vx[:, None] * vy[None, :] - vy[:, None] * vx[None, :]
    a = (ux * vy[None, :] - uy * vx[None, :]) / det
    b = (vx[:, None] * uy - vy[:, None] * ux) / det
    ok = (det.abs() > 1e-9) & (a >= -1e-9) & (b >= -1e-9)
    best = float((a + b)[ok].min()) if bool(ok.any()) else math.inf
    along = vx * ux + vy * uy
    direct = along[(vx * uy - vy * ux).abs() < 1e-9]
    direct = direct[direct > 0]
    if direct.numel():
        best = min(best, 1.0 / float(direct.max()))
    return 1.0 / best


Controller = Callable[[torch.Tensor], torch.Tensor]


def _offset_action(obs: torch.Tensor, rel_heading: torch.Tensor) -> torch.Tensor:
    """Action that steers `rel_heading` (relative to the wind) at full trim."""
    off = SAILING_OBS_WAYPOINT_OFFSET
    wp_rel = torch.atan2(obs[:, off], obs[:, off + 1])
    return torch.stack((wrap(rel_heading - wp_rel) / math.pi, torch.ones_like(wp_rel)), dim=1)


def direct_controller(obs: torch.Tensor) -> torch.Tensor:
    """Powered-boat habit: point at the mark, regardless of the wind."""
    return torch.stack((torch.zeros_like(obs[:, 0]), torch.ones_like(obs[:, 0])), dim=1)


def layline_controller(obs: torch.Tensor, upwind_deg: float = 45.0, downwind_deg: float = 150.0) -> torch.Tensor:
    """Hand-written baseline: hold the current tack or gybe until the mark is laid."""
    off = SAILING_OBS_WAYPOINT_OFFSET
    wp_rel = torch.atan2(obs[:, off], obs[:, off + 1])
    side = torch.where(obs[:, 0] >= 0, 1.0, -1.0)
    up, down = math.radians(upwind_deg), math.radians(downwind_deg)
    rel = torch.where(wp_rel.abs() < up, side * up, wp_rel)
    rel = torch.where(wp_rel.abs() > down, side * down, rel)
    return _offset_action(obs, rel)


def evaluate(
    controller: Controller,
    cases: Sequence[SailingCase],
    *,
    max_steps: int = MAX_STEPS,
    collect_tracks: bool = False,
    gusts_enabled: bool = False,
    waves_enabled: bool = False,
    turbulence_enabled: bool = False,
) -> Dict[str, object]:
    """Roll out every case once on CPU and aggregate VMG and point-of-sail metrics."""
    n = len(cases)
    sim = SailingSim(
        n, "cpu", max_steps=max_steps, gusts_enabled=gusts_enabled,
        waves_enabled=waves_enabled, turbulence_enabled=turbulence_enabled,
    )
    obs = sim.reset_to(cases)
    done = torch.zeros(n, dtype=torch.bool)
    success = done.clone()
    steps, tacks, gybes, no_go, path, up_time, up_made, down_time, down_made = (
        torch.zeros(n, dtype=torch.float64) for _ in range(9)
    )
    tracks: List[List[Tuple[float, float]]] = [[(0.0, 0.0)] for _ in range(n)] if collect_tracks else []
    up_cone = math.radians(NO_GO_DEG)
    down_cone = math.radians(180.0 - 20.0)
    for _ in range(max_steps):
        if bool(done.all()):
            break
        live = ~done
        px, py = sim.x.clone(), sim.y.clone()
        mark_rel = wrap(torch.atan2(sim.wp_x - px, sim.wp_y - py) - sim.base_wind_from).abs()
        with torch.no_grad():
            out = sim.step(controller(obs))
        obs = sim.observe()
        dx, dy = (sim.x - px).double(), (sim.y - py).double()
        # Through-water VMG along the base wind direction, as in the polar reference.
        toward_wind = (dx - sim.current_x * P.DT_S) * torch.sin(sim.base_wind_from) + (
            dy - sim.current_y * P.DT_S
        ) * torch.cos(sim.base_wind_from)
        beat = live & (mark_rel < up_cone)
        run = live & (mark_rel > down_cone)
        steps += live
        tacks += live & out["tacked"]
        gybes += live & out["gybed"]
        no_go += live & (sim.tws > 0.0) & (wrap(sim.heading - sim.wind_from).abs() < up_cone)
        path += torch.hypot(dx, dy) * live
        up_time += beat * P.DT_S
        up_made += torch.where(beat, toward_wind, 0.0)
        down_time += run * P.DT_S
        down_made -= torch.where(run, toward_wind, 0.0)
        success |= live & out["terminated"]
        done |= out["terminated"] | out["truncated"]
        if collect_tracks:
            for i in torch.nonzero(live).flatten().tolist():
                tracks[i].append((float(sim.x[i]), float(sim.y[i])))

    final_range = torch.hypot(sim.wp_x - sim.x, sim.wp_y - sim.y)
    rows = []
    best_up: Dict[float, float] = {}
    best_down: Dict[float, float] = {}
    for i, case in enumerate(cases):
        marks = [(case.wp_x, case.wp_y)]
        if (case.dest_x, case.dest_y) != (case.wp_x, case.wp_y):
            marks.append((case.dest_x, case.dest_y))
        distance = ideal_s = unstarted = 0.0
        x0 = y0 = 0.0
        for x1, y1 in marks:
            length = max(math.hypot(x1 - x0, y1 - y0) - ARRIVAL_RADIUS_M, 0.0)
            angle = math.atan2(x1 - x0, y1 - y0) - case.wind_from
            distance += length
            if len(marks) == 2 and (x1, y1) == marks[1] and not bool(sim.on_final[i]):
                unstarted = length
            ideal_vmg = optimal_vmg_mps(angle, case.tws)
            if length > 0.0:
                ideal_s += length / ideal_vmg if ideal_vmg > 0.0 else math.inf
            # The next leg starts where the arrival circle is entered, not at the mark.
            angle += case.wind_from
            x0, y0 = x0 + length * math.sin(angle), y0 + length * math.cos(angle)
        if case.tws not in best_up:
            best_up[case.tws] = optimal_vmg_mps(0.0, case.tws)
            best_down[case.tws] = optimal_vmg_mps(math.pi, case.tws)
        seconds = float(steps[i]) * P.DT_S
        ok = bool(success[i])
        remaining = unstarted + float(final_range[i]) - ARRIVAL_RADIUS_M
        made = distance if ok else distance - remaining
        row = {
            "category": case.category,
            "success": float(ok),
            "time_sec": seconds,
            "course_vmg_mps": made / max(seconds, P.DT_S),
            "vmg_efficiency": ideal_s / max(seconds, P.DT_S) if ok and math.isfinite(ideal_s) else 0.0,
            "path_ratio": float(path[i]) / max(distance, 1.0),
            "tacks": float(tacks[i]),
            "gybes": float(gybes[i]),
            "no_go_time_frac": float(no_go[i]) / max(float(steps[i]), 1.0),
        }
        if float(up_time[i]) > 0:
            row["upwind_vmg_mps"] = float(up_made[i] / up_time[i])
            ref = best_up[case.tws]
            row["upwind_vmg_efficiency"] = row["upwind_vmg_mps"] / ref if ref > 0.0 else 0.0
        if float(down_time[i]) > 0:
            row["downwind_vmg_mps"] = float(down_made[i] / down_time[i])
            ref = best_down[case.tws]
            row["downwind_vmg_efficiency"] = row["downwind_vmg_mps"] / ref if ref > 0.0 else 0.0
        rows.append(row)

    def summarize(selected: List[Dict[str, object]]) -> Dict[str, object]:
        summary: Dict[str, object] = {"episodes": len(selected)}
        keys = sorted({k for r in selected for k in r if k != "category"})
        for key in keys:
            values = [r[key] for r in selected if key in r]
            name = "success_rate" if key == "success" else f"mean_{key}"
            summary[name] = round(float(np.mean(values)), 4)
        return summary

    categories = list(dict.fromkeys(c.category for c in cases))
    report: Dict[str, object] = {
        "overall": summarize(rows),
        "per_category": {
            name: summarize([r for r in rows if r["category"] == name]) for name in categories
        },
    }
    if collect_tracks:
        report["tracks"] = tracks
    return report
