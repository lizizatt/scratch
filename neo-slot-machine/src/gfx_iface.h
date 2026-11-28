#pragma once
#include <stdint.h>

// Minimal drawing-surface abstraction. scene.cpp's drawing functions are
// written only against this interface, so they are literally the same code
// whether they end up drawing the real ESP32 LCD (via the Arduino_GFX
// adapter in main.cpp) or the PC-side native simulator's window (via the
// protocol-emitting adapter in sim/native_gfx.cpp) -- there's only one
// implementation of "what the screen looks like" to keep in sync.
class IGfx {
public:
  virtual ~IGfx() {}
  virtual void fillScreen(uint16_t color) = 0;
  virtual void setTextColor(uint16_t color) = 0;
  virtual void setTextSize(uint8_t size) = 0;
  virtual void setCursor(int16_t x, int16_t y) = 0;
  virtual void print(const char *s) = 0;
  virtual void drawCircle(int16_t x, int16_t y, int16_t r, uint16_t color) = 0;
  virtual void fillCircle(int16_t x, int16_t y, int16_t r, uint16_t color) = 0;
  virtual void drawFastHLine(int16_t x, int16_t y, int16_t w, uint16_t color) = 0;
  virtual void drawFastVLine(int16_t x, int16_t y, int16_t h, uint16_t color) = 0;
  virtual void fillRect(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t color) = 0;
};
