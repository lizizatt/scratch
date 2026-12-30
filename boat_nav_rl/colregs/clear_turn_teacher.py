"""Scripted give-way teacher: one early alteration off the goal leg, held past the contact."""

from __future__ import annotations

import math
from dataclasses import dataclass

import torch

import prepare as P

K_MAX = (P.OBS_MASK_OFFSET - P.OBS_OWN_DIM - P.OBS_CURRENT_DIM) // P.OBS_CONTACT_DIM
AVOID_CANDIDATES_DEG = (0.0, 8.0, -8.0, 16.0, -16.0, 30.0, -30.0, 50.0, -50.0, 75.0, -75.0, 110.0, -110.0)


@dataclass(frozen=True)
class TeacherConfig:
    """Angles are degrees, positive to starboard. Sector angles are measured from the goal leg."""

    crossing_offset_deg: float = 22.0
    head_on_offset_deg: float = 21.0
    range_m: float = 890.0
    crossing_min_bearing_deg: float = -30.0
    crossing_max_bearing_deg: float = 160.0
    head_on_bearing_deg: float = 120.0
    head_on_course_deg: float = 150.0
    overtaking_bearing_deg: float = 75.0
    overtaking_course_deg: float = 30.0
    crossing_min_course_deg: float = 67.5
    overtaking_offset_deg: float = -6.0
    overtaking_speed_mps: float = 10.0
    overtaking_range_m: float = 890.0  # 0 leaves overtaking to the base policy
    overtaking_goal_relative: bool = True  # offset from the goal bearing instead of the leg
    overtaking_side_m: float | None = None  # mirror the offset for contacts left of this cross-track
    hold_m: float = 40.0  # in still water, stop this close to the goal while traffic is near
    hold_contact_m: float = 1100.0
    safe_m: float = 50.0  # minimum predicted miss distance before the heading is moved


def _wrap(angle: torch.Tensor) -> torch.Tensor:
    return torch.atan2(torch.sin(angle), torch.cos(angle))


def _speed_action(speed_mps):
    return 2.0 * (speed_mps - P.V_MIN_MPS) / (P.V_MAX_MPS - P.V_MIN_MPS) - 1.0


def current_drift(obs: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """Water current in the body frame (forward, starboard), m/s."""
    start = P.OBS_OWN_DIM
    speed = obs[:, start] * P.CURRENT_MAX_MPS
    relative = torch.atan2(obs[:, start + 1], obs[:, start + 2]) - obs[:, 0] * math.pi
    return speed * torch.cos(relative), speed * torch.sin(relative)


def without_current(obs: torch.Tensor) -> torch.Tensor:
    """The observation as a policy trained in still water sees it: no current, no drift in contacts."""
    start = P.OBS_OWN_DIM
    contacts = start + P.OBS_CURRENT_DIM
    mask = obs[:, P.OBS_MASK_OFFSET : P.OBS_MASK_OFFSET + K_MAX]
    drift_fwd, drift_stbd = current_drift(obs)
    still = obs.clone()
    still[:, start : contacts] = obs.new_tensor((0.0, 0.0, 1.0))
    # Contact velocities are relative over ground: remove own ship's drift from them.
    for offset, drift in ((5, drift_fwd), (6, drift_stbd)):
        columns = slice(contacts + offset, contacts + K_MAX * P.OBS_CONTACT_DIM, P.OBS_CONTACT_DIM)
        still[:, columns] += mask * (drift / P.REL_VEL_SCALE_MPS)[:, None]
    return still


def heading_loss(predicted: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    """Squared-error-like loss on heading residuals in half turns, as rollouts execute them.

    +1 and -1 are the same heading, but outputs outside [-1, 1] are clipped, not wrapped.
    """
    clipped = predicted.clamp(-1.0, 1.0)
    angular = 2.0 * (1.0 - torch.cos(math.pi * (clipped - target.clamp(-1.0, 1.0)))) / math.pi**2
    return angular + (predicted - clipped) ** 2


def teacher_actions(obs: torch.Tensor, base: torch.Tensor, cfg: TeacherConfig) -> torch.Tensor:
    """Override the base policy's normalized actions while a give-way contact is engaged."""
    start = P.OBS_OWN_DIM + P.OBS_CURRENT_DIM
    contacts = obs[:, start : start + K_MAX * P.OBS_CONTACT_DIM].reshape(len(obs), K_MAX, -1)
    present = obs[:, P.OBS_MASK_OFFSET : P.OBS_MASK_OFFSET + K_MAX] > 0.5
    heading = obs[:, 0:1] * math.pi
    own_speed = obs[:, 1:2] * P.SPEED_SCALE_MPS
    current_speed = obs[:, P.OBS_OWN_DIM] * P.CURRENT_MAX_MPS
    current_dir = torch.atan2(obs[:, P.OBS_OWN_DIM + 1], obs[:, P.OBS_OWN_DIM + 2])

    g = P.OBS_GOAL_OFFSET
    goal_bearing = torch.atan2(obs[:, g], obs[:, g + 1])
    goal_range = obs[:, g + 2] * P.RANGE_SCALE_M
    own_x = obs[:, 3] * P.POS_SCALE_M
    own_y = obs[:, 4] * P.POS_SCALE_M
    leg = torch.atan2(own_x + goal_range * torch.sin(goal_bearing), own_y + goal_range * torch.cos(goal_bearing))

    world_bearing = torch.atan2(contacts[..., 0], contacts[..., 1])
    bearing = _wrap(world_bearing - heading)
    leg_bearing = _wrap(world_bearing - leg[:, None])
    distance = contacts[..., 2] * P.RANGE_SCALE_M
    course = _wrap(torch.atan2(contacts[..., 3], contacts[..., 4]) + heading - leg[:, None])
    v_fwd = contacts[..., 5] * P.REL_VEL_SCALE_MPS
    v_stbd = contacts[..., 6] * P.REL_VEL_SCALE_MPS
    p_fwd = distance * torch.cos(bearing)
    p_stbd = distance * torch.sin(bearing)
    tcpa = -(p_fwd * v_fwd + p_stbd * v_stbd) / (v_fwd**2 + v_stbd**2).clamp_min(1e-6)
    # Relative velocity is over ground, so own sway and current must be restored too.
    drift_fwd, drift_stbd = current_drift(obs)
    sway = obs[:, 5] * P.SPEED_SCALE_MPS
    moving = present & (
        torch.hypot(v_fwd + own_speed + drift_fwd[:, None], v_stbd + (sway + drift_stbd)[:, None]) > 0.3
    )
    # Stay engaged while the contact would still close with own ship back on the goal bearing.
    turn_back = _wrap(goal_bearing[:, None] - heading)
    back_fwd = v_fwd + own_speed * (1.0 - torch.cos(turn_back))
    back_stbd = v_stbd - own_speed * torch.sin(turn_back)
    back_tcpa = -(p_fwd * back_fwd + p_stbd * back_stbd) / (back_fwd**2 + back_stbd**2).clamp_min(1e-6)
    closing = moving & ((tcpa > 0.0) | (back_tcpa > 0.0))

    overtaking = (
        closing
        & (course.abs() < math.radians(cfg.overtaking_course_deg))
        & (leg_bearing.abs() < math.radians(cfg.overtaking_bearing_deg))
        & (distance <= cfg.overtaking_range_m)
    )
    head_on = (
        closing
        & (course.abs() > math.radians(cfg.head_on_course_deg))
        & (leg_bearing.abs() < math.radians(cfg.head_on_bearing_deg))
        & (distance <= cfg.range_m)
    )
    crossing = (
        closing
        & (course < -math.radians(cfg.crossing_min_course_deg))
        & (course >= -math.radians(cfg.head_on_course_deg))
        & (leg_bearing > math.radians(cfg.crossing_min_bearing_deg))
        & (leg_bearing < math.radians(cfg.crossing_max_bearing_deg))
        & (distance <= cfg.range_m)
    )
    cross = crossing.any(dim=1)
    ahead = head_on.any(dim=1)
    overtake = overtaking.any(dim=1) & ~cross & ~ahead
    active = cross | ahead | overtake

    offset = torch.where(cross, cfg.crossing_offset_deg, cfg.overtaking_offset_deg)
    offset = torch.where(ahead, cfg.head_on_offset_deg, offset)
    if cfg.overtaking_side_m is not None:
        nearest = torch.where(overtaking, distance, torch.inf).argmin(dim=1, keepdim=True)
        cross_track = own_x * torch.cos(leg) - own_y * torch.sin(leg)
        lateral = (distance * torch.sin(leg_bearing)).gather(1, nearest)[:, 0] + cross_track
        offset = torch.where(overtake & (lateral < cfg.overtaking_side_m), -offset, offset)
    reference = torch.where(overtake & cfg.overtaking_goal_relative, goal_bearing, leg)

    base_heading = goal_bearing + base[:, 0] * math.pi
    base_speed = P.V_MIN_MPS + (base[:, 1].clamp(-1.0, 1.0) + 1.0) * 0.5 * (P.V_MAX_MPS - P.V_MIN_MPS)
    command_speed = torch.where(overtake, cfg.overtaking_speed_mps, base_speed)
    course_wanted = reference + torch.deg2rad(offset)
    set_across = current_speed * torch.sin(current_dir - course_wanted)
    crab = torch.asin((set_across / command_speed.clamp_min(1.0)).clamp(-0.5, 0.5))
    command = torch.where(active, course_wanted - crab, base_heading)
    speed = torch.where(overtake, _speed_action(cfg.overtaking_speed_mps), base[:, 1])

    # Stopping in a current drifts off the goal, so only hold in still water.
    near_goal = (current_speed <= 0.05) & (goal_range < cfg.hold_m) & (moving & (distance < cfg.hold_contact_m)).any(dim=1)
    command = torch.where(near_goal, heading[:, 0], command)
    command_speed = torch.where(near_goal, P.V_MIN_MPS, command_speed)
    speed = torch.where(near_goal, _speed_action(command_speed), speed)

    # Nearest candidate heading whose predicted miss distance to close contacts is safe.
    candidates = command[:, None] + torch.deg2rad(obs.new_tensor(AVOID_CANDIDATES_DEG))
    ground_fwd = v_fwd + own_speed
    velocity_x = ground_fwd * torch.sin(heading) + v_stbd * torch.cos(heading)
    velocity_y = ground_fwd * torch.cos(heading) - v_stbd * torch.sin(heading)
    position_x = (distance * torch.sin(world_bearing))[:, None, :]
    position_y = (distance * torch.cos(world_bearing))[:, None, :]
    relative_x = velocity_x[:, None, :] - (command_speed[:, None] * torch.sin(candidates))[:, :, None]
    relative_y = velocity_y[:, None, :] - (command_speed[:, None] * torch.cos(candidates))[:, :, None]
    time = -(position_x * relative_x + position_y * relative_y) / (relative_x**2 + relative_y**2).clamp_min(1e-6)
    time = time.clamp(0.0, 25.0)
    miss = torch.hypot(position_x + relative_x * time, position_y + relative_y * time)
    miss = torch.where((present & (distance < 400.0))[:, None, :], miss, torch.inf).amin(dim=2)
    safe = miss >= cfg.safe_m
    choice = torch.where(safe.any(dim=1), safe.int().argmax(dim=1), miss.argmax(dim=1))
    avoid = ~safe[:, 0]
    command = torch.where(avoid, candidates.gather(1, choice[:, None])[:, 0], command)

    actions = base.clone()
    override = active | near_goal | avoid
    actions[:, 0] = torch.where(override, _wrap(command - goal_bearing) / math.pi, base[:, 0])
    actions[:, 1] = torch.where(override, speed, base[:, 1])
    return actions
