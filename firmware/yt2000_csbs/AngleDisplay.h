#pragma once
#include <stdint.h>

// Empirical reconstruction of this YT-2000's one-decimal LCD, not a claim
// about encoder resolution or mechanical accuracy. Keep the original counters.
// Integer arithmetic reproduces truncation without float rounding artifacts.
namespace AngleDisplay {
inline uint16_t hTenths(uint16_t raw) { return uint32_t(raw)*121/250; }
inline uint16_t vTenths(uint16_t raw) { return uint32_t(raw)*5/64; }
inline bool fresh(bool known,uint32_t now,uint32_t receivedAt) {
  return known && uint32_t(now-receivedAt)<=200;
}
}
