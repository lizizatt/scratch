export const MIN_BPM = 55;
export const MAX_BPM = 200;

const names = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"];
const chordSpecs = [
  { suffix: "", quality: "maj", intervals: [0, 4, 7], weights: [1.25, 1, 0.95], required: [0, 1, 2], penalty: 0 },
  { suffix: "m", quality: "min", intervals: [0, 3, 7], weights: [1.25, 1, 0.95], required: [0, 1, 2], penalty: 0 },
  { suffix: "7", quality: "maj", intervals: [0, 4, 7, 10], weights: [1.2, 0.95, 0.78, 0.95], required: [0, 1, 3], penalty: 0.02 },
  { suffix: "maj7", quality: "maj", intervals: [0, 4, 7, 11], weights: [1.2, 0.95, 0.78, 0.95], required: [0, 1, 3], penalty: 0.025 },
  { suffix: "m7", quality: "min", intervals: [0, 3, 7, 10], weights: [1.2, 0.95, 0.78, 0.95], required: [0, 1, 3], penalty: 0.02 },
];

const templates = names.flatMap((name, root) =>
  chordSpecs.map((spec) => ({
    name: name + spec.suffix,
    suffix: spec.suffix,
    root,
    quality: spec.quality,
    notes: spec.intervals.map((interval) => (root + interval) % 12),
    weights: spec.weights,
    required: spec.required,
    norm: Math.hypot(...spec.weights),
    isSeventh: spec.intervals.length === 4,
    penalty: spec.penalty,
  })),
);

function spectralFloorDb(spectrum, startBin, endBin) {
  const values = [];
  for (let bin = startBin; bin <= endBin; bin++) {
    const db = spectrum[bin];
    if (Number.isFinite(db)) values.push(db);
  }
  if (!values.length) return -100;
  values.sort((a, b) => a - b);
  return values[Math.floor(values.length * 0.45)];
}

export function extractChroma(spectrum, binHz) {
  const chroma = new Float32Array(12);
  const bass = new Float32Array(12);
  const startBin = Math.max(2, Math.ceil(65 / binHz));
  const endBin = Math.min(spectrum.length - 3, Math.floor(1200 / binHz));
  if (endBin < startBin) return { chroma, bass, snrDb: 0 };

  const floorDb = spectralFloorDb(spectrum, startBin, endBin);
  const floorAmp = 10 ** (floorDb / 20);
  const minPeakDb = Math.max(-88, floorDb + 11);
  let maxExcessDb = 0;
  let inTuneEnergy = 0;
  let totalPeakEnergy = 0;

  for (let bin = startBin; bin <= endBin; bin++) {
    const peak = spectrum[bin];
    const left = spectrum[bin - 1];
    const right = spectrum[bin + 1];
    if (peak < minPeakDb || peak <= left || peak < right) continue;
    const localSkirt = Math.min(spectrum[bin - 2], spectrum[bin + 2]);
    if (peak - localSkirt < 6) continue;
    const denom = left - 2 * peak + right;
    const offset = Number.isFinite(left + right) && denom !== 0
      ? Math.max(-0.5, Math.min(0.5, (left - right) / (2 * denom)))
      : 0;
    const frequency = (bin + offset) * binHz;
    if (frequency < 65 || frequency > 1250) continue;
    const amp = Math.max(0, 10 ** (peak / 20) - floorAmp);
    totalPeakEnergy += amp;
    const midiFloat = 69 + 12 * Math.log2(frequency / 440);
    const midi = Math.round(midiFloat);
    const detune = Math.abs(midiFloat - midi);
    // Reject out-of-tune peaks (such as 50/60/100/120 Hz mains hum harmonics) while tolerating ±25¢ tuning drift.
    const tuningWeight = Math.cos(Math.PI * detune) ** 2;
    if (detune > 0.3) continue;

    inTuneEnergy += amp;
    const weighted = amp * tuningWeight * Math.min(1, 360 / frequency);
    const pitchClass = ((midi % 12) + 12) % 12;
    chroma[pitchClass] += weighted;
    if (frequency <= 265) {
      bass[pitchClass] += amp * tuningWeight * (120 / frequency) ** 2;
    }
    maxExcessDb = Math.max(maxExcessDb, peak - floorDb);
  }
  // When most tonal peak energy is out of tune (e.g. 50/60/100/120 Hz power-supply buzz),
  // ignore accidental in-tune upper harmonics so pauses stay silent.
  if (totalPeakEnergy > 0 && inTuneEnergy / totalPeakEnergy < 0.45) {
    chroma.fill(0);
    bass.fill(0);
    return { chroma, bass, snrDb: 0 };
  }
  return { chroma, bass, snrDb: maxExcessDb };
}

export function spectrumToChroma(spectrum, binHz) {
  return extractChroma(spectrum, binHz).chroma;
}

export function matchChord(chroma, bass = null) {
  let maxChroma = 0;
  for (let i = 0; i < 12; i++) {
    if (chroma[i] > maxChroma) maxChroma = chroma[i];
  }
  if (!maxChroma) return null;

  // Log-compress chroma so doubled octaves/strings do not drown out single chord tones,
  // while remaining linear near zero so weak overtones and noise stay small.
  const compressed = new Float32Array(12);
  for (let i = 0; i < 12; i++) {
    compressed[i] = Math.log1p(3.5 * (chroma[i] / maxChroma));
  }
  const magnitude = Math.hypot(...compressed);
  if (!magnitude) return null;
  const bassMag = bass ? Math.hypot(...bass) : 0;

  let best = null;
  let bestScore = 0;
  let bestRaw = 0;

  const scored = [];
  for (const template of templates) {
    let minRequired = Infinity;
    for (const idx of template.required) {
      const value = compressed[template.notes[idx]];
      if (value < minRequired) minRequired = value;
    }
    const minRatio = template.isSeventh ? 0.16 : 0.14;
    if (minRequired < magnitude * minRatio) continue;
    const minSeventh = template.suffix === "maj7" ? 0.37 : 0.25;
    if (template.isSeventh && compressed[template.notes[3]] < magnitude * minSeventh) continue;

    let dot = 0;
    for (let i = 0; i < template.notes.length; i++) {
      dot += template.weights[i] * compressed[template.notes[i]];
    }
    const raw = dot / (magnitude * template.norm);
    // Small bass-root tie-breaker disambiguates 7th chords (Am7 vs C, Cmaj7 vs Em) without rejecting inversions.
    const bassBoost = bassMag > 0 ? 0.018 * (bass[template.root] / bassMag) : 0;
    // Parsimony preference for triads over 7th chords when the 7th is weak (e.g. guitar 3rd harmonics).
    const score = raw + bassBoost - template.penalty;
    scored.push({ template, score, raw });
    if (score > bestScore) {
      bestScore = score;
      bestRaw = raw;
      best = template;
    }
  }
  if (!best) return null;

  let minMargin = Infinity;
  for (const entry of scored) {
    if (entry.template.root === best.root && entry.template.quality === best.quality) continue;
    // Bass weighting is a tie-breaker; never let a rival's bass note reject a clear chroma winner (e.g. C/E, Cmaj7/E).
    const margin = Math.max(bestScore - entry.score, bestRaw - entry.raw);
    if (margin < minMargin) minMargin = margin;
  }

  return bestRaw >= 0.74 && minMargin >= 0.035 ? best : null;
}

export class ChordTracker {
  chroma = new Float32Array(12);
  bass = new Float32Array(12);
  chord = null;
  candidate = null;
  hits = 0;
  lastChordAt = -Infinity;

  reset() {
    this.chroma.fill(0);
    this.bass.fill(0);
    this.chord = null;
    this.candidate = null;
    this.hits = 0;
    this.lastChordAt = -Infinity;
  }

  update(spectrum, binHz, level, threshold, now) {
    const { chroma, bass, snrDb } = extractChroma(spectrum, binHz);
    const frameMag = Math.hypot(...chroma);
    const active = level >= threshold * 0.55 && frameMag > 0 && snrDb >= 17;

    if (!active) {
      for (let i = 0; i < 12; i++) {
        this.chroma[i] *= 0.4;
        this.bass[i] *= 0.4;
      }
      this.candidate = null;
      this.hits = 0;
      if (now - this.lastChordAt > 0.75) this.chord = null;
      return this.chord;
    }

    // Measure spectral flux between incoming chroma and smoothed state so chord changes snap quickly.
    const prevMag = Math.hypot(...this.chroma);
    let similarity = 0;
    if (prevMag > 0) {
      let dot = 0;
      for (let i = 0; i < 12; i++) dot += chroma[i] * this.chroma[i];
      similarity = dot / (frameMag * prevMag);
    }
    const fastChange = prevMag === 0 || similarity < 0.88;
    const alpha = fastChange ? 0.92 : 0.42;
    const bassAlpha = fastChange ? 0.92 : 0.48;

    for (let i = 0; i < 12; i++) {
      this.chroma[i] = this.chroma[i] * (1 - alpha) + chroma[i] * alpha;
      this.bass[i] = this.bass[i] * (1 - bassAlpha) + bass[i] * bassAlpha;
    }

    const match = matchChord(this.chroma, this.bass);
    if (match && match === this.chord) {
      this.candidate = match;
      this.hits = 2;
      this.lastChordAt = now;
      return this.chord;
    }

    if (match) {
      this.hits = match === this.candidate ? this.hits + 1 : 1;
      this.candidate = match;
      if (this.hits >= 2) {
        this.chord = match;
        this.lastChordAt = now;
      }
    } else {
      this.candidate = null;
      this.hits = 0;
    }

    if (now - this.lastChordAt > 0.75) this.chord = null;
    return this.chord;
  }
}

export function rms(samples) {
  let squares = 0;
  for (const sample of samples) squares += sample * sample;
  return Math.sqrt(squares / samples.length);
}

export class OnsetDetector {
  previous = 0;
  baseline = 0;
  last = -Infinity;

  update(level, time, threshold) {
    const hit = time - this.last > 0.17 && level > threshold
      && level > this.previous * 1.25 && level > this.baseline * 1.35
      && level - this.previous > threshold * 0.35;
    this.baseline += (level - this.baseline) * 0.06;
    this.previous = level;
    if (hit) this.last = time;
    return hit;
  }
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return (sorted[middle] + sorted[Math.ceil(sorted.length / 2) - 1]) / 2;
}

export function estimateTempo(onsets, referenceBpm, allowMissedBeats = true) {
  if (onsets.length < 4) return null;
  const intervals = onsets.slice(1).map((time, index) => time - onsets[index]);
  let best = null;
  let bestScore = 0;
  for (const interval of intervals) {
    for (let beats = 1; beats <= (allowMissedBeats ? 2 : 1); beats++) {
      const period = interval / beats;
      const bpm = 60 / period;
      if (bpm < MIN_BPM || bpm > MAX_BPM) continue;
      const matches = [];
      let score = 0;
      let singleBeats = 0;
      for (const gap of intervals) {
        const multiple = Math.round(gap / period);
        if (multiple < 1 || multiple > (allowMissedBeats ? 2 : 1)) continue;
        const normalized = gap / multiple;
        if (Math.abs(normalized - period) > period * 0.12) continue;
        matches.push(normalized);
        score += multiple === 1 ? 1 : 0.6;
        if (multiple === 1) singleBeats++;
      }
      if (matches.length < Math.ceil(intervals.length * 0.7) || singleBeats < 2) continue;
      score -= 0.08 * Math.abs(Math.log2(bpm / referenceBpm));
      if (score > bestScore) {
        bestScore = score;
        best = Math.min(MAX_BPM, Math.max(MIN_BPM, Math.round(60 / median(matches))));
      }
    }
  }
  return best;
}

export function beatCorrection(onset, nextBeat, period) {
  const nearestBeat = nextBeat + Math.round((onset - nextBeat) / period) * period;
  return Math.max(-0.04, Math.min(0.04, (onset - nearestBeat) * 0.28));
}
