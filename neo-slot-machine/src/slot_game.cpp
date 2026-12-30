#include "slot_game.h"
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

static constexpr int BLK_NAME = 240;         // S39:0 Username
static constexpr int BLK_REGISTRATION = 242; // S39:2 Registration (legacy corp fallback)
static constexpr int BLK_ALLEGIANCE = 243;   // S39:3 Allegiance Affiliation (documented corp)
static constexpr int BLK_DAME_STATE = 252;   // S39:12 User Field 13 (claimed slot state)

static uint16_t make565(uint8_t r, uint8_t g, uint8_t b) {
  return (uint16_t)(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}

uint16_t corpColor565(SlotCorp c) {
  switch (c) {
    case CORP_HELIX:   return make565(0xFF, 0xBA, 0x01); // #ffba01
    case CORP_REBOOT:  return make565(0x02, 0xC2, 0x94); // #02c294
    case CORP_ENDLINE: return make565(0xEF, 0x33, 0x33); // #ef3333
    default:           return 0xFFFF;                    // #ffffff
  }
}

static void cleanAscii(const uint8_t in[16], char *out, size_t outSz) {
  size_t len = 0;
  for (size_t i = 0; i < 16 && len + 1 < outSz; i++) {
    uint8_t c = in[i];
    if (c == 0) break;
    if (c >= 32 && c < 127) out[len++] = (char)c;
  }
  while (len > 0 && out[len - 1] == ' ') len--;
  out[len] = 0;
}

static void trimLower(const char *in, char *out, size_t outSz) {
  while (*in && isspace((unsigned char)*in)) in++;
  size_t len = 0;
  while (*in && len + 1 < outSz) out[len++] = (char)tolower((unsigned char)*in++);
  while (len > 0 && isspace((unsigned char)out[len - 1])) len--;
  out[len] = 0;
}

SlotCorp normalizeCorpText(const char *raw) {
  if (!raw || !raw[0]) return CORP_NONE;
  char buf[32];
  trimLower(raw, buf, sizeof(buf));
  if (strcmp(buf, "helix") == 0) return CORP_HELIX;
  if (strcmp(buf, "endline") == 0) return CORP_ENDLINE;
  if (strcmp(buf, "reboot") == 0 || strcmp(buf, "the resistance") == 0 || strcmp(buf, "resistance") == 0) {
    return CORP_REBOOT;
  }
  return CORP_NONE;
}

static SlotIcon corpToIcon(SlotCorp c) {
  switch (c) {
    case CORP_HELIX:   return ICON_HELIX;
    case CORP_REBOOT:  return ICON_REBOOT;
    case CORP_ENDLINE: return ICON_ENDLINE;
    default:           return ICON_HELIX;
  }
}

static SlotCorp iconToCorp(uint8_t icon) {
  switch (icon) {
    case ICON_HELIX:   return CORP_HELIX;
    case ICON_REBOOT:  return CORP_REBOOT;
    case ICON_ENDLINE: return CORP_ENDLINE;
    default:           return CORP_NONE;
  }
}

static const char *corpDisplayName(SlotCorp c) {
  switch (c) {
    case CORP_HELIX:   return "Helix";
    case CORP_REBOOT:  return "Reboot";
    case CORP_ENDLINE: return "Endline";
    default:           return "Unknown";
  }
}

static uint32_t dameChecksum(uint32_t pts, uint32_t lucky) {
  return (pts ^ (lucky * 0x9E3779B9u) ^ 0x44414D45u);
}

bool readBandFromTag(ITag *tag, const uint8_t *uid, uint8_t uidLen, BandInfo &out) {
  memset(&out, 0, sizeof(out));
  uint8_t ulen = uidLen > 7 ? 7 : uidLen;
  memcpy(out.uid, uid, ulen);
  out.uidLen = ulen;
  snprintf(out.name, sizeof(out.name), "PLAYER");

  if (!tag || !tag->authenticateBlock(BLK_NAME)) return false;

  uint8_t blk[16];
  if (tag->readBlock(BLK_NAME, blk)) {
    char tmp[20];
    cleanAscii(blk, tmp, sizeof(tmp));
    if (tmp[0]) {
      snprintf(out.name, sizeof(out.name), "%s", tmp);
    }
  }

  // Documented corp field first (sector 39 block 3: Allegiance Affiliation),
  // then legacy fallback (sector 39 block 2: Registration).
  SlotCorp corp = CORP_NONE;
  if (tag->readBlock(BLK_ALLEGIANCE, blk)) {
    char tmp[20];
    cleanAscii(blk, tmp, sizeof(tmp));
    corp = normalizeCorpText(tmp);
  }
  if (corp == CORP_NONE && tag->readBlock(BLK_REGISTRATION, blk)) {
    char tmp[20];
    cleanAscii(blk, tmp, sizeof(tmp));
    corp = normalizeCorpText(tmp);
  }
  out.corp = corp;

  // Claimed slot-machine region (block 252): DAME magic guard
  if (tag->readBlock(BLK_DAME_STATE, blk)) {
    bool allZero = true;
    for (int i = 0; i < 16; i++) if (blk[i] != 0) allZero = false;
    if (allZero) {
      out.dmeValid = true;
    } else if (blk[0] == 'D' && blk[1] == 'A' && blk[2] == 'M' && blk[3] == 'E') {
      uint32_t pts = (uint32_t)blk[4] | ((uint32_t)blk[5] << 8) | ((uint32_t)blk[6] << 16) | ((uint32_t)blk[7] << 24);
      uint32_t lck = (uint32_t)blk[8] | ((uint32_t)blk[9] << 8) | ((uint32_t)blk[10] << 16) | ((uint32_t)blk[11] << 24);
      uint32_t chk = (uint32_t)blk[12] | ((uint32_t)blk[13] << 8) | ((uint32_t)blk[14] << 16) | ((uint32_t)blk[15] << 24);
      if (chk == dameChecksum(pts, lck)) {
        out.bankPoints = pts;
        out.luckySpins = lck;
        out.dmeValid = true;
      } else {
        out.dmeBlocked = true;
      }
    } else {
      out.dmeBlocked = true;
    }
  }
  return true;
}

bool writeBandBalance(ITag *tag, uint32_t points, uint32_t luckySpins) {
  if (!tag || !tag->authenticateBlock(BLK_DAME_STATE)) return false;
  uint8_t cur[16];
  if (!tag->readBlock(BLK_DAME_STATE, cur)) return false;
  bool allZero = true;
  for (int i = 0; i < 16; i++) if (cur[i] != 0) allZero = false;
  bool isDame = (cur[0] == 'D' && cur[1] == 'A' && cur[2] == 'M' && cur[3] == 'E');
  if (!allZero && !isDame) return false; // Never overwrite non-DAME data

  uint8_t blk[16];
  blk[0] = 'D'; blk[1] = 'A'; blk[2] = 'M'; blk[3] = 'E';
  blk[4] = (uint8_t)(points & 0xFF);
  blk[5] = (uint8_t)((points >> 8) & 0xFF);
  blk[6] = (uint8_t)((points >> 16) & 0xFF);
  blk[7] = (uint8_t)((points >> 24) & 0xFF);
  blk[8] = (uint8_t)(luckySpins & 0xFF);
  blk[9] = (uint8_t)((luckySpins >> 8) & 0xFF);
  blk[10] = (uint8_t)((luckySpins >> 16) & 0xFF);
  blk[11] = (uint8_t)((luckySpins >> 24) & 0xFF);
  uint32_t chk = dameChecksum(points, luckySpins);
  blk[12] = (uint8_t)(chk & 0xFF);
  blk[13] = (uint8_t)((chk >> 8) & 0xFF);
  blk[14] = (uint8_t)((chk >> 16) & 0xFF);
  blk[15] = (uint8_t)((chk >> 24) & 0xFF);
  return tag->writeBlock(BLK_DAME_STATE, blk);
}

static float rand01() {
  return (float)(rand() & 0x7FFF) / 32768.0f;
}

// Reel physics (units: slots, seconds). A flapper rides a one-tooth-per-slot ratchet, giving a periodic
// detent torque; bearing friction and drag slow the reel. Mirrors tools/reel_physics_model.py.
static constexpr float PH_DT = 1.0f / 480.0f;
static constexpr float PH_A = 9.0f;      // detent strength
static constexpr float PH_LOWB = 3.0f;   // drag that matters at low speed
static constexpr float PH_C = 1.0f;      // Coulomb friction
static constexpr int PH_MAX_STEPS = 2400;
static constexpr float PH_MOTOR_TAU = 0.25f;

static uint32_t gPhysStepCount = 0;

static inline void physStep(float &x, float &v, float b) {
  gPhysStepCount++;
  float a = -PH_A * sinf(6.2831853f * x) - b * v - PH_LOWB * v / (1.0f + v * v * 0.25f)
            - PH_C * v / (fabsf(v) + 0.05f);
  v += a * PH_DT;
  x += v * PH_DT;
}

static inline bool physSettled(float x, float v) {
  return fabsf(v) < 0.04f && fabsf(x - roundf(x)) < 0.03f;
}

static int32_t physCoastN(float x, float v, float b) {
  for (int i = 0; i < PH_MAX_STEPS; i++) {
    physStep(x, v, b);
    if (physSettled(x, v)) break;
  }
  return (int32_t)lroundf(x);
}

void SlotGame::pushSfx(SlotSfx s) {
  if (s == SFX_NONE) return;
  int next = (sfxTail_ + 1) % MAX_SFX_QUEUE;
  if (next == sfxHead_) return; // drop if full
  sfxQueue_[sfxTail_] = s;
  sfxTail_ = next;
}

uint32_t SlotGame::debugPhysStepCount() { return gPhysStepCount; }
void SlotGame::debugResetPhysStepCount() { gPhysStepCount = 0; }

SlotSfx SlotGame::popSfx() {
  if (sfxHead_ == sfxTail_) return SFX_NONE;
  SlotSfx s = sfxQueue_[sfxHead_];
  sfxHead_ = (sfxHead_ + 1) % MAX_SFX_QUEUE;
  return s;
}

void SlotGame::init(uint32_t nowMs) {
  srand(nowMs ^ 0x13572468u);
  slotInitDefaultState(rs_);
  sfxHead_ = 0;
  sfxTail_ = 0;
  hasBand_ = false;
  potPoints_ = 0;
  potLucky_ = 0;
  unclaimedPoints_ = 0;
  unclaimedLucky_ = 0;
  setAppState(STATE_IDLE, nowMs);
}

void SlotGame::setAppState(SlotAppState next, uint32_t nowMs) {
  appState_ = next;
  rs_.showIdlePrompt = (next == STATE_IDLE);
  rs_.showHud = (next == STATE_LOGGED_IN || next == STATE_LOGOUT_PENDING || next == STATE_RECOVERY_CHALLENGE);
  if (next == STATE_IDLE) {
    if (unclaimedPoints_ > 0 || unclaimedLucky_ > 0) {
      if (unclaimedLucky_ > 0) {
        snprintf(rs_.idleSubtext, sizeof(rs_.idleSubtext), "Unclaimed pot waiting: +%lu pts, +%lu lucky",
                 (unsigned long)unclaimedPoints_, (unsigned long)unclaimedLucky_);
      } else {
        snprintf(rs_.idleSubtext, sizeof(rs_.idleSubtext), "Unclaimed pot waiting: +%lu pts",
                 (unsigned long)unclaimedPoints_);
      }
    } else {
      rs_.idleSubtext[0] = 0;
    }
    nextIdleSpinAtMs_ = nowMs + 30000;
  }
  updateHud();
}

void SlotGame::updateHud() {
  if (!hasBand_) return;
  size_t i = 0;
  for (; currentBand_.name[i] && i + 1 < sizeof(rs_.playerName); i++) {
    rs_.playerName[i] = (char)toupper((unsigned char)currentBand_.name[i]);
  }
  rs_.playerName[i] = 0;
  rs_.nameColor565 = corpColor565(currentBand_.corp);
  rs_.bankPoints = (int32_t)currentBand_.bankPoints;
  rs_.luckySpins = (int32_t)(currentBand_.luckySpins + potLucky_);
  rs_.potPoints = (int32_t)potPoints_;
}

void SlotGame::showNotify(const char *msg, bool italic, uint16_t color565, bool persistent, uint32_t nowMs, uint32_t durMs) {
  snprintf(rs_.notifyText, sizeof(rs_.notifyText), "%s", msg);
  rs_.notifyItalic = italic;
  rs_.notifyColor565 = color565;
  rs_.showNotify = true;
  notifyPersistent_ = persistent;
  if (persistent) {
    notifyUntilMs_ = 0;
  } else {
    uint32_t lenDur = 2800u + (uint32_t)strlen(rs_.notifyText) * 80u;
    uint32_t minDur = durMs * 2u;
    notifyUntilMs_ = nowMs + (lenDur > minDur ? lenDur : minDur);
  }
}

void SlotGame::showLoot(const char *mainText, const char *subText, uint32_t nowMs) {
  snprintf(rs_.lootMain, sizeof(rs_.lootMain), "%s", mainText);
  snprintf(rs_.lootSub, sizeof(rs_.lootSub), "%s", subText ? subText : "");
  rs_.showLoot = true;
  lootUntilMs_ = nowMs + 2200;
}

void SlotGame::performDecorativeSpin(uint32_t nowMs) {
  if (anySpinning_) return;
  anySpinning_ = true;
  decorativeSpin_ = true;
  rs_.winFlash = 0.0f;
  static const uint8_t corps[3] = {ICON_HELIX, ICON_REBOOT, ICON_ENDLINE};
  uint8_t icon = corps[rand() % 3];
  for (int i = 0; i < SLOT_REELS; i++) {
    chosenStop_[i] = icon;
    reelSpinning_[i] = true;
    reelHasTarget_[i] = false;
    reelStoppedEvt_[i] = false;
    brake_[i] = BrakeSolve();
    reelVel_[i] = 0.0f;
    reelVTarget_[i] = 14.0f + rand01() * 2.0f;
    reelPlanN_[i] = -1;
    reelWriteStrip_[i] = true;
    stopAtMs_[i] = nowMs + 700 + i * 450;
  }
}

void SlotGame::performSingleReelSpin(uint32_t nowMs) {
  if (anySpinning_) return;
  anySpinning_ = true;
  decorativeSpin_ = true;
  int rIdx = rand() % SLOT_REELS;
  if (rIdx == lastSingleReel_) rIdx = (rIdx + 1) % SLOT_REELS;
  lastSingleReel_ = rIdx;
  for (int i = 0; i < SLOT_REELS; i++) {
    reelSpinning_[i] = false;
    reelHasTarget_[i] = false;
    reelStoppedEvt_[i] = true;
  }
  // One full turn: the display is unchanged, so no strip write; the planner hits start+16 exactly.
  reelSpinning_[rIdx] = true;
  reelStoppedEvt_[rIdx] = false;
  brake_[rIdx] = BrakeSolve();
  reelVel_[rIdx] = 0.0f;
  reelVTarget_[rIdx] = 13.0f;
  reelPlanN_[rIdx] = (int32_t)lroundf(rs_.position[rIdx]) + SLOT_STRIP_LEN;
  reelWriteStrip_[rIdx] = false;
  stopAtMs_[rIdx] = nowMs + 450;
}

void SlotGame::cancelDecorativeSpin() {
  if (!decorativeSpin_) return;
  decorativeSpin_ = false;
  anySpinning_ = false;
  for (int i = 0; i < SLOT_REELS; i++) {
    if (reelSpinning_[i]) {
      reelSpinning_[i] = false;
      reelStoppedEvt_[i] = true;
      brake_[i] = BrakeSolve();
      reelWriteStrip_[i] = false;
      beginCoast(i, 4.0f, -1);
    }
    rs_.ticOffset[i] = 0.0f;
    ticVel_[i] = 0.0f;
  }
}

void SlotGame::performScoredSpin(SlotIcon *forcedIcon, uint32_t nowMs) {
  if (anySpinning_ || !hasBand_) return;
  anySpinning_ = true;
  decorativeSpin_ = false;
  rs_.winFlash = 0.0f;
  spinUsedLucky_ = (currentBand_.luckySpins + potLucky_) > 0;

  if (forcedIcon) {
    for (int i = 0; i < SLOT_REELS; i++) chosenStop_[i] = (uint8_t)*forcedIcon;
  } else {
    float r = rand01();
    bool major = false, secondary = false, corpWin = false;
    if (spinUsedLucky_) {
      if (r < 1.0f / 25.0f) major = true;
      else if (r < 1.0f / 25.0f + 1.0f / 5.0f) secondary = true;
      else corpWin = true;
    } else {
      if (r < 1.0f / 250.0f) major = true;
      else if (r < 1.0f / 250.0f + 1.0f / 50.0f) secondary = true;
      else if (r < 1.0f / 250.0f + 1.0f / 50.0f + 1.0f / 10.0f) corpWin = true;
    }

    if (major) {
      chosenStop_[0] = chosenStop_[1] = chosenStop_[2] = ICON_NEOTROPOLIS;
    } else if (secondary) {
      chosenStop_[0] = chosenStop_[1] = chosenStop_[2] = ICON_RESISTANCE;
    } else if (corpWin) {
      static const uint8_t corps[3] = {ICON_HELIX, ICON_REBOOT, ICON_ENDLINE};
      uint8_t c = corps[rand() % 3];
      chosenStop_[0] = chosenStop_[1] = chosenStop_[2] = c;
    } else {
      for (int i = 0; i < SLOT_REELS; i++) chosenStop_[i] = (uint8_t)(rand() % SLOT_ICON_COUNT);
      if (chosenStop_[0] == chosenStop_[1] && chosenStop_[1] == chosenStop_[2]) {
        chosenStop_[2] = (chosenStop_[2] + 1) % SLOT_ICON_COUNT;
      }
    }
  }

  for (int i = 0; i < SLOT_REELS; i++) {
    reelSpinning_[i] = true;
    reelHasTarget_[i] = false;
    reelStoppedEvt_[i] = false;
    brake_[i] = BrakeSolve();
    reelVel_[i] = 0.0f;
    reelVTarget_[i] = 14.0f + rand01() * 2.0f;
    reelPlanN_[i] = -1;
    reelWriteStrip_[i] = true;
    stopAtMs_[i] = nowMs + 700 + i * 450;
  }
}

void SlotGame::resolveScoredSpin(uint32_t nowMs) {
  anySpinning_ = false;
  ticHoldUntilMs_ = nowMs + 500;
  nextIdleSpinAtMs_ = nowMs + 30000;
  if (spinUsedLucky_ && potLucky_ > 0) {
    potLucky_ -= 1;
  } else if (spinUsedLucky_ && currentBand_.luckySpins > 0) {
    currentBand_.luckySpins -= 1;
  }

  bool allSame = (chosenStop_[0] == chosenStop_[1] && chosenStop_[1] == chosenStop_[2]);
  if (allSame) {
    uint8_t m = chosenStop_[0];
    if (m == ICON_NEOTROPOLIS) {
      rs_.winFlash = 1.85f;
      winFlashDecay_ = 0.52f;
      rs_.winStrobe = true;
      rs_.winFxProgress = 0.0f;
      rs_.winFxIcon = m;
      rs_.winFxScaleQ8 = 255;
      rs_.winFxFull = true;
      rs_.winR = 255; rs_.winG = 211; rs_.winB = 77;
      potPoints_ += 250;
      potLucky_ += 3;
      showLoot("+250", "+3 LUCKY SPINS", nowMs);
      pushSfx(SFX_WIN_PRIMARY);
      if ((rand() % 10) == 0) {
        char fmsg[128];
        int pick = rand() % 3;
        if (pick == 0) snprintf(fmsg, sizeof(fmsg), "The Dame is proud of you, %s.", currentBand_.name);
        else if (pick == 1) snprintf(fmsg, sizeof(fmsg), "The Dame has noticed you, %s.", currentBand_.name);
        else if (rand() & 1) snprintf(fmsg, sizeof(fmsg), "The Dame is pleased, %s.", currentBand_.name);
        else snprintf(fmsg, sizeof(fmsg), "The Dame is pleased.");
        showNotify(fmsg, true, make565(255, 211, 77), false, nowMs, 3200);
      }
    } else if (m == ICON_RESISTANCE) {
      rs_.winFlash = 1.25f;
      winFlashDecay_ = 0.52f;
      rs_.winStrobe = true;
      rs_.winFxProgress = 0.0f;
      rs_.winFxIcon = m;
      rs_.winFxScaleQ8 = 214;
      rs_.winFxFull = true;
      rs_.winR = 224; rs_.winG = 228; rs_.winB = 235;
      potPoints_ += 50;
      potLucky_ += 1;
      showLoot("+50", "+1 LUCKY SPIN", nowMs);
      pushSfx(SFX_WIN_SECONDARY);
      if ((rand() % 10) == 0) {
        char fmsg[160];
        int pick = rand() % 3;
        bool withName = (rand() & 1) != 0;
        if (pick == 0) {
          if (withName) snprintf(fmsg, sizeof(fmsg), "Viva la revolucion, %s!", currentBand_.name);
          else snprintf(fmsg, sizeof(fmsg), "Viva la revolucion!");
        } else if (pick == 1) {
          if (withName) snprintf(fmsg, sizeof(fmsg), "Rebellion is not for the sane, %s.", currentBand_.name);
          else snprintf(fmsg, sizeof(fmsg), "Rebellion is not for the sane.");
        } else {
          snprintf(fmsg, sizeof(fmsg), "The pace of repression outstrips\nour ability to understand it.");
        }
        showNotify(fmsg, true, make565(224, 228, 235), false, nowMs, 3400);
      }
    } else {
      bool ownCorp = (currentBand_.corp != CORP_NONE && (uint8_t)corpToIcon(currentBand_.corp) == m);
      uint32_t pts = ownCorp ? 25 : 10;
      rs_.winFlash = ownCorp ? 0.95f : 0.65f;
      winFlashDecay_ = 0.85f;
      rs_.winStrobe = false;
      rs_.winFxProgress = 0.0f;
      rs_.winFxIcon = m;
      rs_.winFxScaleQ8 = ownCorp ? 192 : 165;
      rs_.winFxFull = ownCorp;
      uint16_t cc = corpColor565(iconToCorp(m));
      rs_.winR = ((cc >> 8) & 0xF8); rs_.winR |= rs_.winR >> 5;
      rs_.winG = ((cc >> 3) & 0xFC); rs_.winG |= rs_.winG >> 6;
      rs_.winB = ((cc << 3) & 0xF8); rs_.winB |= rs_.winB >> 5;
      potPoints_ += pts;
      char buf[16];
      snprintf(buf, sizeof(buf), "+%lu", (unsigned long)pts);
      showLoot(buf, ownCorp ? "(FACTION BONUS)" : "", nowMs);
      pushSfx(ownCorp ? SFX_WIN_FACTION : SFX_WIN_TRIVIAL);
      if (currentBand_.corp != CORP_NONE && (rand() % 20) == 0) {
        char fmsg[160];
        int pick = rand() % 3;
        bool withName = (rand() & 1) != 0;
        const char *myCorp = corpDisplayName(currentBand_.corp);
        const char *landCorp = corpDisplayName(iconToCorp(m));
        if (ownCorp) {
          if (pick == 0) {
            if (withName) snprintf(fmsg, sizeof(fmsg), "Is %s treating you well, %s?", myCorp, currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "Is %s treating you well?", myCorp);
          } else if (pick == 1) {
            if (withName) snprintf(fmsg, sizeof(fmsg), "The Dame would pay you more than %s, %s.", myCorp, currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "The Dame would pay you more than %s.", myCorp);
          } else {
            if (withName) snprintf(fmsg, sizeof(fmsg), "Hope you have some stock options, %s.", currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "Hope you have some stock options.");
          }
        } else {
          if (pick == 0) {
            if (withName) snprintf(fmsg, sizeof(fmsg), "Maybe you should work for %s, %s...", landCorp, currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "Maybe you should work for %s...", landCorp);
          } else if (pick == 1) {
            if (withName) snprintf(fmsg, sizeof(fmsg), "%s stocks on the rise, %s...", landCorp, currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "%s stocks on the rise...", landCorp);
          } else {
            if (withName) snprintf(fmsg, sizeof(fmsg), "Don't tell your superior at %s about this, %s.", myCorp, currentBand_.name);
            else snprintf(fmsg, sizeof(fmsg), "Don't tell your superior at %s about this.", myCorp);
          }
        }
        showNotify(fmsg, true, cc, false, nowMs, 3200);
      }
    }
  }
  updateHud();
}

void SlotGame::generateChallenge(bool wrongBand, uint32_t nowMs, bool afterWrongInput) {
  challengeWrongBand_ = wrongBand;
  challengeProg_ = 0;
  for (int i = 0; i < CHALLENGE_LEN; i++) {
    challengeSeq_[i] = (rand() & 1) ? JOY_UP : JOY_DOWN;
  }
  renderChallenge(nowMs, afterWrongInput);
}

void SlotGame::renderChallenge(uint32_t nowMs, bool afterWrongInput) {
  char glyphs[32] = {0};
  size_t pos = 0;
  for (int i = 0; i < CHALLENGE_LEN && pos + 4 < sizeof(glyphs); i++) {
    // \x01 = up arrow, \x02 = down arrow, \x03 = checkmark (rendered in slot_renderer.cpp)
    char sym = (challengeSeq_[i] == JOY_UP) ? '\x01' : '\x02';
    char outCh = (i < challengeProg_) ? '\x03' : sym;
    if (i > 0) glyphs[pos++] = ' ';
    glyphs[pos++] = outCh;
  }
  glyphs[pos] = 0;
  char msg[128];
  if (afterWrongInput) {
    snprintf(msg, sizeof(msg), "Wrong input! You're not %s!\nEnter combination to claim:\n%s",
             currentBand_.name, glyphs);
  } else {
    snprintf(msg, sizeof(msg), "You're not %s!\nEnter combination to claim:\n%s",
             currentBand_.name, glyphs);
  }
  showNotify(msg, false, make565(255, 224, 130), true, nowMs);
}

void SlotGame::handleChallengeInput(JoyDir dir, uint32_t nowMs) {
  if (dir == JOY_NONE) return;
  if (challengeSeq_[challengeProg_] == dir) {
    challengeProg_++;
    if (challengeProg_ >= CHALLENGE_LEN) {
      pushSfx(SFX_LOGOUT);
      releaseSession(nowMs);
    } else {
      pushSfx(SFX_CHALLENGE_STEP);
      renderChallenge(nowMs, false);
    }
  } else {
    pushSfx(SFX_ERROR);
    generateChallenge(challengeWrongBand_, nowMs, true);
  }
}

void SlotGame::releaseSession(uint32_t nowMs) {
  unclaimedPoints_ += potPoints_;
  unclaimedLucky_ += potLucky_;
  hasBand_ = false;
  potPoints_ = 0;
  potLucky_ = 0;
  showNotify("Session released - pot up for grabs!", false, make565(255, 224, 130), false, nowMs, 2600);
  setAppState(STATE_IDLE, nowMs);
}

void SlotGame::commitLogout(ITag *tag, uint32_t nowMs) {
  if (simulateWriteFail_) {
    pushSfx(SFX_ERROR);
    showNotify("NeoBand write failed - tap again!", false, make565(255, 130, 130), true, nowMs);
    return;
  }
  uint32_t newBank = currentBand_.bankPoints + potPoints_;
  uint32_t newLucky = currentBand_.luckySpins + potLucky_;
  if (tag && !currentBand_.dmeBlocked) {
    if (!writeBandBalance(tag, newBank, newLucky)) {
      pushSfx(SFX_ERROR);
      showNotify("NeoBand write failed!", false, make565(255, 130, 130), true, nowMs);
      return;
    }
  }
  pushSfx(SFX_LOGOUT);
  char msg[160];
  snprintf(msg, sizeof(msg), "Your balance of %lu is on your NeoBand.\nThe Dame will keep her eye on you, %s.",
           (unsigned long)newBank, currentBand_.name);
  showNotify(msg, true, corpColor565(currentBand_.corp), false, nowMs, 3400);
  hasBand_ = false;
  potPoints_ = 0;
  potLucky_ = 0;
  setAppState(STATE_IDLE, nowMs);
}

void SlotGame::onJoystick(JoyDir dir, bool btnPressedEdge, uint32_t nowMs) {
  if (anySpinning_) return;
  if (appState_ == STATE_LOGOUT_PENDING && btnPressedEdge) {
    setAppState(STATE_RECOVERY_CHALLENGE, nowMs);
    generateChallenge(false, nowMs);
    return;
  }
  if (appState_ == STATE_RECOVERY_CHALLENGE) {
    handleChallengeInput(dir, nowMs);
    return;
  }
  if (dir == JOY_DOWN) {
    if (appState_ == STATE_IDLE) {
      performDecorativeSpin(nowMs);
    } else if (appState_ == STATE_LOGGED_IN) {
      performScoredSpin(nullptr, nowMs);
    } else if (appState_ == STATE_LOGOUT_PENDING) {
      pushSfx(SFX_CHALLENGE_STEP);
      rs_.showNotify = false;
      notifyPersistent_ = false;
      setAppState(STATE_LOGGED_IN, nowMs);
    }
  } else if (dir == JOY_UP && appState_ == STATE_LOGGED_IN) {
    pushSfx(SFX_CASHOUT_PROMPT);
    setAppState(STATE_LOGOUT_PENDING, nowMs);
    showNotify("Tap your NeoBand to cash out", false, make565(255, 224, 130), true, nowMs);
  }
}

void SlotGame::onBandTapped(const BandInfo &band, ITag *tagForWrite, uint32_t nowMs) {
  if (anySpinning_) {
    if (decorativeSpin_) cancelDecorativeSpin();
    else return;
  }
  if (appState_ == STATE_IDLE) {
    pushSfx(SFX_LOGIN);
    currentBand_ = band;
    hasBand_ = true;
    potPoints_ = unclaimedPoints_;
    potLucky_ = unclaimedLucky_;
    bool hadUnclaimed = (unclaimedPoints_ > 0 || unclaimedLucky_ > 0);
    unclaimedPoints_ = 0;
    unclaimedLucky_ = 0;
    setAppState(STATE_LOGGED_IN, nowMs);
    char msg[96];
    snprintf(msg, sizeof(msg), (band.bankPoints > 0) ? "The Dame welcomes you back, %s" : "The Dame welcomes you, %s", band.name);
    showNotify(msg, true, corpColor565(band.corp), false, nowMs, 2600);
    if (hadUnclaimed) {
      char mainB[32], subB[32];
      snprintf(mainB, sizeof(mainB), "+%lu UNCLAIMED", (unsigned long)potPoints_);
      if (potLucky_ > 0) snprintf(subB, sizeof(subB), "+%lu LUCKY", (unsigned long)potLucky_);
      else subB[0] = 0;
      showLoot(mainB, subB, nowMs);
    }
    return;
  }
  if (appState_ == STATE_LOGOUT_PENDING || appState_ == STATE_RECOVERY_CHALLENGE) {
    bool sameUid = (band.uidLen == currentBand_.uidLen) && (memcmp(band.uid, currentBand_.uid, band.uidLen) == 0);
    if (sameUid) {
      commitLogout(tagForWrite, nowMs);
    } else {
      pushSfx(SFX_ERROR);
      if (appState_ == STATE_LOGOUT_PENDING) setAppState(STATE_RECOVERY_CHALLENGE, nowMs);
      generateChallenge(true, nowMs);
    }
  }
}

void SlotGame::grantLucky(uint32_t n) {
  if (!hasBand_) return;
  potLucky_ += n;
  updateHud();
}

void SlotGame::forceSpin(SlotIcon icon, uint32_t nowMs) {
  if (appState_ != STATE_LOGGED_IN || anySpinning_) return;
  performScoredSpin(&icon, nowMs);
}

void SlotGame::forceFactionMatch(uint32_t nowMs) {
  if (appState_ != STATE_LOGGED_IN || anySpinning_) return;
  SlotIcon icon = (currentBand_.corp != CORP_NONE) ? corpToIcon(currentBand_.corp) : ICON_HELIX;
  performScoredSpin(&icon, nowMs);
}

void SlotGame::forceNonFactionMatch(uint32_t nowMs) {
  if (appState_ != STATE_LOGGED_IN || anySpinning_) return;
  SlotIcon own = (currentBand_.corp != CORP_NONE) ? corpToIcon(currentBand_.corp) : ICON_HELIX;
  SlotIcon other = (own == ICON_HELIX) ? ICON_REBOOT : ((own == ICON_REBOOT) ? ICON_ENDLINE : ICON_HELIX);
  performScoredSpin(&other, nowMs);
}

void SlotGame::beginCoast(int reel, float b, int32_t plannedN) {
  reelB_[reel] = b;
  reelPlanN_[reel] = plannedN;
  reelAcc_[reel] = 0.0f;
  reelSteps_[reel] = 0;
  reelSpinning_[reel] = false;
  reelHasTarget_[reel] = true;
}

// Finding the exact brake drag for a target slot is an 11-iteration bisection search
// run twice (once each for the target slot and the one after it, so the final blend
// always lands exactly on target -- same math as the old synchronous planBrake()),
// each iteration up to 2400 physics sub-steps. Spread across frames via stepBrakeSolve()
// instead of run all at once, which used to cost up to ~500us per physStep -- compounding
// into a 50-400ms single-frame stall, worst right as a reel hits its stop (see
// FRAME_HITCH profiling notes) -- so the reel is left spinning normally while this runs.
static constexpr int BRAKE_STEPS_PER_FRAME = 2;

void SlotGame::startBrakeSolve(int reel, int exactTargetN) {
  BrakeSolve &s = brake_[reel];
  s = BrakeSolve();
  s.x0 = rs_.position[reel];
  s.v0 = reelVel_[reel];
  s.target0 = exactTargetN >= 0 ? exactTargetN : (int32_t)lroundf(s.x0) + 7 + rand() % 3;
  s.started = true;
  s.active = true;
}

void SlotGame::stepBrakeSolve(int reel, int budget) {
  BrakeSolve &s = brake_[reel];
  for (int k = 0; k < budget && s.active; k++) {
    int32_t n = (s.phase == 0) ? s.target0 : (s.target0 + 1);
    float mid = 0.5f * (s.lo + s.hi);
    float xx = s.x0, vv = s.v0; // physCoastN mutates by reference; solve against the frozen snapshot
    if (physCoastN(xx, vv, mid) >= n) s.lo = mid; else s.hi = mid;
    s.iter++;
    if (s.iter >= 11) {
      if (s.phase == 0) {
        s.b1 = s.lo;
        s.phase = 1;
        s.iter = 0;
        s.lo = 0.05f;
        s.hi = 8.0f;
      } else {
        s.b2 = s.lo;
        s.active = false;
      }
    }
  }
}

void SlotGame::finishBrakeSolve(int reel) {
  BrakeSolve &s = brake_[reel];
  float xx = s.x0, vv = s.v0;
  float b = 0.5f * (s.b1 + s.b2);
  if (physCoastN(xx, vv, b) != s.target0) b = s.b1;

  // The reel kept spinning for real while the solve ran in the background; the detent
  // force is periodic in x (sin(2*pi*x)), so the same b lands however many whole slots
  // further along the reel has actually traveled since the snapshot was taken.
  int32_t delta = (int32_t)lroundf(rs_.position[reel] - s.x0);
  int32_t target = s.target0 + delta;

  if (reelWriteStrip_[reel]) {
    int slot = (((int32_t)target % SLOT_STRIP_LEN) + SLOT_STRIP_LEN) % SLOT_STRIP_LEN;
    rs_.strip[reel][slot] = chosenStop_[reel];
  }
  beginCoast(reel, b, target);
}

void SlotGame::tick(uint32_t nowMs, uint32_t dtMs) {  float rawDt = dtMs / 1000.0f;
  if (rawDt > 0.25f) rawDt = 0.25f;
  float dt = (rawDt > 0.05f) ? 0.05f : rawDt;

  // Idle attract scheduler
  if (appState_ == STATE_IDLE && !anySpinning_ && (int32_t)(nowMs - nextIdleSpinAtMs_) >= 0) {
    if ((idleSpinPhase_ & 1u) == 0) performSingleReelSpin(nowMs);
    else performDecorativeSpin(nowMs);
    idleSpinPhase_++;
    nextIdleSpinAtMs_ = nowMs + 30000;
  }

  // Reel physics (motor spin-up -> brake -> detent coast -> rest) + living tics
  for (int i = 0; i < SLOT_REELS; i++) {
    if (reelSpinning_[i] && !reelStoppedEvt_[i]) {
      if (!brake_[i].started && (int32_t)(nowMs - stopAtMs_[i]) >= 0) {
        startBrakeSolve(i, reelPlanN_[i]);
      }
      if (brake_[i].active) {
        stepBrakeSolve(i, BRAKE_STEPS_PER_FRAME);
      }
      if (brake_[i].started && !brake_[i].active) {
        reelStoppedEvt_[i] = true;
        reelSpinning_[i] = false;
        finishBrakeSolve(i);
      }
    }

    if (reelSpinning_[i]) {
      int32_t prev = (int32_t)floorf(rs_.position[i] + 0.5f);
      float k = dt / PH_MOTOR_TAU;
      if (k > 1.0f) k = 1.0f;
      reelVel_[i] += (reelVTarget_[i] - reelVel_[i]) * k;
      rs_.position[i] += reelVel_[i] * dt;
      if ((int32_t)floorf(rs_.position[i] + 0.5f) != prev) pushSfx(SFX_REEL_TICK);
      rs_.ticOffset[i] *= fmaxf(0.0f, 1.0f - dt * 12.0f);
      ticVel_[i] = 0.0f;
    } else if (reelHasTarget_[i]) {
      rs_.ticOffset[i] *= fmaxf(0.0f, 1.0f - dt * 12.0f);
      ticVel_[i] = 0.0f;
      float x = rs_.position[i], v = reelVel_[i];
      reelAcc_[i] += dt;
      while (reelAcc_[i] >= PH_DT) {
        reelAcc_[i] -= PH_DT;
        int32_t prev = (int32_t)floorf(x + 0.5f);
        physStep(x, v, reelB_[i]);
        reelSteps_[i]++;
        if ((int32_t)floorf(x + 0.5f) != prev) pushSfx(SFX_REEL_TICK);
        if (physSettled(x, v) || reelSteps_[i] >= PH_MAX_STEPS) {
          x = roundf(x);
          v = 0.0f;
          reelHasTarget_[i] = false;
          if (reelWriteStrip_[i]) {
            int slot = (((int32_t)lroundf(x) % SLOT_STRIP_LEN) + SLOT_STRIP_LEN) % SLOT_STRIP_LEN;
            rs_.strip[i][slot] = chosenStop_[i];
          }
          lastRestMs_ = nowMs;
          pushSfx(SFX_REEL_STOP);
          break;
        }
      }
      rs_.position[i] = x;
      reelVel_[i] = v;    } else if (!anySpinning_ && (int32_t)(nowMs - ticHoldUntilMs_) >= 0) {
      nextTicSec_[i] -= dt;
      if (nextTicSec_[i] <= 0.0f) {
        nextTicSec_[i] = 2.4f + rand01() * 4.5f;
        float dir = (rand() & 1) ? 1.0f : -1.0f;
        bool slowTic = (rand() % 3) == 0;
        ticStiff_[i] = slowTic ? 13.0f : 32.0f;
        ticDamp_[i]  = slowTic ? 5.0f  : 7.8f;
        ticVel_[i] += dir * (slowTic ? (0.45f + rand01() * 0.35f) : (0.60f + rand01() * 0.45f));
      }
      float acc = -ticStiff_[i] * rs_.ticOffset[i] - ticDamp_[i] * ticVel_[i];
      ticVel_[i] += acc * dt;
      rs_.ticOffset[i] += ticVel_[i] * dt;
      if (fabsf(rs_.ticOffset[i]) < 0.0002f && fabsf(ticVel_[i]) < 0.001f) {
        rs_.ticOffset[i] = 0.0f;
        ticVel_[i] = 0.0f;
      }
    } else {
      rs_.ticOffset[i] = 0.0f;
      ticVel_[i] = 0.0f;
    }
  }

  bool allRested = true;
  for (int i = 0; i < SLOT_REELS; i++) {
    if (!reelStoppedEvt_[i] || reelHasTarget_[i]) allRested = false;
  }
  if (anySpinning_ && allRested && (int32_t)(nowMs - lastRestMs_) >= 350) {
    if (decorativeSpin_) {
      decorativeSpin_ = false;
      anySpinning_ = false;
      ticHoldUntilMs_ = nowMs + 500;
      nextIdleSpinAtMs_ = nowMs + 30000;
    } else {
      resolveScoredSpin(nowMs);
    }
  }

  // Heartbeat + lucky blend + win flash decay + real-time jackpot FX progress (1.15s)
  if (rs_.winFxProgress >= 0.0f) {
    rs_.winFxProgress += rawDt / 1.15f;
    if (rs_.winFxProgress >= 1.0f) rs_.winFxProgress = -1.0f;
  }
  if (rs_.winFlash > 0.0f) {
    rs_.winFlash = fmaxf(0.0f, rs_.winFlash - rawDt * winFlashDecay_);
  }
  bool luckyActive = (appState_ == STATE_LOGGED_IN || appState_ == STATE_LOGOUT_PENDING)
                  && hasBand_ && ((currentBand_.luckySpins + potLucky_) > 0);
  float targetLucky = luckyActive ? 1.0f : 0.0f;
  float rate = (targetLucky > rs_.luckyBlend) ? 8.0f : 1.8f;
  float k = rawDt * rate;
  if (k > 1.0f) k = 1.0f;
  rs_.luckyBlend += (targetLucky - rs_.luckyBlend) * k;

  float hbHz = 0.52f + 0.56f * rs_.luckyBlend;
  rs_.heartbeatPhase = fmodf(rs_.heartbeatPhase + rawDt * hbHz, 1.0f);

  if (rs_.showNotify && !notifyPersistent_ && (int32_t)(nowMs - notifyUntilMs_) >= 0) {
    rs_.showNotify = false;
  }
  if (rs_.showLoot && (int32_t)(nowMs - lootUntilMs_) >= 0) {
    rs_.showLoot = false;
  }
}
