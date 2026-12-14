#pragma once
#include <stdint.h>

// Continuous qualification replaces repeated fixed-length probe/preflight waits.
// Any real gap >=200ms restarts the full 3s qualification window.
struct LiveLink {
  static constexpr uint32_t QUALIFY_MS=3000, GAP_MS=200, HOST_MS=750;
  bool active=false;
  uint32_t healthyAt=0,lastFeedback=0,samples=0,lastHost=0;
  uint32_t totalSamples=0,maxGapMs=0,gapCount=0;
  void begin(uint32_t now){*this=LiveLink();active=true;lastHost=now;}
  void heartbeat(uint32_t now){lastHost=now;}
  void feedback(uint32_t now) {
    if(totalSamples) {
      const uint32_t gap=now-lastFeedback;
      if(gap>maxGapMs)maxGapMs=gap;
      if(gap>=GAP_MS)++gapCount;
    }
    if(!samples || uint32_t(now-lastFeedback)>=GAP_MS){healthyAt=now;samples=0;}
    lastFeedback=now;++samples;++totalSamples;
  }
  bool qualified(uint32_t now) const {
    return active && samples>=50 && uint32_t(now-healthyAt)>=QUALIFY_MS &&
        uint32_t(now-lastFeedback)<GAP_MS && !hostLost(now);
  }
  bool hostLost(uint32_t now) const {return active && uint32_t(now-lastHost)>=HOST_MS;}
};
