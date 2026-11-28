#include "writelib.h"
#include <string.h>

const int COUNTER_CANDIDATES[] = {9, 10, 13, 14};
const int N_COUNTER_CANDIDATES = sizeof(COUNTER_CANDIDATES) / sizeof(COUNTER_CANDIDATES[0]);

int findUsableBlock(ITag *tag, const int *candidates, int n) {
  for (int i = 0; i < n; i++) {
    int block = candidates[i];
    if (!tag->authenticateBlock(block)) continue;
    uint8_t d[16];
    if (!tag->readBlock(block, d)) continue;
    bool usable = true;
    for (int k = 4; k < 16; k++) {
      if (d[k] != 0) { usable = false; break; }
    }
    if (usable) return block;
  }
  return -1;
}

TapResult handleTap(ITag *tag, bool wipeArmed) {
  TapResult r;
  int block = findUsableBlock(tag, COUNTER_CANDIDATES, N_COUNTER_CANDIDATES);
  if (block < 0) {
    r.error = "no free slot for tap counter (candidates 9,10,13,14 all in use)";
    return r;
  }
  if (!tag->authenticateBlock(block)) {
    r.error = "auth FAILED";
    return r;
  }
  if (wipeArmed) {
    uint8_t zero[16] = {0};
    if (!tag->writeBlock(block, zero)) {
      r.error = "wipe write FAILED";
      return r;
    }
    r.ok = true;
    r.wiped = true;
    r.count = 0;
    r.block = block;
    return r;
  }
  uint8_t data[16];
  if (!tag->readBlock(block, data)) {
    r.error = "read FAILED";
    return r;
  }
  // findUsableBlock() already guarantees bytes 4-15 are zero here, so bytes
  // 0-3 are either our existing count or a fresh zero to start from.
  uint32_t count = 0;
  memcpy(&count, data, 4);
  count++;
  uint8_t out[16] = {0};
  memcpy(out, &count, 4);
  if (!tag->writeBlock(block, out)) {
    r.error = "write FAILED";
    return r;
  }
  r.ok = true;
  r.wiped = false;
  r.count = count;
  r.block = block;
  return r;
}
