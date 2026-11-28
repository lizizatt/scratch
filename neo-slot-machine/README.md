# neo-slot-machine — hello world (Waveshare ESP32-S3-Touch-LCD-7)

Bring-up firmware for:

- **Waveshare ESP32-S3-Touch-LCD-7** (800x480 RGB LCD, GT911 touch, CH422G IO expander, 16MB flash / 8MB PSRAM) — confirmed working on hardware.
- **XD2PA22 joystick** — read via an **ADS1115** I2C ADC (board has only one free analog pin). Confirmed working so far via the virtual joystick tool (`tools/virtual_joystick.py`); a physical joystick hasn't been wired in yet.
- **EC16920301 RFID kit** — PN532 NFC/RFID V3 in **I2C** mode, confirmed working: reads MIFARE Classic/Ultralight UIDs and dumps full tag contents.

Shows "Hello World", a live joystick position/raw values/button, and a full-screen dump of the last scanned tag (UID, sector/page contents, decoded access bits, NDEF). Also logs to Serial (115200) and, via `tools/virtual_joystick.py`, to `logs/` on the PC. The earlier 1.28" round-LCD version is in git history.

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

**After every flash the chip stays in the ROM bootloader** ("waiting for download") — a soft reset via RTS is not enough to start the app. Fully unplug and replug the USB cable (or power) after `pio run -t upload` finishes.

## Tag dump

When a card is tapped, the screen switches to a full-screen scrolling dump instead of the joystick view:

- **MIFARE Classic**: tries 8 common default keys (both A/B) per sector, reads every block, shows which key worked (also printed over Serial as `KEY S<n> <A|B> <hexkey>`), and decodes the sector trailer access bits.
- **MIFARE Ultralight / NTAG**: reads all pages and parses any NDEF Text/URI records.
- Press the joystick button at any time to abort a dump early and return to the joystick view (useful since a full 4K Classic dump with locked sectors can take ~30-60s).

Serial also prints structured markers per scan (`TAG_BEGIN uid=... atqa=... sak=... type=...`, `KEY S<n> ...`, `TAG_END`) used by the logging tool below.

## Virtual joystick (no physical joystick needed yet)

`tools/virtual_joystick.py` is a small Tkinter app that drives the on-device joystick over serial and doubles as a logger:

```
pip install pyserial
python tools/virtual_joystick.py COM17
```

- Drag the pad, use arrow keys/WASD, or hold **Press** for the button.
- **Write Test (block 8)** button sends `WRITETEST 8` to the firmware, which runs a safe write→read-back→restore probe on a confirmed-empty block (refuses to touch anything already in use, and always restores the block to zero afterward). Watch the console/`logs/serial.log` for the `WRITETEST ... PASS/FAIL` result.
- All non-joystick serial output is appended to `logs/serial.log`; each tag dump is also parsed into a JSON record in `logs/tags.jsonl` (`logs/` is gitignored).
- Firmware falls back to the real ADS1115/GPIO6 joystick automatically ~1s after the script stops sending.

## Tag schema analyzer

`python tools/analyze_tags.py` reads `logs/tags.jsonl` and, per scanned UID, reports: which keys worked per sector, each block's content (empty / manufacturer / value-block / data, with decoded access-bit permissions), a MAD (MIFARE Application Directory) check, and — for Ultralight/NTAG — the capability container and any NDEF content. It also lists which empty, non-trailer blocks are safe to write to without touching existing data.

**Observed NeoBand schema** (UID `8B435C07`, MIFARE Classic 4K, default transport key `FFFFFFFFFFFF` works on all 40 sectors): only sector 39 (blocks 240-242) holds data — a player name (`"Aurora"`), an unidentified field (`"0"`), and a corp/faction name (`"Reboot"`, one of the game's three major corps). Every other block (212 of them) is empty and uses the stock access bits, i.e. safe to write our own data to — but see `KNOWN_FIELDS` in `analyze_tags.py` before writing, in case other NeoBands use more of the tag.

## Unverified items (not yet tested on hardware)

- CH422G init values (`src/pins.h`: `CH422G_OUT_VALUE 0x0F`) — if the screen stays dark, try other values for backlight (EXIO2).
- RGB panel timing (16 MHz pclk) is copied from commonly used Arduino_GFX settings for this board.
- GPIO43/44 are the board's UART0 pins wired to the CH343: with the PN532 attached the boot log/flashing may disturb it — **disconnect the PN532 while flashing** and check the UART selector switch on the board.
- ADS1115 A2/A3 are unused.
