import { ATTACK_PEAK_WINDOW, beatCorrection, estimatePulse, matchChord, MIN_BPM, nextPulse, OnsetDetector, rms, spectrumToChroma } from "./analysis.mjs";

function missedBeatTimeout(bpm) {
  return Math.max(2, 120 / bpm + 0.06);
}

export class Band {
  constructor(context, volume, onUpdate) {
    this.context = context;
    this.onUpdate = onUpdate;
    this.output = context.createGain();
    this.output.gain.value = volume;
    this.output.connect(context.destination);

    this.pitch = context.createAnalyser();
    this.pitch.fftSize = 8192;
    this.pitch.smoothingTimeConstant = 0;
    this.spectrum = new Float32Array(this.pitch.frequencyBinCount);
    this.energy = context.createAnalyser();
    this.energy.fftSize = 1024;
    this.samples = new Float32Array(this.energy.fftSize);
    this.detector = new OnsetDetector();
    this.onsets = [];
    this.beats = [];
    this.voices = new Map();

    this.noise = context.createBuffer(1, context.sampleRate / 2, context.sampleRate);
    const data = this.noise.getChannelData(0);
    for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
  }

  setVolume(volume) {
    this.output.gain.setTargetAtTime(volume, this.context.currentTime, 0.02);
  }

  setTempo(mode, bpm, tapTime) {
    this.mode = mode;
    this.bpm = bpm;
    this.locked = false;
    this.onsets = [];
    this.attack = null;
    this.lastPulse = -Infinity;
    this.detector = new OnsetDetector();
    const now = this.context.currentTime;
    const period = 60 / bpm;
    if (tapTime !== undefined) {
      this.nextBeat = nextPulse(tapTime, now, this.lastScheduledBeat, period);
    } else if (this.lastScheduledBeat !== undefined) {
      this.nextBeat = Math.max(now + 0.02, this.lastScheduledBeat + period);
    }
  }

  start(stream, sensitivity) {
    this.sensitivity = sensitivity;
    this.demo = !stream;
    if (stream) {
      this.source = this.context.createMediaStreamSource(stream);
    } else {
      this.source = this.context.createGain();
      this.source.gain.value = 0.24;
      this.source.connect(this.output);
    }
    this.source.connect(this.pitch);
    this.source.connect(this.energy);
  }

  get running() {
    return this.timer !== undefined;
  }

  resume() {
    if (this.running) return;
    const now = this.context.currentTime;
    this.demoTime = now + 0.10;
    this.demoBeat = 0;
    this.lastChordAt = -Infinity;
    this.nextAnalysis = now;
    this.nextBeat = now + 0.10;
    this.beatIndex = 0;
    this.lastBassChord = null;
    this.shownBeat = null;
    this.timer = setInterval(() => this.tick(), 16);
    this.tick();
  }

  pause() {
    if (!this.running) return;
    clearInterval(this.timer);
    this.timer = undefined;
    for (const [source, disconnect] of this.voices) {
      source.stop();
      disconnect();
    }
    this.beats.length = 0;
    this.shownBeat = null;
    this.chord = this.candidate = null;
    this.level = this.hits = 0;
    this.detector = new OnsetDetector();
    this.onsets.length = 0;
    this.attack = null;
    this.lastPulse = -Infinity;
    this.lastScheduledBeat = undefined;
    this.locked = false;
  }

  stop() {
    this.pause();
    this.source?.disconnect();
    this.output.disconnect();
  }

  tick() {
    if (this.context.state !== "running") return;
    const now = this.context.currentTime;
    const horizon = now + 0.09;
    if (this.demo) {
      if (this.demoTime < now) this.demoTime = now + 0.02;
      while (this.demoTime < horizon) {
        this.playDemo(this.demoTime, this.demoBeat++);
        this.demoTime += 60 / 108;
      }
    }
    this.listen(now);
    if (this.nextBeat < now) this.nextBeat = now + 0.02;
    while (this.nextBeat < horizon) {
      const beat = this.beatIndex++;
      const period = 60 / this.bpm;
      this.playBeat(this.nextBeat, beat, period);
      this.beats.push({ time: this.nextBeat, beat: beat % 4 });
      this.lastScheduledBeat = this.nextBeat;
      this.nextBeat += period;
    }
    while (this.beats.length && this.beats[0].time <= now) {
      this.shownBeat = this.beats.shift().beat;
    }
    this.onUpdate(this);
  }

  listen(now) {
    this.energy.getFloatTimeDomainData(this.samples);
    this.level = rms(this.samples);
    const threshold = 0.034 * 0.08 ** (this.sensitivity / 100);
    if (this.mode === "auto") {
      if (now - (this.lastPulse ?? -Infinity) > missedBeatTimeout(this.bpm)) this.locked = false;
      if (this.detector.update(this.level, now, threshold)) {
        this.attack = { time: now, level: this.level };
      }
      if (this.attack && (this.level < this.attack.level * 0.75 || now - this.attack.time >= ATTACK_PEAK_WINDOW)) {
        const attack = this.attack;
        this.attack = null;
        if (attack.time - (this.onsets.at(-1)?.time ?? -Infinity) > missedBeatTimeout(MIN_BPM)) this.onsets = [];
        this.onsets = this.onsets.filter(({ time }) => now - time < 5);
        this.onsets.push(attack);
        const estimate = estimatePulse(this.onsets, this.bpm, this.locked ? this.lastPulse : undefined);
        if (estimate !== null) {
          const relock = !this.locked || Math.abs(estimate - this.bpm) > this.bpm * 0.12;
          const smoothing = Math.abs(estimate - this.bpm) < 2 ? 0.35 : 0.65;
          this.bpm = relock ? estimate : this.bpm + (estimate - this.bpm) * smoothing;
          const period = 60 / this.bpm;
          if (relock) {
            this.nextBeat = nextPulse(attack.time, now, this.lastScheduledBeat, period);
          } else if (this.lastScheduledBeat !== undefined) {
            const next = this.lastScheduledBeat + period;
            this.nextBeat = Math.max(now + 0.02, next + beatCorrection(attack.time, next, period, 0.45, 0.055));
          }
          this.locked = true;
          this.lastPulse = attack.time;
        }
      } else if (this.attack) {
        this.attack.level = Math.max(this.attack.level, this.level);
      }
    }

    if (now < this.nextAnalysis) return;
    this.nextAnalysis = now + 0.045;
    this.pitch.getFloatFrequencyData(this.spectrum);
    const candidate = this.level >= threshold * 0.65
      ? matchChord(spectrumToChroma(this.spectrum, this.context.sampleRate / this.pitch.fftSize))
      : null;
    this.hits = candidate && candidate === this.candidate ? this.hits + 1 : 1;
    this.candidate = candidate;
    if (candidate && this.hits >= 2) {
      this.chord = candidate;
      this.lastChordAt = now;
    } else if (now - this.lastChordAt > 0.8) {
      this.chord = null;
    }
  }

  tone(time, frequency, type, volume, duration, destination, endFrequency = frequency, sweep = duration) {
    const oscillator = this.context.createOscillator();
    const gain = this.context.createGain();
    oscillator.type = type;
    oscillator.frequency.setValueAtTime(frequency, time);
    oscillator.frequency.exponentialRampToValueAtTime(endFrequency, time + sweep);
    gain.gain.setValueAtTime(0.0001, time);
    gain.gain.exponentialRampToValueAtTime(volume, time + 0.008);
    gain.gain.exponentialRampToValueAtTime(0.0001, time + duration);
    oscillator.connect(gain);
    gain.connect(destination);
    oscillator.start(time);
    oscillator.stop(time + duration);
    this.trackVoice(oscillator, gain);
  }

  percussion(time, frequency, filterType, volume, duration) {
    const noise = this.context.createBufferSource();
    const filter = this.context.createBiquadFilter();
    const gain = this.context.createGain();
    noise.buffer = this.noise;
    filter.type = filterType;
    filter.frequency.value = frequency;
    gain.gain.setValueAtTime(volume, time);
    gain.gain.exponentialRampToValueAtTime(0.0001, time + duration);
    noise.connect(filter);
    filter.connect(gain);
    gain.connect(this.output);
    noise.start(time, Math.random() * (this.noise.duration - duration));
    noise.stop(time + duration);
    this.trackVoice(noise, filter, gain);
  }

  trackVoice(source, ...nodes) {
    const disconnect = () => {
      source.onended = null;
      source.disconnect();
      nodes.forEach((node) => node.disconnect());
      this.voices.delete(source);
    };
    this.voices.set(source, disconnect);
    source.onended = disconnect;
  }

  kick(time, velocity) {
    this.tone(time, 138, "sine", 0.39 * velocity, 0.17, this.output, 49, 0.042);
  }

  snare(time, velocity) {
    this.percussion(time, 2200, "bandpass", 0.3 * velocity, 0.13);
    this.tone(time, 188, "triangle", 0.1 * velocity, 0.078, this.output, 150, 0.036);
  }

  bass(time, note, velocity, duration) {
    const oscillator = this.context.createOscillator();
    const filter = this.context.createBiquadFilter();
    const gain = this.context.createGain();
    const release = Math.min(0.044, duration * 0.4);
    oscillator.type = "triangle";
    oscillator.frequency.value = midiHz(note);
    filter.type = "lowpass";
    filter.Q.value = 0;
    filter.frequency.setValueAtTime(480 + velocity * 920, time);
    filter.frequency.exponentialRampToValueAtTime(280, time + Math.min(duration, 0.12));
    gain.gain.setValueAtTime(0.0001, time);
    gain.gain.exponentialRampToValueAtTime(0.26 * velocity, time + 0.005);
    gain.gain.exponentialRampToValueAtTime(0.12 * velocity, time + duration - release);
    gain.gain.exponentialRampToValueAtTime(0.0001, time + duration);
    oscillator.connect(filter).connect(gain).connect(this.output);
    oscillator.start(time);
    oscillator.stop(time + duration);
  }

  playBeat(time, index, period) {
    const beat = index % 4;
    const secondBar = index % 8 >= 4;
    const offbeat = time + period * 0.5 + Math.min(period * 0.09, 0.05);
    const pickup = beat === (secondBar ? 3 : 2);

    if (beat === 0 || beat === 2) this.kick(time, beat === 0 ? 1 : 0.76);
    else this.snare(time + Math.min(0.008, period * 0.02), beat === 1 ? 0.9 : 1);
    if (pickup) this.kick(offbeat, secondBar ? 0.62 : 0.55);
    if (secondBar && beat === 2) this.snare(offbeat, 0.24);
    this.percussion(time, 7400, "highpass", [0.12, 0.072, 0.098, 0.07][beat], 0.055);
    this.percussion(offbeat, 8200, "highpass", pickup ? 0.089 : 0.057, pickup ? 0.075 : 0.034);

    const chord = this.chord ?? null;
    const changed = chord !== this.lastBassChord;
    this.lastBassChord = chord;
    if (!chord) return;

    const rootClass = chord.root;
    const root = (rootClass >= 7 ? 24 : 36) + rootClass;
    if (beat !== 3 || !secondBar || changed) {
      const note = beat === 2 && !changed ? root + 7 : root;
      const velocity = changed ? 0.96 : [1, 0.67, 0.84, 0.63][beat];
      const length = pickup ? 0.39 : [0.76, 0.36, 0.62, 0.32][beat];
      this.bass(time, note, velocity, period * length);
    }
    if (pickup && !changed) {
      const third = (chord.notes[1] - rootClass + 12) % 12;
      this.bass(offbeat, root + (secondBar ? third : 0), 0.66, period * 0.22);
    }
  }

  playDemo(time, beat) {
    const notes = [[60, 64, 67], [57, 60, 64], [53, 57, 60], [55, 59, 62]][Math.floor(beat / 4) % 4];
    for (const note of notes) {
      this.tone(time, midiHz(note), "triangle", 0.24, 0.38, this.source);
    }
  }
}

function midiHz(note) {
  return 440 * 2 ** ((note - 69) / 12);
}
