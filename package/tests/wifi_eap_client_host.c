// SPDX-License-Identifier: BSD-2-Clause-Patent
// Synthetic control messages and callbacks. No client main, socket, file
// backend, authentication algorithm or credential input is linked.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "nw_supplicant_frontend.h"
typedef uint8_t u8;
typedef uint64_t u64;
enum { ETH_ALEN=6, WPA_KEY_MGMT_IEEE8021X=1, WPA_KEY_MGMT_IEEE8021X_SHA256=5,
       WPA_PROTO_RSN=2, WPA_CIPHER_CCMP=4, WPA_CIPHER_AES_128_CMAC=6,
       WPA_ASSOCIATED=3, WPA_GROUP_HANDSHAKE=5, FRAME_NOT_ENCRYPTED=1,
       EVENT_EAPOL_RX=10, WPA_KEY_INFO_TYPE_MASK=7, WPA_KEY_INFO_KEY_TYPE=8, WPA_KEY_INFO_ACK=128 };
#define MACSTR "%02x:%02x:%02x:%02x:%02x:%02x"
#define MAC2STR(p) (p)[0],(p)[1],(p)[2],(p)[3],(p)[4],(p)[5]
#define os_memcpy memcpy
#define os_memcmp memcmp
#define os_memset memset
#define os_snprintf snprintf
#define forced_memzero nw_control_clear
#define hexstr2bin(...) (abort(),-1)
#define printf_encode(...) abort()
#define is_zero_ether_addr(p) (!memcmp((p),zero,6))
#define is_multicast_ether_addr(p) ((p)[0]&1)
static const u8 name[]={'a',0,'b'}, ap[]={2,3,4,5,6,7}, other[]={2,3,4,5,6,8}, zero[512];
static const u64 session=200, owner=4, generation=9;
struct wpa_sm { int installed, cached, ptk; };
struct wpa_ssid { int bssid_set; const u8 *bssid,*ssid; size_t ssid_len; };
struct wpa_supplicant {
    struct wpa_sm *wpa;
    void *eapol;
    struct wpa_ssid *current_ssid;
    const u8 *bssid;
    unsigned assoc_freq;
    int disconnected,wpa_proto,key_mgmt,pairwise_cipher,group_cipher,mgmt_group_cipher,wpa_state;
};
struct sheng_driver {
    struct wpa_supplicant *context;
    void *client;
    const u8 *bssid;
    u64 generation;
    struct { struct sheng_eap_target target; int associated,installed; u8 first[512]; size_t length; } eap;
};
union wpa_event_data { struct {const u8 *src,*data; size_t data_len; int encrypted,link_id;} eapol_rx; };
static unsigned timeout, failure, delivered, port;
static void wpa_supplicant_req_auth_timeout(struct wpa_supplicant *s,unsigned sec,unsigned us) {
    assert(s && !us); timeout=sec;
}
static void wpa_sm_set_pmk(struct wpa_sm *sm,const u8 *p,size_t n,const u8 *id,const u8 *peer) {
    assert(!sm->installed && p && n==32 && !id && !memcmp(peer,ap,6));
    sm->installed=sm->cached=1;
}
static int wpa_sm_pmksa_cache_get(struct wpa_sm *sm,const u8 *peer,const u8 *id,
                                  struct wpa_ssid *s,int akm) {
    assert(s && !id && akm==5 && !memcmp(peer,ap,6)); return sm->cached;
}
static void wpa_sm_aborted_cached(struct wpa_sm *sm) { assert(sm); }
static void wpa_sm_drop_sa(struct wpa_sm *sm) { sm->installed=sm->ptk=0; }
static void wpa_sm_pmksa_cache_flush_addr(struct wpa_sm *sm,void *ctx,const u8 *peer) {
    assert(!ctx && !memcmp(peer,ap,6)); sm->cached=0;
}
static int wpa_sm_has_ptk_installed(struct wpa_sm *sm) { return sm->ptk; }
static void wpa_supplicant_event(struct wpa_supplicant *s,int code,const union wpa_event_data *e) {
    assert(s->wpa->installed && code==EVENT_EAPOL_RX && e->eapol_rx.link_id==-1);
    assert(!memcmp(e->eapol_rx.src,ap,6) && sheng_eap_key(e->eapol_rx.data,e->eapol_rx.data_len));
    ++delivered;
}
static u64 nw_control_client_session(void *client) { (void)client; return owner; }
static void nw_sheng_report_auth_failure(struct sheng_driver *d) { assert(d); ++failure; }
static void nw_sheng_report_request_failure(struct sheng_driver *d,unsigned op,int error) {
    assert(d && op==NW_CONTROL_JOIN_REQUEST && error==NW_CONTROL_INVALID); ++failure;
}
static int sheng_begin(struct sheng_driver *d,struct nw_control_builder *b,u8 *data,size_t n,unsigned op) {
    return nw_control_begin(b,data,n,NW_CONTROL_REQUEST,op,1,owner,d->generation,0);
}
static int sheng_rpc(struct sheng_driver *d,struct nw_control_builder *b,struct nw_control_view *reply) {
    uint32_t flag;
    assert(!nw_control_decode(b->bytes,b->length,reply) && reply->header.operation==NW_CONTROL_SET_PORT);
    assert(!nw_control_get_u32(reply,NW_CONTROL_ATTR_AUTHORIZED,&flag) && flag==1);
    assert(sheng_eap_token(&d->eap.target,reply)); ++port; return 0;
}
#define sheng_invalid(b) (abort(),-1)
#define sheng_u32(...) (abort(),-1)
static int commands, selected, mode, pmf, ccmp, proto;
static void wpa_snprintf_hex(char *out,size_t n,const u8 *p,size_t len) {
    for (size_t i=0;i<len;++i) snprintf(out+2*i,n-2*i,"%02x",p[i]);
}
static int fixed_command(struct wpa_supplicant *s,const char *cmd) {
    assert(s && !strcmp(cmd,"REMOVE_NETWORK all"));
    mode=pmf=ccmp=proto=selected=0;
    ++commands; return 0;
}
static int command(struct wpa_supplicant *s,char *cmd,int id) {
    assert(s && !strstr(cmd,"psk") && !strstr(cmd,"password")); ++commands;
    if (id) { assert(!strcmp(cmd,"ADD_NETWORK")); return 1; }
    if (!strcmp(cmd,"SET_NETWORK 1 key_mgmt WPA-EAP")) mode=1;
    else if (!strcmp(cmd,"SET_NETWORK 1 key_mgmt WPA-EAP-SHA256")) mode=5;
    else if (!strcmp(cmd,"SET_NETWORK 1 key_mgmt NONE")) mode=-1;
    else if (!strcmp(cmd,"SET_NETWORK 1 pairwise CCMP") || !strcmp(cmd,"SET_NETWORK 1 group CCMP")) ++ccmp;
    else if (!strcmp(cmd,"SET_NETWORK 1 proto RSN")) ++proto;
    else if (!strcmp(cmd,"SET_NETWORK 1 ieee80211w 2")) pmf=2;
    else if (!strcmp(cmd,"SET_NETWORK 1 ieee80211w 0")) pmf=0;
    else if (!strcmp(cmd,"SELECT_NETWORK 1")) selected=1;
    else assert(!strcmp(cmd,"SET_NETWORK 1 ssid 610062") || !strcmp(cmd,"SET_NETWORK 1 scan_ssid 1") ||
                !strcmp(cmd,"SET_NETWORK 1 bssid 02:03:04:05:06:07"));
    return 0;
}
#include "ShengWifiEapFrontend.h"
#include "ShengWifiEapClient.h"
#include "client.inc"
#include "profile.inc"

static u8 wire[256];
static struct nw_control_view request(unsigned upper,int mfp,int password,u64 token) {
    struct nw_control_builder b;
    struct nw_control_view v;
    assert(!nw_control_begin(&b,wire,sizeof wire,NW_CONTROL_EVENT,NW_CONTROL_JOIN_REQUEST,0,owner,generation,0));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_SSID,name,sizeof name));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,ap,6));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_FREQUENCY,5180));
    if (upper) assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_EXTERNAL_EAP,upper));
    if (mfp>=0) assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_MFP,(unsigned)mfp));
    if (token) assert(!nw_control_put_u64(&b,NW_CONTROL_ATTR_EAP_SESSION,token));
    if (password>=0) assert(!nw_control_put(&b,NW_CONTROL_ATTR_PASSWORD,zero,(size_t)password));
    assert(!nw_control_decode(wire,b.length,&v));
    return v;
}
static void inject(struct sheng_driver *d,u64 token,u64 gen,const u8 *peer,size_t n) {
    struct nw_control_builder b;
    struct nw_control_view v;
    assert(!nw_control_begin(&b,wire,sizeof wire,NW_CONTROL_EVENT,NW_CONTROL_SET_PMK,0,owner,gen,0));
    assert(!nw_control_put_u64(&b,NW_CONTROL_ATTR_EAP_SESSION,token));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,peer,6));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_KEY,zero,n));
    assert(!nw_control_decode(wire,b.length,&v));
    sheng_eap_pmk(d,&v); nw_control_clear(wire,sizeof wire);
}
int main(void) {
    struct wpa_sm state={0};
    struct wpa_ssid network={1,ap,name,sizeof name};
    struct wpa_supplicant s={&state,NULL,&network,ap,5180,0,2,5,4,4,6,WPA_ASSOCIATED};
    struct sheng_driver d={.context=&s,.bssid=ap,.generation=generation};
    struct nw_control_view v=request(4,0,-1,session);
    assert(!join(&s,&v) && mode==1 && ccmp==2 && proto==1 && !pmf && selected);
    int before=commands;
    v=request(4,0,0,session); assert(join(&s,&v)<0);
    v=request(4,0,8,session); assert(join(&s,&v)<0);
    v=request(0x800,0,-1,session); assert(join(&s,&v)<0);
    v=request(0x804,1,-1,session); assert(join(&s,&v)<0);
    v=request(0x800,1,-1,0); assert(join(&s,&v)<0);
    v=request(0,-1,-1,0); assert(join(&s,&v)<0);
    assert(before==commands);
    v=request(0x800,1,-1,session);
    assert(!join(&s,&v) && mode==5 && ccmp==2 && proto==1 && pmf==2 && selected && s.wpa_proto==2);
    assert(!sheng_eap_select(&d,&v));
    inject(&d,session,generation,ap,32);
    assert(!state.installed && !d.eap.installed);
    s.bssid=other; assert(nw_sheng_eap_associated(&s,&d.eap.target)); s.bssid=ap;
    s.key_mgmt=1; assert(nw_sheng_eap_associated(&s,&d.eap.target)); s.key_mgmt=5;
    s.group_cipher=2; assert(nw_sheng_eap_associated(&s,&d.eap.target)); s.group_cipher=4;
    assert(!nw_sheng_eap_associated(&s,&d.eap.target) && timeout==120);
    d.eap.associated=1;
    assert(sheng_port(&d,1)<0 && !port);
    puts("PASS explicit RSN profiles, no password fallback and exact associated peer");
    u8 first[99]={2,3,0,95,2,0,0x8b};
    union wpa_event_data e={.eapol_rx={ap,first,sizeof first,FRAME_NOT_ENCRYPTED,-1}};
    v.header.operation=NW_CONTROL_RX_EAPOL;
    e.eapol_rx.src=other; assert(!sheng_eap_deliver(&d,&v,&e) && !d.eap.length); e.eapol_rx.src=ap;
    ++v.header.generation; assert(!sheng_eap_deliver(&d,&v,&e) && !d.eap.length); --v.header.generation;
    first[5]=1; assert(!sheng_eap_deliver(&d,&v,&e) && !d.eap.length); first[5]=0;
    assert(!sheng_eap_deliver(&d,&v,&e) && d.eap.length==sizeof first);
    first[40]=1; assert(!sheng_eap_deliver(&d,&v,&e) && !d.eap.first[40]);
    inject(&d,session+1,generation,ap,32);
    inject(&d,session,generation+1,ap,32);
    inject(&d,session,generation,other,32);
    assert(!state.installed && !delivered && !failure);
    inject(&d,session,generation,ap,32);
    assert(d.eap.installed && delivered==1 && timeout==15 && !memcmp(d.eap.first,zero,sizeof zero));
    assert(sheng_eap_deliver(&d,&v,&e));
    inject(&d,session,generation,ap,32);
    assert(delivered==1 && !failure);
    assert(sheng_port(&d,1)<0 && !port);
    s.wpa_state=WPA_GROUP_HANDSHAKE; assert(sheng_port(&d,1)<0 && !port);
    state.ptk=1; assert(!sheng_port(&d,1) && port==1);
    sheng_eap_reset(&d);
    assert(!d.eap.target.session && !state.installed && !state.ptk && !state.cached);
    puts("PASS one bounded early frame, current generation, PMK once, group handshake and port token");
    v=request(0x800,1,-1,session+1); assert(!sheng_eap_select(&d,&v));
    d.eap.associated=1; s.wpa_state=WPA_ASSOCIATED;
    v.header.operation=NW_CONTROL_RX_EAPOL;
    assert(!sheng_eap_deliver(&d,&v,&e) && d.eap.length);
    sheng_eap_reset(&d);
    assert(!d.eap.length && !memcmp(d.eap.first,zero,sizeof zero));
    v=request(0x800,1,-1,session+2); assert(!sheng_eap_select(&d,&v));
    d.eap.associated=1;
    inject(&d,session+2,generation,ap,31);
    assert(failure==1 && !state.installed && !d.eap.target.session);
    v=request(0,-1,0,0);
    assert(!join(&s,&v) && mode==-1 && !ccmp && !proto && !pmf && selected && !s.wpa_proto);
    puts("PASS abort and teardown erase pending state, malformed key rejected, explicit OPEN preserved");
    return 0;
}
