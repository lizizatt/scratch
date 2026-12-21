// WebAssembly (Emscripten) bridge for running the literal ESP32-S3 firmware
// (src/slot_game.cpp + src/slot_renderer.cpp) in a browser on GitHub Pages.
#include "../src/slot_game.h"
#include "../src/slot_renderer.h"
#include <cstdio>
#include <cstring>

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define WASM_EXPORT extern "C" EMSCRIPTEN_KEEPALIVE
#else
#define WASM_EXPORT extern "C"
#endif

struct MockBandEntry {
  const char *id;
  uint8_t uid[4];
  const char *name;
  SlotCorp corp;
  uint32_t bankPoints;
  uint32_t luckySpins;
};

static MockBandEntry gMockBands[5] = {
  {"alice",   {0xA1, 0x01, 0x00, 0x01}, "Alice", CORP_HELIX,   0, 0},
  {"bram",    {0xB2, 0x02, 0x00, 0x02}, "Bram",  CORP_REBOOT,  0, 0},
  {"cass",    {0xC3, 0x03, 0x00, 0x03}, "Cass",  CORP_ENDLINE, 0, 0},
  {"drift",   {0xD4, 0x04, 0x00, 0x04}, "Drift", CORP_NONE,    0, 0},
  {"unknown", {0xE5, 0x05, 0x00, 0x05}, "???",   CORP_NONE,    0, 0},
};

class WasmMockTag : public ITag {
  MockBandEntry *entry_ = nullptr;
  uint8_t blk252_[16] = {0};
public:
  void setEntry(MockBandEntry *e) {
    entry_ = e;
    memset(blk252_, 0, sizeof(blk252_));
  }
  bool authenticateBlock(int block) override { return entry_ != nullptr && block == 252; }
  bool readBlock(int block, uint8_t out[16]) override {
    if (block != 252) return false;
    memcpy(out, blk252_, 16);
    return true;
  }
  bool writeBlock(int block, const uint8_t data[16]) override {
    if (!entry_ || block != 252) return false;
    memcpy(blk252_, data, 16);
    if (data[0] == 'D' && data[1] == 'A' && data[2] == 'M' && data[3] == 'E') {
      entry_->bankPoints = (uint32_t)data[4] | ((uint32_t)data[5] << 8) | ((uint32_t)data[6] << 16) | ((uint32_t)data[7] << 24);
      entry_->luckySpins = (uint32_t)data[8] | ((uint32_t)data[9] << 8) | ((uint32_t)data[10] << 16) | ((uint32_t)data[11] << 24);
    }
    return true;
  }
};

static SlotGame gGame;
static WasmMockTag gTag;
static uint32_t gLastNowMs = 0;
static uint16_t gFb565[SLOT_W * SLOT_H];
static uint32_t gFbRgba[SLOT_W * SLOT_H];

WASM_EXPORT void wasm_init(uint32_t nowMs) {
  gLastNowMs = nowMs;
  gGame.init(nowMs);
}

WASM_EXPORT void wasm_tick(uint32_t nowMs, uint32_t dtMs) {
  gLastNowMs = nowMs;
  gGame.tick(nowMs, dtMs);
}

WASM_EXPORT uint32_t *wasm_render(uint32_t nowMs) {
  slotRenderFrame(gGame.renderState(), gFb565, nowMs);
  const int total = SLOT_W * SLOT_H;
  for (int i = 0; i < total; i++) {
    uint16_t c = gFb565[i];
    uint32_t r = (c >> 8) & 0xF8; r |= r >> 5;
    uint32_t g = (c >> 3) & 0xFC; g |= g >> 6;
    uint32_t b = (c << 3) & 0xF8; b |= b >> 5;
    // Little-endian RGBA (0xAABBGGRR) for HTML5 Canvas ImageData
    gFbRgba[i] = 0xFF000000u | (b << 16) | (g << 8) | r;
  }
  return gFbRgba;
}

WASM_EXPORT void wasm_tap_band(int idx) {
  if (idx < 0 || idx >= 5) return;
  MockBandEntry &e = gMockBands[idx];
  BandInfo band;
  memset(&band, 0, sizeof(band));
  memcpy(band.uid, e.uid, 4);
  band.uidLen = 4;
  snprintf(band.name, sizeof(band.name), "%s", e.name);
  band.corp = e.corp;
  band.bankPoints = e.bankPoints;
  band.luckySpins = e.luckySpins;
  band.dmeValid = true;
  gTag.setEntry(&e);
  gGame.onBandTapped(band, &gTag, gLastNowMs);
}

WASM_EXPORT void wasm_joy(int dir, int btnEdge) {
  JoyDir jd = JOY_NONE;
  if (dir == 1) jd = JOY_UP;
  else if (dir == 2) jd = JOY_DOWN;
  gGame.onJoystick(jd, btnEdge != 0, gLastNowMs);
}

WASM_EXPORT void wasm_write_fail(int enabled) {
  gGame.setWriteFail(enabled != 0);
}

WASM_EXPORT void wasm_wipe_all() {
  for (auto &e : gMockBands) {
    e.bankPoints = 0;
    e.luckySpins = 0;
  }
}

WASM_EXPORT void wasm_grant_lucky() {
  gGame.grantLucky(1);
}

WASM_EXPORT void wasm_force_jackpot() {
  gGame.forceSpin(ICON_NEOTROPOLIS, gLastNowMs);
}

WASM_EXPORT void wasm_force_secondary() {
  gGame.forceSpin(ICON_RESISTANCE, gLastNowMs);
}

WASM_EXPORT void wasm_force_faction() {
  gGame.forceFactionMatch(gLastNowMs);
}

WASM_EXPORT void wasm_force_nonfaction() {
  gGame.forceNonFactionMatch(gLastNowMs);
}

WASM_EXPORT int wasm_app_state() {
  return (int)gGame.appState();
}

WASM_EXPORT int wasm_pop_sfx() {
  return (int)gGame.popSfx();
}
