// SPDX-License-Identifier: BSD-2-Clause-Patent
// Synthetic worker, BSS and control peer. No sockets, device I/O or secrets.
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include "WifiJoinScan.h"
#define SHENG_WIFI_ETHERNET 1
#include "WifiEnterprise.h"
#include "ShengWifiEapProtocol.h"
#include "nw_cfg80211_control.h"

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;
enum { ETH_ALEN=6, ETH_HLEN=14, ETH_P_PAE=0x888e, WLAN_CIPHER_SUITE_CCMP=0x000fac04,
       WLAN_CIPHER_SUITE_AES_CMAC=0x000fac06, IEEE80211_CHAN_DISABLED=1, IEEE80211_CHAN_NO_20MHZ=8,
       NW_ROC_END_PREEMPT_ROAM=1, WLAN_REASON_UNSPECIFIED=1, NL80211_STA_FLAG_AUTHORIZED=1 };
static const u8 name[]={'n',0,'x'}, ap[]={2,3,4,5,6,7}, local[]={2,3,4,5,6,8}, other[]={2,3,4,5,6,9};
static const u8 sample[]={0,3,'n',0,'x',48,20,1,0,0,15,172,4,1,0,0,15,172,4,1,0,0,15,172,1,0,0};
static const u8 zero[32];
static u8 ies[sizeof sample];
static struct nw_wifi_status status;
static struct nw_bss_info bsses[1];
static struct nw_wifi_channel channels_snap[]={{.band=NW_BAND_5GHZ,.freq_mhz=5180}};
static unsigned channel_snap_count=1, bss_count=1, states[24], completed, lost;
static u64 bss_heard[]={100}, now=200, join_deadline;
static u64 sta_interactive_until_ms, sta_high_throughput_until_ms, sta_bulk_throughput_until_ms;
static struct { bool enabled, pending; } radio={true,false};
static bool boundary_lock, stopping, teardown_active, scan_waiting, scan_ack_pending, active_scan_unscoped, join_waiting;
static u64 lx_now_ms(void) { return now; }
static u64 lx_boottime_ns(void) { return now*1000000ULL; }
static void lx_shared_spin_lock(bool *p) { assert(!*p); *p=true; }
static void lx_shared_spin_unlock(bool *p) { assert(*p); *p=false; }
static void sync_p2p_coex_locked(void) { assert(boundary_lock); }
static void request_p2p_preempt_locked(int op) { assert(op==NW_ROC_END_PREEMPT_ROAM); }
static int ether_addr_equal(const u8 *x,const u8 *y) { return !memcmp(x,y,6); }
static int is_broadcast_ether_addr(const u8 *x) { static const u8 b[]={255,255,255,255,255,255}; return !memcmp(x,b,6); }
static void done(int r) { assert(!boundary_lock && !r && completed<24); states[completed++]=status.state; }
static void down(int reason) { (void)reason; assert(!boundary_lock); ++lost; }
static unsigned received, flushed;
static void receive(const u8 *p,size_t n) {
    assert(n>=18 && ether_addr_equal(p,local) && ether_addr_equal(p+6,ap));
    assert(sheng_eap_native(p+14,n-14,0)); ++received;
}
static void flush(void) { ++flushed; }
static struct nw_wifi_events nw_events={.connect_done=done,.link_lost=down,.rx=receive,.rx_flush=flush};
static struct tx_slot *tx_ring;
static unsigned tx_count,tx_bytes,tx_head,tx_tail,epoch,tx_batches,tx_batch_packets,tx_dequeued;
static unsigned tx_max_packets=4,tx_max_bytes=2048,tx_peak_packets,tx_peak_bytes,sta_tx_frames;
static unsigned tx_refused_full,tx_refused_down,tx_enqueued;
#define NW_TX_RING_SLOTS 4
#define NW_TX_RING_MASK 3
#define min_t(type,a,b) ((type)(a)<(type)(b)?(type)(a):(type)(b))
#define kmalloc(n,flags) malloc(n)
#define kfree free
#define lx_free free
#define memzero_explicit nw_control_clear
#define WRITE_ONCE(x,v) ((x)=(v))
#include "station.inc"
#include "event.inc"
void nw_wifi_status_get(struct nw_wifi_status *s) { *s=status; }
static struct tx_slot slots[NW_TX_RING_SLOTS];

static u64 owner=5,generation=10;
static bool radio_enabled=true, rcu, rtnl, locked;
struct wiphy { int reserved; };
struct cfg80211_registered_device { struct wiphy wiphy; struct ops {bool tx_control_port,change_station;} *ops; };
static struct ops ops={true,true};
static struct cfg80211_registered_device device={.ops=&ops};
struct wireless { bool connected; struct wiphy *wiphy; struct { struct { u8 connected_addr[6]; } client; } u; };
static struct wireless wireless={.wiphy=&device.wiphy};
struct net_device { struct wireless *ieee80211_ptr; const u8 *dev_addr; };
static struct net_device net={&wireless,local}, *primary=&net;
struct ieee80211_channel { unsigned flags,center_freq; };
struct cfg80211_bss_ies { const u8 *data; size_t len; };
struct cfg80211_bss { struct ieee80211_channel *channel; u16 capability; const u8 *bssid; struct cfg80211_bss_ies *ies; };
struct ethhdr { u8 h_dest[6],h_source[6],type[2]; };
struct station_parameters { int listen_interval,support_p2p_ps,sta_flags_mask,sta_flags_set; };
static const struct nw_cfg80211_observer observer={.event=event};
#define wiphy_to_rdev(w) (&device)
#define rcu_read_lock() (assert(!rcu),rcu=true)
#define rcu_read_unlock() (assert(rcu),rcu=false)
#define rcu_dereference(p) (assert(rcu),(p))
#define cpu_to_be16(n) (n)
#define BIT(n) (1u<<(n))
#define common_error(e) (e)
#define rtnl_lock() (assert(!boundary_lock && !rtnl),rtnl=true)
#define rtnl_unlock() (assert(rtnl && !locked),rtnl=false)
#define wiphy_lock(w) (assert(rtnl && !locked),locked=true)
#define wiphy_unlock(w) (assert(rtnl && locked),locked=false)
static unsigned transmitted, changes, messages;
static int station_error, publish_error;
static int rdev_tx_control_port(struct cfg80211_registered_device *r,struct net_device *d,const u8 *p,
        size_t n,const u8 *dest,u16 proto,int clear,int link,u64 *cookie) {
    assert(r==&device && d==primary && locked && rtnl && cookie && link==-1);
    assert(proto==ETH_P_PAE && ether_addr_equal(dest,ap) && sheng_eap_native(p,n,1));
    assert(clear==(status.state==NW_STA_KEYS)); ++transmitted; return 0;
}
static int rdev_change_station(struct cfg80211_registered_device *r,struct net_device *d,
        const u8 *p,struct station_parameters *s) {
    assert(r==&device && d==primary && ether_addr_equal(p,ap));
    assert(s->sta_flags_mask==BIT(NL80211_STA_FLAG_AUTHORIZED)); ++changes; return station_error;
}
static int nw_wifi_control_publish(u64 session,const u8 *data,size_t n) {
    struct nw_control_view v;
    assert(session==owner && !nw_control_decode(data,n,&v));
    if (v.header.operation==NW_CONTROL_SET_PMK) {
        size_t len;
        assert(sheng_eap_token(&sheng_eap.target,&v));
        assert(nw_control_get(&v,NW_CONTROL_ATTR_KEY,&len) && len==32);
        ++messages;
        return publish_error;
    }
    return 0;
}
static void sheng_open_event(const struct nw_control_view *v) {
    if (v->header.operation==NW_CONTROL_JOIN_REQUEST && nw_control_get(v,NW_CONTROL_ATTR_EXTERNAL_EAP,NULL))
        assert(!nw_control_get(v,NW_CONTROL_ATTR_PASSWORD,NULL));
}
#include "ShengWifiEapCfg.inc"
#include "control.inc"

static int authorize(u64 session,const u8 *peer) {
    u8 wire[96]; struct nw_control_builder b; struct nw_control_view v;
    assert(!nw_control_begin(&b,wire,sizeof wire,NW_CONTROL_REQUEST,NW_CONTROL_SET_PORT,1,owner,generation,0));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_AUTHORIZED,1));
    if (session) assert(!nw_control_put_u64(&b,NW_CONTROL_ATTR_EAP_SESSION,session));
    if (peer) assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,peer,6));
    assert(!nw_control_decode(wire,b.length,&v));
    struct cfg80211_registered_device *rdev=&device;
    const struct nw_control_view *request=&v;
    u32 value;
    switch (v.header.operation) {
#include "port.inc"
    default: abort();
    }
}
static int install(u32 index,u32 flags,u32 cipher,const u8 *peer,int success) {
    u8 wire[160]; struct nw_control_builder b; struct nw_control_view v;
    assert(!nw_control_begin(&b,wire,sizeof wire,NW_CONTROL_REQUEST,NW_CONTROL_SET_KEY,2,owner,generation,0));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_KEY_INDEX,index));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_KEY_FLAGS,flags));
    if (peer) assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,peer,6));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_KEY,zero,16));
    assert(!nw_control_decode(wire,b.length,&v));
    if (!sheng_eap_key_request(&v,flags,index,cipher)) return 0;
    if (success) sheng_eap_record_key(&v);
    return 1;
}
static void prepare(unsigned upper,int pmf) {
    status.state=NW_STA_IDLE;
    memcpy(status.mac,local,6);
    memcpy(ies,sample,sizeof ies);
    ies[24]=upper==4 ? 1 : 5;
    ies[25]=pmf ? 0xc0 : 0;
    bsses[0]=(struct nw_bss_info){.freq_mhz=5180,.caps=0x11,.ssid_len=sizeof name,.ie_len=sizeof ies};
    memcpy(bsses[0].bssid,ap,6); memcpy(bsses[0].ssid,name,sizeof name); memcpy(bsses[0].ie,ies,sizeof ies);
    bss_heard[0]=now-1;
    memset(&ui,0,sizeof ui);
    wireless.connected=false;
    memcpy(wireless.u.client.connected_addr,ap,6);
    ++generation;
}
static void begin_join(u64 session,unsigned upper) {
    assert(!nw_wifi_connect_enterprise(name,sizeof name,ap,session,upper));
    assert(sheng_eap_guard);
    assert(nw_wifi_external_eap_active() && nw_wifi_external_eap_session()==session);
    assert(status.state==NW_STA_AUTH && join_waiting && join_deadline==now+30000);
    assert(nw_wifi_set_pmk(zero,32,ap,session)<0);
    struct ui_request pending=ui;
    struct nw_control_builder b;
    struct nw_control_view v;
    u8 wire[256];
    int result;
    assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_JOIN_REQUEST,0));
#include "encode.inc"
    assert(!result && !nw_cfg80211_event_send(&b));
    memset(&ui,0,sizeof ui);
    assert(!nw_control_decode(wire,b.length,&v) && !nw_control_get(&v,NW_CONTROL_ATTR_PASSWORD,NULL));
}
static void associate(u64 session,unsigned upper,int pmf) {
    prepare(upper,pmf);
    begin_join(session,upper);
    struct nw_control_builder b;
    struct nw_control_view v;
    u8 wire[256];
    struct ieee80211_channel channel={0,5180};
    struct cfg80211_bss_ies full={ies,sizeof ies};
    struct cfg80211_bss peer={&channel,0x11,ap,&full};
    assert(sheng_eap_bss(&peer,name,sizeof name));
    peer.bssid=other;
    assert(!sheng_eap_bss(&peer,name,sizeof name));
    peer.bssid=ap;
    ies[4]^=1; assert(!sheng_eap_bss(&peer,name,sizeof name)); ies[4]^=1;
    channel.flags=IEEE80211_CHAN_DISABLED; assert(!sheng_eap_bss(&peer,name,sizeof name)); channel.flags=0;
    assert(!nw_control_begin(&b,wire,sizeof wire,NW_CONTROL_REQUEST,NW_CONTROL_ASSOCIATE,3,owner,generation,0));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_IE,ies+5,sizeof ies-5));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_WPA_VERSIONS,2));
    assert(!nw_control_decode(wire,b.length,&v));
    u32 akm=upper==4 ? 0x000fac01 : 0x000fac05;
    assert(sheng_eap_associate(&v,0x000fac04,0x000fac04,akm,2,pmf));
    assert(!sheng_eap_associate(&v,0,0,0,0,0));
    assert(!sheng_eap_associate(&v,0x000fac04,0x000fac04,akm,2,!pmf));
    assert(!sheng_eap_associate(&v,0x000fac04,0x000fac04,0x000fac02,2,pmf));
    assert(!sheng_eap_associate(&v,0x000fac02,0x000fac04,akm,2,pmf));
    sheng_eap_cfg.associating=true;
    unsigned saved=completed;
    for (int good=0; good<=1; ++good) {
        assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_ASSOC_RESULT,0));
        assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,good ? ap : other,6));
        assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_FREQUENCY,5180));
        assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_STATUS_CODE,0));
        assert(!nw_control_put(&b,NW_CONTROL_ATTR_REQUEST_IE,ies,sizeof ies));
        assert(nw_cfg80211_event_send(&b)==(good ? 0 : NW_CONTROL_STALE));
    }
    assert(nw_cfg80211_event_send(&b)==NW_CONTROL_STALE);
    assert(completed==saved+1 && states[saved]==NW_STA_KEYS && join_waiting && join_deadline==now+120000);
    wireless.connected=true;
    assert(authorize(session,ap)==NW_CONTROL_NOT_READY);
}
static unsigned releases, reads;
static int read_frame(void *ctx,size_t offset,void *dst,size_t n) {
    assert(!boundary_lock && offset+n<=40); ++reads; memcpy(dst,(u8 *)ctx+offset,n); return 0;
}
static void release_frame(void *ctx) { assert(ctx && !boundary_lock); ++releases; }
static int send_frame(u8 *data,size_t n) {
    int wake;
    return nw_wifi_tx_packet_ex(data,n,read_frame,release_frame,0,&wake);
}
static void frames(void) {
    u8 packet[40]={1,0x80,0xc2,0,0,3,2,3,4,5,6,8,0x88,0x8e,2,1};
    assert(!send_frame(packet,18));
    sheng_eap_transmit();
    assert(transmitted==1 && releases==1 && !tx_count && !tx_bytes);
    packet[15]=3; assert(send_frame(packet,18)<0);
    packet[15]=1; packet[5]=4; assert(send_frame(packet,18)<0);
    packet[5]=3; packet[11]=9; assert(send_frame(packet,18)<0);
    packet[11]=8; packet[12]=8; assert(send_frame(packet,18)<0);
    packet[12]=0x88; packet[15]=0; packet[17]=5; packet[18]=1; packet[21]=5; packet[22]=1;
    assert(send_frame(packet,23)<0);
    packet[18]=2; packet[22]=0; assert(send_frame(packet,23)<0);
    packet[15]=1; packet[17]=0;
    packet[12]=0x88; assert(!send_frame(packet,18));
    packet[15]=3; sheng_eap_transmit();
    assert(transmitted==1 && releases==2);
    packet[15]=1; assert(!send_frame(packet,18)); ++epoch; sheng_eap_transmit();
    assert(transmitted==1 && releases==3);
    struct ethhdr eth;
    memcpy(eth.h_source,ap,6); memcpy(eth.h_dest,local,6);
    eth.type[0]=0x88; eth.type[1]=0x8e;
    u8 input[14+99]={0}; u8 *p=input+14;
    const u8 request[]={2,0,0,5,1,0,0,5,1};
    memcpy(p,request,sizeof request);
    assert(sheng_eap_receive(&eth,p,sizeof request,true)==1 && received==1 && flushed==1);
    assert(sheng_eap_receive(&eth,p,46,true)==1 && received==2 && flushed==2);
    p[45]=1; assert(sheng_eap_receive(&eth,p,46,true)<0); p[45]=0;
    memcpy(eth.h_source,other,6); assert(sheng_eap_receive(&eth,p,sizeof request,true)<0);
    memcpy(eth.h_source,ap,6); p[7]=6; assert(sheng_eap_receive(&eth,p,sizeof request,true)<0);
    p[7]=5; p[4]=2; assert(sheng_eap_receive(&eth,p,sizeof request,true)<0);
    p[1]=3; p[3]=95;
    assert(sheng_eap_receive(&eth,p,99,true)==0 && received==2);
    assert(sheng_eap_receive(&eth,p,98,true)<0);
}
static void handshake(u64 session,unsigned upper,int pmf) {
    associate(session,upper,pmf);
    if (session==1) frames();
    u8 opaque[33]={1};
    assert(nw_wifi_set_pmk(opaque,31,ap,session)<0 && nw_wifi_set_pmk(opaque,33,ap,session)<0);
    assert(nw_wifi_set_pmk(opaque,32,other,session)<0 && nw_wifi_set_pmk(opaque,32,ap,session+1)<0);
    assert(!install(0,NW_CONTROL_KEY_PAIRWISE,WLAN_CIPHER_SUITE_CCMP,ap,1));
    assert(!nw_wifi_set_pmk(opaque,32,ap,session) && join_deadline==now+15000);
    assert(nw_wifi_set_pmk(opaque,32,ap,session)<0);
    unsigned old=messages;
    sheng_eap_publish_pmk(); sheng_eap_publish_pmk();
    assert(messages==old+1 && !memcmp(sheng_eap.pmk,zero,32) && !sheng_eap.pending);
    assert(nw_wifi_set_pmk(opaque,32,ap,session)<0);
    assert(!install(0,NW_CONTROL_KEY_PAIRWISE,WLAN_CIPHER_SUITE_CCMP,other,1));
    assert(!install(0,NW_CONTROL_KEY_PAIRWISE,0x000fac02,ap,1));
    assert(install(0,NW_CONTROL_KEY_PAIRWISE,WLAN_CIPHER_SUITE_CCMP,ap,0));
    assert(install(1,0,WLAN_CIPHER_SUITE_CCMP,NULL,1));
    assert(authorize(session,ap)==NW_CONTROL_NOT_READY);
    assert(install(0,NW_CONTROL_KEY_PAIRWISE,WLAN_CIPHER_SUITE_CCMP,ap,1));
    if (pmf) {
        assert(authorize(session,ap)==NW_CONTROL_NOT_READY);
        assert(install(4,0,WLAN_CIPHER_SUITE_AES_CMAC,NULL,1));
    }
    assert(install(1,NW_CONTROL_KEY_DELETE,0,NULL,1));
    assert(authorize(session,ap)==NW_CONTROL_NOT_READY);
    assert(install(2,0,WLAN_CIPHER_SUITE_CCMP,NULL,1));
    assert(authorize(session+1,ap)==NW_CONTROL_NOT_READY && authorize(session,other)==NW_CONTROL_NOT_READY);
    ++owner; assert(authorize(session,ap)==NW_CONTROL_NOT_READY); --owner;
    ++generation; assert(authorize(session,ap)==NW_CONTROL_NOT_READY); --generation;
    station_error=-EIO;
    unsigned saved=completed;
    assert(authorize(session,ap)==-EIO && completed==saved && status.state==NW_STA_KEYS);
    station_error=0;
    assert(!authorize(session,ap) && completed==saved+1 && states[saved]==NW_STA_UP && !join_waiting);
    assert(!authorize(session,ap) && completed==saved+1 && status.state==NW_STA_UP);
    assert(nw_wifi_set_pmk(opaque,32,ap,session)<0);
    assert(install(3,0,WLAN_CIPHER_SUITE_CCMP,NULL,1));
    assert(install(2,NW_CONTROL_KEY_DELETE,0,NULL,1) && status.state==NW_STA_UP);
    unsigned lost_before=lost;
    if (session==1) {
        assert(install(3,NW_CONTROL_KEY_DELETE,0,NULL,1));
    } else {
        struct nw_control_view revoke={.header={.session=owner,.generation=generation}};
        if (session==3) { ui.operation=NW_CONTROL_SCAN_REQUEST; scan_waiting=true; scan_ack_pending=false; }
        event(session==2 ? NW_CONTROL_SET_PORT : NW_CONTROL_SET_OPERSTATE,0,&revoke);
        if (session==3) assert(!scan_waiting && scan_ack_pending);
    }
    assert(status.state==NW_STA_IDLE);
    assert(nw_wifi_teardown_pending());
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,session+1,upper)==-EBUSY);
    assert(nw_wifi_connect(name,sizeof name,ap,NULL,0)==-EBUSY);
    assert(lost==lost_before+1 && ui.operation==NW_CONTROL_DISCONNECT_REQUEST);
    nw_wifi_disconnect();
    assert(!nw_wifi_external_eap_active() && authorize(session,ap)==NW_CONTROL_NOT_READY);
    assert(!memcmp(sheng_eap.pmk,zero,32));
}
static void ordinary_profiles(void) {
    // The selected adapter still emits the original password attribute for
    // both ordinary routes and clears the enterprise receive gate.
    for (int personal=0; personal<=1; ++personal) {
        prepare(4,0);
        const char synthetic[8]={'s','a','m','p','l','e','0','0'};
        assert(!nw_wifi_connect(name,sizeof name,ap,personal ? synthetic : NULL,personal ? sizeof synthetic : 0));
        assert(!nw_wifi_external_eap_active() && !sheng_eap_guard);
        struct ui_request pending=ui;
        u8 wire[256];
        struct nw_control_builder b;
        struct nw_control_view v;
        int result;
        assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_JOIN_REQUEST,0));
#include "encode.inc"
        assert(!result && !nw_control_decode(wire,b.length,&v));
        size_t n;
        const u8 *p=nw_control_get(&v,NW_CONTROL_ATTR_PASSWORD,&n);
        assert(p && n==(personal ? sizeof synthetic : 0) && !memcmp(p,synthetic,n));
        assert(!nw_control_get(&v,NW_CONTROL_ATTR_EXTERNAL_EAP,NULL));
        assert(!nw_control_get(&v,NW_CONTROL_ATTR_EAP_SESSION,NULL));
        assert(!nw_cfg80211_event_send(&b) && !sheng_eap_cfg.target.session);
        memset(&ui,0,sizeof ui);
        assert(nw_sheng_ordinary_live(owner,generation,0));
        struct nw_control_view stale={.header={.session=owner,.generation=generation-1}};
        event(NW_CONTROL_DISCONNECTED,0,&stale);
        event(NW_CONTROL_SET_PORT,1,&stale);
        assert(status.state==NW_STA_AUTH && !ui.operation);
        wireless.connected=true;
        assert(authorize(0,NULL)==NW_CONTROL_NOT_READY);
        assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_ASSOC_RESULT,0));
        assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,ap,6));
        assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_STATUS_CODE,0));
        assert(!nw_cfg80211_event_send(&b) && status.state==NW_STA_KEYS);
        assert(!authorize(0,NULL) && status.state==NW_STA_UP);
        nw_control_clear(wire,sizeof wire);
        nw_wifi_disconnect();
    }
}
static void clipped_cache(void) {
    prepare(4,0);
    // The UI can see the extension subtype but only the first few bytes of
    // its contents. The worker still has the full cfg80211 record.
    enum { tail=374, end=412 };
    u8 long_ies[end+sizeof sample]={0};
    memcpy(long_ies,sample,sizeof sample);
    long_ies[27]=5; long_ies[28]=250;
    long_ies[279]=127; long_ies[280]=93;
    long_ies[tail]=255; long_ies[tail+1]=36; long_ies[tail+2]=35;
    struct nw_bss_info *b=&bsses[0];
    b->ie_len=sizeof b->ie;
    memcpy(b->ie,long_ies,sizeof b->ie);
    assert(sheng_enterprise_bss(b,name,sizeof name,4));
    assert(!sheng_enterprise_bss(b,name,sizeof name,0x800));
    assert(!sheng_wifi_eap_ies(b->ie,b->ie_len,4));
    assert(!sheng_wifi_eap_hint(b->ie+5,b->ie_len-5,4,name,sizeof name));
    --b->ie_len;
    assert(!sheng_enterprise_bss(b,name,sizeof name,4));
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,7,4)<0);
    ++b->ie_len;
    const u8 blocked[]={0,48,68,221,244,254};
    for(size_t i=0;i<sizeof blocked;++i) {
        b->ie[tail]=blocked[i];
        assert(!sheng_enterprise_bss(b,name,sizeof name,4));
        assert(nw_wifi_connect_enterprise(name,sizeof name,ap,7,4)<0);
    }
    b->ie[tail]=255; b->ie[tail+2]=32; // OWE
    assert(!sheng_enterprise_bss(b,name,sizeof name,4));
    b->ie[tail+2]=108; // EHT capabilities
    assert(sheng_enterprise_bss(b,name,sizeof name,4));
    b->ie[tail]=221; b->ie[tail+2]=0; b->ie[tail+3]=0x50; b->ie[tail+4]=0xf2;
    b->ie[tail+5]=1;
    assert(!sheng_enterprise_bss(b,name,sizeof name,4));
    b->ie[tail+5]=2;
    assert(sheng_enterprise_bss(b,name,sizeof name,4));
    memcpy(b->ie,long_ies,sizeof b->ie);
    b->ie[280]=101; b->ie[382]=255; b->ie[383]=8;
    assert(!sheng_enterprise_bss(b,name,sizeof name,4)); // subtype missing
    memcpy(b->ie,long_ies,sizeof b->ie);
    b->ie[4]^=1; assert(!sheng_enterprise_bss(b,name,sizeof name,4)); b->ie[4]^=1;
    b->ie[24]=2; assert(!sheng_enterprise_bss(b,name,sizeof name,4)); b->ie[24]=1;
    begin_join(7,4);
    struct ieee80211_channel channel={0,5180};
    struct cfg80211_bss_ies full={long_ies,end};
    struct cfg80211_bss peer={&channel,0x11,ap,&full};
    assert(sheng_eap_bss(&peer,name,sizeof name));
    full.len=sizeof b->ie;
    assert(!sheng_eap_bss(&peer,name,sizeof name));
    full.len=end;
    long_ies[24]=2; assert(!sheng_eap_bss(&peer,name,sizeof name)); long_ies[24]=1;
    memcpy(long_ies+end,sample+5,sizeof sample-5);
    full.len=end+sizeof sample-5;
    assert(!sheng_eap_bss(&peer,name,sizeof name)); // second RSNE beyond byte 384
    memcpy(long_ies+end,(const u8[]){221,4,0,0x50,0xf2,1},6);
    full.len=end+6;
    assert(!sheng_eap_bss(&peer,name,sizeof name)); // WPA1 beyond byte 384
    nw_wifi_disconnect();
    puts("PASS clipped HE/EHT/WMM hints, complete SSID and RSN, strict full live IE checks beyond byte 384");
}
static void late_events(void) {
    associate(8,4,0);
    assert(nw_wifi_connect(name,sizeof name,ap,NULL,0)==-EBUSY);
    struct nw_control_view old={.header={.session=owner,.generation=generation}};
    nw_wifi_disconnect();
    ++generation;
    u8 wire[160];
    struct nw_control_builder b;
    assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_DISCONNECT_REQUEST,0));
    assert(!nw_cfg80211_event_send(&b));
    memset(&ui,0,sizeof ui);
    unsigned snapshot=completed;
    event(NW_CONTROL_SET_PORT,1,&old);
    event(NW_CONTROL_AUTHENTICATE,0,&old);
    assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_ASSOC_RESULT,0));
    assert(!nw_control_put_u32(&b,NW_CONTROL_ATTR_STATUS_CODE,0));
    assert(nw_cfg80211_event_send(&b)==NW_CONTROL_STALE);
    assert(authorize(0,NULL)==NW_CONTROL_NOT_READY);
    assert(status.state==NW_STA_IDLE && !ui.operation && completed==snapshot);
    associate(9,4,0);
    snapshot=completed;
    lx_shared_spin_lock(&boundary_lock);
    assert(!sheng_station_event_locked(NW_CONTROL_REPORT_RESULT,&old));
    lx_shared_spin_unlock(&boundary_lock);
    event(NW_CONTROL_DISCONNECTED,0,&old);
    event(NW_CONTROL_AUTHENTICATE,0,&old);
    event(NW_CONTROL_SET_PORT,1,&old);
    old.header.generation=generation;
    ++old.header.session;
    event(NW_CONTROL_DISCONNECTED,0,&old);
    assert(status.state==NW_STA_KEYS && completed==snapshot && !ui.operation);
    assert(!nw_cfg80211_event_begin(&b,wire,sizeof wire,NW_CONTROL_DISCONNECTED,0));
    assert(!nw_control_put(&b,NW_CONTROL_ATTR_BSSID,other,6));
    assert(nw_cfg80211_event_send(&b)==NW_CONTROL_STALE);
    assert(sheng_eap_cfg.associated && status.state==NW_STA_KEYS && completed==snapshot);
    assert(nw_wifi_set_pmk(zero,32,ap,8)<0 && !nw_wifi_set_pmk(zero,32,ap,9));
    nw_wifi_disconnect();
    puts("PASS late association, port, auth and disconnect after logout and same-peer rejoin");
}
int main(void) {
    tx_ring=slots;
    struct nw_control_builder invalid;
    u8 attrs[96];
    assert(nw_control_begin(&invalid,attrs,sizeof attrs,NW_CONTROL_REQUEST,NW_CONTROL_SET_PMK,1,
                            owner,generation,0)==NW_CONTROL_CODEC_INVALID);
    prepare(4,0);
    assert(sheng_wifi_eap_ies(ies,sizeof ies,4)==1);
    assert(!sheng_wifi_eap_ies(ies,sizeof ies,0x800));
    for(size_t n=0;n<sizeof ies;++n) assert(!sheng_wifi_eap_ies(ies,n,4));
    u8 both[2*sizeof ies];
    memcpy(both,ies,sizeof ies); memcpy(both+sizeof ies,ies,sizeof ies);
    assert(!sheng_wifi_eap_ies(both,sizeof both,4));
    ies[25]=0x40; assert(!sheng_wifi_eap_ies(ies,sizeof ies,4));
    ies[25]=0x80; assert(sheng_wifi_eap_ies(ies,sizeof ies,4)==2);
    ies[24]=5; assert(sheng_wifi_eap_ies(ies,sizeof ies,0x800)==2);
    assert(!sheng_wifi_eap_profile(ies,sizeof ies,0x800,1));
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,0,4)<0);
    assert(nw_wifi_connect_enterprise(name,sizeof name,other,1,4)<0);
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,1,0x800)<0);
    now+=SHENG_WIFI_RESCAN_MS;
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,1,4)<0);
    puts("PASS RSN, CCMP, PMF, age, explicit peer, nested lengths and no downgrade");
    handshake(1,4,0);
    handshake(2,4,1);
    handshake(3,0x800,1);
    assert(completed==6 && changes==9);
    prepare(4,0);
    assert(nw_wifi_connect_enterprise(name,sizeof name,ap,3,4)<0);
    puts("PASS native EAP only, protected control frames, epoch, two callbacks and installed key gates");
    associate(4,4,0);
    u8 opaque[32]={2};
    assert(!nw_wifi_set_pmk(opaque,32,ap,4));
    nw_wifi_disconnect(); sheng_eap_publish_pmk();
    assert(messages==3 && !memcmp(sheng_eap.pmk,zero,32));
    associate(5,4,0);
    assert(nw_wifi_set_pmk(opaque,32,ap,4)<0);
    radio.pending=true; assert(nw_wifi_set_pmk(opaque,32,ap,5)<0); radio.pending=false;
    now=join_deadline; assert(nw_wifi_set_pmk(opaque,32,ap,5)<0);
    nw_wifi_disconnect();
    associate(6,4,0);
    assert(!nw_wifi_set_pmk(opaque,32,ap,6));
    publish_error=NW_CONTROL_NO_MEMORY;
    sheng_eap_publish_pmk();
    assert(!join_deadline && !sheng_eap.sent && !memcmp(sheng_eap.pmk,zero,32));
    assert(authorize(6,ap)==NW_CONTROL_NOT_READY);
    nw_wifi_disconnect();
    publish_error=0;
    clipped_cache();
    late_events();
    ordinary_profiles();
    assert(!boundary_lock && !rtnl && !locked && !rcu && !tx_count);
    puts("PASS stale owner, generation, same-BSSID reconnect, deadline, key rotation and ordinary profiles");
    return 0;
}
