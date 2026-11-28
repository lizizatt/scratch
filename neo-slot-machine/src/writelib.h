#pragma once
#include "tag_iface.h"
#include <stdint.h>

// Generic "data writing library" used by any field that wants exclusive,
// conflict-safe ownership of a block on a tag whose full layout we don't
// control: tries each candidate in order and returns the first one that's
// usable. Candidate blocks are sectors 2-3, excluding block 8 (the WRITETEST
// scratch block) and the sector trailers (11, 15).
extern const int COUNTER_CANDIDATES[];
extern const int N_COUNTER_CANDIDATES;

// Returns the first candidate block whose bytes 4-15 are all zero (either
// already ours, from a prior write in this same shape, or genuinely never
// written to), or -1 if every candidate is occupied by someone else's data.
int findUsableBlock(ITag *tag, const int *candidates, int n);

struct TapResult {
  bool ok = false;     // false => error is set and nothing was written
  bool wiped = false;  // true => counter was reset to 0 (a queued wipe was consumed)
  uint32_t count = 0;  // new counter value (valid when ok)
  int block = -1;      // block that was used (valid when ok)
  const char *error = nullptr;
};

// Runs on every newly-detected tag, before any dump. Owns only whichever
// block findUsableBlock() picks -- never touches anything else on the tag.
// Normally increments the counter; if wipeArmed is set, instead zeros the
// block (consuming the wipe). If every candidate is already occupied by
// foreign data, returns an error instead of writing anywhere.
TapResult handleTap(ITag *tag, bool wipeArmed);
