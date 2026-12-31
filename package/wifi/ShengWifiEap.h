// SPDX-License-Identifier: BSD-2-Clause-Patent
// Shared by the board, the station and the native supplicant adapter.
#ifndef SHENG_WIFI_EAP_H
#define SHENG_WIFI_EAP_H
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif
// A session identifies one explicit join, even on the same BSSID.
int nw_wifi_connect_enterprise(const uint8_t *ssid, size_t len, const uint8_t *bssid,
                               uint64_t session, uint32_t auth_upper);
int nw_wifi_set_pmk(const uint8_t *pmk, size_t len, const uint8_t *bssid, uint64_t session);
int nw_wifi_external_eap_active(void);
uint64_t nw_wifi_external_eap_session(void);
#ifdef __cplusplus
}
#endif

static inline unsigned sheng_wifi_eap_le16(const uint8_t *p)
{
    return (unsigned)p[0] | ((unsigned)p[1] << 8);
}

static inline int sheng_wifi_eap_suite(const uint8_t *p, unsigned type)
{
    return !p[0] && p[1] == 0x0f && p[2] == 0xac && p[3] == type;
}

// Accept a complete RSNE only. A beacon can list other suites, while our own
// association must select exactly one CCMP-128 pairwise cipher and one AKM.
// PMF is mandatory for AKM 5 and is used whenever the AP offers it.
static inline int sheng_wifi_eap_rsn(const uint8_t *p, size_t n, uint32_t upper, int request)
{
    if (!p || (upper != 4 && upper != 0x800) || n < 18 ||
        sheng_wifi_eap_le16(p) != 1 || !sheng_wifi_eap_suite(p + 2, 4)) return 0;
    p += 6;
    n -= 6;
    for (unsigned list = 0; list < 2; ++list) {
        if (n < 2) return 0;
        const unsigned count = sheng_wifi_eap_le16(p);
        p += 2;
        n -= 2;
        if (!count || count > n / 4 || (request && count != 1)) return 0;
        const unsigned wanted = !list ? 4 : upper == 4 ? 1 : 5;
        int matched = 0;
        for (unsigned j = 0; j < count; ++j, p += 4, n -= 4)
            matched += sheng_wifi_eap_suite(p, wanted);
        if (matched != 1) return 0;
    }
    if (!n) return upper == 4;
    if (n < 2) return 0;
    const unsigned caps = sheng_wifi_eap_le16(p);
    const int pmf = (caps & 0x80) != 0;
    if (((upper == 0x800 || (caps & 0x40)) && !pmf) ||
        (request && pmf && !(caps & 0x40)) || (caps & 2)) return 0;
    p += 2;
    n -= 2;
    if (n) {
        if (n < 2) return 0;
        const unsigned ids = sheng_wifi_eap_le16(p);
        p += 2;
        n -= 2;
        if (ids > n / 16 || (request && ids)) return 0;
        n -= ids * 16;
        p += ids * 16;
        if (n && (n != 4 || !pmf || !sheng_wifi_eap_suite(p, 6))) return 0;
    }
    return pmf ? 2 : 1;
}

static inline int sheng_wifi_eap_profile(const uint8_t *ies, size_t n, uint32_t upper, int request)
{
    if (!ies || n > 7800) return 0;
    int mode = 0;
    while (n) {
        if (n < 2 || ies[1] > n - 2) return 0;
        const size_t len = ies[1];
        if (ies[0] == 48) {
            if (mode) return 0;
            mode = sheng_wifi_eap_rsn(ies + 2, len, upper, request);
            if (!mode) return 0;
        }
        // No WPA1 or WAPI fallback in an RSN-only profile.
        if (ies[0] == 68 || (ies[0] == 221 && len >= 4 && !ies[2] &&
            ies[3] == 0x50 && ies[4] == 0xf2 && ies[5] == 1)) return 0;
        n -= len + 2;
        ies += len + 2;
    }
    return mode;
}

// 0 rejects the BSS, 1 selects CCMP-128, 2 also selects protected management.
static inline int sheng_wifi_eap_ies(const uint8_t *ies, size_t n, uint32_t upper)
{
    return sheng_wifi_eap_profile(ies, n, upper, 0);
}

// Only a known, non-security element can be ignored at the end of a full
// nw_bss_info buffer. Extension and vendor IDs alone are ambiguous.
static inline int sheng_wifi_eap_clipped_tail(const uint8_t *ie, size_t remaining)
{
    if (remaining < 2 || ie[1] <= remaining - 2) return 0;
    switch (ie[0]) {
    case 5:   // TIM
    case 7:   // Country
    case 45:  // HT capabilities
    case 50:  // Extended supported rates
    case 59:  // Supported operating classes
    case 61:  // HT operation
    case 127: // Extended capabilities
    case 191: // VHT capabilities
    case 192: // VHT operation
        return 1;
    case 221: // WMM only
        return remaining >= 6 && !ie[2] && ie[3] == 0x50 && ie[4] == 0xf2 && ie[5] == 2;
    case 255: // HE and EHT capabilities, operation, MU EDCA and spatial reuse
        return remaining >= 3 && (ie[2] == 35 || ie[2] == 36 || ie[2] == 38 ||
                                  ie[2] == 39 || ie[2] == 106 || ie[2] == 108);
    default:
        return 0;
    }
}

// Selection hint only. Both authentication and association independently
// check the complete live cfg80211 record with sheng_eap_match_ies().
static inline int sheng_wifi_eap_hint(const uint8_t *ies, size_t n, uint32_t upper,
                                      const uint8_t *name, size_t length)
{
    if (!ies || n > 384 || !name || !length || length > 32) return 0;
    int named = 0;
    size_t at = 0;
    while (at < n) {
        const size_t remaining = n - at;
        if (remaining < 2) return 0;
        const size_t len = ies[at + 1];
        if (len > remaining - 2) {
            if (n != 384 || !sheng_wifi_eap_clipped_tail(ies + at, remaining)) return 0;
            break;
        }
        if (!ies[at]) {
            if (named || len != length) return 0;
            for (size_t i = 0; i < length; ++i)
                if (ies[at + 2 + i] != name[i]) return 0;
            named = 1;
        }
        at += 2 + len;
    }
    return named ? sheng_wifi_eap_ies(ies, at, upper) : 0;
}
#endif
