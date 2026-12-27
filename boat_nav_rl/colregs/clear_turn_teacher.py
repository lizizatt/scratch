"""Scripted give-way teacher: one early heading offset from the goal bearing, held past the contact."""

from __future__ import annotations

import math
from dataclasses import dataclass

import torch

import prepare as P

K_MAX = (P.OBS_MASK_OFFSET - P.OBS_OWN_DIM - P.OBS_CURRENT_DIM) // P.OBS_CONTACT_DIM


@dataclass(frozen=True)
class TeacherConfig:
    """Angles are degrees, positive to starboard."""

    crossing_offset_deg: float = 16.0
    overtaking_offset_deg: float = -6.0
    overtaking_speed_mps: float = 9.0
    range_m: float = 1100.0
    crossing_min_bearing_deg: float = -25.0
    crossing_max_bearing_deg: float = 112.5
    head_on_bearing_deg: float = 90.0
    head_on_course_deg: float = 110.0
    overtaking_bearing_deg: float = 70.0
    opening_speed_mps: float = 12.0


def _wrap(angle: torch.Tensor) -> torch.Tensor:
    return torch.atan2(torch.sin(angle), torch.cos(angle))


def teacher_actions(obs: torch.Tensor, base: torch.Tensor, cfg: TeacherConfig) -> torch.Tensor:
    """Override the base policy's normalized actions while a give-way contact is engaged."""
    start = P.OBS_OWN_DIM + P.OBS_CURRENT_DIM
    contacts = obs[:, start : start + K_MAX * P.OBS_CONTACT_DIM].reshape(len(obs), K_MAX, -1)
    present = obs[:, P.OBS_MASK_OFFSET : P.OBS_MASK_OFFSET + K_MAX] > 0.5
    heading_from_goal = obs[:, 0:1] * math.pi
    own_speed = obs[:, 1:2] * P.SPEED_SCALE_MPS

    bearing = _wrap(torch.atan2(contacts[..., 0], contacts[..., 1]) - heading_from_goal)
    distance = contacts[..., 2] * P.RANGE_SCALE_M
    rel_course = torch.atan2(contacts[..., 3], contacts[..., 4])
    v_fwd = contacts[..., 5] * P.REL_VEL_SCALE_MPS
    v_stbd = contacts[..., 6] * P.REL_VEL_SCALE_MPS
    p_fwd = distance * torch.cos(bearing)
    p_stbd = distance * torch.sin(bearing)
    tcpa = -(p_fwd * v_fwd + p_stbd * v_stbd) / (v_fwd**2 + v_stbd**2).clamp_min(1e-6)
    contact_speed = torch.hypot(v_fwd + own_speed, v_stbd)
    aspect = _wrap(rel_course - (bearing + math.pi)).abs()

    sector = math.radians(cfg.crossing_max_bearing_deg)
    head_on = (bearing.abs() < math.radians(cfg.head_on_bearing_deg)) & (
        rel_course.abs() > math.radians(cfg.head_on_course_deg)
    )
    crossing = (bearing > math.radians(cfg.crossing_min_bearing_deg)) & (bearing < sector) & (aspect <= sector)
    overtaking = (bearing.abs() < math.radians(cfg.overtaking_bearing_deg)) & (aspect > sector)
    engaged = (
        present
        & (contact_speed > 0.3)
        & (distance <= cfg.range_m)
        & ((tcpa > 0.0) | (own_speed < cfg.opening_speed_mps))
    )
    give_way = (engaged & (crossing | head_on)).any(dim=1)
    overtake = (engaged & overtaking & ~crossing & ~head_on).any(dim=1) & ~give_way

    actions = base.clone()
    actions[:, 0] = torch.where(give_way, cfg.crossing_offset_deg / 180.0, actions[:, 0])
    actions[:, 0] = torch.where(overtake, cfg.overtaking_offset_deg / 180.0, actions[:, 0])
    speed = 2.0 * (cfg.overtaking_speed_mps - P.V_MIN_MPS) / (P.V_MAX_MPS - P.V_MIN_MPS) - 1.0
    actions[:, 1] = torch.where(overtake, speed, actions[:, 1])
    return actions
