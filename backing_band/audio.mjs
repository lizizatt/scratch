import { ATTACK_PEAK_WINDOW, beatCorrection, estimatePulse, matchChord, MIN_BPM, nextPulse, ONSET_REFRACTORY, OnsetDetector, rms, spectrumToChroma } from "./analysis.mjs";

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
    const now = this.context.currentTime;
    this.sensitivity = sensitivity;
    if (stream) {
      this.source = this.context.createMediaStreamSource(stream);
    } else {
      this.source = this.context.createGain();
      this.source.gain.value = 0.24;
      this.source.connect(this.output);
      this.demoTime = now + 0.10;
      this.demoBeat = 0;
    }
    this.source.connect(this.pitch);
    this.source.connect(this.energy);
    this.lastChordAt = -Infinity;
    this.nextAnalysis = now;
    this.nextBeat = now + 0.10;
    this.beatIndex = 0;
    this.shownBeat = null;
    this.tick();
    this.timer = setInterval(() => this.tick(), 16);
  }

  stop() {
    clearInterval(this.timer);
    this.source?.disconnect();
    this.output.disconnect();
  }

  tick() {
    const now = this.context.currentTime;
    const horizon = now + 0.09;
    if (this.demoTime !== undefined) {
      if (this.demoTime < now) this.demoTime = now + 0.02;
      while (this.demoTime < horizon) {
        this.playDemo(this.demoTime, this.demoBeat++);
        this.demoTime += 60 / 108;
      }
    }
    this.listen(now);
    if (this.nextBeat < now) this.nextBeat = now + 0.02;
    while (this.nextBeat < horizon) {
      const beat = this.beatIndex++ % 4;
      const period = 60 / this.bpm;
      this.playBeat(this.nextBeat, beat, period);
      this.beats.push({ time: this.nextBeat, beat });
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
        if (now - (this.onsets.at(-1)?.time ?? -Infinity) <= ONSET_REFRACTORY) this.onsets.pop();
        this.attack = { time: now, level: this.level };
      }
      if (this.attack && (this.level < this.attack.level * 0.75 || now - this.attack.time >= ATTACK_PEAK_WINDOW)) {
        const attack = this.attack;
        this.attack = null;
        if (attack.time - (this.onsets.at(-1)?.time ?? -Infinity) > missedBeatTimeout(MIN_BPM)) this.onsets = [];
        this.onsets = this.onsets.filter(({ time }) => now - time < 5).slice(-9);
        this.onsets.push(attack);
        const estimate = estimatePulse(this.onsets, this.bpm);
        if (estimate !== null) {
          const relock = !this.locked || Math.abs(estimate - this.bpm) > this.bpm * 0.12;
          const smoothing = Math.abs(estimate - this.bpm) < 2 ? 0.35 : 0.65;
          this.bpm = relock ? estimate : this.bpm + (estimate - this.bpm) * smoothing;
          const period = 60 / this.bpm;
          if (relock) {
            this.nextBeat = nextPulse(attack.time, now, this.lastScheduledBeat, period);
          } else if (this.lastScheduledBeat !== undefined) {
            const next = this.lastScheduledBeat + period;
            this.nextBeat = Math.max(now + 0.02, next + beatCorrection(attack.time, next, period));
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

  tone(time, frequency, type, volume, duration, destination, endFrequency = frequency) {
    const oscillator = this.context.createOscillator();
    const gain = this.context.createGain();
    oscillator.type = type;
    oscillator.frequency.setValueAtTime(frequency, time);
    oscillator.frequency.exponentialRampToValueAtTime(endFrequency, time + duration);
    gain.gain.setValueAtTime(0.0001, time);
    gain.gain.exponentialRampToValueAtTime(volume, time + 0.008);
    gain.gain.exponentialRampToValueAtTime(0.0001, time + duration);
    oscillator.connect(gain);
    gain.connect(destination);
    oscillator.start(time);
    oscillator.stop(time + duration);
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
    noise.start(time);
    noise.stop(time + duration);
  }

  playBeat(time, beat, period) {
    if (beat % 2 === 0) {
      this.tone(time, 145, "sine", 0.54, 0.19, this.output, 42);
    } else {
      this.percussion(time, 1700, "bandpass", 0.36, 0.16);
      this.tone(time, 185, "triangle", 0.14, 0.085, this.output, 120);
    }
    this.percussion(time, 7000, "highpass", 0.16, 0.062);
    this.percussion(time + period / 2, 7000, "highpass", 0.09, 0.045);
    if (this.chord) {
      const root = 36 + this.chord.root;
      const note = root + (beat === 2 ? 7 : 0);
      this.tone(time, midiHz(note), "triangle", beat === 0 ? 0.31 : 0.22, period * 0.72, this.output);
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
