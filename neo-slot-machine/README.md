# neo-slot-machine — hello world (Waveshare ESP32-S3-Touch-LCD-7)

Bring-up firmware for:

- **Waveshare ESP32-S3-Touch-LCD-7** (800x480 RGB LCD, GT911 touch, CH422G IO expander, 16MB flash / 8MB PSRAM) — confirmed working on hardware.
- **XD2PA22 joystick** — read via an **ADS1115** I2C ADC (board has only one free analog pin). Confirmed working so far via the virtual joystick tool (`tools/virtual_joystick.py`); a physical joystick hasn't been wired in yet.
- **EC16920301 RFID kit** — PN532 NFC/RFID V3 in **I2C** mode, confirmed working: reads MIFARE Classic/Ultralight UIDs and dumps full tag contents.
- **Adafruit RP2040 Prop-Maker Feather** (lights + speaker sidecar, see "Lights + speaker" below) — bring-up firmware written, not yet wired up on hardware.

Shows "Hello World", a live joystick position/raw values/button, a tap counter + uptime clock, and the last scanned tag's UID. Full tag dumps (sector/page contents, decoded access bits, NDEF) go only to Serial/logs — the LCD stays on the joystick view the whole time (see "Tag dump" below). Also logs to Serial (115200) and, via `tools/virtual_joystick.py`, to `logs/` on the PC. The earlier 1.28" round-LCD version is in git history.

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
| Propmaker SDA / SCL | I2C header GPIO8 / GPIO9 (teed onto the same wires as the ADS1115) | SDA / SCL |
| Propmaker GND | GND | GND |

PN532 DIP switches for I2C: **SEL0 = ON, SEL1 = OFF** (check silkscreen). I2C level translator on the board's I2C header: set to 3.3V.

3.3V source: the I2C header supplies power at the level its translator is set to; if it can't supply enough for the PN532 (~150 mA peak), use an external 3.3V regulator with a common GND (see earlier notes: AMS1117-3.3 or a breadboard supply).

## Lights + speaker (Propmaker RP2040 Feather)

The main board has zero free GPIOs, so lights and speaker are driven by a separate **Adafruit RP2040 Prop-Maker Feather** (PID 5768, built-in NeoPixel driver + MAX98357 I2S amp + STEMMA QT I2C), teed onto the main board's I2C header as a slave at `PROPMAKER_I2C_ADDR` (0x55) -- see `propmaker_cues.h`. The main board forwards each `SlotSfx` cue (login, reel tick/stop, wins, errors, ...) as a single I2C byte in `loop()`; `scenePropmakerOk` on the Hello World screen reflects whether the last write was ACKed.

| Signal | Propmaker Feather pin | Part pin |
|---|---|---|
| I2C SDA / SCL | SDA / SCL (STEMMA QT or header pins) | tee onto main board's I2C header |
| NeoPixel data | Neo (external NeoPixel terminal block, GPIO21) | HD-5V-WS2812B-100L-B-IP30 data in |
| NeoPixel 5V / GND | 5V / G (terminal block) | strip VCC / GND |
| Speaker + / - | I2S amp terminal block | 4Ω 5W speaker (amp drives up to 3W) |

This is its own PlatformIO project (`propmaker_feather/`, different MCU) since the Feather is a separate board from the ESP32-S3:

```
pio run -d propmaker_feather -t upload
pio device monitor -d propmaker_feather
```

Bring-up firmware (`propmaker_feather/src/main.cpp`) is written and plays a light flash + speaker tone per cue, but hasn't been wired up and tested on real hardware yet.

## Build & flash

```
cd neo-slot-machine
pio run -t upload
pio device monitor
```

Use the Type-C port next to the **UART** silkscreen (CH343 auto-download). If no COM port appears, hold BOOT while plugging in, then press RESET after flashing.

**After every flash the chip stays in the ROM bootloader** ("waiting for download") — a soft reset via RTS is not enough to start the app. Fully unplug and replug the USB cable (or power) after `pio run -t upload` finishes.

## Tag dump

When a card is tapped, the firmware dumps it over Serial only — the LCD stays on the joystick view the entire time (no full-screen switch), so you can watch the live joystick/tap-counter/uptime readout while a dump runs in the background:

- **MIFARE Classic**: tries 8 common default keys (both A/B) per sector, reads every block, shows which key worked (printed over Serial as `KEY S<n> <A|B> <hexkey>`), and decodes the sector trailer access bits.
- **MIFARE Ultralight / NTAG**: reads all pages and parses any NDEF Text/URI records.
- Press the joystick button at any time to abort a dump early (useful since a full 4K Classic dump with locked sectors can take ~30-60s) — this still works even though there's no separate view to exit.

Serial also prints structured markers per scan (`TAG_BEGIN uid=... atqa=... sak=... type=...`, `KEY S<n> ...`, `TAG_END`) used by the logging tool below; the dump is best viewed in `tools/virtual_joystick.py`'s console pane or `logs/serial.log`, since the physical screen no longer shows it.

## Uptime clock

The top-right of the LCD shows **"Uptime HH:MM:SS"**, counted from `millis()` since boot. There's no battery-backed RTC on this board (or in the ESP32-S3 itself — its RTC timer only survives deep sleep, not a full power loss), so this is elapsed-time-since-last-boot only, not wall-clock time, and it resets to zero on every power cycle or reflash. If a feature ever needs real time tracking across power cycles (e.g. a daily free-spins reset), it would need an external battery-backed RTC module (e.g. DS3231 over I2C) or a WiFi+NTP sync at each boot — neither is wired up currently.

## Virtual joystick (no physical joystick needed yet)

`tools/virtual_joystick.py` is a small Tkinter app that drives the on-device joystick over serial and doubles as a logger:

```
pip install pyserial
python tools/virtual_joystick.py COM17
```

- Drag the pad, use arrow keys/WASD, or hold **Press** for the button.
- **Write Test (block 8)** button sends `WRITETEST 8` to the firmware, which runs a safe write→read-back→restore probe on a confirmed-empty block (refuses to touch anything already in use, and always restores the block to zero afterward). Watch the console/`logs/serial.log` for the `WRITETEST ... PASS/FAIL` result.
- **Queue Wipe (next tap)** button sends `ARM_WIPE`. See "Tap counter + wipe queue" below.
- All non-joystick serial output is appended to `logs/serial.log`; each tag dump is also parsed into a JSON record in `logs/tags.jsonl` (`logs/` is gitignored).
- Firmware falls back to the real ADS1115/GPIO6 joystick automatically ~1s after the script stops sending.
- No board handy? Run `python tools/virtual_joystick.py --mock` instead — see "PC-only mock mode" below.

## Tap counter + wipe queue (data writing library test feature)

Every tag tap increments a 4-byte counter stored on the tag — a block we own exclusively, separate from the `WRITETEST` scratch block 8 and never overlapping sector 39's real NeoBand data. Rather than hardcoding a single block, the firmware's small **data writing library** (`findUsableBlock()` in `src/writelib.cpp`) searches a candidate list — blocks 9, 10, 13, 14 (sectors 2-3) — in order, authenticates each, and picks the first one whose data bytes are all zero (meaning it's either already ours or genuinely untouched). This avoids ever overwriting data already in use on a tag we don't fully control the layout of. If every candidate is occupied by foreign (non-zero) data, no write happens and an error is surfaced instead (see below).

- The physical LCD shows **"Tap count: N"** above the UID bar in the joystick/idle view.
- `tools/virtual_joystick.py`'s status panel mirrors the same count plus a queued-action line.
- Sending `ARM_WIPE` (via the **Queue Wipe (next tap)** button or the raw command box) arms a one-shot reset: the physical screen and the app both switch to **"WIPE QUEUED: next tap resets counter to 0"**, and the *next* tag tapped has its counter zeroed and the queue cleared instead of being incremented — a single tap, then back to normal counting. `DISARM_WIPE` cancels a queued wipe without waiting for a tap.
- Serial markers: `TAP_COUNT uid=... n=<value>`, `WIPE_ARMED`, `WIPE_DISARMED`, `WIPE_DONE uid=... block=<found>`.

## Error surfacing + scanner health check

Two failure modes get surfaced to both the physical LCD and the dev console, not just silently dropped:

- **No free write location**: if `findUsableBlock()` can't find any usable candidate block (all occupied by foreign data), the firmware prints `ERROR no free slot for tap counter (candidates 9,10,13,14 all in use)` over Serial and shows a red **"ERROR: ..."** banner on the LCD status line for a few seconds, instead of touching the tag.
- **Scanner not responding**: every 3s the firmware polls `nfc.getFirmwareVersion()` (distinct from "no tag present," which is normal and constant). If the PN532 itself stops answering, it prints `SCANNER_FAIL` (and `SCANNER_OK` when it recovers), surfaces the same red error banner, and the dev console's status panel flips its "Scanner:" line to **FAILING** and turns the whole panel red.
- Any `ERROR ...` Serial line is picked up generically by `tools/virtual_joystick.py` and shown as a timed red banner in its status panel — new firmware error messages don't need any script changes to show up.

## PC-only mock mode (no board needed)

For UI/fault-state testing without any hardware attached, `tools/virtual_joystick.py` supports a `--mock` flag:

```
python tools/virtual_joystick.py --mock
```

This skips opening a real serial port entirely and instead fakes the firmware's wire protocol from button presses, driving the exact same parsing/rendering/logging code paths as a real device. The window title shows **"MOCK (no board)"** and three extra buttons appear:

- **Simulate Tag Tap** — generates a random fake UID and emits a full synthetic tap transcript (`TAG_BEGIN`/.../`TAG_END`), incrementing the mock tap counter (or resolving a queued wipe) exactly like a real tap would.
- **Scanner: OK/FAILING (toggle)** — flips the mock scanner's health; while FAILING, simulated taps are ignored and the status panel shows the same red "Scanner: FAILING" state a real disconnected/dead PN532 would.
- **Write location: free/BUSY (toggle)** — flips whether the mock's candidate write blocks are "all occupied"; while BUSY, the next simulated tap emits the same `ERROR no free slot...` line the real write library would send if every candidate block were in foreign use, so you can confirm the red error banner without needing a tag that's actually full.

`Write Test` and `Queue Wipe` also work in mock mode (routed through the same mock responder), so the whole GUI can be exercised end-to-end with no board plugged in.

## Native simulator — runs the actual firmware screen/write code on PC (no board needed)

`--mock` above is a hand-written stand-in for the wire protocol. The **native simulator** goes further: it compiles the firmware's real screen-drawing and tap-counter-write logic (`src/scene.*`, `src/writelib.*`) into a small Windows `.exe` and runs *that exact code*, so what you see on the PC is pixel-for-pixel what the ESP32 would draw, not a re-implementation of it.

Shared-code layout:
- `src/gfx_iface.h` / `src/tag_iface.h` — abstract `IGfx` (drawing primitives) and `ITag` (RFID read/write) interfaces.
- `src/scene.h` / `src/scene.cpp` — all LCD drawing (title, status lines, joystick ring, UID bar, uptime clock, error/wipe banners), written only against `IGfx*`.
- `src/writelib.h` / `src/writelib.cpp` — `findUsableBlock()`/tap-counter/wipe logic, written only against `ITag*`.
- On the ESP32, `main.cpp`'s `EspGfxAdapter`/`PN532TagAdapter` wrap the real `Arduino_GFX`/`Adafruit_PN532` objects behind those interfaces. PlatformIO compiles all of `src/*.cpp` normally.
- `sim/native_gfx.h` (`NativeGfx : IGfx`) and `sim/fake_tag.h` (`FakeTag : ITag`, an in-memory block store with busy/fail-auth toggles) are the PC-side adapters. `sim/sim_main.cpp` is a tiny stdin-driven command loop that calls the same `scene*`/`writelib` functions as the firmware and streams `NativeGfx`'s draw calls out as text (`GFXFILL`/`GFXTEXT`/`GFXCIRCLE`/... lines) alongside the existing wire-protocol lines (`TAP_COUNT`, `ERROR`, etc). These simulator-only files live outside `src/` so PlatformIO never sees or builds them.

Build the native simulator (requires MSVC Build Tools — Visual Studio "Desktop development with C++" workload, or standalone Build Tools):

```
powershell tools\build_native_sim.ps1
```

This produces `sim/build/neoband_sim.exe` and compiles `scene.cpp`/`writelib.cpp` together with the sim's own files.

Run it through the same dev console, in native mode:

```
python tools/virtual_joystick.py --native
```

This spawns `neoband_sim.exe`, drives its stdin with the same joystick/button commands as `--mock`, and renders its `GFX*` draw-call stream live on a Tkinter canvas labeled "LCD (native sim — actual firmware screen code)" — showing the real "Hello World" title, status lines, joystick ring/dot, tap count, and UID bar exactly as `scene.cpp` draws them. All of `--mock`'s buttons (Simulate Tag Tap, Scanner toggle, Write-busy toggle, Write Test, Queue Wipe) work the same way, now exercising the real draw/write code instead of a hand-written imitation.

Note: this intentionally broadens one behavior from the original firmware as part of unifying the write path — `handleTap()` in `writelib.cpp` now surfaces a red `ERROR` banner for *any* write failure (auth/read/write failed, not just "no free slot"), where the original `main.cpp` only did this for the no-free-slot case.

## Slot wheel icons + UI mockup (full NeoBand login/play/logout loop, not wired into firmware yet)

`assets/icons_raw/` holds the source art for the slot wheel symbols as provided (mixed webp/png/jpg, solid black or white backgrounds, no alpha). `tools/normalize_icons.py` chroma-keys each one to a transparent background (detects the background color per-image, then un-premultiplies anti-aliased edge pixels so no color fringe is left behind), crops to content, pads to a square, and resizes to a consistent size, writing clean RGBA PNGs to `assets/icons/`:

```
python tools/normalize_icons.py            # size/pad default to 256px / 20px
python tools/normalize_icons.py --size 320  # re-run after dropping in new icons_raw/ art
```

`mockups/slot_machine_mockup.src.html` is a standalone, no-build-step browser mockup of the slot machine screen: three reel columns rendered on an HTML canvas with a "cylindrical drum" illusion (rows are foreshortened and darkened the further they are from the center payline, like symbols curving away on a physical wheel) and a classic staggered spin — left reel stops first, then middle, then right, easing to a stop on the payline. It's a pure UI exploration, independent of the ESP32/native-sim architecture above, meant for fast visual iteration before porting the look into `src/scene.cpp`.

Since some embedded browser previews don't resolve relative `file://` image paths, the actual file to open is the **generated** `mockups/slot_machine_mockup.html`, which has the icons inlined as base64 data URIs so it's fully self-contained:

```
python tools/build_slot_mockup.py   # regenerates slot_machine_mockup.html from the .src.html + assets/icons/
```

Open `mockups/slot_machine_mockup.html` directly in a browser. Edit `slot_machine_mockup.src.html` (not the generated file) and re-run the build script to iterate.

The icon images themselves are texture-mapped onto the cylindrical drum: each icon is sliced into 14 horizontal strips and every strip is projected onto its own point on the curve, so an icon visibly bends top-to-bottom instead of being scaled as one flat rectangle.

### The full UX loop

The reels/cabinet never jump or resize for any of this — only semi-transparent overlay panels appear and disappear on top of the same canvas, matching how the physical screen would behave:

0. **Idle**: reels sit static with an instructional overlay ("Tap NeoBand to log in. Joystick down to spin. Joystick up then tap your NeoBand to sign out."). Every ~30s, and on a joystick-down press while idle, the reels run a purely decorative spin that always lands one of the 3 corp icons (never a jackpot, no score, no popup) so the cabinet never looks frozen. A NeoBand tap during this cosmetic spin interrupts it immediately (the reels ease to a natural-looking stop) and proceeds straight into login — there's nothing riding on a decorative spin, so there's no reason to make someone who just walked up wait for it. If a prior session was force-released without a normal tap-out (see step 5), the overlay also shows an "Unclaimed pot waiting: +N pts" hint.
1. **Tap a NeoBand**: a popup reads "The Dame welcomes &lt;Name&gt;" (or `???!` for an unreadable/corrupt band) for ~2.8s, then a bottom bar slides in showing `<Name> # BANK: <persisted balance>` plus a `LUCKY ROLLS: N` count (banked + anything earned so far this session — both are usable right away), and a separate `POT: N` readout centered just above it for this session's not-yet-banked winnings. A NeoBand only has a brief read opportunity here (and a brief write opportunity at sign-out) — it isn't sitting against the reader for the whole session — so what gets read at this moment is the band's real **persisted balance**, plus any unclaimed pot left behind by a previous abandoned session (merged into the pot and announced with a loot toast).
2. **Joystick down** spins for real and locks out further input until it resolves. A win shows a gold, WoW-style "loot toast" (distinct from the ordinary popup style) instead of a status line. Whenever the logged-in band has lucky spins banked (persisted balance + this session's winnings combined), the cabinet border glows gold and that spin rolls against the boosted lucky odds table, consuming one banked spin regardless of outcome. Everything earned this way accrues in the volatile **session pot**, separate from the persisted bank balance, since there's no NeoBand physically present to write to mid-session. (A **+1 LUCKY SPIN** dev button is also available any time someone's logged in, to quickly check the lucky-mode border/odds without needing an actual jackpot roll first.)
3. **Joystick up** prompts a persistent "Tap your NeoBand to save your winnings, &lt;Name&gt;" popup (the lucky border turns off here even if spins remain) and locks out spinning until the band is tapped again.
4. **Tap to confirm**: the tapped band's id is checked against the one that logged in. Tapping the right band commits the session pot onto that band's persisted balance and shows "Farewell &lt;Name&gt;!", then returns to idle; if the **WRITE FAIL** toggle is on, it instead shows "Failed write, please try again &lt;Name&gt;" and stays in the logout-pending state for a retry tap (no commit happens on a failed write either). A **different** band tapping here is treated as a sign the terminal may have been abandoned — it skips straight into the same recovery challenge described below, with "Wrong NeoBand tapped! If this terminal was abandoned, enter the following combination to claim it:" instead of making someone hunt for a separate button.
5. **Unattended-session recovery**: if nobody ever comes back to tap out (band lost, owner walked off, or a stranger's band gets tapped at step 4), a challenge starts — either automatically (per above) or via **FORGOT TO TAP OUT?** (enabled only while a logout is pending) — matching a randomized 5-step up/down sequence on the joystick (which relabels to DOWN/UP for the duration) to force the session closed. A wrong step shows an error and regenerates a brand-new sequence from scratch — repeated random guessing doesn't shortcut it. The real owner can still tap their own band at any point during the challenge to cancel it and sign out normally instead. On success, the session's pot is **not** written to the stuck band (it was never actually tapped out) — it becomes an unclaimed pot that the next NeoBand to log in (any band) automatically inherits into its own session pot.

Each mock NeoBand (Alice/Helix, Bram/Reboot, Cass/Endline, Drift/no faction, plus an "unknown/corrupt" band) keeps its own persisted balance in memory for the whole browser session, so repeated taps on the same band persist state the way the physical tag would. **WIPE ALL BAND DATA** clears that in-memory store for testing. All of the old manual SPIN / LUCKY MODE / RESET SCORE buttons have been replaced by these simulated-input controls (NeoBand tap buttons, joystick down/up buttons, the recovery button, write-fail + wipe-bands dev toggles).

Landing 3-of-a-kind pays out a tiered win — **Neotropolis** is the **gold JACKPOT** (250 pts + 3 lucky spins), **Resistance** is the **silver SECONDARY JACKPOT** (50 pts + 1 lucky spin), and matching any of the 3 corp icons (reboot/helix/endline) is a normal win worth **25 pts** if it's the logged-in band's own corp or **10 pts** otherwise (which corp lands is always uniform-random regardless of the player's corp — the point value is just a post-hoc comparison). Each spin's outcome tier is rolled directly against a designed probability table (`SPIN_ODDS`), not derived from reel symbol frequency — with only 5 icons, deriving a 1-in-250 jackpot via independent-reel-match math would require per-icon weights that can't coexist with the other tiers' targets (their implied probabilities would sum past 1). Designed odds:

| Outcome | Normal spin | Lucky spin (consumes 1 banked lucky spin) |
|---|---|---|
| Gold jackpot (neotropolis) | 1 in 250 | 1 in 25 |
| Silver jackpot (resistance) | 1 in 50 | 1 in 5 |
| Corp match (own corp 25 pts / other corp 10 pts) | 1 in 10 | guaranteed floor — always at least a corp match |
| No win | remainder | never |

`window.debugForceResult("neotropolis" | "resistance" | <other icon name>)` in the browser devtools console forces the next *scored* spin's result deterministically, for testing a specific tier without waiting on RNG. `window.debugGrantLucky(n)` adds `n` lucky spins to the currently logged-in band, for testing the lucky-border visual and lucky odds without needing to land a jackpot first.

**Known simplifications / assumptions** (prototype only, not specified by the design doc): toggling **WRITE FAIL** only blocks the logout transition and shows the retry message, it doesn't otherwise change the session pot. The unattended-recovery challenge is a fixed 5 up/down steps with no cooldown/lockout between attempts, which a real kiosk would likely want to rate-limit; it's left simple here. The unknown/corrupt band's `???!` display text and the exact ~2.8s greeting delay before the score tab appears are both implementation choices, not user-specified values.

### Reward curve / odds simulator

`tools/simulate_odds.py` simulates a large number of spins against the exact same `SPIN_ODDS` table as the mockup (kept in sync by hand — see the comment at the top of the file) and reports, for both normal and Lucky Mode: the designed probability of each outcome, a Monte Carlo simulated hit count / average gap between occurrences to cross-check those odds are actually what gets rolled, and the expected score per spin:

```
python tools/simulate_odds.py --spins 300000 --seed 42
```

With the current odds, normal-mode expected score is 3.0 pts/spin; Lucky Mode's guaranteed-win floor raises that to 27.6 pts/spin (~9x).

## Tag schema analyzer

`python tools/analyze_tags.py` reads `logs/tags.jsonl` and, per scanned UID, reports: which keys worked per sector, each block's content (empty / manufacturer / value-block / data, with decoded access-bit permissions), a MAD (MIFARE Application Directory) check, and — for Ultralight/NTAG — the capability container and any NDEF content. It also lists which empty, non-trailer blocks are safe to write to without touching existing data.

**Observed NeoBand schema** (UID `8B435C07`, MIFARE Classic 4K, default transport key `FFFFFFFFFFFF` works on all 40 sectors): only sector 39 (blocks 240-242) holds data — a player name (`"Aurora"`), an unidentified field (`"0"`), and a corp/faction name (`"Reboot"`, one of the game's three major corps). Every other block (212 of them) is empty and uses the stock access bits, i.e. safe to write our own data to — but see `KNOWN_FIELDS` in `analyze_tags.py` before writing, in case other NeoBands use more of the tag.

## Reference: the real NeoBand registration app (alleycatassetacquisitions/neoband-app)

There's an actual companion app for writing these bands: [alleycatassetacquisitions/neoband-app](https://github.com/alleycatassetacquisitions/neoband-app). It drives a desktop **D-Logic uFR Zero** USB NFC reader (via a browser extension), not our ESP32 + PN532 — but it targets the same MIFARE Classic 4K tags, so its actual field map is the closest thing we have to a spec for what's on (or meant to be on) a NeoBand.

**Note on sources**: this repo's own `README.md` and `app/keys.js` disagree with each other and with the code that's actually used. `app/map.js`'s `FIELD_MAP` is what `operations.js`/the UI genuinely read and write against, so that's what we treat as authoritative below — `keys.js` looks like partially stale/aspirational scaffolding (see the key-scheme mismatch two bullets down).

| Region | Sectors | Contents |
|---|---|---|
| Factions | 1–15, 17–31 (30 total, sector 16 skipped) | Each faction gets its own sector, 3 free-text fields (blocks 0-2) — e.g. faction 1 "Alleycat" has "Hunter/Bounty", "# of Wins", "Best Draw Time". Most of the other 29 are still placeholder-named ("Faction #6", etc.) in the app's source. Confirmed directly in `map.js`, including the sector-16 skip (its code comment literally says "Sector 16 is skipped as per CSV"). |
| Allegiances | 36–38 (3 total) | **Endline**, **Helix**, **The Resistance** — 15 free-text fields each (blocks 0-14), mostly still generic "Allegiance #N Field M" placeholders. These are **shared per-allegiance stat fields** (e.g. a leaderboard bucket), not a record of which individual band belongs to that allegiance — see below. |
| Reserved | 0, 16, 32–35 | Manufacturer data / MAD / system use — not in `FIELD_MAP` at all; the app never touches these sectors. |
| User data | 39, 15 fields (blocks 0-14) | **Every** block is a named field in `FIELD_MAP.user.fields`, not just block 0. See the corrected breakdown below — this is where we got our first pass at this spec wrong. |

Sector 39's actual field layout, per `map.js` (not just the README prose, which only mentions the username field):

| Block | Field name in `FIELD_MAP.user.fields` |
|---|---|
| 0 | `Username` |
| 1 | `User Field 2` (generic placeholder, no assigned meaning) |
| 2 | `Registration` |
| 3 | **`Allegiance Affiliation`** — the documented place a band's own corp/allegiance is recorded |
| 4–14 | `User Field 5` … `User Field 15` (all generic placeholders) |

`map.js` hardcodes `const NFC_KEY = "FFFFFFFFFFFF"` on every field definition, while `operations.js` actually uses `keys.js` for faction/allegiance sectors (`universalReadKeyA = "A0A1A2A3A4A5"` for reads, per-faction/allegiance `neoKey` Key B for writes) and uses the staff key `FFFFFFFFFFFF` for sector 39 (`Username` and `Allegiance Affiliation`). `keys.js` still disagrees with `map.js` about which sector `faction16` lives in (`keys.js` says 16, `map.js` says 17, consistent with the sector-16 skip rule). On our one real scanned tag, `FFFFFFFFFFFF` authenticated all 40 sectors.

**How this lines up with what we've got, and what doesn't:**
- Good news: it's the same tag family (MIFARE Classic 4K), the plain factory key authenticates every sector (both per the app's own source and per our one real scanned tag), so reading/writing real NeoBands for the slot machine should work without new hardware or secret keys.
- Our earlier read of this spec was wrong on two points, both now corrected: (1) we thought a band's allegiance was identified by *which* of sectors 36-38 had any data written to it — but those sectors hold shared per-allegiance stats, not individual membership; the real per-band signal is the dedicated `Allegiance Affiliation` field in the band's own sector 39 (block 3). (2) sector 39's blocks 4-14 aren't *unmapped* — they're named generic placeholders (`User Field 5` .. `User Field 15`) in `FIELD_MAP.user.fields`. Since the slot machine is strictly networkless, we still claim the tail 3 placeholder fields (blocks 12-14 / absolute 252-254) for our own state — see "Decisions" below for the safety guard and pre-event re-check plan.
- Mismatch — **our one empirically-dumped tag (UID `8B435C07`) doesn't match where the documented schema expects a corp value**: it has `"Reboot"` in block 2 (documented as `Registration`), with block 3 (`Allegiance Affiliation`) empty. Either that tag predates/diverges from this app version, was hand-populated for testing, or `Registration` is being used for double duty. We treat it as a fallback read location, not a second valid schema of its own — see `LEGACY_CORP_BLOCK` in `tools/neoband_schema.py`.
- Mismatch — **our 5 "corp" icons don't match the real 3 allegiances**: the mockup's non-jackpot reel icons are Reboot/Helix/Endline, with Resistance and Neotropolis reserved as the silver/gold jackpots. The real app only knows 3 allegiances — **Endline, Helix, The Resistance** — with no "Reboot" or "Neotropolis" anywhere in its source. "Reboot" *did* show up as a real value on our scanned tag, though, so it's evidently a real in-game name, just not modeled as an "allegiance" in this app (maybe a faction instead, or newer game content the app hasn't caught up to).
- Mismatch — **factions and allegiances are two separate slots** a band can hold at once (30 factions + 3 allegiances + a user-sector `Allegiance Affiliation` field), but our mockup only tracks a single `corp` per mock band. Per the user's direction below, we only care about whichever single value we can actually read.
- Gap — **no points/balance/lucky-spin field exists anywhere**, documented or observed. Our `bandStore` persisted balance is purely a slot-machine invention, and because the machine must run networkless, we store it in the claimed tail placeholder region of sector 39 (see below).

### Decisions: aligning to this repo's spec

- **Faction == corp.** We only care about whichever single identity value is actually readable off a band at scan time; we don't attempt to separately model "faction" vs. "allegiance" as two slots.
- **Reboot and The Resistance are the same corp.** `Reboot` stays the external branding; `"The Resistance"` (and bare `"Resistance"`) is treated as an alias for it, matched case/whitespace-insensitively, same as `Helix`/`Endline`.
- **No corp detected is a non-event.** A band with no recognizable corp data isn't an error — read it as `None`, keep going, and just log the raw value(s) seen (or lack thereof) so a real mismatch is diagnosable later without ever blocking the UX. This is what the `Drift`/no-faction mock band above exercises.
- **Read precedence: documented field first, legacy field as fallback.** We read sector 39's documented `Allegiance Affiliation` field (block 3) first; if it's empty, we fall back to the `Registration` field (block 2) where our one real scanned tag actually had its corp value. If both are present and disagree, we log the conflict and use the documented value, since that's the field the current app actually intends for this.
- **Claimed on-card region for networkless slot-machine state:** Because networkless operation is critical, we claim the tail 3 generic placeholder fields of sector 39 — **blocks 12–14 (absolute 252–254, 48 bytes)**, mapped in `FIELD_MAP.user.fields` as `User Field 13`–`User Field 15`. Picking the end of sector 39 avoids colliding with front fields if `neoband-app` assigns new fields sequentially, and we'll re-check `alleycatassetacquisitions/neoband-app` before the event to confirm they remain unassigned placeholders. Every block we write must begin with the `DAME` magic prefix (`SLOT_MACHINE_MAGIC`), and `slot_machine_region_status()` must be checked on every tap: if any block in 252–254 contains non-`DAME` data, the writer backs off immediately and never overwrites it.

All of the above — corp normalization/aliasing, the documented/legacy reader with conflict logging, the safe-write classifier, and the `DAME`/empty-check guard for blocks 252–254 — is implemented in [`tools/neoband_schema.py`](tools/neoband_schema.py), with unit tests in [`tools/test_neoband_schema.py`](tools/test_neoband_schema.py) (`python tools/test_neoband_schema.py`). It's a reference implementation only — not yet wired into firmware or the HTML mockup.

## Unverified items (not yet tested on hardware)

- CH422G init values (`src/pins.h`: `CH422G_OUT_VALUE 0x0F`) — if the screen stays dark, try other values for backlight (EXIO2).
- RGB panel timing (16 MHz pclk) is copied from commonly used Arduino_GFX settings for this board.
- GPIO43/44 are the board's UART0 pins wired to the CH343: with the PN532 attached the boot log/flashing may disturb it — **disconnect the PN532 while flashing** and check the UART selector switch on the board.
- ADS1115 A2/A3 are unused.
