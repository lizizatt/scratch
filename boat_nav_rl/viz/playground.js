const $ = (id) => document.getElementById(id);
const { escapeHtml } = window.BoatNavUtil;
const canvas = $("chart");
const ctx = canvas.getContext("2d");

const COLORS = ["#3aa6ff", "#45d483", "#ffc857", "#c58cff", "#ff8fab"];
const HINTS = {
  nominal: "Click the chart to send the boat somewhere new. Shift-click adds another waypoint to the route.",
  vessels: "Click to send all five hulls to a point. Shift-click extends the route. Heavy hulls need far more room to turn.",
  sailing: "Click to set a mark, shift-click to add marks. Put one upwind (toward the arrow's tail) to see it tack.",
  motorsailing: "Click to set a mark, shift-click to add marks. Change the wind to see when the planner uses the motor.",
  colregs: "Drag on the chart to launch a contact: direction sets its course, length its speed. Click to move your waypoint. This planner was trained on northbound encounters and can collide when heading east or west.",
};

let planners = [];
let planner = null;
let state = null;
let trails = [];
let playing = false;
let looping = false;
let drag = null;
let queue = Promise.resolve();
let generation = 0;

// One request at a time, so a slow step can never overwrite a newer command.
function enqueue(task) {
  queue = queue.then(task).catch(fail);
  return queue;
}

async function post(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!data.ok) {
    const error = new Error(data.error);
    error.status = res.status;
    throw error;
  }
  return data;
}

function say(text, isError = false) {
  $("message").textContent = text;
  $("message").className = isError ? "error" : "";
}

function fail(error) {
  setPlaying(false);
  if (error.status === 409) {
    say("The server was restarted, so this session was reloaded.");
    openPlanner(planner);
  } else {
    say(error.message, true);
  }
}

function setPlaying(on) {
  playing = on;
  $("playBtn").textContent = on ? "Pause" : "Play";
  if (on) loop();
}

async function loop() {
  if (looping) return;
  looping = true;
  while (playing) {
    const speed = Number($("speed").value);
    const started = performance.now();
    await advance(Math.max(1, Math.round(speed / 4)));
    const wait = (Math.max(1, Math.round(speed / 4)) / speed) * 1000 - (performance.now() - started);
    await new Promise((resolve) => setTimeout(resolve, Math.max(15, wait)));
  }
  looping = false;
}

function advance(steps) {
  const gen = generation;
  return enqueue(async () => {
    if (gen !== generation || !state) return;
    const data = await post("/api/play/step", { session: state.session, steps });
    if (gen !== generation) return;
    state = data;
    data.trails.forEach((points, i) => {
      trails[i] = (trails[i] || []).concat(points).slice(-1500);
    });
    render();
    const done = state.boats.every((boat) => boat.arrived_s !== null);
    if (state.wind && done) {
      setPlaying(false);
      say("Final mark reached. Click a new mark or Restart.");
    } else if (!state.waypoints.length) {
      setPlaying(false);
      say("Click the chart to set a waypoint.");
    }
  });
}

function command(action, extra = {}, { clearTrails = false } = {}) {
  const gen = generation;
  return enqueue(async () => {
    if (gen !== generation || !state) return;
    const data = await post("/api/play/command", { session: state.session, action, ...extra });
    if (gen !== generation) return;
    state = data;
    if (clearTrails) trails = [];
    say("");
    syncControls();
    render();
  });
}

function openPlanner(id) {
  setPlaying(false);
  planner = id;
  generation += 1;
  const gen = generation;
  state = null;
  trails = [];
  const meta = planners.find((p) => p.id === id);
  location.hash = id;
  $("blurb").textContent = meta.blurb;
  $("hint").textContent = HINTS[id];
  document.querySelectorAll("#tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.id === id));
  document.querySelectorAll("[data-for]").forEach((el) => {
    el.hidden = !el.dataset.for.split(" ").includes(id);
  });
  renderMetrics(meta.info);
  $("telemetry").innerHTML = "";
  $("encounters").innerHTML = "";
  say("Loading planner…");
  return enqueue(async () => {
    const data = await post("/api/play/new", { planner: id });
    if (gen !== generation) return;
    state = data;
    say("Press Play, or click the chart to set a waypoint.");
    syncControls();
    render();
  });
}

function renderMetrics(info) {
  const rows = info.results || [];
  const steps = info.total_timesteps ? `Trained ${(info.total_timesteps / 1e6).toFixed(1)}M steps.` : "";
  $("metrics").innerHTML = rows.length
    ? `<table>${rows.map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td>${escapeHtml(v)}</td></tr>`).join("")}</table><p class="hint">${steps}</p>`
    : `<p class="hint">No evaluation recorded.</p>`;
}

function syncControls() {
  const set = (id, value) => {
    if (document.activeElement !== $(id)) $(id).value = value;
  };
  if (state.wind) {
    set("windDir", state.wind.from_deg);
    set("windSpeed", state.wind.tws);
  }
  if (state.sea_state) {
    for (const [name, on] of Object.entries(state.sea_state)) $(name).checked = on;
  }
  if (state.current) {
    set("currentSpeed", state.current.speed_mps);
    if (state.current.speed_mps > 0) set("currentDir", (state.current.direction_deg + 360) % 360);
  }
  document.querySelectorAll("#scenarios button").forEach((b) => b.classList.toggle("active", b.dataset.name === state.scenario));
  updateLabels();
}

function updateLabels() {
  $("speedLabel").textContent = `${$("speed").value}× real time`;
  $("windDirLabel").textContent = `${$("windDir").value}°`;
  $("windSpeedLabel").textContent = `${$("windSpeed").value} m/s`;
  $("currentLabel").textContent = `${Number($("currentSpeed").value).toFixed(2)} m/s`;
  $("currentDirLabel").textContent = `${$("currentDir").value}°`;
}

// --- chart -----------------------------------------------------------------

function view() {
  const world = state.world;
  const { width, height } = canvas.getBoundingClientRect();
  const scale = Math.min(width / (world.max_x - world.min_x), height / (world.max_y - world.min_y));
  return {
    width,
    height,
    scale,
    px: (x, y) => [width / 2 + x * scale, height / 2 - y * scale],
    world: (px, py) => [(px - width / 2) / scale, (height / 2 - py) / scale],
  };
}

function line(points, color, width = 2, dash = []) {
  if (points.length < 2) return;
  ctx.beginPath();
  points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.setLineDash(dash);
  ctx.stroke();
  ctx.setLineDash([]);
}

function circle(x, y, r, stroke, fill) {
  ctx.beginPath();
  ctx.arc(x, y, r, 0, 2 * Math.PI);
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  ctx.strokeStyle = stroke;
  ctx.lineWidth = 1.5;
  ctx.stroke();
}

function hull(x, y, headingDeg, size, color) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate((headingDeg * Math.PI) / 180);
  ctx.beginPath();
  ctx.moveTo(0, -size);
  ctx.quadraticCurveTo(size * 0.7, -size * 0.2, size * 0.5, size * 0.8);
  ctx.lineTo(-size * 0.5, size * 0.8);
  ctx.quadraticCurveTo(-size * 0.7, -size * 0.2, 0, -size);
  ctx.fillStyle = color;
  ctx.fill();
  ctx.restore();
}

function offset([x, y], bearingDeg, length) {
  const rad = (bearingDeg * Math.PI) / 180;
  return [x + length * Math.sin(rad), y - length * Math.cos(rad)];
}

function arrow(from, bearingDeg, length, color) {
  const tip = offset(from, bearingDeg, length);
  line([from, tip], color, 2);
  line([offset(tip, bearingDeg + 150, 8), tip, offset(tip, bearingDeg - 150, 8)], color, 2);
}

function text(value, x, y, color = "#8fa3bf", align = "left") {
  ctx.fillStyle = color;
  ctx.font = "12px system-ui, sans-serif";
  ctx.textAlign = align;
  ctx.fillText(value, x, y);
}

function render() {
  if (!state) return;
  const v = view();
  const ratio = window.devicePixelRatio || 1;
  canvas.width = v.width * ratio;
  canvas.height = v.height * ratio;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.fillStyle = "#08101d";
  ctx.fillRect(0, 0, v.width, v.height);

  const w = state.world;
  for (let x = w.min_x; x <= w.max_x; x += 200) line([v.px(x, w.min_y), v.px(x, w.max_y)], "#16223a", 1);
  for (let y = w.min_y + 100; y <= w.max_y; y += 200) line([v.px(w.min_x, y), v.px(w.max_x, y)], "#16223a", 1);
  const [barX, barY] = [v.width - 24 - 200 * v.scale, v.height - 16];
  line([[barX, barY], [barX + 200 * v.scale, barY]], "#8fa3bf", 2);
  text("200 m", barX + 100 * v.scale, barY - 6, "#8fa3bf", "center");
  text(`t = ${state.time_s} s`, 12, 20, "#e8eef8");

  if (state.wind) drawWind(v);
  if (state.current && state.current.speed_mps > 0) {
    arrow([20, 56], state.current.direction_deg, 30, "#4dd0e1");
    text("current", 56, 60, "#4dd0e1");
  }

  const [sx, sy] = v.px(...state.start);
  circle(sx, sy, 4, "#8fa3bf");
  line([[sx, sy], ...state.waypoints.map((p) => v.px(...p))], "#2f4a6d", 1, [5, 6]);
  state.waypoints.forEach((point, i) => {
    const [x, y] = v.px(...point);
    circle(x, y, 50 * v.scale, "#45d483", "rgba(69,212,131,0.10)");
    text(String(i + 1), x, y + 4, "#45d483", "center");
  });

  trails.forEach((trail, i) => line(trail.map((p) => v.px(...p)), COLORS[i], 2));

  state.contacts.forEach((c, i) => {
    const at = v.px(c.x, c.y);
    const live = (state.colregs || []).find((entry) => entry.contact_index === i);
    const danger = live && live.tcpa_s > 0 && live.tcpa_s < 120 && live.r_cpa_m < c.radius + 45;
    circle(at[0], at[1], (c.radius + 15) * v.scale, danger ? "#ff6b6b" : "#6b3b4a", danger ? "rgba(255,107,107,0.18)" : null);
    line([at, offset(at, c.cog_deg, c.sog * 20 * v.scale)], "#ff6b6b", 1, [3, 4]);
    hull(at[0], at[1], c.cog_deg, 7 + c.radius / 6, "#ff6b6b");
    text(`C${i + 1}`, at[0] + 10, at[1] - 8, "#ff9b9b");
  });

  state.boats.forEach((boat, i) => {
    const at = v.px(boat.x, boat.y);
    if (boat.cmd_heading_deg !== undefined) {
      line([at, offset(at, boat.cmd_heading_deg, 34)], COLORS[i], 1, [2, 3]);
    }
    if (state.planner === "colregs") circle(at[0], at[1], 15 * v.scale, boat.collided ? "#ff6b6b" : "#3aa6ff");
    hull(at[0], at[1], boat.heading_deg, 11, COLORS[i]);
  });

  if (drag && drag.moved) {
    line([drag.from, drag.to], "#ff6b6b", 2, [6, 4]);
    const { sog, cog } = dragVector(v);
    text(`${sog.toFixed(1)} m/s · ${Math.round(cog)}°`, drag.to[0] + 10, drag.to[1], "#ff9b9b");
  }
  renderPanels();
}

function drawWind(v) {
  const from = state.wind.from_deg;
  const center = [v.width - 60, 64];
  circle(center[0], center[1], 40, "#243049", "#0d1728");
  ctx.beginPath();
  ctx.moveTo(...center);
  ctx.arc(center[0], center[1], 40, ((from - 40 - 90) * Math.PI) / 180, ((from + 40 - 90) * Math.PI) / 180);
  ctx.fillStyle = "rgba(255,107,107,0.28)";
  ctx.fill();
  arrow(offset(center, from, 34), from + 180, 62, "#e8eef8");
  text(`wind ${state.wind.tws} m/s from ${from}°`, v.width - 10, 122, "#e8eef8", "right");
  const noGoLabel = state.planner === "motorsailing" ? "red = sail no-go zone" : "red = no-go zone";
  text(noGoLabel, v.width - 10, 138, "#ff9b9b", "right");
}

const NAMES = {
  cargo_ship: "Cargo ship",
  freighter: "Freighter",
  nominal_usv: "Nominal USV",
  patrol_craft: "Patrol craft",
  jetski: "Jetski",
  sailboat: "Sailboat",
  motorsailer: "Motorsailer",
};

function renderPanels() {
  $("telemetry").innerHTML = state.boats
    .map((b, i) => {
      const name = state.planner === "colregs" ? "Own ship" : NAMES[b.name];
      const lines = [`${b.speed.toFixed(1)} m/s · heading ${Math.round(b.heading_deg)}°`];
      if (b.arrived_s !== null) lines.push(`Reached final waypoint at ${b.arrived_s} s`);
      else if (b.range !== null) lines.push(`Waypoint ${b.leg + 1}: ${Math.round(b.range)} m to go`);
      if (b.twa_deg !== undefined) {
        const trimLabel = state.planner === "motorsailing" ? "sail trim" : "trim";
        lines.push(`True wind angle ${Math.round(b.twa_deg)}° · ${trimLabel} ${Math.round(b.trim * 100)}%`);
        lines.push(`${b.tacks} tacks · ${b.gybes} gybes`);
      }
      if (state.planner === "sailing") {
        lines.push(`Heel ${b.heel_deg.toFixed(1)}° · pitch ${b.pitch_deg.toFixed(1)}° · waves ${b.wave_height_m.toFixed(2)} m`);
      }
      if (b.min_contact_range != null) lines.push(`Closest approach so far ${Math.round(b.min_contact_range)} m`);
      if (b.collided) lines.push("COLLISION");
      const energy = state.planner === "motorsailing" ? renderMotorEnergy(b) : "";
      return `<div class="card${b.collided ? " bad" : ""}" style="border-left-color:${COLORS[i]}"><strong>${name}</strong>${lines.join("<br>")}${energy}</div>`;
    })
    .join("");

  const rules = { R14: "Rule 14 head-on", "R15/16": "Rule 15/16 give way", "R15/17": "Rule 15/17 stand on", "R13/16": "Rule 13/16 overtaking", "R13/17": "Rule 13/17 being overtaken", R_cpa: "Keep clear" };
  $("encounters").innerHTML = (state.colregs || []).length
    ? state.colregs
        .map((c) => {
          const cpa = c.tcpa_s > 0 ? `CPA ${Math.round(c.r_cpa_m)} m in ${Math.round(c.tcpa_s)} s` : "Past closest point";
          return `<div class="card${c.breakdown.collision ? " bad" : ""}" style="border-left-color:#ff6b6b"><strong>C${c.contact_index + 1} · ${rules[c.rule_id] || c.rule_id}</strong>Range ${Math.round(c.range_m)} m<br>${cpa}<br><span>Safety score ${Math.round(c.safety_S)}/100</span></div>`;
        })
        .join("")
    : `<p class="hint">No traffic.</p>`;
}

function renderMotorEnergy(boat) {
  const intensity = boat.energy_per_km_wh == null ? "—" : boat.energy_per_km_wh.toFixed(1);
  const savings = boat.energy_savings_pct == null ? "—" : `${boat.energy_savings_pct.toFixed(1)}%`;
  return `<div class="motor-energy">
    Motor throttle ${Math.round(boat.motor_throttle * 100)}% · ${boat.power_kw.toFixed(2)} kW<br>
    ${boat.energy_wh.toFixed(2)} Wh used · ${intensity} Wh/km<br>
    ${savings} saved vs pure motor<br>
    <span>Pure motor cruise: ${boat.pure_motor_wh_per_km.toFixed(1)} Wh/km</span>
  </div>`;
}

// --- input -----------------------------------------------------------------

function eventPoint(event) {
  const rect = canvas.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function dragVector(v) {
  const dx = drag.to[0] - drag.from[0];
  const dy = drag.from[1] - drag.to[1];
  return {
    sog: Math.min((30 * 1852) / 3600, Math.hypot(dx, dy) / v.scale / 50),
    cog: ((Math.atan2(dx, dy) * 180) / Math.PI + 360) % 360,
  };
}

canvas.addEventListener("pointerdown", (event) => {
  if (!state) return;
  canvas.setPointerCapture(event.pointerId);
  drag = { from: eventPoint(event), to: eventPoint(event), moved: false };
});

canvas.addEventListener("pointermove", (event) => {
  if (!drag) return;
  drag.to = eventPoint(event);
  drag.moved = drag.moved || Math.hypot(drag.to[0] - drag.from[0], drag.to[1] - drag.from[1]) > 8;
  if (drag.moved && planner === "colregs") render();
});

canvas.addEventListener("pointerup", (event) => {
  if (!drag || !state) return;
  const v = view();
  const [x, y] = v.world(...drag.from);
  if (drag.moved && planner === "colregs") {
    const { sog, cog } = dragVector(v);
    command("contact", { x, y, sog, cog_deg: cog, vessel_class: $("contactClass").value });
  } else {
    command("waypoint", { x, y, append: event.shiftKey });
  }
  drag = null;
});

canvas.addEventListener("pointercancel", () => {
  drag = null;
});

$("playBtn").addEventListener("click", () => {
  say("");
  setPlaying(!playing);
});
$("stepBtn").addEventListener("click", () => {
  setPlaying(false);
  advance(5);
});
$("resetBtn").addEventListener("click", () => command("reset", {}, { clearTrails: true }));
$("clearWaypointsBtn").addEventListener("click", () => command("clear_waypoints"));
$("clearContactsBtn").addEventListener("click", () => command("clear_contacts"));
$("scenarios").addEventListener("click", (event) => {
  const name = event.target.dataset.name;
  if (name) command("scenario", { name }, { clearTrails: true });
});
$("speed").addEventListener("input", updateLabels);
for (const id of ["windDir", "windSpeed"]) {
  $(id).addEventListener("input", () => {
    updateLabels();
    command("wind", { from_deg: Number($("windDir").value), tws: Number($("windSpeed").value) });
  });
}
for (const id of ["gusts", "waves", "turbulence"]) {
  $(id).addEventListener("change", () => command("sea_state", { [id]: $(id).checked }));
}
for (const id of ["currentSpeed", "currentDir"]) {
  $(id).addEventListener("input", () => {
    updateLabels();
    command("current", { speed: Number($("currentSpeed").value), toward_deg: Number($("currentDir").value) });
  });
}
window.addEventListener("resize", render);

async function main() {
  updateLabels();
  const data = await (await fetch("/api/play/planners")).json();
  planners = data.planners;
  for (const p of planners) {
    const button = document.createElement("button");
    button.type = "button";
    button.role = "tab";
    button.dataset.id = p.id;
    button.textContent = p.label;
    button.disabled = !p.available;
    button.title = p.available ? p.blurb : `No checkpoint at ${p.checkpoint}`;
    button.addEventListener("click", () => openPlanner(p.id));
    $("tabs").appendChild(button);
  }
  const missing = planners.filter((p) => !p.available);
  if (missing.length) {
    $("unavailable").textContent = `Greyed-out planners have no trained checkpoint yet. Add ${missing.map((p) => p.checkpoint).join(", ")} and reload.`;
  }
  const wanted = location.hash.slice(1);
  const first = planners.find((p) => p.available && p.id === wanted) || planners.find((p) => p.available);
  if (first) openPlanner(first.id);
  else say("No trained planners found. See README: Planner playground.", true);
}

main().catch(fail);
