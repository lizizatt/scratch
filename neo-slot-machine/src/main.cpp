#include <Arduino.h>
#include <Wire.h>
#include <Arduino_GFX_Library.h>
#include <Adafruit_ADS1X15.h>
#include <Adafruit_PN532.h>
#include "pins.h"
#include "gfx_iface.h"
#include "tag_iface.h"
#include "scene.h"
#include "writelib.h"
#include "slot_renderer.h"
#include "slot_game.h"

static uint16_t *gFrameBuf = nullptr;
static SlotGame gSlotGame;

Arduino_ESP32RGBPanel *rgbpanel = new Arduino_ESP32RGBPanel(
    5 /* DE */, 3 /* VSYNC */, 46 /* HSYNC */, 7 /* PCLK */,
    1 /* R0 */, 2 /* R1 */, 42 /* R2 */, 41 /* R3 */, 40 /* R4 */,
    39 /* G0 */, 0 /* G1 */, 45 /* G2 */, 48 /* G3 */, 47 /* G4 */, 21 /* G5 */,
    14 /* B0 */, 38 /* B1 */, 18 /* B2 */, 17 /* B3 */, 10 /* B4 */,
    0 /* hsync_polarity */, 8 /* hsync_front_porch */, 4 /* hsync_pulse_width */, 8 /* hsync_back_porch */,
    0 /* vsync_polarity */, 8 /* vsync_front_porch */, 4 /* vsync_pulse_width */, 8 /* vsync_back_porch */,
    1 /* pclk_active_neg */, 12000000 /* prefer_speed */, false, 0, 0, 800 * 10 /* bounce */);
Arduino_RGB_Display *hwGfx = new Arduino_RGB_Display(LCD_W, LCD_H, rgbpanel);

// Dual-core render worker on Core 0: renders top half [0, 240) while Core 1
// renders [240, 480) into off-screen gFrameBuf (eliminates UI flicker & doubles throughput).
static SemaphoreHandle_t gRenderStartSem = nullptr;
static SemaphoreHandle_t gRenderDoneSem = nullptr;
static volatile uint32_t gRenderNowMs = 0;

static uint16_t *gRenderTarget = nullptr;

static void renderWorkerTask(void *arg) {
  (void)arg;
  for (;;) {
    xSemaphoreTake(gRenderStartSem, portMAX_DELAY);
    slotRenderBand(gSlotGame.renderState(), gRenderTarget, gRenderNowMs, 0, SLOT_H / 2);
    xSemaphoreGive(gRenderDoneSem);
  }
}

static void renderAndPresent(uint32_t nowMs) {
  uint16_t *lcdFb = hwGfx->getFramebuffer();
  uint16_t *dst = lcdFb ? lcdFb : gFrameBuf;
  if (!dst) return;
  gRenderTarget = dst;
  if (gRenderStartSem && gRenderDoneSem) {
    gRenderNowMs = nowMs;
    xSemaphoreGive(gRenderStartSem);
    slotRenderBand(gSlotGame.renderState(), dst, nowMs, SLOT_H / 2, SLOT_H);
    xSemaphoreTake(gRenderDoneSem, portMAX_DELAY);
  } else {
    slotRenderBand(gSlotGame.renderState(), dst, nowMs, 0, SLOT_H);
  }
  if (lcdFb) {
    hwGfx->flush(true);
  } else {
    hwGfx->draw16bitRGBBitmap(0, 0, dst, SLOT_W, SLOT_H);
  }
}

Adafruit_ADS1115 ads;
Adafruit_PN532 nfc(-1, -1, &Wire1);

// Thin adapter so scene.cpp's drawing code (shared with the native PC
// simulator, see src/scene.cpp) can draw through the real Arduino_GFX
// display without depending on that library directly.
class EspGfxAdapter : public IGfx {
  Arduino_RGB_Display *g;
public:
  explicit EspGfxAdapter(Arduino_RGB_Display *gg) : g(gg) {}
  void fillScreen(uint16_t c) override { g->fillScreen(c); }
  void setTextColor(uint16_t c) override { g->setTextColor(c); }
  void setTextSize(uint8_t s) override { g->setTextSize(s); }
  void setCursor(int16_t x, int16_t y) override { g->setCursor(x, y); }
  void print(const char *s) override { g->print(s); }
  void drawCircle(int16_t x, int16_t y, int16_t r, uint16_t c) override { g->drawCircle(x, y, r, c); }
  void fillCircle(int16_t x, int16_t y, int16_t r, uint16_t c) override { g->fillCircle(x, y, r, c); }
  void drawFastHLine(int16_t x, int16_t y, int16_t w, uint16_t c) override { g->drawFastHLine(x, y, w, c); }
  void drawFastVLine(int16_t x, int16_t y, int16_t h, uint16_t c) override { g->drawFastVLine(x, y, h, c); }
  void fillRect(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t c) override { g->fillRect(x, y, w, h, c); }
};
static EspGfxAdapter gfxAdapter(hwGfx);

// Thin adapter so writelib.cpp's find-usable-block / tap-counter logic
// (also shared with the native simulator) can authenticate/read/write
// through the real PN532 without depending on Adafruit_PN532 directly. The
// UID must be set (via setUid()) before each use -- it's whichever tag was
// just detected in loop() below.
class PN532TagAdapter : public ITag {
  Adafruit_PN532 *nfc;
  uint8_t uid[7] = {0};
  uint8_t len = 0;
public:
  explicit PN532TagAdapter(Adafruit_PN532 *n) : nfc(n) {}
  void setUid(const uint8_t *u, uint8_t l) { memcpy(uid, u, l); len = l; }
  bool authenticateBlock(int block) override {
    uint8_t key[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    return nfc->mifareclassic_AuthenticateBlock(uid, len, block, 0, key);
  }
  bool readBlock(int block, uint8_t out[16]) override { return nfc->mifareclassic_ReadDataBlock(block, out); }
  bool writeBlock(int block, const uint8_t data[16]) override {
    return nfc->mifareclassic_WriteDataBlock(block, const_cast<uint8_t *>(data));
  }
};
static PN532TagAdapter tagAdapter(&nfc);

static String lastUid = "-";

bool pollJoystickPressed(); // forward decl; defined after setup() below, used by the tag dump to allow abort
static bool gAbortDump = false;

// UID of the tag currently shown in tagView, so the serial WRITETEST command
// knows what to authenticate against.
static uint8_t gCurUid[7];
static uint8_t gCurUidLen = 0;

static void ch422gWrite(uint8_t addr, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(val);
  Wire.endTransmission();
}

// Forwards one SlotSfx cue byte to the Propmaker feather (lights + speaker),
// which is teed onto the same I2C wires as a slave at PROPMAKER_I2C_ADDR.
// Non-blocking beyond the single-byte I2C write; scenePropmakerOk reflects
// whether the last write was ACKed, shown on the Hello World screen.
static void sendPropmakerCue(SlotSfx sfx) {
  Wire.beginTransmission(PROPMAKER_I2C_ADDR);
  Wire.write((uint8_t)sfx);
  scenePropmakerOk = Wire.endTransmission() == 0;
}

// setError() sets state + redraws the status line (shared with the native
// simulator via scene.cpp) and also logs the error over Serial.
static void setError(const String &msg) {
  Serial.println("ERROR " + msg);
  sceneSetError(&gfxAdapter, msg.c_str(), millis());
}

extern byte pn532_packetbuffer[];

static String hexStr(const uint8_t *b, int n, bool sep = false) {
  String s;
  for (int i = 0; i < n; i++) {
    if (sep && i) s += ' ';
    if (b[i] < 16) s += '0';
    s += String(b[i], HEX);
  }
  s.toUpperCase();
  return s;
}

static String asciiStr(const uint8_t *b, int n) {
  String s;
  for (int i = 0; i < n; i++) s += (b[i] >= 32 && b[i] < 127) ? (char)b[i] : '.';
  return s;
}

static void viewHeader(int line, const String &s, uint16_t color) {
  (void)line;
  (void)color;
  Serial.println(s);
}

static void emit(const String &s, uint16_t color = RGB565_WHITE) {
  (void)color;
  Serial.println(s);
}

static void dumpNdef(const uint8_t *m, int len) {
  static const char *uriPrefix[] = {"", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:"};
  int i = 0;
  while (i < len) {
    uint8_t t = m[i];
    if (t == 0x00) { i++; continue; }
    if (t == 0xFE) break;
    int tl = m[i + 1], off = i + 2;
    if (tl == 0xFF) { tl = (m[i + 2] << 8) | m[i + 3]; off = i + 4; }
    if (t != 0x03) { i = off + tl; continue; }
    emit("NDEF message, " + String(tl) + " bytes", RGB565_GREEN);
    int p = off, end = off + tl;
    while (p < end && p < len) {
      uint8_t fl = m[p++];
      uint8_t typeLen = m[p++];
      uint32_t pl = (fl & 0x10) ? m[p++] : ((uint32_t)m[p] << 24 | m[p + 1] << 16 | m[p + 2] << 8 | m[p + 3]);
      if (!(fl & 0x10)) p += 4;
      uint8_t idLen = (fl & 0x08) ? m[p++] : 0;
      String type = asciiStr(m + p, typeLen);
      p += typeLen + idLen;
      if (p + (int)pl > len) { emit("  (record truncated)", RGB565_RED); break; }
      String desc;
      if (type == "T" && pl > 0) {
        int ll = m[p] & 0x3F;
        desc = "text[" + asciiStr(m + p + 1, ll) + "] " + asciiStr(m + p + 1 + ll, pl - 1 - ll);
      } else if (type == "U" && pl > 0) {
        desc = "uri " + String(m[p] < 7 ? uriPrefix[m[p]] : "?") + asciiStr(m + p + 1, pl - 1);
      } else {
        desc = "type '" + type + "' " + hexStr(m + p, pl > 24 ? 24 : pl);
      }
      emit("  rec: " + desc, RGB565_CYAN);
      p += pl;
      if (fl & 0x40) break;
    }
    return;
  }
  emit("No NDEF message found", RGB565_YELLOW);
}

static void dumpUltralight() {
  static uint8_t mem[231 * 4];
  int pages = 0;
  for (int pg = 0; pg < 231; pg++) {
    if (pollJoystickPressed()) { gAbortDump = true; return; }
    uint8_t d[4];
    if (!nfc.mifareultralight_ReadPage(pg, d)) break;
    memcpy(mem + pg * 4, d, 4);
    pages = pg + 1;
    emit("P" + String(pg < 10 ? "0" : "") + String(pg) + " " + hexStr(d, 4, true) + "  " + asciiStr(d, 4));
  }
  emit("Read " + String(pages) + " pages (" + String(pages * 4) + " bytes)", RGB565_GREEN);
  if (pages > 4 && mem[12] == 0xE1) dumpNdef(mem + 16, (pages - 4) * 4);
}

static void reselect() {
  uint8_t tmp[7], tl;
  nfc.readPassiveTargetID(PN532_MIFARE_ISO14443A, tmp, &tl, 100);
}

static void dumpClassic(const uint8_t *uid, uint8_t uidLen, int sectors) {
  static const uint8_t keys[][6] = {
      {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF}, {0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5},
      {0xD3, 0xF7, 0xD3, 0xF7, 0xD3, 0xF7}, {0x00, 0x00, 0x00, 0x00, 0x00, 0x00},
      {0xB0, 0xB1, 0xB2, 0xB3, 0xB4, 0xB5}, {0x4D, 0x3A, 0x99, 0xC3, 0x51, 0xDD},
      {0x1A, 0x98, 0x2C, 0x7E, 0x45, 0x9A}, {0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0xFF}};
  const int nKeys = sizeof(keys) / sizeof(keys[0]);
  uint8_t u[7];
  memcpy(u, uid, uidLen);
  int okSectors = 0;
  for (int s = 0; s < sectors; s++) {
    if (pollJoystickPressed()) { gAbortDump = true; return; }
    int first = s < 32 ? s * 4 : 128 + (s - 32) * 16;
    int n = s < 32 ? 4 : 16;
    int keyType = -1, keyIdx = -1;
    for (int kt = 0; kt < 2 && keyType < 0; kt++) {
      for (int k = 0; k < nKeys && keyType < 0; k++) {
        if (pollJoystickPressed()) { gAbortDump = true; return; }
        uint8_t kk[6];
        memcpy(kk, keys[k], 6);
        if (nfc.mifareclassic_AuthenticateBlock(u, uidLen, first, kt, kk)) {
          keyType = kt;
          keyIdx = k;
          Serial.printf("KEY S%d %c %s\n", s, kt ? 'B' : 'A', hexStr(kk, 6).c_str());
        } else {
          reselect();
        }
      }
    }
    if (keyType < 0) {
      emit("S" + String(s) + " locked: no known key", RGB565_RED);
      continue;
    }
    okSectors++;
    for (int b = 0; b < n; b++) {
      uint8_t d[16];
      String head = "S" + String(s) + ":" + String(first + b) + (first + b < 100 ? " " : "");
      if (nfc.mifareclassic_ReadDataBlock(first + b, d)) {
        emit(head + " " + hexStr(d, 16) + " " + asciiStr(d, 16), b == n - 1 ? RGB565_YELLOW : RGB565_WHITE);
      } else {
        emit(head + " no read access (key " + String(keyType ? 'B' : 'A') + ")", RGB565_RED);
        // a failed read halts the card, so reselect and re-authenticate before the next block
        reselect();
        uint8_t kk[6];
        memcpy(kk, keys[keyIdx], 6);
        if (!nfc.mifareclassic_AuthenticateBlock(u, uidLen, first, keyType, kk)) {
          emit("  re-auth failed, skipping rest of sector", RGB565_RED);
          break;
        }
      }
    }
  }
  emit("Readable sectors: " + String(okSectors) + "/" + String(sectors), RGB565_GREEN);
}

static void dumpTag(const uint8_t *uid, uint8_t len) {
  memcpy(gCurUid, uid, len);
  gCurUidLen = len;
  uint16_t atqa = (pn532_packetbuffer[9] << 8) | pn532_packetbuffer[10];
  uint8_t sak = pn532_packetbuffer[11];
  const char *type = "Unknown";
  int classicSectors = 0;
  if (sak == 0x08) { type = "MIFARE Classic 1K"; classicSectors = 16; }
  else if (sak == 0x09) { type = "MIFARE Classic Mini"; classicSectors = 5; }
  else if (sak == 0x18) { type = "MIFARE Classic 4K"; classicSectors = 40; }
  else if (sak == 0x00) type = "MIFARE Ultralight / NTAG";
  else if (sak & 0x20) type = "ISO14443-4 (DESFire / smartcard)";

  Serial.printf("TAG_BEGIN uid=%s atqa=%04X sak=%02X type=%s\n", hexStr(uid, len).c_str(), atqa, sak, type);
  viewHeader(0, "UID(" + String(len) + "): " + hexStr(uid, len, true), RGB565_MAGENTA);
  uint8_t atqaB[2] = {(uint8_t)(atqa >> 8), (uint8_t)atqa};
  viewHeader(1, String(type) + "   ATQA " + hexStr(atqaB, 2) + "  SAK " + hexStr(&sak, 1), RGB565_YELLOW);
  viewHeader(2, "Press joystick button to return", RGB565_DARKGREY);

  gAbortDump = false;
  if (classicSectors) dumpClassic(uid, len, classicSectors);
  else if (sak == 0x00) dumpUltralight();
  else emit("No dump supported for this tag type", RGB565_YELLOW);
  if (gAbortDump) emit("Dump aborted by joystick button", RGB565_ORANGE);
  Serial.println("TAG_END");
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("boot");

  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 400000);
  ch422gWrite(CH422G_SYS_ADDR, 0x01);
  ch422gWrite(CH422G_OUT_ADDR, CH422G_OUT_VALUE);
  delay(100);

  Serial.println("ch422g written");
  bool gok = hwGfx->begin();
  Serial.printf("gfx begin=%d heap=%u psram=%u\n", gok, ESP.getFreeHeap(), ESP.getFreePsram());

  pinMode(PIN_JOY_SW, INPUT_PULLUP);
  sceneAdsOk = ads.begin(ADS1115_ADDR, &Wire);
  if (sceneAdsOk) {
    ads.setGain(GAIN_ONE);
    ads.setDataRate(RATE_ADS1115_860SPS);
  }

#if ARDUINO_USB_CDC_ON_BOOT
  Wire1.begin(PIN_NFC_SDA, PIN_NFC_SCL, 100000);
  nfc.begin();
  uint32_t ver = nfc.getFirmwareVersion();
  sceneNfcOk = ver != 0;
  if (sceneNfcOk) {
    nfc.SAMConfig();
    Serial.printf("PN532 fw %d.%d\n", (int)((ver >> 16) & 0xFF), (int)((ver >> 8) & 0xFF));
  } else {
    Serial.println("PN532 not found (check I2C DIP switches + wiring)");
  }
#else
  // UART0 (GPIO43/44) is used for Serial over the CH343P UART USB-C port,
  // so don't reassign GPIO43/44 to Wire1.
  sceneNfcOk = false;
  Serial.println("UART0 mode: PN532 on GPIO43/44 disabled; use serial TAP [name] [corp]");
#endif
  Serial.printf("ADS1115 %s\n", sceneAdsOk ? "ok" : "not found");

  sendPropmakerCue(SFX_NONE); // boot ping, just to learn whether it's present
  Serial.printf("Propmaker feather %s\n", scenePropmakerOk ? "ok" : "not found");

  gFrameBuf = (uint16_t *)ps_malloc(SLOT_W * SLOT_H * sizeof(uint16_t));
  if (!gFrameBuf) gFrameBuf = (uint16_t *)malloc(SLOT_W * SLOT_H * sizeof(uint16_t));
  slotInitRendererCache();
  gSlotGame.init(millis());
  if (gFrameBuf) {
    gRenderStartSem = xSemaphoreCreateBinary();
    gRenderDoneSem = xSemaphoreCreateBinary();
    if (gRenderStartSem && gRenderDoneSem) {
      xTaskCreatePinnedToCore(renderWorkerTask, "slot_c0", 24576, nullptr, 2, nullptr, 0);
    }
    renderAndPresent(millis());
  } else {
    sceneDrawStatic(&gfxAdapter, millis());
    sceneDrawUid(&gfxAdapter, lastUid.c_str());
  }
  Serial.println("NeoSlot Ready");
}

static int virtX = 13200, virtY = 13200;
static bool virtBtn = false;
static uint32_t virtUntil = 0;

// Writes a canary pattern to a known-empty data block, reads it back to
// confirm the write stuck, then restores the block to all-zero so the test
// never leaves the tag in a different state than it found it. Only ever
// touches `block` (defaults to block 8 / sector 2, which every scan so far
// has shown empty and default-keyed) -- never a sector-39 "live" block.
static void writeTest(int block = 8) {
  uint8_t key[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  if (gCurUidLen == 0) { Serial.println("WRITETEST no tag selected"); return; }
  int sector = block < 32 ? block / 4 : 32 + (block - 128) / 16;
  if (!nfc.mifareclassic_AuthenticateBlock(gCurUid, gCurUidLen, block, 0, key)) {
    Serial.printf("WRITETEST S%d block %d auth FAILED\n", sector, block);
    return;
  }
  uint8_t before[16];
  if (!nfc.mifareclassic_ReadDataBlock(block, before)) {
    Serial.printf("WRITETEST block %d pre-read FAILED\n", block);
    return;
  }
  bool wasEmpty = true;
  for (int i = 0; i < 16; i++) if (before[i] != 0) wasEmpty = false;
  if (!wasEmpty) {
    Serial.printf("WRITETEST block %d is NOT empty, refusing to touch it\n", block);
    return;
  }
  uint8_t canary[16] = {0xDE, 0xAD, 0xBE, 0xEF, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12};
  if (!nfc.mifareclassic_WriteDataBlock(block, canary)) {
    Serial.printf("WRITETEST block %d write FAILED\n", block);
    return;
  }
  uint8_t after[16];
  if (!nfc.mifareclassic_ReadDataBlock(block, after)) {
    Serial.printf("WRITETEST block %d post-write read FAILED\n", block);
    return;
  }
  bool ok = memcmp(canary, after, 16) == 0;
  Serial.printf("WRITETEST block %d write+readback %s\n", block, ok ? "PASS" : "FAIL");
  // restore to empty regardless of pass/fail, so the tag is left as found
  uint8_t zero[16] = {0};
  nfc.mifareclassic_AuthenticateBlock(gCurUid, gCurUidLen, block, 0, key);
  nfc.mifareclassic_WriteDataBlock(block, zero);
  uint8_t restored[16];
  nfc.mifareclassic_ReadDataBlock(block, restored);
  bool restoredOk = true;
  for (int i = 0; i < 16; i++) if (restored[i] != 0) restoredOk = false;
  Serial.printf("WRITETEST block %d restored to empty: %s\n", block, restoredOk ? "ok" : "FAILED (manual check needed!)");
}

// Generic "data writing library" used by any field that wants exclusive,
// conflict-safe ownership of a block (shared with the native simulator via
// src/writelib.cpp): tries each candidate in order and returns the first one
// that's usable (bytes 4-15 all zero -- either already ours, from a prior
// write in this same shape, or genuinely never written to). Returns -1 if
// every candidate is occupied by someone else's data.

// Runs on every newly-detected tag, before the full dump. Owns only whichever
// block findUsableBlock() picks from COUNTER_CANDIDATES -- never touches
// sector 39 or anything else. Normally increments the counter; if a wipe is
// queued, instead zeros the block and clears the queue (so the wipe consumes
// exactly one tap). If every candidate is already occupied by foreign data,
// or any auth/read/write step fails, surfaces an error instead.
static void handleTapCounter(const uint8_t *uidIn, uint8_t len) {
  tagAdapter.setUid(uidIn, len);
  TapResult r = handleTap(&tagAdapter, sceneWipeArmed);
  if (!r.ok) {
    setError(r.error);
    return;
  }
  if (r.wiped) {
    sceneTapCount = 0;
    sceneWipeArmed = false;
    Serial.printf("WIPE_DONE uid=%s block=%d\n", hexStr(uidIn, len).c_str(), r.block);
  } else {
    sceneTapCount = r.count;
    Serial.printf("TAP_COUNT uid=%s n=%lu block=%d\n", hexStr(uidIn, len).c_str(), (unsigned long)r.count, r.block);
  }
  sceneDrawStatusLine(&gfxAdapter, millis());
}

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

class MockTagAdapter : public ITag {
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
static MockTagAdapter gMockTag;

static void tapMockBand(MockBandEntry &e) {
  BandInfo band;
  memset(&band, 0, sizeof(band));
  memcpy(band.uid, e.uid, 4);
  band.uidLen = 4;
  snprintf(band.name, sizeof(band.name), "%s", e.name);
  band.corp = e.corp;
  band.bankPoints = e.bankPoints;
  band.luckySpins = e.luckySpins;
  band.dmeValid = true;
  gMockTag.setEntry(&e);
  Serial.printf("SIM_TAP id=%s name=%s bank=%lu lucky=%lu\n",
                e.id, band.name, (unsigned long)band.bankPoints, (unsigned long)band.luckySpins);
  gSlotGame.onBandTapped(band, &gMockTag, millis());
}

// Lines from the PC: "J <x> <y> <btn>" for the virtual joystick,
// plus web-demo test commands (TAP_BAND, WRITE_FAIL,
// WIPE_ALL_BANDS, GRANT_LUCKY, FORCE_JACKPOT, FORCE_SECONDARY).
static void pollVirtualJoystick() {
  static String line;
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch != '\n') { if (ch != '\r' && line.length() < 48) line += ch; continue; }
    int x, y, b;
    if (sscanf(line.c_str(), "J %d %d %d", &x, &y, &b) == 3) {
      virtX = constrain(x, 0, 26400);
      virtY = constrain(y, 0, 26400);
      virtBtn = b != 0;
      virtUntil = millis() + 1000;
    } else if (line.startsWith("WRITETEST")) {
      int block = 8;
      sscanf(line.c_str(), "WRITETEST %d", &block);
      writeTest(block);
    } else if (line == "ARM_WIPE") {
      sceneWipeArmed = true;
      Serial.println("WIPE_ARMED");
    } else if (line == "DISARM_WIPE") {
      sceneWipeArmed = false;
      Serial.println("WIPE_DISARMED");
    } else if (line == "GRANT_LUCKY") {
      gSlotGame.grantLucky(1);
      Serial.println("GRANT_LUCKY +1");
    } else if (line == "FORCE_JACKPOT") {
      gSlotGame.forceSpin(ICON_NEOTROPOLIS, millis());
      Serial.println("FORCE_JACKPOT");
    } else if (line == "FORCE_SECONDARY") {
      gSlotGame.forceSpin(ICON_RESISTANCE, millis());
      Serial.println("FORCE_SECONDARY");
    } else if (line == "FORCE_FACTION") {
      gSlotGame.forceFactionMatch(millis());
      Serial.println("FORCE_FACTION");
    } else if (line == "FORCE_NONFACTION") {
      gSlotGame.forceNonFactionMatch(millis());
      Serial.println("FORCE_NONFACTION");
    } else if (line.startsWith("WRITE_FAIL")) {
      int v = 0;
      sscanf(line.c_str(), "WRITE_FAIL %d", &v);
      gSlotGame.setWriteFail(v != 0);
      Serial.printf("WRITE_FAIL %d\n", v != 0 ? 1 : 0);
    } else if (line == "WIPE_ALL_BANDS") {
      for (auto &e : gMockBands) { e.bankPoints = 0; e.luckySpins = 0; }
      Serial.println("WIPE_ALL_BANDS");
    } else if (line.startsWith("TAP_BAND ")) {
      String id = line.substring(9);
      id.trim();
      for (auto &e : gMockBands) {
        if (id == e.id) { tapMockBand(e); break; }
      }
    } else if (line.startsWith("TAP")) {
      BandInfo band;
      memset(&band, 0, sizeof(band));
      band.uid[0] = 0x8B; band.uid[1] = 0x43; band.uid[2] = 0x5C; band.uid[3] = 0x07;
      band.uidLen = 4;
      char nbuf[24] = "Aurora", cbuf[24] = "reboot";
      sscanf(line.c_str(), "TAP %23s %23s", nbuf, cbuf);
      snprintf(band.name, sizeof(band.name), "%s", nbuf);
      band.corp = normalizeCorpText(cbuf);
      band.dmeValid = true;
      Serial.printf("SIM_TAP name=%s corp=%d\n", band.name, (int)band.corp);
      gSlotGame.onBandTapped(band, nullptr, millis());
    }
    line = "";
  }
}

static void readJoystick(int &x, int &y, bool &pressed) {
  if (millis() < virtUntil) {
    x = virtX; y = virtY; pressed = virtBtn;
    return;
  }
  static int cachedY = 13200;
  static uint32_t lastAdcMs = 0;
  uint32_t now = millis();
  if (sceneAdsOk && (now - lastAdcMs >= 25)) {
    lastAdcMs = now;
    cachedY = ads.readADC_SingleEnded(ADS_CH_Y);
  }
  x = 13200;
  y = cachedY;
  pressed = digitalRead(PIN_JOY_SW) == LOW;
}

// Called from inside long-running tag dumps so the user can bail out with the
// joystick button without waiting for a slow multi-sector key search to finish.
bool pollJoystickPressed() {
  pollVirtualJoystick();
  int x, y;
  bool pressed;
  readJoystick(x, y, pressed);
  return pressed;
}

void loop() {
  static uint32_t lastFrameMs = millis();
  static uint32_t lastSeen = 0, lastHealth = 0, lastNfcPoll = 0;
  static bool joyNeutral = true;
  static bool prevBtn = false;

  uint32_t frameStartUs = micros();
  uint32_t now = millis();
  uint32_t dt = now - lastFrameMs;
  lastFrameMs = now;

  pollVirtualJoystick();

  int x, y;
  bool pressed;
  readJoystick(x, y, pressed);
  bool btnEdge = pressed && !prevBtn;
  prevBtn = pressed;

  JoyDir dir = JOY_NONE;
  if (joyNeutral) {
    if (y < 6500) { dir = JOY_UP; joyNeutral = false; }
    else if (y > 19900) { dir = JOY_DOWN; joyNeutral = false; }
  } else if (y >= 8000 && y <= 18400) {
    joyNeutral = true;
  }
  if (dir != JOY_NONE || btnEdge) {
    gSlotGame.onJoystick(dir, btnEdge, now);
  }

  uint32_t preHealthUs = micros();
  // Periodic PN532 liveness check
#if ARDUINO_USB_CDC_ON_BOOT
  if (now - lastHealth > 3000) {
    lastHealth = now;
    bool ok = nfc.getFirmwareVersion() != 0;
    if (ok != sceneNfcOk) {
      sceneNfcOk = ok;
      Serial.println(ok ? "SCANNER_OK" : "SCANNER_FAIL");
    }
  }
#else
  (void)lastHealth;
#endif
  uint32_t healthUs = micros() - preHealthUs;

  uint32_t prePollUs = micros();
  // Poll PN532 for NeoBand tap (~6.5 Hz, 30ms timeout so InListPassiveTarget completes reliably)
  if (sceneNfcOk && now - lastNfcPoll >= 150) {
    lastNfcPoll = now;
    uint8_t uid[7];
    uint8_t len = 0;
    if (nfc.readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &len, 30)) {
      lastSeen = now;
      String s = hexStr(uid, len, true);
      if (s != lastUid) {
        lastUid = s;
        memcpy(gCurUid, uid, len);
        gCurUidLen = len;
        tagAdapter.setUid(uid, len);
        BandInfo band;
        if (readBandFromTag(&tagAdapter, uid, len, band)) {
          Serial.printf("NEOBAND uid=%s name=%s corp=%d bank=%lu lucky=%lu\n",
                        hexStr(uid, len).c_str(), band.name, (int)band.corp,
                        (unsigned long)band.bankPoints, (unsigned long)band.luckySpins);
          gSlotGame.onBandTapped(band, &tagAdapter, now);
        }
        lastSeen = millis();
      }
    } else if (lastUid != "-" && now - lastSeen > 1500) {
      lastUid = "-";
    }
  }
  uint32_t pollUs = micros() - prePollUs;

  uint32_t preTickUs = micros();
  SlotGame::debugResetPhysStepCount();
  gSlotGame.tick(now, dt);
  uint32_t tickUs = micros() - preTickUs;
  uint32_t physSteps = SlotGame::debugPhysStepCount();

  uint32_t preSfxUs = micros();
  SlotSfx sfx;
  while ((sfx = gSlotGame.popSfx()) != SFX_NONE) {
    sendPropmakerCue(sfx);
  }
  uint32_t sfxUs = micros() - preSfxUs;

  uint32_t preRenderUs = micros();
  renderAndPresent(now);
  uint32_t renderUs = micros() - preRenderUs;

  uint32_t frameUs = micros() - frameStartUs;
  static char hitchBuf[2048];
  static size_t hitchLen = 0;
  if (frameUs > 120000 && hitchLen < sizeof(hitchBuf) - 160) {
    // Deferred: printing here (and any USB/TinyUSB housekeeping it triggers) would itself
    // perturb the very timing we're trying to measure, so just buffer it and flush later.
    hitchLen += snprintf(hitchBuf + hitchLen, sizeof(hitchBuf) - hitchLen,
                  "FRAME_HITCH total=%luus health=%luus poll=%luus tick=%luus(steps=%lu) sfx=%luus render=%luus\n",
                  (unsigned long)frameUs, (unsigned long)healthUs, (unsigned long)pollUs,
                  (unsigned long)tickUs, (unsigned long)physSteps, (unsigned long)sfxUs, (unsigned long)renderUs);
  }

  static uint32_t fpsFrames = 0;
  static uint32_t fpsLastMs = 0;
  if (fpsLastMs == 0) fpsLastMs = now;
  fpsFrames++;
  if (now - fpsLastMs >= 3000) {
    Serial.printf("fps=%.1f nfc=%d ads=%d\n", (fpsFrames * 1000.0f) / (now - fpsLastMs), (int)sceneNfcOk, (int)sceneAdsOk);
    if (hitchLen) {
      Serial.print(hitchBuf);
      hitchLen = 0;
      hitchBuf[0] = 0;
    }
    fpsFrames = 0;
    fpsLastMs = now;
  }
}
