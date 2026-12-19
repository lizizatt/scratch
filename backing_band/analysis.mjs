export const MIN_BPM = 55;
export const MAX_BPM = 200;
export const ATTACK_PEAK_WINDOW = 0.045;
export const ONSET_REFRACTORY = 0.17;

const names = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"];
const templates = names.flatMap((name, root) =>
  [4, 3].map((third) => ({
    name: third === 3 ? name + "m" : name,
    root,
    notes: [root, (root + third) % 12, (root + 7) % 12],
  })),
);

export function spectrumToChroma(spectrum, binHz) {
  const chroma = new Float32Array(12);
  for (let bin = Math.ceil(65 / binHz); bin <= Math.floor(1200 / binHz); bin++) {
    const peak = spectrum[bin];
    const left = spectrum[bin - 1];
    const right = spectrum[bin + 1];
    if (peak < -90 || peak <= left || peak < right) continue;
    const offset = Number.isFinite(left + right)
      ? (left - right) / (2 * (left - 2 * peak + right))
      : 0;
    const frequency = (bin + offset) * binHz;
    const midi = Math.round(69 + 12 * Math.log2(frequency / 440));
    chroma[midi % 12] += 10 ** (peak / 20) * Math.min(1, 440 / frequency);
  }
  return chroma;
}

export function matchChord(chroma) {
  const magnitude = Math.hypot(...chroma);
  if (!magnitude) return null;
  let best = null;
  let bestScore = 0;
  let nextScore = 0;
  for (const template of templates) {
    const [root, third, fifth] = template.notes;
    if (Math.min(chroma[root], chroma[third], chroma[fifth]) < magnitude * 0.14) continue;
    const score = (1.25 * chroma[root] + chroma[third] + chroma[fifth])
      / (magnitude * Math.hypot(1.25, 1, 1));
    if (score > bestScore) {
      nextScore = bestScore;
      bestScore = score;
      best = template;
    } else {
      nextScore = Math.max(nextScore, score);
    }
  }
  return bestScore >= 0.76 && bestScore - nextScore >= 0.035 ? best : null;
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

export function estimatePulse(attacks, referenceBpm) {
  if (attacks.length < 4) return null;
  const accentFloor = Math.max(...attacks.map(({ level }) => level)) * 0.65;
  if (attacks.at(-1).level < accentFloor) return null;
  const accents = attacks.filter(({ level }) => level >= accentFloor).slice(-4);
  if (accents.length < 4) return null;
  let gaps = matchingBeatGaps(accents.map(({ time }) => time), referenceBpm, true, 0.17);
  if (gaps === null) {
    const alternating = attacks.slice(attacks.indexOf(accents[0]));
    if (alternating.length !== 2 * accents.length - 1
      || !accents.every((accent, i) => alternating[2 * i] === accent)) return null;
    gaps = matchingBeatGaps(alternating.map(({ time }) => time), referenceBpm, false);
  }
  if (gaps === null) return null;
  const middle = median(gaps);
  const recent = gaps.at(-1) - middle;
  const trend = Math.max(-0.07 * middle, Math.min(0.07 * middle, recent));
  return bpmForPeriod(middle + trend * 0.65);
}

export function beatCorrection(onset, nextBeat, period) {
  const nearestBeat = nextBeat + Math.round((onset - nextBeat) / period) * period;
  return Math.max(-0.04, Math.min(0.04, (onset - nearestBeat) * 0.28));
}

export function nextPulse(anchor, now, lastBeat, period) {
  const earliest = Math.max(now + 0.02, (lastBeat ?? -Infinity) + period * 0.62);
  return anchor + Math.ceil((earliest - anchor) / period) * period;
}
