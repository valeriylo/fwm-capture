#define CSBS_RASPBERRY
// Arduino generates these forward declarations; a native C++ compiler does not.
void reportPoints();
void finishSpeed();
#include "../yt2000_csbs/yt2000_csbs.ino"
#include <csignal>

int digitalRead(int){return radio.ceLevel();}
static volatile sig_atomic_t exiting=0;
static void stopSignal(int){exiting=1;}

int main(int argc,char** argv) {
  signal(SIGPIPE,SIG_IGN);signal(SIGTERM,stopSignal);signal(SIGINT,stopSignal);
  try {
    setup();
    if(!ready){fprintf(stderr,"nRF24 not detected; check SPI, CE and 3.3V power\n");return 2;}
    if(argc==2 && std::string(argv[1])=="--check") {
      status();off();Serial.flush();return 0;
    }
    if(argc!=1){fprintf(stderr,"Usage: csbs-zifon-radio [--check]\n");return 2;}
    bool closing=false;
    while(true) {
      loop();
      if((exiting || Serial.eof) && !closing) {
        closing=true;
        strcpy(command,"STOP");execute();
        strcpy(command,"LIVE OFF");execute();
      }
      // Keep S33 retries alive indefinitely if stop is unconfirmed.
      if(closing && !liveMode && !smoothMode && !headMode && !scanMode &&
          !speedMode && sequence.phase==Sequence::IDLE)break;
    }
    off();Serial.flush();return 0;
  } catch(const std::exception& error) {
    // A hardware failure cannot guarantee a radio STOP. Attempt it, then report.
    try {if(ready){strcpy(command,"STOP");execute();service();}}catch(...){}
    fprintf(stderr,"Radio controller failed: %s; if moving, power OFF the head\n",error.what());
    return 1;
  }
}
