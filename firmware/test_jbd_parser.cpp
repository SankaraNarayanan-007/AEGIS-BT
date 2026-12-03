// Host-side test:  g++ -std=c++17 -I ESP32_BMS_Bridge_v2 test_jbd_parser.cpp -o t && ./t
#include <cassert>
#include <cstdio>
#include <cstring>
#include <cmath>
#include <vector>
#include "jbd_parser.h"

static std::vector<uint8_t> frame(uint16_t v, int16_t i, uint16_t res, uint16_t nom, uint16_t cyc, uint16_t bal, uint16_t prot,
                                  uint8_t soc, uint8_t fet, uint8_t cells, std::vector<uint16_t> ntcRaw) {
  std::vector<uint8_t> d;
  auto w16 = [&](uint16_t x) { d.push_back(x >> 8); d.push_back(x & 0xFF); };
  w16(v); w16((uint16_t)i); w16(res); w16(nom); w16(cyc); w16(0); w16(bal); w16(0); w16(prot);
  d.push_back(0x20); d.push_back(soc); d.push_back(fet); d.push_back(cells); d.push_back((uint8_t)ntcRaw.size());
  for (auto t : ntcRaw) w16(t);
  std::vector<uint8_t> f = {0xDD, 0x03, 0x00, (uint8_t)d.size()};
  f.insert(f.end(), d.begin(), d.end());
  uint16_t sum = 0; for (size_t k = 2; k < f.size(); k++) sum += f[k];
  uint16_t chk = (uint16_t)(0x10000u - sum);
  f.push_back(chk >> 8); f.push_back(chk & 0xFF); f.push_back(0x77);
  return f;
}
static bool near(float a, float b, float e = 0.011f) { return std::fabs(a - b) < e; }

int main() {
  // 13S pack: 52.31 V, discharging 12.50 A, 38.00/50.00 Ah, 140 cycles, SOC 76, both FETs on, 2 NTCs 28.4/29.4 C
  auto f = frame(5231, -1250, 3800, 5000, 140, 0, 0, 76, 3, 13, {2731 + 284, 2731 + 294});
  JbdBasicInfo o;
  assert(jbd_parse_basic_info(f.data(), f.size(), o));
  assert(near(o.voltage_v, 52.31f) && near(o.current_a, -12.5f) && near(o.residual_ah, 38.0f) && near(o.nominal_ah, 50.0f));
  assert(o.cycles == 140 && o.soc == 76 && o.cells == 13 && o.chg_mos && o.dis_mos && o.num_ntc == 2);
  assert(near(o.ntc_c[0], 28.4f, 0.05f) && near(o.ntc_c[1], 29.4f, 0.05f));
  assert(o.protection == 0);

  // REGRESSION for the original bug: balancing active (bytes 16-17 != 0) must NOT read as a protection fault.
  auto fb = frame(5231, 0, 3800, 5000, 140, 0x0005, 0, 76, 3, 13, {2731 + 250});
  assert(jbd_parse_basic_info(fb.data(), fb.size(), o));
  assert(o.balance_lo == 0x0005 && o.protection == 0);
  char s[96]; assert(jbd_status_string(o.protection, s, sizeof s) && !strcmp(s, "NORMAL"));

  // Real protection bits live at bytes 20-21
  auto fp = frame(5231, 0, 3800, 5000, 140, 0, 0x0401, 76, 3, 13, {2731 + 250});
  assert(jbd_parse_basic_info(fp.data(), fp.size(), o) && o.protection == 0x0401);
  assert(jbd_status_string(o.protection, s, sizeof s) && !strcmp(s, "PROTECTION:CELL_OV,SHORT_CIRCUIT"));

  // Checksum: any single corrupted byte is rejected
  for (size_t k = 2; k < f.size() - 3; k++) { auto c = f; c[k] ^= 0x01; assert(!jbd_parse_basic_info(c.data(), c.size(), o)); }
  // End byte / length / error-status / truncation
  { auto c = f; c.back() = 0x00; assert(!jbd_parse_basic_info(c.data(), c.size(), o)); }
  { auto c = f; c[2] = 0x80; assert(!jbd_parse_basic_info(c.data(), c.size(), o)); }
  assert(!jbd_parse_basic_info(f.data(), f.size() - 1, o));

  // Fragmentation: expected length is unknown until 4 header bytes arrive, then constant
  assert(jbd_expected_len(f.data(), 3) == 0 && jbd_expected_len(f.data(), 4) == (int)f.size() && jbd_expected_len(f.data(), 20) == (int)f.size());
  uint8_t junk[4] = {0x12, 0x03, 0, 5}; assert(jbd_expected_len(junk, 4) == -1);

  // No NTC probes: parser reports zero probes (firmware must then omit temperature, never invent one)
  auto fn = frame(5231, 100, 3800, 5000, 1, 0, 0, 50, 3, 13, {});
  assert(jbd_parse_basic_info(fn.data(), fn.size(), o) && o.num_ntc == 0);

  // NTC count that does not fit the frame is rejected (corrupt but checksum-valid frame)
  { auto c = frame(5231, 0, 1, 1, 1, 0, 0, 1, 3, 13, {2731}); c[26] = 6; uint16_t sum = 0;
    for (size_t k = 2; k < c.size() - 3; k++) sum += c[k]; uint16_t chk = 0x10000u - sum; c[c.size() - 3] = chk >> 8; c[c.size() - 2] = chk & 0xFF;
    assert(!jbd_parse_basic_info(c.data(), c.size(), o)); }

  // Signed current extremes
  auto fc = frame(5000, 3276 * 1, 100, 100, 1, 0, 0, 50, 3, 13, {2731});
  assert(jbd_parse_basic_info(fc.data(), fc.size(), o) && o.current_a > 0);
  puts("firmware parser host tests: all passed");
  return 0;
}
