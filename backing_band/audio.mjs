import { beatCorrection, estimateTempo, matchChord, OnsetDetector, rms, spectrumToChroma } from "./analysis.mjs";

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
    this.energy.fftSize = 512;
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

  setTempo(mode, bpm) {
    this.mode = mode;
    this.bpm = bpm;
    this.locked = false;
    this.onsets = [];
    this.nudge = 0;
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
    this.level = this.hits = this.nudge = 0;
    this.detector = new OnsetDetector();
    this.onsets.length = 0;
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
      const beat = this.beatIndex++ % 4;
      const period = 60 / this.bpm;
      this.playBeat(this.nextBeat, beat, period);
      this.beats.push({ time: this.nextBeat, beat });
      this.nextBeat += period + this.nudge;
      this.nudge = 0;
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
      this.onsets = this.onsets.filter((onset) => now - onset < 5).slice(-7);
      if (now - (this.onsets.at(-1) ?? -Infinity) > 2) this.locked = false;
      if (this.detector.update(this.level, now, threshold)) {
        this.onsets.push(now);
        const estimate = estimateTempo(this.onsets, this.bpm);
        if (estimate !== null) {
          this.bpm = this.locked ? this.bpm * 0.65 + estimate * 0.35 : estimate;
          this.locked = true;
          this.nudge = beatCorrection(now, this.nextBeat, 60 / this.bpm);
        }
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
    noise.start(time);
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
