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

void loop() {
  static uint32_t lastJoy = 0;
  if (millis() - lastJoy > 60) {
    lastJoy = millis();
    int x = adsOk ? ads.readADC_SingleEnded(ADS_CH_X) : 13200;
    int y = adsOk ? ads.readADC_SingleEnded(ADS_CH_Y) : 13200;
    bool pressed = digitalRead(PIN_JOY_SW) == LOW;
    drawJoy(x, y, pressed);
    static uint32_t lastLog = 0;
    if (millis() - lastLog > 500) {
      lastLog = millis();
      Serial.printf("joy x=%d y=%d btn=%d\n", x, y, pressed);
    }
  }

  if (nfcOk) {
    uint8_t uid[7];
    uint8_t len = 0;
    if (nfc.readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &len, 30)) {
      String s;
      for (uint8_t i = 0; i < len; i++) {
        if (i) s += ':';
        if (uid[i] < 16) s += '0';
        s += String(uid[i], HEX);
      }
      s.toUpperCase();
      if (s != lastUid) {
        lastUid = s;
        drawUid(s);
        Serial.println("tag " + s);
      }
    }
  }
}
