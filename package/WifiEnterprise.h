// SPDX-License-Identifier: BSD-2-Clause-Patent
// Selection of an explicit macOS enterprise network. Never infer authentication
// policy from a network name, an empty password or another access point.
#ifndef SHENG_WIFI_ENTERPRISE_H
#define SHENG_WIFI_ENTERPRISE_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "WifiLink.h"
#include "WifiScanPolicy.h"

enum {
    ShengWpa2Enterprise=4u, ShengWpa2EnterpriseSha256=0x800u,
    ShengEapRecordSize=148u, ShengEapHeaderSize=16u, ShengEapKeySize=32u
};

static inline bool sheng_enterprise_type(uint32_t flags) {
    return flags == ShengWpa2Enterprise || flags == ShengWpa2EnterpriseSha256;
}

#if SHENG_WIFI_ETHERNET
#include "wifi/ShengWifiEap.h"
static inline bool sheng_enterprise_bss(const struct nw_bss_info *b, const uint8_t *name,
                                       size_t length, uint32_t flags) {
    static const uint8_t zero[6]={0};
    if (!b || !name || !length || length>32 || b->ssid_len!=length ||
        memcmp(name,b->ssid,length) || (b->caps & 0x13u)!=0x11u ||
        b->age_ms>=SHENG_WIFI_RESCAN_MS || (b->bssid[0]&1) || !memcmp(b->bssid,zero,6) ||
        !b->ie_len || b->ie_len>sizeof b->ie || b->freq_mhz>=5925 || !sheng_wifi_channel_number(b->freq_mhz))
        return false;
    return sheng_wifi_eap_hint(b->ie,b->ie_len,flags,name,length)>0;
}
#endif
#endif
