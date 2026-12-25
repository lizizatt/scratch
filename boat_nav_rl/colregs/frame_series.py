"""Incremental COLREGS frame scoring for replay scrubber (O(n) not O(n²))."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Set

import prepare as P

from colregs.config import ColregsConfig, load_config
from colregs.evaluate import _ContactTrack, _rollup_by_rule
from colregs.live import live_status_for_step
from colregs.trace_io import contact_from_step, own_from_step


class RollingEncounterTracker:
    """Update encounter state one step at a time instead of re-scoring prefixes."""

    def __init__(
        self,
        cfg: ColregsConfig,
        *,
        scenario_category: str = "",
        own_radius_m: float = P.OWN_RADIUS_M,
        water_current: Optional[P.WaterCurrent] = None,
    ) -> None:
        self.cfg = cfg
        self.scenario_category = scenario_category
        self.own_radius_m = own_radius_m
        self.water_current = water_current or P.WaterCurrent()
        self._contacts: Dict[int, _ContactTrack] = {}

    def ingest_step(self, step_idx: int, step: Dict[str, Any]) -> None:
        own = own_from_step(step)
        contacts = step.get("contacts") or []
        for i in range(len(contacts)):
            contact = contact_from_step(step, i)
            if contact is None:
                continue
            if i not in self._contacts:
                self._contacts[i] = _ContactTrack(i, contact.radius_m)
            self._contacts[i].observe(
                step_idx, own, contact, self.cfg, self.own_radius_m, self.water_current,
            )

    def rollup(self) -> Dict[str, Any]:
        encounters = [
            enc
            for rolling in self._contacts.values()
            if (enc := rolling.result(self.cfg, self.scenario_category, self.own_radius_m)) is not None
        ]
        if not encounters:
            return {
                "encounters": [],
                "mean_safety_S": None,
                "mean_protocol_R": None,
                "min_safety_S": None,
                "violations_below_S_threshold": 0,
                "violations_below_R_threshold": 0,
                "by_rule": {},
            }

        safety_vals = [e.safety_S for e in encounters]
        protocol_vals = [e.protocol_R for e in encounters]
        return {
            "encounters": [e.to_dict() for e in encounters],
            "mean_safety_S": round(sum(safety_vals) / len(safety_vals), 2),
            "mean_protocol_R": round(sum(protocol_vals) / len(protocol_vals), 2),
            "min_safety_S": round(min(safety_vals), 2),
            "violations_below_S_threshold": sum(
                1 for s in safety_vals if s < self.cfg.S_threshold_report
            ),
            "violations_below_R_threshold": sum(
                1 for r in protocol_vals if r < self.cfg.R_threshold_report
            ),
            "by_rule": _rollup_by_rule(encounters),
        }


def frame_score_series(
    steps: Sequence[Dict[str, Any]],
    *,
    scenario_category: str = "",
    cfg: Optional[ColregsConfig] = None,
    stride: int = 1,
) -> List[Dict[str, Any]]:
    """Precompute COLREGS rollup at each replay frame in one O(n) pass."""
    if not steps:
        return []

    stride = max(1, int(stride))
    cfg = cfg or load_config()
    indices: List[int] = list(range(0, len(steps), stride))
    if indices[-1] != len(steps) - 1:
        indices.append(len(steps) - 1)
    sample_frames: Set[int] = set(indices)

    tracker = RollingEncounterTracker(
        cfg,
        scenario_category=scenario_category,
    )
    series: List[Dict[str, Any]] = []

    for step_idx, step in enumerate(steps):
        tracker.ingest_step(step_idx, step)
        if step_idx not in sample_frames:
            continue
        rollup = tracker.rollup()
        live = live_status_for_step(step, cfg=cfg)
        series.append(
            {
                "frame": step_idx,
                "mean_safety_S": rollup.get("mean_safety_S"),
                "mean_protocol_R": rollup.get("mean_protocol_R"),
                "min_safety_S": rollup.get("min_safety_S"),
                "by_rule": rollup.get("by_rule") or {},
                "encounters": rollup.get("encounters") or [],
                "live": live,
            }
        )

    return series


def frame_score_series_naive(
    steps: Sequence[Dict[str, Any]],
    *,
    scenario_category: str = "",
    cfg: Optional[ColregsConfig] = None,
    stride: int = 1,
) -> List[Dict[str, Any]]:
    """Reference O(n²) implementation — for tests only."""
    from colregs.evaluate import evaluate_steps

    if not steps:
        return []
    stride = max(1, int(stride))
    cfg = cfg or load_config()
    indices = list(range(0, len(steps), stride))
    if indices[-1] != len(steps) - 1:
        indices.append(len(steps) - 1)
    series: List[Dict[str, Any]] = []
    for i in indices:
        rollup = evaluate_steps(steps[: i + 1], scenario_category=scenario_category, cfg=cfg)
        live = live_status_for_step(steps[i], cfg=cfg)
        series.append(
            {
                "frame": i,
                "mean_safety_S": rollup.get("mean_safety_S"),
                "mean_protocol_R": rollup.get("mean_protocol_R"),
                "min_safety_S": rollup.get("min_safety_S"),
                "by_rule": rollup.get("by_rule") or {},
                "encounters": rollup.get("encounters") or [],
                "live": live,
            }
        )
    return series
