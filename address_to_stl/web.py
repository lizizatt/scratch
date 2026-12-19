"""Single-process web service. Run with the gunicorn command in README.md."""
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from address_to_stl import footprint_polygon, generate_model, get, write_stl

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STL_DATA_DIR", ROOT / ".data"))
DATA.mkdir(parents=True, exist_ok=True)
app = Flask(__name__, static_folder=str(ROOT / "dist"), static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 4096
pool = ThreadPoolExecutor(max_workers=1)
jobs = {}
lock = threading.Lock()
search_lock = threading.Lock()
search_cache = {}
last_search = 0.0


def restore_results():
    """Include previous-process results in the same bounded retention policy."""
    saved = sorted(DATA.glob("*.json"), key=lambda path: path.stat().st_mtime)
    for path in saved:
        if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
            continue
        try:
            result = json.loads(path.read_text())
            if result.get("status") == "ready" and path.with_suffix(".stl").is_file():
                jobs[path.stem] = dict(result, id=path.stem)
        except (ValueError, OSError):
            logging.warning("Ignoring incomplete result %s", path.name)
    while len(jobs) > 24:
        job_id = next(iter(jobs))
        jobs.pop(job_id)
        (DATA / f"{job_id}.json").unlink(missing_ok=True)
        (DATA / f"{job_id}.stl").unlink(missing_ok=True)
    # A graceful reload may overlap the old worker finishing a model. Only
    # remove old orphans, and recheck the sidecar instead of trusting our scan.
    for path in DATA.glob("*.stl"):
        if (re.fullmatch(r"[a-f0-9]{32}", path.stem)
                and not path.with_suffix(".json").exists()
                and path.stat().st_mtime < time.time() - 86400):
            path.unlink(missing_ok=True)


restore_results()


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/search")
def search():
    global last_search
    query = request.args.get("q", "").strip()
    if not 3 <= len(query) <= 200:
        return jsonify(error="Enter a place or address (3–200 characters)."), 400
    with search_lock:
        if query not in search_cache:
            time.sleep(max(0, 1.1 - (time.monotonic() - last_search)))
            last_search = time.monotonic()
            results = get("https://nominatim.openstreetmap.org/search", params={
                "q": query, "format": "json", "limit": 5, "countrycodes": "us"
            }).json()
            if len(search_cache) >= 128:
                search_cache.pop(next(iter(search_cache)))
            search_cache[query] = [{"name": r["display_name"], "lat": float(r["lat"]),
                                    "lon": float(r["lon"])} for r in results]
        return jsonify(results=search_cache[query])


def number(data, name, low, high, default=None):
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}.")
    return value


def run_job(job_id, options):
    def progress(message):
        with lock:
            jobs[job_id].update(status="working", message=message)
    try:
        tris, metadata = generate_model(**options, progress=progress, max_nodes=256)
        write_stl(DATA / f"{job_id}.stl", tris)
        result = dict(status="ready", message="Your model is ready.", **metadata)
        (DATA / f"{job_id}.json").write_text(json.dumps(result))
        with lock:
            jobs[job_id].update(result)
    except (Exception, SystemExit) as error:
        logging.exception("Lidar generation failed")
        if isinstance(error, requests.RequestException):
            message = "The public lidar service is unavailable. Please try again shortly."
        elif isinstance(error, (ValueError, SystemExit)):
            message = str(error)
        else:
            message = "Could not build this area. Try a smaller area or another location."
        with lock:
            jobs[job_id].update(status="error", message=message)


@app.post("/api/models")
def create_model():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Send model settings as a JSON object."), 400
    try:
        options = dict(lat=number(data, "lat", 24, 50), lon=number(data, "lon", -125, -66),
                       radius=number(data, "radius", 25, 400, 150),
                       res=number(data, "res", 1, 10, 2),
                       size=number(data, "size", 50, 250, 120),
                       vscale=number(data, "vscale", 0.5, 5, 1.5))
        if not isinstance(data.get("vegetation", False), bool):
            raise ValueError("vegetation must be true or false.")
        options["keep_veg"] = data.get("vegetation", False)
        if "footprint" in data:
            options["footprint"] = data["footprint"]
            if options["footprint"] is None:
                raise ValueError("Choose exactly four footprint corners.")
        polygon = footprint_polygon(options["lat"], options["lon"], options["radius"], options.get("footprint"))
        x0, y0, x1, y1 = polygon.bounds
        extent = max(x1 - x0, y1 - y0)
        if extent > 801 or max(abs(value) for value in polygon.bounds) > 801:
            raise ValueError("Keep the footprint within 800 m across and near the center pin.")
        # Map corners use a local meter approximation; allow sub-meter projection
        # differences at the 800 m limit while retaining a hard 400-cell grid.
        if extent > 400 * options["res"] + (1 if options.get("footprint") is not None else 0):
            raise ValueError("Choose a coarser detail level for this area (maximum 400 cells per side).")
    except ValueError as error:
        return jsonify(error=str(error)), 400
    with lock:
        if sum(j["status"] in ("queued", "working") for j in jobs.values()) >= 2:
            return jsonify(error="Two models are already queued. Please try again in a minute."), 429
        # Bound both memory and disk use; retain at most 24 recent results.
        while len(jobs) >= 24:
            oldest = next((key for key, val in jobs.items() if val["status"] not in ("queued", "working")), None)
            if oldest is None:
                break
            jobs.pop(oldest)
            for suffix in ("stl", "json"):
                (DATA / f"{oldest}.{suffix}").unlink(missing_ok=True)
        job_id = uuid.uuid4().hex
        jobs[job_id] = dict(id=job_id, status="queued", message="Waiting to read lidar…")
    pool.submit(run_job, job_id, options)
    return jsonify(id=job_id), 202


def model_status(job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return None
    with lock:
        if job_id in jobs:
            return dict(jobs[job_id])
    path = DATA / f"{job_id}.json"
    if path.is_file():
        return dict(id=job_id, **json.loads(path.read_text()))
    return None


@app.get("/api/models/<job_id>")
def status(job_id):
    result = model_status(job_id)
    if not result:
        return jsonify(error="This model expired. Generate it again."), 404
    return jsonify(result)


@app.get("/api/models/<job_id>/model.stl")
def download(job_id):
    result = model_status(job_id)
    if not result:
        return jsonify(error="This model expired. Generate it again."), 404
    if result["status"] != "ready":
        return jsonify(error="The model is not ready yet."), 409
    return send_file(DATA / f"{job_id}.stl", mimetype="model/stl", as_attachment=True,
                     download_name=f"terrain-{result['lat']:.4f}-{result['lon']:.4f}.stl")


@app.errorhandler(Exception)
def handle_error(error):
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    logging.exception("API request failed")
    return jsonify(error="The map search service is unavailable. Try clicking the map instead."), 502
