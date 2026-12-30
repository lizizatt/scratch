#pragma once

// Shared between the main ESP32-S3 firmware (src/) and the lights+speaker
// sidecar firmware (propmaker_feather/src/), which are separate PlatformIO
// projects (different MCU architectures) and so can't share slot_game.h
// directly. Keep this address in sync with both platformio.ini's comments.
//
// The cue byte values the ESP32 sends over I2C are exactly the SlotSfx enum
// values from src/slot_game.h (SFX_NONE=0 .. SFX_ERROR=11); this file does
// not redefine them to avoid two copies drifting apart.
#define PROPMAKER_I2C_ADDR 0x55
