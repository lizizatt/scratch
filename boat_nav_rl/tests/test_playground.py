"""Playground API: live sessions for the planners in models/.

Powered planners have no committed checkpoint, so their plumbing is tested with untrained weights.
"""

from __future__ import annotations

import json
import math
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from stable_baselines3 import PPO

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import playground as PG
import prepare as P
from env import BoatNavEnv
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


class TestPlaygroundPlanners(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        models = Path(tmp.name)
        shutil.copytree(PG.MODELS_DIR / "sailing", models / "sailing")
        untrained = PPO("MlpPolicy", BoatNavEnv(mode="navigate"), n_steps=64, device="cpu", seed=0)
        for planner in ("nominal", "vessels", "colregs"):
            (models / planner).mkdir()
            untrained.save(str(models / planner / "model.zip"))
        patcher = mock.patch.object(PG, "MODELS_DIR", models)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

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

    def test_colregs_encounter_reports_rules(self):
        state = new("colregs")
        self.assertEqual(state["scenario"], "head_on")
        self.assertEqual(state["colregs"][0]["rule_id"], "R14")
        state = step(state["session"], 5)
        self.assertEqual(state["colregs"][0]["contact_index"], 0)
        self.assertLess(state["colregs"][0]["range_m"], 1200)

    def test_colregs_contacts_can_be_added_and_cleared(self):
        session = new("colregs")["session"]
        state = command(session, "contact", x=0, y=200, cog_deg=180, sog=3, vessel_class="freighter")
        self.assertEqual(len(state["contacts"]), 2)
        self.assertEqual(command(session, "clear_contacts")["contacts"], [])
        self.assertEqual(len(command(session, "reset")["contacts"]), 1)

    def test_current_and_waypoint_queue(self):
        session = new("nominal")["session"]
        state = command(session, "current", speed=0.5, toward_deg=90)
        self.assertAlmostEqual(state["current"]["direction_deg"], 90.0)
        state = command(session, "waypoint", x=5000, y=0, append=True)
        self.assertEqual(state["waypoints"][-1][0], PG.WORLD["max_x"])
        state = command(session, "clear_waypoints")
        self.assertEqual(step(session)["time_s"], 0)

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
        self.assertEqual(len(get_json(self.base, "/api/play/planners")["planners"]), 4)
        status, state = self.post("/api/play/new", {"planner": "sailing"})
        self.assertEqual(status, 200)
        status, state = self.post("/api/play/step", {"session": state["session"], "steps": 3})
        self.assertEqual((status, state["time_s"]), (200, 3))
        status, error = self.post("/api/play/step", {"session": "gone"})
        self.assertEqual((status, error["ok"]), (409, False))


if __name__ == "__main__":
    unittest.main()
