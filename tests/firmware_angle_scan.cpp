#include <cassert>
#include "../firmware/yt2000_csbs/AngleScan.h"

static void settle(AngleScan &s,uint32_t now) {
  assert(s.opcode(now)==0x33);s.sent(now,0x33);
  for(uint32_t t=now+20;t<=now+280;t+=20){s.feedback(t,s.h,s.v);s.advance(t);}
  assert(s.phase==AngleScan::DONE && s.stopping.stopConfirmed);
}

int main() {
  AngleScan s;
  assert(!s.begin(1000,true,600,7000,2300,990,true));
  assert(!s.begin(1000,false,600,1000,2300,990,true));
  assert(!s.begin(1000,true,5,2000,2300,700,true));
  assert(!s.begin(1000,true,5,2000,2300,990,false));
  assert(!s.begin(1000,true,1801,2000,2300,990,true));
  for(int right=0;right<=1;++right) {
    const uint16_t origin=right?2000:5000;
    assert(s.begin(1000,right,600,origin,2300,990,true));
    int starts=0;uint32_t t=1000;
    for(;s.phase==AngleScan::RUNNING && t<200000;t+=20) {
      const uint8_t op=s.opcode(t);if(op==0x23 || op==0x25)++starts;s.sent(t,op);
      const int moved=(t-1000)/100;
      s.feedback(t,origin+(right?moved:-moved),2300);s.advance(t);
    }
    assert(t>6000 && starts==1 && s.phase==AngleScan::STOPPING);
    settle(s,t);assert(s.reached());
  }
  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  s.advance(1240);assert(s.stopping.reason==SmoothTrial::FEEDBACK_LOST);
  s.sent(1240,0x33);s.advance(3240);assert(s.stopping.phase==SmoothTrial::FAULT);
  s.stop(3400);assert(s.stopping.stopAt==1240);
  s.headOffConfirmed();assert(!s.reached() && s.phase==AngleScan::DONE);

  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  for(uint32_t t=1020;t<=4000;t+=20){s.feedback(t,2000,2300);s.advance(t);}
  assert(s.stopping.reason==SmoothTrial::NO_MOTION);settle(s,4000);assert(!s.reached());

  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  s.feedback(1020,1900,2300);assert(s.stopping.reason==SmoothTrial::UNEXPECTED_MOTION);
  settle(s,1020);
  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  s.feedback(1020,2000,2400);assert(s.stopping.reason==SmoothTrial::UNEXPECTED_MOTION);
  settle(s,1020);

  assert(s.begin(1000,true,5,2000,2300,990,true));s.sent(1000,0x25);
  s.feedback(1020,2012,2300);assert(s.phase==AngleScan::STOPPING);
  s.feedback(1040,2050,2300);settle(s,1040);assert(!s.reached()); // Overshoot.

  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  s.stop(1020,SmoothTrial::HOST_LOST);settle(s,1020);assert(!s.reached());
  assert(s.stopping.reason==SmoothTrial::HOST_LOST);
  assert(s.begin(1000,true,50,2000,2300,990,true));s.sent(1000,0x25);
  s.stop(1020);settle(s,1020);assert(s.stopping.reason==SmoothTrial::MANUAL);
}
