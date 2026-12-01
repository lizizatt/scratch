// Host test harness that runs the exact same C++ slot_renderer (src/slot_renderer.cpp)
// compiled for the ESP32-S3, rendering 800x480 RGB565 frames and writing them as
// PPM images for side-by-side comparison against the WebGL mockup.
#include "../src/slot_renderer.h"
#include <cstdio>
#include <cstring>
#include <vector>

static void writePpm(const char *path, const uint16_t *fb) {
  FILE *f = fopen(path, "wb");
  if (!f) { fprintf(stderr, "Failed to open %s\n", path); return; }
  fprintf(f, "P6\n%d %d\n255\n", SLOT_W, SLOT_H);
  std::vector<uint8_t> row(SLOT_W * 3);
  for (int y = 0; y < SLOT_H; y++) {
    for (int x = 0; x < SLOT_W; x++) {
      uint16_t c = fb[y * SLOT_W + x];
      int r = (c >> 8) & 0xF8; r |= r >> 5;
      int g = (c >> 3) & 0xFC; g |= g >> 6;
      int b = (c << 3) & 0xF8; b |= b >> 5;
      row[x * 3 + 0] = (uint8_t)r;
      row[x * 3 + 1] = (uint8_t)g;
      row[x * 3 + 2] = (uint8_t)b;
    }
    fwrite(row.data(), 1, row.size(), f);
  }
  fclose(f);
}

static uint16_t rgb565(uint8_t r, uint8_t g, uint8_t b) {
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

int main(int argc, char **argv) {
  const char *outDir = argc > 1 ? argv[1] : ".";
  std::vector<uint16_t> fb(SLOT_W * SLOT_H);

  // 1) Idle frame
  {
    SlotRenderState st;
    slotInitDefaultState(st);
    st.heartbeatPhase = 0.14f; // peak of lub
    slotRenderFrame(st, fb.data(), 0);
    char path[512];
    snprintf(path, sizeof(path), "%s/fw_idle.ppm", outDir);
    writePpm(path, fb.data());
  }

  // 2) Logged-in Helix player frame
  {
    SlotRenderState st;
    slotInitDefaultState(st);
    st.showIdlePrompt = false;
    st.showHud = true;
    snprintf(st.playerName, sizeof(st.playerName), "KAI");
    st.nameColor565 = rgb565(0xFF, 0xBA, 0x01); // Helix gold
    st.bankPoints = 125;
    st.luckySpins = 2;
    st.potPoints = 50;
    st.luckyBlend = 1.0f;
    st.heartbeatPhase = 0.14f;
    st.showNotify = true;
    st.notifyItalic = true;
    st.notifyColor565 = rgb565(0xFF, 0xBA, 0x01);
    snprintf(st.notifyText, sizeof(st.notifyText), "Hello there, KAI");
    slotRenderFrame(st, fb.data(), 1000);
    char path[512];
    snprintf(path, sizeof(path), "%s/fw_playing.ppm", outDir);
    writePpm(path, fb.data());
  }

  // 3) Major Jackpot frame (3x Neotropolis aligned, gold flash + loot toast)
  {
    SlotRenderState st;
    slotInitDefaultState(st);
    st.showIdlePrompt = false;
    st.showHud = true;
    snprintf(st.playerName, sizeof(st.playerName), "VEX");
    st.nameColor565 = rgb565(0x02, 0xC2, 0x94); // Reboot teal
    st.bankPoints = 300;
    st.luckySpins = 3;
    st.potPoints = 1000;
    st.luckyBlend = 1.0f;
    st.heartbeatPhase = 0.14f;
    st.winFlash = 1.2f;
    st.winR = 255; st.winG = 215; st.winB = 75;
    st.winStrobe = true;
    st.winFxProgress = 0.25f;
    st.winFxIcon = ICON_NEOTROPOLIS;
    st.winFxScaleQ8 = 255;
    st.winFxMajor = true;
    st.strip[0][0] = ICON_NEOTROPOLIS;
    st.strip[1][0] = ICON_NEOTROPOLIS;
    st.strip[2][0] = ICON_NEOTROPOLIS;
    st.position[0] = 0.0f;
    st.position[1] = 0.0f;
    st.position[2] = 0.0f;
    st.showLoot = true;
    snprintf(st.lootMain, sizeof(st.lootMain), "+1000");
    snprintf(st.lootSub, sizeof(st.lootSub), "+3 LUCKY SPINS");
    slotRenderFrame(st, fb.data(), 2000);
    char path[512];
    snprintf(path, sizeof(path), "%s/fw_jackpot.ppm", outDir);
    writePpm(path, fb.data());
  }

  printf("Wrote fw_idle.ppm, fw_playing.ppm, fw_jackpot.ppm to %s\n", outDir);
  return 0;
}
