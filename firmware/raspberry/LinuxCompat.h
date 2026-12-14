#pragma once
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>
#include <fcntl.h>
#include <unistd.h>

inline uint32_t micros() {
  static const auto origin=std::chrono::steady_clock::now();
  return uint32_t(std::chrono::duration_cast<std::chrono::microseconds>(
      std::chrono::steady_clock::now()-origin).count());
}
inline uint32_t millis() {
  // Independent 32-bit millisecond wrap, like Arduino (not micros()/1000).
  static const auto origin=std::chrono::steady_clock::now();
  return uint32_t(std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now()-origin).count());
}
inline void delayMicroseconds(unsigned us) {
  // No real-time guarantee: the original feedback/watchdog limits still apply.
  usleep(us);
}
extern int digitalRead(int);

inline std::string nativeFormat(const char* format) {
  std::string result=format;
  for(size_t p=0;(p=result.find("%lu",p))!=std::string::npos;)result.replace(p,3,"%u");
  return result;
}
template<typename... Args> int packetFormat(char* buffer,size_t n,const char* fmt,Args... args) {
  return std::snprintf(buffer,n,nativeFormat(fmt).c_str(),args...);
}

class LinuxSerial {
  std::string output;
  int next=-1;
 public:
  bool eof=false;
  LinuxSerial() {
    fcntl(STDIN_FILENO,F_SETFL,fcntl(STDIN_FILENO,F_GETFL)|O_NONBLOCK);
    fcntl(STDOUT_FILENO,F_SETFL,fcntl(STDOUT_FILENO,F_GETFL)|O_NONBLOCK);
  }
  void flush() {
    if(output.empty())return;
    ssize_t n=::write(STDOUT_FILENO,output.data(),output.size());
    if(n>0)output.erase(0,size_t(n));
  }
  int available() {
    flush();
    if(next>=0)return 1;
    unsigned char c;ssize_t n=::read(STDIN_FILENO,&c,1);
    if(n==1)next=c;
    if(n==0)eof=true;
    return next>=0;
  }
  int read(){int value=next;next=-1;return value;}
  int availableForWrite(){flush();return int(8192-output.size());}
  void write(const uint8_t* data,size_t n) {
    flush();if(n<=size_t(availableForWrite()))output.append(reinterpret_cast<const char*>(data),n);
  }
  void print(const char* text){write(reinterpret_cast<const uint8_t*>(text),std::char_traits<char>::length(text));}
  void println(const char* text){print(text);print("\n");}
  template<typename... Args> void printf(const char* format,Args... args) {
    // ESP32 printf uses %lu for uint32_t; Linux arm64's unsigned long is 64-bit.
    // All %lu fields in the shared firmware are uint32_t expressions.
    std::string fmt=nativeFormat(format);
    int size=std::snprintf(nullptr,0,fmt.c_str(),args...);
    if(size<0 || size>8192)return;
    std::vector<char> data(size+1);
    std::snprintf(data.data(),data.size(),fmt.c_str(),args...);
    write(reinterpret_cast<const uint8_t*>(data.data()),size);
  }
};
inline LinuxSerial Serial;
