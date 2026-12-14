#pragma once
#include <stdint.h>

struct Sequence {
  enum Phase { IDLE, PROBE, PREFLIGHT, LEFT, PAUSE, RIGHT, STOPPING } phase = IDLE;
  uint32_t since = 0, lastFeedback = 0, feedbackCount = 0;
  uint32_t probeDuration = 0;
  bool used = false, refused = false, linkLost = false;
  static constexpr uint32_t MOVE_MS = 5000, PAUSE_MS = 3000;
  static constexpr uint32_t PREFLIGHT_MS = 1500, STOP_MS = 1000, LINK_MS = 250;

  bool begin(uint32_t now, bool demo, uint32_t probeMs = 0) {
    if (phase != IDLE || (demo && used)) return false;
    phase = demo ? PREFLIGHT : PROBE;
    since = lastFeedback = now; feedbackCount = 0;
    probeDuration = probeMs; refused = linkLost = false;
    return true;
  }
  void feedback(uint32_t now) { lastFeedback = now; ++feedbackCount; }
  void stop(uint32_t now) { phase = STOPPING; since = now; }
  void advance(uint32_t now) {
    uint32_t elapsed = now - since;
    if (phase == PROBE && elapsed >= probeDuration) phase = IDLE;
    else if (phase == PREFLIGHT && elapsed >= PREFLIGHT_MS) {
      refused = feedbackCount < 20 || now-lastFeedback >= LINK_MS;
      phase = refused ? STOPPING : LEFT;
      if (!refused) used = true;
      since = now;
    } else if ((phase == LEFT || phase == RIGHT) && now-lastFeedback >= LINK_MS) {
      linkLost = true; stop(now);
    } else if (phase == LEFT && elapsed >= MOVE_MS) {
      phase = PAUSE; since = now;
    } else if (phase == PAUSE && elapsed >= PAUSE_MS) {
      refused = now-lastFeedback >= LINK_MS;
      phase = refused ? STOPPING : RIGHT; since = now;
    } else if (phase == RIGHT && elapsed >= MOVE_MS) stop(now);
    else if (phase == STOPPING && elapsed >= STOP_MS) phase = IDLE;
  }
};
