#include <cassert>
#include <initializer_list>
#include "../firmware/yt2000_csbs/HeadAction.h"
#include "../firmware/yt2000_csbs/LiveLink.h"

static HeadAction begin(HeadAction::Kind kind,HeadPoint point=HeadPoint()) {
  HeadAction action;
  assert(action.begin(1000,kind,1000,7000,2300,990,true,point));
  return action;
}

static void settle(HeadAction &a,uint32_t now) {
  assert(a.opcode(now)==0x33);a.sent(now,0x33);
  for(uint32_t t=now+20;t<=now+280;t+=20){a.feedback(t,a.h,a.v);a.advance(t);}
  assert(a.phase==HeadAction::DONE && a.stopping.stopConfirmed);
}

int main() {
  HeadAction invalid;HeadPoint unknown;
  assert(!invalid.begin(1000,HeadAction::UP,1000,0,0,700,true,unknown));
  assert(!invalid.begin(1000,HeadAction::UP,1000,0,0,990,false,unknown));
  assert(!invalid.begin(1000,HeadAction::UP,6000,0,0,990,true,unknown));
  assert(!invalid.begin(1000,HeadAction::GOTO_A,1000,0,0,990,true,unknown));
  for(auto kind:{HeadAction::UP,HeadAction::DOWN}) {
    auto a=begin(kind);assert(a.opcode(1000)==(kind==HeadAction::UP?0x11:0x13));
    a.sent(1000,a.opcode(1000));
    for(uint32_t t=1020;t<=2000;t+=20){a.feedback(t,7000,2310);a.advance(t);}
    assert(a.phase==HeadAction::STOPPING && a.stopping.reason==SmoothTrial::OK);
    settle(a,2000);
  }
  // Model a head which sends positions only in response to query35. A train
  // containing only 11/13 loses feedback at 250 ms although its motor moves.
  for(auto kind:{HeadAction::UP,HeadAction::DOWN})for(uint32_t duration:{1000u,4000u,5000u}) {
    HeadAction a;
    assert(a.begin(1000,kind,duration,7000,2300,990,true,unknown));
    unsigned requests=0;
    for(uint32_t t=1000;t<=1000+duration;t+=20) {
      const uint8_t op=a.opcode(t);a.sent(t,op);
      if(op==0x35) {
        ++requests;
        // Lost individual radio responses remain tolerable without extending
        // either the freshness or loss watchdog threshold.
        if(requests%3)a.feedback(t,7000,2300+(t-1000)/20);
      }
      a.advance(t);
    }
    assert(a.phase==HeadAction::STOPPING && a.stopping.reason==SmoothTrial::OK);
    assert(a.queryPackets>=duration/40 && a.motionPackets>=duration/40);
    assert(a.maxGapMs<=80);
    settle(a,1000+duration);
  }
  auto lost=begin(HeadAction::UP);lost.sent(1000,0x11);lost.advance(1240);
  assert(lost.stopping.reason==SmoothTrial::FEEDBACK_LOST && lost.opcode(1240)==0x33);
  lost.sent(1240,0x33);lost.advance(3240);
  assert(lost.stopping.phase==SmoothTrial::FAULT && lost.opcode(3240)==0x33);
  lost.stop(3400);assert(lost.stopping.stopAt==1240);
  lost.headOffConfirmed();assert(lost.phase==HeadAction::DONE && !lost.stopping.stopConfirmed);

  auto noMotion=begin(HeadAction::DOWN);noMotion.sent(1000,0x13);
  for(uint32_t t=1020;t<=1700;t+=20){noMotion.feedback(t,7000,2300);noMotion.advance(t);}
  assert(noMotion.stopping.reason==SmoothTrial::NO_MOTION);

  for(auto kind:{HeadAction::SET_A,HeadAction::SET_B}) {
    auto a=begin(kind);assert(a.opcode(1000)==(kind==HeadAction::SET_A?0x43:0x45));
    a.sent(1000,a.opcode(1000));assert(a.opcode(1020)==0x35);
    for(uint32_t t=1020;t<=1400;t+=20){a.feedback(t,7000,2300);a.advance(t);}
    assert(a.phase==HeadAction::STOPPING && a.stopping.reason==SmoothTrial::OK);
    settle(a,1400);
  }
  auto changed=begin(HeadAction::SET_A);changed.sent(1000,0x43);
  changed.feedback(1020,7001,2300);changed.advance(1020);
  assert(changed.stopping.reason==SmoothTrial::UNEXPECTED_MOTION);

  HeadPoint target;target.known=true;target.h=6900;target.v=2400;
  for(auto kind:{HeadAction::GOTO_A,HeadAction::GOTO_B}) {
    auto a=begin(kind,target);assert(a.opcode(1000)==(kind==HeadAction::GOTO_A?0x29:0x2B));
    a.sent(1000,a.opcode(1000));assert(a.opcode(1020)==0x35);
    for(uint32_t t=1020;t<=1400;t+=20){a.feedback(t,6900,2400);a.advance(t);}
    assert(a.reached && a.phase==HeadAction::STOPPING);
    settle(a,1400);
  }
  auto timeout=begin(HeadAction::GOTO_A,target);timeout.sent(1000,0x29);
  for(uint32_t t=1020;t<=61000;t+=20){timeout.feedback(t,6990,2300);timeout.advance(t);}
  assert(!timeout.reached && timeout.stopping.reason==SmoothTrial::TARGET_TIMEOUT);
  settle(timeout,61000);

  auto manual=begin(HeadAction::GOTO_B,target);manual.sent(1000,0x2B);manual.stop(1020);
  assert(manual.stopping.reason==SmoothTrial::MANUAL && !manual.reached);
  settle(manual,1020);
  auto host=begin(HeadAction::UP);host.sent(1000,0x11);host.stop(1020,SmoothTrial::HOST_LOST);
  assert(host.stopping.reason==SmoothTrial::HOST_LOST && host.opcode(1020)==0x33);
  LiveLink link;link.begin(1000);assert(!link.hostLost(1749) && link.hostLost(1750));
  link.feedback(1010);link.feedback(1050);link.feedback(1290);
  assert(link.totalSamples==3 && link.maxGapMs==240 && link.gapCount==1);
  assert(link.samples==1 && !link.qualified(1290));
}
