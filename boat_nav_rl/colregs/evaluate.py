"""Post-mission COLREGS evaluation from sim traces."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import prepare as P

from colregs.config import ColregsConfig, load_config
from colregs.entry import RuleAssignment, assign_rule_from_category, assign_rule_from_pose
from colregs.geometry import Pose, pose_from_states
from colregs.safety import analyze_safety
from colregs.trace_io import contact_from_step, own_from_step


@dataclass
class EncounterResult:
    contact_index: int
    rule: RuleAssignment
    r_cpa_m: float
    tcpa_s: float
    pose_0: Optional[Pose]
    pose_cpa: Optional[Pose]
    safety_S: float
    protocol_R: float
    t_cpa_step: int
    collision: bool
    breakdown: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contact_index": self.contact_index,
            "rule_id": self.rule.rule_id,
            "own_role": self.rule.own_role,
            "r_cpa_m": round(self.r_cpa_m, 2),
            "tcpa_s": round(self.tcpa_s, 2) if self.tcpa_s != float("inf") else None,
            "pose_0": (
                {"alpha_deg": round(self.pose_0.alpha_deg, 1), "beta_deg": round(self.pose_0.beta_deg, 1)}
                if self.pose_0
                else None
            ),
            "pose_cpa": (
                {
                    "alpha_deg": round(self.pose_cpa.alpha_deg, 1),
                    "beta_deg": round(self.pose_cpa.beta_deg, 1),
                }
                if self.pose_cpa
                else None
            ),
            "safety_S": round(self.safety_S, 2),
            "protocol_R": round(self.protocol_R, 2),
            "t_cpa_step": self.t_cpa_step,
            "collision": self.collision,
            "breakdown": {k: round(v, 4) for k, v in self.breakdown.items()},
        }


@dataclass
class _Maneuver:
    starboard_deg: float = 0.0
    port_deg: float = 0.0
    slowdown_mps: float = 0.0
    speedup_mps: float = 0.0
    in_extremis: bool = False
    previous_heading_rad: Optional[float] = None
    cumulative_heading_sweep_deg: float = 0.0

    def observe(self, own: P.VesselState, initial: P.VesselState, in_extremis: bool) -> None:
        turn = math.degrees(P.wrap_angle(own.heading_rad - initial.heading_rad))
        if self.previous_heading_rad is not None:
            self.cumulative_heading_sweep_deg += math.degrees(
                abs(P.wrap_angle(own.heading_rad - self.previous_heading_rad))
            )
        self.previous_heading_rad = own.heading_rad
        speed_change = own.speed_mps - initial.speed_mps
        self.starboard_deg = max(self.starboard_deg, turn)
        self.port_deg = max(self.port_deg, -turn)
        self.slowdown_mps = max(self.slowdown_mps, -speed_change)
        self.speedup_mps = max(self.speedup_mps, speed_change)
        self.in_extremis |= in_extremis

    def clear_turn_breakdown(self) -> Dict[str, float]:
        max_heading_change = max(self.starboard_deg, self.port_deg)
        sweep = self.cumulative_heading_sweep_deg
        path_turn_ratio = sweep / max(max_heading_change, 1e-6)
        lacks_clear_turn = max_heading_change < 5.0
        meanders_wide = path_turn_ratio > 1.8 or sweep > 60.0
        return {
            "max_heading_change_deg": max_heading_change,
            "cumulative_heading_sweep_deg": sweep,
            "path_turn_ratio": path_turn_ratio,
            "lacks_clear_turn": float(lacks_clear_turn),
            "meanders_wide": float(meanders_wide),
            "unclear_turn": float(lacks_clear_turn or meanders_wide),
        }

    def score(
        self, rule: RuleAssignment, pose: Pose, initial_speed: float, safety: float,
    ) -> Tuple[float, Dict[str, float]]:
        clear_starboard = self.starboard_deg >= 20.0
        speed_threshold = max(0.2, 0.2 * initial_speed)
        if rule.rule_id == "R14":
            port_to_port = 180.0 < pose.beta_deg < 360.0
            wrong_side = 0.0 < pose.beta_deg < 180.0
            score = 1.0 if port_to_port else (0.8 if clear_starboard and not wrong_side else 0.2)
            return score, {
                "port_to_port": float(port_to_port), "starboard_turn_deg": self.starboard_deg,
            }
        if rule.rule_id == "R15/16":
            astern = abs(pose.alpha_deg) > 90.0
            bow_crossing = abs(pose.alpha_deg) <= 60.0
            if astern:
                score = 1.0
            elif bow_crossing:
                score = 0.2
            elif clear_starboard:
                score = 1.0
            else:
                score = 0.8 if self.slowdown_mps >= speed_threshold else 0.4
            return score, {
                "pass_astern": float(astern), "bow_crossing": float(bow_crossing),
                "starboard_turn_deg": self.starboard_deg, "port_turn_deg": self.port_deg,
                "slowdown_mps": self.slowdown_mps,
            }
        if rule.own_role == "stand_on":
            heading_deviation = max(self.starboard_deg, self.port_deg)
            speed_deviation = max(self.slowdown_mps, self.speedup_mps)
            held = heading_deviation < 20.0 and speed_deviation < speed_threshold
            return (1.0 if held or self.in_extremis else 0.2), {
                "heading_deviation_deg": heading_deviation, "speed_deviation_mps": speed_deviation,
                "in_extremis": float(self.in_extremis),
            }
        if rule.rule_id == "R13/16":
            score = min(1.0, safety / 50.0)
            return score, {"well_clear_score": score}
        return 1.0, {}


@dataclass
class _ContactTrack:
    contact_index: int
    contact_radius_m: float
    pose_0: Optional[Pose] = None
    initial_own: Optional[P.VesselState] = None
    stationary: bool = False
    best_range_m: float = float("inf")
    best_tcpa_s: float = float("inf")
    best_step: int = 0
    best_pose: Optional[Pose] = None
    collision: bool = False
    maneuver: _Maneuver = field(default_factory=_Maneuver)
    maneuver_at_cpa: _Maneuver = field(default_factory=_Maneuver)

    def observe(
        self, step_idx: int, own: P.VesselState, contact: P.ContactState,
        cfg: ColregsConfig, own_radius_m: float, water_current: P.WaterCurrent,
    ) -> None:
        rng = math.hypot(contact.x_m - own.x_m, contact.y_m - own.y_m)
        self.collision |= rng < cfg.R_col_m(contact.radius_m, own_radius_m)
        if self.pose_0 is None and rng <= cfg.R_detect_m:
            self.pose_0 = pose_from_states(own, contact)
            self.initial_own = own
            self.stationary = contact.sog_mps <= 0.0

        own_vx, own_vy = P.own_velocity(own, water_current)
        contact_vx, contact_vy = P.contact_velocity(contact)
        projected_cpa, tcpa = P.compute_cpa_tcpa(
            own.x_m, own.y_m, own_vx, own_vy, contact.x_m, contact.y_m, contact_vx, contact_vy,
        )
        if self.initial_own is not None:
            near_miss = rng < cfg.R_nm_m or (
                rng < cfg.R_min_m and 0.0 < tcpa <= P.CPA_HORIZON_S and projected_cpa < cfg.R_nm_m
            )
            self.maneuver.observe(own, self.initial_own, near_miss)

        # Use the closest point actually sailed, not an earlier velocity projection.
        if rng < self.best_range_m:
            self.best_range_m = rng
            self.best_tcpa_s = tcpa
            self.best_step = step_idx
            self.best_pose = pose_from_states(own, contact)
            self.maneuver_at_cpa = replace(self.maneuver)

    def result(
        self, cfg: ColregsConfig, scenario_category: str, own_radius_m: float,
    ) -> Optional[EncounterResult]:
        if self.best_pose is None:
            return None
        rule = assign_rule_from_category(scenario_category)
        if rule is None:
            rule = (
                assign_rule_from_pose(self.pose_0, cfg)
                if self.pose_0 is not None and not self.stationary
                else RuleAssignment("R_cpa", "none")
            )
        safety_s = 0.0 if self.collision else analyze_safety(
            self.best_range_m, self.best_pose, cfg,
            contact_radius_m=self.contact_radius_m, own_radius_m=own_radius_m,
        )
        maneuver_score, components = self.maneuver_at_cpa.score(
            rule, self.best_pose, self.initial_own.speed_mps if self.initial_own is not None else 0.0,
            safety_s,
        )
        if rule.own_role in ("give_way", "both_give_way"):
            components.update(self.maneuver_at_cpa.clear_turn_breakdown())
        if self.collision:
            maneuver_score = 0.0
        return EncounterResult(
            contact_index=self.contact_index, rule=rule, r_cpa_m=self.best_range_m,
            tcpa_s=self.best_tcpa_s, pose_0=self.pose_0, pose_cpa=self.best_pose,
            safety_S=safety_s, protocol_R=safety_s * (0.4 + 0.6 * maneuver_score),
            t_cpa_step=self.best_step, collision=self.collision,
            breakdown={"safety_base": safety_s / 100.0, "maneuver_score": maneuver_score, **components},
        )


def evaluate_contact_encounter(
    steps: Sequence[Dict[str, Any]],
    contact_idx: int,
    cfg: ColregsConfig,
    *,
    scenario_category: str = "",
    own_radius_m: float = P.OWN_RADIUS_M,
) -> Optional[EncounterResult]:
    track = None
    water_current = P.WaterCurrent()
    for step_idx, step in enumerate(steps):
        contact = contact_from_step(step, contact_idx)
        if contact is None:
            continue
        if track is None:
            track = _ContactTrack(contact_idx, contact.radius_m)
        track.observe(step_idx, own_from_step(step), contact, cfg, own_radius_m, water_current)
    return track.result(cfg, scenario_category, own_radius_m) if track is not None else None


def evaluate_trace(
    steps: Sequence[Dict[str, Any]],
    cfg: Optional[ColregsConfig] = None,
    *,
    scenario_category: str = "",
    own_radius_m: float = P.OWN_RADIUS_M,
) -> List[EncounterResult]:
    cfg = cfg or load_config()
    if not steps:
        return []
    n_contacts = max(len(step.get("contacts") or []) for step in steps)
    return [
        enc
        for i in range(n_contacts)
        if (enc := evaluate_contact_encounter(
            steps,
            i,
            cfg,
            scenario_category=scenario_category,
            own_radius_m=own_radius_m,
        ))
        is not None
    ]


def evaluate_episode(
    episode: Dict[str, Any],
    cfg: Optional[ColregsConfig] = None,
) -> Dict[str, Any]:
    steps = episode.get("steps") or []
    category = str(episode.get("scenario_category", ""))
    encounters = evaluate_trace(steps, cfg, scenario_category=category)
    if not encounters:
        return {
            "encounters": [],
            "mean_safety_S": None,
            "mean_protocol_R": None,
            "min_safety_S": None,
            "violations_below_S_threshold": 0,
            "violations_below_R_threshold": 0,
            **_clear_turn_metrics(()),
        }

    cfg = cfg or load_config()
    safety_vals = [e.safety_S for e in encounters]
    protocol_vals = [e.protocol_R for e in encounters]
    return {
        "encounters": [e.to_dict() for e in encounters],
        "mean_safety_S": round(sum(safety_vals) / len(safety_vals), 2),
        "mean_protocol_R": round(sum(protocol_vals) / len(protocol_vals), 2),
        "min_safety_S": round(min(safety_vals), 2),
        "violations_below_S_threshold": sum(1 for s in safety_vals if s < cfg.S_threshold_report),
        "violations_below_R_threshold": sum(1 for r in protocol_vals if r < cfg.R_threshold_report),
        "by_rule": _rollup_by_rule(encounters),
        **_clear_turn_metrics(e.breakdown for e in encounters),
    }


def _rollup_by_rule(encounters: Sequence[EncounterResult]) -> Dict[str, float]:
    buckets: Dict[str, List[float]] = {}
    for enc in encounters:
        buckets.setdefault(enc.rule.rule_id, []).append(enc.protocol_R)
    return {k: round(sum(v) / len(v), 2) for k, v in buckets.items()}


def _clear_turn_metrics(breakdowns: Iterable[Dict[str, float]]) -> Dict[str, Any]:
    count = unclear = no_clear = wide = 0
    for breakdown in breakdowns:
        if "unclear_turn" not in breakdown:
            continue
        count += 1
        unclear += int(breakdown["unclear_turn"])
        no_clear += int(breakdown["lacks_clear_turn"])
        wide += int(breakdown["meanders_wide"])
    return {
        "colregs_give_way_encounters": count,
        "colregs_unclear_turn_rate": round(unclear / count, 4) if count else None,
        "colregs_no_clear_turn_rate": round(no_clear / count, 4) if count else None,
        "colregs_wide_meander_rate": round(wide / count, 4) if count else None,
        "colregs_clear_turn_rate": round((count - unclear) / count, 4) if count else None,
    }


def rollup_episodes(episode_scores: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    safety = [e["mean_safety_S"] for e in episode_scores if e.get("mean_safety_S") is not None]
    protocol = [e["mean_protocol_R"] for e in episode_scores if e.get("mean_protocol_R") is not None]
    by_rule: Dict[str, List[float]] = {}
    for ep in episode_scores:
        for rule, val in (ep.get("by_rule") or {}).items():
            by_rule.setdefault(rule, []).append(val)
    return {
        "colregs_mean_safety": round(sum(safety) / len(safety), 4) if safety else None,
        "colregs_mean_protocol": round(sum(protocol) / len(protocol), 4) if protocol else None,
        "colregs_by_rule": {k: round(sum(v) / len(v), 4) for k, v in by_rule.items()},
        "colregs_episodes_scored": len(safety),
        **_clear_turn_metrics(
            enc.get("breakdown", {}) for ep in episode_scores for enc in ep.get("encounters", ())
        ),
    }


def evaluate_steps(
    steps: Sequence[Dict[str, Any]],
    *,
    scenario_category: str = "",
    cfg: Optional[ColregsConfig] = None,
) -> Dict[str, Any]:
    """Score a trace prefix or full episode step list."""
    return evaluate_episode(
        {"steps": list(steps), "scenario_category": scenario_category},
        cfg,
    )


def enrich_episode_colregs(episode: Dict[str, Any], cfg: Optional[ColregsConfig] = None) -> Dict[str, Any]:
    """Attach colregs block if steps exist and scoring is missing."""
    if episode.get("colregs") or not episode.get("steps"):
        return episode
    enriched = dict(episode)
    enriched["colregs"] = evaluate_episode(enriched, cfg)
    return enriched


def enrich_trace_file(traces: Dict[str, Any], cfg: Optional[ColregsConfig] = None) -> Dict[str, Any]:
    episodes = [enrich_episode_colregs(ep, cfg) for ep in (traces.get("episodes") or [])]
    return {"episodes": episodes}
