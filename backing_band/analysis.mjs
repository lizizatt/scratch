export const MIN_BPM = 55;
export const MAX_BPM = 200;
export const ATTACK_PEAK_WINDOW = 0.045;
const ONSET_REFRACTORY = 0.17;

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
  const startBin = Math.max(3, Math.ceil(65 / binHz));
  const endBin = Math.min(spectrum.length - 4, Math.floor(1200 / binHz));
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
    const localSkirt = Math.min(
      spectrum[bin - 3], spectrum[bin - 2], spectrum[bin + 2], spectrum[bin + 3],
    );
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
  strength = 0;

  update(level, time, threshold) {
    const elapsed = time - this.last;
    const distinct = elapsed > ONSET_REFRACTORY || (elapsed > 0.06 && level > this.strength);
    const hit = distinct && level > threshold
      && level > this.previous * 1.25 && level > this.baseline * 1.35
      && level - this.previous > threshold * 0.35;
    this.baseline += (level - this.baseline) * 0.06;
    this.previous = level;
    if (hit) {
      this.last = time;
      this.strength = level;
    } else if (elapsed < ATTACK_PEAK_WINDOW) {
      this.strength = Math.max(this.strength, level);
    }
    return hit;
  }
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return (sorted[middle] + sorted[Math.ceil(sorted.length / 2) - 1]) / 2;
}

export function estimateTempo(onsets, referenceBpm, allowMissedBeats = true) {
  const gaps = matchingBeatGaps(onsets, referenceBpm, allowMissedBeats);
  return gaps === null ? null : Math.round(bpmForPeriod(median(gaps)));
}

function bpmForPeriod(period) {
  return Math.min(MAX_BPM, Math.max(MIN_BPM, 60 / period));
}

function matchingBeatGaps(onsets, referenceBpm, allowMissedBeats, tolerance = 0.12) {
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
        if (Math.abs(normalized - period) > period * tolerance) continue;
        matches.push(normalized);
        score += multiple === 1 ? 1 : 0.6;
        if (multiple === 1) singleBeats++;
      }
      if (matches.length < Math.ceil(intervals.length * 0.7) || singleBeats < 2) continue;
      score -= 0.08 * Math.abs(Math.log2(bpm / referenceBpm));
      if (score > bestScore) {
        bestScore = score;
        best = matches;
      }
    }
  }
  return best;
}

export function estimatePulse(attacks, referenceBpm, referenceBeat) {
  if (attacks.length < 4) return null;
  const referencePeriod = 60 / referenceBpm;
  const shortest = 60 / MAX_BPM;
  const longest = 60 / MIN_BPM;
  const recent = attacks.slice(-16);
  const newest = attacks.at(-1).time;
  const lastFour = recent.slice(-4);
  const hasContinuousPulse = referenceBeat !== undefined && recent.length >= 8 && lastFour.every((attack, index) => {
    const phase = (attack.time - referenceBeat) / referencePeriod;
    return Math.abs(phase - Math.round(phase)) < 0.08 && (index === 0
      || Math.abs((attack.time - lastFour[index - 1].time) / referencePeriod - 1) < 0.08);
  });
  const peak = Math.max(...attacks.map(({ level }) => level));
  const accentContrast = 1 - median(recent.map(({ level }) => level)) / peak;
  const periods = new Set([referencePeriod]);
  for (const [i, attack] of recent.entries()) {
    for (let j = 0; j < i; j++) {
      const span = attack.time - recent[j].time;
      for (let beats = 1; beats <= 4; beats++) {
        const period = span / beats;
        if (period >= shortest * 0.98 && period <= longest * 1.02) {
          periods.add(Math.max(shortest, Math.min(longest, Math.round(period * 500) / 500)));
        }
      }
    }
  }

  let best;
  for (const period of periods) {
    const tolerance = Math.min(0.09, period * 0.18);
    const tempoDistance = Math.log2(referencePeriod / period);
    const tempoCost = Math.abs(tempoDistance) * 0.13 + Math.max(0, tempoDistance) * accentContrast * 0.18;
    for (const { time } of recent.slice(-6)) {
      const last = time + Math.floor((newest - time + tolerance) / period) * period;
      const start = last - 4 * period;
      const beats = Array(5).fill(null);
      let offbeatStrength = 0;
      let lockedBeatMisses = 0;
      const halfTempo = hasContinuousPulse && Math.abs(tempoDistance + 1) < 0.12;
      for (const attack of attacks) {
        if (attack.time < start - tolerance) continue;
        const position = (attack.time - start) / period;
        const index = Math.round(position);
        const strength = attack.level / peak;
        const error = Math.abs(position - index) * period / tolerance;
        if (index >= 0 && index < beats.length && error <= 1) {
          const weight = (0.4 + 0.6 * strength) * (1 - 0.35 * error ** 2);
          if (!beats[index] || weight > beats[index].weight) {
            beats[index] = { time: attack.time, index, weight, strength };
          }
        } else if (position > 0 && position < beats.length - 1) {
          offbeatStrength += strength ** 6;
          const referencePosition = (attack.time - referenceBeat) / referencePeriod;
          if (halfTempo && Math.abs(referencePosition - Math.round(referencePosition)) <= 0.15) {
            lockedBeatMisses++;
          }
        }
      }
      const hits = beats.filter(Boolean);
      const continuingPulse = referenceBeat !== undefined && Math.abs(tempoDistance) < 0.12;
      if (hits.length < (continuingPulse ? 3 : 4) || !beats.at(-1)) continue;
      const gaps = hits.slice(1).map(({ time, index }, i) =>
        (time - hits[i].time) / (index - hits[i].index));
      const gapCost = Math.max(...gaps.map((gap) => Math.abs(gap / period - 1))) * 0.65;
      const missing = attacks[0].time <= start + tolerance ? 5 - hits.length : 0;
      const beatScore = hits.reduce((total, hit) => total + hit.weight, 0) / hits.length;
      const subdivisionCost = (offbeatStrength * 0.42 + lockedBeatMisses * 0.55) / hits.length;
      const accentCost = Math.max(0, -tempoDistance) * (1 - Math.min(...hits.map((hit) => hit.strength))) * 0.24;
      const phase = referenceBeat === undefined ? 0 : (hits.at(-1).time - referenceBeat) / referencePeriod;
      const phaseCost = Math.abs(phase - Math.round(phase)) * Math.max(0, 1 - 2 * Math.abs(tempoDistance)) * 0.32;
      const score = beatScore - subdivisionCost - missing * 0.12 - tempoCost
        - accentCost - phaseCost - gapCost - (newest - hits.at(-1).time) / period * 0.04;
      if (!best || score > best.score) best = { score, time: hits.at(-1).time, gaps };
    }
  }
  if (best?.time !== newest) return null;
  const gaps = best.gaps.slice(-3);
  const middle = median(gaps);
  const trend = Math.max(-0.07 * middle, Math.min(0.07 * middle, gaps.at(-1) - middle));
  return bpmForPeriod(middle + trend * 0.65);
}

export function beatCorrection(onset, nextBeat, period, gain = 0.28, limit = 0.04) {
  const nearestBeat = nextBeat + Math.round((onset - nextBeat) / period) * period;
  return Math.max(-limit, Math.min(limit, (onset - nearestBeat) * gain));
}

export function nextPulse(anchor, now, lastBeat, period) {
  const earliest = Math.max(now + 0.02, (lastBeat ?? -Infinity) + period * 0.62);
  return anchor + Math.ceil((earliest - anchor) / period) * period;
}
