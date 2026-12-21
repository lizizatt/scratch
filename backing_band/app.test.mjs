import assert from "node:assert/strict";
import { test } from "node:test";
import { Band } from "./audio.mjs";

test("transport isolates canceled requests, reports mic failures, and pauses in the background", async (t) => {
  const elements = new Map();
  const document = Object.assign(new EventTarget(), {
    hidden: false,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, Object.assign(new EventTarget(), {
        value: "65",
        valueAsNumber: 100,
        dataset: {},
        children: [],
        getAttribute() {},
        setAttribute() {},
      }));
      return elements.get(id);
    },
  });
  const contexts = [];
  class Context extends EventTarget {
    state = "suspended";
    sampleRate = 48000;
    constructor() {
      super();
      contexts.push(this);
    }
    createGain() { return { gain: {}, connect() {} }; }
    createAnalyser() { return { frequencyBinCount: 4096 }; }
    createBuffer() { return { getChannelData: () => new Float32Array(24000) }; }
    async resume() { this.changeState("running"); }
    async suspend() { this.changeState("suspended"); }
    async close() { this.changeState("closed"); }
    changeState(state) {
      this.state = state;
      this.dispatchEvent(new Event("statechange"));
    }
  }
  const requests = [];
  const navigator = { mediaDevices: { getUserMedia: () => new Promise((resolve, reject) => requests.push({ resolve, reject })) } };
  for (const [name, value] of Object.entries({ document, window: new EventTarget(), navigator, AudioContext: Context })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, value });
    t.after(() => original ? Object.defineProperty(globalThis, name, original) : delete globalThis[name]);
  }
  const start = t.mock.method(Band.prototype, "start", () => {});
  t.mock.method(Band.prototype, "resume", function () { this.timer ??= 1; this.onUpdate(this); });
  t.mock.method(Band.prototype, "pause", function () { this.timer = undefined; });
  t.mock.method(Band.prototype, "stop", function () { this.pause(); });
  await import("./app.mjs");

  const click = (id) => elements.get(id).dispatchEvent(new Event("click"));
  const status = () => elements.get("status").textContent;
  const turn = () => new Promise((resolve) => setImmediate(resolve));
  const stream = (readyState = "live") => {
    const track = Object.assign(new EventTarget(), { readyState, stops: 0, stop() { this.stops++; } });
    return { track, getTracks: () => [track], getAudioTracks: () => [track] };
  };

  click("mic");
  await turn();
  assert.match(status(), /Waiting/);
  click("mic");
  click("demo");
  const late = stream();
  requests.shift().resolve(late);
  await turn();
  assert.equal(contexts[0].state, "closed");
  assert.equal(late.track.stops, 1);
  assert.match(status(), /Demo input/);
  assert.equal(start.mock.callCount(), 1);
  click("demo");

  click("mic");
  await turn();
  requests.shift().reject(new DOMException("Denied", "NotAllowedError"));
  await turn();
  assert.match(status(), /access wasn’t granted.*site settings/);
  assert.equal(elements.get("status").dataset.state, "error");
  assert.equal(contexts.at(-1).state, "closed");

  click("mic");
  await turn();
  requests.shift().resolve(stream("ended"));
  await turn();
  assert.match(status(), /disconnected/);
  assert.equal(start.mock.callCount(), 1);

  click("mic");
  await turn();
  const live = stream();
  requests.shift().resolve(live);
  await turn();
  assert.match(status(), /Mic live/);
  const context = contexts.at(-1);
  await context.suspend();
  assert.match(status(), /Audio paused/);
  await context.resume();
  assert.match(status(), /Mic live/);
  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await turn();
  assert.match(status(), /tab is hidden/);
  assert.equal(context.state, "suspended");
  assert.equal(live.track.stops, 0);
  document.hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  await turn();
  assert.match(status(), /Mic live/);
  assert.equal(context.state, "running");
  live.track.dispatchEvent(new Event("ended"));
  assert.match(status(), /disconnected/);
  assert.equal(context.state, "closed");
  assert.equal(live.track.stops, 1);
});
