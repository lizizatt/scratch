import assert from "node:assert/strict";
import test from "node:test";
import { beatCorrection, estimateTempo, matchChord, OnsetDetector, spectrumToChroma } from "./analysis.mjs";
import { Band } from "./audio.mjs";

test("folds spectral peaks to pitch classes and recognizes major and minor triads", () => {
  const binHz = 48000 / 8192;
  for (const [notes, expected] of [[[60, 64, 67], "C"], [[57, 60, 64], "Am"], [[65, 68, 72], "Fm"]]) {
    const spectrum = new Float32Array(4096).fill(-100);
    for (const note of notes) {
      const bin = Math.round((440 * 2 ** ((note - 69) / 12)) / binHz);
      spectrum.set([-34, -20, -34], bin - 1);
    }
    assert.equal(matchChord(spectrumToChroma(spectrum, binHz))?.name, expected);
  }
});

test("rejects silence, single notes, and flat chroma", () => {
  assert.equal(matchChord(new Float32Array(12)), null);
  assert.equal(matchChord([0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0]), null);
  assert.equal(matchChord(new Float32Array(12).fill(1)), null);
});

test("detects attacks, not sustained levels or repeated transients within one attack", () => {
  const detector = new OnsetDetector();
  const samples = [0.001, 0.08, 0.075, 0.02, 0.08, 0.001, 0.08];
  const times = [0, 0.06, 0.12, 0.17, 0.21, 0.26, 0.36];
  assert.deepEqual(samples.map((level, i) => detector.update(level, times[i], 0.008)),
    [false, true, false, false, false, false, true]);
});

test("estimates steady tempo, tolerates a missed attack, and rejects irregular input", () => {
  assert.equal(estimateTempo([0, 0.5, 1.01, 1.49], 100, false), 120);
  assert.equal(estimateTempo([0, 0.56, 1.12, 2.23, 2.78, 3.34], 100), 107);
  assert.equal(estimateTempo([0, 0.2, 0.57, 1.31, 2.4], 100), null);
  assert.equal(estimateTempo([0, 0.5], 100), null);
  assert.equal(estimateTempo([0, 0.295, 0.59, 0.9], 200), 200);
});

test("nudges the beat grid toward an onset without jumping by a full beat", () => {
  assert.ok(beatCorrection(1.1, 1.5, 0.5) > 0);
  assert.ok(beatCorrection(0.9, 1.5, 0.5) < 0);
  assert.equal(beatCorrection(1.24, 1.5, 0.5), 0.04);
});

test("a locked band converges on a one-BPM change and keeps the tempo through a rest", () => {
  let level = 0;
  const band = {
    bpm: 74,
    locked: true,
    mode: "auto",
    onsets: [],
    detector: new OnsetDetector(),
    energy: { getFloatTimeDomainData: (samples) => samples.fill(level) },
    samples: new Float32Array(512),
    nextAnalysis: Infinity,
    nextBeat: 0.8,
    sensitivity: 65,
  };
  for (let beat = 0; beat < 14; beat++) {
    const time = beat * 0.8;
    level = 0.1;
    Band.prototype.listen.call(band, time);
    level = 0;
    Band.prototype.listen.call(band, time + 0.1);
  }
  assert.ok(Math.abs(band.bpm - 75) < 0.02, `Expected tempo near 75 BPM, got ${band.bpm}`);
  const bpm = band.bpm;
  Band.prototype.listen.call(band, 14);
  assert.equal(band.locked, false);
  assert.equal(band.bpm, bpm);
});

function recordGroove(chords, bpm) {
  const events = [];
  const band = Object.create(Band.prototype);
  for (const voice of ["kick", "snare", "percussion", "bass"]) {
    band[voice] = (...args) => events.push([voice, ...args]);
  }
  band.lastBassChord = null;
  const period = 60 / bpm;
  chords.forEach((chord, beat) => {
    band.chord = chord;
    band.playBeat(beat * period, beat, period);
  });
  return { events, period };
}

test("keeps quarter-note drums steady with a swung, accented two-bar drum pattern", () => {
  for (const bpm of [55, 112, 200]) {
    const { events, period } = recordGroove(Array(8).fill(null), bpm);
    const offbeat = period * 0.5 + Math.min(period * 0.09, 0.05);
    const kicks = events.filter(([voice]) => voice === "kick");
    const milliseconds = (time) => Math.round(time * 1000);
    assert.deepEqual(kicks.map(([, time]) => milliseconds(time)),
      [0, 2 * period, 2 * period + offbeat, 4 * period, 6 * period, 7 * period + offbeat].map(milliseconds));
    assert.ok(kicks[0][2] > kicks[1][2] && kicks[1][2] > kicks[2][2]);
    const hats = events.filter(([voice]) => voice === "percussion");
    assert.equal(hats.length, 16);
    assert.equal(hats[1][1], offbeat);
    assert.ok(hats[0][4] > hats[2][4]);
    const snares = events.filter(([voice]) => voice === "snare");
    assert.equal(snares.length, 5);
    assert.equal(milliseconds(snares[3][1]), milliseconds(6 * period + offbeat));
    assert.ok(snares[3][2] < snares[4][2]);
    assert.ok(!events.some(([voice]) => voice === "bass"));
  }
});

test("voices the pickup to the chord and varies bass accents, note lengths, and space", () => {
  for (const [chord, root, third] of [
    [{ root: 0, notes: [0, 4, 7] }, 36, 4],
    [{ root: 9, notes: [9, 0, 4] }, 33, 3],
  ]) {
    const { events, period } = recordGroove(Array(8).fill(chord), 120);
    const notes = events.filter(([voice]) => voice === "bass");
    assert.deepEqual(notes.map(([, , note]) => note),
      [root, root, root + 7, root, root, root, root, root + 7, root + third]);
    assert.ok(notes[0][3] > notes[1][3]);
    assert.ok(notes[0][4] > notes[1][4]);
    assert.ok(notes[2][1] + notes[2][4] < notes[3][1]);
    const kicks = events.filter(([voice]) => voice === "kick");
    assert.equal(notes[3][1], kicks[2][1]);
    assert.equal(notes.at(-1)[1], kicks.at(-1)[1]);
    assert.ok(!notes.some(([, time]) => time === 7 * period));
  }
});

test("plays the new root on any beat, including a normally syncopated beat, and rests on chord loss", () => {
  const c = { root: 0, notes: [0, 4, 7] };
  const am = { root: 9, notes: [9, 0, 4] };
  const a = { root: 9, notes: [9, 1, 4] };
  const { events, period } = recordGroove([c, c, am, null, null, am, am, a], 148);
  const notes = events.filter(([voice]) => voice === "bass");
  assert.deepEqual(notes.map(([, time, note]) => [time, note]),
    [[0, 36], [period, 36], [2 * period, 33], [5 * period, 33], [6 * period, 40], [7 * period, 33]]);
});
