#pragma once
#include "../src/tag_iface.h"
#include <string.h>

// In-memory MIFARE-block stand-in for ITag, driven entirely by sim_main.cpp
// so the PC can exercise writelib.cpp's fault paths (a scanner that won't
// authenticate, or a write location already claimed by foreign data)
// without any real hardware.
class FakeTag : public ITag {
  uint8_t blocks[64][16] = {{0}};
  bool failAuth = false;

public:
  // When set, every candidate block looks "occupied by someone else" (bytes
  // 4-15 non-zero) -- simulates the "data write location already in use"
  // fault the user asked to be able to test.
  void setAllBusy(bool busy) {
    for (int b = 0; b < 64; b++) {
      for (int k = 4; k < 16; k++) blocks[b][k] = busy ? 0xAA : 0;
    }
  }
  // Simulates a scanner/tag that won't authenticate at all.
  void setFailAuth(bool fail) { failAuth = fail; }

  bool authenticateBlock(int /*block*/) override { return !failAuth; }
  bool readBlock(int block, uint8_t out[16]) override {
    if (block < 0 || block >= 64) return false;
    memcpy(out, blocks[block], 16);
    return true;
  }
  bool writeBlock(int block, const uint8_t data[16]) override {
    if (block < 0 || block >= 64) return false;
    memcpy(blocks[block], data, 16);
    return true;
  }
};
