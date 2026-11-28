// Native PC build of the exact same screen-drawing and tap-counter logic
// that runs on the ESP32 (src/scene.cpp, src/writelib.cpp) -- driven by
// simple text commands on stdin instead of real joystick/PN532 hardware, so
// tools/virtual_joystick.py can render the literal firmware screen output
// without re-implementing any of its drawing logic. See sim/native_gfx.h
// for the stdout drawing protocol and sim/fake_tag.h for the in-memory tag
// store used to exercise the fault-state tests (failing scanner, busy write
// location).
//
// Commands (one per stdin line):
//   J <x> <y> <btn>     joystick position (0-26400 each axis) + button
//   TAP [uidhex]        simulate a tag being presented (default UID cycles)
//   ARM_WIPE            queue a one-shot counter reset on the next tap
//   DISARM_WIPE         cancel a queued wipe
//   SCANFAIL            simulate the scanner going unresponsive
//   SCANOK               simulate the scanner recovering
//   BUSY 1|0            make every tap-counter candidate block look occupied
#include "../src/scene.h"
#include "../src/writelib.h"
#include "native_gfx.h"
#include "fake_tag.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>

static NativeGfx gGfx;
static FakeTag gTag;
static uint32_t gTapSeq = 0;

static uint32_t nowMs() {
  using namespace std::chrono;
  static const auto t0 = steady_clock::now();
  return (uint32_t)duration_cast<milliseconds>(steady_clock::now() - t0).count();
}

static void doTap(const char *uidArg) {
  char uidbuf[16];
  if (uidArg && *uidArg) {
    snprintf(uidbuf, sizeof(uidbuf), "%s", uidArg);
  } else {
    snprintf(uidbuf, sizeof(uidbuf), "%08X", 0xA0000000u + (gTapSeq++));
  }
  printf("TAG_BEGIN uid=%s atqa=0004 sak=08 type=MIFARE Classic 4K\n", uidbuf);

  TapResult r = handleTap(&gTag, sceneWipeArmed);
  if (!r.ok) {
    printf("ERROR %s\n", r.error);
    sceneSetError(&gGfx, r.error, nowMs());
  } else if (r.wiped) {
    sceneTapCount = 0;
    sceneWipeArmed = false;
    printf("WIPE_DONE uid=%s block=%d\n", uidbuf, r.block);
  } else {
    sceneTapCount = r.count;
    printf("TAP_COUNT uid=%s n=%lu block=%d\n", uidbuf, (unsigned long)r.count, r.block);
  }
  sceneDrawUid(&gGfx, uidbuf);
  sceneDrawStatusLine(&gGfx, nowMs());
  printf("TAG_END\n");
}

int main() {
  setvbuf(stdout, nullptr, _IOFBF, 1 << 16);
  sceneAdsOk = true;
  sceneNfcOk = true;
  sceneDrawStatic(&gGfx, nowMs());
  sceneDrawUid(&gGfx, "-");
  printf("GFXFRAME\n");
  fflush(stdout);

  uint32_t lastJoy = 0, lastClock = 0;
  char line[256];
  while (fgets(line, sizeof(line), stdin)) {
    size_t n = strlen(line);
    while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;

    int x, y, b;
    if (sscanf(line, "J %d %d %d", &x, &y, &b) == 3) {
      uint32_t t = nowMs();
      if (t - lastJoy > 60) {
        lastJoy = t;
        sceneDrawJoy(&gGfx, x, y, b != 0);
      }
      if (t - lastClock > 1000) {
        lastClock = t;
        sceneDrawClock(&gGfx, t);
      }
    } else if (strncmp(line, "TAP", 3) == 0) {
      const char *arg = line[3] == ' ' ? line + 4 : "";
      doTap(arg);
    } else if (strcmp(line, "ARM_WIPE") == 0) {
      sceneWipeArmed = true;
      printf("WIPE_ARMED\n");
      sceneDrawStatusLine(&gGfx, nowMs());
    } else if (strcmp(line, "DISARM_WIPE") == 0) {
      sceneWipeArmed = false;
      printf("WIPE_DISARMED\n");
      sceneDrawStatusLine(&gGfx, nowMs());
    } else if (strcmp(line, "SCANFAIL") == 0) {
      sceneNfcOk = false;
      printf("SCANNER_FAIL\n");
      sceneDrawStatic(&gGfx, nowMs());
      sceneDrawUid(&gGfx, "-");
    } else if (strcmp(line, "SCANOK") == 0) {
      sceneNfcOk = true;
      printf("SCANNER_OK\n");
      sceneDrawStatic(&gGfx, nowMs());
      sceneDrawUid(&gGfx, "-");
    } else if (strncmp(line, "BUSY", 4) == 0) {
      int v = 0;
      sscanf(line, "BUSY %d", &v);
      gTag.setAllBusy(v != 0);
    } else if (strncmp(line, "WRITETEST", 9) == 0) {
      int block = 8;
      sscanf(line, "WRITETEST %d", &block);
      // Mirrors main.cpp's writeTest() diagnostic probe closely enough for
      // the dev console's "Write Test" button to behave the same in native
      // mode: write a canary, read it back, then restore to empty.
      uint8_t canary[16] = {0xDE, 0xAD, 0xBE, 0xEF, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12};
      uint8_t after[16] = {0}, zero[16] = {0}, restored[16] = {0};
      gTag.writeBlock(block, canary);
      gTag.readBlock(block, after);
      bool ok = memcmp(canary, after, 16) == 0;
      printf("WRITETEST %d write+readback %s\n", block, ok ? "PASS" : "FAIL");
      gTag.writeBlock(block, zero);
      gTag.readBlock(block, restored);
      bool restoredOk = memcmp(zero, restored, 16) == 0;
      printf("WRITETEST %d restored to empty: %s\n", block, restoredOk ? "ok" : "FAILED (manual check needed!)");
    } else if (strlen(line) > 0) {
      printf("(sim) unrecognized command: %s\n", line);
    }
    printf("GFXFRAME\n");
    fflush(stdout);
  }
  return 0;
}
