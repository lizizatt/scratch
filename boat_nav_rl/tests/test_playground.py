"""Playground API: live sessions for the planners in models/."""

from __future__ import annotations

import json
import math
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import motorsailing as M
import playground as PG
import prepare as P
import sailing as S
from serve import Handler
from tests.test_api import free_port, get_json


def new(planner: str) -> dict:
    return PG.handle("/api/play/new", {"planner": planner})


def command(session: str, action: str, **body) -> dict:
    return PG.handle("/api/play/command", {"session": session, "action": action, **body})


def step(session: str, steps: int = PG.MAX_STEP_BATCH) -> dict:
    return PG.handle("/api/play/step", {"session": session, "steps": steps})


def run_until_arrived(session: str, limit_s: int) -> dict:
    state = step(session)
    while state["time_s"] < limit_s and any(b["arrived_s"] is None for b in state["boats"]):
        state = step(session)
    return state


def run_until_arrived(session: str, limit_s: int) -> dict:
    state = step(session)
    while state["time_s"] < limit_s and any(b["arrived_s"] is None for b in state["boats"]):
        state = step(session)
    return state


class TestPlaygroundPlanners(unittest.TestCase):
    def test_every_planner_has_a_committed_model(self):
        self.assertEqual([p["id"] for p in PG.catalog() if p["available"]], list(PG.PLANNERS))

    def test_powered_planners_reach_a_clicked_waypoint(self):
        for planner in ("nominal", "vessels"):
            with self.subTest(planner):
                session = new(planner)["session"]
                command(session, "waypoint", x=0, y=300)
                state = run_until_arrived(session, 600)
                self.assertNotIn(None, [b["arrived_s"] for b in state["boats"]])

    def test_missing_checkpoint_is_reported(self):
        with mock.patch.object(PG, "MODELS_DIR", PG.MODELS_DIR / "empty"):
            self.assertFalse(any(p["available"] for p in PG.catalog()))
            with self.assertRaises(PG.PlaygroundError) as caught:
                new("nominal")
            self.assertEqual(caught.exception.status, 404)

    def test_vessel_classes_share_the_route(self):
        state = new("vessels")
        self.assertEqual([b["name"] for b in state["boats"]], list(P.VESSEL_CLASS_PLANTS))
        state = step(state["session"], 20)
        self.assertEqual(len(state["trails"]), len(P.VESSEL_CLASS_PLANTS))
        self.assertEqual(len({(b["x"], b["y"]) for b in state["boats"]}), len(P.VESSEL_CLASS_PLANTS))

    def test_sailing_reaches_an_upwind_mark_by_tacking(self):
        session = new("sailing")["session"]
        command(session, "wind", from_deg=0, tws=8)
        command(session, "waypoint", x=0, y=300)
        state = run_until_arrived(session, 900)
        boat = state["boats"][0]
        self.assertIsNotNone(boat["arrived_s"])
        self.assertGreater(boat["tacks"], 0)

    def test_calm_wind_persists_with_v2_sailing_and_motorsailing_policies(self):
        for planner, active_motor in (("sailing", False), ("motorsailing", True)):
            with self.subTest(planner=planner):
                action = [[0.0, 1.0, 1.0]] if active_motor else [[0.0, 1.0]]
                model = mock.Mock()
                model.observation_space.shape = (S.SAILING_OBS_DIM,)
                model.predict.return_value = (np.asarray(action, dtype=np.float32), None)
                with mock.patch.object(PG, "load_model", return_value=model):
                    session = new(planner)["session"]
                command(session, "waypoint", x=0, y=500)
                step(session, 3)
                command(session, "wind", from_deg=90, tws=0)
                step(session)
                state = step(session)
                sim = PG._sessions[session].sim
                self.assertEqual(state["wind"]["tws"], 0.0)
                self.assertEqual(float(sim.tws[0]), 0.0)
                self.assertEqual(float(sim.wave_height[0]), 0.0)
                obs = model.predict.call_args.args[0]
                self.assertEqual(obs.shape, (1, S.SAILING_OBS_DIM))
                self.assertEqual(obs[0, 5], 0.0)
                if active_motor:
                    self.assertGreater(state["boats"][0]["energy_wh"], 0.0)
                    self.assertGreater(state["boats"][0]["speed"], 0.0)
                else:
                    self.assertEqual(state["boats"][0]["speed"], 0.0)

    def test_sailing_sea_state_toggles_and_attitude_telemetry(self):
        for planner in ("sailing", "motorsailing"):
            with self.subTest(planner=planner):
                state = new(planner)
                session = state["session"]
                self.assertEqual(state["sea_state"], {"gusts": True, "waves": True, "turbulence": True})
                command(session, "wind", from_deg=90, tws=8)
                command(session, "waypoint", x=0, y=500)
                boat = step(session, 10)["boats"][0]
                self.assertNotEqual(boat["heel_deg"], 0.0)
                self.assertGreater(boat["wave_height_m"], 0.0)
                self.assertIn("pitch_deg", boat)

                state = command(session, "sea_state", gusts=False, waves=False, turbulence=False)
                self.assertEqual(state["sea_state"], {"gusts": False, "waves": False, "turbulence": False})
                state = step(session, 3)
                sim = PG._sessions[session].sim
                self.assertEqual(state["boats"][0]["wave_height_m"], 0.0)
                self.assertEqual(float(sim.tws[0]), 8.0)
                self.assertEqual(float(sim.surge_turbulence[0]), 0.0)
                self.assertFalse(command(session, "reset")["sea_state"]["waves"])

                self.assertTrue(command(session, "sea_state", waves=True)["sea_state"]["waves"])
                self.assertGreater(float(sim.wave_height[0]), 0.0)
                self.assertEqual(
                    command(session, "sea_state")["sea_state"],
                    {"gusts": False, "waves": True, "turbulence": False},
                )
                with self.assertRaises(PG.PlaygroundError):
                    command(session, "sea_state", waves="no")
        with self.assertRaises(PG.PlaygroundError):
            command(new("nominal")["session"], "sea_state", waves=False)

    def test_committed_sailing_policy_drifts_to_a_stop_without_wind(self):
        session = new("sailing")["session"]
        command(session, "wind", tws=0)
        command(session, "waypoint", x=0, y=500)
        for _ in range(3):
            state = step(session)
        boat = state["boats"][0]
        self.assertEqual(state["wind"]["tws"], 0.0)
        self.assertTrue(all(math.isfinite(boat[key]) for key in ("x", "y", "speed", "heel_deg", "pitch_deg")))
        self.assertLess(boat["speed"], 0.05)
        self.assertIsNone(boat["arrived_s"])

    def test_motorsailing_uses_the_motor_and_reaches_an_upwind_mark(self):
        state = new("motorsailing")
        session = state["session"]
        self.assertEqual(state["planner"], "motorsailing")
        self.assertEqual(state["boats"][0]["energy_wh"], 0.0)
        self.assertIsNone(state["boats"][0]["energy_per_km_wh"])
        with self.assertRaises(PG.PlaygroundError) as caught:
            command(session, "wind", tws=math.nan)
        self.assertEqual(caught.exception.status, 400)
        state = command(session, "wind", from_deg=360, tws=4)
        self.assertEqual(state["wind"], {"from_deg": 0.0, "tws": 4.0})
        state = command(session, "waypoint", x=0, y=300)
        self.assertEqual(state["waypoints"], [[0.0, 300.0]])
        state = run_until_arrived(session, 900)
        boat = state["boats"][0]
        self.assertIsNotNone(boat["arrived_s"])
        self.assertTrue(0.0 <= boat["trim"] <= 1.0)
        self.assertTrue(0.0 <= boat["motor_throttle"] <= 1.0)
        self.assertAlmostEqual(boat["power_kw"], M.MOTOR_MAX_POWER_KW * boat["motor_throttle"]**1.5, places=2)
        self.assertGreater(boat["energy_wh"], 0.0)
        self.assertGreater(boat["energy_per_km_wh"], 0.0)
        self.assertAlmostEqual(
            boat["energy_savings_pct"], 100.0 * (1.0 - boat["energy_per_km_wh"] / M.PURE_MOTOR_WH_PER_KM), places=1,
        )
        state = command(session, "reset")
        self.assertEqual(state["waypoints"], [[0.0, 300.0]])
        self.assertEqual(state["wind"]["tws"], 4.0)
        self.assertEqual(state["boats"][0]["energy_wh"], 0.0)
        self.assertIsNone(state["boats"][0]["energy_savings_pct"])

    def test_colregs_avoids_a_head_on_contact_and_arrives(self):
        state = new("colregs")
        self.assertEqual(state["scenario"], "head_on")
        self.assertEqual(state["colregs"][0]["rule_id"], "R14")
        state = run_until_arrived(state["session"], 600)
        self.assertFalse(state["boats"][0]["collided"])
        self.assertIsNotNone(state["boats"][0]["arrived_s"])

    def test_colregs_contacts_can_be_added_and_cleared(self):
        session = new("colregs")["session"]
        state = command(session, "contact", x=0, y=200, cog_deg=180, sog=3, vessel_class="freighter")
        self.assertEqual(len(state["contacts"]), 2)
        self.assertEqual(command(session, "clear_contacts")["contacts"], [])
        self.assertEqual(len(command(session, "reset")["contacts"]), 1)

    def test_colregs_cpa_includes_water_current(self):
        session = new("colregs")["session"]
        still = step(session, 1)["colregs"][0]["r_cpa_m"]
        drifting = command(session, "current", speed=0.5, toward_deg=90)["colregs"][0]["r_cpa_m"]
        self.assertGreater(abs(drifting - still), 10.0)

    def test_wind_shift_across_the_boat_is_not_a_manoeuvre(self):
        session = new("sailing")["session"]
        command(session, "wind", from_deg=180)
        boat = step(session, 1)["boats"][0]
        self.assertEqual((boat["tacks"], boat["gybes"]), (0, 0))

    def test_policy_observes_contacts_at_the_same_tick_as_own_ship(self):
        session = new("colregs")["session"]
        contact = PG._sessions[session].contacts[0]
        start_y = contact.y_m
        seen = []
        predict = PG.safe_model_predict

        def record(*args, **kwargs):
            seen.append(contact.y_m)
            return predict(*args, **kwargs)

        with mock.patch.object(PG, "safe_model_predict", record):
            step(session, 2)
        self.assertAlmostEqual(seen[0], start_y)
        self.assertAlmostEqual(seen[1], start_y - 5.0 * P.DT_S)

    def test_current_and_waypoint_queue(self):
        session = new("nominal")["session"]
        state = command(session, "current", speed=0.5, toward_deg=90)
        self.assertAlmostEqual(state["current"]["direction_deg"], 90.0)
        state = command(session, "waypoint", x=5000, y=0, append=True)
        self.assertEqual(state["waypoints"][-1][0], PG.WORLD["max_x"])
        state = command(session, "clear_waypoints")
        self.assertEqual(step(session)["time_s"], 0)

    def test_strong_current_pushes_powered_boats_downstream(self):
        for planner in ("nominal", "vessels", "colregs"):
            with self.subTest(planner=planner):
                still, drifting = (new(planner)["session"] for _ in range(2))
                for session in (still, drifting):
                    command(session, "waypoint", x=0, y=600)
                start = command(drifting, "current", speed=PG.MAX_CURRENT_MPS, toward_deg=180)
                self.assertEqual(start["current"]["vy_mps"], -PG.MAX_CURRENT_MPS)
                for before, after in zip(step(still, 5)["boats"], step(drifting, 5)["boats"]):
                    self.assertLess(after["y"], before["y"] - 20.0, before["name"])

    def test_sessions_are_independent(self):
        first, second = new("nominal")["session"], new("nominal")["session"]
        step(first, 5)
        self.assertEqual(step(first, 1)["time_s"], 6)
        self.assertEqual(step(second, 1)["time_s"], 1)

    def test_rejects_bad_requests(self):
        session = new("nominal")["session"]
        for call, status in (
            (lambda: new("submarine"), 400),
            (lambda: step("missing"), 409),
            (lambda: command(session, "wind"), 400),
            (lambda: command(session, "waypoint", x=math.nan, y=0), 400),
        ):
            with self.assertRaises(PG.PlaygroundError) as caught:
                call()
            self.assertEqual(caught.exception.status, status)


class TestPlaygroundHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        port = free_port()
        cls.base = f"http://127.0.0.1:{port}"
        cls.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, path: str, body: dict) -> tuple:
        request = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_page_and_session_round_trip(self):
        for path in ("/playground.html", "/playground.js", "/playground.css"):
            with urllib.request.urlopen(self.base + path, timeout=30) as response:
                self.assertEqual(response.status, 200)
        planners = get_json(self.base, "/api/play/planners")["planners"]
        self.assertEqual(len(planners), 5)
        hybrid, = [p for p in planners if p["id"] == "motorsailing"]
        self.assertTrue(hybrid["available"])
        self.assertEqual(hybrid["checkpoint"], "models/motorsailing/model.zip")
        self.assertEqual(dict(hybrid["info"]["results"])["Wh/km saved vs pure motor"], "97.38%")
        status, state = self.post("/api/play/new", {"planner": "sailing"})
        self.assertEqual(status, 200)
        status, state = self.post("/api/play/step", {"session": state["session"], "steps": 3})
        self.assertEqual((status, state["time_s"]), (200, 3))
        status, error = self.post("/api/play/step", {"session": "gone"})
        self.assertEqual((status, error["ok"]), (409, False))

    def test_current_command_bounds_and_validation(self):
        status, state = self.post("/api/play/new", {"planner": "nominal"})
        self.assertEqual(status, 200)
        body = {"session": state["session"], "action": "current"}
        path = "/api/play/command"
        for fields, expected in (({"speed": 20}, 10.0), ({}, 0.0), ({"speed": -1}, 0.0)):
            with self.subTest(fields=fields):
                status, state = self.post(path, {**body, **fields})
                self.assertEqual(status, 200)
                self.assertEqual(state["current"]["speed_mps"], expected)
        status, error = self.post(path, {**body, "speed": "inf"})
        self.assertEqual((status, error["ok"]), (400, False))


if __name__ == "__main__":
    unittest.main()
