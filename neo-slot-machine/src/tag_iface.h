#pragma once
#include <stdint.h>

// Minimal MIFARE Classic block I/O abstraction. writelib.cpp's write-library
// logic (findUsableBlock/handleTap) is written only against this interface,
// so it's the exact same code whether it's authenticating/reading/writing a
// real tag through the PN532 (the adapter in main.cpp) or an in-memory fake
// tag in the native simulator (sim/fake_tag.cpp).
class ITag {
public:
  virtual ~ITag() {}
  virtual bool authenticateBlock(int block) = 0;
  virtual bool readBlock(int block, uint8_t out[16]) = 0;
  virtual bool writeBlock(int block, const uint8_t data[16]) = 0;
};
