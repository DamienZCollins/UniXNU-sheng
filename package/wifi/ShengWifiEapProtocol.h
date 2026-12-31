// SPDX-License-Identifier: BSD-2-Clause-Patent
// One interpretation of the association and control-port fields on both
// sides of org.unixnu.wifi.control. A password attribute always belongs to
// the ordinary profile, including its zero-length OPEN form.
#ifndef SHENG_WIFI_EAP_PROTOCOL_H
#define SHENG_WIFI_EAP_PROTOCOL_H
#include "ShengWifiEap.h"
#include "nw_control.h"
#include <string.h>

struct sheng_eap_target {
    uint64_t session, owner, generation;
    uint32_t upper, frequency, pmf;
    uint8_t peer[6], ssid[32], ssid_len;
};

static inline int sheng_eap_unicast(const uint8_t *p)
{
    static const uint8_t zero[6] = {0};
    return p && !(p[0] & 1) && memcmp(p, zero, 6);
}

static inline int sheng_eap_peer(const struct sheng_eap_target *t, const uint8_t *bssid,
                                 const uint8_t *ssid, size_t n, uint32_t frequency)
{
    return t->session && bssid && ssid && n && n <= sizeof t->ssid && n == t->ssid_len &&
           frequency == t->frequency && !memcmp(t->peer, bssid, 6) && !memcmp(t->ssid, ssid, n);
}

static inline int sheng_eap_same(const struct sheng_eap_target *t, const struct nw_control_view *v)
{
    return t->owner && t->owner == v->header.session && t->generation &&
           t->generation == v->header.generation;
}

static inline int sheng_eap_token(const struct sheng_eap_target *t, const struct nw_control_view *v)
{
    uint64_t session;
    size_t n;
    const uint8_t *bssid = (const uint8_t *)nw_control_get(v, NW_CONTROL_ATTR_BSSID, &n);
    return sheng_eap_same(t, v) && bssid && n == 6 && !memcmp(bssid, t->peer, 6) &&
           !nw_control_get_u64(v, NW_CONTROL_ATTR_EAP_SESSION, &session) &&
           session && t->session == session;
}

// A malformed external selection cannot fall back to NONE or a PSK.
static inline int sheng_eap_selection(const struct nw_control_view *v, struct sheng_eap_target *t)
{
    if (!nw_control_get(v, NW_CONTROL_ATTR_EXTERNAL_EAP, NULL) &&
        !nw_control_get(v, NW_CONTROL_ATTR_EAP_SESSION, NULL) &&
        !nw_control_get(v, NW_CONTROL_ATTR_MFP, NULL)) return 0;
    size_t n, len;
    const uint8_t *bssid = (const uint8_t *)nw_control_get(v, NW_CONTROL_ATTR_BSSID, &n);
    const uint8_t *ssid = (const uint8_t *)nw_control_get(v, NW_CONTROL_ATTR_SSID, &len);
    if (v->header.operation != NW_CONTROL_JOIN_REQUEST || v->header.kind != NW_CONTROL_EVENT ||
        v->header.status || !v->header.session || !v->header.generation ||
        nw_control_get(v, NW_CONTROL_ATTR_PASSWORD, NULL) || nw_control_get(v, NW_CONTROL_ATTR_KEY, NULL) ||
        !ssid || !len || len > 32 || n != 6 || !sheng_eap_unicast(bssid) ||
        nw_control_get_u64(v, NW_CONTROL_ATTR_EAP_SESSION, &t->session) || !t->session ||
        nw_control_get_u32(v, NW_CONTROL_ATTR_EXTERNAL_EAP, &t->upper) ||
        (t->upper != 4 && t->upper != 0x800) ||
        nw_control_get_u32(v, NW_CONTROL_ATTR_FREQUENCY, &t->frequency) ||
        t->frequency < 2412 || t->frequency >= 5925 ||
        nw_control_get_u32(v, NW_CONTROL_ATTR_MFP, &t->pmf) ||
        t->pmf > 1 || (!t->pmf && t->upper == 0x800)) return -1;
    t->owner = v->header.session;
    t->generation = v->header.generation;
    memcpy(t->peer, bssid, 6);
    memcpy(t->ssid, ssid, len);
    t->ssid_len = (uint8_t)len;
    return 1;
}

// The advertised SSID is rechecked against the full, current cfg80211
// record. Extra association IEs may omit it, but cannot rename the peer.
static inline int sheng_eap_match_ies(const struct sheng_eap_target *t, const uint8_t *ies,
                                      size_t n, int request)
{
    if (sheng_wifi_eap_profile(ies, n, t->upper, request) != (t->pmf ? 2 : 1)) return 0;
    int named = 0;
    while (n) {
        const size_t len = ies[1];
        if (!ies[0]) {
            if (named || len != t->ssid_len || memcmp(ies + 2, t->ssid, len)) return 0;
            named = 1;
        }
        n -= len + 2;
        ies += len + 2;
    }
    return request || named;
}

static inline int sheng_eap_association(const struct sheng_eap_target *t,
    uint32_t pairwise, uint32_t group, uint32_t akm, uint32_t versions, uint32_t pmf,
    const uint8_t *ies, size_t n)
{
    return t->session && pairwise == 0x000fac04 && group == 0x000fac04 &&
           akm == (t->upper == 4 ? 0x000fac01u : 0x000fac05u) && versions == 2 &&
           pmf == t->pmf && sheng_eap_match_ies(t, ies, n, 1);
}

static inline unsigned sheng_eap_be16(const uint8_t *p)
{
    return ((unsigned)p[0] << 8) | p[1];
}

// Validate the whole PDU. Only the WPA state machine sees EAPOL-Key.
static inline int sheng_eap_key(const uint8_t *p, size_t n)
{
    return p && n >= 99 && n <= 4096 && p[0] >= 1 && p[0] <= 3 && p[1] == 3 &&
           sheng_eap_be16(p + 2) == n - 4 && p[4] == 2 && sheng_eap_be16(p + 97) == n - 99;
}

static inline int sheng_eap_native(const uint8_t *p, size_t n, int outbound)
{
    if (!p || n < 4 || n > 4096 || !p[0] || p[0] > 3 || sheng_eap_be16(p + 2) != n - 4) return 0;
    if (outbound && (p[1] == 1 || p[1] == 2)) return n == 4;
    if (p[1] || n < 8 || sheng_eap_be16(p + 6) != n - 4) return 0;
    if (outbound) return p[4] == 2 && n >= 9 && p[8] != 0;
    return (p[4] == 1 && n >= 9 && p[8] != 0) || ((p[4] == 3 || p[4] == 4) && n == 8);
}

static inline int sheng_eap_destination(const uint8_t *dest, const uint8_t *peer)
{
    static const uint8_t pae[6] = {1, 0x80, 0xc2, 0, 0, 3};
    return !memcmp(dest, peer, 6) || !memcmp(dest, pae, 6);
}
#endif
