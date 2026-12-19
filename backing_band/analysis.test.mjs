import assert from "node:assert/strict";
import test from "node:test";
import { beatCorrection, estimateTempo, matchChord, MIN_BPM, OnsetDetector, spectrumToChroma } from "./analysis.mjs";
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

function simulateBand(bpm = 100) {
  const played = [];
  const band = Object.assign(Object.create(Band.prototype), {
    context: { currentTime: 0, state: "running" },
    detector: new OnsetDetector(),
    energy: { getFloatTimeDomainData: (samples) => samples.fill(level) },
    samples: new Float32Array(512),
    sensitivity: 65,
    nextAnalysis: Infinity,
    nextBeat: 0.1,
    beatIndex: 0,
    beats: [],
    playBeat: (time, beat) => played.push({ time, beat }),
    onUpdate: () => {},
  });
  let tick = 0;
  let level = 0;
  band.setTempo("auto", bpm);

  function run(until, attacks = []) {
    let index = 0;
    for (; tick / 200 <= until; tick++) {
      const now = tick / 200;
      while (attacks[index] && attacks[index][0] + 0.014 < now) index++;
      const [onset, peak, initial = peak] = attacks[index] ?? [];
      level = onset <= now ? (now - onset < 0.007 ? initial : peak) : 0;
      band.context.currentTime = now;
      band.tick();
    }
  }

  return { band, played, run };
}

function pulse(bpm, start, count) {
  return Array.from({ length: count }, (_, i) => [start + i * 60 / bpm, 0.12]);
}

function assertTempo(band, bpm, tolerance = 2) {
  assert.equal(band.locked, true);
  assert.ok(Math.abs(band.bpm - bpm) < tolerance, `Expected ${bpm} BPM, got ${band.bpm}`);
}

function assertPhase(played, attacks, maxError) {
  for (const [time] of attacks) {
    const error = Math.min(...played.map((beat) => Math.abs(beat.time - time)));
    assert.ok(error < maxError, `Attack at ${time.toFixed(3)}s missed by ${error.toFixed(3)}s`);
  }
}

test("locks promptly and holds phase across 70–160 BPM", () => {
  for (const bpm of [70, 90, 108, 130, 160]) {
    const { band, played, run } = simulateBand();
    const attacks = pulse(bpm, 0.32, 14);
    run(attacks[3][0] + 0.02, attacks.slice(0, 4));
    assertTempo(band, bpm);
    run(attacks.at(-1)[0] + 0.12, attacks.slice(4));
    assertPhase(played, attacks.slice(5), 0.045);
    assert.ok(played.every(({ beat }, i) => beat === i % 4));
  }
});

test("weighs strum accents by peak energy rather than the first sampled frame", () => {
  const { band, played, run } = simulateBand();
  const beats = pulse(70, 0.32, 8);
  const attacks = beats.flatMap(([time, peak], i) => [
    [time, peak, [0.025, 0.073, 0.034, 0.052][i % 4]],
    [time + 30 / 70, 0.052, 0.038],
  ]);
  run(attacks.at(-1)[0], attacks);
  assertTempo(band, 70);
  assertPhase(played, beats.slice(5), 0.045);
});

test("tracks the beat across different strumming patterns", async (t) => {
  const checkStrums = (bpm, strum, startStraight = false) => () => {
    const { band, played, run } = simulateBand();
    let start = 0.32;
    if (startStraight) {
      const straight = pulse(bpm, start, 8);
      run(straight.at(-1)[0] + 0.02, straight);
      assertTempo(band, bpm);
      start = straight.at(-1)[0] + 60 / bpm;
    }
    const beats = pulse(bpm, start, 17);
    const attacks = strum(beats);
    run(Math.max(attacks.at(-1)[0], beats.at(-1)[0]) + 0.12, attacks);
    assertTempo(band, bpm);
    assertPhase(played, beats.slice(startStraight ? 0 : 6), 0.045);
  };

  const patterns = [
    ["alternating loud and soft at 90 BPM", checkStrums(90, (beats) =>
      beats.map(([time, level], i) => [time, i % 2 ? 0.052 : level]))],
    ["loud-loud-quiet-quiet", checkStrums(90, (beats) =>
      beats.map(([time, level], i) => [time, i % 4 < 2 ? level : 0.052]))],
    ["softer strums 96 ms before the beat", checkStrums(120, (beats) =>
      beats.flatMap(([time, level]) => [[time - 0.096, 0.084, 0.032], [time, level]]))],
    ["slightly louder sixteenth upstrums after the backbeat at 120 BPM", checkStrums(120, (beats) =>
      beats.flatMap(([time, level], i) => i % 2
        ? [[time, level], [time + 0.125, 0.128]] : [[time, level]]))],
    ["slightly quieter sixteenth upstrums before each beat at 120 BPM", checkStrums(120, (beats) =>
      beats.flatMap(([time, level]) => [[time - 0.125, 0.11], [time, level]]))],
    ["repeating rests on beats three and six at 120 BPM", checkStrums(120, (beats) =>
      beats.filter((_, i) => i % 3 !== 2), true)],
    ["eighth-note strums with 3-3-2 accents at 90 BPM", checkStrums(90, (beats) =>
      pulse(180, beats[0][0], 2 * beats.length - 1)
        .map(([time, level], i) => [time, [0, 3, 6].includes(i % 8) ? level : 0.052]), true)],
    ["rest on beat four at the slowest supported tempo", () => {
      const { band, played, run } = simulateBand();
      const beats = pulse(MIN_BPM, 0.32, 13);
      const attacks = beats.filter((_, i) => i % 4 !== 3);
      run(attacks[3][0] + 0.02, attacks.slice(0, 4));
      assertTempo(band, MIN_BPM);
      run(beats[8][0] - 0.02, attacks.slice(4, 6));
      assertTempo(band, MIN_BPM);
      run(beats.at(-1)[0] + 0.12, attacks.slice(6));
      assertTempo(band, MIN_BPM);
      assertPhase(played, beats.slice(6), 0.05);
    }],
    ["softer rebound does not count as a second attack", () => {
      const detector = new OnsetDetector();
      const levels = [0.02, 0.12, 0.085, 0.006, 0.006, 0.06, 0.006, 0.19];
      assert.deepEqual(levels.map((level, i) => detector.update(level, i * 0.016, 0.008)),
        [true, false, false, false, false, false, false, true]);
    }],
  ];
  for (const [name, run] of patterns) await t.test(name, run);
});

test("relocks within four new beats on acceleration and deceleration", () => {
  for (const [from, to] of [[90, 140], [150, 75], [75, 150]]) {
    const { band, played, run } = simulateBand();
    const initial = pulse(from, 0.32, 12);
    const changed = pulse(to, initial.at(-1)[0] + 60 / to, 9);
    run(initial.at(-1)[0] + 0.025, initial);
    assertTempo(band, from);
    run(changed[3][0] + 0.02, changed.slice(0, 4));
    assertTempo(band, to, 3);
    run(changed.at(-1)[0] + 0.12, changed.slice(4));
    assertPhase(played, changed.slice(5), 0.06);
    assert.ok(played.every(({ time }, i) => i === 0 || time - played[i - 1].time > 0.23));
  }
});

test("tracks rubato and accented strums without chasing subdivisions", () => {
  const { band, played, run } = simulateBand();
  const attacks = [];
  const downbeats = [];
  let time = 0.32;
  const tempos = [88, 88, 88, 88, 91, 94, 97, 100, 103, 106, 109, 109, 106, 103, 100, 97, 94, 91, 88, 88, 88, 88];
  for (const [i, bpm] of tempos.entries()) {
    const period = 60 / bpm;
    const onset = time + [0, 0.013, -0.01, 0.005][i % 4];
    downbeats.push([onset, 0.12]);
    if (i !== 9) attacks.push([onset, 0.12]);
    attacks.push([time + period * (i % 2 ? 0.75 : 0.5), i % 3 ? 0.045 : 0.065]);
    time += period;
  }
  run(attacks[21][0] + 0.02, attacks.slice(0, 22));
  assertTempo(band, 109, 7);
  run(time, attacks.slice(22));
  assertTempo(band, 88, 3);
  assertPhase(played, downbeats.slice(5), 0.115);
});

test("keeps the last pulse through a rest and retimes uncommitted beats when switching modes", () => {
  const { band, played, run } = simulateBand(70);
  const initial = pulse(70, 0.32, 7);
  run(initial.at(-1)[0] + 0.25, initial);
  assertTempo(band, 70);
  run(initial.at(-1)[0] + 2.15);
  assert.equal(band.locked, false);
  assert.ok(Math.abs(band.bpm - 70) < 1);

  const beforeManual = played.at(-1).time;
  band.setTempo("manual", 160);
  run(beforeManual + 0.82);
  assert.ok(played.find(({ time }) => time > beforeManual).time - beforeManual < 0.54);
  assert.equal(band.bpm, 160);

  const tapTime = band.context.currentTime;
  band.setTempo("manual", 110, tapTime);
  run(tapTime + 2.2, pulse(150, tapTime + 0.02, 5));
  assert.equal(band.bpm, 110);
  assertPhase(played, pulse(110, tapTime + 60 / 110, 4), 0.03);

  band.setTempo("auto", 110);
  const fresh = pulse(150, band.context.currentTime + 0.04, 4);
  run(fresh[2][0] + 0.02, fresh.slice(0, 3));
  assert.equal(band.locked, false);
  run(fresh[3][0] + 0.02, fresh.slice(3));
  assertTempo(band, 150);
});
