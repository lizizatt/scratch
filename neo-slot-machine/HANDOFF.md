# neo-slot-machine session handoff (2026-12-30)

Picking this back up: start by reading this, then `git log --oneline -15 -- neo-slot-machine` for context. The physical cabinet (ESP32-S3 main board + Prop-Maker RP2040 feather) is wired up and both boards still have today's firmware flashed, so you can jump straight to testing.

## What's done and verified on hardware

- **Lights + speaker wired in.** Adafruit RP2040 Prop-Maker Feather teed onto the main board's I2C header as a slave at `0x55` (see `propmaker_cues.h`), driving a 100-LED WS2812B strip and a 4Ω/5W speaker through the onboard MAX98357 I2S amp. New sub-project `propmaker_feather/` (separate PlatformIO env, different MCU).
- **Real Dabo audio.** `docs/sfx/*.wav` baked into `propmaker_feather/src/generated/dabo_samples.h` via `tools/bake_dabo_samples.py` (run it again if you touch the source WAVs). The feather runs a small polyphonic mixer (sample voices + synth tone voices) ported from `docs/index.html`'s `triggerSfx()`, replacing the original one-tone-at-a-time bring-up firmware.
- **Fixed: dropped "DABO!" layers on secondary/primary jackpot wins.** Root cause was voice-pool exhaustion (`NUM_SAMPLE_VOICES` was 8, but jackpot needs 14 scheduled layers at once since voices are claimed eagerly at trigger time, not when they actually start sounding). Bumped to 16, added a `VOICE_DROP` log line so this can't go silently missing again. Verified zero drops across secondary/faction/primary in a row.
- **Fixed: audio/light lag spikes.** `strip.show()` costs ~3ms on this 100-LED strip; it was being called on every single reel-tick cue, and dense tick bursts (3 reels ticking close together) stacked multiple 3ms blocks back to back. `showThrottled()` now rate-limits actual `show()` calls to ≥20ms apart; `fill()`/`clear()` into the in-RAM buffer stay unthrottled. Verified fixed via direct `micros()` instrumentation on the feather.
- **Browser debug UI**: built locally for the first time (previously only built by GitHub Actions). `docs/index.html` + the WASM module compiled from `src/slot_game.cpp`/`slot_renderer.cpp`/`sim/wasm_sim.cpp`. To rebuild:
  ```sh
  source /tmp/emsdk/emsdk_env.sh   # emsdk cloned to /tmp/emsdk this session, 3.1.64 pinned to match CI
  cd ~/scratch
  emcc -O3 -std=c++17 neo-slot-machine/src/slot_game.cpp neo-slot-machine/src/slot_renderer.cpp neo-slot-machine/sim/wasm_sim.cpp \
    -s WASM=1 -s ALLOW_MEMORY_GROWTH=1 \
    -s EXPORTED_FUNCTIONS='["_wasm_init","_wasm_tick","_wasm_render","_wasm_tap_band","_wasm_joy","_wasm_write_fail","_wasm_wipe_all","_wasm_grant_lucky","_wasm_force_jackpot","_wasm_force_secondary","_wasm_force_faction","_wasm_force_nonfaction","_wasm_app_state","_wasm_pop_sfx"]' \
    -s EXPORTED_RUNTIME_METHODS='["HEAPU8"]' -s MODULARIZE=1 -s EXPORT_NAME='createSlotFwModule' \
    -o /tmp/neo_slot_site/slot_fw.js
  cp -r neo-slot-machine/docs/* /tmp/neo_slot_site/
  python3 -m http.server 8777 --bind 127.0.0.1 -d /tmp/neo_slot_site
  ```
  (`/tmp/emsdk` and `/tmp/neo_slot_site` are outside the repo and won't survive a reboot -- rerun if gone.)

## NOT done -- known visual bug, needs more work before trusting it

The ESP32's LCD render thread had a separate hitch (up to ~400ms single-frame stalls, isolated to `planBrake()`'s 22-call bisection search that finds the exact brake drag to land a reel on its target slot -- see `FRAME_HITCH`/`physStep` counter instrumentation left in `src/main.cpp` and `SlotGame::debugPhysStepCount()` in `slot_game.h`/`.cpp`). Root cause wasn't nailed down (physStep call count stayed flat while wall time varied up to 8x for the same call count -- probably cross-core cache/flash-bus contention between the Core 0 render worker and Core 1's tight physics loop, not confirmed).

Picked option 3 (keep the reel spinning normally while solving, instead of blocking one frame): `startBrakeSolve()`/`stepBrakeSolve()`/`finishBrakeSolve()` in `slot_game.cpp` now spread the bisection across many frames (`BRAKE_STEPS_PER_FRAME = 2`), freezing the solve's input snapshot (`x0`, `v0`) at the moment the reel's stop deadline is reached but leaving `reelSpinning_` true (and the reel visibly spinning at normal cruise speed) until the solve finishes. `finishBrakeSolve()` then adjusts the target by however many whole slots the reel has physically advanced since the snapshot (relying on the sin() detent force's periodicity in `x`) before calling the existing `beginCoast()`.

**This reduced the single-frame hitch** (confirmed: `tick=` times dropped from up to ~495ms down to tens of ms per `FRAME_HITCH` line), but introduced a visual correctness bug: **the reel visibly settles on one icon, then the icon changes** -- a pop/retcon after it already looks stopped. Not yet diagnosed. Suspects to check first next session:
- The `delta`/periodicity math in `finishBrakeSolve()` (`int32_t delta = lroundf(rs_.position[reel] - s.x0);`) -- verify this is actually landing on the intended slot and not off by one, especially if `v` isn't quite constant during the extra spin frames (deceleration near a natural detent, `ticOffset` interactions).
- Whether `reelWriteStrip_[reel]`'s write (`rs_.strip[reel][slot] = chosenStop_[reel]`) is writing to the slot the reel *actually* physically coasts to, versus a stale/different slot from a previous spin that the renderer was already showing.
- Whether the renderer samples/caches an icon earlier (while still "spinning") that doesn't get invalidated when the strip array is rewritten.

If this can't be sorted out quickly, the safer fallback is to revert just the `startBrakeSolve`/`stepBrakeSolve`/`finishBrakeSolve` change (git history has the original synchronous `planBrake()` to revert to) and come back to the render hitch separately -- the lights/audio fixes above are independent and solid regardless.

## Repro / test commands

Both boards talk over USB serial (`/dev/ttyACM0` = ESP32-S3, `/dev/ttyACM1` = feather, port numbers may shift on replug). PlatformIO lives in `/tmp/pio-venv` (not committed; `python3 -m venv /tmp/pio-venv && PIP_CONFIG_FILE=/dev/null /tmp/pio-venv/bin/pip install platformio` to recreate -- the workspace's global `pip.conf` points at an internal CodeArtifact index that needs `PIP_CONFIG_FILE=/dev/null` to bypass for any ad-hoc installs).

Trigger a scored spin over serial to watch the icon-swap bug:
```sh
# from neo-slot-machine/, after `pio run -e esp32s3 -t upload --upload-port /dev/ttyACM0`
python3 -c "
import serial, time
esp = serial.Serial('/dev/ttyACM0', 115200, timeout=0.2)
esp.write(b'TAP Liz reboot\n'); time.sleep(0.5)
esp.write(b'FORCE_JACKPOT\n'); time.sleep(8)
print(esp.read(16384).decode(errors='replace'))
"
```
Watch the physical LCD during this -- that's how the bug was spotted (not visible from serial logs alone).

The feather (RP2040) drops back into its UF2 bootloader if bumped while wiring -- not a bug, just `cp firmware.uf2 /media/$USER/RPI-RP2/` to reflash. To force a *running* feather back into bootloader without touching it: `python3 -c "import serial,time; s=serial.Serial('/dev/ttyACM1',1200); time.sleep(0.3); s.close()"` (1200-baud touch).
