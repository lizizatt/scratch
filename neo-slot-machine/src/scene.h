#pragma once
#include "gfx_iface.h"
#include <stdint.h>

// Shared "what's on the screen" logic for the joystick/status/UID view. This
// is the exact same code that draws the real ESP32 LCD (via the
// Arduino_GFX-backed adapter in main.cpp) and the PC-side native
// simulator's window (via the protocol-emitting adapter in
// sim/native_gfx.cpp) -- only one implementation to keep in sync.

extern const int SCENE_CX, SCENE_CY, SCENE_R;

// PN532/ADS1115/Propmaker-feather init status, shown on the static Hello World screen.
extern bool sceneAdsOk, sceneNfcOk, scenePropmakerOk;

// Tap counter + wipe queue, surfaced on the status line.
extern uint32_t sceneTapCount;
extern bool sceneWipeArmed;

void sceneDrawRing(IGfx *gfx);
void sceneDrawStatic(IGfx *gfx, uint32_t nowMs);
void sceneDrawJoy(IGfx *gfx, int x, int y, bool pressed);
void sceneDrawUid(IGfx *gfx, const char *uid);
void sceneDrawStatusLine(IGfx *gfx, uint32_t nowMs);
void sceneDrawClock(IGfx *gfx, uint32_t nowMs);

// Sets the active error message with a 5s expiry from nowMs and redraws the
// status line to show it. Callers are responsible for their own logging
// (e.g. Serial.println("ERROR ...") on ESP32, printf on the simulator).
void sceneSetError(IGfx *gfx, const char *msg, uint32_t nowMs);
