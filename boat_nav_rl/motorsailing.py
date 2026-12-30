"""Wind-frame waypoint navigation with combined sail and motor propulsion."""

from __future__ import annotations

import math
from typing import Dict, Sequence, Tuple

import torch

import prepare as P
import sailing as S

MOTORSAILING_SCHEMA_VERSION = S.SAILING_SCHEMA_VERSION
MOTORSAILING_OBS_DIM = S.SAILING_OBS_DIM
MOTORSAILING_ACTION_DIM = 3
MOTOR_MAX_SPEED_MPS = 5.0
MOTOR_MAX_POWER_KW = 20.0
PURE_MOTOR_THROTTLE = 0.64
PURE_MOTOR_WH_PER_KM = MOTOR_MAX_POWER_KW * PURE_MOTOR_THROTTLE * 1000.0 / (3.6 * MOTOR_MAX_SPEED_MPS)
MOTOR_ACTIVE_THRESHOLD = 0.05
W_ENERGY = 0.45
TRAINING_REGIME_MIX = {"steady": 0.25, "steady_with_current": 0.25, "realistic": 0.35, "calm_wind": 0.15}


def motor_power_kw(throttle: torch.Tensor) -> torch.Tensor:
    return MOTOR_MAX_POWER_KW * throttle.clamp(0.0, 1.0).pow(1.5)


def combined_speed(
    twa: torch.Tensor, tws: torch.Tensor, trim: torch.Tensor, throttle: torch.Tensor
) -> torch.Tensor:
    sail_speed = trim * S.polar_speed(twa, tws)
    return torch.sqrt(sail_speed.square() + throttle * MOTOR_MAX_SPEED_MPS**2).clamp(max=P.V_MAX_MPS)


def _action_commands(
    obs: torch.Tensor, action: torch.Tensor
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    heading = S.wrap(S.waypoint_bearing_from_obs(obs) + action[..., 0] * math.pi)
    return heading, (action[..., 1] + 1.0) * 0.5, (action[..., 2] + 1.0) * 0.5


def action_to_setpoints(
    obs: torch.Tensor, action: torch.Tensor
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Map policy actions to (absolute heading, speed, sail trim, motor throttle)."""
    heading, trim, throttle = _action_commands(obs, action)
    wf = S.SAILING_OBS_WIND_FROM_OFFSET
    wind_from = torch.atan2(obs[..., wf], obs[..., wf + 1])
    speed = combined_speed(heading - wind_from, obs[..., 5] * S.WIND_SCALE_MPS, trim, throttle)
    return heading, speed, trim, throttle


class MotorsailingSim(S.SailingSim):
    def __init__(
        self, n_envs: int, device: str = "cpu", *, max_steps: int = S.MAX_STEPS,
        current_enabled: bool = True, gusts_enabled: bool = True, waves_enabled: bool = True,
        turbulence_enabled: bool = True, regime_mixture: bool = False, seed: int = 0,
        motor_energy_penalty: float = W_ENERGY,
    ) -> None:
        if not math.isfinite(motor_energy_penalty) or motor_energy_penalty < 0.0:
            raise ValueError("motor_energy_penalty must be finite and nonnegative")
        super().__init__(
            n_envs, device, max_steps=max_steps, current_enabled=current_enabled, seed=seed,
            gusts_enabled=gusts_enabled, waves_enabled=waves_enabled, turbulence_enabled=turbulence_enabled,
        )
        self.energy_wh = torch.zeros(self.n, device=self.device)
        self.motor_energy_penalty = motor_energy_penalty
        self.motor_steps = torch.zeros_like(self.step_count)
        self.regime_mixture = regime_mixture
        self._realistic = torch.ones_like(self.on_final)
        self._has_wind = torch.ones_like(self.on_final)
        self._has_current = torch.ones_like(self.on_final)

    def reset_indices(self, idx: torch.Tensor) -> None:
        if self.regime_mixture:
            draw = self._uniform(idx.numel(), 0.0, 1.0)
            steady = TRAINING_REGIME_MIX["steady"]
            realistic = steady + TRAINING_REGIME_MIX["steady_with_current"]
            calm = realistic + TRAINING_REGIME_MIX["realistic"]
            self._has_current[idx] = draw >= steady
            self._has_wind[idx] = draw < calm
            self._realistic[idx] = (draw >= realistic) & (draw < calm)
        super().reset_indices(idx)

    def reset_to(self, cases: Sequence[S.SailingCase]) -> torch.Tensor:
        if self.regime_mixture and len(cases) == self.n:
            self._has_current.fill_(True)
            self._has_wind.fill_(True)
            self._realistic.fill_(True)
        return super().reset_to(cases)

    def _start(self, idx: torch.Tensor) -> None:
        if self.regime_mixture:
            self.base_tws[idx] *= self._has_wind[idx]
            self.current_x[idx] *= self._has_current[idx]
            self.current_y[idx] *= self._has_current[idx]
        super()._start(idx)
        if self.regime_mixture:
            self.gust_speed_fraction[idx] *= self._realistic[idx]
            self.wind_shift_std_rad[idx] *= self._realistic[idx]
        self.energy_wh[idx] = 0.0
        self.motor_steps[idx] = 0

    def _reset_weather(self, idx: torch.Tensor) -> None:
        super()._reset_weather(idx)
        if self.regime_mixture:
            realistic = self._realistic[idx]
            self.wave_height[idx] *= realistic
            self.wave_from[idx] = torch.where(realistic, self.wave_from[idx], self.base_wind_from[idx])
            self.wave_phase[idx] *= realistic

    def _turbulence_intensity(self, wind_fraction: torch.Tensor) -> torch.Tensor:
        intensity = super()._turbulence_intensity(wind_fraction)
        return intensity * self._realistic if self.regime_mixture else intensity

    def _target_speed(
        self, twa: torch.Tensor, trim: torch.Tensor, throttle: torch.Tensor | None
    ) -> torch.Tensor:
        if throttle is None:
            return super()._target_speed(twa, trim, throttle)
        return combined_speed(twa, self.tws, trim, throttle)

    def step(self, actions: torch.Tensor) -> Dict[str, torch.Tensor]:
        actions = actions.to(self.device, dtype=torch.float32).clamp(-1.0, 1.0)
        heading, trim, throttle = _action_commands(self.observe(), actions)
        out = self._advance(heading, trim, actions[:, 0], throttle)
        power_kw = motor_power_kw(throttle)
        step_energy_wh = power_kw * (P.DT_S / 3.6)
        self.energy_wh += step_energy_wh
        self.motor_steps += throttle > MOTOR_ACTIVE_THRESHOLD
        out["reward"] -= self.motor_energy_penalty * (power_kw / MOTOR_MAX_POWER_KW)
        out["energy_wh"] = step_energy_wh
        out["motor_throttle"] = throttle
        return out


def pure_motor_controller(obs: torch.Tensor) -> torch.Tensor:
    zero = torch.zeros_like(obs[..., 0])
    return torch.stack((zero, zero - 1.0, zero + (2.0 * PURE_MOTOR_THROTTLE - 1.0)), dim=-1)


def pure_sail_layline_controller(obs: torch.Tensor) -> torch.Tensor:
    action = S.layline_controller(obs)
    return torch.cat((action, torch.full_like(action[..., :1], -1.0)), dim=-1)


def scripted_motorsail_controller(obs: torch.Tensor) -> torch.Tensor:
    off = S.SAILING_OBS_WAYPOINT_OFFSET
    mark_rel = torch.atan2(obs[..., off], obs[..., off + 1]).abs()
    use_motor = (mark_rel < math.radians(S.NO_GO_DEG)) | (obs[..., 5] * S.WIND_SCALE_MPS < 6.0)
    throttle = use_motor.float() * 0.35
    return torch.stack((torch.zeros_like(throttle), torch.ones_like(throttle), 2.0 * throttle - 1.0), dim=-1)


def _course_lengths(cases: Sequence[S.SailingCase]) -> Tuple[torch.Tensor, torch.Tensor]:
    lengths, final_legs = [], []
    for case in cases:
        radius = S.ARRIVAL_RADIUS_M
        mark_range = math.hypot(case.wp_x, case.wp_y)
        first = max(mark_range - radius, 0.0)
        scale = first / mark_range if mark_range else 0.0
        final = 0.0
        if (case.dest_x, case.dest_y) != (case.wp_x, case.wp_y):
            final = max(math.hypot(case.dest_x - scale * case.wp_x, case.dest_y - scale * case.wp_y) - radius, 0.0)
        lengths.append(first + final)
        final_legs.append(final)
    return torch.tensor(lengths), torch.tensor(final_legs)


def evaluate(
    controller: S.Controller, cases: Sequence[S.SailingCase], *, max_steps: int = S.MAX_STEPS,
    gusts_enabled: bool = False, waves_enabled: bool = False, turbulence_enabled: bool = False,
) -> Dict[str, object]:
    """Aggregate course progress and motor energy (Wh/km of ground track)."""
    if not cases:
        return {"overall": {"episodes": 0}, "per_category": {}}
    if max_steps <= 0:
        raise ValueError("max_steps must be positive")
    n = len(cases)
    sim = MotorsailingSim(
        n, max_steps=max_steps, gusts_enabled=gusts_enabled, waves_enabled=waves_enabled,
        turbulence_enabled=turbulence_enabled,
    )
    obs = sim.reset_to(cases)
    done = torch.zeros(n, dtype=torch.bool)
    success = done.clone()
    steps, tacks, gybes, energy, throttle, motor_steps, distance = (
        torch.zeros(n, dtype=torch.float64) for _ in range(7)
    )
    with torch.no_grad():
        for _ in range(max_steps):
            if bool(done.all()):
                break
            live = ~done
            x, y = sim.x, sim.y
            out = sim.step(controller(obs))
            obs = sim.observe()
            steps += live
            tacks += live & out["tacked"]
            gybes += live & out["gybed"]
            energy += live * out["energy_wh"]
            throttle += live * out["motor_throttle"]
            motor_steps += live & (out["motor_throttle"] > MOTOR_ACTIVE_THRESHOLD)
            distance += live * torch.hypot(sim.x - x, sim.y - y)
            success |= live & out["terminated"]
            done |= out["terminated"] | out["truncated"]

    course, final_legs = _course_lengths(cases)
    remaining = (torch.hypot(sim.wp_x - sim.x, sim.wp_y - sim.y) - S.ARRIVAL_RADIUS_M).clamp(min=0.0)
    remaining += final_legs * ~sim.on_final
    made = torch.where(success, course, course - remaining)
    elapsed = steps * P.DT_S
    rows = {
        "success_rate": success.double(),
        "mean_time_s": elapsed,
        "mean_speed_over_ground_mps": distance / elapsed,
        "mean_course_vmg_mps": made / elapsed,
        "mean_energy_wh": energy,
        "mean_energy_per_km_wh": torch.where(distance > 0.0, energy * 1000.0 / distance, 0.0),
        "mean_motor_throttle": throttle / steps,
        "mean_motor_fraction": motor_steps / steps,
        "mean_tacks": tacks,
        "mean_gybes": gybes,
    }

    def summarize(indices: Sequence[int]) -> Dict[str, object]:
        return {"episodes": len(indices), **{key: round(float(value[list(indices)].mean()), 4)
                                              for key, value in rows.items()}}

    categories: Dict[str, list[int]] = {}
    for i, case in enumerate(cases):
        categories.setdefault(case.category, []).append(i)
    return {
        "overall": summarize(range(n)),
        "per_category": {category: summarize(indices) for category, indices in categories.items()},
    }
