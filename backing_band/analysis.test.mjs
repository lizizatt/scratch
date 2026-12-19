import assert from "node:assert/strict";
import test from "node:test";
import { beatCorrection, estimateTempo, matchChord, OnsetDetector, spectrumToChroma } from "./analysis.mjs";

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
