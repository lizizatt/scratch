#include "slot_renderer.h"
#include "generated/slot_assets.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#ifdef ESP32
#include <esp32-hal-psram.h>
#endif

static const uint16_t *gInternalsBg = SLOT_INTERNALS_BG;
static const uint8_t *gLightMask = SLOT_LIGHT_MASK;
static const uint16_t *gTilePals[SLOT_ICON_COUNT] = {
  SLOT_TILE_PAL_0, SLOT_TILE_PAL_1, SLOT_TILE_PAL_2, SLOT_TILE_PAL_3, SLOT_TILE_PAL_4
};
static const uint8_t *gTileIdxs[SLOT_ICON_COUNT] = {
  SLOT_TILE_IDX_0, SLOT_TILE_IDX_1, SLOT_TILE_IDX_2, SLOT_TILE_IDX_3, SLOT_TILE_IDX_4
};
static const ReelLutPixel *gReelLut[3] = { REEL_LUT_0, REEL_LUT_1, REEL_LUT_2 };
static const ReelRowSpan *gReelSpans[3] = { REEL_SPANS_0, REEL_SPANS_1, REEL_SPANS_2 };
static const FxSparsePixel *gFxFrames[SLOT_FX_FRAMES] = {
  SLOT_FX_FRAME_0, SLOT_FX_FRAME_1, SLOT_FX_FRAME_2, SLOT_FX_FRAME_3,
  SLOT_FX_FRAME_4, SLOT_FX_FRAME_5, SLOT_FX_FRAME_6, SLOT_FX_FRAME_7,
  SLOT_FX_FRAME_8, SLOT_FX_FRAME_9, SLOT_FX_FRAME_10, SLOT_FX_FRAME_11,
  SLOT_FX_FRAME_12, SLOT_FX_FRAME_13, SLOT_FX_FRAME_14, SLOT_FX_FRAME_15,
  SLOT_FX_FRAME_16, SLOT_FX_FRAME_17, SLOT_FX_FRAME_18, SLOT_FX_FRAME_19,
};
static const uint8_t *gFxIcons[SLOT_ICON_COUNT] = {
  SLOT_FX_ICON_0, SLOT_FX_ICON_1, SLOT_FX_ICON_2, SLOT_FX_ICON_3, SLOT_FX_ICON_4
};

void slotInitRendererCache() {
#ifdef ESP32
  auto psramCopy = [](const void *src, size_t bytes) -> const void * {
    void *dst = ps_malloc(bytes);
    if (!dst) return src;
    memcpy(dst, src, bytes);
    return dst;
  };
  auto sramCopy = [](const void *src, size_t bytes) -> const void * {
    void *dst = malloc(bytes);
    if (!dst) dst = ps_malloc(bytes);
    if (!dst) return src;
    memcpy(dst, src, bytes);
    return dst;
  };
  // Put all 5 128x128 paletted tiles (80 KB) + palettes (2.5 KB) + 400x240 light mask (96 KB) in SRAM!
  for (int i = 0; i < SLOT_ICON_COUNT; i++) {
    gTilePals[i] = (const uint16_t *)sramCopy(SLOT_TILE_PALS[i], sizeof(uint16_t) * 256);
    gTileIdxs[i] = (const uint8_t *)sramCopy(SLOT_TILE_IDXS[i], 128 * 128);
  }
  gLightMask = (const uint8_t *)sramCopy(SLOT_LIGHT_MASK, sizeof(SLOT_LIGHT_MASK));
  gInternalsBg = (const uint16_t *)psramCopy(SLOT_INTERNALS_BG, sizeof(SLOT_INTERNALS_BG));
  gReelLut[0] = (const ReelLutPixel *)psramCopy(REEL_LUT_0, sizeof(REEL_LUT_0));
  gReelLut[1] = (const ReelLutPixel *)psramCopy(REEL_LUT_1, sizeof(REEL_LUT_1));
  gReelLut[2] = (const ReelLutPixel *)psramCopy(REEL_LUT_2, sizeof(REEL_LUT_2));
  gReelSpans[0] = (const ReelRowSpan *)psramCopy(REEL_SPANS_0, sizeof(REEL_SPANS_0));
  gReelSpans[1] = (const ReelRowSpan *)psramCopy(REEL_SPANS_1, sizeof(REEL_SPANS_1));
  gReelSpans[2] = (const ReelRowSpan *)psramCopy(REEL_SPANS_2, sizeof(REEL_SPANS_2));
  for (int i = 0; i < SLOT_FX_FRAMES; i++) {
    gFxFrames[i] = (const FxSparsePixel *)psramCopy(SLOT_FX_PTRS[i], sizeof(FxSparsePixel) * SLOT_FX_COUNTS[i]);
  }
  for (int i = 0; i < SLOT_ICON_COUNT; i++) {
    gFxIcons[i] = (const uint8_t *)sramCopy(SLOT_FX_ICONS[i], SLOT_FX_ICON_W * SLOT_FX_ICON_H);
  }
#endif
}

static inline uint16_t pack565(int r, int g, int b) {
  if (r < 0) r = 0; else if (r > 255) r = 255;
  if (g < 0) g = 0; else if (g > 255) g = 255;
  if (b < 0) b = 0; else if (b > 255) b = 255;
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

static inline void unpack565(uint16_t c, int &r, int &g, int &b) {
  r = (c >> 8) & 0xF8;
  r |= r >> 5;
  g = (c >> 3) & 0xFC;
  g |= g >> 6;
  b = (c << 3) & 0xF8;
  b |= b >> 5;
}

static inline int clamp255(int v) {
  return v < 0 ? 0 : (v > 255 ? 255 : v);
}

void slotInitDefaultState(SlotRenderState &st) {
  memset(&st, 0, sizeof(st));
  // Deterministic attract strip matching the 5 icons
  static const uint8_t kDefaultStrip[SLOT_REELS][SLOT_STRIP_LEN] = {
    {ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_HELIX, ICON_NEOTROPOLIS, ICON_REBOOT, ICON_ENDLINE, ICON_RESISTANCE,
     ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_RESISTANCE, ICON_HELIX},
    {ICON_ENDLINE, ICON_HELIX, ICON_NEOTROPOLIS, ICON_RESISTANCE, ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_HELIX,
     ICON_REBOOT, ICON_ENDLINE, ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_RESISTANCE, ICON_HELIX, ICON_REBOOT},
    {ICON_REBOOT, ICON_ENDLINE, ICON_HELIX, ICON_REBOOT, ICON_ENDLINE, ICON_HELIX, ICON_RESISTANCE, ICON_REBOOT,
     ICON_ENDLINE, ICON_HELIX, ICON_REBOOT, ICON_NEOTROPOLIS, ICON_ENDLINE, ICON_HELIX, ICON_REBOOT, ICON_ENDLINE},
  };
  memcpy(st.strip, kDefaultStrip, sizeof(kDefaultStrip));
  st.position[0] = 0.0f;
  st.position[1] = 0.0f;
  st.position[2] = 0.0f;
  st.showIdlePrompt = true;
  st.winFxProgress = -1.0f;
  st.nameColor565 = 0xFFFF;
  st.notifyColor565 = 0xFFFF;
}

// ---- Software bitmap font & HUD helpers (2x2 retro pixel-matched, clip-aware for SRAM strip) ----
static inline void blendPixel1(uint16_t *buf, int bufH, int x, int y, int r, int g, int b, int alpha255) {
  if ((unsigned)x >= SLOT_W || (unsigned)y >= (unsigned)bufH || alpha255 <= 0) return;
  if (alpha255 >= 255) {
    buf[y * SLOT_W + x] = pack565(r, g, b);
    return;
  }
  int br, bg, bb;
  unpack565(buf[y * SLOT_W + x], br, bg, bb);
  int inv = 255 - alpha255;
  buf[y * SLOT_W + x] = pack565((br * inv + r * alpha255) >> 8,
                                (bg * inv + g * alpha255) >> 8,
                                (bb * inv + b * alpha255) >> 8);
}

static inline void blendPixel2x2(uint16_t *buf, int bufH, int x2, int y2, int r, int g, int b, int alpha255) {
  if (alpha255 <= 0) return;
  int px = x2 * 2, py = y2 * 2;
  if ((unsigned)px >= SLOT_W || (unsigned)(py + 1) >= (unsigned)bufH) {
    blendPixel1(buf, bufH, px, py, r, g, b, alpha255);
    blendPixel1(buf, bufH, px + 1, py, r, g, b, alpha255);
    blendPixel1(buf, bufH, px, py + 1, r, g, b, alpha255);
    blendPixel1(buf, bufH, px + 1, py + 1, r, g, b, alpha255);
    return;
  }
  uint16_t c;
  if (alpha255 >= 255) {
    c = pack565(r, g, b);
  } else {
    int br, bg, bb;
    unpack565(buf[py * SLOT_W + px], br, bg, bb);
    int inv = 255 - alpha255;
    c = pack565((br * inv + r * alpha255) >> 8,
                (bg * inv + g * alpha255) >> 8,
                (bb * inv + b * alpha255) >> 8);
  }
  uint32_t pair = (uint32_t)c | ((uint32_t)c << 16);
  *(uint32_t *)(buf + py * SLOT_W + px) = pair;
  *(uint32_t *)(buf + (py + 1) * SLOT_W + px) = pair;
}

static void fillRoundRectBlend(uint16_t *buf, int bufH, int yOff, int x, int y, int w, int h, int rad,
                               int r, int g, int b, int alpha255,
                               int brdR = -1, int brdG = 0, int brdB = 0, int brdAlpha = 0) {
  // Coordinates passed in 800x480 space; quantize to 400x240 2x2 blocks for retro HUD aesthetic
  int x2 = x >> 1, y2 = y >> 1, w2 = w >> 1, h2 = h >> 1, rad2 = std::max(1, rad >> 1);
  int yOff2 = yOff >> 1, bufH2 = (bufH + 1) >> 1;
  if (y + h <= yOff || y >= yOff + bufH) return;
  for (int yy = 0; yy < h2; yy++) {
    int py = (y2 + yy) - yOff2;
    if (py < 0 || py >= bufH2) continue;
    for (int xx = 0; xx < w2; xx++) {
      int px = x2 + xx;
      if ((unsigned)px >= (SLOT_W >> 1)) continue;
      int dx = 0, dy = 0;
      if (xx < rad2 && yy < rad2) { dx = rad2 - xx; dy = rad2 - yy; }
      else if (xx >= w2 - rad2 && yy < rad2) { dx = xx - (w2 - rad2 - 1); dy = rad2 - yy; }
      else if (xx < rad2 && yy >= h2 - rad2) { dx = rad2 - xx; dy = yy - (h2 - rad2 - 1); }
      else if (xx >= w2 - rad2 && yy >= h2 - rad2) { dx = xx - (w2 - rad2 - 1); dy = yy - (h2 - rad2 - 1); }
      int d2 = dx * dx + dy * dy;
      if (d2 > rad2 * rad2) continue;
      bool isBorder = (brdR >= 0) && (xx == 0 || xx == w2 - 1 || yy == 0 || yy == h2 - 1 || d2 >= (rad2 - 1) * (rad2 - 1));
      if (isBorder) {
        blendPixel2x2(buf, bufH, px, py, brdR, brdG, brdB, brdAlpha);
      } else {
        blendPixel2x2(buf, bufH, px, py, r, g, b, alpha255);
      }
    }
  }
}

static int measureText(const BitmapFont &font, const char *text) {
  int w = 0;
  for (const char *p = text; *p; p++) {
    unsigned char ch = (unsigned char)*p;
    if (ch == 1 || ch == 2 || ch == 3) { w += 18; continue; } // arrow / check glyph
    if (ch < 32 || ch > 126) ch = '?';
    w += font.glyphs[ch - 32].adv * 2; // 2x2 block scale
  }
  return w;
}

static void drawSpecialGlyph2x2(uint16_t *buf, int bufH, int yOff2, int cx2, int y2, uint8_t code,
                                int r, int g, int b, int alpha256) {
  int bufH2 = (bufH + 1) >> 1;
  int a = (255 * alpha256) >> 8;
  auto put = [&](int gx, int gy) {
    int py = gy - yOff2;
    if (py >= 0 && py < bufH2) blendPixel2x2(buf, bufH, gx, py, r, g, b, a);
  };
  if (code == 1) { // Up arrow ↑ (9x11 in 2x2 space)
    for (int row = 0; row < 4; row++) {
      for (int dx = -row; dx <= row; dx++) put(cx2 + 4 + dx, y2 + 1 + row);
    }
    for (int row = 4; row < 10; row++) {
      put(cx2 + 3, y2 + 1 + row);
      put(cx2 + 4, y2 + 1 + row);
      put(cx2 + 5, y2 + 1 + row);
    }
  } else if (code == 2) { // Down arrow ↓ (9x11 in 2x2 space)
    for (int row = 0; row < 6; row++) {
      put(cx2 + 3, y2 + 1 + row);
      put(cx2 + 4, y2 + 1 + row);
      put(cx2 + 5, y2 + 1 + row);
    }
    for (int row = 0; row < 4; row++) {
      int w = 3 - row;
      for (int dx = -w; dx <= w; dx++) put(cx2 + 4 + dx, y2 + 7 + row);
    }
  } else if (code == 3) { // Checkmark ✓
    put(cx2 + 1, y2 + 6); put(cx2 + 2, y2 + 7); put(cx2 + 3, y2 + 8);
    put(cx2 + 4, y2 + 7); put(cx2 + 5, y2 + 6); put(cx2 + 6, y2 + 5);
    put(cx2 + 7, y2 + 4);
  }
}

static void drawText(uint16_t *buf, int bufH, int yOff, const BitmapFont &font, int x, int y, const char *text,
                     int r, int g, int b, bool shadow = true, int shDx = 1, int shDy = 1, bool outline = false) {
  if (y + font.lineH * 2 + 10 <= yOff || y - 10 >= yOff + bufH) return;
  int cx2 = x >> 1;
  int y2 = y >> 1;
  int yOff2 = yOff >> 1;
  int bufH2 = (bufH + 1) >> 1;

  auto renderPass = [&](int ox, int oy, int pr, int pg, int pb, int alphaMul256) {
    int curX = cx2 + ox;
    for (const char *p = text; *p; p++) {
      unsigned char ch = (unsigned char)*p;
      if (ch == 1 || ch == 2 || ch == 3) {
        drawSpecialGlyph2x2(buf, bufH, yOff2, curX, y2 + oy, ch, pr, pg, pb, alphaMul256);
        curX += 9;
        continue;
      }
      if (ch < 32 || ch > 126) ch = '?';
      const BitmapGlyph &gl = font.glyphs[ch - 32];
      const uint8_t *src = font.bitmap + gl.offset;
      int gx0 = curX + gl.xoff;
      int gy0 = y2 + oy + gl.yoff - yOff2;
      for (int yy = 0; yy < gl.h; yy++) {
        int py = gy0 + yy;
        if (py < 0 || py >= bufH2) { src += (gl.w + 1) >> 1; continue; }
        for (int xx = 0; xx < gl.w; xx += 2) {
          uint8_t packed = *src++;
          int a0 = ((packed >> 4) * 17 * alphaMul256) >> 8;
          int a1 = ((packed & 0x0F) * 17 * alphaMul256) >> 8;
          if (a0 > 0) blendPixel2x2(buf, bufH, gx0 + xx, py, pr, pg, pb, a0);
          if (xx + 1 < gl.w && a1 > 0) blendPixel2x2(buf, bufH, gx0 + xx + 1, py, pr, pg, pb, a1);
        }
      }
      curX += gl.adv;
    }
  };

  if (shadow) {
    int sox = outline ? shDx * 2 : shDx;
    int soy = outline ? shDy * 2 : shDy;
    renderPass(sox, soy, 0, 0, 0, 210);
  }
  if (outline) {
    renderPass(-1,  0, 12, 34, 66, 250);
    renderPass( 1,  0, 12, 34, 66, 250);
    renderPass( 0, -1, 12, 34, 66, 250);
    renderPass( 0,  1, 12, 34, 66, 250);
  }
  renderPass(0, 0, r, g, b, 256);
}

static void renderHudStrip(const SlotRenderState &st, uint16_t *buf, int bufH, int yOff) {
  if (st.showIdlePrompt) {
    const char *msg = "TAP NEOBAND TO LOGIN";
    int tw = measureText(JB_BOLD_48, msg);
    int tx = (SLOT_W - tw) / 2;
    int ty = (SLOT_H - JB_BOLD_48.lineH * 2) / 2 - (st.idleSubtext[0] ? 16 : 0);
    drawText(buf, bufH, yOff, JB_BOLD_48, tx, ty, msg, 155, 216, 255, true, 0, 1, true);
    if (st.idleSubtext[0]) {
      int sw = measureText(JB_BOLD_16, st.idleSubtext);
      drawText(buf, bufH, yOff, JB_BOLD_16, (SLOT_W - sw) / 2, ty + JB_BOLD_48.lineH * 2 + 8, st.idleSubtext, 255, 211, 77, true, 0, -1, false);
    }
  }

  if (st.showHud) {
    int nr, ng, nb;
    unpack565(st.nameColor565, nr, ng, nb);
    char bankBuf[32], bankAddBuf[24], luckyBuf[32];
    snprintf(bankBuf, sizeof(bankBuf), "BANK: %d", (int)st.bankPoints);
    if (st.potPoints > 0) snprintf(bankAddBuf, sizeof(bankAddBuf), " +%d", (int)st.potPoints);
    else bankAddBuf[0] = 0;
    snprintf(luckyBuf, sizeof(luckyBuf), "LUCKY SPINS: %d", (int)st.luckySpins);
    int bankW = measureText(JB_BOLD_16, bankBuf);
    int w1 = measureText(JB_BOLD_16, st.playerName);
    int w2 = bankW + (bankAddBuf[0] ? measureText(JB_BOLD_16, bankAddBuf) : 0);
    int w3 = measureText(JB_BOLD_16, luckyBuf);
    int boxW = std::max({w1, w2, w3, 140}) + 28;
    // Top-left box: drop shadow points right & down (+4, +4) toward screen center
    fillRoundRectBlend(buf, bufH, yOff, 18, 18, boxW, 74, 10, 0, 0, 0, 145);
    fillRoundRectBlend(buf, bufH, yOff, 14, 14, boxW, 74, 10, 6, 8, 12, 224, 90, 125, 165, 115);
    drawText(buf, bufH, yOff, JB_BOLD_16, 28, 18, st.playerName, nr, ng, nb, false);
    drawText(buf, bufH, yOff, JB_BOLD_16, 28, 39, bankBuf, 232, 236, 244, false);
    if (bankAddBuf[0]) drawText(buf, bufH, yOff, JB_BOLD_16, 28 + bankW, 39, bankAddBuf, nr, ng, nb, false);
    drawText(buf, bufH, yOff, JB_BOLD_16, 28, 59, luckyBuf, 255, 211, 77, false);

    char potBuf[32];
    snprintf(potBuf, sizeof(potBuf), "POT: %d", (int)st.potPoints);
    int pw = measureText(JB_BOLD_16, potBuf) + 32;
    // Top-right box: drop shadow points left & down (-4, +4) toward screen center
    fillRoundRectBlend(buf, bufH, yOff, SLOT_W - pw - 18, 18, pw, 36, 10, 0, 0, 0, 145);
    fillRoundRectBlend(buf, bufH, yOff, SLOT_W - pw - 14, 14, pw, 36, 10, 6, 8, 12, 224, 255, 195, 70, 140);
    drawText(buf, bufH, yOff, JB_BOLD_16, SLOT_W - pw - 14 + 16, 21, potBuf, 255, 211, 77, false);

    // Right-edge transparent overlay hints: ▲ CA$H OUT (top) & SPIN ▼ (bottom)
    // Drop shadow points left & toward vertical center
    auto drawArrow2x2 = [&](int cx, int tipY, int dirY, int shX, int shY, int r, int g, int b) {
      int yOff2 = yOff >> 1, bufH2 = (bufH + 1) >> 1;
      int cx2 = cx >> 1, tipY2 = tipY >> 1;
      // Pass 1: drop shadow (drawn first so it never overwrites the arrow fill)
      for (int row = 0; row < 6; row++) {
        int py = tipY2 + row * dirY - yOff2 + shY;
        if (py < 0 || py >= bufH2) continue;
        for (int dx = -row; dx <= row; dx++) {
          blendPixel2x2(buf, bufH, cx2 + dx + shX, py, 0, 0, 0, 200);
        }
      }
      // Pass 2: crisp arrow fill
      for (int row = 0; row < 6; row++) {
        int py = tipY2 + row * dirY - yOff2;
        if (py < 0 || py >= bufH2) continue;
        for (int dx = -row; dx <= row; dx++) {
          blendPixel2x2(buf, bufH, cx2 + dx, py, r, g, b, 240);
        }
      }
    };
    auto drawVerticalLabel = [&](int cx, int startY, const char *txt, int shX, int shY, int r, int g, int b) {
      int cy = startY;
      for (const char *p = txt; *p; p++) {
        if (*p == ' ') { cy += 10; continue; }
        char ch[2] = {*p, 0};
        int cw = measureText(JB_BOLD_16, ch);
        drawText(buf, bufH, yOff, JB_BOLD_16, cx - cw / 2, cy, ch, r, g, b, true, shX, shY, false);
        cy += 18;
      }
    };
    drawArrow2x2(776, 70, 1, -1, 1, 255, 211, 77);
    drawVerticalLabel(776, 88, "CA$H OUT", -1, 1, 255, 211, 77);
    drawVerticalLabel(776, 360, "SPIN", -1, -1, 155, 216, 255);
    drawArrow2x2(776, 448, -1, -1, -1, 155, 216, 255);
  }

  if (st.showNotify && st.notifyText[0]) {
    const BitmapFont &nf = st.notifyItalic ? JB_ITALIC_15 : JB_BOLD_24;
    // Split on '\n' so multi-line prompts center each line cleanly
    const char *lines[4] = {nullptr, nullptr, nullptr, nullptr};
    int lens[4] = {0, 0, 0, 0};
    int nLines = 0;
    const char *cur = st.notifyText;
    while (*cur && nLines < 4) {
      const char *nl = strchr(cur, '\n');
      lines[nLines] = cur;
      lens[nLines] = nl ? (int)(nl - cur) : (int)strlen(cur);
      nLines++;
      if (!nl) break;
      cur = nl + 1;
    }
    int maxTw = 0;
    int lineW[4] = {0, 0, 0, 0};
    char tmpLine[128];
    for (int i = 0; i < nLines; i++) {
      int clen = std::min(lens[i], (int)sizeof(tmpLine) - 1);
      memcpy(tmpLine, lines[i], clen);
      tmpLine[clen] = 0;
      lineW[i] = measureText(nf, tmpLine);
      if (lineW[i] > maxTw) maxTw = lineW[i];
    }
    int lineStep = nf.lineH * 2 + 4;
    int bw = maxTw + 64;
    if (bw > SLOT_W - 40) bw = SLOT_W - 40;
    int bh = (nLines == 1) ? 64 : (26 + nLines * lineStep);
    int bx = (SLOT_W - bw) / 2;
    int by = (nLines > 1 && !st.showHud) ? 68 : 92;
    int nr, ng, nb;
    unpack565(st.notifyColor565, nr, ng, nb);
    // Top-center notification: drop shadow points down (+4) toward screen center
    fillRoundRectBlend(buf, bufH, yOff, bx, by + 4, bw, bh, 14, 0, 0, 0, 145);
    fillRoundRectBlend(buf, bufH, yOff, bx, by, bw, bh, 14, 8, 11, 16, 234, 110, 160, 210, 120);
    int startY = (nLines == 1) ? (by + (bh - nf.lineH * 2) / 2 - 2) : (by + 14);
    for (int i = 0; i < nLines; i++) {
      int clen = std::min(lens[i], (int)sizeof(tmpLine) - 1);
      memcpy(tmpLine, lines[i], clen);
      tmpLine[clen] = 0;
      drawText(buf, bufH, yOff, nf, (SLOT_W - lineW[i]) / 2, startY + i * lineStep, tmpLine, nr, ng, nb, false);
    }
  }

  if (st.showLoot && st.lootMain[0]) {
    int mw = measureText(JB_BOLD_24, st.lootMain);
    int sw = st.lootSub[0] ? measureText(JB_BOLD_16, st.lootSub) : 0;
    int bw = std::max(mw, sw) + 44;
    int bh = st.lootSub[0] ? 64 : 44;
    int bx = (SLOT_W - bw) / 2;
    int by = SLOT_H - bh - 26;
    // Bottom-center loot toast: drop shadow points up (-4) toward screen center
    fillRoundRectBlend(buf, bufH, yOff, bx, by - 4, bw, bh, 12, 0, 0, 0, 150);
    fillRoundRectBlend(buf, bufH, yOff, bx, by, bw, bh, 12, 22, 16, 6, 236, 255, 211, 77, 175);
    int mainY = st.lootSub[0] ? (by + 5) : (by + 7);
    drawText(buf, bufH, yOff, JB_BOLD_24, (SLOT_W - mw) / 2, mainY, st.lootMain, 255, 224, 102, true, 0, -1, false);
    if (st.lootSub[0]) {
      drawText(buf, bufH, yOff, JB_BOLD_16, (SLOT_W - sw) / 2, by + 35, st.lootSub, 255, 236, 168, false);
    }
  }
}

void slotRenderBand(const SlotRenderState &st, uint16_t *fb, uint32_t nowMs, int yBegin, int yEndBand) {
  float dLub = (st.heartbeatPhase - 0.14f) / 0.075f;
  float dDub = (st.heartbeatPhase - 0.31f) / 0.065f;
  float lub = expf(-(dLub * dLub));
  float dub = 0.65f * expf(-(dDub * dDub));
  float hb = lub > dub ? lub : dub;

  float innerR = 0.14f + (1.00f - 0.14f) * st.luckyBlend;
  float innerG = 0.62f + (0.78f - 0.62f) * st.luckyBlend;
  float innerB = 1.00f + (0.22f - 1.00f) * st.luckyBlend;
  float innerInt = (0.58f + (0.76f - 0.58f) * st.luckyBlend) * (0.86f + 0.28f * hb);

  if (st.winFlash > 0.0f) {
    float k = st.winFlash * 1.4f;
    if (k > 1.0f) k = 1.0f;
    float pulse = st.winStrobe ? (1.0f + 0.35f * sinf(nowMs * 0.024f)) : 1.0f;
    innerR += (st.winR / 255.0f - innerR) * k;
    innerG += (st.winG / 255.0f - innerG) * k;
    innerB += (st.winB / 255.0f - innerB) * k;
    innerInt += 1.25f * st.winFlash * pulse;
  }

  // Allow HDR internal light intensity (>255) so jackpot/secondary flashes flare
  // brightly through the Blender light mask just like WebGL.
  const int icR = std::max(0, (int)(innerR * innerInt * 255.0f));
  const int icG = std::max(0, (int)(innerG * innerInt * 255.0f));
  const int icB = std::max(0, (int)(innerB * innerInt * 255.0f));

  uint16_t rotX_u16[SLOT_REELS];
  for (int rIdx = 0; rIdx < SLOT_REELS; rIdx++) {
    rotX_u16[rIdx] = (uint16_t)((int32_t)lroundf((st.position[rIdx] + st.ticOffset[rIdx] + 0.5f) * 4096.0f));
  }

  // Render 3D scene at 320x192 in 4-line SRAM strips (4 * 2.5 = 10 native rows = 16 KB),
  // expand 2.5x to exact 800x480 inside sStripOut, composite HUD in SRAM, and burst-copy to fb.
  static constexpr int STRIP_H = 4;
  static constexpr int OUT_STRIP_H = 10;
  static uint16_t sStrip3D0[STRIP_H * SLOT_3D_W];
  static uint16_t sStrip3D1[STRIP_H * SLOT_3D_W];
  static uint16_t sStripOut0[OUT_STRIP_H * SLOT_W];
  static uint16_t sStripOut1[OUT_STRIP_H * SLOT_W];
  uint16_t *strip3D = (yBegin == 0) ? sStrip3D0 : sStrip3D1;
  uint16_t *stripOut = (yBegin == 0) ? sStripOut0 : sStripOut1;

  const int y3dBegin = (yBegin * 2) / 5;
  const int y3dEnd = (yEndBand * 2) / 5;

  // Locate starting 160x96 3B FX pixel once per band
  const FxSparsePixel *fxArr = nullptr;
  int fxCnt = 0, fxCursor = 0;
  int fxMidPulse = 0, fxOutPulse = 0;
  if (st.winFxProgress >= 0.0f && st.winFxProgress < 1.0f) {
    float p = st.winFxProgress;
    if (st.winFxFull) {
      int fIdx = (int)(p * SLOT_FX_FRAMES);
      if (fIdx < 0) fIdx = 0;
      if (fIdx >= SLOT_FX_FRAMES) fIdx = SLOT_FX_FRAMES - 1;
      fxArr = gFxFrames[fIdx];
      fxCnt = SLOT_FX_COUNTS[fIdx];
      const uint16_t startIdx = (uint16_t)((y3dBegin >> 1) * SLOT_FX_W);
      int lo = 0, hi = fxCnt;
      while (lo < hi) {
        int mid = (lo + hi) >> 1;
        if (fxArr[mid].idx160 < startIdx) lo = mid + 1;
        else hi = mid;
      }
      fxCursor = lo;
    }

    auto reelPulseQ8 = [&](float t0, float t1) -> int {
      float lp = (p - t0) / (t1 - t0);
      if (lp <= 0.0f || lp >= 1.0f) return 0;
      float s = sinf(lp * 3.1415926f);
      return (int)(s * st.winFxScaleQ8);
    };
    fxMidPulse = reelPulseQ8(0.04f, 0.54f);
    fxOutPulse = reelPulseQ8(0.28f, 0.84f);
  }
  const int fxScale = st.winFxScaleQ8 ? st.winFxScaleQ8 : 255;
  const int coreR = (int)st.winR + (((255 - (int)st.winR) * 90) >> 8);
  const int coreG = (int)st.winG + (((255 - (int)st.winG) * 90) >> 8);
  const int coreB = (int)st.winB + (((255 - (int)st.winB) * 90) >> 8);
  const int fxPalR[2] = { (coreR * fxScale) >> 8, ((int)st.winR * fxScale) >> 8 };
  const int fxPalG[2] = { (coreG * fxScale) >> 8, ((int)st.winG * fxScale) >> 8 };
  const int fxPalB[2] = { (coreB * fxScale) >> 8, ((int)st.winB * fxScale) >> 8 };

  for (int y0 = y3dBegin; y0 < y3dEnd; y0 += STRIP_H) {
    int curH = std::min(STRIP_H, y3dEnd - y0);
    memcpy(strip3D, gInternalsBg + y0 * SLOT_3D_W, sizeof(uint16_t) * curH * SLOT_3D_W);

    for (int rIdx = 0; rIdx < SLOT_REELS; rIdx++) {
      const ReelLutBox &box = REEL_LUTS[rIdx];
      int yStart = std::max(y0, (int)box.y0);
      int yEnd = std::min(y0 + curH, (int)(box.y0 + box.h));
      if (yStart >= yEnd) continue;

      const uint16_t rx = rotX_u16[rIdx];
      const uint8_t *strip = st.strip[rIdx];
      const ReelLutPixel *lut = gReelLut[rIdx];
      const ReelRowSpan *spans = gReelSpans[rIdx];

      for (int y = yStart; y < yEnd; y++) {
        const ReelRowSpan &sp = spans[y - box.y0];
        if (sp.w == 0) continue;
        uint16_t *dst = strip3D + (y - y0) * SLOT_3D_W + sp.x0;
        const ReelLutPixel *src = lut + sp.offset;

        for (int i = 0; i < sp.w; i++) {
          const ReelLutPixel &p = src[i];
          const uint8_t ls = p.light_spec;
          const int light5 = ls & 31;
          if (light5 == 0 && p.theta == 0 && p.u_rim == 0) continue;

          const uint16_t v_u16 = (uint16_t)(p.theta + rx);
          const int spec = (ls >> 5) * 8;
          int r, g, b;
          if (p.u_rim & 0x80) {
            const int sinVal = SLOT_SIN_LUT[(v_u16 >> 8) & 255];
            const int grain = 209 + ((sinVal * 46) >> 8);
            const int br = (61 * grain) >> 8;
            const int bg = (71 * grain) >> 8;
            const int bb = (87 * grain) >> 8;
            r = ((br * light5 * 23) >> 9) + spec + ((br * icR * 90) >> 16);
            g = ((bg * light5 * 23) >> 9) + spec + ((bg * icG * 90) >> 16);
            b = ((bb * light5 * 23) >> 9) + spec + ((bb * icB * 90) >> 16);
          } else {
            const uint8_t slot = (uint8_t)((v_u16 >> 12) & 15);
            const uint8_t v_tile = (uint8_t)((v_u16 >> 5) & 127);
            const uint8_t icon = strip[slot];
            const uint8_t pidx = gTileIdxs[icon][((uint16_t)v_tile << 7) | (p.u_rim & 0x7F)];
            const uint16_t tex = gTilePals[icon][pidx];
            int tr, tg, tb;
            unpack565(tex, tr, tg, tb);
            const int mul = light5 * 23;
            // Suppress specular on the dark piano-black well so it never forms a grey cloud
            const int lum = tr + tg + tb;
            const int s = (lum < 72) ? 0 : spec;
            r = ((tr * mul) >> 9) + s;
            g = ((tg * mul) >> 9) + s;
            b = ((tb * mul) >> 9) + s;
          }
          dst[i] = pack565(r, g, b);
        }
      }
    }

    // Additive Blender light-leak mask (4 pixels at a time in SRAM)
    const uint8_t *lm = gLightMask + y0 * SLOT_3D_W;
    const uint32_t *m32 = (const uint32_t *)lm;
    const int n4 = (curH * SLOT_3D_W) >> 2;
    for (int i4 = 0; i4 < n4; i4++) {
      if (m32[i4] == 0) continue;
      int base = i4 << 2;
      for (int k = 0; k < 4; k++) {
        uint8_t m = lm[base + k];
        if (m == 0) continue;
        int br, bg, bb;
        unpack565(strip3D[base + k], br, bg, bb);
        br += (m * icR) >> 8;
        bg += (m * icG) >> 8;
        bb += (m * icB) >> 8;
        strip3D[base + k] = pack565(br, bg, bb);
      }
    }

    // Pre-rendered 3B celebration FX (160x96 smooth gradient ring + sweeping curtains + reel spotlights)
    if (fxArr) {
      const int fyMax = (y0 + curH + 1) >> 1;
      const uint16_t idxMax = (uint16_t)(fyMax * SLOT_FX_W);
      while (fxCursor < fxCnt && fxArr[fxCursor].idx160 < idxMax) {
        const FxSparsePixel &fp = fxArr[fxCursor++];
        int fy = fp.idx160 / SLOT_FX_W;
        int fx = fp.idx160 - fy * SLOT_FX_W;
        int kd = fp.kind & 1;
        int ar = (fxPalR[kd] * fp.val) >> 8;
        int ag = (fxPalG[kd] * fp.val) >> 8;
        int ab = (fxPalB[kd] * fp.val) >> 8;
        int y3a = fy * 2, x3a = fx * 2;
        for (int oy = 0; oy < 2; oy++) {
          int sy = (y3a + oy) - y0;
          if ((unsigned)sy >= (unsigned)curH) continue;
          int base = sy * SLOT_3D_W + x3a;
          for (int ox = 0; ox < 2; ox++) {
            int br, bg, bb;
            unpack565(strip3D[base + ox], br, bg, bb);
            strip3D[base + ox] = pack565(br + ar, bg + ag, bb + ab);
          }
        }
      }
    }

    // Center-then-outer winning icon bloom (44x28 centered at y=96, x=64/160/256)
    if ((fxMidPulse > 0 || fxOutPulse > 0) && st.winFxIcon < SLOT_ICON_COUNT) {
      const uint8_t *imask = gFxIcons[st.winFxIcon];
      static constexpr int IY0 = (SLOT_3D_H - SLOT_FX_ICON_H) / 2;
      for (int sy = 0; sy < curH; sy++) {
        int iy = (y0 + sy) - IY0;
        if ((unsigned)iy >= SLOT_FX_ICON_H) continue;
        const uint8_t *mrow = imask + iy * SLOT_FX_ICON_W;
        auto blitIcon = [&](int cx3d, int pulseQ8) {
          if (pulseQ8 <= 4) return;
          int ix0 = cx3d - SLOT_FX_ICON_W / 2;
          uint16_t *dst = strip3D + sy * SLOT_3D_W + ix0;
          for (int ix = 0; ix < SLOT_FX_ICON_W; ix++) {
            int a = (mrow[ix] * pulseQ8) >> 8;
            if (a < 8) continue;
            int br, bg, bb;
            unpack565(dst[ix], br, bg, bb);
            dst[ix] = pack565(br + ((fxPalR[0] * a) >> 8),
                              bg + ((fxPalG[0] * a) >> 8),
                              bb + ((fxPalB[0] * a) >> 8));
          }
        };
        blitIcon(160, fxMidPulse);
        blitIcon(64, fxOutPulse);
        blitIcon(256, fxOutPulse);
      }
    }

    // Soft pulsing golden edge-glow in Lucky Mode (edge-only scan skips 88% of interior pixels)
    if (st.luckyBlend > 0.05f) {
      float glowPulse = st.luckyBlend * (0.62f + 0.48f * hb);
      int maxG = (int)(glowPulse * 145.0f);
      static constexpr int EX = 14;
      static constexpr int EY = 10;
      for (int sy = 0; sy < curH; sy++) {
        int gy = y0 + sy;
        int vy = 0;
        if (gy < EY) vy = ((EY - gy) * 255) / EY;
        else if (gy >= SLOT_3D_H - EY) vy = ((gy - (SLOT_3D_H - EY - 1)) * 255) / EY;
        auto applyEdge = [&](int px) {
          int vx = 0;
          if (px < EX) vx = ((EX - px) * 255) / EX;
          else if (px >= SLOT_3D_W - EX) vx = ((px - (SLOT_3D_W - EX - 1)) * 255) / EX;
          int v = std::max(vx, vy);
          if (v <= 0) return;
          int fall = (v * v) >> 8;
          int addI = (fall * maxG) >> 8;
          if (addI < 2) return;
          int idx = sy * SLOT_3D_W + px;
          int br, bg, bb;
          unpack565(strip3D[idx], br, bg, bb);
          strip3D[idx] = pack565(br + addI, bg + ((addI * 195) >> 8), bb + ((addI * 45) >> 8));
        };
        if (vy > 0) {
          for (int px = 0; px < SLOT_3D_W; px++) applyEdge(px);
        } else {
          for (int px = 0; px < EX; px++) applyEdge(px);
          for (int px = SLOT_3D_W - EX; px < SLOT_3D_W; px++) applyEdge(px);
        }
      }
    }

    // Fast 2.5x expand (2x2 3D -> 5x5 native 800x480) with 50/50 center blend
    auto avg565 = [](uint16_t a, uint16_t b) -> uint16_t {
      return (uint16_t)((((uint32_t)a & 0xF7DEu) + ((uint32_t)b & 0xF7DEu)) >> 1);
    };
    const int outH = (curH * 5) / 2;
    for (int py = 0; py < curH; py += 2) {
      const uint16_t *s0 = strip3D + py * SLOT_3D_W;
      const uint16_t *s1 = (py + 1 < curH) ? (s0 + SLOT_3D_W) : s0;
      const int dyBase = (py * 5) / 2;
      uint16_t *d0 = stripOut + (dyBase + 0) * SLOT_W;
      uint16_t *d1 = stripOut + (dyBase + 1) * SLOT_W;
      uint16_t *d2 = stripOut + (dyBase + 2) * SLOT_W;
      uint16_t *d3 = stripOut + (dyBase + 3) * SLOT_W;
      uint16_t *d4 = stripOut + (dyBase + 4) * SLOT_W;
      for (int px = 0; px < SLOT_3D_W; px += 2) {
        uint16_t a0 = s0[px], b0 = s0[px + 1];
        uint16_t a1 = s1[px], b1 = s1[px + 1];
        uint16_t m0 = avg565(a0, b0);
        uint16_t m1 = avg565(a1, b1);
        uint16_t ma = avg565(a0, a1);
        uint16_t mb = avg565(b0, b1);
        uint16_t mc = avg565(m0, m1);
        int dx = (px * 5) / 2;
        d0[dx] = a0; d0[dx + 1] = a0; d0[dx + 2] = m0; d0[dx + 3] = b0; d0[dx + 4] = b0;
        d1[dx] = a0; d1[dx + 1] = a0; d1[dx + 2] = m0; d1[dx + 3] = b0; d1[dx + 4] = b0;
        d2[dx] = ma; d2[dx + 1] = ma; d2[dx + 2] = mc; d2[dx + 3] = mb; d2[dx + 4] = mb;
        d3[dx] = a1; d3[dx + 1] = a1; d3[dx + 2] = m1; d3[dx + 3] = b1; d3[dx + 4] = b1;
        d4[dx] = a1; d4[dx + 1] = a1; d4[dx + 2] = m1; d4[dx + 3] = b1; d4[dx + 4] = b1;
      }
    }

    // Composite native 800x480 HUD inside SRAM BEFORE writing to fb (zero flicker!)
    const int outY0 = (y0 * 5) / 2;
    renderHudStrip(st, stripOut, outH, outY0);
    memcpy(fb + outY0 * SLOT_W, stripOut, sizeof(uint16_t) * outH * SLOT_W);
  }
}

void slotRenderHud(const SlotRenderState &st, uint16_t *fb) {
  (void)st;
  (void)fb;
}

void slotRenderFrame(const SlotRenderState &st, uint16_t *fb, uint32_t nowMs) {
  slotRenderBand(st, fb, nowMs, 0, SLOT_H);
}
