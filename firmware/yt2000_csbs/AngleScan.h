#pragma once
#include "AngleDisplay.h"
#include "SmoothTrial.h"

// One continuous horizontal Auto, bounded by observed LCD displacement.
// Cross-zero scans stay disabled until the physical counter rollover is measured.
struct AngleScan {
  enum Phase { IDLE, RUNNING, STOPPING, DONE } phase=IDLE;
  SmoothTrial stopping;
  static constexpr uint32_t MAX_MS=1800000, STALL_MS=3000;
  static constexpr int TOLERANCE=10; // Display tenths, not mechanical accuracy.
  uint32_t started=0,lastFeedback=0,lastMotion=0;
  uint16_t h=0,v=0,startH=0,startV=0;
  int requested=0,travel=0,previous=0;
  bool right=false,startSent=false;
  bool active() const {return phase==RUNNING || phase==STOPPING;}
  bool reached() const {return stopping.stopConfirmed && stopping.reason==SmoothTrial::OK && travel>=requested && travel<=requested+TOLERANCE;}
  bool begin(uint32_t now,bool toRight,int tenths,uint16_t horizontal,uint16_t vertical,
             uint32_t receivedAt,bool qualified) {
    const int origin=AngleDisplay::hTenths(horizontal),target=origin+(toRight?tenths:-tenths);
    if(active() || !qualified || now-receivedAt>=200 || tenths<5 || tenths>1800 ||
        origin<10 || origin>3589 || target<10 || target>3589)return false;
    *this=AngleScan();phase=RUNNING;started=lastMotion=now;lastFeedback=receivedAt;
    right=toRight;requested=tenths;h=startH=horizontal;v=startV=vertical;previous=origin;
    return true;
  }
  void stop(uint32_t now,SmoothTrial::Reason why=SmoothTrial::MANUAL) {
    if(phase!=RUNNING)return;
    stopping.beginStop(now,h,v,lastFeedback);stopping.reason=why;phase=STOPPING;
  }
  void feedback(uint32_t now,uint16_t horizontal,uint16_t vertical) {
    const int current=AngleDisplay::hTenths(horizontal);
    h=horizontal;v=vertical;lastFeedback=now;
    travel=(right?1:-1)*(current-int(AngleDisplay::hTenths(startH)));
    if(phase==STOPPING){stopping.feedback(now,h,v);return;}
    if(phase!=RUNNING || !startSent)return;
    const int step=current-previous;
    if(step>100 || step< -100 || (right?step< -2:step>2) ||
        (v>startV?v-startV:startV-v)>26 || current<0 || current>3599) {
      stop(now,SmoothTrial::UNEXPECTED_MOTION);return;
    }
    if(current!=previous)lastMotion=now;
    previous=current;
    if(travel>=requested)stop(now,SmoothTrial::OK);
  }
  void advance(uint32_t now) {
    if(phase==STOPPING) {stopping.advance(now);if(!stopping.active())phase=DONE;return;}
    if(phase!=RUNNING)return;
    if(now-lastFeedback>=SmoothTrial::LOSS_MS)stop(now,SmoothTrial::FEEDBACK_LOST);
    else if(now-lastMotion>=STALL_MS)stop(now,SmoothTrial::NO_MOTION);
    else if(now-started>=MAX_MS)stop(now,SmoothTrial::TARGET_TIMEOUT);
  }
  uint8_t opcode(uint32_t now) const {
    if(phase==STOPPING)return stopping.opcode(now);
    return phase==RUNNING && !startSent?(right?0x25:0x23):0x35;
  }
  void sent(uint32_t now,uint8_t op) {
    if(phase==STOPPING)stopping.sent(now,op);
    else if(op==0x23 || op==0x25)startSent=true;
  }
  void headOffConfirmed() {
    if(phase==STOPPING && stopping.phase==SmoothTrial::FAULT){stopping.headOffConfirmed();phase=DONE;}
  }
};
