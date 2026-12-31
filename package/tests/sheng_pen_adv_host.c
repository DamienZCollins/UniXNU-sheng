/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan test for opt-in, board-agnostic BLE Stylus ADV discoverability
 * fixup (LE Meta Subevents 0x02 Legacy & 0x0D Extended), default-OFF guarantee,
 * SCAN_RSP name-learning cache, and qbt_receive() split-chunk H4 integration. */
#include "qbt_internal.h"
#include "../ShengPenBle.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_checks = 0;
#define CHECK(cond)                                                               \
  do {                                                                            \
    g_checks++;                                                                   \
    if (!(cond)) {                                                                \
      fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);             \
      exit(1);                                                                    \
    }                                                                             \
  } while (0)

static const uint8_t kPenMacLe[6] = { 0x01, 0x40, 0x03, 0x04, 0x05, 0x02 };
static const uint8_t kRadioMacLe[6] = { 0x01, 0x70, 0x03, 0x04, 0x05, 0x02 };
static const uint8_t kPenRpa[6] = { 0x57, 0x81, 0x23, 0x04, 0x05, 0x42 };
static const uint8_t kOtherMacLe[6] = { 0x11, 0x22, 0x33, 0x44, 0x55, 0x66 };

static const qbt_stylus_adv_profile kTestProfiles[1] = {
    {
        .name = "Xiaomi Focus Pen",
        .appearance = 0x03c2u,
        .service_uuid16 = 0x1812u,
        .flags = 0x06u,
        .addr_type = QBT_STYLUS_ADDR_TYPE_ANY,
        .match_oui = {0u, 0u, 0u},
        .match_name = "Xiaomi Focus Pen",
    },
};

static void test_legacy_02_adv_ind_and_scan_rsp(void) {
  uint8_t in[64];
  const uint8_t raw_ad[6] = { 0x05, 0xff, 0x8f, 0x03, 0x01, 0x02 };
  in[0] = 0x3e;
  in[1] = (uint8_t)(2 + 10 + sizeof(raw_ad));
  in[2] = 0x02;
  in[3] = 0x01;
  in[4] = 0x00;
  in[5] = 0x00;
  memcpy(in + 6, kPenMacLe, 6);
  in[12] = (uint8_t)sizeof(raw_ad);
  memcpy(in + 13, raw_ad, sizeof(raw_ad));
  in[13 + sizeof(raw_ad)] = (uint8_t)0xc4;
  const unsigned in_len = 2u + in[1];

  qbt_stylus_adv_target target = { .has_mac = true, .profile_idx = 0 };
  memcpy(target.mac_le, kPenMacLe, 6);

  uint8_t out[260];
  unsigned out_len = 0;

  /* NULL/0 profiles must never rewrite anything. */
  CHECK(!qbt_ble_adv_fixup_event(in, in_len, out, sizeof(out), NULL, 0, &target, NULL, &out_len));

  CHECK(qbt_ble_adv_fixup_event(in, in_len, out, sizeof(out), kTestProfiles, 1, &target, NULL, &out_len));
  CHECK(out[0] == 0x3e && out[2] == 0x02 && out[3] == 0x01);
  CHECK(out[1] + 2u == out_len);
  CHECK(out[4] == 0x00 && out[5] == 0x00);
  CHECK(memcmp(out + 6, kPenMacLe, 6) == 0);
  CHECK(out[12] == 29u);
  const uint8_t expected_ad[29] = {
      0x02, 0x01, 0x06,
      0x03, 0x03, 0x12, 0x18,
      0x03, 0x19, 0xc2, 0x03,
      0x11, 0x09, 'X','i','a','o','m','i',' ','F','o','c','u','s',' ','P','e','n'
  };
  CHECK(memcmp(out + 13, expected_ad, sizeof(expected_ad)) == 0);
  CHECK(out[13 + 29] == 0xc4u);

  /* SCAN_RSP (0x04) */
  in[4] = 0x04;
  CHECK(qbt_ble_adv_fixup_event(in, in_len, out, sizeof(out), kTestProfiles, 1, &target, NULL, &out_len));
  CHECK(out[4] == 0x04 && out[12] == 26u);
  CHECK(out[13] == 0x11 && out[14] == 0x09);
  CHECK(out[13 + 26] == 0xc4u);

  /* Non-connectable ADV_NONCONN_IND (0x03) ignored */
  in[4] = 0x03;
  CHECK(!qbt_ble_adv_fixup_event(in, in_len, out, sizeof(out), kTestProfiles, 1, &target, NULL, &out_len));

  /* Unrelated MAC ignored */
  in[4] = 0x00;
  memcpy(in + 6, kOtherMacLe, 6);
  CHECK(!qbt_ble_adv_fixup_event(in, in_len, out, sizeof(out), kTestProfiles, 1, &target, NULL, &out_len));
}

static void test_extended_0d_multi_report(void) {
  uint8_t in[128];
  memset(in, 0, sizeof(in));
  in[0] = 0x3e;
  in[2] = 0x0d;
  in[3] = 0x02;

  unsigned off = 4;
  in[off + 0] = 0x13; in[off + 1] = 0x00;
  in[off + 2] = 0x01;
  memcpy(in + off + 3, kOtherMacLe, 6);
  in[off + 13] = 0xd0;
  in[off + 23] = 4;
  in[off + 24] = 0x03; in[off + 25] = 0x09; in[off + 26] = 'O'; in[off + 27] = 'K';
  off += 28;

  in[off + 0] = 0x13; in[off + 1] = 0x00;
  in[off + 2] = 0x00;
  memcpy(in + off + 3, kPenMacLe, 6);
  in[off + 9] = 0x01;
  in[off + 13] = 0xba;
  in[off + 23] = 3;
  in[off + 24] = 0x02; in[off + 25] = 0xff; in[off + 26] = 0x99;
  off += 27;

  in[1] = (uint8_t)(off - 2u);

  qbt_stylus_adv_target target = { .has_mac = true, .profile_idx = 0 };
  memcpy(target.mac_le, kPenMacLe, 6);

  uint8_t out[260];
  unsigned out_len = 0;
  CHECK(qbt_ble_adv_fixup_event(in, off, out, sizeof(out), kTestProfiles, 1, &target, NULL, &out_len));
  CHECK(out[0] == 0x3e && out[2] == 0x0d && out[3] == 0x02);
  CHECK(out[1] + 2u == out_len);
  CHECK(memcmp(out + 4, in + 4, 28) == 0);
  const unsigned r1 = 4u + 28u;
  CHECK(memcmp(out + r1, in + r1, 23) == 0);
  CHECK(out[r1 + 23] == 29u);
  CHECK(out[r1 + 24] == 0x02 && out[r1 + 25] == 0x01 && out[r1 + 26] == 0x06);
  CHECK(out_len == r1 + 24u + 29u);
}

static void test_scan_rsp_learning_and_truncation(void) {
  const qbt_stylus_adv_profile custom_profiles[2] = {
      kTestProfiles[0],
      {
          .name = "Xiaomi Focus Pen Pro Gen 3 LongName",
          .appearance = 0x03c2u,
          .service_uuid16 = 0x1812u,
          .flags = 0x06u,
          .addr_type = 0x00u,
          .match_oui = { 0x02, 0x05, 0x04 },
          .match_name = "MI_PEN_V3",
      },
  };

  const uint8_t raw_ad[11] = { 0x0a, 0x09, 'M','I','_','P','E','N','_','V','3' };
  uint8_t in[64];
  in[0] = 0x3e;
  in[1] = (uint8_t)(2 + 10 + sizeof(raw_ad));
  in[2] = 0x02; in[3] = 0x01; in[4] = 0x00; in[5] = 0x00;
  memcpy(in + 6, kPenMacLe, 6);
  in[12] = (uint8_t)sizeof(raw_ad);
  memcpy(in + 13, raw_ad, sizeof(raw_ad));
  in[13 + sizeof(raw_ad)] = 0xc0;

  qbt_stylus_adv_target no_dock = { .has_mac = false };
  qbt_stylus_adv_cache cache;
  memset(&cache, 0, sizeof(cache));
  uint8_t out[260];
  unsigned out_len = 0;
  CHECK(qbt_ble_adv_fixup_event(in, 2u + in[1], out, sizeof(out),
                                custom_profiles, 2, &no_dock, &cache, &out_len));
  CHECK(out[12] == 31u);
  CHECK(out[13 + 11] == 19u && out[13 + 12] == 0x08u);
  CHECK(memcmp(out + 13 + 13, "Xiaomi Focus Pen P", 18) == 0);

  /* SCAN_RSP name match learns radio MAC, then subsequent nameless ADV_IND rewrites. */
  qbt_stylus_adv_cache pen_cache;
  memset(&pen_cache, 0, sizeof(pen_cache));
  const uint8_t scan_rsp_ad[18] = {
      0x11, 0x09, 'X','i','a','o','m','i',' ','F','o','c','u','s',' ','P','e','n'
  };
  uint8_t sr[64];
  sr[0] = 0x3e; sr[1] = (uint8_t)(2 + 10 + sizeof(scan_rsp_ad));
  sr[2] = 0x02; sr[3] = 0x01; sr[4] = 0x04; sr[5] = 0x00;
  memcpy(sr + 6, kRadioMacLe, 6);
  sr[12] = (uint8_t)sizeof(scan_rsp_ad);
  memcpy(sr + 13, scan_rsp_ad, sizeof(scan_rsp_ad));
  sr[13 + sizeof(scan_rsp_ad)] = 0xd6;
  CHECK(qbt_ble_adv_fixup_event(sr, 2u + sr[1], out, sizeof(out),
                                kTestProfiles, 1, &no_dock, &pen_cache, &out_len));
  CHECK(out[12] == 26u);
  qbt_stylus_adv_target known = {.has_mac=true};
  memcpy(known.mac_le, kPenMacLe, 6);
  CHECK(!qbt_ble_adv_fixup_event(sr, 2u+sr[1], out, sizeof out, kTestProfiles, 1, &known, &pen_cache, &out_len));
  uint8_t near[19];
  memcpy(near, scan_rsp_ad, sizeof scan_rsp_ad);
  near[0] = 0x12; near[18] = 'X';
  CHECK(!qbt_adv_match_profile(kTestProfiles, 1, NULL, NULL, 0, kOtherMacLe, near, sizeof near));
  near[0] = 0x11; near[1] = 0x08;
  CHECK(!qbt_adv_match_profile(kTestProfiles, 1, NULL, NULL, 0, kOtherMacLe, near, sizeof near-1));

  uint8_t adv[32];
  adv[0] = 0x3e; adv[1] = 12; adv[2] = 0x02; adv[3] = 0x01;
  adv[4] = 0x00; adv[5] = 0x00;
  memcpy(adv + 6, kRadioMacLe, 6);
  adv[12] = 0; adv[13] = 0xd6;
  CHECK(qbt_ble_adv_fixup_event(adv, 14u, out, sizeof(out),
                                kTestProfiles, 1, &no_dock, &pen_cache, &out_len));
  CHECK(out[12] == 29u && out[13] == 0x02 && out[14] == 0x01 && out[15] == 0x06);

  /* A random address must not reuse a public-address cache entry. */
  adv[5] = 1u;
  CHECK(!qbt_ble_adv_fixup_event(adv, 14u, out, sizeof(out),
                                 kTestProfiles, 1, &no_dock, &pen_cache, &out_len));

  /* Malformed truncated event fails safely. */
  CHECK(!qbt_ble_adv_fixup_event(in, 8u, out, sizeof(out),
                                 custom_profiles, 2, &no_dock, &cache, &out_len));
}

static void test_batched_scan(bool ext) {
  const unsigned overhead = ext ? 24u : 10u;
  const unsigned prefix = ext ? 24u : 9u;
  const unsigned address = ext ? 3u : 2u;
  uint8_t in[160] = {0x3e, 0, ext ? 0x0d : 2, 3}, out[160];
  uint8_t *adv = in + 4;
  uint8_t *keyboard = adv + overhead;
  uint8_t *scan = keyboard + overhead + 4;
  const uint8_t name[] = {3, 9, 'K', 'B'};
  adv[0] = keyboard[0] = ext ? 0x13 : 0;
  adv[address - 1] = 1;
  memcpy(adv + address, kPenRpa, 6);
  memcpy(keyboard + address, kOtherMacLe, 6);
  keyboard[prefix - 1] = sizeof name;
  memcpy(keyboard + prefix, name, sizeof name);
  scan[0] = ext ? 0x1b : 4;
  scan[address - 1] = 1;
  memcpy(scan + address, kPenRpa, 6);
  scan[prefix - 1] = 18;
  scan[prefix] = 17;
  scan[prefix + 1] = 9;
  memcpy(scan + prefix + 2, "Xiaomi Focus Pen", 16);
  adv[ext ? 13 : 9] = 0xcf;
  scan[ext ? 13 : 27] = 0xc2;
  const unsigned n = 4 + 3 * overhead + 4 + 18;
  in[1] = n - 2;

  ShengPenBle s = {.enabled = 1};
  /* A missing final report must roll back any names learned in this event. */
  in[3] = 4;
  CHECK(!sheng_pen_ble_fix(&s, NULL, in, n, out, sizeof out));
  CHECK(!s.cache.entries[0].valid && !s.rewritten);
  in[3] = 3;
  if (ext) {
    scan[0] |= 0x20;  /* Incomplete extended data. */
    CHECK(!sheng_pen_ble_fix(&s, NULL, in, n, out, sizeof out));
    CHECK(!s.cache.entries[0].valid);
    scan[0] &= ~0x20u;
  }
  unsigned m = sheng_pen_ble_fix(&s, NULL, in, n, out, sizeof out);
  CHECK(m == n + 29 + 8 && out[1] + 2u == m && out[3] == 3);
  CHECK(out[4 + prefix - 1] == 29 && out[4 + prefix + 1] == 1);
  CHECK(out[4 + (ext ? 13 : 38)] == 0xcf);
  CHECK(!memcmp(out + 4 + overhead + 29, keyboard, overhead + 4));
  const uint8_t *sr = out + 4 + 2 * overhead + 29 + 4;
  CHECK(sr[prefix - 1] == 26 && sr[ext ? 13 : 35] == 0xc2);
  CHECK(s.cache.next_slot == 1 && s.rewritten == 1);

  /* Under space pressure, keep the keyboard whole and use the scan response. */
  m = sheng_pen_ble_fix(&s, NULL, in, n, out, n + 8);
  CHECK(m == n + 8 && !memcmp(out + 4, adv, 2 * overhead + 4));
  CHECK(out[m - overhead - 26 + prefix - 1] == 26);
}

static void test_identity_reconnect(void) {
  ShengPenBle s = {.enabled = 1};
  uint8_t out[258];
  uint8_t link[36] = {0x3e, 34, 0x29, 0, 0x34, 0x02, 0, 2};
  uint8_t req[] = {0x3e,11,6,0x34,0x02,6,0,24,0,0,0,100,0};
  const uint8_t disc[] = {5,4,0,0x34,0x02,0x13};
  qbt_adv_cache_learn(&s.cache, 1, kPenRpa, 0);
  memcpy(link + 8, kPenMacLe, 6);
  memcpy(link + 14, kPenRpa, 6); /* local RPA must not match */
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, sizeof link, out, sizeof out) && !s.connected);
  memcpy(link + 20, kPenRpa, 6);
  qbt_stylus_adv_target dock = {.has_mac = true};
  memcpy(dock.mac_le, kOtherMacLe, 6);
  CHECK(!sheng_pen_ble_fix(&s, &dock, link, sizeof link, out, sizeof out) && !s.connected);
  link[3] = 1;
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, sizeof link, out, sizeof out) && !s.connected);
  link[3] = 0; link[6] = 1;
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, sizeof link, out, sizeof out) && !s.connected);
  link[6] = 0;
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, sizeof link, out, sizeof out) && s.connected);
  CHECK(sheng_pen_ble_fix(&s, NULL, req, sizeof req, out, sizeof out) == sizeof req && out[5] == 12);
  CHECK(!sheng_pen_ble_fix(&s, NULL, disc, sizeof disc, out, sizeof out) && !s.connected);
  /* Reconnect without a new discovery, using the resolved public identity. */
  link[1] = 19; link[2] = 1; link[7] = 1;
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, 21, out, sizeof out) && !s.connected);
  link[7] = 0;
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, 21, out, sizeof out) && s.connected);
  uint8_t reset[] = {0x0e,4,1,3,12,1};
  CHECK(!sheng_pen_ble_fix(&s, NULL, reset, sizeof reset, out, sizeof out) && s.connected);
  reset[5] = 0;
  CHECK(!sheng_pen_ble_fix(&s, NULL, reset, sizeof reset, out, sizeof out) && !s.connected);
  CHECK(s.enabled && !s.handle && !s.cache.next_slot && s.adjusted == 1);
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, 21, out, sizeof out) && !s.connected);
  link[1] = 31; link[2] = 0x0a; link[7] = 2;
  qbt_adv_cache_learn(&s.cache, 0, kPenMacLe, 0);
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, 33, out, sizeof out) && s.connected);
  const uint8_t classic[13] = {3,11,0,0x34,0x02};
  CHECK(!sheng_pen_ble_fix(&s, NULL, classic, sizeof classic, out, sizeof out) && !s.connected);
  CHECK(!sheng_pen_ble_fix(&s, NULL, link, 33, out, sizeof out) && s.connected);
  const uint8_t fault[] = {0x10,1,1};
  CHECK(!sheng_pen_ble_fix(&s, NULL, fault, sizeof fault, out, sizeof out) && !s.connected);
  CHECK(!sheng_pen_ble_fix(&s, NULL, req, sizeof req, out, sizeof out));
}

struct MockCtx {
  uint64_t time_ns;
  uint8_t rx_buf[2048];
  size_t rx_len;
  size_t rx_limit;
};
static void *m_alloc(void *c, size_t n) { (void)c; return calloc(1, n); }
static void m_free(void *c, void *p, size_t n) { (void)c; (void)n; free(p); }
static uint64_t m_now(void *c) { return ((struct MockCtx *)c)->time_ns; }
static size_t m_uart_write(void *c, const uint8_t *p, size_t n) { (void)c; (void)p; return n; }
static bool m_uart_drained(void *c) { (void)c; return true; }
static int m_uart_speed(void *c, uint32_t b) { (void)c; (void)b; return 0; }
static int m_uart_flow(void *c, bool e) { (void)c; (void)e; return 0; }
static int m_clock(void *c, bool e) { (void)c; (void)e; return 0; }
static void m_pump(void *c) { (void)c; }
static void m_wait(void *c, uint64_t t) { ((struct MockCtx *)c)->time_ns = t; }
static size_t m_receive(void *c, const uint8_t *p, size_t n) {
  struct MockCtx *m = (struct MockCtx *)c;
  if (m->rx_limit && m->rx_len >= m->rx_limit) return 0;
  if (m->rx_limit && m->rx_len + n > m->rx_limit) n = m->rx_limit - m->rx_len;
  if (m->rx_len + n > sizeof(m->rx_buf)) return 0;
  memcpy(m->rx_buf + m->rx_len, p, n);
  m->rx_len += n;
  return n;
}
static int m_fw_get(void *c, const char *n, const uint8_t **d, size_t *s) {
  (void)c; (void)n; (void)d; (void)s; return -ENOENT;
}
static void m_fw_put(void *c, const uint8_t *d, size_t s) { (void)c; (void)d; (void)s; }

static ShengPenBle gPen;
unsigned sheng_pen_ble_event(const uint8_t *e, unsigned n, uint8_t *out, unsigned cap) {
  qbt_stylus_adv_target dock = {.has_mac=true};
  memcpy(dock.mac_le, kPenMacLe, 6);
  return sheng_pen_ble_fix(&gPen, &dock, e, n, out, cap);
}

static void test_qbt_default_off_and_opt_in(void) {
  struct MockCtx ctx;
  memset(&ctx, 0, sizeof(ctx));

  struct qbt_platform plat = {
      .context = &ctx,
      .allocate = m_alloc, .release = m_free, .now_ns = m_now,
      .uart_write = m_uart_write, .uart_drained = m_uart_drained,
      .uart_speed = m_uart_speed, .uart_flow = m_uart_flow,
      .clock = m_clock, .pump = m_pump, .wait_until = m_wait,
      .receive = m_receive, .firmware_get = m_fw_get, .firmware_put = m_fw_put,
  };
  struct qbt *q = qbt_create(&plat);
  CHECK(q != NULL);
  q->info.state = 2;
  qbt_set_service(q, true);

  uint8_t h4[40];
  memset(h4, 0, sizeof(h4));
  h4[0] = 0x04; h4[1] = 0x3e; h4[2] = 2u + 24u + 2u;
  h4[3] = 0x0d; h4[4] = 0x01;
  h4[5] = 0x13; h4[6] = 0x00; h4[7] = 0x00;
  memcpy(h4 + 8, kPenMacLe, 6);
  h4[28] = 2u; h4[29] = 0x01; h4[30] = 0xff;
  const size_t total = 31u;

  /* 1. Default OFF: without board registration, packet passes verbatim. */
  CHECK(qbt_receive(q, h4, total) == total);
  CHECK(ctx.rx_len == total && memcmp(ctx.rx_buf, h4, total) == 0);
  struct qbt_stats st;
  qbt_get_stats(q, &st);
  CHECK(gPen.rewritten == 0u);

  /* 2. Opt-in enabled: split-chunk H4 stream rewrites matching report. */
  ctx.rx_len = 0;
  gPen.enabled = 1u;
  for (size_t off = 0; off < total; off += 3u) {
    size_t chunk = total - off < 3u ? total - off : 3u;
    CHECK(qbt_receive(q, h4 + off, chunk) == chunk);
  }
  CHECK(ctx.rx_len == 1u + 2u + 2u + 24u + 29u);
  CHECK(ctx.rx_buf[0] == 0x04 && ctx.rx_buf[1] == 0x3e);
  CHECK(ctx.rx_buf[2] == 2u + 24u + 29u);
  CHECK(ctx.rx_buf[28] == 29u);
  CHECK(ctx.rx_buf[29] == 0x02 && ctx.rx_buf[30] == 0x01 && ctx.rx_buf[31] == 0x06);

  qbt_get_stats(q, &st);
  CHECK(gPen.rewritten == 1u);
  CHECK(st.discovery.le_extended_reports == 2u);

  /* 3. ACL packet (0x02) passes through untouched. */
  ctx.rx_len = 0;
  const uint8_t acl[8] = { 0x02, 0x40, 0x20, 0x03, 0x00, 0xaa, 0xbb, 0xcc };
  CHECK(qbt_receive(q, acl, sizeof(acl)) == sizeof(acl));
  CHECK(ctx.rx_len == sizeof(acl) && memcmp(ctx.rx_buf, acl, sizeof(acl)) == 0);

  /* Only the matched pen may request a 15 ms interval within its own range. */
  uint8_t link[21] = {0x3e,19,1,0,4,0,0,0};
  uint8_t req[13] = {0x3e,11,6,4,0,6,0,24,0,0,0,100,0};
  uint8_t output[32];
  memcpy(link+8, kPenMacLe, 6);
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  CHECK(!sheng_pen_ble_event(link, sizeof link, output, sizeof output));
  CHECK(sheng_pen_ble_event(req, sizeof req, output, sizeof output) == sizeof req);
  CHECK(output[5] == 12 && output[7] == 24 && req[5] == 6 && gPen.adjusted == 1);
  req[3] = 5;
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  req[3] = 4; req[7] = 9;
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  req[7] = 24; req[9] = 200;
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  req[9] = 0;
  const uint8_t disc[] = {5,4,0,4,0,19};
  CHECK(!sheng_pen_ble_event(disc, sizeof disc, output, sizeof output));
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  memcpy(link+8, kOtherMacLe, 6);
  CHECK(!sheng_pen_ble_event(link, sizeof link, output, sizeof output));
  CHECK(!sheng_pen_ble_event(req, sizeof req, output, sizeof output));
  CHECK(!sheng_pen_ble_event(link, sizeof link - 1u, output, sizeof output));
  CHECK(!sheng_pen_ble_event(link, sizeof link, output, 8u));

  /* Real H4 queue, simultaneous keyboard and pen. A short host write must
   * preserve keyboard readiness before a pen request and never rewrite twice. */
  uint8_t enhanced[37] = {4,0x3e,34,0x29,0,4,0,0,0};
  memcpy(enhanced + 9, kPenMacLe, 6);
  uint8_t keyboard[22] = {4,0x3e,19,1,0,5,0,0,0};
  memcpy(keyboard + 9, kOtherMacLe, 6);
  CHECK(qbt_receive(q, enhanced, sizeof enhanced) == sizeof enhanced && gPen.connected);
  CHECK(qbt_receive(q, keyboard, sizeof keyboard) == sizeof keyboard && gPen.connected);
  const uint8_t features[15] = {4,0x3e,12,4,0,5,0,0x20,1};
  const uint8_t ready[] = {
    4,0x3e,11,7,5,0,27,0,72,1,27,0,72,1,
    4,0x3e,6,12,0,5,0,1,1
  };
  uint8_t params[] = {4,0x3e,11,6,4,0,6,0,24,0,0,0,100,0};
  ctx.rx_len = 0;
  ctx.rx_limit = 5;
  CHECK(qbt_receive(q, features, sizeof features) == sizeof features);
  CHECK(qbt_receive(q, params, sizeof params) == 0 && ctx.rx_len == 5);
  CHECK(gPen.adjusted == 1 && q->le_pending_count == 2);
  const unsigned pos = sizeof features + sizeof ready;
  ctx.rx_limit = pos + 7;
  CHECK(qbt_receive(q, params, sizeof params) == sizeof params && gPen.adjusted == 2);
  CHECK(ctx.rx_len == ctx.rx_limit && !memcmp(ctx.rx_buf, features, sizeof features));
  CHECK(!memcmp(ctx.rx_buf + sizeof features, ready, sizeof ready));
  ctx.rx_limit = 0;
  qbt_step(q);
  CHECK(ctx.rx_len == pos + sizeof params && !q->le_pending_count && gPen.adjusted == 2);
  CHECK(ctx.rx_buf[pos + 6] == 12 && params[6] == 6);
  params[4] = 5;
  ctx.rx_len = 0;
  CHECK(qbt_receive(q, params, sizeof params) == sizeof params && gPen.adjusted == 2);
  CHECK(ctx.rx_len == sizeof params && !memcmp(ctx.rx_buf, params, sizeof params));
  /* Reuse the same handle for the keyboard after a missed disconnect. */
  memcpy(enhanced + 9, kOtherMacLe, 6);
  CHECK(qbt_receive(q, enhanced, sizeof enhanced) == sizeof enhanced && !gPen.connected);
  params[4] = 4;
  ctx.rx_len = 0;
  CHECK(qbt_receive(q, params, sizeof params) == sizeof params && gPen.adjusted == 2);
  CHECK(ctx.rx_len == sizeof params && !memcmp(ctx.rx_buf, params, sizeof params));
  qbt_destroy(q);
}

static void test_name_length_and_anonymous_addresses(void) {
  char name[256];
  uint8_t out[300];
  memset(name, 'p', sizeof(name));
  name[255] = 0;
  qbt_stylus_adv_profile p = {.name = name, .addr_type = QBT_STYLUS_ADDR_TYPE_ANY};
  CHECK(qbt_adv_build_payload(&p, true, out, sizeof(out)) == 256u);
  CHECK(out[0] == 255u && out[1] == 0x08u && !memcmp(out + 2, name, 254));
  name[254] = 0;
  CHECK(qbt_adv_build_payload(&p, true, out, sizeof(out)) == 256u);
  CHECK(out[0] == 255u && out[1] == 0x09u);

  qbt_stylus_adv_cache cache = {0};
  qbt_stylus_adv_target target = {.has_mac = true};
  memcpy(target.mac_le, kPenMacLe, 6);
  CHECK(!qbt_adv_match_profile(&p, 1, &target, &cache, 0xffu, kPenMacLe, NULL, 0));
  CHECK(qbt_adv_match_profile(&p, 1, &target, &cache, 0, kPenMacLe, NULL, 0) == &p);
  p.match_oui[0] = 2; p.match_oui[1] = 5; p.match_oui[2] = 4;
  CHECK(!qbt_adv_match_profile(&p, 1, NULL, &cache, 0xffu, kPenMacLe, NULL, 0));
  CHECK(qbt_adv_match_profile(&p, 1, NULL, &cache, 1, kPenMacLe, NULL, 0) == &p);
  const uint8_t ad[] = {2, 0x09, 'P'};
  p.match_name = "P";
  CHECK(!qbt_adv_match_profile(&p, 1, NULL, &cache, 0xffu, kPenMacLe, ad, sizeof(ad)));
  memset(p.match_oui, 0, sizeof(p.match_oui));
  /* An anonymous advertisement cannot be tied to a particular pen. */
  CHECK(!qbt_adv_match_profile(&p, 1, NULL, &cache, 0xffu, kPenMacLe, ad, sizeof(ad)));
  CHECK(qbt_adv_match_profile(&p, 1, NULL, &cache, 1u, kPenMacLe, ad, sizeof(ad)) == &p);
  CHECK(!qbt_adv_match_profile(&p, 1, NULL, &cache, 0xffu, kPenMacLe, NULL, 0));
}

int main(void) {
  test_batched_scan(false);
  test_batched_scan(true);
  test_identity_reconnect();
  test_name_length_and_anonymous_addresses();
  test_legacy_02_adv_ind_and_scan_rsp();
  test_extended_0d_multi_report();
  test_scan_rsp_learning_and_truncation();
  test_qbt_default_off_and_opt_in();
  printf("PASS ble_adv_fixup_test (%d checks)\n", g_checks);
  return 0;
}
