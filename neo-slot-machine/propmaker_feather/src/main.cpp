// Lights + speaker firmware for the Adafruit RP2040 Prop-Maker Feather (see
// ../README.md for wiring). Not yet wired up / tested on real hardware.
//
// Receives SlotSfx cue bytes over I2C from the main ESP32-S3 board (see
// sendPropmakerCue() in ../src/main.cpp) and plays the matching light flash +
// speaker cue. Cue bytes are queued from the I2C IRQ and drained in loop() so
// none are lost while a previous cue is still sounding (the first cut of this
// firmware played each cue as one big blocking tone, which silently dropped
// reel ticks that arrived mid-tone -- this version runs a small polyphonic
// mixer instead so cues can overlap, matching docs/index.html's WASM sim,
// which drives the exact same SlotSfx enum through real Web Audio).
#include <Arduino.h>
#include <Wire.h>
#include <I2S.h>
#include <math.h>
#include <Adafruit_NeoPixel.h>
#include "propmaker_cues.h"
#include "generated/dabo_samples.h"

#define NUM_LEDS 100      // HD-5V-WS2812B-100L-B-IP30
#define SAMPLE_RATE 48000 // matches the baked-in Dabo WAV samples 1:1 at rate=1.0

// Mirrors SlotSfx from ../src/slot_game.h (kept in sync by hand -- see
// propmaker_cues.h for why this isn't a single shared enum).
enum SlotSfx : uint8_t {
  SFX_NONE = 0,
  SFX_LOGIN = 1,
  SFX_LOGOUT = 2,
  SFX_CASHOUT_PROMPT = 3,
  SFX_REEL_TICK = 4,
  SFX_REEL_STOP = 5,
  SFX_WIN_TRIVIAL = 6,
  SFX_WIN_FACTION = 7,
  SFX_WIN_SECONDARY = 8,
  SFX_WIN_PRIMARY = 9,
  SFX_CHALLENGE_STEP = 10,
  SFX_ERROR = 11,
};

Adafruit_NeoPixel strip(NUM_LEDS, PIN_EXTERNAL_NEOPIXELS, NEO_GRB + NEO_KHZ800);
I2S i2s(OUTPUT);

// Queues raw cue bytes from the I2C IRQ for loop() to drain -- a single
// "pending cue" variable (the first cut of this firmware) silently coalesces
// bursts of reel ticks into whichever one loop() last saw.
#define CUE_QUEUE_LEN 32
static volatile uint8_t gCueQueue[CUE_QUEUE_LEN];
static volatile uint8_t gQueueHead = 0, gQueueTail = 0;

static void onI2CReceive(int numBytes) {
  (void)numBytes;
  while (Wire.available()) {
    uint8_t b = Wire.read();
    uint8_t next = (gQueueHead + 1) % CUE_QUEUE_LEN;
    if (next != gQueueTail) { // drop only if 32 cues are backed up at once
      gCueQueue[gQueueHead] = b;
      gQueueHead = next;
    }
  }
}

// ---- Polyphonic mixer: WAV sample voices + synth tone voices ----
// Ported from the same cue cases in docs/index.html's Web Audio engine, so
// the real hardware should sound like the browser sim. vol/rate/delay/gain
// numbers are starting points -- expect to retune them by ear once wired up.

// NUM_SAMPLE_VOICES must cover the largest single cue's layer count: primary
// jackpot schedules 8 pitched ticks + 6 "DABO!" layers = 14, all allocated
// eagerly at trigger time (a voice occupies its slot for its whole
// delay+duration window, not just while actually sounding), so a smaller
// pool silently dropped the later layers -- secondary's 4th "DABO!" layer
// and probably some of primary's too.
#define NUM_SAMPLE_VOICES 16
struct SampleVoice {
  const int16_t *data = nullptr;
  uint32_t len = 0;
  uint32_t playFrames = 0; // frames to play before stopping (<=len)
  double pos = 0;
  double step = 1.0;
  float vol = 0;
  int32_t delaySamples = 0;
  bool active = false;
};
static SampleVoice gSampleVoices[NUM_SAMPLE_VOICES];

#define NUM_TONE_VOICES 6
struct ToneVoice {
  double phase = 0;
  double freq = 0;
  double freqRatioPerSample = 1.0; // exponential glide toward an end frequency, applied once per sample
  uint32_t n = 0, total = 0, attackSamples = 0;
  float vol = 0, env = 0;
  int32_t delaySamples = 0;
  bool active = false;
};
static ToneVoice gToneVoices[NUM_TONE_VOICES];

// playFrames=0 means play the whole sample. delaySec delays the voice's
// start relative to "now" (the moment the cue was triggered).
static void scheduleSample(const int16_t *data, uint32_t len, float vol, float rate, float delaySec, uint32_t playFrames = 0) {
  for (int i = 0; i < NUM_SAMPLE_VOICES; i++) {
    if (gSampleVoices[i].active) continue;
    SampleVoice &v = gSampleVoices[i];
    v.data = data;
    v.len = len;
    v.playFrames = playFrames ? playFrames : len;
    v.pos = 0;
    v.step = rate;
    v.vol = vol;
    v.delaySamples = (int32_t)(delaySec * SAMPLE_RATE);
    v.active = true;
    return;
  }
  Serial.println("VOICE_DROP sample"); // pool exhausted -- see NUM_SAMPLE_VOICES comment above
}

// endFreq>0 glides freq->endFreq exponentially over durSec (approximates the
// Web Audio exponentialRampToValueAtTime calls in docs/index.html).
static void scheduleTone(float freq, float durSec, float vol, float delaySec, float endFreq = -1) {
  for (int i = 0; i < NUM_TONE_VOICES; i++) {
    if (gToneVoices[i].active) continue;
    ToneVoice &t = gToneVoices[i];
    t.phase = 0;
    t.freq = freq;
    t.total = (uint32_t)(durSec * SAMPLE_RATE);
    t.freqRatioPerSample = (endFreq > 0 && t.total > 0) ? pow((double)endFreq / freq, 1.0 / t.total) : 1.0;
    t.n = 0;
    uint32_t attackCap = SAMPLE_RATE * 3 / 1000; // ~3ms, same anti-click ramp as the first cut's playTone()
    t.attackSamples = (attackCap < t.total / 4) ? attackCap : t.total / 4;
    t.vol = vol;
    t.env = 0;
    t.delaySamples = (int32_t)(delaySec * SAMPLE_RATE);
    t.active = true;
    return;
  }
  Serial.println("VOICE_DROP tone");
}

// Tones are synthesized at unit amplitude, unlike the WAV samples which
// already encode their own loudness; TONE_GAIN roughly matches them to the
// sample voices' perceived level (no dynamics compressor here, so it's a
// rougher match than the Web Audio engine's -- expect to retune by ear).
#define TONE_GAIN 9000.0f

static int16_t mixNextSample() {
  float acc = 0;
  for (int i = 0; i < NUM_SAMPLE_VOICES; i++) {
    SampleVoice &v = gSampleVoices[i];
    if (!v.active) continue;
    if (v.delaySamples > 0) { v.delaySamples--; continue; }
    uint32_t idx = (uint32_t)v.pos;
    if (idx >= v.playFrames || idx >= v.len) { v.active = false; continue; }
    float s = v.data[idx];
    uint32_t remain = v.playFrames - idx; // short fade so a clipped playFrames doesn't click
    if (remain < 200) s *= (float)remain / 200.0f;
    acc += s * v.vol;
    v.pos += v.step;
  }
  for (int i = 0; i < NUM_TONE_VOICES; i++) {
    ToneVoice &t = gToneVoices[i];
    if (!t.active) continue;
    if (t.delaySamples > 0) { t.delaySamples--; continue; }
    if (t.n >= t.total) { t.active = false; continue; }
    if (t.n < t.attackSamples) t.env = (float)t.n / t.attackSamples;
    else t.env *= 0.9994f; // gentle decay toward 0, not an exact exponential match to the Web Audio ramp
    acc += sinf((float)t.phase) * t.vol * t.env * TONE_GAIN;
    t.phase += 2.0 * PI * t.freq / SAMPLE_RATE;
    if (t.phase > 2.0 * PI) t.phase -= 2.0 * PI;
    t.freq *= t.freqRatioPerSample;
    t.n++;
  }
  if (acc > 32000.0f) acc = 32000.0f;
  if (acc < -32000.0f) acc = -32000.0f;
  return (int16_t)acc;
}

// ---- Lights: one flash per cue, timed out without blocking ----
// strip.show() blocks for ~3ms on this 100-LED strip (measured: PIO transfer
// time scales with LED count, unavoidable). Reel ticks can fire faster than
// that across 3 reels early in a spin, so calling show() on every single
// tick stacked multiple 3ms blocks back-to-back and caused audible/visible
// lag right when tick density is highest. Only strip.fill()/clear() (cheap,
// just updates the in-RAM buffer) happen every cue; the actual show() is
// rate-limited so bursts of ticks coalesce into fewer physical refreshes.
static uint32_t gLightOffAtMs = 0;
static bool gLightOn = false;
static uint32_t gLastShowMs = 0;
#define MIN_SHOW_INTERVAL_MS 20

static void showThrottled(bool *didShow = nullptr) {
  uint32_t now = millis();
  if (now - gLastShowMs < MIN_SHOW_INTERVAL_MS) {
    if (didShow) *didShow = false;
    return; // next due flash/clear picks up the latest color
  }
  gLastShowMs = now;
  strip.show();
  if (didShow) *didShow = true;
}

static void flashLights(uint32_t color, uint32_t durMs) {
  strip.fill(color);
  showThrottled(); // best-effort; worst case the "on" color appears up to MIN_SHOW_INTERVAL_MS late
  gLightOffAtMs = millis() + durMs;
  gLightOn = true;
}

static void updateLights() {
  if (gLightOn && (int32_t)(millis() - gLightOffAtMs) >= 0) {
    strip.clear();
    bool didShow = false;
    showThrottled(&didShow);
    if (didShow) gLightOn = false; // else retry next loop -- don't get stuck lit if this show() was skipped
  }
}

// One light flash + sample/tone voices per cue -- see docs/index.html's
// triggerSfx() for the browser equivalent this is ported from.
static void triggerCue(uint8_t cue) {
  switch (cue) {
    case SFX_NONE:
      return; // boot ping only
    case SFX_LOGIN:
      scheduleTone(1046.5f, 0.065f, 0.32f, 0.0f);
      scheduleTone(1396.9f, 0.095f, 0.34f, 0.06f);
      flashLights(strip.Color(0, 160, 0), 170);
      break;
    case SFX_LOGOUT:
      scheduleTone(1318.5f, 0.07f, 0.30f, 0.0f);
      scheduleTone(880.0f, 0.14f, 0.32f, 0.065f);
      flashLights(strip.Color(0, 60, 160), 220);
      break;
    case SFX_CASHOUT_PROMPT:
      scheduleTone(987.77f, 0.055f, 0.27f, 0.0f);
      scheduleTone(1318.5f, 0.085f, 0.30f, 0.06f);
      flashLights(strip.Color(160, 110, 0), 150);
      break;
    case SFX_REEL_TICK: {
      float rate = 0.96f + (random(1000) / 1000.0f) * 0.08f;
      scheduleSample(dabo_peg_tick_2, DABO_PEG_TICK_2_LEN, 0.45f, rate, 0.0f);
      flashLights(strip.Color(30, 30, 30), 40);
      break;
    }
    case SFX_REEL_STOP:
      scheduleSample(dabo_peg_tick_2, DABO_PEG_TICK_2_LEN, 0.85f, 0.68f, 0.0f);
      scheduleTone(145.0f, 0.07f, 0.30f, 0.0f, 62.0f);
      flashLights(strip.Color(120, 120, 120), 90);
      break;
    case SFX_WIN_TRIVIAL:
      scheduleSample(dabo_end_cue_1, DABO_END_CUE_1_LEN, 0.80f, 1.0f, 0.0f);
      flashLights(strip.Color(160, 160, 0), 210);
      break;
    case SFX_WIN_FACTION:
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.90f, 1.0f, 0.0f);
      flashLights(strip.Color(0, 160, 160), 300);
      break;
    case SFX_WIN_SECONDARY: {
      static const float rates[] = {1.0f, 1.189f, 1.335f, 1.498f, 1.782f};
      for (int i = 0; i < 5; i++) scheduleSample(dabo_peg_tick_2, DABO_PEG_TICK_2_LEN, 0.58f, rates[i], i * 0.08f);
      // stuttering "d-d-" into double-voiced "DABO!"
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.65f, 1.00f, 0.44f, (uint32_t)(0.115f * SAMPLE_RATE));
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.72f, 1.06f, 0.54f, (uint32_t)(0.115f * SAMPLE_RATE));
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.85f, 1.00f, 0.64f);
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.72f, 1.2599f, 0.67f);
      flashLights(strip.Color(160, 0, 160), 420);
      break;
    }
    case SFX_WIN_PRIMARY: {
      static const float rates[] = {1.0f, 1.25f, 1.498f, 1.25f, 1.498f, 1.782f, 2.0f, 2.245f};
      for (int i = 0; i < 8; i++) scheduleSample(dabo_peg_tick_2, DABO_PEG_TICK_2_LEN, 0.60f, rates[i], i * 0.072f);
      // triple-stutter "d-d-d-" into triple-voiced chordal "DABO!"
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.65f, 1.000f, 0.62f, (uint32_t)(0.11f * SAMPLE_RATE));
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.72f, 1.122f, 0.71f, (uint32_t)(0.11f * SAMPLE_RATE));
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.78f, 1.2599f, 0.80f, (uint32_t)(0.11f * SAMPLE_RATE));
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.88f, 1.0000f, 0.90f);
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.72f, 1.2599f, 0.93f);
      scheduleSample(dabo_end_cue_2, DABO_END_CUE_2_LEN, 0.66f, 1.4983f, 0.96f);
      flashLights(strip.Color(200, 150, 0), 650);
      break;
    }
    case SFX_CHALLENGE_STEP:
      scheduleTone(1174.7f, 0.05f, 0.26f, 0.0f);
      flashLights(strip.Color(90, 0, 160), 70);
      break;
    case SFX_ERROR:
      scheduleTone(215.0f, 0.11f, 0.34f, 0.0f, 195.0f);
      scheduleTone(175.0f, 0.16f, 0.34f, 0.13f, 155.0f);
      flashLights(strip.Color(200, 0, 0), 300);
      break;
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("boot");

  pinMode(PIN_EXTERNAL_POWER, OUTPUT);
  digitalWrite(PIN_EXTERNAL_POWER, HIGH); // powers external NeoPixels + I2S amp
  delay(10);

  strip.begin();
  strip.setBrightness(80);
  strip.clear();
  strip.show();

  i2s.setBCLK(PIN_I2S_BIT_CLOCK);
  i2s.setDATA(PIN_I2S_DATA);
  i2s.setBitsPerSample(16);
  i2s.setBuffers(8, 256); // deeper DMA buffering so small per-loop writes don't underrun
  bool i2sOk = i2s.begin(SAMPLE_RATE);
  Serial.printf("i2s begin=%d\n", i2sOk);

  Wire.onReceive(onI2CReceive);
  Wire.begin(PROPMAKER_I2C_ADDR);

  Serial.println("Propmaker feather ready");
}

void loop() {
  // Drain every queued cue (not just the latest) before mixing, so a burst
  // of reel ticks doesn't get coalesced into one.
  while (gQueueTail != gQueueHead) {
    uint8_t cue = gCueQueue[gQueueTail];
    gQueueTail = (gQueueTail + 1) % CUE_QUEUE_LEN;
    Serial.printf("cue=%d\n", cue);
    triggerCue(cue);
  }
  // i2s.write16() blocks until DMA has room, which paces this loop to
  // real time; writing in small batches (vs. one blocking call per cue,
  // the first cut's approach) keeps cue latency down to ~1ms.
  for (int i = 0; i < 64; i++) {
    int16_t s = mixNextSample();
    i2s.write16(s, s);
  }
  updateLights();
}
