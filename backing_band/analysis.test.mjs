import assert from "node:assert/strict";
import test from "node:test";
import {
  beatCorrection,
  ChordTracker,
  estimateTempo,
  extractChroma,
  matchChord,
  OnsetDetector,
  spectrumToChroma,
} from "./analysis.mjs";
import { Band } from "./audio.mjs";

const SR = 48000;
const FFT_SIZE = 8192;
const BIN_HZ = SR / FFT_SIZE;

function makeSpectrum(partials, floorDb = -100, rng = null) {
  const spectrum = new Float32Array(FFT_SIZE / 2).fill(floorDb);
  if (rng) {
    for (let i = 0; i < spectrum.length; i++) {
      // Exponential-like random dB fluctuations around the noise floor
      spectrum[i] = floorDb + (rng() * 8 - 3);
    }
  }
  for (const [freq, db] of partials) {
    const exactBin = freq / BIN_HZ;
    const bin = Math.round(exactBin);
    if (bin < 2 || bin >= spectrum.length - 2) continue;
    spectrum[bin] = Math.max(spectrum[bin], db);
    spectrum[bin - 1] = Math.max(spectrum[bin - 1], db - 10);
    spectrum[bin + 1] = Math.max(spectrum[bin + 1], db - 10);
    spectrum[bin - 2] = Math.max(spectrum[bin - 2], db - 26);
    spectrum[bin + 2] = Math.max(spectrum[bin + 2], db - 26);
  }
  return spectrum;
}

function instrumentPartials(midiNotes, harmonicAmps, floorDb = -100, noteAmps = null) {
  const partials = [];
  for (let idx = 0; idx < midiNotes.length; idx++) {
    const f0 = 440 * 2 ** ((midiNotes[idx] - 69) / 12);
    const noteGain = noteAmps?.[idx] ?? 1;
    for (let h = 0; h < harmonicAmps.length; h++) {
      const freq = f0 * (h + 1);
      if (freq > 1300) break;
      const db = -18 + 20 * Math.log10(harmonicAmps[h] * noteGain);
      if (db > floorDb) partials.push([freq, db]);
    }
  }
  return partials;
}

function makeRng(seed = 7) {
  let state = seed >>> 0;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 0xffffffff;
  };
}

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

test("recognizes guitar and piano seventh chords without confusing relative triads", () => {
  const guitarHarmonics = [1.0, 0.85, 0.65, 0.42, 0.28];
  const pianoHarmonics = [1.0, 0.65, 0.42, 0.26, 0.16];
  const cases = [
    [[48, 52, 55, 59, 64], guitarHarmonics, "Cmaj7"],
    [[45, 52, 55, 60, 64], guitarHarmonics, "Am7"],
    [[50, 57, 60, 65], guitarHarmonics, "Dm7"],
    [[43, 47, 50, 55, 59, 65], guitarHarmonics, "G7"],
    [[48, 52, 58, 60, 64], guitarHarmonics, "C7"], // omitted 5th guitar voicing
    [[41, 48, 52, 57, 60], pianoHarmonics, "Fmaj7"],
    [[50, 57, 60, 66, 69], pianoHarmonics, "D7"],
  ];
  for (const [notes, harmonics, expected] of cases) {
    const spectrum = makeSpectrum(instrumentPartials(notes, harmonics));
    const { chroma, bass } = extractChroma(spectrum, BIN_HZ);
    assert.equal(matchChord(chroma, bass)?.name, expected, `Expected ${expected} for MIDI [${notes}]`);
  }
});

test("keeps bright guitar triads and piano inversions accurate without false seventh chords", () => {
  const brightGuitar = [1.0, 1.0, 0.85, 0.65, 0.45];
  const piano = [1.0, 0.65, 0.42, 0.26];
  const cases = [
    [[43, 47, 50, 55, 59, 67], brightGuitar, "G"],
    [[48, 52, 55, 60, 64], brightGuitar, "C"],
    [[40, 47, 52, 56, 59, 64], brightGuitar, "E"],
    [[47, 55, 59, 62, 67], piano, "G"], // G/B 1st inversion
    [[52, 55, 60, 64], piano, "C"], // C/E 1st inversion
    [[52, 55, 60, 64], piano, "C", [1.5, 1, 1, 1]], // C/E with stronger low E
    [[40, 55, 60, 64], piano, "C", [1.4, 1, 1, 1]], // C/E with strong bass E2
    [[52, 55, 59, 60, 64], piano, "Cmaj7", [1.3, 1, 1, 1, 1]], // Cmaj7/E 1st inversion
    [[53, 57, 60, 62, 65], piano, "Dm7", [1.3, 1, 1, 1, 1]], // Dm7/F 1st inversion
    [[48, 53, 57, 60], piano, "F"], // F/C 2nd inversion
  ];
  for (const [notes, harmonics, expected, noteAmps] of cases) {
    const spectrum = makeSpectrum(instrumentPartials(notes, harmonics, -100, noteAmps));
    const { chroma, bass } = extractChroma(spectrum, BIN_HZ);
    assert.equal(matchChord(chroma, bass)?.name, expected, `Expected ${expected} for MIDI [${notes}]`);
  }
});

test("rejects room noise and 50/60/100/120 Hz mains hum during pauses while tracking quiet chords", () => {
  const tracker = new ChordTracker();
  const rng = makeRng(19);
  const hum60 = [[60, -24], [120, -28], [180, -34], [240, -40]];
  const buzz100 = Array.from({ length: 12 }, (_, i) => [100 * (i + 1), -24 - 20 * Math.log10(i + 1)]);
  const buzz50 = Array.from({ length: 12 }, (_, i) => [50 * (i + 1), -24 - 20 * Math.log10(i + 1)]);
  const threshold = 0.005;

  // 20 frames of pure room noise + mains hum/buzz above the RMS threshold must not hallucinate a chord.
  for (const humPartials of [hum60, buzz100, buzz50]) {
    tracker.reset();
    for (let i = 0; i < 20; i++) {
      const noisy = makeSpectrum(humPartials, -52, rng);
      const chord = tracker.update(noisy, BIN_HZ, 0.025, threshold, i * 0.036);
      assert.equal(chord, null, `Unexpected hallucinated chord ${chord?.name} during room noise`);
    }
  }

  // Quiet C major guitar chord over the same noise + hum should lock in cleanly.
  const quietC = instrumentPartials([48, 52, 55, 60, 64], [0.55, 0.45, 0.32, 0.2], -52);
  let detected = null;
  for (let i = 20; i < 28; i++) {
    const noisyChord = makeSpectrum([...hum60, ...quietC], -52, rng);
    detected = tracker.update(noisyChord, BIN_HZ, 0.04, threshold, i * 0.036);
  }
  assert.equal(detected?.name, "C");
});

test("ChordTracker snaps across fast chord transitions and clears cleanly after a pause", () => {
  const tracker = new ChordTracker();
  const guitar = [1.0, 0.8, 0.6, 0.35];
  const threshold = 0.008;
  const progression = [
    ["C", [48, 52, 55, 60, 64]],
    ["G", [43, 47, 50, 55, 59, 67]],
    ["Am", [45, 52, 57, 60, 64]],
    ["F", [41, 48, 53, 57, 60, 65]],
    ["G7", [43, 47, 50, 55, 59, 65]],
  ];

  let now = 0;
  for (const [expected, notes] of progression) {
    const spectrum = makeSpectrum(instrumentPartials(notes, guitar));
    let chord = null;
    // 4 frames (~144ms) is well within a single fast beat at 140 BPM (~428ms)
    for (let f = 0; f < 4; f++) {
      chord = tracker.update(spectrum, BIN_HZ, 0.06, threshold, now);
      now += 0.036;
    }
    assert.equal(chord?.name, expected, `Expected fast transition to ${expected}, got ${chord?.name}`);
  }

  // Pause for 1.0s: chord should clear to null and re-acquire immediately on resume.
  const silence = makeSpectrum([], -100);
  let paused = tracker.chord;
  for (let f = 0; f < 28; f++) {
    paused = tracker.update(silence, BIN_HZ, 0.0005, threshold, now);
    now += 0.036;
  }
  assert.equal(paused, null);

  const dm7 = makeSpectrum(instrumentPartials([50, 57, 60, 65], guitar));
  let resumed = null;
  for (let f = 0; f < 3; f++) {
    resumed = tracker.update(dm7, BIN_HZ, 0.06, threshold, now);
    now += 0.036;
  }
  assert.equal(resumed?.name, "Dm7");
});
