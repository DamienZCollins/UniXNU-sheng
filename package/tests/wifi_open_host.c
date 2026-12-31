// SPDX-License-Identifier: BSD-2-Clause-Patent
// The association harness supplies the pinned station and supplicant excerpts.
// No socket, radio, saved network, credential or authentication implementation.
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nw_abi.h"
#include "nw_control.h"
#include "WifiJoinScan.h"

typedef uint8_t u8;
typedef uint32_t u32;
enum { ETH_ALEN = 6, NW_ROC_END_PREEMPT_ROAM = 1 };
static struct nw_wifi_status status;
static const struct nw_bss_info *bsses;
static unsigned bss_count, epoch, channel_snap_count;
static uint64_t bss_heard[128];
static struct nw_wifi_channel channels_snap[128];
static uint64_t lx_boottime_ns(void) { return 100000000000ull; }
static struct { bool enabled; } radio = {true};
static bool boundary_lock, stopping, scan_waiting, scan_ack_pending, active_scan_unscoped, join_waiting;
static uint64_t join_deadline;
static uint64_t lx_now_ms(void) { return 1000; }
static void lx_shared_spin_lock(bool *l) { assert(!*l); *l = true; }
static void lx_shared_spin_unlock(bool *l) { assert(*l); *l = false; }
static void sync_p2p_coex_locked(void) { assert(boundary_lock); }
static void request_p2p_preempt_locked(int request) { assert(request == NW_ROC_END_PREEMPT_ROAM); }
static void clear_connection(unsigned state) { memset(&status, 0, sizeof status); status.state = state; }
static int ether_addr_equal(const u8 *a, const u8 *b) { return !memcmp(a, b, ETH_ALEN); }
#define memzero_explicit nw_control_clear
#include "station.inc"

// Only the command sink and utility routines are stand-ins. The generated
// join() below must configure the exact target and NONE before SELECT_NETWORK.
#define CONFIG_SAE 1
#define MACSTR "%02x:%02x:%02x:%02x:%02x:%02x"
#define MAC2STR(p) (p)[0], (p)[1], (p)[2], (p)[3], (p)[4], (p)[5]
#define os_snprintf snprintf
#define os_memcpy memcpy
#define forced_memzero nw_control_clear
#define printf_encode(...) abort()
#define hexstr2bin(...) (abort(), -1)
static int is_multicast_ether_addr(const u8 *a) { return a[0] & 1; }
static int is_zero_ether_addr(const u8 *a) { static const u8 zero[6]; return ether_addr_equal(a, zero); }
static void wpa_snprintf_hex(char *hex, size_t cap, const u8 *b, size_t n) {
    assert(cap > n * 2);
    for (size_t i = 0; i < n; ++i) snprintf(hex + i * 2, cap - i * 2, "%02x", b[i]);
}
struct wpa_supplicant { const u8 *ssid, *address; size_t length; unsigned stage; int wpa_proto; };
static int fixed_command(struct wpa_supplicant *s, const char *text) {
    assert(s->stage < 2);
    assert(!strcmp(text, s->stage ? "SET sae_pwe 2" : "REMOVE_NETWORK all"));
    ++s->stage;
    return 0;
}
static int command(struct wpa_supplicant *s, char *text, int network_id) {
    char expected[96], hex[65];
    if (network_id) {
        assert(s->stage++ == 2 && !strcmp(text, "ADD_NETWORK"));
        return 7;
    }
    if (s->stage == 3) {
        wpa_snprintf_hex(hex, sizeof hex, s->ssid, s->length);
        snprintf(expected, sizeof expected, "SET_NETWORK 7 ssid %s", hex);
        assert(!strcmp(text, expected));
        if (!s->address) ++s->stage;
    } else if (s->stage == 4) {
        assert(s->address);
        snprintf(expected, sizeof expected, "SET_NETWORK 7 bssid " MACSTR, MAC2STR(s->address));
        assert(!strcmp(text, expected));
    } else if (s->stage == 5) assert(!strcmp(text, "SET_NETWORK 7 key_mgmt NONE"));
    else if (s->stage == 6) assert(!strcmp(text, "SET_NETWORK 7 scan_ssid 1"));
    else assert(s->stage == 7 && !strcmp(text, "SELECT_NETWORK 7"));
    ++s->stage;
    return 0;
}
#include "frontend.inc"

unsigned host_open_join(const uint8_t *ssid, size_t length, const uint8_t *address,
                        const struct nw_bss_info *cache, unsigned count) {
    bsses = cache; bss_count = channel_snap_count = count;
    assert(count <= 128u);
    for (unsigned i=0;i<count;++i) {
        bss_heard[i] = cache[i].age_ms < 100000u ? 100000u-cache[i].age_ms : 0;
        channels_snap[i].freq_mhz = cache[i].freq_mhz;
        channels_snap[i].band = cache[i].freq_mhz < 3000u ? NW_BAND_2GHZ : NW_BAND_5GHZ;
    }
    assert(!nw_wifi_connect(ssid, length, address, NULL, 0));
    assert(!boundary_lock && join_waiting && status.state == NW_STA_AUTH);
    const struct ui_request pending = ui;
    assert(pending.operation == NW_CONTROL_JOIN_REQUEST && !pending.password_length);
    uint8_t bytes[512];
    struct nw_control_builder b;
    assert(!nw_control_begin(&b, bytes, sizeof bytes, NW_CONTROL_EVENT, pending.operation, 0, 1, 1, NW_CONTROL_OK));
    int result;
#include "encode.inc"
    assert(!result);
    struct nw_control_view view;
    assert(!nw_control_decode(b.bytes, b.length, &view));
    size_t n = 99;
    (void)nw_control_get(&view, NW_CONTROL_ATTR_PASSWORD, &n);
    assert(!n);
    struct wpa_supplicant sink = {ssid, address, length, 0, 2};
    assert(!join(&sink, &view) && sink.stage == 8 && !sink.wpa_proto);
    uint32_t first_scan = 0;
    (void)nw_control_get_u32(&view, NW_CONTROL_ATTR_FREQUENCY, &first_scan);
    return first_scan;
}
