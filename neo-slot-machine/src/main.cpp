#include <Arduino.h>
#include <Wire.h>
#include <Arduino_GFX_Library.h>
#include <Adafruit_ADS1X15.h>
#include <Adafruit_PN532.h>
#include "pins.h"

Arduino_ESP32RGBPanel *rgbpanel = new Arduino_ESP32RGBPanel(
    5 /* DE */, 3 /* VSYNC */, 46 /* HSYNC */, 7 /* PCLK */,
    1 /* R0 */, 2 /* R1 */, 42 /* R2 */, 41 /* R3 */, 40 /* R4 */,
    39 /* G0 */, 0 /* G1 */, 45 /* G2 */, 48 /* G3 */, 47 /* G4 */, 21 /* G5 */,
    14 /* B0 */, 38 /* B1 */, 18 /* B2 */, 17 /* B3 */, 10 /* B4 */,
    0 /* hsync_polarity */, 8 /* hsync_front_porch */, 4 /* hsync_pulse_width */, 8 /* hsync_back_porch */,
    0 /* vsync_polarity */, 8 /* vsync_front_porch */, 4 /* vsync_pulse_width */, 8 /* vsync_back_porch */,
    1 /* pclk_active_neg */, 16000000 /* prefer_speed */, false, 0, 0, 800 * 10 /* bounce */);
Arduino_RGB_Display *gfx = new Arduino_RGB_Display(LCD_W, LCD_H, rgbpanel);

Adafruit_ADS1115 ads;
Adafruit_PN532 nfc(-1, -1, &Wire1);

static bool adsOk = false, nfcOk = false;
static String lastUid = "-";
static const int CX = 400, CY = 290, R = 130;

bool pollJoystickPressed(); // forward decl; defined after setup() below, used by the tag dump to allow abort
static bool gAbortDump = false;

// UID of the tag currently shown in tagView, so the serial WRITETEST command
// knows what to authenticate against.
static uint8_t gCurUid[7];
static uint8_t gCurUidLen = 0;

// Tap counter test: candidate blocks in sectors 2-3, excluding block 8 (used
// by the WRITETEST probe) and the sector trailers (11, 15). A block is
// usable -- either already ours, or free to claim -- whenever its bytes
// 4-15 are all zero (the shape every write we do leaves behind); the first
// usable candidate wins, so normal operation always lands on block 9 and
// only spills over to the next one if something else has written into it.
static const int COUNTER_CANDIDATES[] = {9, 10, 13, 14};
static const int N_COUNTER_CANDIDATES = sizeof(COUNTER_CANDIDATES) / sizeof(COUNTER_CANDIDATES[0]);
static uint32_t gTapCount = 0;
static bool gWipeArmed = false;

// Surfaces a fault (e.g. "no free write location") to both Serial (as an
// `ERROR ...` line the dev console highlights) and the LCD status line for a
// few seconds.
static String gLastError = "";
static uint32_t gErrorUntil = 0;
static void setError(const String &msg); // forward decl; defined after drawStatusLine
static void drawStatusLine(); // forward decl; defined after drawUid, used by drawStatic
static void drawClock();      // forward decl; defined after drawStatusLine, used by drawStatic

static void ch422gWrite(uint8_t addr, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(val);
  Wire.endTransmission();
}

static void drawRing() {
  gfx->drawCircle(CX, CY, R, RGB565_DARKGREY);
  gfx->drawFastHLine(CX - R, CY, 2 * R, RGB565_DARKGREY);
  gfx->drawFastVLine(CX, CY - R, 2 * R, RGB565_DARKGREY);
}

static void drawStatic() {
  gfx->fillScreen(RGB565_BLACK);
  gfx->setTextColor(RGB565_YELLOW);
  gfx->setTextSize(6);
  gfx->setCursor(180, 20);
  gfx->print("Hello World");
  gfx->setTextSize(2);
  gfx->setTextColor(nfcOk ? RGB565_GREEN : RGB565_RED);
  gfx->setCursor(40, 110);
  gfx->print(nfcOk ? "PN532 OK" : "PN532 NOT FOUND");
  gfx->setTextColor(adsOk ? RGB565_GREEN : RGB565_RED);
  gfx->setCursor(40, 140);
  gfx->print(adsOk ? "ADS1115 OK" : "ADS1115 NOT FOUND");
  drawRing();
  drawStatusLine();
  drawClock();
}

static void drawJoy(int x, int y, bool pressed) {
  static int px = -1, py = -1;
  if (px >= 0) gfx->fillCircle(px, py, 14, RGB565_BLACK);
  drawRing();
  px = CX + constrain(map(x, 0, 26400, -R, R), -R, R);
  py = CY + constrain(map(y, 0, 26400, -R, R), -R, R);
  gfx->fillCircle(px, py, 14, pressed ? RGB565_RED : RGB565_CYAN);

  gfx->fillRect(540, 250, 250, 60, RGB565_BLACK);
  gfx->setTextColor(RGB565_WHITE);
  gfx->setTextSize(2);
  gfx->setCursor(540, 250);
  gfx->printf("X:%5d Y:%5d", x, y);
  gfx->setCursor(540, 280);
  gfx->printf("BTN: %s", pressed ? "DOWN" : "up");
}

static void drawUid(const String &uid) {
  gfx->fillRect(0, 440, LCD_W, 40, RGB565_BLACK);
  gfx->setTextColor(RGB565_MAGENTA);
  gfx->setTextSize(3);
  gfx->setCursor(40, 445);
  gfx->print("Tag UID: " + uid);
}

static void drawStatusLine() {
  gfx->fillRect(0, 400, LCD_W, 36, RGB565_BLACK);
  gfx->setTextSize(2);
  gfx->setCursor(40, 408);
  if (gLastError.length() && millis() < gErrorUntil) {
    gfx->setTextColor(RGB565_RED);
    gfx->print("ERROR: " + gLastError);
  } else if (gWipeArmed) {
    gfx->setTextColor(RGB565_ORANGE);
    gfx->print("WIPE QUEUED: next tap resets counter to 0");
  } else {
    gfx->setTextColor(RGB565_CYAN);
    gfx->printf("Tap count: %lu", (unsigned long)gTapCount);
  }
}

static void setError(const String &msg) {
  gLastError = msg;
  gErrorUntil = millis() + 5000;
  Serial.println("ERROR " + msg);
  drawStatusLine();
}

// Shows elapsed time since boot (not wall-clock -- there's no battery-backed
// RTC on this board, so this resets to 0 on every power cycle).
static void drawClock() {
  uint32_t s = millis() / 1000;
  int hh = s / 3600, mm = (s / 60) % 60, ss = s % 60;
  gfx->fillRect(590, 15, 200, 26, RGB565_BLACK);
  gfx->setTextColor(RGB565_WHITE);
  gfx->setTextSize(2);
  gfx->setCursor(590, 20);
  gfx->printf("Uptime %02d:%02d:%02d", hh, mm, ss);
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
  bool gok = gfx->begin();
  Serial.printf("gfx begin=%d heap=%u psram=%u\n", gok, ESP.getFreeHeap(), ESP.getFreePsram());

  pinMode(PIN_JOY_SW, INPUT_PULLUP);
  adsOk = ads.begin(ADS1115_ADDR, &Wire);
  if (adsOk) ads.setGain(GAIN_ONE);

  Wire1.begin(PIN_NFC_SDA, PIN_NFC_SCL, 100000);
  nfc.begin();
  uint32_t ver = nfc.getFirmwareVersion();
  nfcOk = ver != 0;
  if (nfcOk) {
    nfc.SAMConfig();
    Serial.printf("PN532 fw %d.%d\n", (int)((ver >> 16) & 0xFF), (int)((ver >> 8) & 0xFF));
  } else {
    Serial.println("PN532 not found (check I2C DIP switches + wiring)");
  }
  Serial.printf("ADS1115 %s\n", adsOk ? "ok" : "not found");

  drawStatic();
  drawUid(lastUid);
  Serial.println("Hello World");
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
// conflict-safe ownership of a block: tries each candidate in order and
// returns the first one that's usable (bytes 4-15 all zero -- either
// already ours, from a prior write in this same shape, or genuinely never
// written to). Returns -1 if every candidate is occupied by someone else's
// data, so the caller can surface a clear error instead of corrupting it.
static int findUsableBlock(const uint8_t *uidIn, uint8_t len, const int *candidates, int n) {
  uint8_t key[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  uint8_t uid[7];
  memcpy(uid, uidIn, len);
  for (int i = 0; i < n; i++) {
    int block = candidates[i];
    if (!nfc.mifareclassic_AuthenticateBlock(uid, len, block, 0, key)) continue;
    uint8_t d[16];
    if (!nfc.mifareclassic_ReadDataBlock(block, d)) continue;
    bool usable = true;
    for (int k = 4; k < 16; k++) if (d[k] != 0) { usable = false; break; }
    if (usable) return block;
  }
  return -1;
}

// Runs on every newly-detected tag, before the full dump. Owns only whichever
// block findUsableBlock() picks from COUNTER_CANDIDATES -- never touches
// sector 39 or anything else. Normally increments the counter; if a wipe is
// queued, instead zeros the block and clears the queue (so the wipe consumes
// exactly one tap). If every candidate is already occupied by foreign data,
// surfaces an error instead of writing anywhere.
static void handleTapCounter(const uint8_t *uidIn, uint8_t len) {
  uint8_t key[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  uint8_t uid[7];
  memcpy(uid, uidIn, len);
  int block = findUsableBlock(uid, len, COUNTER_CANDIDATES, N_COUNTER_CANDIDATES);
  if (block < 0) {
    setError("no free slot for tap counter (candidates 9,10,13,14 all in use)");
    return;
  }
  if (!nfc.mifareclassic_AuthenticateBlock(uid, len, block, 0, key)) {
    Serial.println("TAPCOUNT auth FAILED");
    return;
  }
  if (gWipeArmed) {
    uint8_t zero[16] = {0};
    if (nfc.mifareclassic_WriteDataBlock(block, zero)) {
      gTapCount = 0;
      gWipeArmed = false;
      Serial.printf("WIPE_DONE uid=%s block=%d\n", hexStr(uid, len).c_str(), block);
    } else {
      Serial.println("WIPE_DONE write FAILED");
    }
  } else {
    uint8_t data[16];
    if (!nfc.mifareclassic_ReadDataBlock(block, data)) {
      Serial.println("TAPCOUNT read FAILED");
      return;
    }
    // findUsableBlock() already guarantees bytes 4-15 are zero here, so
    // bytes 0-3 are either our existing count or a fresh zero to start from.
    uint32_t count = 0;
    memcpy(&count, data, 4);
    count++;
    uint8_t out[16] = {0};
    memcpy(out, &count, 4);
    if (nfc.mifareclassic_WriteDataBlock(block, out)) {
      gTapCount = count;
      Serial.printf("TAP_COUNT uid=%s n=%lu block=%d\n", hexStr(uid, len).c_str(), (unsigned long)count, block);
    } else {
      Serial.println("TAP_COUNT write FAILED");
    }
  }
  drawStatusLine();
}

// Lines from the PC: "J <x> <y> <btn>" for the virtual joystick,
// "WRITETEST [block]" to run the safe write/readback/restore probe above, or
// "ARM_WIPE" / "DISARM_WIPE" to queue/cancel a one-shot counter reset on the
// next tapped tag.
static void pollVirtualJoystick() {
  static String line;
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch != '\n') { if (ch != '\r' && line.length() < 40) line += ch; continue; }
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
      gWipeArmed = true;
      Serial.println("WIPE_ARMED");
      drawStatusLine();
    } else if (line == "DISARM_WIPE") {
      gWipeArmed = false;
      Serial.println("WIPE_DISARMED");
      drawStatusLine();
    }
    line = "";
  }
}

static void readJoystick(int &x, int &y, bool &pressed) {
  if (millis() < virtUntil) {
    x = virtX; y = virtY; pressed = virtBtn;
    return;
  }
  x = adsOk ? ads.readADC_SingleEnded(ADS_CH_X) : 13200;
  y = adsOk ? ads.readADC_SingleEnded(ADS_CH_Y) : 13200;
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
  static uint32_t lastJoy = 0, lastSeen = 0, lastClock = 0, lastHealth = 0;
  pollVirtualJoystick();
  if (millis() - lastJoy > 60) {
    lastJoy = millis();
    int x, y;
    bool pressed;
    readJoystick(x, y, pressed);
    drawJoy(x, y, pressed);
    static uint32_t lastLog = 0;
    if (millis() - lastLog > 500) {
      lastLog = millis();
      Serial.printf("joy x=%d y=%d btn=%d\n", x, y, pressed);
    }
  }
  if (millis() - lastClock > 1000) {
    lastClock = millis();
    drawClock();
  }
  // Periodic liveness check so a scanner that stops responding mid-session
  // (as opposed to just "no tag present", which is the normal idle state) is
  // detected and surfaced, not silently mistaken for an empty read.
  if (millis() - lastHealth > 3000) {
    lastHealth = millis();
    bool ok = nfc.getFirmwareVersion() != 0;
    if (ok != nfcOk) {
      nfcOk = ok;
      Serial.println(ok ? "SCANNER_OK" : "SCANNER_FAIL");
      if (!ok) setError("scanner not responding");
      drawStatic();
      drawUid(lastUid);
    }
  }

  if (nfcOk) {
    uint8_t uid[7];
    uint8_t len = 0;
    if (nfc.readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &len, 30)) {
      lastSeen = millis();
      String s = hexStr(uid, len, true);
      if (s != lastUid) {
        lastUid = s;
        handleTapCounter(uid, len);
        dumpTag(uid, len);
        drawUid(s);
        lastSeen = millis();
      }
    } else if (lastUid != "-" && millis() - lastSeen > 1500) {
      lastUid = "-";
    }
  }
}
