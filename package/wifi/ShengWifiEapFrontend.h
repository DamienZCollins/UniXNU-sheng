// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included in the staged native frontend. The pinned 2.12 profile has no
// internal EAP peer. The OS performs EAP and all certificate checks.
#ifdef IEEE8021X_EAPOL
#error Review the native EAP owner before enabling an internal peer
#endif
#include "rsn_supp/wpa.h"

static int sheng_eap_profile_commands(struct wpa_supplicant *s, int id, unsigned pmf)
{
    char text[96];
    const char *const settings[] = {
        "proto RSN", "pairwise CCMP", "group CCMP",
        pmf ? "ieee80211w 2" : "ieee80211w 0"
    };
    for (size_t i = 0; i < sizeof settings / sizeof settings[0]; ++i) {
        os_snprintf(text, sizeof text, "SET_NETWORK %d %s", id, settings[i]);
        if (command(s, text, 0)) return -1;
    }
    return 0;
}

static int sheng_eap_link(struct wpa_supplicant *s, const struct sheng_eap_target *t)
{
    const int akm = t->upper == 4 ? WPA_KEY_MGMT_IEEE8021X : WPA_KEY_MGMT_IEEE8021X_SHA256;
    return s && s->wpa && !s->eapol && s->current_ssid && !s->disconnected &&
        s->current_ssid->bssid_set && !os_memcmp(s->current_ssid->bssid, t->peer, ETH_ALEN) &&
        sheng_eap_peer(t, s->bssid, s->current_ssid->ssid, s->current_ssid->ssid_len, s->assoc_freq) &&
        s->wpa_proto == WPA_PROTO_RSN && s->key_mgmt == akm &&
        s->pairwise_cipher == WPA_CIPHER_CCMP && s->group_cipher == WPA_CIPHER_CCMP &&
        (!t->pmf || s->mgmt_group_cipher == WPA_CIPHER_AES_128_CMAC);
}

int nw_sheng_eap_associated(void *context, const struct sheng_eap_target *t)
{
    struct wpa_supplicant *s = context;
    if (!sheng_eap_link(s, t) || s->wpa_state != WPA_ASSOCIATED) return -1;
    wpa_supplicant_req_auth_timeout(s, 120, 0);
    return 0;
}

int nw_sheng_eap_install(void *context, const struct sheng_eap_target *t, const u8 *pmk, size_t n)
{
    struct wpa_supplicant *s = context;
    if (!pmk || n != 32 || !sheng_eap_link(s, t) || s->wpa_state != WPA_ASSOCIATED) return -1;
    // The upstream setter creates the current peer's in-memory PMKSA once.
    // Clear it on every ownership transition, including aborts on the same AP.
    wpa_sm_set_pmk(s->wpa, pmk, n, NULL, t->peer);
    if (!wpa_sm_pmksa_cache_get(s->wpa, t->peer, NULL, s->current_ssid, s->key_mgmt)) return -1;
    wpa_supplicant_req_auth_timeout(s, 15, 0);
    return 0;
}

int nw_sheng_eap_port_ready(void *context, const struct sheng_eap_target *t)
{
    struct wpa_supplicant *s = context;
    // In 2.12 set_supp_port runs inside the transition to WPA_COMPLETED,
    // immediately before wpa_state is updated.
    return sheng_eap_link(s, t) && s->wpa_state == WPA_GROUP_HANDSHAKE &&
           wpa_sm_has_ptk_installed(s->wpa);
}

void nw_sheng_eap_forget(void *context, const struct sheng_eap_target *t)
{
    struct wpa_supplicant *s = context;
    if (!s || !s->wpa || !t->session) return;
    wpa_sm_aborted_cached(s->wpa);
    wpa_sm_drop_sa(s->wpa);
    wpa_sm_pmksa_cache_flush_addr(s->wpa, NULL, t->peer);
}
