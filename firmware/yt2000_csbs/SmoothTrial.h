#pragma once
#include <stdint.h>

struct SmoothTrial {
  enum Phase { IDLE, PREFLIGHT, LEFT, STOP_LEFT, PAUSE, RIGHT, STOP_RIGHT, FAULT, DONE } phase=IDLE;
  enum Reason { OK, MANUAL, PREFLIGHT_FAILED, FEEDBACK_LOST, NO_MOTION, UNEXPECTED_MOTION, STOP_UNCONFIRMED, HOST_LOST, TARGET_TIMEOUT } reason=OK;
  static constexpr uint32_t LOSS_MS=250, SETTLED_MS=250, STOP_RETRY_MS=500, STOP_ALARM_MS=2000;
  uint32_t phaseAt=0,lastFeedback=0,feedbackCount=0,moveMs=0,stopAt=0,lastStopSend=0,stableAt=0;
  uint32_t leftAt=0,rightAt=0,leftStopAt=0,rightStopAt=0,stableSamples=0,stopCommands=0;
  uint16_t h=0,v=0,motionH=0,stableH=0,stableV=0,pausedH=0;
  bool full=false,singleRight=false,startSent=false,stopSent=false,moved=false;
  bool leftMoved=false,rightMoved=false,stopConfirmed=false,alarmed=false;
  bool leftStarted=false,rightStarted=false;

  bool active() const { return phase!=IDLE && phase!=DONE; }
  const char* name() const {
    switch(phase) {
      case PREFLIGHT:return "SMOOTH_PREFLIGHT";
      case LEFT:return "SMOOTH_LEFT";
      case STOP_LEFT:return "SMOOTH_STOP_LEFT";
      case PAUSE:return "SMOOTH_PAUSE";
      case RIGHT:return "SMOOTH_RIGHT";
      case STOP_RIGHT:return "SMOOTH_STOP_RIGHT";
      case FAULT:return "SMOOTH_STOP_UNCONFIRMED";
      case DONE:return "SMOOTH_DONE";
      default:return "IDLE";
    }
  }
  bool begin(uint32_t now,uint32_t duration,bool demo,bool right=false) {
    if(active() || duration<1000 || duration>5000)return false;
    *this=SmoothTrial();full=demo;singleRight=right;moveMs=demo?5000:duration;
    phase=PREFLIGHT;phaseAt=lastFeedback=now;return true;
  }
  void feedback(uint32_t now,uint16_t horizontal,uint16_t vertical) {
    h=horizontal;v=vertical;lastFeedback=now;++feedbackCount;
    if((phase==LEFT || phase==RIGHT) && startSent && h!=motionH) {
      moved=true;if(phase==LEFT)leftMoved=true;else rightMoved=true;
    }
    if(phase==STOP_LEFT || phase==STOP_RIGHT || phase==FAULT) {
      if(!stableSamples || h!=stableH || v!=stableV) {
        stableH=h;stableV=v;stableAt=now;stableSamples=1;
      } else ++stableSamples;
    }
  }
  void enterMove(uint32_t now,bool right) {
    phase=right?RIGHT:LEFT;phaseAt=now;startSent=false;moved=false;motionH=h;
    if(right){rightAt=now;rightStarted=true;}else{leftAt=now;leftStarted=true;}
  }
  bool beginQualified(uint32_t now,uint32_t duration,bool right,uint16_t horizontal,
                      uint16_t vertical,uint32_t receivedAt,bool qualified) {
    if(!qualified || uint32_t(now-receivedAt)>=200 || !begin(now,duration,false,right))return false;
    h=horizontal;v=vertical;lastFeedback=receivedAt;enterMove(now,right);return true;
  }
  void beginStop(uint32_t now,uint16_t horizontal,uint16_t vertical,uint32_t receivedAt) {
    *this=SmoothTrial();h=horizontal;v=vertical;lastFeedback=receivedAt;
    phase=LEFT;stop(now);
  }
  void stop(uint32_t now,Reason why=MANUAL) {
    if(!active())return;
    if(reason==OK && why!=OK)reason=why;
    // Repeated host STOP must not postpone the existing stop/alarm deadline.
    if(phase==STOP_LEFT || phase==STOP_RIGHT || phase==FAULT)return;
    const bool right=phase==RIGHT;
    phase=right?STOP_RIGHT:STOP_LEFT;phaseAt=stopAt=now;
    if(right)rightStopAt=now;else leftStopAt=now;
    stopSent=stopConfirmed=false;stableSamples=0;
  }
  uint8_t opcode(uint32_t now) const {
    if((phase==LEFT || phase==RIGHT) && !startSent)return phase==LEFT?0x23:0x25;
    if((phase==STOP_LEFT || phase==STOP_RIGHT || phase==FAULT) &&
        (!stopSent || now-lastStopSend>=STOP_RETRY_MS))return 0x33;
    return 0x35;
  }
  void sent(uint32_t now,uint8_t op) {
    if((phase==LEFT && op==0x23) || (phase==RIGHT && op==0x25)) {
      startSent=true;motionH=h;
    }
    if((phase==STOP_LEFT || phase==STOP_RIGHT || phase==FAULT) && op==0x33) {
      stopSent=true;lastStopSend=now;stableAt=now;stableSamples=0;++stopCommands;
    }
  }
  void advance(uint32_t now) {
    if(!active())return;
    if(phase==PREFLIGHT) {
      if(now-phaseAt<1500)return;
      if(feedbackCount<20 || now-lastFeedback>=200)stop(now,PREFLIGHT_FAILED);
      else enterMove(now,singleRight);
    } else if(phase==LEFT || phase==RIGHT) {
      if(now-lastFeedback>=LOSS_MS)stop(now,FEEDBACK_LOST);
      else if(now-phaseAt>=700 && !moved)stop(now,NO_MOTION);
      else if(now-phaseAt>=moveMs)stop(now,OK);
    } else if(phase==STOP_LEFT || phase==STOP_RIGHT || phase==FAULT) {
      stopConfirmed=stopSent && stableSamples>=4 && now-stableAt>=SETTLED_MS && now-lastFeedback<150;
      if(stopConfirmed) {
        if(reason!=OK || !full || phase==STOP_RIGHT || phase==FAULT)phase=DONE;
        else {phase=PAUSE;phaseAt=stopAt;pausedH=h;}
      } else if(now-stopAt>=STOP_ALARM_MS && phase!=FAULT) {
        alarmed=true;if(reason==OK)reason=STOP_UNCONFIRMED;phase=FAULT;
      }
    } else if(phase==PAUSE) {
      if(now-lastFeedback>=LOSS_MS)stop(now,FEEDBACK_LOST);
      else if(h!=pausedH)stop(now,UNEXPECTED_MOTION);
      else if(now-phaseAt>=3000)enterMove(now,true);
    }
  }
  // The caller may use this only after the operator confirms head power OFF.
  void headOffConfirmed() { if(phase==FAULT){phase=DONE;stopConfirmed=false;} }
};
