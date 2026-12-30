"""Live playground sessions for the trained planners in models/ (served by serve.py).

Coordinates are metres with x east and y north; angles are degrees, compass style.
"""

from __future__ import annotations

import json
import math
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
from stable_baselines3 import PPO

import motorsailing as M
import prepare as P
import sailing as S
from api_parse import ApiParseError, parse_float, parse_int
from colregs.live import live_status_for_step
from env import BoatNavEnv
from policy_infer import safe_model_predict

ROOT = Path(__file__).resolve().parent
MODELS_DIR = ROOT / "models"

PLANNERS: Dict[str, Dict[str, str]] = {
    "nominal": {
        "label": "Nominal",
        "blurb": "Powered USV planner trained on the nominal hull. Click to drop waypoints.",
    },
    "vessels": {
        "label": "Vessel classes",
        "blurb": "One planner, five hulls from cargo ship to jetski, all sent to the same waypoints.",
    },
    "sailing": {
        "label": "Sailing",
        "blurb": "Wind-powered planner. Drop marks and shift the wind to watch it tack and gybe.",
    },
    "motorsailing": {
        "label": "Motorsailing",
        "blurb": "Sail and motor planner. Shift the wind and see energy use versus pure motoring.",
    },
    "colregs": {
        "label": "COLREGs",
        "blurb": "Traffic-aware planner. Pick an encounter or drag on the chart to launch a contact.",
    },
}

WORLD = {"min_x": -1000.0, "max_x": 1000.0, "min_y": -700.0, "max_y": 700.0}
MAX_WAYPOINTS = 12
MAX_SESSIONS = 32
MAX_STEP_BATCH = 30
MAX_CONTACTS = P.N_MAX_CONTACTS
START_SPEED_MPS = 3.0
MAX_CURRENT_MPS = 10.0
SEA_STATE = ("gusts", "waves", "turbulence")

# name -> (own start, waypoint, contacts as (x, y, cog_deg, sog_mps))
# Own ship runs north as in the training traffic cases; the policy avoids far worse east or west.
SCENARIOS: Dict[str, Tuple[Tuple[float, float], Tuple[float, float], List[Tuple[float, ...]]]] = {
    "head_on": ((0, -600), (0, 600), [(0, 600, 180, 5.0)]),
    "crossing_starboard": ((0, -600), (0, 600), [(600, 0, 270, 5.0)]),
    "crossing_port": ((0, -600), (0, 600), [(-600, 0, 90, 5.0)]),
    "overtaking": ((0, -600), (0, 700), [(0, -300, 0, 2.0)]),
    "overtaken": ((0, -300), (0, 700), [(10, -700, 0, 7.5)]),
    "busy_water": (
        (200, -700),
        (-200, 700),
        [(-150, 500, 165, 4.0), (600, -50, 275, 4.0), (-550, 150, 95, 3.0)],
    ),
}


class PlaygroundError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


_models: Dict[Path, Tuple[float, PPO]] = {}
_models_lock = threading.Lock()
_sessions: "OrderedDict[str, Any]" = OrderedDict()
_sessions_lock = threading.Lock()


def checkpoint_path(planner: str) -> Path:
    name = "sailing_model.zip" if planner == "sailing" else "model.zip"
    return MODELS_DIR / planner / name


def load_model(planner: str) -> PPO:
    path = checkpoint_path(planner)
    if not path.exists():
        raise PlaygroundError(
            f"No trained {planner} planner: put its checkpoint at {path.relative_to(MODELS_DIR.parent).as_posix()}",
            status=404,
        )
    mtime = path.stat().st_mtime
    with _models_lock:
        if path not in _models or _models[path][0] != mtime:
            model = PPO.load(str(path), device="cpu")
            if planner in ("sailing", "motorsailing"):
                action_dim = M.MOTORSAILING_ACTION_DIM if planner == "motorsailing" else 2
                if (model.observation_space.shape not in ((S.SAILING_V1_OBS_DIM,), (S.SAILING_OBS_DIM,))
                        or model.action_space.shape != (action_dim,)):
                    raise PlaygroundError(f"{planner} checkpoint must use sailing schema v1 or v2 and {action_dim} actions")
            else:
                size = model.observation_space.shape[0]
                if size != P.OBS_DIM:
                    raise PlaygroundError(f"{planner} checkpoint expects {size} observations, not {P.OBS_DIM}")
            _models[path] = (mtime, model)
        return _models[path][1]


def catalog() -> List[Dict[str, Any]]:
    out = []
    for key, meta in PLANNERS.items():
        info_path = MODELS_DIR / key / "info.json"
        info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
        path = checkpoint_path(key)
        out.append(
            {
                "id": key,
                **meta,
                "available": path.exists(),
                "checkpoint": path.relative_to(MODELS_DIR.parent).as_posix(),
                "info": info,
            }
        )
    return out


def _number(body: Dict[str, Any], name: str, default: float) -> float:
    value = parse_float(body.get(name), default, name=name)
    if not math.isfinite(value):
        raise PlaygroundError(f"{name} must be finite")
    return value


def _point(body: Dict[str, Any]) -> Tuple[float, float]:
    x = _number(body, "x", 0.0)
    y = _number(body, "y", 0.0)
    return (
        min(max(x, WORLD["min_x"]), WORLD["max_x"]),
        min(max(y, WORLD["min_y"]), WORLD["max_y"]),
    )


def _add_waypoint(waypoints: List[Tuple[float, float]], point: Tuple[float, float]) -> None:
    if len(waypoints) >= MAX_WAYPOINTS:
        raise PlaygroundError(f"at most {MAX_WAYPOINTS} waypoints")
    waypoints.append(point)


class PoweredSession:
    """Nominal, vessel-class and COLREGs planners on the 3-DOF powered plant."""

    def __init__(self, planner: str) -> None:
        self.planner = planner
        self.model = load_model(planner)
        classes = P.VESSEL_CLASS_PLANTS if planner == "vessels" else {"nominal_usv": P.PLANT_NOMINAL}
        self.plants = {name: P.plant_from_dict(params) for name, params in classes.items()}
        self.current = P.WaterCurrent()
        self.scenario: Optional[str] = None
        self.contacts: List[P.ContactState] = []
        self.waypoints: List[Tuple[float, float]] = []
        self.start = (-700.0, 0.0)
        if planner == "colregs":
            self.load_scenario("head_on")
        else:
            self.waypoints = [(100.0, 250.0), (600.0, -250.0)]
            self.reset_boats()

    def reset_boats(self) -> None:
        self.time_s = 0
        self.boats: List[Dict[str, Any]] = []
        sx, sy = self.start
        tx, ty = self.waypoints[0] if self.waypoints else (sx + 1.0, sy)
        for name, plant in self.plants.items():
            env = BoatNavEnv(
                mode="avoid" if self.planner == "colregs" else "navigate",
                training_randomize=False,
                nominal_plant=plant,
                dynamics_jitter=False,
                current_enabled=False,
                continuous=True,
            )
            env.reset(seed=0)
            env.mission = None
            own = env.own
            own.x_m, own.y_m = sx, sy
            own.speed_mps = own.cmd_speed_mps = START_SPEED_MPS
            own.heading_rad = own.cmd_heading_rad = math.atan2(tx - sx, ty - sy)
            own.sway_mps = own.yaw_rate_rps = 0.0
            env.origin_x, env.origin_y = sx, sy
            self.boats.append(
                {"name": name, "env": env, "leg": 0, "arrived_s": None, "min_range": None, "hit": False}
            )

    def load_scenario(self, name: str) -> None:
        if name not in SCENARIOS:
            raise PlaygroundError(f"unknown scenario {name!r}")
        start, goal, contacts = SCENARIOS[name]
        self.scenario = name
        self.start = start
        self.waypoints = [goal]
        self.contacts = []
        for contact in contacts:
            self.add_contact(*contact)
        self.reset_boats()

    def add_contact(self, x: float, y: float, cog_deg: float, sog: float, vessel_class: str = "workboat") -> None:
        if len(self.contacts) >= MAX_CONTACTS:
            raise PlaygroundError(f"at most {MAX_CONTACTS} contacts")
        if vessel_class not in P.VESSEL_CLASSES:
            raise PlaygroundError(f"unknown vessel class {vessel_class!r}")
        sog = min(max(sog, 0.0), P.V_MAX_MPS)
        self.contacts.append(
            P.ContactState(
                x_m=x, y_m=y, cog_rad=math.radians(cog_deg), sog_mps=sog, speed_mps=sog,
                radius_m=P.radius_for_class(vessel_class), vessel_class=vessel_class,
            )
        )

    def command(self, action: str, body: Dict[str, Any]) -> None:
        if action == "waypoint":
            point = _point(body)
            if body.get("append"):
                _add_waypoint(self.waypoints, point)
            else:
                self.waypoints = [point]
                for boat in self.boats:
                    boat["leg"] = 0
            for boat in self.boats:
                boat["arrived_s"] = None
        elif action == "contact" and self.planner == "colregs":
            x, y = _point(body)
            self.add_contact(
                x, y,
                _number(body, "cog_deg", 0.0),
                _number(body, "sog", 4.0),
                str(body.get("vessel_class", "workboat")),
            )
        elif action == "clear_contacts" and self.planner == "colregs":
            self.contacts = []
        elif action == "clear_waypoints":
            self.waypoints = []
            for boat in self.boats:
                boat["leg"] = 0
                boat["arrived_s"] = None
        elif action == "scenario" and self.planner == "colregs":
            self.load_scenario(str(body.get("name")))
        elif action == "current":
            speed = min(max(_number(body, "speed", 0.0), 0.0), MAX_CURRENT_MPS)
            toward = math.radians(_number(body, "toward_deg", 0.0))
            self.current = P.WaterCurrent(speed * math.sin(toward), speed * math.cos(toward))
        else:
            raise PlaygroundError(f"unknown action {action!r} for {self.planner}")

    def _step_boat(self, boat: Dict[str, Any]) -> None:
        env = boat["env"]
        goal_x, goal_y = self.waypoints[boat["leg"]]
        env.goal_x, env.goal_y = goal_x, goal_y
        env.dest_x, env.dest_y = self.waypoints[-1]
        env.water_current = self.current
        env.contacts = self.contacts
        obs = P.pack_observation(
            env.own, goal_x, goal_y, has_goal=True, contacts=self.contacts,
            origin_x=env.origin_x, origin_y=env.origin_y, current=self.current,
            out=env._obs, dest_x=env.dest_x, dest_y=env.dest_y, plant=env.plant,
        )
        action, _ = safe_model_predict(
            self.model, obs[: self.model.observation_space.shape[0]], deterministic=True
        )
        env.step(action, advance_contacts=False)
        if P.goal_range(env.own, goal_x, goal_y) < P.GOAL_SUCCESS_RANGE_M:
            if boat["leg"] < len(self.waypoints) - 1:
                boat["leg"] += 1
                env.leg_start_x, env.leg_start_y = env.own.x_m, env.own.y_m
            elif boat["arrived_s"] is None:
                boat["arrived_s"] = self.time_s

    def step(self, steps: int) -> List[List[List[float]]]:
        trails: List[List[List[float]]] = [[] for _ in self.boats]
        if not self.waypoints:
            return trails
        for _ in range(steps):
            self.time_s += 1
            for boat in self.boats:
                self._step_boat(boat)
            # As in BoatNavEnv.step, the policy observes contacts before they advance.
            for contact in self.contacts:
                contact.step(P.DT_S)
            for trail, boat in zip(trails, self.boats):
                own = boat["env"].own
                trail.append([round(own.x_m, 1), round(own.y_m, 1)])
                if self.contacts:
                    nearest = P.min_contact_range(own, self.contacts)
                    boat["min_range"] = nearest if boat["min_range"] is None else min(boat["min_range"], nearest)
                    boat["hit"] = boat["hit"] or P.check_collision(own, self.contacts, P.OWN_RADIUS_M)
        return trails

    def state(self) -> Dict[str, Any]:
        boats = []
        for boat in self.boats:
            own = boat["env"].own
            goal = self.waypoints[boat["leg"]] if self.waypoints else None
            boats.append(
                {
                    "name": boat["name"],
                    "x": round(own.x_m, 1),
                    "y": round(own.y_m, 1),
                    "heading_deg": round(math.degrees(own.heading_rad) % 360.0, 1),
                    "cmd_heading_deg": round(math.degrees(own.cmd_heading_rad) % 360.0, 1),
                    "speed": round(own.speed_mps, 2),
                    "cmd_speed": round(own.cmd_speed_mps, 2),
                    "leg": boat["leg"],
                    "range": round(P.goal_range(own, *goal), 1) if goal else None,
                    "arrived_s": boat["arrived_s"],
                    "min_contact_range": None if boat["min_range"] is None else round(boat["min_range"], 1),
                    "collided": boat["hit"],
                }
            )
        live: List[Dict[str, Any]] = []
        if self.planner == "colregs" and self.contacts:
            own = self.boats[0]["env"].own
            goal = self.waypoints[self.boats[0]["leg"]] if self.waypoints else (own.x_m, own.y_m)
            step = P.snapshot_step(self.time_s, own, goal[0], goal[1], self.contacts)
            step["own"]["sway"] = own.sway_mps
            live = live_status_for_step(step, water_current=self.current)["live_contacts"]
        return {
            "planner": self.planner,
            "time_s": self.time_s,
            "scenario": self.scenario,
            "start": list(self.start),
            "waypoints": [list(w) for w in self.waypoints],
            "current": self.current.to_dict(),
            "contacts": [
                {
                    "x": round(c.x_m, 1),
                    "y": round(c.y_m, 1),
                    "cog_deg": round(math.degrees(c.cog_rad) % 360.0, 1),
                    "sog": round(c.sog_mps, 2),
                    "radius": c.radius_m,
                }
                for c in self.contacts
            ],
            "colregs": live,
            "boats": boats,
        }


class SailingSession:
    planner = "sailing"
    sim_class = S.SailingSim

    def __init__(self) -> None:
        self.model = load_model(self.planner)
        self.sim = self.sim_class(1, "cpu")
        self.wind_from_deg = 0.0
        self.tws = 8.0
        self.waypoints: List[Tuple[float, float]] = [(0.0, 450.0), (0.0, -450.0)]
        self.start = (0.0, -450.0)
        self.reset_boats()

    def reset_boats(self) -> None:
        case = S.SailingCase(
            category="playground", wind_from=math.radians(self.wind_from_deg), tws=self.tws,
            heading=math.radians(self.wind_from_deg + 90.0), speed=1.0, wp_x=0.0, wp_y=0.0,
            dest_x=0.0, dest_y=0.0, current_x=0.0, current_y=0.0,
        )
        self.sim.reset_to([case])
        self.sim.x[:], self.sim.y[:] = self.start
        self.time_s = self.leg = self.tacks = self.gybes = 0
        self.trim = 0.0
        self.arrived_s: Optional[int] = None

    def command(self, action: str, body: Dict[str, Any]) -> None:
        if action == "waypoint":
            point = _point(body)
            if body.get("append"):
                _add_waypoint(self.waypoints, point)
            else:
                self.waypoints, self.leg = [point], 0
            self.arrived_s = None
        elif action == "clear_waypoints":
            self.waypoints, self.leg, self.arrived_s = [], 0, None
        elif action == "wind":
            self.wind_from_deg = _number(body, "from_deg", self.wind_from_deg) % 360.0
            tws = _number(body, "tws", self.tws)
            self.tws = min(max(tws, S.TWS_MIN_MPS), S.TWS_MAX_MPS)
            self.sim.set_wind(math.radians(self.wind_from_deg), self.tws)
        elif action == "sea_state" and self.planner == "sailing":
            flags = {name: body[name] for name in SEA_STATE if name in body}
            if not all(isinstance(value, bool) for value in flags.values()):
                raise PlaygroundError("sea state flags must be true or false")
            for name, value in flags.items():
                setattr(self.sim, f"{name}_enabled", value)
            self.sim.set_wind(math.radians(self.wind_from_deg), self.tws)
        else:
            raise PlaygroundError(f"unknown action {action!r} for {self.planner}")

    def _apply_action(self, obs: torch.Tensor, action: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        heading, _, trim = S.action_to_setpoints(obs, action)
        self.trim = float(trim[0])
        return self.sim.sail(heading, trim)

    def step(self, steps: int) -> List[List[List[float]]]:
        trail: List[List[float]] = []
        sim = self.sim
        for _ in range(steps):
            # The planner was trained to finish on arrival; it has no hold behaviour.
            if not self.waypoints or self.arrived_s is not None:
                break
            (sim.wp_x[:], sim.wp_y[:]), (sim.dest_x[:], sim.dest_y[:]) = (
                self.waypoints[self.leg], self.waypoints[-1],
            )
            obs = sim.observe()
            policy_obs = S.policy_observation(obs, self.model.observation_space.shape[0])
            action, _ = safe_model_predict(self.model, policy_obs.numpy(), deterministic=True)
            with torch.no_grad():
                tacked, gybed = self._apply_action(obs, torch.as_tensor(action, dtype=torch.float32))
            self.time_s += 1
            self.tacks += int(tacked[0])
            self.gybes += int(gybed[0])
            x, y = float(sim.x[0]), float(sim.y[0])
            trail.append([round(x, 1), round(y, 1)])
            wx, wy = self.waypoints[self.leg]
            if math.hypot(wx - x, wy - y) < S.ARRIVAL_RADIUS_M:
                if self.leg < len(self.waypoints) - 1:
                    self.leg += 1
                else:
                    self.arrived_s = self.time_s
        return [trail]

    def state(self) -> Dict[str, Any]:
        x, y = float(self.sim.x[0]), float(self.sim.y[0])
        heading = math.degrees(float(self.sim.heading[0])) % 360.0
        goal = self.waypoints[self.leg] if self.waypoints else None
        return {
            "planner": self.planner,
            "time_s": self.time_s,
            "start": list(self.start),
            "waypoints": [list(w) for w in self.waypoints],
            "contacts": [],
            "wind": {"from_deg": self.wind_from_deg, "tws": self.tws},
            "sea_state": {name: getattr(self.sim, f"{name}_enabled") for name in SEA_STATE},
            "boats": [
                {
                    "name": "sailboat",
                    "x": round(x, 1),
                    "y": round(y, 1),
                    "heading_deg": round(heading, 1),
                    "speed": round(float(self.sim.speed[0]), 2),
                    "twa_deg": round((heading - self.wind_from_deg + 180.0) % 360.0 - 180.0, 1),
                    "trim": round(self.trim, 2),
                    "heel_deg": round(math.degrees(float(self.sim.heel[0])), 1),
                    "pitch_deg": round(math.degrees(float(self.sim.pitch[0])), 1),
                    "wave_height_m": round(float(self.sim.wave_height[0]), 2),
                    "tacks": self.tacks,
                    "gybes": self.gybes,
                    "leg": self.leg,
                    "range": round(math.hypot(goal[0] - x, goal[1] - y), 1) if goal else None,
                    "arrived_s": self.arrived_s,
                }
            ],
        }


class MotorsailingSession(SailingSession):
    planner = "motorsailing"
    sim_class = M.MotorsailingSim

    def reset_boats(self) -> None:
        super().reset_boats()
        self.motor_throttle = 0.0
        self.distance_m = 0.0

    def _apply_action(self, obs: torch.Tensor, action: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        x, y = self.sim.x, self.sim.y
        out = self.sim.step(action)
        self.trim = float((action[0, 1].clamp(-1.0, 1.0) + 1.0) * 0.5)
        self.motor_throttle = float(out["motor_throttle"][0])
        self.distance_m += float(torch.hypot(self.sim.x - x, self.sim.y - y)[0])
        return out["tacked"], out["gybed"]

    def state(self) -> Dict[str, Any]:
        state = super().state()
        energy_wh = float(self.sim.energy_wh[0])
        wh_per_km = energy_wh * 1000.0 / self.distance_m if self.distance_m > 0.0 else None
        saved_pct = 100.0 * (1.0 - wh_per_km / M.PURE_MOTOR_WH_PER_KM) if wh_per_km is not None else None
        state["boats"][0].update(
            name="motorsailer",
            motor_throttle=round(self.motor_throttle, 4),
            power_kw=round(M.MOTOR_MAX_POWER_KW * self.motor_throttle**1.5, 3),
            energy_wh=round(energy_wh, 3),
            energy_per_km_wh=round(wh_per_km, 2) if wh_per_km is not None else None,
            pure_motor_wh_per_km=round(M.PURE_MOTOR_WH_PER_KM, 2),
            energy_savings_pct=round(saved_pct, 2) if saved_pct is not None else None,
        )
        return state


def _payload(session_id: str, session: Any, trails: Optional[list] = None) -> Dict[str, Any]:
    return {"ok": True, "session": session_id, "world": WORLD, "trails": trails, **session.state()}


def handle(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """POST /api/play/{new,command,step}."""
    with _sessions_lock:
        if path == "/api/play/new":
            planner = str(body.get("planner", ""))
            if planner not in PLANNERS:
                raise PlaygroundError(f"unknown planner {planner!r}")
            if planner == "motorsailing":
                session = MotorsailingSession()
            elif planner == "sailing":
                session = SailingSession()
            else:
                session = PoweredSession(planner)
            session_id = uuid.uuid4().hex
            _sessions[session_id] = session
            while len(_sessions) > MAX_SESSIONS:
                _sessions.popitem(last=False)
            return _payload(session_id, session)

        session_id = str(body.get("session", ""))
        session = _sessions.get(session_id)
        if session is None:
            raise PlaygroundError("session expired", status=409)
        _sessions.move_to_end(session_id)
        try:
            if path == "/api/play/step":
                steps = parse_int(body.get("steps"), 1, name="steps", minimum=1, maximum=MAX_STEP_BATCH)
                return _payload(session_id, session, session.step(steps))
            if path == "/api/play/command":
                action = str(body.get("action", ""))
                if action == "reset":
                    session.reset_boats()
                    if session.planner == "colregs" and session.scenario:
                        session.load_scenario(session.scenario)
                else:
                    session.command(action, body)
                return _payload(session_id, session)
        except ApiParseError as exc:
            raise PlaygroundError(str(exc)) from exc
        raise PlaygroundError("not found", status=404)
