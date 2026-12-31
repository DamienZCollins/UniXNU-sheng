// SPDX-License-Identifier: BSD-2-Clause-Patent
// Offline peers for extracted production functions. Never opens a socket.
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include "WifiJoinScan.h"
#include "nw_control.h"
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;
enum { ETH_ALEN = 6, NW_ROC_END_PREEMPT_ROAM = 1, WLAN_REASON_UNSPECIFIED = 1, SSID_MAX_LEN = 32 };
static const u8 ssid[] = {'n', 0, 'x'}, ap[] = {2, 3, 4, 5, 6, 7}, other[] = {2, 3, 4, 5, 6, 8};
static const u8 open_ies[] = {0, 3, 'n', 0, 'x', 221, 4, 0, 0x50, 0xf2, 2, 45, 1, 0, 255, 2, 35, 0};
static const u8 rsn_ies[] = {0, 3, 'n', 0, 'x', 48, 2, 1, 0};
static const u8 wpa_ies[] = {221, 4, 0, 0x50, 0xf2, 1};
static const u8 wapi_ies[] = {68, 0};
static int ether_addr_equal(const u8 *a, const u8 *b) { return !memcmp(a, b, ETH_ALEN); }
static int is_multicast_ether_addr(const u8 *p) { return p[0] & 1; }
static int is_zero_ether_addr(const u8 *p) { static const u8 zero[6]; return ether_addr_equal(zero, p); }
static int is_valid_ether_addr(const u8 *p) { return !is_multicast_ether_addr(p) && !is_zero_ether_addr(p); }
static struct nw_wifi_status status;
static struct nw_bss_info bsses[4];
static uint64_t bss_heard[4], join_deadline;
static struct nw_wifi_channel channels_snap[] = {
    {.band=NW_BAND_2GHZ, .freq_mhz=2412}, {.band=NW_BAND_5GHZ, .freq_mhz=5745},
    {.band=NW_BAND_5GHZ, .freq_mhz=5260, .flags=NW_CHAN_RADAR},
    {.band=NW_BAND_5GHZ, .freq_mhz=5180, .flags=NW_CHAN_NO_IR},
};
static unsigned channel_snap_count = 4, bss_count, epoch, completed, completion;
static struct { bool enabled, pending; } radio = {true, false};
static bool boundary_lock, stopping, scan_waiting, scan_ack_pending, active_scan_unscoped, join_waiting;
static u64 lx_now_ms(void) { return 2000; }
static u64 lx_boottime_ns(void) { return 60000ULL * 1000000; }
static void lx_shared_spin_lock(bool *l) { assert(!*l); *l = true; }
static void lx_shared_spin_unlock(bool *l) { assert(*l); *l = false; }
static void sync_p2p_coex_locked(void) { assert(boundary_lock); }
static void request_p2p_preempt_locked(int request) { assert(request == NW_ROC_END_PREEMPT_ROAM); }
static void clear_connection(unsigned state) { status = (struct nw_wifi_status){.state=state}; }
static void connect_done(int r) { assert(!boundary_lock); ++completed; completion = r; }
static struct nw_wifi_events nw_events = {.connect_done=connect_done};
#define memzero_explicit nw_control_clear
#include "station.inc"

// cfg80211 types and radio sinks. The production scan, find_bss,
// authenticate, associate and SET_PORT implementations run unmodified.
enum { NL80211_BAND_2GHZ, NL80211_BAND_5GHZ, NL80211_BAND_6GHZ, NUM_NL80211_BANDS };
enum { IEEE80211_CHAN_DISABLED=1, IEEE80211_CHAN_NO_IR=2, IEEE80211_CHAN_RADAR=8,
       IEEE80211_CHAN_NO_20MHZ=128, IEEE80211_MAX_SSID_LEN=32,
       NL80211_AUTHTYPE_OPEN_SYSTEM=0, NL80211_AUTHTYPE_SAE=4, NL80211_STA_FLAG_AUTHORIZED=1,
       NL80211_WPA_VERSION_1=1, NL80211_WPA_VERSION_2=2, NL80211_WPA_VERSION_3=4,
       WLAN_AKM_SUITE_PSK=2, WLAN_AKM_SUITE_PSK_SHA256=6, WLAN_AKM_SUITE_SAE=8,
       ETH_P_PAE=0x888e, IEEE80211_MODE_INFRA=0, MGMT_FRAME_PROTECTION_REQUIRED=2,
       WPA_CIPHER_NONE=1, WPA_PROTO_WPA=1, WPA_PROTO_RSN=2, WPA_KEY_MGMT_NONE=4 };
struct ieee80211_channel { unsigned center_freq, flags, band; };
struct ieee80211_supported_band { struct ieee80211_channel *channels; int n_channels, n_bitrates; };
struct wiphy { struct ieee80211_supported_band *bands[3]; unsigned max_scan_ssids, max_scan_ie_len;
               int n_cipher_suites; const u32 *cipher_suites; };
struct cfg80211_bss_ies { const u8 *data; size_t len; };
struct cfg80211_bss { struct ieee80211_channel *channel; const struct cfg80211_bss_ies *ies;
                      u16 capability; u8 bssid[6]; };
struct cfg80211_ssid { u8 ssid[32], ssid_len; };
struct cfg80211_scan_request {
    struct cfg80211_ssid *ssids; int n_ssids; u32 n_channels; const u8 *ie; size_t ie_len;
    u32 rates[3]; u8 bssid[6]; void *wdev; struct wiphy *wiphy;
    unsigned long scan_start; int tsf_report_link_id; struct ieee80211_channel *channels[];
};
struct cfg80211_scan_request_int { struct cfg80211_scan_request req; };
struct cfg80211_registered_device {
    struct wiphy wiphy; struct cfg80211_scan_request_int *scan_req; int scan_msg;
    struct ops { bool scan, auth, assoc, change_station; } *ops;
};
struct cfg80211_auth_request {
    unsigned auth_type; int link_id; const u8 *auth_data, *ie;
    size_t auth_data_len, ie_len; struct cfg80211_bss *bss;
};
struct cfg80211_assoc_request {
    int link_id, use_mfp; struct cfg80211_bss *bss; const u8 *ie, *prev_bssid; size_t ie_len;
    struct { unsigned wpa_versions, cipher_group, n_ciphers_pairwise, ciphers_pairwise[1],
             n_akm_suites, akm_suites[1], control_port, control_port_ethertype, control_port_no_encrypt,
             control_port_over_nl80211, control_port_no_preauth; } crypto;
};
struct station_parameters { int listen_interval, support_p2p_ps, sta_flags_mask, sta_flags_set; };
static struct ieee80211_channel low[] = {{2412,0,0},{2417,IEEE80211_CHAN_NO_IR,0}};
static struct ieee80211_channel high[] = {{5180,IEEE80211_CHAN_NO_IR,1},{5200,IEEE80211_CHAN_DISABLED,1},
    {5260,IEEE80211_CHAN_RADAR,1},{5745,0,1},{5785,IEEE80211_CHAN_NO_20MHZ,1}};
static struct ieee80211_channel six[] = {{5955,0,2}};
static struct ieee80211_supported_band bands[] = {{low,2,2},{high,5,2},{six,1,2}};
static const u32 ciphers[] = {4};
static struct ops ops = {true,true,true,true};
static struct cfg80211_registered_device device = {
    .wiphy={{&bands[0],&bands[1],&bands[2]}, 4, 256, 1, ciphers}, .ops=&ops
};
static struct wireless { int conn_owner_nlportid; bool connected; u8 disconnect_bssid[6];
    struct { struct {u8 connected_addr[6];} client; } u; } wireless;
static struct net_device {struct wireless *ieee80211_ptr;} net={&wireless}, *primary=&net;
static struct cfg80211_bss_ies live_ies;
static struct cfg80211_bss peer;
static int references, rcus, scan_error, change_error, associations;
static u64 owner=1, generation=1;
static unsigned long scan_cache_mark, jiffies=211;
static bool scan_cache_mark_valid;
static struct { void (*event)(unsigned, int, const struct nw_control_view *); } observer = {event};
#define BIT(n) (1u << (n))
#define cpu_to_be16(n) (n)
#define kzalloc(n, flags) calloc(1,n)
#define kfree free
#define dev_hold(p) ((void)(p))
#define nl80211_send_scan_start(r, w) ((void)0)
#define eth_broadcast_addr(a) memset(a, 255, 6)
#define rcu_read_lock() (++rcus)
#define rcu_read_unlock() (--rcus)
#define rcu_dereference(p) (assert(rcus == 1), (p))
#define nw_wifi_control_publish(session, p, n) 0
#define common_error(e) (e)
#define ieee80211_get_num_supported_channels(w) 8
static u32 get_unaligned_le32(const u8 *p) { u32 value; memcpy(&value, p, 4); return value; }
static struct ieee80211_channel *ieee80211_get_channel(struct wiphy *w, u32 f) {
    for (int band=0; band<3; ++band) for (int i=0; i<w->bands[band]->n_channels; ++i)
        if (w->bands[band]->channels[i].center_freq == f) return &w->bands[band]->channels[i];
    return NULL;
}
static int cfg80211_scan(struct cfg80211_registered_device *r) { assert(r->scan_req); return scan_error; }
static struct cfg80211_bss *cfg80211_get_bss(struct wiphy *w, struct ieee80211_channel *channel,
        const u8 *address, const u8 *name, size_t len, int type, int privacy) {
    (void)w; (void)name; (void)len; (void)type; (void)privacy;
    if (channel != peer.channel || !ether_addr_equal(address,peer.bssid)) return NULL;
    ++references;
    return &peer;
}
#define IEEE80211_BSS_TYPE_ESS 1
#define IEEE80211_PRIVACY_ANY 0
static void cfg80211_put_bss(struct wiphy *w, struct cfg80211_bss *b) {
    assert(w && b==&peer && references==1 && !rcus); --references;
}
static int cfg80211_mlme_auth(struct cfg80211_registered_device *r, struct net_device *n,
                              struct cfg80211_auth_request *a) {
    assert(r==&device && n==primary && a->bss==&peer); return 0;
}
static int cfg80211_mlme_assoc(struct cfg80211_registered_device *r, struct net_device *n,
                              struct cfg80211_assoc_request *a, void *unused) {
    assert(!unused && n==primary && r==&device && a->bss==&peer);
    assert(a->crypto.control_port && a->crypto.control_port_over_nl80211);
    ++associations; return 0;
}
static int rdev_change_station(struct cfg80211_registered_device *r, struct net_device *n,
                               const u8 *address, struct station_parameters *s) {
    assert(r==&device && n==primary && address && s->sta_flags_mask==BIT(NL80211_STA_FLAG_AUTHORIZED));
    return change_error;
}
#include "WifiJoinScanCfg.inc"
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wsign-compare"
#include "control.inc"
#pragma clang diagnostic pop

#define WPAS_MAX_SCAN_SSIDS 4
struct sheng_driver { struct {int max_scan_ssids;} capability; unsigned join_frequency, scan_active; };
struct wpa_driver_scan_params {
    struct {const u8 *ssid; size_t ssid_len;} ssids[2];
    size_t num_ssids;
    int mac_addr_rand, p2p_probe, *freqs;
    const u8 *extra_ies;
    size_t extra_ies_len;
};
#define os_memcpy memcpy
#define os_memset memset
#define eloop_cancel_timeout(...) ((void)0)
#define eloop_register_timeout(...) ((void)0)
static void WPA_PUT_LE32(u8 *p,u32 value) { memcpy(p,&value,4); }
struct wpa_driver_associate_params {
    const u8 *bssid, *ssid, *wpa_ie, *prev_bssid; size_t ssid_len, wpa_ie_len;
    unsigned mode, pairwise_suite, group_suite, mgmt_group_suite, key_mgmt_suite, wpa_proto, mgmt_frame_protection;
    struct {unsigned freq;} freq;
};
#define wpa_cipher_to_suite(proto, cipher) (cipher)
#define wpa_akm_to_suite(key) ((key) == WPA_KEY_MGMT_NONE ? 0 : WLAN_AKM_SUITE_PSK)
#define wpa_key_mgmt_sae(key) ((key) == WLAN_AKM_SUITE_SAE)
#define sheng_invalid(b) (abort(), -1)
static int sheng_begin(struct sheng_driver *d, struct nw_control_builder *b, void *bytes, size_t n, unsigned op) {
    (void)d; return nw_control_begin(b,bytes,n,NW_CONTROL_REQUEST,op,1,owner,generation,0);
}
static bool original_association;
static int sheng_rpc(struct sheng_driver *d, struct nw_control_builder *b, struct nw_control_view *reply) {
    (void)d;
    assert(!nw_control_decode(b->bytes,b->length,reply));
    struct cfg80211_registered_device *rdev=&device;
    struct nw_control_view *request=reply;
    u32 value;
    switch (reply->header.operation) {
    case NW_CONTROL_SCAN: return scan(rdev,request);
    case NW_CONTROL_ASSOCIATE: return (original_association ? previous_associate : associate)(rdev, request);
#include "port.inc"
    default: abort();
    }
}
#include "driver.inc"

// Retain one supplicant object for the transition. Stub only dependencies
// outside the selected upstream routines, never the protocol variable.
#define CONFIG_SAE 1
#define CONFIG_SME 1
#define CONFIG_NO_RRM 1
#define CONFIG_NO_ROBUST_AV 1
#define MACSTR "%02x:%02x:%02x:%02x:%02x:%02x"
#define MAC2STR(p) (p)[0], (p)[1], (p)[2], (p)[3], (p)[4], (p)[5]
#define os_snprintf snprintf
#define os_free free
#define forced_memzero nw_control_clear
#define printf_encode(...) abort()
#define hexstr2bin(...) (abort(), -1)
static void wpa_snprintf_hex(char *hex, size_t cap, const u8 *bytes, size_t n) {
    assert(cap > n * 2);
    for (size_t i = 0; i < n; ++i) snprintf(hex + i * 2, cap - i * 2, "%02x", bytes[i]);
}
enum { WPA_DISCONNECTED, WPA_AUTHENTICATING, WPA_ASSOCIATING, WPA_COMPLETED, WPA_INTERFACE_DISABLED,
       WPA_KEY_MGMT_WPS=16, WPA_KEY_MGMT_IEEE8021X_NO_WPA=32, WPA_KEY_MGMT_OWE=64,
       WPA_KEY_MGMT_DPP=128, WLAN_REASON_DEAUTH_LEAVING=3, WPAS_MODE_MESH=5, WPAS_MODE_AP=2, WPAS_MODE_IBSS=1,
       WPA_KEY_MGMT_WPA_NONE=256, WPA_DRIVER_FLAGS_SET_KEYS_AFTER_ASSOC_DONE=4,
       WPA_DRIVER_FLAGS2_SAE_OFFLOAD_STA=1, WPA_DRIVER_FLAGS2_OWE_OFFLOAD_STA=2, NORMAL_SCAN_REQ=1 };
struct wpa_ssid {
    int id, mode, disabled, scan_ssid, key_mgmt, owe_only, owe_transition_bss_select_count;
    struct wpa_ssid *next;
};
struct wpa_config { struct wpa_ssid *ssid; };
struct wpa_supplicant {
    unsigned wpa_proto, key_mgmt, pairwise_cipher, group_cipher, mgmt_group_cipher, rsnxe_len;
    unsigned stage, drv_flags, drv_flags2, sched_scanning, wpa_state, own_disconnect_req, valid_links;
    unsigned enabled_4addr_mode, assoc_freq, assisted_dfs, drv_authorized_port, ap_ies_from_associnfo;
    unsigned allowed_key_mgmts, wnmsleep_used, disable_mbo_oce, ieee80211ac, wps_scan_done;
    unsigned ssid_verified, bigtk_set, ext_auth_to_same_bss, disconnected, reassociate, last_owe_group, scan_req;
    u8 ap_mld_addr[6], bssid[6], pending_bssid[6];
    struct { unsigned prev_bssid_set, bss_max_idle_period; void *sae_token; } sme;
    struct { unsigned sec, usec; } session_start;
    struct wpa_ssid *current_ssid, *connect_without_scan;
    struct wpa_config *conf;
    void *next_scan_freqs, *pending_eapol_rx, *current_bss, *ml_connect_probe_ssid, *ml_connect_probe_bss;
};
#ifdef SHENG_PINNED_SME
struct wpa_sm_mlo {int unused;};
union wpa_event_data { struct {int reason_code, locally_generated;} deauth_info; };
#define wpa_dbg(...) ((void)0)
#define wpa_printf(...) ((void)0)
#define wnm_bss_keep_alive_deinit(s) ((void)0)
#define os_reltime_initialized(t) 0
#define os_reltime_age(a,b) ((void)0)
#define wpas_notify_session_length(s) ((void)0)
#define wpa_supplicant_set_state(s,state) ((s)->wpa_state = (state))
#define sae_clear_data(...) ((void)0)
#define sme_stop_sa_query(...) ((void)0)
#define wpas_notify_bssid_changed(s) ((void)0)
#define eapol_sm_notify_portEnabled(...) ((void)0)
#define eapol_sm_notify_portValid(...) ((void)0)
#define wpa_key_mgmt_wpa_psk(k) 0
#define eapol_sm_notify_eap_success(...) ((void)0)
#define eapol_sm_notify_config(...) ((void)0)
#define wnm_clear_coloc_intf_reporting(s) ((void)0)
#define wpa_drv_set_4addr_mode(s,v) 0
#define wpas_reset_mlo_info(s) ((void)0)
#define wpabuf_free(p) ((void)0)
#define wpas_connect_work_done(s) ((void)0)
#define wpa_clear_keys(s,a) ((void)(a))
#define wpa_sm_set_config(...) ((void)0)
#define wpas_notify_network_changed(s) ((void)0)
#define wpa_drv_deauthenticate(...) ((void)0)
#define wpa_supplicant_event(...) ((void)0)
#define wpa_drv_flush_pmkid(...) ((void)0)
#define wpa_supplicant_cancel_sched_scan(...) ((void)0)
#define eapol_sm_invalidate_cached_session(...) ((void)0)
#define wpas_notify_network_removed(s,removed) ((void)(removed))
#define wpa_config_remove_network(c,id) ((void)(id), (c)->ssid = NULL)
#define wpas_clear_temp_disabled(...) ((void)0)
#define wpas_notify_network_enabled_changed(...) ((void)0)
#define ssid_in_last_scan(...) 0
#define ssid_in_last_scan_res(...) 0
#define wpa_s_clear_sae_rejected(...) ((void)0)
#define wpa_s_setup_sae_pt(...) ((void)0)
#define wpa_supplicant_fast_associate(...) 0
#define wpas_scan_reset_sched_scan(...) ((void)0)
#define wpa_supplicant_req_scan(s,a,b) ((void)(b))
#define wpas_notify_network_selected(...) ((void)0)
#define wpa_sm_set_ap_wpa_ie(...) ((void)0)
#define wpa_sm_set_ap_rsn_ie(...) ((void)0)
#define wpa_sm_set_ap_rsnxe(...) ((void)0)
#define wpa_sm_set_ap_rsne_override(...) ((void)0)
#define wpa_sm_set_ap_rsne_override_2(...) ((void)0)
#define wpa_sm_set_ap_rsnxe_override(...) ((void)0)
#define wpa_sm_set_assoc_wpa_ie(...) ((void)0)
#define wpa_sm_set_assoc_rsnxe(...) ((void)0)
#define wpa_sm_set_param(...) ((void)0)
#define pmksa_cache_clear_current(...) ((void)0)
#define wpa_sm_set_mlo_params(...) ((void)0)
#include "upstream.inc"
#define wpa_supplicant_set_wpa_none_key(...) abort()
#define wpa_supplicant_cancel_auth_timeout(...) ((void)0)
#define wpa_drv_set_operstate(s,value) assert((s)->wpa_state == WPA_COMPLETED && (value))
#define wpa_drv_set_supp_port(s,value) assert(!sheng_port(NULL,(value)))
static void upstream_completed(struct wpa_supplicant *wpa_s) {
#include "completed.inc"
    assert(wpa_s->wpa_state==WPA_COMPLETED);
#include "authorize.inc"
}
#endif
static struct wpa_ssid profile;
static int fixed_command(struct wpa_supplicant *s, const char *text) {
    if (!s->stage++) {
        assert(!strcmp(text, "REMOVE_NETWORK all"));
#ifdef SHENG_PINNED_SME
        const unsigned before = s->wpa_proto;
        assert(!wpa_supplicant_remove_all_networks(s));
        assert(!s->current_ssid && !s->conf->ssid && s->wpa_proto == before);
#endif
    } else assert(!strcmp(text,"SET sae_pwe 2"));
    return 0;
}
static int command(struct wpa_supplicant *s, char *text, int network_id) {
    if (network_id) {
        assert(!strcmp(text, "ADD_NETWORK"));
        profile=(struct wpa_ssid){.id=1}; s->conf->ssid=&profile;
        return 1;
    }
    if (!strcmp(text,"SET_NETWORK 1 key_mgmt NONE")) profile.key_mgmt=WPA_KEY_MGMT_NONE;
    else if (!strcmp(text,"SET_NETWORK 1 scan_ssid 1")) profile.scan_ssid=1;
    else if (!strcmp(text,"SELECT_NETWORK 1")) {
        assert(profile.key_mgmt==WPA_KEY_MGMT_NONE && profile.scan_ssid);
#ifdef SHENG_PINNED_SME
        wpa_supplicant_select_network(s, &profile);
        assert(s->current_ssid==&profile && s->scan_req==NORMAL_SCAN_REQ);
        wpa_supplicant_set_non_wpa_policy(s, &profile);
#else
        s->key_mgmt=WPA_KEY_MGMT_NONE;
        s->pairwise_cipher=s->group_cipher=WPA_CIPHER_NONE;
#endif
    } else assert(!strcmp(text,"SET_NETWORK 1 ssid 6e0078") ||
                  !strcmp(text,"SET_NETWORK 1 bssid 02:03:04:05:06:07"));
    return 0;
}
#include "frontend.inc"

static u8 bytes[512];
static struct nw_control_view begin_join(const u8 *address) {
    ++generation;
    assert(!nw_wifi_connect(ssid,sizeof ssid,address,NULL,0));
    assert(join_waiting && !boundary_lock && status.state==NW_STA_AUTH);
    const struct ui_request pending=ui;
    struct nw_control_builder b;
    assert(!nw_cfg80211_event_begin(&b,bytes,sizeof bytes,pending.operation,0));
    int result;
#include "encode.inc"
    assert(!result && !nw_cfg80211_event_send(&b));
    memset(&ui,0,sizeof ui);
    struct nw_control_view view;
    assert(!nw_control_decode(b.bytes,b.length,&view));
    assert(sheng_open_active() && sheng_open.fixed==!!address);
    return view;
}
static u32 hint(const u8 *address) {
    struct nw_control_view v=begin_join(address);
    u32 mhz=0;
    (void)nw_control_get_u32(&v,NW_CONTROL_ATTR_FREQUENCY,&mhz);
    return mhz;
}
static struct nw_bss_info observation(const u8 *address, int signal, unsigned freq) {
    struct nw_bss_info b={.ssid_len=sizeof ssid, .caps=1, .signal_dbm=signal, .freq_mhz=freq};
    memcpy(b.ssid,ssid,sizeof ssid); memcpy(b.bssid,address,6);
    memcpy(b.ie,open_ies,sizeof open_ies); b.ie_len=sizeof open_ies;
    return b;
}
static void test_cache(void) {
    bss_count=2;
    bsses[0]=observation(other,-40,2412);
    bsses[1]=observation(ap,-47,5745);
    bss_heard[0]=bss_heard[1]=59999;
    assert(hint(NULL)==2412 && hint(ap)==5745);
    bss_heard[0]=60000-SHENG_WIFI_RESCAN_MS;
    assert(hint(NULL)==5745 && !hint(other));
    ++bss_heard[0]; assert(hint(NULL)==2412);
    bss_heard[0]=60001; assert(hint(NULL)==5745);
    bss_heard[0]=59999;
    bsses[0].caps|=16; assert(hint(NULL)==5745 && !hint(other));
    bsses[0].caps=1; memcpy(bsses[0].ie,rsn_ies,sizeof rsn_ies); bsses[0].ie_len=sizeof rsn_ies;
    assert(hint(NULL)==5745 && !hint(other));
    bsses[1].ssid_len=0; assert(hint(ap)==5745 && !hint(NULL));
    bsses[1].ie[2]='z'; assert(!hint(ap));
    bsses[1].ie_len=0; assert(hint(ap)==5745);
    bsses[1].ie_len=2; bsses[1].ie[1]=0; assert(hint(ap)==5745);
    bsses[0]=observation(ap,-60,2412);
    assert(hint(ap)==2412);  // named probe response outranks a stronger hidden beacon
    bsses[0].caps=17;
    bsses[1].ssid_len=sizeof ssid; memset(bsses[1].ssid,0,sizeof ssid);
    assert(hint(ap)==5745 && !hint(NULL));
    bsses[1].ssid[0]='z'; assert(!hint(ap));
    bsses[1].ssid_len=0; bsses[1].freq_mhz=5260; assert(!hint(ap));
    bsses[1].freq_mhz=5180; assert(!hint(ap));
    bsses[1]=observation(ap,-47,5745);
    channels_snap[1].flags=NW_CHAN_DISABLED; assert(!hint(ap));
    channels_snap[1].flags=NW_CHAN_NO_20MHZ; assert(!hint(ap));
    channels_snap[1].flags=0;
    bsses[1].freq_mhz=5955; assert(!hint(ap));
    bsses[1].freq_mhz=5745; bsses[1].caps=3; assert(!hint(ap));
    bsses[1].caps=1; bsses[1].ie_len=385; assert(!hint(ap));
    bss_count=0; assert(!hint(NULL));
    puts("PASS cache age including sleep, same-name APs, hidden peers, regulatory and security boundaries");
}
static int request_scan(const u8 *name, size_t len, unsigned freq, const unsigned *want, unsigned n) {
    struct nw_control_builder b; struct nw_control_view v;
    u8 data[200], names[66]={0};
    names[0]=len; if (len) memcpy(names+1,name,len);
    assert(!sheng_begin(NULL,&b,data,sizeof data,NW_CONTROL_SCAN));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_SCAN_SSIDS,names,len ? 66 : 33));
    if (freq) assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_SCAN_FREQUENCIES,freq));
    assert(!nw_control_decode(data,b.length,&v));
    int result=scan(&device,&v);
    if (result) { assert(!device.scan_req); return result; }
    assert(device.scan_req && device.scan_req->req.n_channels==n);
    for (unsigned i=0;i<n;++i) assert(device.scan_req->req.channels[i]->center_freq==want[i]);
    free(device.scan_req); device.scan_req=NULL;
    return 0;
}
static void test_scans(void) {
    const unsigned full[]={2412,2417,5180,5260,5745}, fast[]={5745,2412}, directed[]={5260};
    begin_join(ap);
    assert(!request_scan(NULL,0,0,full,5));
    assert(!request_scan(other,3,0,full,5));
    scan_error=-EBUSY; assert(request_scan(ssid,3,0,NULL,0)==-EBUSY); scan_error=0;
    assert(!request_scan(ssid,3,0,fast,2));
    assert(!request_scan(ssid,3,0,full,5));
    begin_join(ap);
    assert(request_scan(ssid,3,5200,NULL,0)==-EINVAL);
    assert(!request_scan(ssid,3,5260,directed,1));
    assert(!request_scan(ssid,3,0,full,5));
    begin_join(ap);
    high[3].flags=IEEE80211_CHAN_NO_IR;
    assert(!request_scan(ssid,3,0,fast+1,1));
    low[0].flags=IEEE80211_CHAN_NO_IR;
    begin_join(ap); assert(!request_scan(ssid,3,0,full,5));
    high[3].flags=low[0].flags=0;
    begin_join(ap); ++generation; assert(!request_scan(ssid,3,0,full,5));
    begin_join(ap); ++owner; assert(!request_scan(ssid,3,0,full,5));
    struct sheng_driver driver={.capability={4}};
    struct wpa_driver_scan_params params={.ssids={{ssid,sizeof ssid},{NULL,0}},.num_ssids=2};
    // The adapter spends its hint only once and gives an explicit list
    // precedence. Exercise the actual SSID encoding all the way to scan().
    bss_count=1; bsses[0]=observation(ap,-45,5745); bss_heard[0]=59999;
    driver.join_frequency=hint(ap);
    assert(driver.join_frequency==5745 && !sheng_scan(&driver,&params));
    assert(driver.scan_active && !driver.join_frequency && !sheng_open.first);
    assert(device.scan_req->req.n_channels==1 && device.scan_req->req.channels[0]==&high[3]);
    free(device.scan_req); device.scan_req=NULL;
    driver.join_frequency=hint(ap);
    int requested[]={2412,0}; params.freqs=requested;
    assert(!sheng_scan(&driver,&params) && !driver.join_frequency);
    assert(device.scan_req->req.n_channels==1 && device.scan_req->req.channels[0]==&low[0]);
    free(device.scan_req); device.scan_req=NULL;
    bss_count=0; driver.join_frequency=hint(ap); params.freqs=NULL;
    assert(!driver.join_frequency && !sheng_scan(&driver,&params));
    assert(device.scan_req->req.n_channels==2 && device.scan_req->req.channels[0]==&high[3]);
    free(device.scan_req); device.scan_req=NULL;
    puts("PASS unhinted first directed scan, preserved scopes, fallback, retry, changed generation and owner");
}
static int auth_peer(const u8 *name, const u8 *address) {
    struct nw_control_builder b; struct nw_control_view v; u8 data[160];
    assert(!sheng_begin(NULL,&b,data,sizeof data,NW_CONTROL_AUTHENTICATE));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_SSID,name,3));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,address,6));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_FREQUENCY,peer.channel->center_freq));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_AUTH_TYPE,0));
    assert(!nw_control_decode(data,b.length,&v));
    return authenticate(&device,&v);
}
static void test_security(void) {
    begin_join(ap);
    peer=(struct cfg80211_bss){.channel=&high[3],.ies=&live_ies,.capability=1};
    live_ies=(struct cfg80211_bss_ies){open_ies,sizeof open_ies};
    memcpy(peer.bssid,other,6); assert(auth_peer(ssid,other)==-ENOENT);
    memcpy(peer.bssid,ap,6); assert(auth_peer(other,ap)==-ENOENT);
    peer.capability=17; assert(auth_peer(ssid,ap)==-ENOENT); peer.capability=1;
    peer.channel=&six[0]; assert(auth_peer(ssid,ap)==-ENOENT); peer.channel=&high[3];
    live_ies=(struct cfg80211_bss_ies){wpa_ies,sizeof wpa_ies}; assert(auth_peer(ssid,ap)==-ENOENT);
    live_ies=(struct cfg80211_bss_ies){wapi_ies,sizeof wapi_ies}; assert(auth_peer(ssid,ap)==-ENOENT);
    live_ies=(struct cfg80211_bss_ies){rsn_ies,sizeof rsn_ies-1}; assert(auth_peer(ssid,ap)==-ENOENT);
    live_ies=(struct cfg80211_bss_ies){open_ies,sizeof open_ies}; assert(!auth_peer(ssid,ap));
    assert(!sheng_open.first);
    struct wpa_driver_associate_params p={.bssid=ap,.ssid=ssid,.ssid_len=sizeof ssid,.freq={5745},
        .key_mgmt_suite=WPA_KEY_MGMT_NONE,.pairwise_suite=WPA_CIPHER_NONE,.group_suite=WPA_CIPHER_NONE};
    p.wpa_ie=rsn_ies; p.wpa_ie_len=sizeof rsn_ies; assert(sheng_associate(NULL,&p)==-EINVAL);
    p.wpa_ie=NULL; p.wpa_ie_len=0;
    p.mgmt_frame_protection=2; assert(sheng_associate(NULL,&p)==-EINVAL); p.mgmt_frame_protection=0;
    p.group_suite=4; assert(sheng_associate(NULL,&p)==-EINVAL); p.group_suite=1;
    p.key_mgmt_suite=2; assert(sheng_associate(NULL,&p)==-EINVAL); p.key_mgmt_suite=WPA_KEY_MGMT_NONE;
    u8 tail[390]={0}; memcpy(tail+384,wpa_ies,sizeof wpa_ies);
    live_ies=(struct cfg80211_bss_ies){tail,sizeof tail};
    assert(sheng_associate(NULL,&p)==-ENOENT);
    live_ies=(struct cfg80211_bss_ies){open_ies,sizeof open_ies};
    ++generation; assert(sheng_associate(NULL,&p)==-EINVAL);
    p.pairwise_suite=p.group_suite=4; p.key_mgmt_suite=2; p.wpa_proto=WPA_PROTO_RSN;
    live_ies=(struct cfg80211_bss_ies){rsn_ies,sizeof rsn_ies}; peer.capability=17;
    assert(!sheng_associate(NULL,&p));
    peer.capability=1; live_ies=(struct cfg80211_bss_ies){open_ies,sizeof open_ies};
    assert(!references && !rcus && associations==1);
    puts("PASS live BSS and request checks, protected IEs past byte 384, WMM/HT/HE, retained protected association");
}
static void test_transition(unsigned proto, bool patched) {
    struct wpa_ssid old={.id=5,.key_mgmt=2};
    struct wpa_config conf={.ssid=&old};
    struct wpa_supplicant s={.wpa_proto=proto,.wpa_state=WPA_COMPLETED,.current_ssid=&old,
        .conf=&conf,.key_mgmt=2,.pairwise_cipher=4,.group_cipher=4};
    memcpy(s.bssid,other,6);
    struct nw_control_view view=begin_join(ap);
    assert(!(patched ? join : previous_join)(&s,&view));
    assert(s.key_mgmt==WPA_KEY_MGMT_NONE && s.pairwise_cipher==WPA_CIPHER_NONE && s.group_cipher==WPA_CIPHER_NONE);
    assert(s.wpa_proto==(patched ? 0 : proto));
    struct wpa_driver_associate_params p={.bssid=ap,.ssid=ssid,.ssid_len=3,.freq={5745},
        .wpa_ie=open_ies+5,.wpa_ie_len=sizeof open_ies-5,
        .wpa_proto=s.wpa_proto,.key_mgmt_suite=s.key_mgmt,
        .pairwise_suite=s.pairwise_cipher,.group_suite=s.group_cipher};
#ifdef SHENG_PINNED_SME
    struct wpa_supplicant *wpa_s=&s;
    struct wpa_driver_associate_params params=p;
#include "assoc_params.inc"
    p=params;
#endif
    original_association=!patched;
    int result=sheng_associate(NULL,&p);
    original_association=false;
    assert(status.state==NW_STA_AUTH && join_waiting);
    if (proto && !patched) { assert(result==-EINVAL); return; }
    assert(!result);
    unsigned before=completed;
    struct nw_control_builder b; u8 data[128];
    assert(!nw_cfg80211_event_begin(&b,data,sizeof data,NW_CONTROL_ASSOC_RESULT,0));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_STATUS_CODE,0));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_FREQUENCY,5745));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,ap,6));
    assert(!nw_cfg80211_event_send(&b) && status.state==NW_STA_KEYS && join_waiting);
    wireless.connected=false; assert(sheng_port(NULL,1)==NW_CONTROL_NOT_READY);
    wireless.connected=true; change_error=-EINVAL; assert(sheng_port(NULL,1)==-EINVAL);
    assert(completed==before && join_waiting);
    change_error=0;
#ifdef SHENG_PINNED_SME
    upstream_completed(&s);
#else
    assert(!sheng_port(NULL,1));
#endif
    assert(!sheng_port(NULL,1));
    assert(!join_waiting && status.state==NW_STA_UP && completed==before+1 && completion==NW_RES_OK);
    assert(ether_addr_equal(status.bssid,ap) && status.freq_mhz==5745);
}
int main(void) {
    test_cache(); test_scans(); test_security();
    for (unsigned proto=0;proto<4;++proto) {
        test_transition(proto,false);
        test_transition(proto,true);
    }
    assert(!boundary_lock && !references && !rcus);
#ifdef SHENG_PINNED_SME
    puts("PASS pinned 2.12 REMOVE_NETWORK, deauthenticate, disassociate, SELECT_NETWORK and non-WPA policy on one interface");
#endif
    puts("PASS previous WPA/RSN to NONE reproduces EINVAL, patched path reaches UP exactly once after port authorization");
    return 0;
}
