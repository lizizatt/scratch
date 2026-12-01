#pragma once
#include <stdint.h>

#define SLOT_W 800
#define SLOT_H 480
#define SLOT_REELS 3
#define SLOT_STRIP_LEN 16
#define SLOT_ICON_COUNT 5

enum SlotIcon : uint8_t {
  ICON_HELIX = 0,
  ICON_REBOOT = 1,
  ICON_ENDLINE = 2,
  ICON_NEOTROPOLIS = 3,
  ICON_RESISTANCE = 4,
};

struct SlotRenderState {
  uint8_t strip[SLOT_REELS][SLOT_STRIP_LEN];
  float position[SLOT_REELS];
  float ticOffset[SLOT_REELS];

  float winFlash;
  uint8_t winR, winG, winB;
  bool winStrobe;
  float winFxProgress; // 0.0..1.0 while 3B celebration plays, < 0 when idle
  uint8_t winFxIcon;   // winning SlotIcon (0..4)
  uint8_t winFxScaleQ8;// 255=major, 214=secondary, 192=faction, 165=nonfaction
  bool winFxFull;      // true = ring + sweeping curtains + icon bloom; false = icon bloom only
  float luckyBlend;
  float heartbeatPhase;

  bool showIdlePrompt;
  char idleSubtext[96];

  bool showHud;
  char playerName[32];
  uint16_t nameColor565;
  int32_t bankPoints;
  int32_t luckySpins;
  int32_t potPoints;

  bool showNotify;
  char notifyText[160];
  bool notifyItalic;
  uint16_t notifyColor565;

  bool showLoot;
  char lootMain[32];
  char lootSub[48];
};

// Initializes default strip/state values.
void slotInitDefaultState(SlotRenderState &st);

// Optional: copies Flash-resident assets into fast OPI PSRAM / internal SRAM on ESP32-S3.
void slotInitRendererCache();

// Renders a horizontal band [yBegin, yEnd) (multiples of 16) of the 3D scene at native 800x480.
void slotRenderBand(const SlotRenderState &st, uint16_t *fb, uint32_t nowMs, int yBegin, int yEnd);

// Draws the 800x480 JetBrains Mono HUD and notifications onto fb.
void slotRenderHud(const SlotRenderState &st, uint16_t *fb);

// Renders a full 800x480 RGB565 frame into fb (must hold 800*480 uint16_t pixels).
// Uses the exact same C++ code on both ESP32-S3 and the Windows host test harness.
void slotRenderFrame(const SlotRenderState &st, uint16_t *fb, uint32_t nowMs);
