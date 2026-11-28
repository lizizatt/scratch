#pragma once
#include "../src/gfx_iface.h"
#include <stdio.h>

// Emits one line per draw call on stdout, in the exact drawing order
// scene.cpp issues them, so an external renderer (tools/virtual_joystick.py)
// can reproduce the identical screen without re-implementing any drawing
// logic itself. Colors are passed through as the raw RGB565 value scene.cpp
// used (same constants as the real LCD) -- the renderer converts to RGB.
//
// Protocol (fields space-separated, one call per line):
//   GFXFILL <rgb565>
//   GFXCOLOR <rgb565>
//   GFXSIZE <n>
//   GFXCURSOR <x> <y>
//   GFXTEXT <text>              (rest of line, may contain spaces)
//   GFXCIRCLE <x> <y> <r> <rgb565> <filled 0|1>
//   GFXHLINE <x> <y> <w> <rgb565>
//   GFXVLINE <x> <y> <h> <rgb565>
//   GFXRECT <x> <y> <w> <h> <rgb565>
// A "GFXFRAME" line is printed by sim_main.cpp after each batch of scene
// calls so the renderer knows when to flip/redraw.
class NativeGfx : public IGfx {
public:
  void fillScreen(uint16_t c) override { printf("GFXFILL %u\n", c); }
  void setTextColor(uint16_t c) override { printf("GFXCOLOR %u\n", c); }
  void setTextSize(uint8_t s) override { printf("GFXSIZE %u\n", s); }
  void setCursor(int16_t x, int16_t y) override { printf("GFXCURSOR %d %d\n", x, y); }
  void print(const char *s) override { printf("GFXTEXT %s\n", s); }
  void drawCircle(int16_t x, int16_t y, int16_t r, uint16_t c) override {
    printf("GFXCIRCLE %d %d %d %u 0\n", x, y, r, c);
  }
  void fillCircle(int16_t x, int16_t y, int16_t r, uint16_t c) override {
    printf("GFXCIRCLE %d %d %d %u 1\n", x, y, r, c);
  }
  void drawFastHLine(int16_t x, int16_t y, int16_t w, uint16_t c) override {
    printf("GFXHLINE %d %d %d %u\n", x, y, w, c);
  }
  void drawFastVLine(int16_t x, int16_t y, int16_t h, uint16_t c) override {
    printf("GFXVLINE %d %d %d %u\n", x, y, h, c);
  }
  void fillRect(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t c) override {
    printf("GFXRECT %d %d %d %d %u\n", x, y, w, h, c);
  }
};
