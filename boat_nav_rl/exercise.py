"""Interactive exercise sandbox — three policy-controlled vessels, click-to-set goal."""

from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
from stable_baselines3 import PPO

import motorsailing as M
import prepare as P
import sailing as S
from colregs.live import live_status_for_step
from colregs.evaluate import evaluate_steps
from device_util import resolve_device
from mission import NavigationMission
from motorsailing_train import CHECKPOINT_NAME as MOTORSAILING_CHECKPOINT_NAME
from policy_infer import safe_model_predict
from rewards import reward_config_from_overrides

from runs_util import safe_run_dir, validate_run_id

ROOT = Path(__file__).resolve().parent
RUNS_DIR = ROOT / "runs"

_MODEL_CACHE_MAX = 3

WORLD_BOUNDS = dict(P.WORLD_BOUNDS)

# Three start positions (m) — same model, different spawn points
DEFAULT_STARTS: List[Tuple[float, float]] = [
    (-500.0, -250.0),
    (-500.0, 0.0),
    (-500.0, 250.0),
]

DEFAULT_GOAL = (400.0, 0.0)
DEFAULT_WIND = (0.0, 8.0)

# Full protocol eval is expensive; live pose scoring runs every frame.
COLREGS_FULL_EVAL_INTERVAL = max(
    1, int(os.environ.get("EXERCISE_COLREGS_FULL_EVAL_INTERVAL", "8"))
)
EXERCISE_MAX_STEP_BATCH = 20

_model_cache: Dict[str, PPO] = {}
_model_lock = threading.Lock()
_session_lock = threading.Lock()
_session: ExerciseSession | MotorsailingExerciseSession | None = None


class ExerciseNotInitializedError(Exception):
    """No active exercise session."""


class GoalRejectedError(Exception):
    """Waypoint could not be applied (mission planner rejected)."""


def motorsailing_checkpoint(run_dir: Path) -> Path:
    return run_dir / f"{MOTORSAILING_CHECKPOINT_NAME}.zip"


def _load_run_metrics(run_id: str) -> Dict[str, Any]:
    safe_id = validate_run_id(run_id)
    path = safe_run_dir(safe_id, RUNS_DIR) / "metrics.json"
    if not path.exists():
        raise FileNotFoundError(f"Run not found: {safe_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_policy(run_id: str) -> PPO:
    safe_id = validate_run_id(run_id)
    with _model_lock:
        if safe_id in _model_cache:
            return _model_cache[safe_id]
        run_dir = safe_run_dir(safe_id, RUNS_DIR)
        ckpt = motorsailing_checkpoint(run_dir)
        motorsailing = ckpt.is_file()
        if not motorsailing:
            ckpt = run_dir / "model"
        if not (ckpt.with_suffix(".zip").exists() or ckpt.exists()):
            raise FileNotFoundError(f"No model checkpoint for run {safe_id}")
        while len(_model_cache) >= _MODEL_CACHE_MAX:
            _model_cache.pop(next(iter(_model_cache)))
        device = resolve_device("cpu")
        model = PPO.load(str(ckpt), device=device)
        obs_dim = M.MOTORSAILING_OBS_DIM if motorsailing else P.OBS_DIM
        schema = M.MOTORSAILING_SCHEMA_VERSION if motorsailing else P.OBS_SCHEMA_VERSION
        if model.observation_space.shape != (obs_dim,):
            raise ValueError(
                f"Checkpoint observation shape {model.observation_space.shape} does not match "
                f"schema v{schema} ({obs_dim},)"
            )
        if motorsailing and model.action_space.shape != (M.MOTORSAILING_ACTION_DIM,):
            raise ValueError(f"Invalid motorsailing checkpoint action shape: {model.action_space.shape}")
        _model_cache[safe_id] = model
        return model


def _apply_exercise_spawn(
    env: "BoatNavEnv",
    *,
    sx: float,
    sy: float,
    goal_x: float,
    goal_y: float,
    mission: NavigationMission,
    seed: int,
    contacts: List[P.ContactState],
) -> None:
    """Reset env without random scenario, then apply exercise pose and shared mission."""
    env.reset(seed=seed)
    env.mission = mission
    env.own.x_m = sx
    env.own.y_m = sy
    env.own.speed_mps = 3.5
    init_brg = math.atan2(goal_x - sx, goal_y - sy)
    env.own.heading_rad = init_brg
    env.own.cmd_heading_rad = init_brg
    env.own.cmd_speed_mps = 3.5
    env.origin_x = sx
    env.origin_y = sy
    env.goal_x = goal_x
    env.goal_y = goal_y
    env.dest_x, env.dest_y = mission.destination()
    env.contacts = contacts
    env.initial_goal_range = P.goal_range(env.own, goal_x, goal_y)
    env.prev_goal_range = env.initial_goal_range
    env.leg_start_x = sx
    env.leg_start_y = sy
    env.goal_hold_steps = 0
    env.step_count = 0
    P.pack_observation(
        env.own,
        env.goal_x,
        env.goal_y,
        has_goal=True,
        contacts=contacts,
        origin_x=env.origin_x,
        origin_y=env.origin_y,
        current=env.water_current,
        out=env._obs,
        dest_x=env.dest_x,
        dest_y=env.dest_y,
        plant=env.plant,
    )
    env._last_obs = env._obs


class ExerciseSession:
    def __init__(
        self,
        run_id: str,
        *,
        goal_hold_sec: Optional[int] = None,
        current_enabled: Optional[bool] = None,
    ) -> None:
        from env import BoatNavEnv

        metrics = _load_run_metrics(run_id)
        cfg = metrics.get("config") or {}
        plant = P.plant_from_dict(cfg.get("nominal_plant") or P.PLANT_NOMINAL)
        hold = goal_hold_sec if goal_hold_sec is not None else int(
            cfg.get("goal_hold_sec", P.DEFAULT_GOAL_HOLD_SEC)
        )
        cur = True if current_enabled is None else bool(current_enabled)
        dyn_jitter = False
        if "current_enabled" in cfg and current_enabled is None:
            cur = bool(cfg["current_enabled"])
        if "dynamics_jitter" in cfg:
            dyn_jitter = bool(cfg["dynamics_jitter"])
        elif metrics.get("config", {}).get("dynamics_jitter") is not None:
            dyn_jitter = bool(metrics["config"]["dynamics_jitter"])

        reward_weights = cfg.get("reward_weights") or {}
        gated_hold = cfg.get("gated_hold")
        reward_config = reward_config_from_overrides(reward_weights, gated_hold=gated_hold)

        self.run_id = run_id
        self.mode = str(metrics.get("mode", P.DEFAULT_MODE))
        self.model = load_policy(run_id)
        self.goal_x, self.goal_y = DEFAULT_GOAL
        self.bounds = dict(WORLD_BOUNDS)
        self.mission = NavigationMission.single_goal(
            self.goal_x, self.goal_y, np.random.default_rng(42), dt_s=P.DT_S
        )
        self.contacts: List[P.ContactState] = []
        self.traces: List[List[Dict[str, Any]]] = [[], [], []]
        self.vessels: List[BoatNavEnv] = []
        self._colregs_frame = 0
        self._colregs_rollup_cache: List[Optional[Dict[str, Any]]] = [None, None, None]

        for i, (sx, sy) in enumerate(DEFAULT_STARTS):
            env = BoatNavEnv(
                mode=self.mode,
                training_randomize=False,
                nominal_plant=plant,
                dynamics_jitter=dyn_jitter,
                goal_hold_sec=hold,
                current_enabled=cur,
                continuous=True,
                reward_config=reward_config,
            )
            _apply_exercise_spawn(
                env,
                sx=sx,
                sy=sy,
                goal_x=self.goal_x,
                goal_y=self.goal_y,
                mission=self.mission,
                seed=7000 + i,
                contacts=self.contacts,
            )
            self.vessels.append(env)
        self._sync_contacts_to_envs()
        self._record_trace_snapshot()

    def _invalidate_colregs_cache(self) -> None:
        self._colregs_rollup_cache = [None, None, None]

    def _record_trace_snapshot(self) -> None:
        for i, env in enumerate(self.vessels):
            self.traces[i].append(
                P.snapshot_step(
                    env.step_count,
                    env.own,
                    self.goal_x,
                    self.goal_y,
                    self.contacts,
                )
            )
            if len(self.traces[i]) > 800:
                self.traces[i] = self.traces[i][-800:]

    def _colregs_payload(self) -> Dict[str, Any]:
        if not self.contacts:
            return {
                "vessels": [],
                "mean_safety_S": None,
                "mean_protocol_R": None,
                "live": {"live_contacts": [], "mean_live_safety_S": None},
            }

        self._colregs_frame += 1
        run_full = (
            self._colregs_frame % COLREGS_FULL_EVAL_INTERVAL == 0
            or any(cache is None for cache in self._colregs_rollup_cache)
        )

        vessel_scores: List[Dict[str, Any]] = []
        safety_vals: List[float] = []
        protocol_vals: List[float] = []
        live_payload: Optional[Dict[str, Any]] = None

        for i, trace in enumerate(self.traces):
            if not trace:
                continue
            live = live_status_for_step(trace[-1])
            if run_full or self._colregs_rollup_cache[i] is None:
                rollup = evaluate_steps(trace, scenario_category="exercise/live")
                self._colregs_rollup_cache[i] = rollup
            else:
                rollup = self._colregs_rollup_cache[i]
            if i == 0:
                live_payload = live
            label = chr(ord("A") + i)
            vessel_scores.append(
                {
                    "vessel": label,
                    "mean_safety_S": rollup.get("mean_safety_S")
                    if rollup.get("mean_safety_S") is not None
                    else live.get("mean_live_safety_S"),
                    "mean_protocol_R": rollup.get("mean_protocol_R")
                    if rollup.get("mean_protocol_R") is not None
                    else live.get("mean_live_protocol_R"),
                    "min_safety_S": rollup.get("min_safety_S")
                    if rollup.get("min_safety_S") is not None
                    else live.get("mean_live_safety_S"),
                    "by_rule": rollup.get("by_rule") or {},
                    "encounters": rollup.get("encounters") or [],
                    "live": live,
                }
            )
            mean_s = rollup.get("mean_safety_S")
            if mean_s is None:
                mean_s = live.get("mean_live_safety_S")
            if mean_s is not None:
                safety_vals.append(float(mean_s))
            mean_r = rollup.get("mean_protocol_R")
            if mean_r is None:
                mean_r = live.get("mean_live_protocol_R")
            if mean_r is not None:
                protocol_vals.append(float(mean_r))

        return {
            "vessels": vessel_scores,
            "mean_safety_S": round(sum(safety_vals) / len(safety_vals), 1) if safety_vals else None,
            "mean_protocol_R": round(sum(protocol_vals) / len(protocol_vals), 1)
            if protocol_vals
            else None,
            "live": live_payload or {"live_contacts": [], "mean_live_safety_S": None},
        }

    def _clip_xy(self, x_m: float, y_m: float) -> Tuple[float, float]:
        return (
            float(np.clip(x_m, self.bounds["min_x"], self.bounds["max_x"])),
            float(np.clip(y_m, self.bounds["min_y"], self.bounds["max_y"])),
        )

    def _sync_contacts_to_envs(self) -> None:
        for env in self.vessels:
            env.contacts = self.contacts
            P.pack_observation(
                env.own,
                env.goal_x,
                env.goal_y,
                has_goal=True,
                contacts=self.contacts,
                origin_x=env.origin_x,
                origin_y=env.origin_y,
                current=env.water_current,
                out=env._obs,
                dest_x=env.dest_x,
                dest_y=env.dest_y,
                plant=env.plant,
            )
            env._last_obs = env._obs

    def add_intruder(
        self,
        x_m: float,
        y_m: float,
        cog_deg: float,
        sog_mps: float,
        vessel_class: str = P.DEFAULT_VESSEL_CLASS,
    ) -> P.ContactState:
        x_m, y_m = self._clip_xy(x_m, y_m)
        vessel_class = vessel_class if vessel_class in P.VESSEL_CLASSES else P.DEFAULT_VESSEL_CLASS
        sog_mps = float(np.clip(sog_mps, 0.0, P.V_MAX_MPS))
        contact = P.ContactState(
            x_m=x_m,
            y_m=y_m,
            cog_rad=math.radians(cog_deg),
            sog_mps=sog_mps,
            speed_mps=sog_mps,
            radius_m=P.radius_for_class(vessel_class),
            vessel_class=vessel_class,
        )
        self.contacts.append(contact)
        self._sync_contacts_to_envs()
        self._invalidate_colregs_cache()
        self._record_trace_snapshot()
        return contact

    def clear_intruders(self) -> None:
        self.contacts.clear()
        self._sync_contacts_to_envs()
        self._invalidate_colregs_cache()
        self._record_trace_snapshot()

    def set_goal(self, x_m: float, y_m: float) -> bool:
        x_m, y_m = self._clip_xy(x_m, y_m)
        if not self.vessels:
            self.goal_x, self.goal_y = x_m, y_m
            return True
        ref = self.vessels[0]
        tr = self.mission.set_goal(
            ref.own.x_m,
            ref.own.y_m,
            x_m,
            y_m,
            self.goal_x,
            self.goal_y,
            P.goal_range_xy,
        )
        if tr is None:
            return False
        self.goal_x = tr.goal_x
        self.goal_y = tr.goal_y
        for env in self.vessels:
            gr = P.goal_range(env.own, x_m, y_m)
            env.goal_x = x_m
            env.goal_y = y_m
            env.dest_x, env.dest_y = self.mission.destination()
            env.leg_start_x = env.own.x_m
            env.leg_start_y = env.own.y_m
            env.goal_hold_steps = 0
            env.initial_goal_range = gr
            env.prev_goal_range = gr
            env.mission = self.mission
        self._sync_contacts_to_envs()
        self._invalidate_colregs_cache()
        self._record_trace_snapshot()
        return True

    def step(self, n_steps: int = 1) -> None:
        n_steps = max(1, min(int(n_steps), EXERCISE_MAX_STEP_BATCH))
        for _ in range(n_steps):
            for c in self.contacts:
                c.step(P.DT_S)
            for env in self.vessels:
                env.contacts = self.contacts
                action, _ = safe_model_predict(self.model, env._last_obs, deterministic=True)
                obs, _, _, _, _ = env.step(action, advance_contacts=False)
                env._last_obs = obs
            self._record_trace_snapshot()

    def reset_vessels(self) -> None:
        for i, env in enumerate(self.vessels):
            sx, sy = DEFAULT_STARTS[i]
            _apply_exercise_spawn(
                env,
                sx=sx,
                sy=sy,
                goal_x=self.goal_x,
                goal_y=self.goal_y,
                mission=self.mission,
                seed=8000 + i,
                contacts=self.contacts,
            )
        self.traces = [[], [], []]
        self._invalidate_colregs_cache()
        self._sync_contacts_to_envs()
        self._record_trace_snapshot()

    def _contact_payload(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for c in self.contacts:
            out.append(
                {
                    "x": round(c.x_m, 2),
                    "y": round(c.y_m, 2),
                    "cog_deg": round(math.degrees(c.cog_rad), 1),
                    "sog_mps": round(c.sog_mps, 2),
                    "radius_m": round(c.radius_m, 1),
                    "vessel_class": c.vessel_class,
                }
            )
        return out

    def to_dict(self) -> Dict[str, Any]:
        vessel_payload = []
        for i, env in enumerate(self.vessels):
            rng = P.goal_range(env.own, self.goal_x, self.goal_y)
            vessel_payload.append(
                {
                    "id": i,
                    "x": round(env.own.x_m, 2),
                    "y": round(env.own.y_m, 2),
                    "heading": round(env.own.heading_rad, 4),
                    "speed": round(env.own.speed_mps, 2),
                    "cmd_heading": round(env.own.cmd_heading_rad, 4),
                    "cmd_speed": round(env.own.cmd_speed_mps, 2),
                    "goal_range_m": round(rng, 2),
                    "in_goal_zone": rng < P.GOAL_SUCCESS_RANGE_M,
                    "goal_hold_steps": env.goal_hold_steps,
                    "goal_hold_required": env.goal_hold_steps_required,
                    "current": env.water_current.to_dict(),
                    "plant": env.episode_plant.to_dict(),
                }
            )
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "goal": {"x": round(self.goal_x, 2), "y": round(self.goal_y, 2)},
            "bounds": self.bounds,
            "goal_success_range_m": P.GOAL_SUCCESS_RANGE_M,
            "contacts": self._contact_payload(),
            "vessels": vessel_payload,
            "colregs": self._colregs_payload(),
        }


class MotorsailingExerciseSession:
    mode = "motorsailing"

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.model = load_policy(run_id)
        self.bounds = dict(WORLD_BOUNDS)
        self.goal_x, self.goal_y = DEFAULT_GOAL
        self.wind_from_deg, self.tws_mps = DEFAULT_WIND
        self.sim = M.MotorsailingSim(len(DEFAULT_STARTS), "cpu", current_enabled=False)
        self._starts = torch.tensor(DEFAULT_STARTS, dtype=torch.float32)
        self.reset_vessels()

    def set_wind(self, from_deg: float, tws_mps: float) -> None:
        if not math.isfinite(from_deg) or not math.isfinite(tws_mps):
            raise ValueError("wind direction and speed must be finite")
        self.wind_from_deg = from_deg % 360.0
        self.tws_mps = min(max(tws_mps, S.TWS_MIN_MPS), S.TWS_MAX_MPS)
        self.sim.wind_from.fill_(math.radians(self.wind_from_deg))
        self.sim.tws.fill_(self.tws_mps)
        self.sim.tack_side = torch.sign(S.wrap(self.sim.heading - self.sim.wind_from))

    def set_goal(self, x_m: float, y_m: float) -> bool:
        if not math.isfinite(x_m) or not math.isfinite(y_m):
            return False
        self.goal_x = float(np.clip(x_m, self.bounds["min_x"], self.bounds["max_x"]))
        self.goal_y = float(np.clip(y_m, self.bounds["min_y"], self.bounds["max_y"]))
        self.sim.wp_x.fill_(self.goal_x)
        self.sim.wp_y.fill_(self.goal_y)
        self.sim.dest_x.fill_(self.goal_x)
        self.sim.dest_y.fill_(self.goal_y)
        self.sim.on_final.fill_(True)
        self.sim.prev_range = torch.hypot(self.sim.wp_x - self.sim.x, self.sim.wp_y - self.sim.y)
        self.arrived = self.sim.prev_range < S.ARRIVAL_RADIUS_M
        self.sim.speed.masked_fill_(self.arrived, 0.0)
        return True

    def add_intruder(self, *_args) -> None:
        pass

    def clear_intruders(self) -> None:
        pass

    def step(self, n_steps: int = 1) -> None:
        sim = self.sim
        n_steps = max(1, min(int(n_steps), EXERCISE_MAX_STEP_BATCH))
        for _ in range(n_steps):
            action, _ = safe_model_predict(self.model, sim.observe().numpy(), deterministic=True)
            actions = torch.as_tensor(action, dtype=torch.float32).clamp(-1.0, 1.0)
            actions[self.arrived, 1:] = -1.0
            x, y, heading = sim.x, sim.y, sim.heading
            out = sim.step(actions)
            self.distance_m += torch.hypot(sim.x - x, sim.y - y)
            self.sail_trim = (actions[:, 1] + 1.0) * 0.5
            self.motor_throttle = out["motor_throttle"]
            sim.heading = torch.where(self.arrived, heading, sim.heading)
            self.arrived |= out["terminated"]
            sim.speed.masked_fill_(self.arrived, 0.0)
            sim.yaw_rate.masked_fill_(self.arrived, 0.0)

    def reset_vessels(self) -> None:
        sim = self.sim
        sim.reset()
        sim.x, sim.y = (pos.clone() for pos in self._starts.unbind(dim=1))
        sim.heading = torch.atan2(self.goal_x - sim.x, self.goal_y - sim.y)
        sim.speed.zero_()
        self.set_wind(self.wind_from_deg, self.tws_mps)
        self.set_goal(self.goal_x, self.goal_y)
        self.distance_m = torch.zeros(sim.n)
        self.sail_trim = torch.zeros(sim.n)
        self.motor_throttle = torch.zeros(sim.n)

    def to_dict(self) -> Dict[str, Any]:
        sim = self.sim
        power_kw = M.motor_power_kw(self.motor_throttle)
        cruise_throttle = M.PURE_MOTOR_THROTTLE
        cruise_speed_mps = M.MOTOR_MAX_SPEED_MPS * math.sqrt(cruise_throttle)
        cruise_power_kw = M.MOTOR_MAX_POWER_KW * cruise_throttle**1.5
        baseline_wh_per_km = cruise_power_kw * 1000.0 / (3.6 * cruise_speed_mps)
        vessel_payload = []
        for i in range(sim.n):
            distance = float(self.distance_m[i])
            energy = float(sim.energy_wh[i])
            wh_per_km = 1000.0 * energy / distance if distance > 0.0 else None
            vessel_payload.append({
                "id": i,
                "x": round(float(sim.x[i]), 2),
                "y": round(float(sim.y[i]), 2),
                "heading_deg": round(math.degrees(float(sim.heading[i])) % 360.0, 2),
                "speed_mps": round(float(sim.speed[i]), 2),
                "goal_range_m": round(float(sim.prev_range[i]), 2),
                "in_goal_zone": bool(self.arrived[i]),
                "sail_trim": round(float(self.sail_trim[i]), 4),
                "motor_throttle": round(float(self.motor_throttle[i]), 4),
                "power_kw": round(float(power_kw[i]), 3),
                "energy_wh": round(energy, 3),
                "distance_m": round(distance, 3),
                "energy_per_km_wh": round(wh_per_km, 2) if wh_per_km is not None else None,
                "pure_motor_wh_per_km": round(baseline_wh_per_km, 2),
                "energy_savings_pct": round(100.0 * (1.0 - wh_per_km / baseline_wh_per_km), 2)
                if wh_per_km is not None else None,
            })
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "goal": {"x": round(self.goal_x, 2), "y": round(self.goal_y, 2)},
            "bounds": self.bounds,
            "goal_success_range_m": S.ARRIVAL_RADIUS_M,
            "contacts": [],
            "vessels": vessel_payload,
            "wind": {"from_deg": self.wind_from_deg, "tws_mps": self.tws_mps},
        }


def get_session() -> ExerciseSession | MotorsailingExerciseSession | None:
    with _session_lock:
        return _session


def session_dict() -> Dict[str, Any]:
    with _session_lock:
        if _session is None:
            raise ExerciseNotInitializedError("exercise not initialized")
        return _session.to_dict()


def init_session(
    run_id: str,
    *,
    goal_hold_sec: Optional[int] = None,
    current_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    global _session
    safe_id = validate_run_id(run_id)
    if motorsailing_checkpoint(safe_run_dir(safe_id, RUNS_DIR)).is_file():
        session = MotorsailingExerciseSession(safe_id)
    else:
        session = ExerciseSession(
            safe_id,
            goal_hold_sec=goal_hold_sec,
            current_enabled=current_enabled,
        )
    with _session_lock:
        _session = session
        return _session.to_dict()


def mutate_session(mutator) -> Dict[str, Any]:
    with _session_lock:
        if _session is None:
            raise ExerciseNotInitializedError("exercise not initialized")
        mutator(_session)
        return _session.to_dict()


def set_goal_locked(x_m: float, y_m: float) -> Dict[str, Any]:
    def _mutator(session: ExerciseSession | MotorsailingExerciseSession) -> None:
        if not session.set_goal(x_m, y_m):
            raise GoalRejectedError("goal rejected")

    return mutate_session(_mutator)


def set_wind_locked(from_deg: float, tws_mps: float) -> Dict[str, Any]:
    def _mutator(session: ExerciseSession | MotorsailingExerciseSession) -> None:
        if not isinstance(session, MotorsailingExerciseSession):
            raise ValueError("wind controls are only available for motorsailing")
        session.set_wind(from_deg, tws_mps)

    return mutate_session(_mutator)


def resolve_exercise_run_id(run_id: Optional[str]) -> str:
    if run_id:
        safe_id = validate_run_id(str(run_id))
        if not motorsailing_checkpoint(safe_run_dir(safe_id, RUNS_DIR)).is_file():
            _load_run_metrics(safe_id)
        return safe_id
    runs = sorted(
        [
            p
            for p in RUNS_DIR.iterdir()
            if p.is_dir()
            and p.name not in ("_training",)
            and ((p / "model.zip").exists() or (
                motorsailing_checkpoint(p).is_file() and (p / "motorsailing_metrics.json").is_file()
            ))
        ],
        key=lambda p: p.name,
        reverse=True,
    )
    if not runs:
        raise FileNotFoundError("No trained runs with checkpoints found")
    return runs[0].name
