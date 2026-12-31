// SPDX-License-Identifier: BSD-2-Clause-Patent
// IO80211 26C5035r scan results use a 0x8e8-byte record, 2048 information-element bytes at 0x8c,
// and a continuous-clock timestamp at 0x8d0. CoreWiFi uses the timestamp to age results.
// Short requests receive the record prefix and the information elements that fit.
#ifndef SHENG_WIFI_SCAN_RESULT_H
#define SHENG_WIFI_SCAN_RESULT_H
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define SHENG_WIFI_SCAN_RESULT_BYTES 0x8e8u
#define SHENG_WIFI_SCAN_ELEMENTS 0x8cu          // where the elements start
#define SHENG_WIFI_SCAN_ELEMENTS_BYTES 2048u
#define SHENG_WIFI_SCAN_TIMESTAMP 0x8d0u

struct sheng_wifi_channel { uint32_t version, channel, flags; };
struct sheng_wifi_scan_result {
    uint32_t version; struct sheng_wifi_channel ch; uint16_t noise_known; int16_t noise, snr, rssi; uint16_t beacon_interval, capability;
    uint8_t bssid[6]; uint8_t rate_count, unused0; uint32_t rates[15]; uint8_t ssid_length, ssid[32], unused1[3]; uint32_t age_ms;
    uint8_t flags, unused2; uint16_t elements_length; uint8_t elements[SHENG_WIFI_SCAN_ELEMENTS_BYTES];
    uint8_t unused3[68];
    uint64_t timestamp;
    uint8_t unused4[16];
};

// The module snapshots at most 384 bytes of IEs. Never publish a partial
// element or use an incomplete RSN as evidence for an open network.
struct sheng_wifi_scan_metadata {
    size_t complete;
    uint8_t protected_bss, owe, transition;
};

static inline int sheng_wifi_rsn_has_owe(const uint8_t *p, size_t n)
{
    // RSN version, group cipher, pairwise suite list, then AKM suite list.
    if (n < 8 || p[0] != 1 || p[1] != 0) return 0;
    size_t count = p[6] | ((size_t)p[7] << 8);
    if (!count || count > (n - 8) / 4) return 0;
    size_t at = 8 + count * 4;
    if (n - at < 2) return 0;
    count = p[at] | ((size_t)p[at + 1] << 8);
    at += 2;
    if (count > (n - at) / 4) return 0;
    for (size_t i = 0; i < count; ++i, at += 4)
        if (!memcmp(p + at, "\x00\x0f\xac\x12", 4)) return 1;
    return 0;
}

static inline struct sheng_wifi_scan_metadata sheng_wifi_scan_inspect(
    uint16_t caps, const uint8_t *ies, size_t length, struct sheng_wifi_scan_result *out)
{
    struct sheng_wifi_scan_metadata m = {0, (uint8_t)!!(caps & 0x10u), 0, 0};
    if (out) out->rate_count = 0;
    while (m.complete < length) {
        const uint8_t id = ies[m.complete];
        if (id == 48 || id == 68) m.protected_bss = 1;  // RSN or WAPI
        if (length - m.complete < 2u) break;
        const size_t n = ies[m.complete + 1];
        const uint8_t *p = ies + m.complete + 2;
        if (n > length - m.complete - 2) break;
        if (id == 48 && sheng_wifi_rsn_has_owe(p, n)) m.owe = 1;
        if (id == 221 && n >= 4) {
            if (!memcmp(p, "\x00\x50\xf2\x01", 4)) m.protected_bss = 1;  // WPA
            // An OWE transition marker can be present on either side.
            // Do not copy, follow or substitute the peer address or name.
            if (n >= 11 && !memcmp(p, "\x50\x6f\x9a\x1c", 4) && p[10] <= 32 && 11u + p[10] <= n)
                m.transition = 1;
        }
        if (out && (id == 1 || id == 50)) {
            for (size_t i = 0; i < n && out->rate_count < 15; ++i) {
                const uint8_t half_mbps = p[i] & 0x7fu;
                if (half_mbps >= 2 && half_mbps <= 108) out->rates[out->rate_count++] = half_mbps / 2;
            }
        }
        m.complete += n + 2;
    }
    return m;
}

// When a network heard age_ms ago was heard; now_ns is the clock that counts sleep, read at the hand-out.
static inline uint64_t sheng_wifi_scan_timestamp(uint64_t now_ns, uint32_t age_ms)
{
    const uint64_t age_ns = (uint64_t)age_ms * 1000000u;
    return now_ns > age_ns ? now_ns - age_ns : 0;
}

// The elements a request of request_bytes has room for.
static inline uint16_t sheng_wifi_scan_elements_room(uint32_t request_bytes)
{
    if (request_bytes <= SHENG_WIFI_SCAN_ELEMENTS) return 0;
    const uint32_t room = request_bytes - SHENG_WIFI_SCAN_ELEMENTS;
    return (uint16_t)(room < SHENG_WIFI_SCAN_ELEMENTS_BYTES ? room : SHENG_WIFI_SCAN_ELEMENTS_BYTES);
}

// The part of a record that depends on the hand-out: the age and the time heard, and the elements the request has room for.
static inline void sheng_wifi_scan_result_stamp(struct sheng_wifi_scan_result *r, const uint8_t *elements, size_t length, uint32_t age_ms,
                                                uint64_t now_ns, uint32_t request_bytes)
{
    const uint16_t room = sheng_wifi_scan_elements_room(request_bytes);
    r->age_ms = age_ms;
    r->timestamp = sheng_wifi_scan_timestamp(now_ns, age_ms);
    r->elements_length = (uint16_t)(length < room ? length : room);
    memcpy(r->elements, elements, r->elements_length);
}
#endif
