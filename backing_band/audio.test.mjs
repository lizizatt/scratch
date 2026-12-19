import assert from "node:assert/strict";
import { test } from "node:test";
import { Band } from "./audio.mjs";

function setup(t) {
  const nodes = [];
  const param = { setValueAtTime() {}, exponentialRampToValueAtTime() {} };
  function node() {
    const audioNode = {
      connections: [],
      gain: Object.create(param),
      frequency: Object.create(param),
      Q: {},
      frequencyBinCount: 4096,
      connect(destination) { this.connections.push(destination); return destination; },
      disconnect() { this.connections.length = 0; },
      start() {},
      stop(at) { this.endsAt = at ?? 0; },
    };
    nodes.push(audioNode);
    return audioNode;
  }
  const context = {
    currentTime: 0,
    state: "running",
    sampleRate: 48000,
    destination: {},
    createGain: node,
    createAnalyser: node,
    createOscillator: node,
    createBufferSource: node,
    createBiquadFilter: node,
    createBuffer: () => ({ getChannelData: () => new Float32Array(24000) }),
    createMediaStreamSource: node,
  };
  const timer = t.mock.method(globalThis, "setInterval", () => 1);
  const clear = t.mock.method(globalThis, "clearInterval", () => {});
  const band = new Band(context, 1, () => {});
  band.setTempo("auto", 100);
  band.energy.getFloatTimeDomainData = (samples) => samples.fill(0);
  band.pitch.getFloatFrequencyData = (spectrum) => spectrum.fill(-Infinity);
  return { band, context, nodes, timer, clear };
}

test("pause cancels scheduled audio and resume starts a fresh bar only once", (t) => {
  const { band, context, timer, clear } = setup(t);
  band.start(null, 65);
  band.resume();
  band.chord = { root: 0, notes: [0, 4, 7] };
  band.nextAnalysis = Infinity;
  context.currentTime = 0.05;
  band.tick();
  const sources = [...band.voices.keys()];
  assert.ok(sources.length > 0);
  assert.ok(sources.some((source) => source.frequency.value > 60 && source.frequency.value < 70));
  assert.equal(band.beats.length, 1);

  context.state = "suspended";
  const read = t.mock.method(band.energy, "getFloatTimeDomainData");
  band.tick();
  assert.equal(read.mock.callCount(), 0);
  band.pause();
  band.pause();
  assert.equal(clear.mock.callCount(), 1);
  assert.equal(band.voices.size, 0);
  assert.ok(sources.every((source) => source.endsAt === 0 && !source.connections.length));
  assert.equal(band.beats.length, 0);
  assert.equal(band.shownBeat, null);

  context.currentTime = 60;
  context.state = "running";
  band.resume();
  band.resume();
  assert.equal(timer.mock.callCount(), 2);
  assert.equal(band.nextBeat, 60.1);
  assert.equal(band.demoTime, 60.1);
  assert.equal(band.beatIndex, 0);
  band.stop();
  assert.equal(band.running, false);
});

test("silent and saturated mic input stay finite and voice queues stay bounded over an hour", (t) => {
  const { band, context, nodes } = setup(t);
  band.start({}, 100);
  band.resume();
  assert.equal(band.level, 0);
  assert.equal(band.chord, null);
  assert.ok(!band.source.connections.includes(band.output));
  band.energy.getFloatTimeDomainData = (samples) => {
    for (let i = 0; i < samples.length; i++) samples[i] = i % 2 ? 1 : -1;
  };
  band.pitch.getFloatFrequencyData = (spectrum) => spectrum.fill(-25);
  for (let step = 1; step <= 36000; step++) {
    context.currentTime = step / 10;
    for (const source of band.voices.keys()) {
      if (source.endsAt <= context.currentTime) source.onended();
    }
    band.tick();
    assert.ok(band.voices.size <= 8);
    assert.ok(band.beats.length <= 1);
    assert.ok(band.onsets.length <= 8);
  }
  assert.equal(band.level, 1);
  assert.equal(band.chord, null);
  assert.equal(band.locked, false);
  band.stop();
  assert.ok(nodes.every((node) => !node.connections.length));
});
