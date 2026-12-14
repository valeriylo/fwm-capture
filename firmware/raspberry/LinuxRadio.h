#pragma once
#include <RF24/RF24.h>
#include <linux/spi/spidev.h>
#include <sys/ioctl.h>
#include <sys/file.h>
#include <cerrno>
#include <cstring>
#include <stdexcept>
#include <string>
#include <vector>

// RF24 owns CE=BCM22 and SPI0 CE0. Raw transactions preserve the ESP32
// protocol's exact lengths; hardware CS stays low for each complete message.
class ControlRadio : public RF24 {
  int rawFd=-1;
  bool ceHigh=false;
  uint8_t transfer(uint8_t op,uint8_t* bytes,size_t count) {
    std::vector<uint8_t> tx(count+1,0xFF),rx(count+1);
    tx[0]=op;if(bytes)std::memcpy(tx.data()+1,bytes,count);
    spi_ioc_transfer message{};
    message.tx_buf=reinterpret_cast<uintptr_t>(tx.data());
    message.rx_buf=reinterpret_cast<uintptr_t>(rx.data());
    message.len=tx.size();message.speed_hz=4000000;message.bits_per_word=8;
    if(ioctl(rawFd,SPI_IOC_MESSAGE(1),&message)<0)
      throw std::runtime_error(std::string("nRF24 SPI: ")+strerror(errno));
    if(bytes)std::memcpy(bytes,rx.data()+1,count);
    return rx[0];
  }
 public:
  ControlRadio():RF24(22,0,4000000){}
  ~ControlRadio(){if(rawFd>=0)::close(rawFd);}
  bool begin(){
    rawFd=::open("/dev/spidev0.0",O_RDWR|O_CLOEXEC);
    if(rawFd<0)throw std::runtime_error(std::string("/dev/spidev0.0: ")+strerror(errno));
    if(flock(rawFd,LOCK_EX|LOCK_NB)<0)throw std::runtime_error("SPI0 is already owned by another radio controller");
    return RF24::begin();
  }
  void ce(bool high){RF24::ce(high);ceHigh=high;}
  bool ceLevel()const{return ceHigh;}
  uint8_t reg(uint8_t r){return read_register(r);}
  void reg(uint8_t r,uint8_t value){transfer(0x20|(r&31),&value,1);}
  void address(uint8_t r,uint8_t* data){read_register(r,data,5);}
  void rawAddress(uint8_t r,const uint8_t* data,uint8_t count){
    std::vector<uint8_t> bytes(data,data+count);transfer(0x20|r,bytes.data(),count);
  }
  uint8_t fastStatus(){return transfer(0xFF,nullptr,0);}
  void readExact(uint8_t* data,uint8_t count){std::memset(data,0xFF,count);transfer(0x61,data,count);}
  void rawMode(bool rx){reg(3,rx?1:3);reg(0,rx?0x73:0x72);ce(rx);}
};

// RF24 maps Arduino names to its own helpers; keep the shared firmware on
// the monotonic LinuxCompat clocks, including their 32-bit wrap behaviour.
#undef millis
#undef delayMicroseconds
