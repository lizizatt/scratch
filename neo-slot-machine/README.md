# neo-slot-machine — hello world (Waveshare ESP32-S3-Touch-LCD-7)

Bring-up firmware for:

- **Waveshare ESP32-S3-Touch-LCD-7** (800x480 RGB LCD, GT911 touch, CH422G IO expander, 16MB flash / 8MB PSRAM)
- **XD2PA22 joystick** — *assumption:* standard analog thumb joystick, 5 pins (GND, VCC, VRx, VRy, SW).
- **EC16920301 RFID kit** — *assumption (confirmed by owner):* PN532 NFC/RFID V3, used in **I2C** mode.

Shows "Hello World", a live joystick position/raw values/button, and the last scanned tag UID. Also logs to Serial (115200). The earlier 1.28" round-LCD version is in git history.

## Why the wiring is unusual

The 7" RGB panel uses almost every GPIO. The only exposed signals are the PH2.0 headers:

| Header | GPIOs |
|---|---|
| I2C | 8 (SDA), 9 (SCL) — shared with CH422G (0x20–0x27, 0x30–0x3F) and GT911 (0x5D) |
| Sensor AD | 6 (ADC) |
| UART | 43 (TX), 44 (RX) |

Consequences:
- Only one free analog pin → joystick X/Y are read through an **ADS1115** I2C ADC (0x48, no conflict) on the I2C header.
- **PN532's fixed I2C address 0x24 collides with the CH422G**, so it cannot share the on-board bus. It gets its own bus (Wire1) on the UART header pins GPIO43/44.

## Wiring (3.3 V logic — all power at 3.3 V)

PH2.0 headers are 1.0/2.0 mm style connectors: use PH2.0-to-2.54mm Dupont leads and check the silkscreen for pin order.

| Signal | Board header / pin | Part pin |
|---|---|---|
| ADS1115 SDA / SCL | I2C header GPIO8 / GPIO9 | SDA / SCL |
| ADS1115 VDD, GND, ADDR | 3.3V, GND, GND (addr 0x48) | |
| Joystick VRx / VRy | — | ADS1115 A0 / A1 |
| Joystick SW | Sensor AD header GPIO6 | SW (internal pull-up, active low) |
| Joystick VCC / GND | 3.3V / GND | VCC / GND |
| PN532 SDA | UART header GPIO43 | SDA |
| PN532 SCL | UART header GPIO44 | SCL |
| PN532 VCC / GND | 3.3V / GND | VCC / GND |

PN532 DIP switches for I2C: **SEL0 = ON, SEL1 = OFF** (check silkscreen). I2C level translator on the board's I2C header: set to 3.3V.

3.3V source: the I2C header supplies power at the level its translator is set to; if it can't supply enough for the PN532 (~150 mA peak), use an external 3.3V regulator with a common GND (see earlier notes: AMS1117-3.3 or a breadboard supply).

## Build & flash

```
cd neo-slot-machine
pio run -t upload
pio device monitor
```

Use the Type-C port next to the **UART** silkscreen (CH343 auto-download). If no COM port appears, hold BOOT while plugging in, then press RESET after flashing.

## Unverified items (not yet tested on hardware)

- CH422G init values (`src/pins.h`: `CH422G_OUT_VALUE 0x0F`) — if the screen stays dark, try other values for backlight (EXIO2).
- RGB panel timing (16 MHz pclk) is copied from commonly used Arduino_GFX settings for this board.
- GPIO43/44 are the board's UART0 pins wired to the CH343: with the PN532 attached the boot log/flashing may disturb it — **disconnect the PN532 while flashing** and check the UART selector switch on the board.
- ADS1115 A2/A3 are unused.
