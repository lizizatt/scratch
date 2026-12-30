#include "scene.h"
#include <stdio.h>
#include <string.h>

// Mirrors the handful of Arduino_GFX_Library RGB565_* constants the scene
// drawing code uses (same RGB565() formula, same color values), so this
// file has no dependency on that library and compiles identically for the
// ESP32 firmware and the PC native simulator.
#define RGB565(r, g, b) (uint16_t)((((r) & 0xF8) << 8) | (((g) & 0xFC) << 3) | ((b) >> 3))
#define C_BLACK RGB565(0, 0, 0)
#define C_WHITE RGB565(248, 252, 248)
#define C_RED RGB565(248, 0, 0)
#define C_GREEN RGB565(0, 128, 0)
#define C_YELLOW RGB565(248, 252, 0)
#define C_CYAN RGB565(0, 252, 248)
#define C_MAGENTA RGB565(248, 0, 248)
#define C_ORANGE RGB565(248, 164, 0)
#define C_DARKGREY RGB565(168, 168, 168)

static const int LCD_W = 800, LCD_H = 480;

const int SCENE_CX = 400, SCENE_CY = 290, SCENE_R = 130;

bool sceneAdsOk = false, sceneNfcOk = false, scenePropmakerOk = false;
uint32_t sceneTapCount = 0;
bool sceneWipeArmed = false;

static char gLastError[128] = "";
static uint32_t gErrorUntil = 0;

static int clampi(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }
// Same int-math as Arduino's map() macro.
static int sceneMap(long x, long inMin, long inMax, long outMin, long outMax) {
  return (int)((x - inMin) * (outMax - outMin) / (inMax - inMin) + outMin);
}

void sceneDrawRing(IGfx *gfx) {
  gfx->drawCircle(SCENE_CX, SCENE_CY, SCENE_R, C_DARKGREY);
  gfx->drawFastHLine(SCENE_CX - SCENE_R, SCENE_CY, 2 * SCENE_R, C_DARKGREY);
  gfx->drawFastVLine(SCENE_CX, SCENE_CY - SCENE_R, 2 * SCENE_R, C_DARKGREY);
}

void sceneDrawStatusLine(IGfx *gfx, uint32_t nowMs) {
  gfx->fillRect(0, 400, LCD_W, 36, C_BLACK);
  gfx->setTextSize(2);
  gfx->setCursor(40, 408);
  if (gLastError[0] && nowMs < gErrorUntil) {
    gfx->setTextColor(C_RED);
    char buf[160];
    snprintf(buf, sizeof(buf), "ERROR: %s", gLastError);
    gfx->print(buf);
  } else if (sceneWipeArmed) {
    gfx->setTextColor(C_ORANGE);
    gfx->print("WIPE QUEUED: next tap resets counter to 0");
  } else {
    gfx->setTextColor(C_CYAN);
    char buf[48];
    snprintf(buf, sizeof(buf), "Tap count: %lu", (unsigned long)sceneTapCount);
    gfx->print(buf);
  }
}

void sceneSetError(IGfx *gfx, const char *msg, uint32_t nowMs) {
  strncpy(gLastError, msg, sizeof(gLastError) - 1);
  gLastError[sizeof(gLastError) - 1] = 0;
  gErrorUntil = nowMs + 5000;
  sceneDrawStatusLine(gfx, nowMs);
}

void sceneDrawClock(IGfx *gfx, uint32_t nowMs) {
  uint32_t s = nowMs / 1000;
  int hh = s / 3600, mm = (s / 60) % 60, ss = s % 60;
  gfx->fillRect(590, 15, 200, 26, C_BLACK);
  gfx->setTextColor(C_WHITE);
  gfx->setTextSize(2);
  gfx->setCursor(590, 20);
  char buf[32];
  snprintf(buf, sizeof(buf), "Uptime %02d:%02d:%02d", hh, mm, ss);
  gfx->print(buf);
}

void sceneDrawStatic(IGfx *gfx, uint32_t nowMs) {
  gfx->fillScreen(C_BLACK);
  gfx->setTextColor(C_YELLOW);
  gfx->setTextSize(6);
  gfx->setCursor(180, 20);
  gfx->print("Hello World");
  gfx->setTextSize(2);
  gfx->setTextColor(sceneNfcOk ? C_GREEN : C_RED);
  gfx->setCursor(40, 110);
  gfx->print(sceneNfcOk ? "PN532 OK" : "PN532 NOT FOUND");
  gfx->setTextColor(sceneAdsOk ? C_GREEN : C_RED);
  gfx->setCursor(40, 140);
  gfx->print(sceneAdsOk ? "ADS1115 OK" : "ADS1115 NOT FOUND");
  gfx->setTextColor(scenePropmakerOk ? C_GREEN : C_RED);
  gfx->setCursor(40, 170);
  gfx->print(scenePropmakerOk ? "PROPMAKER OK" : "PROPMAKER NOT FOUND");
  sceneDrawRing(gfx);
  sceneDrawStatusLine(gfx, nowMs);
  sceneDrawClock(gfx, nowMs);
}

void sceneDrawJoy(IGfx *gfx, int x, int y, bool pressed) {
  static int px = -1, py = -1;
  if (px >= 0) gfx->fillCircle(px, py, 14, C_BLACK);
  sceneDrawRing(gfx);
  px = SCENE_CX + clampi(sceneMap(x, 0, 26400, -SCENE_R, SCENE_R), -SCENE_R, SCENE_R);
  py = SCENE_CY + clampi(sceneMap(y, 0, 26400, -SCENE_R, SCENE_R), -SCENE_R, SCENE_R);
  gfx->fillCircle(px, py, 14, pressed ? C_RED : C_CYAN);

  gfx->fillRect(540, 250, 250, 60, C_BLACK);
  gfx->setTextColor(C_WHITE);
  gfx->setTextSize(2);
  gfx->setCursor(540, 250);
  char buf[32];
  snprintf(buf, sizeof(buf), "X:%5d Y:%5d", x, y);
  gfx->print(buf);
  gfx->setCursor(540, 280);
  snprintf(buf, sizeof(buf), "BTN: %s", pressed ? "DOWN" : "up");
  gfx->print(buf);
}

void sceneDrawUid(IGfx *gfx, const char *uid) {
  gfx->fillRect(0, 440, LCD_W, 40, C_BLACK);
  gfx->setTextColor(C_MAGENTA);
  gfx->setTextSize(3);
  gfx->setCursor(40, 445);
  char buf[96];
  snprintf(buf, sizeof(buf), "Tag UID: %s", uid);
  gfx->print(buf);
}
