import { estimateTempo, MAX_BPM, MIN_BPM } from "./analysis.mjs";
import { Band } from "./audio.mjs";

const ui = Object.fromEntries(
  ["mic", "demo", "status", "tempo", "chord", "beats", "mode", "bpm", "tap", "sensitivity", "level", "volume"]
    .map((id) => [id, document.getElementById(id)]),
);

let session;
let taps = [];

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
  active?.band?.stop();
  active?.stream?.getTracks().forEach((track) => track.stop());
  if (active && active.context.state !== "closed") {
    void active.context.close();
  }
  render();
  setButtons();
  setStatus(message);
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
    active = { input, context };
    session = active;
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
      stream.getAudioTracks()[0]?.addEventListener("ended", () => {
        if (active === session) stop("Microphone disconnected. Try starting it again.");
      });
    }
    active.band = new Band(context, Number(ui.volume.value) / 100, render);
    active.band.setTempo(ui.mode.value, readBpm());
    active.band.start(active.stream, Number(ui.sensitivity.value));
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

function updateTempo(tapTime) {
  ui.bpm.value = readBpm();
  session?.band?.setTempo(ui.mode.value, Number(ui.bpm.value), tapTime);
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
  taps = taps.slice(-4);
  const bpm = estimateTempo(taps, readBpm(), false);
  if (bpm !== null) {
    ui.mode.value = "manual";
    ui.bpm.value = bpm;
    updateTempo(session?.context.currentTime);
  } else {
    ui.tap.setAttribute("title", "Tap at least four steady beats");
  }
});
ui.sensitivity.addEventListener("input", () => {
  if (session?.band) session.band.sensitivity = Number(ui.sensitivity.value);
});
ui.volume.addEventListener("input", () => session?.band?.setVolume(Number(ui.volume.value) / 100));
window.addEventListener("pagehide", () => stop());
