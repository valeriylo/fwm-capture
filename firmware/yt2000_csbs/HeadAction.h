#pragma once
#include "SmoothTrial.h"

// New radio actions are experimental. A local A/B reference is only committed
// after stationary feedback; the head has no acknowledgement for storing A/B.
struct HeadPoint {
  bool known=false;
  uint16_t h=0,v=0;
};

struct HeadAction {
  enum Kind { UP, DOWN, SET_A, SET_B, GOTO_A, GOTO_B } kind=UP;
  enum Phase { IDLE, RUNNING, STOPPING, DONE } phase=IDLE;
  SmoothTrial stopping;
  uint32_t started=0,lastFeedback=0,duration=0,targetAt=0,targetSamples=0;
  uint32_t queryPackets=0,motionPackets=0,feedbackCount=0,maxGapMs=0;
  uint16_t h=0,v=0,startH=0,startV=0;
  HeadPoint target;
  bool sentCommand=false,moved=false,reached=false,queryNext=false;

  bool active() const {return phase==RUNNING || phase==STOPPING;}
  bool saving() const {return kind==SET_A || kind==SET_B;}
  bool going() const {return kind==GOTO_A || kind==GOTO_B;}
  const char* name() const {
    switch(kind) {
      case UP:return "UP";case DOWN:return "DOWN";
      case SET_A:return "SET_A";case SET_B:return "SET_B";
      case GOTO_A:return "GOTO_A";default:return "GOTO_B";
    }
  }
  static uint16_t difference(uint16_t a,uint16_t b) {return a>b?a-b:b-a;}
  bool atTarget() const {
    // Raw counters, ~0.2 degrees on each LCD axis. No unverified 360 wrap model.
    return target.known && difference(h,target.h)<=4 && difference(v,target.v)<=26;
  }
  bool begin(uint32_t now,Kind requested,uint32_t ms,uint16_t horizontal,
             uint16_t vertical,uint32_t receivedAt,bool qualified,HeadPoint point) {
    if(active() || !qualified || uint32_t(now-receivedAt)>=200 ||
        ((requested==UP || requested==DOWN) && (ms<1000 || ms>5000)) ||
        ((requested==GOTO_A || requested==GOTO_B) && !point.known))return false;
    *this=HeadAction();kind=requested;phase=RUNNING;started=now;
    lastFeedback=receivedAt;h=startH=horizontal;v=startV=vertical;target=point;
    duration=going()?60000:saving()?400:ms;
    return true;
  }
  void feedback(uint32_t now,uint16_t horizontal,uint16_t vertical) {
    const uint32_t gap=now-lastFeedback;if(gap>maxGapMs)maxGapMs=gap;++feedbackCount;
    h=horizontal;v=vertical;lastFeedback=now;
    if(phase==STOPPING){stopping.feedback(now,h,v);return;}
    if(phase!=RUNNING || !sentCommand)return;
    if(going() ? (h!=startH || v!=startV) : v!=startV)moved=true;
    if(going() && atTarget()) {
      if(!targetSamples)targetAt=now;
      ++targetSamples;
    } else targetSamples=0;
  }
  void stop(uint32_t now,SmoothTrial::Reason reason=SmoothTrial::MANUAL) {
    if(phase!=RUNNING)return;
    stopping.beginStop(now,h,v,lastFeedback);stopping.reason=reason;phase=STOPPING;
  }
  void advance(uint32_t now) {
    if(phase==STOPPING) {
      stopping.advance(now);if(!stopping.active())phase=DONE;
      return;
    }
    if(phase!=RUNNING)return;
    if(now-lastFeedback>=SmoothTrial::LOSS_MS)stop(now,SmoothTrial::FEEDBACK_LOST);
    else if(saving()) {
      if(h!=startH || v!=startV)stop(now,SmoothTrial::UNEXPECTED_MOTION);
      else if(sentCommand && now-started>=duration)stop(now,SmoothTrial::OK);
    } else if(going() && sentCommand && targetSamples>=4 && now-targetAt>=250 && now-started>=350) {
      reached=true;stop(now,SmoothTrial::OK);
    } else if(now-started>=700 && !moved && !(going() && atTarget()))stop(now,SmoothTrial::NO_MOTION);
    else if(now-started>=duration)stop(now,going()?SmoothTrial::TARGET_TIMEOUT:SmoothTrial::OK);
  }
  uint8_t opcode(uint32_t now) const {
    if(phase==STOPPING)return stopping.opcode(now);
    if(phase!=RUNNING)return 0x35;
    // Manual motion packets do not substitute for explicit position requests.
    // At PERIOD20, alternate hold and query35: each repeats every 40 ms.
    if(kind==UP || kind==DOWN)return queryNext?0x35:(kind==UP?0x11:0x13);
    if(sentCommand)return 0x35;
    switch(kind) {
      case SET_A:return 0x43;case SET_B:return 0x45;
      case GOTO_A:return 0x29;case GOTO_B:return 0x2B;
      default:return 0x35;
    }
  }
  void sent(uint32_t now,uint8_t opcode) {
    if(opcode==0x35)++queryPackets;
    if(opcode==0x11 || opcode==0x13)++motionPackets;
    if(phase==STOPPING)stopping.sent(now,opcode);
    else if(phase==RUNNING) {
      if(opcode!=0x35)sentCommand=true;
      if(kind==UP || kind==DOWN)queryNext=opcode!=0x35;
    }
  }
  void headOffConfirmed() {
    if(phase==STOPPING && stopping.phase==SmoothTrial::FAULT) {
      stopping.headOffConfirmed();phase=DONE;
    }
  }
};
