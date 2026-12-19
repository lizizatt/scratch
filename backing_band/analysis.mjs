export const MIN_BPM = 55;
export const MAX_BPM = 200;
export const ATTACK_PEAK_WINDOW = 0.045;
const ONSET_REFRACTORY = 0.17;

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

export function estimatePulse(attacks, referenceBpm, referenceBeat) {
  if (attacks.length < 4) return null;
  const referencePeriod = 60 / referenceBpm;
  const shortest = 60 / MAX_BPM;
  const longest = 60 / MIN_BPM;
  const recent = attacks.slice(-16);
  const newest = attacks.at(-1).time;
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
      const subdivisionCost = offbeatStrength * 0.42 / hits.length;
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
