#pragma once
#include <stdint.h>

// Absolute setting packets captured from the actual CH05 remote. No motion.
struct SpeedTrial {
  bool active=false,confirmed=false,timedOut=false,cancelled=false,sentSetting=false;
  char axis='H';uint8_t targetH=0,targetV=0,observedH=0,observedV=0;
  uint32_t started=0,lastSetting=0,lastFeedback=0,firstMatch=0,matches=0,attempts=0;
  static bool valid(uint8_t v){return v>=1 && v<=8;}
  static bool packet(uint8_t op,uint8_t h,uint8_t v,uint8_t out[10]) {
    if((op!=0x1D && op!=0x1B && op!=0x35) || !valid(h) || !valid(v))return false;
    const uint8_t data[10]={5,op,h,v,0,0,1,2,3,4};
    for(uint8_t i=0;i<10;++i)out[i]=data[i];return true;
  }
  bool begin(uint32_t now,char selected,unsigned value,uint8_t h,uint8_t v) {
    if(active || (selected!='H' && selected!='V') || value<1 || value>8 || !valid(h) || !valid(v))return false;
    *this=SpeedTrial();active=true;axis=selected;started=now;
    observedH=targetH=h;observedV=targetV=v;
    if(axis=='H')targetH=value;else targetV=value;
    return true;
  }
  uint8_t opcode(uint32_t now) const {
    return !sentSetting || now-lastSetting>=500 ? (axis=='H'?0x1D:0x1B) : 0x35;
  }
  void sent(uint32_t now,uint8_t op) {
    if(op==(axis=='H'?0x1D:0x1B)) {
      sentSetting=true;lastSetting=now;matches=0;++attempts;
    }
  }
  void feedback(uint32_t now,uint8_t h,uint8_t v) {
    if(!active || !sentSetting || !valid(h) || !valid(v))return;
    observedH=h;observedV=v;lastFeedback=now;
    if(h==targetH && v==targetV) {if(!matches)firstMatch=now;++matches;}
    else matches=0;
  }
  void advance(uint32_t now) {
    if(!active)return;
    if(matches>=3 && now-firstMatch>=40 && now-lastFeedback<150){confirmed=true;active=false;}
    else if(now-started>=2500){timedOut=true;active=false;}
  }
  void cancel(){active=false;cancelled=true;}
};
