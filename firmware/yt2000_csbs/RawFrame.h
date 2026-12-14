#pragma once
#include <stdint.h>
#include <string.h>

namespace RawFrame {
static const uint8_t ADDRESS[5]={0x05,0x55,0x11,0x70,0x90};
inline uint16_t crcBit(uint16_t crc,uint8_t bit) {
  bool feedback=((crc>>15)^bit)&1;
  return uint16_t(crc<<1)^(feedback?0x1021:0);
}
inline uint8_t getBit(const uint8_t* data,unsigned index) {return (data[index/8]>>(7-index%8))&1;}
inline void put(uint8_t* data,unsigned index,uint8_t value) {
  if(value)data[index/8]|=1<<(7-index%8);
}
inline uint16_t crcAddress() {
  uint16_t crc=0xFFFF;
  for(unsigned i=0;i<40;++i)crc=crcBit(crc,getBit(ADDRESS,i));
  return crc;
}

// Full-address CRC-off capture also includes empty ESB acknowledgements.
inline bool decodeEmpty(const uint8_t* raw,uint8_t& pid) {
  uint16_t crc=crcAddress(),pcf=0,received=0;
  for(unsigned i=0;i<9;++i){uint8_t b=getBit(raw,i);pcf=(pcf<<1)|b;crc=crcBit(crc,b);}
  for(unsigned i=9;i<25;++i)received=(received<<1)|getBit(raw,i);
  pid=(pcf>>1)&3;
  return received==crc;
}

// Legacy ShockBurst TX adds only its preamble/address. Seven extra alternating
// preamble bits align the *logical* ESB packet so its CRC ends on a byte boundary:
// 7 + logical address40 + PCF9 + data80 + CRC16 = 152 bits = 19 bytes.
// The first five bytes become TX_ADDR (reverse SPI order); the other 14 go to FIFO.
inline void encode(const uint8_t payload[10],uint8_t pid,uint8_t wire[19]) {
  memset(wire,0,19);unsigned out=0;
  for(unsigned i=0;i<7;++i)put(wire,out++,!(i&1));
  uint16_t crc=crcAddress();
  for(unsigned i=0;i<40;++i)put(wire,out++,getBit(ADDRESS,i));
  uint16_t pcf=(51<<3)|((pid&3)<<1); // Observed static PCF; request head response.
  for(int i=8;i>=0;--i){uint8_t b=(pcf>>i)&1;put(wire,out++,b);crc=crcBit(crc,b);}
  for(unsigned i=0;i<80;++i){uint8_t b=getBit(payload,i);put(wire,out++,b);crc=crcBit(crc,b);}
  for(int i=15;i>=0;--i)put(wire,out++,(crc>>i)&1);
}

// RX matches the final 3 address bytes (11 70 90). The alternating 55 just
// before that suffix also gives the demodulator time to settle after TX.
// Raw FIFO contains PCF9 + data80 + CRC16, followed by seven untrusted bits.
inline bool decode(const uint8_t raw[14],uint8_t payload[10],uint8_t& pid) {
  uint16_t crc=crcAddress(),pcf=0,received=0;unsigned pos=0;
  for(unsigned i=0;i<9;++i){uint8_t b=getBit(raw,pos++);pcf=(pcf<<1)|b;crc=crcBit(crc,b);}
  for(unsigned i=0;i<10;++i){payload[i]=0;for(unsigned j=0;j<8;++j){uint8_t b=getBit(raw,pos++);payload[i]=(payload[i]<<1)|b;crc=crcBit(crc,b);}}
  for(unsigned i=0;i<16;++i)received=(received<<1)|getBit(raw,pos++);
  pid=(pcf>>1)&3;
  return received==crc;
}
}
