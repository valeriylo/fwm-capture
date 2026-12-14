#ifdef CSBS_RASPBERRY
#include "../raspberry/LinuxCompat.h"
#include "../raspberry/LinuxRadio.h"
#else
#include <SPI.h>
#include <RF24.h>
#define packetFormat snprintf
#endif
#include <string.h>
#include "Sequence.h"
#include "RawFrame.h"
#include "SmoothTrial.h"
#include "SpeedTrial.h"
#include "AngleDisplay.h"
#include "LiveLink.h"
#include "HeadAction.h"
#include "AngleScan.h"

#ifndef CSBS_RASPBERRY
class ControlRadio : public RF24 {
 public:
  ControlRadio() : RF24(16,5,4000000) {}
  uint8_t reg(uint8_t r) { return read_register(r); }
  void reg(uint8_t r,uint8_t v) {
    // RF24 1.6.2 exposes reads to subclasses but keeps writes private.
    SPI.beginTransaction(SPISettings(4000000,MSBFIRST,SPI_MODE0));
    digitalWrite(5,LOW);SPI.transfer(0x20|(r&0x1F));SPI.transfer(v);
    digitalWrite(5,HIGH);SPI.endTransaction();
  }
  void address(uint8_t r,uint8_t* data) { read_register(r,data,5); }
  void rawAddress(uint8_t r,const uint8_t* data,uint8_t size) {
    SPI.beginTransaction(SPISettings(8000000,MSBFIRST,SPI_MODE0));digitalWrite(5,LOW);
    SPI.transfer(0x20|r);for(uint8_t i=0;i<size;++i)SPI.transfer(data[i]);
    digitalWrite(5,HIGH);SPI.endTransaction();
  }
  uint8_t fastStatus() {
    SPI.beginTransaction(SPISettings(8000000,MSBFIRST,SPI_MODE0));digitalWrite(5,LOW);
    uint8_t value=SPI.transfer(0xFF);digitalWrite(5,HIGH);SPI.endTransaction();return value;
  }
  void readExact(uint8_t* data,uint8_t count) {
    // RX is ten bytes while the legacy software-frame TX uses fourteen.
    // Bypass RF24's shared cached payload size so no extra bytes are clocked.
    SPI.beginTransaction(SPISettings(4000000,MSBFIRST,SPI_MODE0));digitalWrite(5,LOW);
    SPI.transfer(0x61);for(uint8_t i=0;i<count;++i)data[i]=SPI.transfer(0xFF);
    digitalWrite(5,HIGH);SPI.endTransaction();
  }
  void rawMode(bool rx) {
    // One transaction minimizes the TX->RX turnaround before the head reply.
    SPI.beginTransaction(SPISettings(8000000,MSBFIRST,SPI_MODE0));
    digitalWrite(5,LOW);SPI.transfer(0x23);SPI.transfer(rx?1:3);digitalWrite(5,HIGH);
    digitalWrite(5,LOW);SPI.transfer(0x20);SPI.transfer(rx?0x73:0x72);digitalWrite(5,HIGH);
    SPI.endTransaction();digitalWrite(16,rx?HIGH:LOW);
  }
};
#endif
ControlRadio radio;
Sequence sequence;
SmoothTrial smooth;
bool smoothMode=false;
HeadAction headAction;
HeadPoint pointA,pointB;
bool headMode=false;
AngleScan angleScan;
bool scanMode=false;
bool liveMode=false,liveClosing=false;
LiveLink liveLink;
uint32_t lastLiveReport=0;
SpeedTrial speed;
bool speedMode=false,headSpeedsKnown=false,speedPositionChanged=false;
uint8_t headSpeedH=0,headSpeedV=0;
uint32_t headSpeedsAt=0;
uint16_t speedStartH=0,speedStartV=0;
const uint8_t ADDRESS[] = {0x90,0x70,0x11,0x55,0x05};
const uint16_t MOTION_RUN_MS=100,POSITION_WINDOW_MS=100;
const uint8_t LEFT_DATA[] = {5,0x15,8,8,0,0,1,2,3,4};
const uint8_t RIGHT_DATA[] = {5,0x17,8,8,0,0,1,2,3,4};
// Observed idle/release data. A separate stop opcode has not been established.
const uint8_t IDLE_DATA[] = {5,0x35,8,8,0,0,1,2,3,4};
const uint8_t CONNECT_DATA[] = {5,0x35,0,0,0,0,1,2,3,4};
const uint8_t S_DATA[] = {5,0x33,8,8,0,0,1,2,3,4};
// Captured from this YT-2000 remote in smooth-2026-10-28-03.
const uint8_t AUTO_LEFT_DATA[] = {5,0x23,8,8,0,0,1,2,3,4};
const uint8_t AUTO_RIGHT_DATA[] = {5,0x25,8,8,0,0,1,2,3,4};
// Recorded old state, only for the labelled transmitter test with the HEAD OFF.
const uint8_t REPLAY_DATA[] = {5,0x37,8,8,0x07,0x04,0x0C,0xA5,0xAA,0x55};
bool ready=false,pending=false,stableProbe=false;
bool rawTransport=false,nativeListening=false;
bool hybridMode=false;
bool listenOnly=false;
bool ceTest=false;
bool replayTest=false;
bool ackReplay=false;
bool requestReplay=false,replyRequested=false;
bool acquireLink=false;
bool traceMode=false;
uint32_t traceValid=0,traceEmpty=0,traceRejected=0,traceLogged=0;
uint32_t replyAfter=0;
uint32_t ackReplayQueued=0,ackReplayEvents=0;
uint8_t ceTestLevel=1;
uint32_t ceHighRx=0,ceLowLateRx=0;
uint8_t packetPid=0,headPid=0;
uint8_t feature=6,dynpd=0,channel=41,receiveChannel=40;
uint8_t retryDelay=1,retryCount=1; // 500us accommodates a ten-byte ACK at 1Mbps.
uint8_t periodMs=20;
uint8_t txPower=RF24_PA_LOW;
uint32_t started=0,lastSent=0,packetAt=0,probeEnded=0,lastGap=0;
uint32_t packets=0,acks=0,fails=0,rx=0,bad=0,maxGap=0,logDrop=0;
uint32_t crcBad=0,pidMatch=0,rawTxDone=0;
uint32_t maxRt=0,txTimeout=0;
uint32_t leftSent=0,rightSent=0,stopSent=0;
uint32_t motionPolls=0;
uint32_t autoLeftSent=0,autoRightSent=0,smoothStopSent=0;
uint16_t hRaw=0,vRaw=0;
bool positionKnown=false;
uint32_t positionAt=0;
char command[64];uint8_t commandLength=0;bool overflow=false;

const char* phaseName() {
  if(scanMode)return angleScan.phase==AngleScan::STOPPING?"SCAN_STOPPING":"SCAN_RUNNING";
  if(headMode)return headAction.phase==HeadAction::STOPPING?"HEAD_STOPPING":headAction.name();
  if(speedMode)return "SPEED_WAIT";
  if(smoothMode)return smooth.name();
  switch(sequence.phase) {
    case Sequence::PROBE:return "PROBE_STOP";
    case Sequence::PREFLIGHT:return "PREFLIGHT_STOP";
    case Sequence::LEFT:return "LEFT";
    case Sequence::PAUSE:return "PAUSE_STOP";
    case Sequence::RIGHT:return "RIGHT";
    case Sequence::STOPPING:return "STOP";
    default:return "IDLE";
  }
}

void cancelPacket() {
  if(nativeListening){radio.stopListening();nativeListening=false;}
  radio.ce(false);radio.flush_tx();
  bool ok,fail,rxReady;radio.whatHappened(ok,fail,rxReady);
  if(pending) ++fails;
  pending=false;
}
void off() { cancelPacket();radio.powerDown();radio.setAutoAck(false); }

void nativeEnterRx() {
  radio.ce(false);radio.setChannel(receiveChannel);
  radio.startListening();nativeListening=true;
}

bool configure() {
  if(traceMode) {
    radio.ce(false);radio.stopListening();radio.setAutoAck(false);radio.setRetries(0,0);
    radio.disableDynamicPayloads();radio.disableCRC();radio.setAddressWidth(5);radio.setPayloadSize(32);
    radio.setDataRate(RF24_1MBPS);radio.setChannel(receiveChannel);
    for(uint8_t p=0;p<6;++p)radio.closeReadingPipe(p);
    radio.openReadingPipe(0,ADDRESS);radio.powerUp();radio.flush_rx();radio.flush_tx();
    // RF24 1.6.2 defers the cached pipe0 address write until PRX entry.
    radio.startListening();nativeListening=true;
    uint8_t actual[5];radio.address(0x0A,actual);
    return !memcmp(actual,ADDRESS,5) && radio.reg(1)==0 && radio.reg(4)==0 && radio.reg(3)==3 &&
        radio.reg(0x1C)==0 && radio.reg(0x1D)==0 && radio.reg(0x11)==32 && !(radio.reg(0)&8);
  }
  if(rawTransport && hybridMode) {
    radio.ce(false);radio.stopListening();radio.setAutoAck(false);radio.setRetries(0,0);
    radio.disableDynamicPayloads();radio.setAddressWidth(5);radio.setPayloadSize(14);
    radio.setCRCLength(RF24_CRC_16);radio.setDataRate(RF24_1MBPS);
    radio.setPALevel(static_cast<rf24_pa_dbm_e>(txPower));
    for(uint8_t p=0;p<6;++p)radio.closeReadingPipe(p);
    uint8_t wire[19],shifted[5];RawFrame::encode(IDLE_DATA,0,wire);
    for(uint8_t i=0;i<5;++i)shifted[i]=wire[4-i];
    radio.openWritingPipe(shifted);radio.openReadingPipe(0,ADDRESS);
    radio.reg(0x11,10);radio.setAutoAck(0,true);radio.powerUp();
    radio.flush_rx();radio.flush_tx();radio.setChannel(receiveChannel);radio.startListening();
    nativeListening=false; // All hybrid mode switches use explicit registers.
    uint8_t actual[5];radio.address(0x0A,actual);
    return !memcmp(actual,ADDRESS,5) && radio.reg(0)==0x7F && radio.reg(1)==1 &&
        radio.reg(3)==3 && radio.reg(4)==0 && radio.reg(0x11)==10 &&
        radio.reg(0x1C)==0 && radio.reg(0x1D)==0;
  }
  if(rawTransport) {
    radio.ce(false);radio.stopListening();radio.setAutoAck(false);radio.setRetries(0,0);
    radio.disableDynamicPayloads();radio.disableCRC();radio.setAddressWidth(5);radio.setPayloadSize(14);
    radio.setDataRate(RF24_1MBPS);radio.setPALevel(static_cast<rf24_pa_dbm_e>(txPower));radio.setChannel(channel);
    for(uint8_t p=0;p<6;++p)radio.closeReadingPipe(p);
    uint8_t wire[19],shiftedSPI[5];RawFrame::encode(IDLE_DATA,0,wire);
    for(uint8_t i=0;i<5;++i)shiftedSPI[i]=wire[4-i];
    radio.openWritingPipe(shiftedSPI);
    const uint8_t suffixSPI[3]={0x90,0x70,0x11};
    radio.rawAddress(0x0A,suffixSPI,3);radio.reg(2,1);
    radio.powerUp();radio.flush_rx();radio.flush_tx();
    radio.setChannel(receiveChannel);radio.rawMode(true);
    return radio.reg(1)==0 && radio.reg(4)==0 && radio.reg(3)==1 && radio.reg(0)==0x73 &&
        radio.reg(0x1C)==0 && radio.reg(0x1D)==0 && radio.reg(0x11)==14;
  }
  radio.stopListening();radio.setRetries(retryDelay,retryCount);radio.disableDynamicPayloads();
  radio.setAddressWidth(5);radio.setPayloadSize(10);radio.setCRCLength(RF24_CRC_16);
  radio.setDataRate(RF24_1MBPS);radio.setPALevel(static_cast<rf24_pa_dbm_e>(txPower));radio.setChannel(channel);
  for(uint8_t p=0;p<6;++p)radio.closeReadingPipe(p);
  radio.openWritingPipe(ADDRESS);radio.openReadingPipe(0,ADDRESS);
  // setAutoAck(false) also disables ACK payload in RF24; set the pipe mask
  // before enabling/overriding FEATURE so readback matches the tested mode.
  radio.setAutoAck(false);radio.setAutoAck(0,true);
  // RF24's helper couples ACK payload with DPL. Override the hardware
  // registers explicitly to compare fixed-width ACK reception separately.
  // Library writes/reads still request exactly the known ten data bytes.
  if(feature&2)radio.enableAckPayload();
  else if(feature&4)radio.enableDynamicPayloads();
  radio.reg(0x1D,feature);radio.reg(0x1C,dynpd);
  radio.powerUp();
  radio.stopListening();radio.flush_rx();radio.flush_tx();
  uint8_t actual[5],actualTx[5];radio.address(0x0A,actual);radio.address(0x10,actualTx);
  return !memcmp(actual,ADDRESS,5) && !memcmp(actualTx,ADDRESS,5) && radio.reg(3)==3 && radio.reg(1)==1 &&
      radio.reg(4)==((retryDelay<<4)|retryCount) && radio.reg(5)==channel && radio.reg(0x1D)==feature &&
      radio.reg(0x1C)==dynpd && radio.reg(0x11)==10 && (radio.reg(0)&15)==14;
}

void angleStatus() {
  if(!positionKnown) {
    Serial.println("ANGLES known=0 fresh=0 age_ms=NA H=NA V=NA model=LCD_EMPIRICAL_V1");return;
  }
  const uint32_t now=millis();
  const uint16_t h=AngleDisplay::hTenths(hRaw),v=AngleDisplay::vTenths(vRaw);
  Serial.printf("ANGLES known=1 fresh=%u age_ms=%lu H=%03u.%u V=%03u.%u H_raw=%u V_raw=%u model=LCD_EMPIRICAL_V1\n",
      AngleDisplay::fresh(positionKnown,now,positionAt),now-positionAt,h/10,h%10,v/10,v%10,hRaw,vRaw);
}

void status() {
  Serial.printf("STATUS ready=%u phase=%s used=%u stable_probe=%u TX_RF=%u CONFIG=%02X EN_AA=%02X FEATURE=%02X DYNPD=%02X RETR=%02X H_raw=%u V_raw=%u transport=%s RF_REG=%u RF_SETUP=%02X AW=%02X FIFO=%02X IRQ=%02X RX_RF=%u OBSERVE_TX=%02X CE_GPIO=%u\n",
      ready,phaseName(),sequence.used,stableProbe,channel,radio.reg(0),radio.reg(1),
      radio.reg(0x1D),radio.reg(0x1C),radio.reg(4),hRaw,vRaw,traceMode?"PASSIVE_TRACE":hybridMode?"HYBRID_FULL_RX":rawTransport?"RAW_SW_CRC":"NATIVE",
      radio.reg(5),radio.reg(6),radio.reg(3),radio.reg(0x17),radio.reg(7),receiveChannel,radio.reg(8),digitalRead(16));
  uint8_t addr[5];radio.address(0x10,addr);Serial.print("TX_ADDR_SPI=");
  for(uint8_t b:addr)Serial.printf("%02X",b);Serial.printf(" power=%u\n",txPower);
  radio.address(0x0A,addr);Serial.print("RX_ADDR_SPI=");
  for(uint8_t b:addr)Serial.printf("%02X",b);Serial.printf(" width=%u\n",radio.reg(0x11));
  Serial.printf("SPEED_STATE known=%u H=%u V=%u age_ms=%lu\n",headSpeedsKnown,headSpeedH,headSpeedV,headSpeedsKnown?millis()-headSpeedsAt:0);
  angleStatus();
}

void finish(Sequence::Phase before) {
  const uint32_t now=millis();
  if(before==Sequence::PROBE) {
    stableProbe=!listenOnly && !replayTest && sequence.probeDuration>=3000 && sequence.feedbackCount>=50 &&
        maxGap<200 && now-sequence.lastFeedback<200;
    probeEnded=now;
  }
  off();
  if(traceMode)Serial.printf("TRACE_DONE valid10=%lu empty_ack=%lu crc_reject=%lu logged=%lu no_command_tx=1 auto_ack=0\n",traceValid,traceEmpty,traceRejected,traceLogged);
  if(ackReplay)Serial.printf("ACK_REPLAY_DONE queued=%lu tx_ds_events=%lu simulated=1 head_required_off=1\n",ackReplayQueued,ackReplayEvents);
  Serial.printf("POSITION_POLL_DONE motion_polls=%lu run_ms=%u query_ms=%u\n",motionPolls,MOTION_RUN_MS,POSITION_WINDOW_MS);
  Serial.printf("DONE refused=%u link_lost=%u stable_probe=%u used=%u packets=%lu ack=%lu fail=%lu rx=%lu feedback=%lu bad=%lu max_gap_ms=%lu left_sent=%lu right_sent=%lu stop_sent=%lu log_drop=%lu H_raw=%u V_raw=%u sw_crc_bad=%lu pid_match=%lu raw_tx_done=%lu ce_high_rx=%lu ce_low_late_rx=%lu max_rt=%lu tx_timeout=%lu radio=POWER_DOWN\n",
      sequence.refused,sequence.linkLost,stableProbe,sequence.used,packets,acks,fails,rx,
      sequence.feedbackCount,bad,maxGap,leftSent,rightSent,stopSent,logDrop,hRaw,vRaw,crcBad,pidMatch,rawTxDone,ceHighRx,ceLowLateRx,maxRt,txTimeout);
}

void begin(bool demo,unsigned seconds=0,bool listen=false,bool phantomAck=false,bool trace=false) {
  if(!ready || sequence.phase!=Sequence::IDLE || (demo && (sequence.used || !stableProbe || millis()-probeEnded>30000)) ||
      (!demo && (seconds<1 || seconds>300))) {
    Serial.println("REFUSED need_idle_ready_and_recent_stable_probe_for_DEMO");return;
  }
  listenOnly=listen;
  if(listenOnly)stableProbe=false;
  replayTest=false;
  ackReplay=false;ackReplayQueued=ackReplayEvents=0;
  requestReplay=replyRequested=false;
  acquireLink=false;
  traceMode=trace;traceValid=traceEmpty=traceRejected=traceLogged=0;
  ceTest=false;ceTestLevel=1;ceHighRx=ceLowLateRx=0;
  if(!configure()) {Serial.println("ERROR register_check");status();off();return;}
  if(listenOnly && !rawTransport) {
    if(phantomAck){radio.setAutoAck(false);radio.setAutoAck(5,true);}
    nativeEnterRx();
  }
  packets=acks=fails=rx=bad=maxGap=leftSent=rightSent=stopSent=logDrop=0;
  motionPolls=0;
  crcBad=pidMatch=rawTxDone=maxRt=txTimeout=0;packetPid=3;
  started=lastGap=millis();lastSent=started-periodMs;
  sequence.begin(started,demo,seconds*1000UL);
  Serial.printf("BEGIN mode=%s TX_RF=%u FEATURE=%02X DYNPD=%02X RETR=%02X preflight_ms=1500 left_ms=5000 pause_ms=3000 right_ms=5000 stop_ms=1000 feedback_loss_ms=250 transport=%s period_ms=%u RX_RF=%u hello=CONNECT_THEN_S\n",
      demo?"DEMO":traceMode?"TRACE":listenOnly?"LISTEN":"PROBE",channel,radio.reg(0x1D),radio.reg(0x1C),radio.reg(4),rawTransport?"RAW_SW_CRC":"NATIVE",periodMs,receiveChannel);
  status();
}

void receive() {
  for(uint8_t n=0;n<3 && radio.available();++n) {
    uint8_t data[10],raw[14];
    if(traceMode) {
      uint8_t wide[32];radio.read(wide,sizeof(wide));++rx;
      const bool empty=RawFrame::decodeEmpty(wide,headPid);
      bool valid=!empty && RawFrame::decode(wide,data,headPid);
      if(valid)++traceValid;
      else if(empty) {
        ++traceEmpty;
        if(traceEmpty>3 && traceEmpty%32)continue;
      } else {++traceRejected;continue;}
      char line[140];int size=packetFormat(line,sizeof(line),"FRAME t_ms=%lu mode=RAW ch=%u len=32 data=",millis()-started,receiveChannel);
      const char* hex="0123456789ABCDEF";
      for(uint8_t b:wide){line[size++]=hex[b>>4];line[size++]=hex[b&15];}line[size++]='\n';
      if(Serial.availableForWrite()>=size){Serial.write((uint8_t*)line,size);++traceLogged;}else ++logDrop;
      if(!valid)continue;
    } else if(rawTransport && hybridMode) {
      radio.readExact(data,sizeof(data));++rx; // Full-address hardware CRC16 RX.
    } else if(rawTransport) {
      radio.read(raw,sizeof(raw));++rx;
      if(!RawFrame::decode(raw,data,headPid)){++bad;++crcBad;continue;}
      if(headPid==packetPid)++pidMatch;
    } else {radio.read(data,sizeof(data));++rx;}
    // In PRX mode the radio consumes a queued ACK payload on a request.
    // These are deliberately simulated old values, never live head feedback.
    if(ackReplay && radio.writeAckPayload(0,REPLAY_DATA,sizeof(REPLAY_DATA)))++ackReplayQueued;
    if(requestReplay && data[0]==5 && (data[1]==0x35 || data[1]==0x33)) {
      replyRequested=true;
      // Leave time for the automatic empty ACK and the remote's RX turnaround.
      replyAfter=micros()+1000;
    }
    if(ceTest) {
      if(ceTestLevel)++ceHighRx;
      else if((millis()-started)%1000>=100)++ceLowLateRx;
    }
    if(data[0]!=5 || data[1]!=0x37 || data[8]!=0xAA || data[9]!=0x55) {
      ++bad;
      if(bad<=3 || bad%25==0) {
        char line[120];int size=packetFormat(line,sizeof(line),"PACKET t_ms=%lu phase=%s other=%lu data=",millis()-started,phaseName(),bad);
        const char* hex="0123456789ABCDEF";
        for(uint8_t b:data){line[size++]=hex[b>>4];line[size++]=hex[b&15];}line[size++]='\n';
        if(Serial.availableForWrite()>=size)Serial.write((uint8_t*)line,size);else ++logDrop;
      }
      continue;
    }
    const uint32_t now=millis(),gap=now-lastGap;
    if(gap>maxGap)maxGap=gap;lastGap=now;
    hRaw=(data[4]<<8)|data[5];vRaw=(data[6]<<8)|data[7];
    if(liveMode)liveLink.feedback(now);
    positionKnown=true;positionAt=now;
    if(SpeedTrial::valid(data[2]) && SpeedTrial::valid(data[3])) {
      headSpeedH=data[2];headSpeedV=data[3];headSpeedsKnown=true;headSpeedsAt=now;
      if(speedMode)speed.feedback(now,headSpeedH,headSpeedV);
    }
    if(speedMode && (hRaw!=speedStartH || vRaw!=speedStartV))speedPositionChanged=true;
    sequence.feedback(now);
    if(smoothMode)smooth.feedback(now,hRaw,vRaw);
    if(headMode)headAction.feedback(now,hRaw,vRaw);
    if(scanMode)angleScan.feedback(now,hRaw,vRaw);
    if(sequence.feedbackCount==1 || sequence.feedbackCount%25==0) {
      const uint16_t h=AngleDisplay::hTenths(hRaw),v=AngleDisplay::vTenths(vRaw);
      char line[200];int size=packetFormat(line,sizeof(line),"FEEDBACK t_ms=%lu phase=%s count=%lu H_raw=%u V_raw=%u H_deg=%03u.%u V_deg=%03u.%u data=",
          now-started,phaseName(),sequence.feedbackCount,hRaw,vRaw,h/10,h%10,v/10,v%10);
      const char* hex="0123456789ABCDEF";
      for(uint8_t b:data){line[size++]=hex[b>>4];line[size++]=hex[b&15];}line[size++]='\n';
      if(Serial.availableForWrite()>=size)Serial.write((uint8_t*)line,size);else ++logDrop;
      if(rawTransport && !hybridMode) {
        size=packetFormat(line,sizeof(line),"FRAME t_ms=%lu mode=RAW ch=%u len=14 data=",now-started,channel);
        for(uint8_t b:raw){line[size++]=hex[b>>4];line[size++]=hex[b&15];}line[size++]='\n';
        if(Serial.availableForWrite()>=size)Serial.write((uint8_t*)line,size);else ++logDrop;
      }
    }
  }
}

void rawTransmit(const uint8_t* data) {
  radio.ce(false);radio.setChannel(channel);
  if(hybridMode){radio.reg(1,0);radio.reg(0,0x72);}else radio.rawMode(false);
  radio.flush_tx();
  bool ok,fail,rxReady;radio.whatHappened(ok,fail,rxReady);
  uint8_t wire[19];packetPid=(packetPid+1)&3;RawFrame::encode(data,packetPid,wire);
  radio.startWrite(wire+5,14,false);
  const uint32_t began=micros();uint8_t flags;
  do{flags=radio.fastStatus();}while(!(flags&0x30) && micros()-began<1000);
  // RX matches a suffix of the logical address to tolerate a few microseconds
  // of SPI turnaround before the head's reply, while CRC covers all five bytes.
  radio.setChannel(receiveChannel);
  if(hybridMode){radio.reg(1,1);radio.reg(0,0x7F);radio.ce(true);}else radio.rawMode(true);
  if(flags&0x20)++rawTxDone;else ++fails; // TX_DS means sent, NOT head ACK.
}

void servicePending(uint32_t now) {
  if(!pending || rawTransport)return;
  bool ok,fail,rxReady;radio.whatHappened(ok,fail,rxReady);
  if(ok || fail) {
    pending=false;if(ok)++acks;else{++fails;++maxRt;radio.flush_tx();}
  } else if(now-packetAt>=(((retryDelay+1UL)*250+1500)*(retryCount+1UL)+5999)/1000) {
    ++txTimeout;cancelPacket();
  }
  if(!pending)nativeEnterRx();
}

void transmit(const uint8_t* data,uint32_t now,bool useReportedSpeeds=true) {
  uint8_t adjusted[10];
  if(useReportedSpeeds && data!=CONNECT_DATA && data!=REPLAY_DATA) {
    memcpy(adjusted,data,sizeof(adjusted));
    adjusted[2]=headSpeedsKnown?headSpeedH:0;adjusted[3]=headSpeedsKnown?headSpeedV:0;
    data=adjusted;
  }
  if(rawTransport)rawTransmit(data);
  else {
    if(nativeListening){radio.stopListening();nativeListening=false;}
    radio.setChannel(channel);
    radio.startWrite(data,10,false);pending=true;packetAt=now;
  }
  lastSent=now;++packets;
  if(data[1]==0x15)++leftSent;
  else if(data[1]==0x17)++rightSent;else ++stopSent;
}

void endLive() {
  liveMode=false;liveClosing=false;liveLink.active=false;off();
  Serial.println("LIVE_END radio=POWER_DOWN");
}

void reportLive() {
  if(!liveMode)return;
  const uint32_t now=millis();if(now-lastLiveReport<100)return;lastLiveReport=now;
  Serial.printf("LIVE_STATE active=1 ready=%u known=%u age_ms=%lu H_raw=%u V_raw=%u H_speed=%u V_speed=%u phase=%s model=LCD_EMPIRICAL_V1 feedback=%lu max_gap_ms=%lu gap_count=%lu\n",
      liveLink.qualified(now) && headSpeedsKnown,positionKnown,positionKnown?now-positionAt:0,hRaw,vRaw,headSpeedH,headSpeedV,phaseName(),
      liveLink.totalSamples,liveLink.maxGapMs,liveLink.gapCount);
}

void beginLive() {
  if(liveMode){Serial.println("LIVE_BEGIN active=1");return;}
  if(!ready || !hybridMode || sequence.phase!=Sequence::IDLE || smoothMode || speedMode || headMode || scanMode) {
    Serial.println("REFUSED LIVE needs HYBRID and idle");return;
  }
  traceMode=listenOnly=ceTest=replayTest=ackReplay=requestReplay=acquireLink=false;
  if(!configure()){off();Serial.println("ERROR live_register_check");return;}
  started=lastGap=millis();lastSent=started-periodMs;lastLiveReport=started-100;
  packets=acks=fails=rx=bad=maxGap=leftSent=rightSent=stopSent=logDrop=0;
  sequence.feedbackCount=0;sequence.lastFeedback=started;
  pointA=HeadPoint();pointB=HeadPoint();
  liveMode=true;liveClosing=false;liveLink.begin(started);
  reportPoints();
  Serial.println("LIVE_BEGIN active=1 qualify_ms=3000 heartbeat_ms=750");
}

void beginLiveStop() {
  if(scanMode){angleScan.stop(millis());return;}
  if(headMode){headAction.stop(millis());return;}
  if(smoothMode){smooth.stop(millis());return;}
  if(speedMode){speed.cancel();finishSpeed();}
  const uint32_t now=millis();started=lastGap=now;lastSent=now-periodMs;
  packets=acks=fails=rx=bad=maxGap=leftSent=rightSent=stopSent=logDrop=0;
  autoLeftSent=autoRightSent=smoothStopSent=0;
  sequence.feedbackCount=0;sequence.lastFeedback=now;
  smooth.beginStop(now,hRaw,vRaw,positionAt);smoothMode=true;
  Serial.println("BEGIN mode=LIVE_STOP");
}

void finishSmooth(bool headOff=false) {
  if(!liveMode)off();stableProbe=false;
  Serial.printf("SMOOTH_DONE reason=%u alarmed=%u stop_confirmed=%u head_off_confirmed=%u left_moved=%u right_moved=%u packets=%lu feedback=%lu max_gap_ms=%lu auto_left=%lu auto_right=%lu S_stop=%lu left_at=%lu left_stop_at=%lu right_at=%lu right_stop_at=%lu H_raw=%u V_raw=%u ack=%lu max_rt=%lu tx_timeout=%lu log_drop=%lu live=%u\n",
      smooth.reason,smooth.alarmed,smooth.stopConfirmed,headOff,smooth.leftMoved,smooth.rightMoved,
      packets,sequence.feedbackCount,maxGap,autoLeftSent,autoRightSent,smoothStopSent,
      smooth.leftStarted?smooth.leftAt-started:0,smooth.leftStarted?smooth.leftStopAt-started:0,
      smooth.rightStarted?smooth.rightAt-started:0,smooth.rightStarted?smooth.rightStopAt-started:0,
      hRaw,vRaw,acks,maxRt,txTimeout,logDrop,liveMode);
  smoothMode=false;
  if(liveMode && (liveClosing || headOff))endLive();
}

void beginSmooth(unsigned seconds,bool demo=false,bool right=false) {
  const bool fast=liveMode;
  const bool qualified=fast?liveLink.qualified(millis()):stableProbe && millis()-probeEnded<=30000;
  if(!ready || (rawTransport && !hybridMode) || sequence.phase!=Sequence::IDLE || smooth.active() ||
      !qualified || (fast && demo) || !headSpeedsKnown || millis()-headSpeedsAt>(fast?200:30000) || seconds<1 || seconds>5) {
    Serial.println("REFUSED SMOOTH needs native/hybrid idle, fresh stable ACQUIRE, duration1..5s");return;
  }
  traceMode=listenOnly=ceTest=replayTest=ackReplay=requestReplay=acquireLink=false;
  if(!fast && !configure()){Serial.println("ERROR smooth_register_check");status();off();return;}
  packets=acks=fails=rx=bad=maxGap=leftSent=rightSent=stopSent=logDrop=0;
  crcBad=pidMatch=rawTxDone=maxRt=txTimeout=0;
  autoLeftSent=autoRightSent=smoothStopSent=0;
  started=lastGap=millis();lastSent=started-periodMs;
  sequence.feedbackCount=0;sequence.lastFeedback=started;sequence.used=true;
  stableProbe=false;
  const bool begun=fast?smooth.beginQualified(started,seconds*1000UL,right,hRaw,vRaw,positionAt,qualified):
      smooth.begin(started,seconds*1000UL,demo,right);
  if(!begun){Serial.println("REFUSED SMOOTH qualification expired before start");return;}
  smoothMode=true;
  Serial.printf("BEGIN mode=%s duration_ms=%u TX_RF=%u RX_RF=%u period_ms=%u start=ONCE then=query35 stop=S33 verify_stationary_ms=250 loss_ms=250\n",
      demo?"SMOOTH_DEMO":right?"SMOOTH_RIGHT":"SMOOTH_LEFT",seconds*1000,channel,receiveChannel,periodMs);
  status();
}

void serviceSmooth() {
  receive();
  uint32_t now=millis();SmoothTrial::Phase before=smooth.phase;
  smooth.advance(now);
  if(smooth.phase!=before) {
    cancelPacket();
    Serial.printf("PHASE %s t_ms=%lu feedback=%lu age_ms=%lu reason=%u\n",
        smooth.name(),now-started,sequence.feedbackCount,now-smooth.lastFeedback,smooth.reason);
    lastSent=now-periodMs;
    if(smooth.phase==SmoothTrial::FAULT)Serial.println("ALARM STOP UNCONFIRMED: TURN HEAD POWER OFF; retrying S only; no next direction");
    if(!smooth.active()){finishSmooth();return;}
  }
  servicePending(now);
  if(!pending && now-lastSent>=periodMs) {
    uint8_t op=smooth.opcode(now);
    const uint8_t* data=op==0x23?AUTO_LEFT_DATA:op==0x25?AUTO_RIGHT_DATA:op==0x33?S_DATA:IDLE_DATA;
    transmit(data,now);smooth.sent(now,op);
    if(op==0x23)++autoLeftSent;else if(op==0x25)++autoRightSent;else if(op==0x33)++smoothStopSent;
  }
}

void finishSpeed() {
  if(!liveMode)off();stableProbe=false;
  Serial.printf("SPEED_DONE axis=%c target_H=%u target_V=%u observed_H=%u observed_V=%u confirmed=%u timeout=%u cancelled=%u setting_attempts=%lu feedback=%lu max_gap_ms=%lu position_changed=%u start_H_raw=%u start_V_raw=%u H_raw=%u V_raw=%u packets=%lu raw_tx_done=%lu log_drop=%lu live=%u\n",
      speed.axis,speed.targetH,speed.targetV,speed.observedH,speed.observedV,speed.confirmed,speed.timedOut,speed.cancelled,
      speed.attempts,sequence.feedbackCount,maxGap,speedPositionChanged,speedStartH,speedStartV,hRaw,vRaw,packets,rawTxDone,logDrop,liveMode);
  speedMode=false;
}

void beginSpeed(char axis,unsigned value) {
  const bool fast=liveMode;
  const bool qualified=fast?liveLink.qualified(millis()):stableProbe && millis()-probeEnded<=30000;
  if(!ready || (rawTransport && !hybridMode) || sequence.phase!=Sequence::IDLE || smooth.active() ||
      speed.active || (axis!='H' && axis!='V') || value<1 || value>8 ||
      !qualified || !headSpeedsKnown || millis()-headSpeedsAt>(fast?200:30000)) {
    Serial.println("REFUSED SPEED needs H|V value1..8 and a fresh stable ACQUIRE with known speeds");return;
  }
  traceMode=listenOnly=ceTest=replayTest=ackReplay=requestReplay=acquireLink=false;
  if(!fast && !configure()){Serial.println("ERROR speed_register_check");status();off();return;}
  packets=acks=fails=rx=bad=maxGap=leftSent=rightSent=stopSent=logDrop=0;
  crcBad=pidMatch=rawTxDone=maxRt=txTimeout=0;
  started=lastGap=millis();lastSent=started-periodMs;
  sequence.feedbackCount=0;sequence.lastFeedback=started;stableProbe=false;
  speedStartH=hRaw;speedStartV=vRaw;speedPositionChanged=false;
  speed.begin(started,axis,value,headSpeedH,headSpeedV);speedMode=true;
  Serial.printf("BEGIN mode=SPEED axis=%c target_H=%u target_V=%u setting_opcode=%02X no_motion=1\n",axis,speed.targetH,speed.targetV,axis=='H'?0x1D:0x1B);
}

void serviceSpeed() {
  receive();uint32_t now=millis();speed.advance(now);
  if(!speed.active){finishSpeed();return;}
  servicePending(now);
  if(!pending && now-lastSent>=periodMs) {
    uint8_t data[10];uint8_t op=speed.opcode(now);
    SpeedTrial::packet(op,speed.targetH,speed.targetV,data);
    transmit(data,now,false);speed.sent(now,op);
  }
}

void reportPoints() {
  Serial.printf("POINTS A_known=%u A_H_raw=%u A_V_raw=%u B_known=%u B_H_raw=%u B_V_raw=%u\n",
      pointA.known,pointA.h,pointA.v,pointB.known,pointB.h,pointB.v);
}

void finishHead(bool headOff=false) {
  const bool stopped=headAction.stopping.stopConfirmed;
  bool saved=headAction.saving() && stopped && headAction.stopping.reason==SmoothTrial::OK && !headOff &&
      headAction.h==headAction.startH && headAction.v==headAction.startV;
  if(saved) {
    HeadPoint &point=headAction.kind==HeadAction::SET_A?pointA:pointB;
    point.known=true;point.h=headAction.startH;point.v=headAction.startV;
  }
  reportPoints();
  Serial.printf("HEAD_DONE kind=%s reason=%u stop_confirmed=%u head_off_confirmed=%u reached=%u saved=%u H_raw=%u V_raw=%u elapsed_ms=%lu feedback=%lu max_gap_ms=%lu queries=%lu motion_packets=%lu\n",
      headAction.name(),headAction.stopping.reason,stopped,headOff,headAction.reached && headAction.atTarget() && stopped && !headOff,saved,hRaw,vRaw,
      millis()-headAction.started,headAction.feedbackCount,headAction.maxGapMs,headAction.queryPackets,headAction.motionPackets);
  headMode=false;
  if(liveClosing || headOff)endLive();
}

void beginHead(HeadAction::Kind kind,unsigned seconds=1) {
  uint32_t now=millis();
  HeadPoint point=kind==HeadAction::GOTO_A?pointA:pointB;
  if(!liveMode || !ready || !hybridMode || smoothMode || speedMode || headMode ||
      !headSpeedsKnown || now-headSpeedsAt>=200 ||
      ((kind==HeadAction::UP || kind==HeadAction::DOWN) && (seconds<1 || seconds>5)) ||
      !headAction.begin(now,kind,seconds*1000UL,hRaw,vRaw,positionAt,liveLink.qualified(now),point)) {
    Serial.println("REFUSED HEAD requires qualified LIVE, idle, known point and fresh speeds");return;
  }
  if(kind==HeadAction::SET_A || kind==HeadAction::SET_B) {
    (kind==HeadAction::SET_A?pointA:pointB)=HeadPoint();reportPoints();
  }
  headMode=true;lastSent=now-periodMs;
  Serial.printf("BEGIN mode=HEAD_%s experimental=1\n",headAction.name());
}

void serviceHead() {
  receive();uint32_t now=millis();
  headAction.advance(now);
  if(headAction.phase==HeadAction::DONE){finishHead();return;}
  // Report a latched alarm while retaining S retries and HEAD_OFF handling.
  static bool reported=false;
  bool fault=headAction.phase==HeadAction::STOPPING && headAction.stopping.phase==SmoothTrial::FAULT;
  if(fault && !reported)Serial.println("ALARM HEAD STOP UNCONFIRMED: TURN HEAD POWER OFF");
  reported=fault;
  servicePending(now);
  if(!pending && now-lastSent>=periodMs) {
    uint8_t op=headAction.opcode(now),data[10]={5,op,0,0,0,0,1,2,3,4};
    transmit(data,now);headAction.sent(now,op);
  }
}

void finishScan(bool headOff=false) {
  Serial.printf("SCAN_DONE reason=%u stop_confirmed=%u head_off_confirmed=%u reached=%u requested_tenths=%d travel_tenths=%d start_H_raw=%u H_raw=%u V_raw=%u elapsed_ms=%lu\n",
      angleScan.stopping.reason,angleScan.stopping.stopConfirmed,headOff,
      angleScan.reached() && !headOff,angleScan.requested,angleScan.travel,angleScan.startH,hRaw,vRaw,millis()-angleScan.started);
  scanMode=false;
  if(liveClosing || headOff)endLive();
}

void beginScan(bool right,unsigned tenths,unsigned expectedSpeed) {
  const uint32_t now=millis();
  if(!liveMode || !ready || !hybridMode || smoothMode || speedMode || headMode || scanMode ||
      !headSpeedsKnown || headSpeedH!=expectedSpeed || now-headSpeedsAt>=200 || tenths>1800 ||
      !angleScan.begin(now,right,int(tenths),hRaw,vRaw,positionAt,liveLink.qualified(now))) {
    Serial.println("REFUSED SCAN requires qualified LIVE, confirmed H speed, angle5..1800 tenths; no crossing0/360");return;
  }
  scanMode=true;lastSent=now-periodMs;
  Serial.printf("BEGIN mode=SCAN_%s requested_tenths=%u H_raw=%u V_raw=%u\n",right?"RIGHT":"LEFT",tenths,hRaw,vRaw);
}

void serviceScan() {
  receive();const uint32_t now=millis();angleScan.advance(now);
  if(angleScan.phase==AngleScan::DONE){finishScan();return;}
  static bool reported=false;
  bool fault=angleScan.phase==AngleScan::STOPPING && angleScan.stopping.phase==SmoothTrial::FAULT;
  if(fault && !reported)Serial.println("ALARM SCAN STOP UNCONFIRMED: TURN HEAD POWER OFF");
  reported=fault;
  servicePending(now);
  if(!pending && now-lastSent>=periodMs) {
    uint8_t op=angleScan.opcode(now),data[10]={5,op,0,0,0,0,1,2,3,4};
    transmit(data,now);angleScan.sent(now,op);
  }
}

void service() {
  if(liveMode) {
    reportLive();
    if(positionKnown && millis()-positionAt>=1000 && (pointA.known || pointB.known)) {
      pointA=HeadPoint();pointB=HeadPoint();reportPoints();
    }
    if(liveLink.hostLost(millis()) && !liveClosing) {
      liveClosing=true;
      if(scanMode)angleScan.stop(millis(),SmoothTrial::HOST_LOST);
      else if(headMode)headAction.stop(millis(),SmoothTrial::HOST_LOST);
      else if(smoothMode)smooth.stop(millis(),SmoothTrial::HOST_LOST);
      else {if(speedMode){speed.cancel();finishSpeed();}endLive();return;}
    }
  }
  if(scanMode){serviceScan();return;}
  if(headMode){serviceHead();return;}
  if(speedMode){serviceSpeed();return;}
  if(smoothMode){serviceSmooth();return;}
  if(liveMode) {
    receive();const uint32_t now=millis();
    if(now-lastSent>=periodMs)transmit(liveLink.samples?IDLE_DATA:CONNECT_DATA,now);
    return;
  }
  if(sequence.phase==Sequence::IDLE)return;
  uint32_t now=millis();Sequence::Phase before=sequence.phase;
  sequence.advance(now);
  if(sequence.phase!=before) {
    cancelPacket();
    if(sequence.phase==Sequence::IDLE){finish(before);return;}
    Serial.printf("PHASE %s t_ms=%lu feedback=%lu age_ms=%lu refused=%u link_lost=%u\n",
        phaseName(),now-started,sequence.feedbackCount,now-sequence.lastFeedback,sequence.refused,sequence.linkLost);
    lastSent=now-periodMs;
  }
  if(ceTest) {
    const uint8_t level=((now-started)/1000)%2==0;
    if(level!=ceTestLevel) {
      radio.ce(level);ceTestLevel=level;
      Serial.printf("CE_TEST t_ms=%lu drive=%u gpio=%u high_rx=%lu low_late_rx=%lu CONFIG=%02X\n",
          now-started,level,digitalRead(16),ceHighRx,ceLowLateRx,radio.reg(0));
    }
  }
  if(ackReplay) {
    bool sent,failed,rxReady;radio.whatHappened(sent,failed,rxReady);
    if(sent)++ackReplayEvents; // IRQ events can coalesce; not remote acceptance.
  }
  receive();
  if(listenOnly && !requestReplay)return;
  servicePending(now);
  if(!pending && (requestReplay ? replyRequested && int32_t(micros()-replyAfter)>=0 : now-lastSent>=periodMs)) {
    const uint8_t* data=sequence.phase==Sequence::LEFT?LEFT_DATA:sequence.phase==Sequence::RIGHT?RIGHT_DATA:IDLE_DATA;
    if(packets==0)data=CONNECT_DATA;
    else if(packets==1 && headSpeedsKnown)data=S_DATA;
    if(acquireLink)data=sequence.feedbackCount?IDLE_DATA:CONNECT_DATA;
    if(replayTest)data=REPLAY_DATA;
    if((sequence.phase==Sequence::LEFT || sequence.phase==Sequence::RIGHT) &&
        (now-sequence.since)%(MOTION_RUN_MS+POSITION_WINDOW_MS)>=MOTION_RUN_MS) {
      data=IDLE_DATA;++motionPolls;
    }
    transmit(data,now);
    replyRequested=false;
  }
}

void execute() {
  unsigned f,d,rf,seconds;char extra;
  if(!strcmp(command,"CAPS")){Serial.println("CAPS live=1 version=4.9-dev heartbeat_ms=750 vertical=1 points=1 scan=1 vertical_poll=1 link_diag=1 experimental=1");return;}
  if(!strcmp(command,"PING")){if(liveMode)liveLink.heartbeat(millis());return;}
  if(!strcmp(command,"LIVE ON")){beginLive();return;}
  if(!strcmp(command,"LIVE OFF")) {
    if(liveMode && scanMode){liveClosing=true;angleScan.stop(millis());}
    else if(liveMode && headMode){liveClosing=true;headAction.stop(millis());}
    else if(liveMode && smoothMode){liveClosing=true;smooth.stop(millis());}
    else {if(speedMode){speed.cancel();finishSpeed();}endLive();}
    return;
  }
  if(!strcmp(command,"ANGLES")){angleStatus();return;}
  if(scanMode) {
    if(!strcmp(command,"STOP")){angleScan.stop(millis());return;}
    if(!strcmp(command,"HEAD_OFF") && angleScan.phase==AngleScan::STOPPING && angleScan.stopping.phase==SmoothTrial::FAULT) {
      angleScan.headOffConfirmed();finishScan(true);return;
    }
    if(!strcmp(command,"STATUS"))status();
    return;
  }
  if(headMode) {
    if(!strcmp(command,"STOP")){headAction.stop(millis());return;}
    if(!strcmp(command,"HEAD_OFF") && headAction.phase==HeadAction::STOPPING && headAction.stopping.phase==SmoothTrial::FAULT) {
      headAction.headOffConfirmed();finishHead(true);return;
    }
    if(!strcmp(command,"STATUS"))status();
    return;
  }
  if(speedMode) {
    if(!strcmp(command,"STOP")){speed.cancel();finishSpeed();return;}
    if(!strcmp(command,"STATUS"))status();return;
  }
  if(smoothMode) {
    if(!strcmp(command,"STOP")){smooth.stop(millis());return;}
    if(!strcmp(command,"HEAD_OFF") && smooth.phase==SmoothTrial::FAULT) {
      smooth.headOffConfirmed();finishSmooth(true);return;
    }
    if(!strcmp(command,"STATUS"))status();
    return;
  }
  if(liveMode) {
    if(!strcmp(command,"STOP")){beginLiveStop();return;}
    if(!strcmp(command,"STATUS")){status();return;}
    char axis;unsigned value;
    if(sscanf(command,"SPEED %c %u %c",&axis,&value,&extra)==2)beginSpeed(axis,value);
    else if(sscanf(command,"SMOOTH LEFT %u %c",&seconds,&extra)==1)beginSmooth(seconds);
    else if(sscanf(command,"SMOOTH RIGHT %u %c",&seconds,&extra)==1)beginSmooth(seconds,false,true);
    else if(sscanf(command,"HEAD UP %u %c",&seconds,&extra)==1)beginHead(HeadAction::UP,seconds);
    else if(sscanf(command,"HEAD DOWN %u %c",&seconds,&extra)==1)beginHead(HeadAction::DOWN,seconds);
    else if(sscanf(command,"SCAN LEFT %u %u %c",&seconds,&value,&extra)==2)beginScan(false,seconds,value);
    else if(sscanf(command,"SCAN RIGHT %u %u %c",&seconds,&value,&extra)==2)beginScan(true,seconds,value);
    else if(!strcmp(command,"POINT SET A"))beginHead(HeadAction::SET_A);
    else if(!strcmp(command,"POINT SET B"))beginHead(HeadAction::SET_B);
    else if(!strcmp(command,"POINT GOTO A"))beginHead(HeadAction::GOTO_A);
    else if(!strcmp(command,"POINT GOTO B"))beginHead(HeadAction::GOTO_B);
    else Serial.println("REFUSED command not available in LIVE");
    return;
  }
  if(!strcmp(command,"STOP") && sequence.phase!=Sequence::IDLE) {
    cancelPacket();sequence.stop(millis());lastSent=millis()-periodMs;return;
  }
  if(!strncmp(command,"MARK ",5)){Serial.printf("MARK text=%s\n",command+5);return;}
  if(sequence.phase!=Sequence::IDLE)return;
  if(!strcmp(command,"STATUS"))status();
  else if(!strcmp(command,"RAW")){rawTransport=true;hybridMode=false;stableProbe=false;Serial.println("RAW software CRC selected; radio remains OFF");}
  else if(!strcmp(command,"HYBRID")){rawTransport=hybridMode=true;stableProbe=false;Serial.println("HYBRID observed-PCF TX + native full5 CRC16 RX selected; radio remains OFF");}
  else if(!strcmp(command,"NATIVE")){rawTransport=hybridMode=false;stableProbe=false;Serial.println("NATIVE selected; radio remains OFF");}
  else if(!strcmp(command,"DEMO") || !strcmp(command,"SMOOTH_DEMO"))beginSmooth(5,true);
  else if(!strcmp(command,"LEGACY_DEMO"))begin(true);
  else if(!strncmp(command,"SPEED ",6)) {
    char axis;unsigned value;
    if(sscanf(command,"SPEED %c %u %c",&axis,&value,&extra)==2)beginSpeed(axis,value);
    else Serial.println("ERROR SPEED H|V value1..8");
  }
  else if(sscanf(command,"SMOOTH LEFT %u %c",&seconds,&extra)==1)beginSmooth(seconds);
  else if(sscanf(command,"SMOOTH RIGHT %u %c",&seconds,&extra)==1)beginSmooth(seconds,false,true);
  else if(sscanf(command,"PROBE %u %c",&seconds,&extra)==1)begin(false,seconds);
  else if(sscanf(command,"ACQUIRE %u %c",&seconds,&extra)==1 && (!rawTransport || hybridMode)) {
    begin(false,seconds);
    if(sequence.phase==Sequence::PROBE){acquireLink=true;Serial.println("ACQUIRE repeat zero-field connection35 until first state37, then idle35; no movement commands");}
  }
  else if(sscanf(command,"REPLAY %u %c",&seconds,&extra)==1) {
    begin(false,seconds);if(sequence.phase==Sequence::PROBE){replayTest=true;stableProbe=false;Serial.println("REPLAY_TEST HEAD MUST BE OFF; simulated old display H86.9 V25.2; no DEMO arming from replay");}
  }
  else if(sscanf(command,"ACKREPLAY %u %c",&seconds,&extra)==1 && !rawTransport && (feature&2)) {
    begin(false,seconds,true);
    if(sequence.phase==Sequence::PROBE) {
      ackReplay=replayTest=true;stableProbe=false;
      for(uint8_t i=0;i<3;++i)if(radio.writeAckPayload(0,REPLAY_DATA,sizeof(REPLAY_DATA)))++ackReplayQueued;
      Serial.println("ACK_REPLAY_TEST HEAD MUST BE OFF; simulated old H86.9 V25.2; responds only to received requests; no DEMO arming");
    }
  }
  else if(sscanf(command,"RESPOND %u %c",&seconds,&extra)==1 && !rawTransport && feature==0 && dynpd==0) {
    begin(false,seconds,true);
    if(sequence.phase==Sequence::PROBE) {
      requestReplay=replayTest=true;stableProbe=false;
      Serial.println("REQUEST_REPLAY_TEST HEAD MUST BE OFF; empty AutoACK then separate simulated H86.9 V25.2 reply; no periodic TX or DEMO arming");
    }
  }
  else if(sscanf(command,"LISTEN %u %c",&seconds,&extra)==1)begin(false,seconds,true);
  else if(sscanf(command,"TRACE %u %c",&seconds,&extra)==1 && !rawTransport)begin(false,seconds,true,false,true);
  else if(sscanf(command,"CETEST %u %c",&seconds,&extra)==1 && !rawTransport) {
    begin(false,seconds,true);if(sequence.phase==Sequence::PROBE){ceTest=true;Serial.println("CE_TEST starts: 1s HIGH / 1s LOW; late LOW excludes first100ms; no command TX");}
  }
  else if(sscanf(command,"SNIFF %u %c",&seconds,&extra)==1 && !rawTransport)begin(false,seconds,true,true);
  else if(sscanf(command,"RETRIES %u %u %c",&f,&d,&extra)==2 && f<=15 && d<=15) {
    retryDelay=f;retryCount=d;stableProbe=false;Serial.println("RETRIES stored; radio remains OFF");
  }
  else if(sscanf(command,"PERIOD %u %c",&f,&extra)==1 && f>=4 && f<=50) {
    periodMs=f;stableProbe=false;Serial.println("PERIOD stored; radio remains OFF");
  }
  else if(sscanf(command,"POWER %u %c",&f,&extra)==1 && f<=3) {
    txPower=f;stableProbe=false;Serial.println("POWER stored; radio remains OFF");
  }
  else if(sscanf(command,"RXCHANNEL %u %c",&rf,&extra)==1 && (rf==40 || rf==41)) {
    receiveChannel=rf;stableProbe=false;Serial.println("RX channel stored; radio remains OFF");
  }
  else if(sscanf(command,"CFG %u %u %u %c",&f,&d,&rf,&extra)==3 &&
      (f==0 || f==2 || f==4 || f==6) && d<=1 && (rf==40 || rf==41)) {
    feature=f;dynpd=d;channel=rf;stableProbe=false;Serial.println("CFG stored; radio remains OFF");
  } else Serial.println("COMMANDS HYBRID; POWER0..3; ACQUIRE seconds; ANGLES cached+age; SPEED H|V1..8; SMOOTH LEFT|RIGHT seconds1..5; DEMO; STOP; STATUS; TRACE seconds; HEAD_OFF only after physical power OFF in alarm");
}

void setup() {
#ifndef CSBS_RASPBERRY
  pinMode(16,OUTPUT);digitalWrite(16,LOW);Serial.setTxBufferSize(8192);Serial.begin(460800);SPI.begin(18,19,23,5);
#endif
  ready=radio.begin() && radio.isChipConnected();if(ready)off();
  Serial.println("YT2000 CSBS control v4.9-dev; vertical hold/query interleaving; angle-bounded scan; continuous qualified session; explicit LIVE ON; boot POWER_DOWN");
}
void loop() {
  service();
  for(uint8_t n=0;n<16 && Serial.available();++n) {
    char c=Serial.read();if(c=='\r')continue;
    if(c=='\n'){command[commandLength]=0;if(commandLength && !overflow)execute();commandLength=0;overflow=false;}
    else if(commandLength<sizeof(command)-1 && !overflow)command[commandLength++]=c;else overflow=true;
    service();
  }
  delayMicroseconds(50);
}
