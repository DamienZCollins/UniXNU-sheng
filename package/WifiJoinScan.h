// SPDX-License-Identifier: BSD-2-Clause-Patent
// The board and station use the same bounded OPEN scan observations.
// A frequency hint never supplies an SSID, peer address or security policy.
#ifndef SHENG_WIFI_JOIN_SCAN_H
#define SHENG_WIFI_JOIN_SCAN_H
#include "WifiLink.h"
#include "WifiScanPolicy.h"
#include "WifiScanResult.h"

static inline bool sheng_wifi_join_open_bss(const struct nw_bss_info *b, uint64_t age_ms)
{
    static const uint8_t zero[6] = {0};
    if (!b || age_ms >= SHENG_WIFI_RESCAN_MS || (b->caps & 3u) != 1 ||
        (b->bssid[0] & 1) || !memcmp(b->bssid, zero, sizeof zero) ||
        b->ssid_len > sizeof b->ssid || b->ie_len > sizeof b->ie)
        return false;
    const uint32_t f = b->freq_mhz;
    if (!(f == 2484 || (f >= 2412 && f <= 2472 && (f - 2412) % 5 == 0) ||
          (f >= 5005 && f < 5925 && f % 5 == 0))) return false;
    const struct sheng_wifi_scan_metadata m = sheng_wifi_scan_inspect(b->caps, b->ie, b->ie_len, NULL);
    // nw_bss_info clips long frames at 384 bytes. Only the full cfg80211
    // record can qualify the AP at authentication and association time.
    return !m.protected_bss && (m.complete == b->ie_len || b->ie_len == sizeof b->ie);
}

static inline uint32_t sheng_wifi_join_open_frequency(
    const struct nw_bss_info *bss, const uint64_t *heard, unsigned count, uint64_t now,
    const struct nw_wifi_channel *channels, unsigned channel_count,
    const uint8_t *ssid, size_t length, const uint8_t *address)
{
    if (!ssid || !length || length > 32 || !bss || !heard || !channels) return 0;
    int best = -200;
    bool identified = false;
    uint32_t frequency = 0;
    static const uint8_t zero[32] = {0};
    for (unsigned i = 0; i < count; ++i) {
        const struct nw_bss_info *b = &bss[i];
        if (address && memcmp(address, b->bssid, 6)) continue;
        const bool named = b->ssid_len == length && !memcmp(b->ssid, ssid, length);
        // A hidden beacon can hint only for the explicitly named peer.
        // A visible, different name on that peer never qualifies.
        if (!named && !(address && (!b->ssid_len ||
                        (b->ssid_len == length && !memcmp(b->ssid, zero, length))))) continue;
        if (!heard[i] || now < heard[i] || (!named && identified) ||
            (named == identified && b->signal_dbm <= best) ||
            !sheng_wifi_join_open_bss(b, now - heard[i])) continue;
        if (!named && b->ie_len >= 2 && b->ie[0] == 0 && b->ie[1]) {
            const size_t n = b->ie[1];
            if (n != length || n > (size_t)b->ie_len - 2 ||
                (memcmp(b->ie + 2, zero, n) && memcmp(b->ie + 2, ssid, n))) continue;
        }
        for (unsigned j = 0; j < channel_count; ++j) {
            const struct nw_wifi_channel *c = &channels[j];
            if (c->freq_mhz != b->freq_mhz) continue;
            if (!sheng_wifi_primary_flags(c)) break;
            if (!named && (c->flags & (NW_CHAN_NO_IR | NW_CHAN_RADAR))) break;
            identified = named;
            best = b->signal_dbm;
            frequency = b->freq_mhz;
            break;
        }
    }
    return frequency;
}

// The extra IEs of an OPEN association may include WMM, HT, HE and other
// non-security elements. Reject an incomplete TLV or a security element.
static inline bool sheng_wifi_join_open_ies(uint16_t caps, const uint8_t *ies, size_t length)
{
    if ((length && !ies) || length > 7800) return false; // cfg80211 snapshot limit
    const struct sheng_wifi_scan_metadata m = sheng_wifi_scan_inspect(caps, ies, length, NULL);
    return !m.protected_bss && m.complete == length;
}
#endif
