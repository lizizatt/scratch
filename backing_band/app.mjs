import { estimateTempo, MAX_BPM, MIN_BPM } from "./analysis.mjs";
import { Band } from "./audio.mjs";

const ui = Object.fromEntries(
  ["mic", "demo", "status", "tempo", "chord", "beats", "mode", "bpm", "tap", "sensitivity", "level", "volume"]
    .map((id) => [id, document.getElementById(id)]),
);

let session;
let taps = [];
const micDisconnected = "Microphone disconnected. Try starting it again.";

function render(band) {
  const bpm = Math.round(band?.bpm ?? readBpm());
  const chord = band?.chord?.name ?? "—";
  const beat = band?.shownBeat ?? null;
  if (ui.tempo.value !== String(bpm)) ui.tempo.value = bpm;
  if (ui.chord.value !== chord) ui.chord.value = chord;
  ui.level.value = Math.min(1, (band?.level ?? 0) * 6);
  const beatLabel = beat === null ? "Not playing" : `Beat ${beat + 1} of 4`;
  if (ui.beats.getAttribute("aria-label") !== beatLabel) {
    ui.beats.setAttribute("aria-label", beatLabel);
    Array.from(ui.beats.children).forEach((element, i) => element.classList.toggle("active", i === beat));
  }
  if (band) {
    if (!band.running) {
      setStatus(document.hidden ? "Paused while this tab is hidden" : "Audio paused. If it does not resume, stop and start again.");
      return;
    }
    const source = session.input === "demo" ? "Demo input" : "Mic live";
    const tempo = band.mode === "manual" ? "Manual tempo" : band.locked ? "Following tempo" : "Finding tempo";
    setStatus(`${source} · ${tempo}`);
  }
}

function setStatus(text) {
  if (ui.status.textContent !== text) ui.status.textContent = text;
}

function setButtons() {
  ui.mic.textContent = session?.input === "mic" ? "Stop" : "Start microphone";
  ui.demo.textContent = session?.input === "demo" ? "Stop demo" : "Try without a mic";
  ui.mic.disabled = session?.input === "demo";
  ui.demo.disabled = session?.input === "mic";
}

function stop(message = "Ready to play") {
  const active = session;
  session = undefined;
  active?.listeners.abort();
  active?.band?.stop();
  active?.stream?.getTracks().forEach((track) => track.stop());
  if (active && active.context.state !== "closed") {
    void active.context.close().catch(() => {});
  }
  render();
  setButtons();
  setStatus(message);
}

function syncPlayback(active) {
  if (active !== session) return;
  if (active.context.state === "closed") {
    stop("Audio closed. Try starting again.");
  } else if (active.band) {
    if (!document.hidden && !active.visibilityChange && active.context.state === "running") {
      active.band.resume();
    } else {
      active.band.pause();
      render(active.band);
    }
  }
}

async function updateVisibility() {
  const active = session;
  if (!active?.band) return;
  const hidden = document.hidden;
  const change = active.visibilityChange = {};
  syncPlayback(active);
  if (active !== session) return;
  try {
    if (hidden) await active.context.suspend();
    else await active.context.resume();
  } catch {
    if (active === session && active.visibilityChange === change) stop("Could not restore audio. Try starting again.");
    return;
  }
  if (active.visibilityChange !== change) return;
  active.visibilityChange = undefined;
  syncPlayback(active);
}

async function toggle(input) {
  if (session) {
    stop();
    return;
  }
  if (input === "mic" && !navigator.mediaDevices?.getUserMedia) {
    setStatus("Microphone requires HTTPS or localhost. Try the demo instead.");
    return;
  }
  let active;
  try {
    const context = new AudioContext();
    const listeners = new AbortController();
    active = { input, context, listeners };
    session = active;
    context.addEventListener("statechange", () => syncPlayback(active), { signal: listeners.signal });
    setButtons();
    setStatus(input === "mic" ? "Waiting for microphone…" : "Starting demo…");
    await context.resume();
    if (active !== session) return;
    if (input === "mic") {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, autoGainControl: false, noiseSuppression: false, channelCount: 1 },
      });
      if (active !== session) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      active.stream = stream;
      const tracks = stream.getAudioTracks();
      if (!tracks.length || tracks.every((track) => track.readyState === "ended")) {
        stop(micDisconnected);
        return;
      }
      for (const track of tracks) {
        track.addEventListener("ended", () => {
          if (active === session) stop(micDisconnected);
        }, { signal: listeners.signal });
      }
    }
    active.band = new Band(context, Number(ui.volume.value) / 100, render);
    active.band.setTempo(ui.mode.value, readBpm());
    active.band.start(active.stream, Number(ui.sensitivity.value));
    if (document.hidden) void updateVisibility();
    else syncPlayback(active);
  } catch (error) {
    if (active !== session) return;
    const message = error.name === "NotAllowedError"
      ? "Microphone permission denied. Allow access or try the demo."
      : input === "mic" ? "Could not start audio. Check your microphone or try the demo." : "Could not start demo audio.";
    stop(message);
  }
}

function readBpm() {
  const bpm = ui.bpm.valueAsNumber;
  return Number.isFinite(bpm) ? Math.min(MAX_BPM, Math.max(MIN_BPM, Math.round(bpm))) : 100;
}

function updateTempo() {
  ui.bpm.value = readBpm();
  session?.band?.setTempo(ui.mode.value, Number(ui.bpm.value));
  render(session?.band);
}

ui.mic.addEventListener("click", () => void toggle("mic"));
ui.demo.addEventListener("click", () => void toggle("demo"));
ui.mode.addEventListener("change", () => {
  taps = [];
  updateTempo();
});
ui.bpm.addEventListener("change", () => {
  taps = [];
  updateTempo();
});
ui.tap.addEventListener("click", () => {
  const time = performance.now() / 1000;
  if (time - (taps.at(-1) ?? -Infinity) > 1.35) taps = [];
  taps.push(time);
  taps = taps.slice(-7);
  const bpm = estimateTempo(taps, readBpm(), false);
  if (bpm !== null) {
    ui.mode.value = "manual";
    ui.bpm.value = bpm;
    updateTempo();
  } else {
    ui.tap.setAttribute("title", "Tap at least four steady beats");
  }
});
ui.sensitivity.addEventListener("input", () => {
  if (session?.band) session.band.sensitivity = Number(ui.sensitivity.value);
});
ui.volume.addEventListener("input", () => session?.band?.setVolume(Number(ui.volume.value) / 100));
document.addEventListener("visibilitychange", () => void updateVisibility());
window.addEventListener("pagehide", () => stop());
