#pragma once
#include "slot_renderer.h"
#include "tag_iface.h"
#include <stdint.h>

enum SlotCorp : uint8_t {
  CORP_NONE = 0,
  CORP_HELIX = 1,
  CORP_REBOOT = 2,
  CORP_ENDLINE = 3,
};

enum SlotAppState : uint8_t {
  STATE_IDLE = 0,
  STATE_LOGGED_IN = 1,
  STATE_LOGOUT_PENDING = 2,
  STATE_RECOVERY_CHALLENGE = 3,
};

enum JoyDir : uint8_t {
  JOY_NONE = 0,
  JOY_UP = 1,
  JOY_DOWN = 2,
};

enum SlotSfx : uint8_t {
  SFX_NONE = 0,
  SFX_LOGIN = 1,
  SFX_LOGOUT = 2,
  SFX_CASHOUT_PROMPT = 3,
  SFX_REEL_TICK = 4,
  SFX_REEL_STOP = 5,
  SFX_WIN_TRIVIAL = 6,
  SFX_WIN_FACTION = 7,
  SFX_WIN_SECONDARY = 8,
  SFX_WIN_PRIMARY = 9,
  SFX_CHALLENGE_STEP = 10,
  SFX_ERROR = 11,
};

struct BandInfo {
  uint8_t uid[7];
  uint8_t uidLen;
  char name[32];
  SlotCorp corp;
  uint32_t bankPoints;
  uint32_t luckySpins;
  bool dmeValid;   // true if block 252 is empty or has valid DAME header
  bool dmeBlocked; // true if block 252 has non-DAME foreign data
};

class SlotGame {
public:
  void init(uint32_t nowMs);
  void tick(uint32_t nowMs, uint32_t dtMs);

  // Diagnostic: total physStep() calls since the last reset, for correlating
  // a slow tick() with the detent-coast binary search in planBrake().
  static uint32_t debugPhysStepCount();
  static void debugResetPhysStepCount();

  // Inputs from hardware / virtual joystick / PN532
  void onJoystick(JoyDir dir, bool btnPressedEdge, uint32_t nowMs);
  void onBandTapped(const BandInfo &band, ITag *tagForWrite, uint32_t nowMs);

  // Debug / serial helpers
  void grantLucky(uint32_t n);
  void forceSpin(SlotIcon icon, uint32_t nowMs);
  void forceFactionMatch(uint32_t nowMs);
  void forceNonFactionMatch(uint32_t nowMs);
  void setWriteFail(bool enabled) { simulateWriteFail_ = enabled; }

  const SlotRenderState &renderState() const { return rs_; }
  SlotAppState appState() const { return appState_; }
  SlotSfx popSfx();

private:
  static constexpr int MAX_SFX_QUEUE = 24;
  SlotSfx sfxQueue_[MAX_SFX_QUEUE] = {};
  int sfxHead_ = 0;
  int sfxTail_ = 0;
  void pushSfx(SlotSfx s);
  SlotAppState appState_ = STATE_IDLE;
  SlotRenderState rs_;

  BandInfo currentBand_;
  bool hasBand_ = false;
  uint32_t potPoints_ = 0;
  uint32_t potLucky_ = 0;
  uint32_t unclaimedPoints_ = 0;
  uint32_t unclaimedLucky_ = 0;

  // Reel physics: motor spin-up -> brake/coast over a detent ratchet (see tools/reel_physics_model.py)
  bool reelSpinning_[SLOT_REELS] = {false, false, false};
  float reelVel_[SLOT_REELS] = {0, 0, 0};
  float reelVTarget_[SLOT_REELS] = {0, 0, 0};
  float reelB_[SLOT_REELS] = {0, 0, 0};
  float reelAcc_[SLOT_REELS] = {0, 0, 0};
  int32_t reelSteps_[SLOT_REELS] = {0, 0, 0};
  int32_t reelPlanN_[SLOT_REELS] = {-1, -1, -1};
  bool reelWriteStrip_[SLOT_REELS] = {false, false, false};
  bool reelHasTarget_[SLOT_REELS] = {false, false, false};
  uint8_t chosenStop_[SLOT_REELS] = {0, 0, 0};
  uint32_t stopAtMs_[SLOT_REELS] = {0, 0, 0};
  bool reelStoppedEvt_[SLOT_REELS] = {false, false, false};
  uint32_t lastRestMs_ = 0;

  void beginCoast(int reel, float b, int32_t plannedN);

  // Finding the exact brake drag that lands a reel on its target slot is a 22-step
  // bisection search (11 iterations x 2 edges), each iteration up to 2400 physics
  // sub-steps -- too much to do synchronously in one frame without a visible hitch.
  // Instead it's spread across several frames (BRAKE_STEPS_PER_FRAME iterations each),
  // with the reel left spinning normally in the meantime; see startBrakeSolve().
  struct BrakeSolve {
    bool started = false, active = false;
    float x0 = 0, v0 = 0;
    int32_t target0 = 0;
    int phase = 0; // 0 = solving edge(target0), 1 = solving edge(target0+1)
    int iter = 0;  // iterations completed within the current phase
    float lo = 0.05f, hi = 8.0f;
    float b1 = 0, b2 = 0;
  };
  BrakeSolve brake_[SLOT_REELS];
  void startBrakeSolve(int reel, int exactTargetN);
  void stepBrakeSolve(int reel, int budget);
  void finishBrakeSolve(int reel);

  // Living micro-tics
  float ticVel_[SLOT_REELS] = {0, 0, 0};
  float ticStiff_[SLOT_REELS] = {32.0f, 32.0f, 32.0f};
  float ticDamp_[SLOT_REELS] = {7.8f, 7.8f, 7.8f};
  float nextTicSec_[SLOT_REELS] = {1.5f, 3.0f, 4.5f};
  uint32_t ticHoldUntilMs_ = 0;

  // Spin sequencing
  bool anySpinning_ = false;
  bool decorativeSpin_ = false;
  bool spinUsedLucky_ = false;
  uint32_t spinDoneAtMs_ = 0;
  uint32_t nextIdleSpinAtMs_ = 0;
  uint32_t idleSpinPhase_ = 0;
  int lastSingleReel_ = -1;

  // Visual timers
  float winFlashDecay_ = 0.9f;
  uint32_t notifyUntilMs_ = 0;
  bool notifyPersistent_ = false;
  uint32_t lootUntilMs_ = 0;

  // Recovery challenge
  static constexpr int CHALLENGE_LEN = 5;
  JoyDir challengeSeq_[CHALLENGE_LEN] = {};
  int challengeProg_ = 0;
  bool challengeWrongBand_ = false;
  bool simulateWriteFail_ = false;

  void setAppState(SlotAppState next, uint32_t nowMs);
  void updateHud();
  void showNotify(const char *msg, bool italic, uint16_t color565, bool persistent, uint32_t nowMs, uint32_t durMs = 2600);
  void showLoot(const char *mainText, const char *subText, uint32_t nowMs);
  void performDecorativeSpin(uint32_t nowMs);
  void performSingleReelSpin(uint32_t nowMs);
  void cancelDecorativeSpin();
  void performScoredSpin(SlotIcon *forcedIcon, uint32_t nowMs);
  void resolveScoredSpin(uint32_t nowMs);
  void generateChallenge(bool wrongBand, uint32_t nowMs, bool afterWrongInput = false);
  void renderChallenge(uint32_t nowMs, bool afterWrongInput = false);
  void handleChallengeInput(JoyDir dir, uint32_t nowMs);
  void releaseSession(uint32_t nowMs);
  void commitLogout(ITag *tag, uint32_t nowMs);
};

// Helpers for reading/writing NeoBand sector 39 (blocks 240, 242, 243, 252)
uint16_t corpColor565(SlotCorp c);
SlotCorp normalizeCorpText(const char *raw);
bool readBandFromTag(ITag *tag, const uint8_t *uid, uint8_t uidLen, BandInfo &out);
bool writeBandBalance(ITag *tag, uint32_t points, uint32_t luckySpins);
