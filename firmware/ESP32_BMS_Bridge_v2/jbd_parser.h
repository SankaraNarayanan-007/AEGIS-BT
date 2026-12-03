// Pure C++ (no Arduino dependencies) so it can be unit-tested on a PC.
// JBD / Xiaoxiang "Basic Info" (register 0x03) response:
//   [0]=0xDD [1]=0x03 [2]=status(0=OK) [3]=N  | data (N bytes) | checksum(2) | 0x77
//   data offsets inside the whole frame:
//   4-5 voltage 0.01V   6-7 current 0.01A signed (+charge)   8-9 residual 0.01Ah
//   10-11 nominal 0.01Ah  12-13 cycles  14-15 date  16-17 balance(1-16)  18-19 balance(17-32)
//   20-21 PROTECTION bitmask  22 sw version  23 RSOC %  24 FET bits(b0 chg,b1 dis)
//   25 series cells  26 NTC count  27.. NTC (2 bytes each, 0.1 K)
// Checksum = 0x10000 - sum(bytes[2 .. 3+N]).
#pragma once
#include <stdint.h>
#include <stddef.h>

#define JBD_MAX_NTC 8

struct JbdBasicInfo {
  float voltage_v, current_a, residual_ah, nominal_ah;
  uint16_t cycles, balance_lo, balance_hi, protection;
  uint8_t soc, fet, cells, num_ntc;
  bool chg_mos, dis_mos;
  float ntc_c[JBD_MAX_NTC];
};

// >0: total frame length expected, 0: need more bytes, -1: not a basic-info frame / error status
inline int jbd_expected_len(const uint8_t* b, size_t n) {
  if (n < 4) return 0;
  if (b[0] != 0xDD || b[1] != 0x03 || b[2] != 0x00) return -1;
  return 4 + (int)b[3] + 3;
}

inline bool jbd_checksum_ok(const uint8_t* b, size_t len) {
  if (len < 7) return false;
  uint16_t sum = 0;
  for (size_t i = 2; i < len - 3; i++) sum += b[i];
  uint16_t calc = (uint16_t)(0x10000u - sum);
  uint16_t got = (uint16_t)((b[len - 3] << 8) | b[len - 2]);
  return calc == got;
}

// Returns true only for a complete, checksum-valid frame.
inline bool jbd_parse_basic_info(const uint8_t* b, size_t len, JbdBasicInfo& o) {
  int exp = jbd_expected_len(b, len);
  if (exp <= 0 || (size_t)exp != len) return false;
  if (b[len - 1] != 0x77) return false;
  if (!jbd_checksum_ok(b, len)) return false;
  const size_t dataLen = b[3];
  if (dataLen < 23) return false;                      // must reach the NTC-count byte
  o.voltage_v   = ((b[4] << 8) | b[5]) / 100.0f;
  o.current_a   = (int16_t)((b[6] << 8) | b[7]) / 100.0f;
  o.residual_ah = ((b[8] << 8) | b[9]) / 100.0f;
  o.nominal_ah  = ((b[10] << 8) | b[11]) / 100.0f;
  o.cycles      = (uint16_t)((b[12] << 8) | b[13]);
  o.balance_lo  = (uint16_t)((b[16] << 8) | b[17]);
  o.balance_hi  = (uint16_t)((b[18] << 8) | b[19]);
  o.protection  = (uint16_t)((b[20] << 8) | b[21]);    // FIXED: was read from bytes 16-17 (balance)
  o.soc         = b[23];
  o.fet         = b[24];
  o.chg_mos     = o.fet & 0x01;
  o.dis_mos     = o.fet & 0x02;
  o.cells       = b[25];
  uint8_t n     = b[26];
  if (27 + (size_t)n * 2 > 4 + dataLen) return false;  // NTC block must fit inside the data
  o.num_ntc = n > JBD_MAX_NTC ? JBD_MAX_NTC : n;
  for (uint8_t t = 0; t < o.num_ntc; t++) {
    uint16_t raw = (uint16_t)((b[27 + 2 * t] << 8) | b[28 + 2 * t]);
    o.ntc_c[t] = ((int)raw - 2731) / 10.0f;
  }
  return true;
}

// Writes e.g. "PROTECTION:CELL_OV,SHORT_CIRCUIT" or "NORMAL". Returns false if buffer too small.
inline bool jbd_status_string(uint16_t bits, char* out, size_t cap) {
  static const char* names[] = {"CELL_OV","CELL_UV","PACK_OV","PACK_UV","CHG_OVERTEMP","CHG_UNDERTEMP",
    "DISCHG_OVERTEMP","DISCHG_UNDERTEMP","CHG_OVERCURRENT","DISCHG_OVERCURRENT","SHORT_CIRCUIT","IC_ERROR","SOFTWARE_LOCK"};
  size_t p = 0;
  auto put = [&](const char* s) { while (*s) { if (p + 1 >= cap) return false; out[p++] = *s++; } return true; };
  if (bits == 0) { bool ok = put("NORMAL"); out[p < cap ? p : cap - 1] = 0; return ok; }
  bool ok = put("PROTECTION:");
  bool first = true;
  for (int i = 0; i < 13 && ok; i++) if (bits & (1u << i)) { if (!first) ok = put(","); if (ok) ok = put(names[i]); first = false; }
  out[p < cap ? p : cap - 1] = 0;
  return ok;
}
