// Unit tests for SlotGame state machine and NeoBand write safety.
// Verifies in particular that tapping your own or someone else's band while
// LOGGED_IN never writes anything to either band.
#include "../src/slot_game.h"
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>

class SpyTag : public ITag {
public:
  int writeCalls = 0;
  int lastWriteBlock = -1;
  uint8_t lastWriteData[16] = {0};
  uint8_t blk252[16] = {0};

  bool authenticateBlock(int block) override { return block == 240 || block == 242 || block == 243 || block == 252; }
  bool readBlock(int block, uint8_t out[16]) override {
    if (block == 252) { memcpy(out, blk252, 16); return true; }
    memset(out, 0, 16);
    return true;
  }
  bool writeBlock(int block, const uint8_t data[16]) override {
    writeCalls++;
    lastWriteBlock = block;
    memcpy(lastWriteData, data, 16);
    if (block == 252) memcpy(blk252, data, 16);
    return true;
  }
};

static BandInfo makeBand(uint8_t uid0, const char *name, SlotCorp corp) {
  BandInfo b = {};
  b.uid[0] = uid0; b.uid[1] = 0x11; b.uid[2] = 0x22; b.uid[3] = 0x33;
  b.uidLen = 4;
  snprintf(b.name, sizeof(b.name), "%s", name);
  b.corp = corp;
  b.dmeValid = true;
  return b;
}

int main() {
  SlotGame game;
  game.init(1000);
  assert(game.appState() == STATE_IDLE);

  SpyTag aliceTag, bramTag;
  BandInfo alice = makeBand(0xA1, "Alice", CORP_HELIX);
  BandInfo bram  = makeBand(0xB2, "Bram",  CORP_REBOOT);

  // 1) Login Alice
  game.onBandTapped(alice, &aliceTag, 1100);
  assert(game.appState() == STATE_LOGGED_IN);
  assert(strcmp(game.renderState().playerName, "ALICE") == 0);
  assert(aliceTag.writeCalls == 0);

  // 2) Win a jackpot into pot
  game.forceSpin(ICON_NEOTROPOLIS, 1200);
  for (uint32_t t = 1250; t <= 8500; t += 50) game.tick(t, 50);
  assert(game.renderState().potPoints == 250);
  assert(game.renderState().luckySpins == 3);
  assert(aliceTag.writeCalls == 0);

  // 3) Tapping your OWN band while LOGGED_IN must NOT write anything or log out
  game.onBandTapped(alice, &aliceTag, 8600);
  assert(game.appState() == STATE_LOGGED_IN);
  assert(aliceTag.writeCalls == 0);
  assert(game.renderState().potPoints == 250);

  // 4) Tapping SOMEONE ELSE's band while LOGGED_IN must NOT write anything or switch user
  game.onBandTapped(bram, &bramTag, 8700);
  assert(game.appState() == STATE_LOGGED_IN);
  assert(strcmp(game.renderState().playerName, "ALICE") == 0);
  assert(aliceTag.writeCalls == 0);
  assert(bramTag.writeCalls == 0);
  assert(game.renderState().potPoints == 250);

  // 5) Cash out (JOY_UP -> LOGOUT_PENDING), pull down (JOY_DOWN) cancels back to LOGGED_IN
  game.onJoystick(JOY_UP, false, 8800);
  assert(game.appState() == STATE_LOGOUT_PENDING);
  assert(game.renderState().showNotify);
  assert(strcmp(game.renderState().notifyText, "Tap your NeoBand to cash out") == 0);
  assert(aliceTag.writeCalls == 0);

  game.onJoystick(JOY_DOWN, false, 8850);
  assert(game.appState() == STATE_LOGGED_IN);
  assert(!game.renderState().showNotify);
  assert(aliceTag.writeCalls == 0);

  // 6) Cash out again and tap Alice's band -> writes DAME once
  game.onJoystick(JOY_UP, false, 8900);
  assert(game.appState() == STATE_LOGOUT_PENDING);

  game.onBandTapped(alice, &aliceTag, 8950);
  assert(game.appState() == STATE_IDLE);
  assert(aliceTag.writeCalls == 1);
  assert(aliceTag.lastWriteBlock == 252);
  assert(memcmp(aliceTag.lastWriteData, "DAME", 4) == 0);
  assert(bramTag.writeCalls == 0);

  // 7) Reel physics: every scored spin comes to rest on an integer slot showing the chosen icon,
  // and finishes within 6.5 s.
  {
    SlotGame g;
    g.init(1000);
    SpyTag tag;
    g.onBandTapped(alice, &tag, 1100);
    uint32_t now = 1200;
    for (int n = 0; n < 12; n++) {
      SlotIcon icon = (SlotIcon)(n % SLOT_ICON_COUNT);
      g.forceSpin(icon, now);
      for (uint32_t t = 0; t < 6500; t += 16) { now += 16; g.tick(now, 16); }
      for (int r = 0; r < SLOT_REELS; r++) {
        float p = g.renderState().position[r];
        assert(p == floorf(p));
        int slot = (((int)p % SLOT_STRIP_LEN) + SLOT_STRIP_LEN) % SLOT_STRIP_LEN;
        assert(g.renderState().strip[r][slot] == icon);
      }
      now += 300;
    }
  }

  // 8) Idle attract: the single-reel spin is exactly one full turn, leaving the display unchanged.
  {
    SlotGame g;
    g.init(1000);
    SlotRenderState before = g.renderState();
    float moved = 0;
    for (uint32_t t = 1000; t < 40000; t += 16) {
      g.tick(t, 16);
      for (int r = 0; r < SLOT_REELS; r++) moved += fabsf(g.renderState().position[r] - before.position[r]);
    }
    assert(moved > 0);
    for (int r = 0; r < SLOT_REELS; r++) {
      float d = g.renderState().position[r] - before.position[r];
      assert(fmodf(d, (float)SLOT_STRIP_LEN) == 0.0f);
      assert(memcmp(g.renderState().strip[r], before.strip[r], sizeof(before.strip[r])) == 0);
    }
  }

  printf("All SlotGame tests passed!\n");
  return 0;
}
