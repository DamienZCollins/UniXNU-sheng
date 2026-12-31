// SPDX-License-Identifier: BSD-2-Clause-Patent
// The WiFi module's network side: the Ethernet interface the system routes through, the registry entries by which the wireless daemon and
// the network configuration find a wireless interface, and the Apple80211 requests (ioctls on that interface) the daemon uses to scan,
// join and read state. Nothing here talks to the radio: it calls the module's station interface (nw_abi.h) and turns what it answers into
// the structures the system's wireless framework reads.
//
// Layouts below are those the framework reads and writes; where a field's meaning is not known it is left zero. Every request is written
// to the log (type, direction, length) and a request that is not handled is refused, so which ones the framework needs shows in the log.
#ifndef SHENG_WIFI_TX_HOST_TEST
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOService.h>
#include <IOKit/IORegistryEntry.h>
#include <IOKit/IOUserClient.h>
#include <libkern/OSAtomic.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSSerialize.h>
#include <sys/kern_event.h>
#include <sys/socket.h>
#include <sys/sockio.h>
#include <net/ethernet.h>
#include <net/if.h>
#include <net/if_media.h>
#include <net/if_ether.h>
#include <net/kpi_interface.h>
extern "C" {
#include <net/bpf.h>
}
#include <net/if_types.h>
#include <netinet/in.h>
#include <sys/kpi_mbuf.h>
#include <kern/thread.h>
#include <kern/thread_call.h>
#include <sys/systm.h>
#include <stdarg.h>
#include "nw_abi.h"
#include "nw_p2p_awdl.h"
extern "C" void nw_mainline_p2p_coex_get(struct nw_sta_coex_state *);
#include "nw_control_endpoint.h"
#include "WifiScan.h"
#include "WifiScanResult.h"
#include "WifiScanPolicy.h"
#include "WifiLink.h"
#include "WifiJoinHistory.h"
#include "WifiJoinScan.h"
extern "C" { struct sheng_join_history native_wifi_joins; }
#include "ShengPowerPolicy.h"
static_assert(SHENG_WIFI_SCAN_FREQUENCIES == NW_WIFI_SCAN_FREQUENCIES_MAX, "the frequencies a scan request carries");

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
// macOS: en0 is ShengEthernet (an IOEthernetController of the original IONetworkingFamily, ShengEthernet.cpp), which carries this
// module's frames; the family's IONetworkInterface, IONetworkStack and IO80211 classes exist there, so none is defined here, and no
// ifnet of its own is made. The interface's ifnet exists once the network configuration has named it.
#define SHENG_WIFI_ETHERNET 1
extern "C" bool sheng_ethernet_wifi_attach(int (*output)(mbuf_t), int (*request)(unsigned long, void *),
                                           int (*kernelRequest)(unsigned long, void *, void *, uint32_t));
extern "C" void sheng_ethernet_wifi_link(bool up);
extern "C" void sheng_ethernet_wifi_speed(uint64_t bps);
extern "C" ifnet_t sheng_ethernet_ifnet(void);
#else
#define SHENG_WIFI_ETHERNET 0
#endif
#include "WifiEnterprise.h"
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
extern "C" uint64_t sheng_wifi_eap_caller(void);
extern "C" bool sheng_wifi_eap_supported(void);
#endif
extern "C" void sheng_wifi_awdl_radio_power(int on) __attribute__((weak_import));
extern "C" void native_wifi_logf(int level, const char *fmt, ...);
extern "C" int sheng_wifi_file(const char *name, const uint8_t **data, size_t *size);
extern "C" void sheng_wifi_wake(void);   // WifiProbe.cpp: the WiFi thread sends the queued frame now
extern "C" uint64_t sheng_wifi_completed_step_ns(void);

#define SIOCSA80211 0x802869c8UL   // _IOW('i', 200, struct apple80211req)
#define SIOCGA80211 0xc02869c9UL   // _IOWR('i', 201, struct apple80211req)

// (the header declares it without C linkage; the symbol is the C one)
extern "C" int sheng_kev_post(struct kev_msg *) __asm__("_kev_post_msg");
extern "C" int boot_kthread_report(const char *name, char *out, unsigned size);   // BootUiTraceProbe.c
extern "C" unsigned boot_cpu_kick(char *out, unsigned size);                      // BootUiTraceProbe.c

namespace {

struct apple80211req {
  char req_if_name[16];
  int32_t req_type;
  int32_t req_val;
  uint32_t req_len;
  uint32_t req_kernel;   // the layout's padding: nonzero when req_data is a kernel buffer (a user client's request); an ioctl clears it
  user_addr_t req_data;
};
static_assert(sizeof(apple80211req) == 40 && __builtin_offsetof(apple80211req, req_data) == 32, "request layout");

// request types
enum {
  kSsid = 1, kAuthType = 2, kCipherKey = 3, kChannel = 4, kPowerSave = 5, kTxPower = 7, kRate = 8, kBssid = 9, kScanReq = 10, kScanResult = 11,
  kCardCaps = 12, kState = 13, kPhyMode = 14, kOpMode = 15, kRssi = 16, kNoise = 17, kPower = 19, kAssociate = 20, kAssociateResult = 21,
  kDisassociate = 22, kSupportedChannels = 27, kLocale = 28, kDeauth = 29, kDriverVersion = 43, kHardwareVersion = 44, kCountryCode = 51,
  kRadioInfo = 54, kMcs = 57, kScanReqMultiple = 86, kScanCacheClear = 90, kCurrentNetwork = 103, kRssiBounds = 106, kChannelsInfo = 207, kHwSupportedChannels = 254,
  kAbortScan = 382, kVirtualIfState = 503, kDeviceTypeInDhcpAllow = 552, kProtocolCleanupComplete = 560, kConnectionId = 563,
};
// The scan request's type field (offset 0x34): 3 asks for the results already held; the framework reads them at once, without waiting
// for the scan-done event.
enum { kScanTypeCached = 3 };
// events
enum { kEvPowerChanged = 1, kEvSsidChanged = 2, kEvBssidChanged = 3, kEvLinkChanged = 4, kEvAssocDone = 9, kEvScanDone = 10,
       kEvScanCacheUpdated = 15 };   // APPLE80211_M_SCAN_CACHE_UPDATED on 26C5035r
// results of an association, as the framework numbers them
enum { kAssocPending = 0, kAssocOk = 1, kAssocFailed = 2, kAssocTimeout = 9, kAssocBadKey = 21 };

// 26C5035r apple80211_join_status (548 bytes): ten 52-byte AP records, retVal/ieeeStatus/reason,
// result at 0x214, has_result at 0x218, and joined candidate MAC at 0x21c..0x221 (+2 B pad).
struct assoc_event27 {
  uint8_t attempts[10][52];
  uint32_t reserved[2], reason, result, has_result;
  uint8_t join_addr[6], join_pad[2];
};
static_assert(sizeof(assoc_event27) == 548 && __builtin_offsetof(assoc_event27, result) == 0x214 &&
              __builtin_offsetof(assoc_event27, has_result) == 0x218 &&
              __builtin_offsetof(assoc_event27, join_addr) == 0x21c, "26C5035r association event");

// 26C5035r APPLE80211_M_BSSID_CHANGED (28 bytes): CoreWiFi CWFXPCRequestProxy validates length == 28 and reads
// reason at offset 0x18 (2 = BSSID_CHANGE_REASON_LINK_DOWN, 3 = BSSID_CHANGE_REASON_LINK_UP_JOIN).
enum { kBssidChangeLinkDown = 2, kBssidChangeLinkUpJoin = 3 };
struct bssid_changed_event {
  uint32_t reserved[6];
  uint32_t reason;
};
static_assert(sizeof(bssid_changed_event) == 28 && __builtin_offsetof(bssid_changed_event, reason) == 0x18,
              "26C5035r bssid changed event");

using channel = sheng_wifi_channel;
struct channels_list { uint32_t version, count; channel list[401]; uint32_t unused; };           // 4824 bytes
using scan_result = sheng_wifi_scan_result;                                                       // 0x8e8 bytes (WifiScanResult.h)
struct assoc_parameters {
  uint32_t ssid_length; uint8_t ssid[32]; uint8_t bssid[6], unused[2];
  uint32_t key_version, key_length, key_cipher; uint16_t key_flags, key_index; uint8_t key[64];
};
struct assoc_request {                                                                            // legacy: 592 bytes
  uint32_t version; uint16_t mode, auth_lower, auth_upper, unused;
  assoc_parameters network; uint8_t rest[0x250 - 0x88];
};
// 24A446 IO80211 __performAssociation uses 32-bit authentication fields. The network
// prefix moves by four bytes; the trailing fields also grow. Both requests use version 1.
struct assoc_request27 {                                                                          // 656 bytes
  uint32_t version; uint16_t mode, unused; uint32_t auth_lower, auth_upper;
  assoc_parameters network; uint8_t rest[0x290 - 0x8c];
};
struct link_event { uint8_t down, unused0[3]; int32_t rssi; uint16_t snr, noise; uint8_t unused1[4]; uint8_t involuntary, unused2[3]; uint32_t reason, subreason; uint8_t unused3[4]; };
static_assert(sizeof(scan_result) == SHENG_WIFI_SCAN_RESULT_BYTES && __builtin_offsetof(scan_result, ssid_length) == 0x60 &&
              __builtin_offsetof(scan_result, age_ms) == 0x84 && __builtin_offsetof(scan_result, elements) == SHENG_WIFI_SCAN_ELEMENTS &&
              __builtin_offsetof(scan_result, timestamp) == SHENG_WIFI_SCAN_TIMESTAMP, "scan result layout");
static_assert(sizeof(assoc_parameters) == 0x7c && __builtin_offsetof(assoc_parameters, key) == 0x3c &&
              __builtin_offsetof(assoc_parameters, key_length) == 0x30 &&
              __builtin_offsetof(assoc_parameters, key_cipher) == 0x34, "association network prefix");
static_assert(sizeof(assoc_request) == 592 && __builtin_offsetof(assoc_request, network) == 0x0c, "legacy association layout");
static_assert(sizeof(assoc_request27) == 656 && __builtin_offsetof(assoc_request27, network) == 0x10, "24A446 association layout");
static_assert(sizeof(channels_list) == 4824, "channel list layout");
static_assert(sizeof(sheng_wifi_channel_info) == 0x2720 &&
              __builtin_offsetof(sheng_wifi_channel_info, count) == 0x0c &&
              __builtin_offsetof(sheng_wifi_channel_info, channel) == 0x32e &&
              __builtin_offsetof(sheng_wifi_channel_info, bitmap) == 0x12d0, "26C5035r channels info");
static_assert(sizeof(link_event) == 32, "link event layout");

ifnet_t gIf;
uint8_t gMac[6];
bool gPower = true;
bool powered() { return __atomic_load_n(&gPower, __ATOMIC_ACQUIRE); }
bool gLinkSuppressed;   // hide the old station snapshot while an explicit disconnect drains
bool link_suppressed() { return __atomic_load_n(&gLinkSuppressed, __ATOMIC_ACQUIRE); }
void suppress_link(bool suppress) { __atomic_store_n(&gLinkSuppressed, suppress, __ATOMIC_RELEASE); }
bool gKeepJoin;         // wifi-aj=2: the unattended test join owns the association; the wireless daemon's disconnects are not carried out
bool gKeyed;   // the last join used a passphrase
uint32_t gRxFrames, gRxErrors; int gRxLastError;
uint32_t gRxNoBuffer, gRxChains, gRxLongest;   // frames dropped for want of a buffer, frames that took a chain, the longest frame
mbuf_t gRxHead, gRxTail;
mbuf_t gRxSpare;         // spare packets of the batch being received (WiFi thread only)
mbuf_t gRxSpareParked;   // the same list between two batches: the next batch takes it back, the traffic thread frees it once receive is quiet
uint32_t gRxBulkAllocations, gRxAllocRetries;
uint32_t gRxPendingPackets, gRxPendingBytes, gRxBatches, gRxLargestBatch;
uint32_t gRxBatchSizes[7];   // batches of 1, 2-3, 4-7, 8-15, 16-31, 32-63 and 64 frames
uint32_t gTxRefused;         // frames the module's transmit queue did not take
// log-wifi=1: the time each stage of a received frame takes on the WiFi thread (mach time units) and the order of TCP segments.
bool gRxProfile;
bool gHwCsum = true;
struct { uint64_t alloc, copy, input; } gRxTime;
struct { unsigned count, kicks, cleared, longest; bool kicked; } gStall;   // input thread stalls (check_input)   // frames handed to the stack, refused ones and the last refusal
int gAssocResult = kAssocPending;
bool gAssocModern;
bool gJoinPending;
uint64_t gJoinStartedMs;
uint32_t gConnectionId, gLastCleanedConnectionId;
unsigned gDhcpLogs;
uint32_t gVirtualIfState[5];
volatile uint32_t gPowerSaveMode;   // Apple80211 kPowerSave setting (0 disabled, 1 802.11 PS, 2 vendor/max PS, ..., 7 max throughput)
// An Apple80211 scan event has no request ID. Reserve Posting until the event
// sink returns, including on error. Never hold this lock over a station call,
// timer operation, logging or event delivery: any of them may reenter us.
IOSimpleLock *gScanLock;
enum { NetStopped, NetStarting, NetReady };
unsigned gNetState;
bool net_ready() { return __atomic_load_n(&gNetState, __ATOMIC_ACQUIRE) == NetReady; }
struct ScanGuard {
  ScanGuard() { IOSimpleLockLock(gScanLock); }
  ~ScanGuard() { IOSimpleLockUnlock(gScanLock); }
};
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
// SSID and EAP credentials stay with the system client. The station verifies
// peer and session again when consuming a request on its own worker.
struct EnterpriseAttempt {
  uint64_t session, observer;
  uint32_t upper;
  uint8_t peer[6];
  bool associated, authorized;
} gEnterprise;
uint64_t gEnterpriseSequence;
bool gEnterpriseEnabled;

uint64_t select_enterprise_locked(uint32_t upper, const uint8_t *peer) {
  gEnterprise = {};
  if (upper) {
    if (!++gEnterpriseSequence) ++gEnterpriseSequence;
    gEnterprise.session = gEnterpriseSequence;
    gEnterprise.upper = upper;
    memcpy(gEnterprise.peer, peer, sizeof gEnterprise.peer);
  }
  return gEnterprise.session;
}

void cancel_enterprise(uint64_t session = 0) {
  ScanGuard guard;
  if (!session || gEnterprise.session == session) gEnterprise = {};
}

EnterpriseAttempt current_enterprise() {
  ScanGuard guard;
  return gEnterprise;
}
#endif
enum class ScanPhase { Idle, Radio, Aborted, Draining, Posting };
bool gWaitHardware;
bool gSleepRadioOff;
// One owner submits station and AWDL changes. Sleep notifications can reenter
// that owner and replace the requested sleep level before it finishes.
struct RadioTransition {
  bool busy, resumePending;
  unsigned sleepLevel;
  void finish();
} gRadio;
// Serialize profile selection without blocking a leave or the station worker.
// An external leave invalidates a waiting JOIN even if the radio comes back
// before its next poll. The old profile's own teardown keeps the same ticket.
struct {
  uint64_t generation;
  unsigned leaving;
  bool changing;
} gProfile;
struct ProfileChange {
  uint64_t generation = 0;
  bool acquired = false;
  explicit ProfileChange(bool claim) {
    if (!claim) return;
    ScanGuard guard;
    if (gProfile.changing || gProfile.leaving) return;
    generation = gProfile.generation;
    acquired = gProfile.changing = true;
  }
  ~ProfileChange() {
    if (acquired) { ScanGuard guard; gProfile.changing = false; }
  }
  int check_locked() const {
    if (!powered() || gSleepRadioOff || gRadio.sleepLevel) return ENETDOWN;
    if (generation != gProfile.generation) return ECANCELED;
    return gRadio.busy ? EBUSY : 0;
  }
  int check() const { ScanGuard guard; return check_locked(); }
};
bool can_notify_scan_locked() { return powered() && !gSleepRadioOff && !gRadio.sleepLevel && !link_suppressed(); }
unsigned gScanCursor, gResultsShown;
uint64_t gLastPsScanMs, gLinkUpMs;
sheng_wifi_air gAir;
struct {
  ScanPhase phase;
  bool issuing, success;
  uint64_t deadlineNs;
  uintptr_t ticket, sequence;
  thread_call_t timer;
  uint32_t mhz[SHENG_WIFI_SCAN_FREQUENCIES];
  uint32_t count, length;
  uint8_t ssid[32];
} gScan;
uint64_t continuous_ms() { uint64_t ns = 0; absolutetime_to_nanoseconds(mach_continuous_time(), &ns); return ns / 1000000; }
bool gUserJoin;  // the wireless daemon joined, left or switched the radio itself: the unattended test join steps aside
uint32_t gLogged[256 / 32];

void log(int level, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
void log(int level, const char *fmt, ...) {
  char line[160]; va_list ap; va_start(ap, fmt); vsnprintf(line, sizeof line, fmt, ap); va_end(ap);
  native_wifi_logf(level, "%s", line);
}

// ---- events to the framework: class IEEE 802.11 (6), subclass 1, data starting with the interface name ----
int post_event(uint32_t code, const void *payload, size_t length) {
  char name[16] = "en0";
  struct kev_msg msg; memset(&msg, 0, sizeof msg);
  msg.vendor_code = KEV_VENDOR_APPLE; msg.kev_class = 6; msg.kev_subclass = 1; msg.event_code = code;
  msg.dv[0].data_length = sizeof name; msg.dv[0].data_ptr = name;
  msg.dv[1].data_length = static_cast<uint32_t>(length); msg.dv[1].data_ptr = const_cast<void *>(payload);
  const int error = sheng_kev_post(&msg);
  if (code == kEvAssocDone)
    sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinDelivery, code,
                            static_cast<uint32_t>(length), static_cast<uint32_t>(error), 0);
  if ((code != kEvScanDone && code != kEvScanCacheUpdated) || error) log(6, "wifi-net: event %u bytes %u -> %d", code, static_cast<unsigned>(length), error);
  return error;
}
// link state for the network configuration: the interface's flags and the stack's own link events
void post_link(bool up) {
  const uint64_t now = up ? continuous_ms() : 0;
  { ScanGuard guard; gLinkUpMs = now; }
#if SHENG_WIFI_ETHERNET
  sheng_ethernet_wifi_link(up);   // the family posts the link events and sets the interface's flags
#else
  if (!gIf) return;
  ifnet_set_flags(gIf, up ? IFF_RUNNING : 0, IFF_RUNNING);
  struct { struct net_event_data data; } payload; memset(&payload, 0, sizeof payload);
  payload.data.if_family = IFNET_FAMILY_ETHERNET; payload.data.if_unit = 0; snprintf(payload.data.if_name, sizeof payload.data.if_name, "en");
  struct kev_msg msg; memset(&msg, 0, sizeof msg);
  msg.vendor_code = KEV_VENDOR_APPLE; msg.kev_class = KEV_NETWORK_CLASS; msg.kev_subclass = KEV_DL_SUBCLASS; msg.event_code = up ? KEV_DL_LINK_ON : KEV_DL_LINK_OFF;
  msg.dv[0].data_length = sizeof payload; msg.dv[0].data_ptr = &payload;
  sheng_kev_post(&msg);
#endif
}

void clear_scan_cache_locked() {
  gScan.ticket = 0;
  gScan.success = false;
  memset(&gAir, 0, sizeof gAir);
  gLastPsScanMs = 0;
}
void reset_scans_locked() {
  clear_scan_cache_locked();
  gLinkUpMs = 0;
  // Normally the station reports a cancellation on the next worker step.
  if (gScan.phase == ScanPhase::Radio || gScan.phase == ScanPhase::Aborted) gScan.phase = ScanPhase::Draining;
}
void post_link_down(bool involuntary, int reason) {
  { ScanGuard guard; reset_scans_locked(); }
  post_link(false);
  link_event ev{}; ev.down = 1; ev.involuntary = involuntary; ev.reason = static_cast<uint32_t>(reason);
  post_event(kEvLinkChanged, &ev, sizeof ev);
  bssid_changed_event bev{}; bev.reason = kBssidChangeLinkDown;
  post_event(kEvSsidChanged, nullptr, 0); post_event(kEvBssidChanged, &bev, sizeof bev);
}
void post_association_result() {
  if (gAssocModern) {
    assoc_event27 event{}; event.result = gAssocResult; event.has_result = 1;
    nw_wifi_status current; nw_wifi_status_get(&current);
    memcpy(event.attempts[0], current.bssid, 6);
    memcpy(event.join_addr, current.bssid, 6);
    post_event(kEvAssocDone, &event, sizeof event);
  } else post_event(kEvAssocDone, nullptr, 0);
}
// Last control operation is a snapshot and may still be in flight.
// Record the stage before a UI timeout destroys the station snapshot.
void log_join_progress(sheng_join_event kind, unsigned state) {
  const uint64_t start = __atomic_load_n(&gJoinStartedMs, __ATOMIC_ACQUIRE), now = continuous_ms();
  nw_control_stats control{};
  nw_wifi_control_stats_get(&control);
  sheng_join_record_event(&native_wifi_joins, now, kind, state, control.active_session ? 1u : 0u,
                          control.last_operation, control.last_status);
  if (kind == JoinProgress) return;
  const char *action = kind == JoinCancel ? "cancelled" : "completed";
  log(6, "wifi-net: join %s ms=%llu sta=%u owner=%u last=%u status=%u", action,
      static_cast<unsigned long long>(start && now >= start ? now - start : 0), state,
      control.active_session ? 1u : 0u, control.last_operation, control.last_status);
}
int disconnect_user(const ProfileChange *replacement = nullptr) {
  // The unattended test join (wifi-aj=2) keeps its network: the wireless daemon, which did not make this association, asks to
  // leave it within seconds (run108: joined three times, "link lost: reason 3" four times, no address).
  if (gKeepJoin) { log(6, "wifi-net: a disconnect request is not carried out (wifi-aj=2)"); return 0; }
  bool pending;
  {
    ScanGuard guard;
    if (replacement) {
      if (int error = replacement->check_locked()) return error;
    } else ++gProfile.generation;
    ++gProfile.leaving;
    suppress_link(true);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    gEnterprise = {};
#endif
    pending = __atomic_exchange_n(&gJoinPending, false, __ATOMIC_ACQ_REL);
    gUserJoin = true; gAssocResult = kAssocFailed;
  }
  if (pending) {
    nw_wifi_status current; nw_wifi_status_get(&current);
    log_join_progress(JoinCancel, current.state);
  }
  nw_wifi_disconnect();
  sheng_wifi_wake();
  // A requested disconnect suppresses the station's link_lost callback. Notify
  // both BSD and Apple80211 here, before asynchronous firmware teardown completes.
  log(6, "wifi-net: explicit link down");
  post_link_down(false, 0);
  if (pending) post_association_result();
  { ScanGuard guard; --gProfile.leaving; }
  return 0;
}
int wait_teardown(const ProfileChange &change) {
  sheng_wifi_wake();
  // Ioctls run on the requesting process, independently of the station worker.
  // Do not replace its one-slot DISCONNECT request with CONNECT before teardown drains.
  for (unsigned waited = 0; waited < 2000; waited += 10) {
    if (int error = change.check()) return error;
    nw_wifi_status current; nw_wifi_status_get(&current);
    if (current.state < NW_STA_AUTH && !nw_wifi_teardown_pending()) return change.check();
    IOSleep(10);
  }
  if (int error = change.check()) return error;
  log(4, "wifi-net: disconnect did not drain within 2000 ms");
  return ETIMEDOUT;
}
void visible_status(nw_wifi_status &st) {
  nw_wifi_status_get(&st);
  if (powered() && link_suppressed() && st.state < NW_STA_AUTH && !nw_wifi_teardown_pending()) {
    ScanGuard guard;
    if (!gProfile.changing && !gProfile.leaving) suppress_link(false);
  }
  if (!powered() || link_suppressed()) {
    st.state = NW_STA_IDLE; st.ssid_len = 0; memset(st.ssid, 0, sizeof st.ssid);
    memset(st.bssid, 0, sizeof st.bssid); st.freq_mhz = 0; st.signal_dbm = 0;
  }
}

// ---- what the module tells us ----
void publish_scan_event(uint32_t code) {
  const int error = post_event(code, nullptr, 0);
  ScanGuard guard;
  if (error) gScan.success = false;
  gScan.phase = ScanPhase::Idle;
}
// The station may report its 20 s software timeout before cfg80211
// retires scan_req. A later completion has no ID and must not finish a
// replacement scan. Ask for the coex snapshot only on the station worker.
static bool station_scanning() {
  nw_sta_coex_state coex{};
  nw_mainline_p2p_coex_get(&coex);
  return coex.scanning;
}
extern "C" void sheng_wifi_drain_step(void) {
  if (__atomic_load_n(&gWaitHardware, __ATOMIC_RELAXED) && !station_scanning())
    __atomic_store_n(&gWaitHardware, false, __ATOMIC_RELEASE);
}
void on_scan_done(int success) {
  if (!success && station_scanning()) __atomic_store_n(&gWaitHardware, true, __ATOMIC_RELEASE);
  const uint64_t now = continuous_ms();
  {
    ScanGuard guard;
    if (gScan.phase == ScanPhase::Draining) { gScan.phase = ScanPhase::Idle; return; }
    if (gScan.phase != ScanPhase::Radio && gScan.phase != ScanPhase::Aborted) return;
    gScan.ticket = 0;
    if (!can_notify_scan_locked()) { gScan.phase = ScanPhase::Idle; return; }
    gScan.success = success && gScan.phase == ScanPhase::Radio;
    if (gScan.success && !gScan.length) {
      sheng_wifi_air_mark(&gAir, gScan.mhz, gScan.count, now);
      gLastPsScanMs = now;
    }
    gScanCursor = 0;
    gScan.phase = ScanPhase::Posting;
  }
  publish_scan_event(kEvScanDone);
}
void on_scan_cache_updated() {
  {
    ScanGuard guard;
    if (!gScan.success || gScan.phase != ScanPhase::Idle || !can_notify_scan_locked()) return;
    gScan.success = false;
    gScan.phase = ScanPhase::Posting;
  }
  publish_scan_event(kEvScanCacheUpdated);
}
// A scan answered from the cache finishes after the time a short scan takes: answered at once, the daemon asks again straight away.
void cached_scan_done(thread_call_param_t, thread_call_param_t param) {
  const uintptr_t ticket = reinterpret_cast<uintptr_t>(param);
  {
    ScanGuard guard;
    if (!ticket || ticket != gScan.ticket || gScan.phase != ScanPhase::Idle) return;
    gScan.ticket = 0;
    if (!can_notify_scan_locked()) return;
    gScanCursor = 0;
    gScan.phase = ScanPhase::Posting;
  }
  publish_scan_event(kEvScanDone);
}
void on_connect_done(int result) {
  if (!powered() || link_suppressed()) {
    log(6, "wifi-net: ignore join completion after explicit disconnect: %d", result);
    return;
  }
  nw_wifi_status snapshot; nw_wifi_status_get(&snapshot);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  const auto attempt = current_enterprise();
  if (attempt.session && result == NW_RES_OK) {
    if (nw_wifi_external_eap_session() != attempt.session ||
        memcmp(snapshot.bssid, attempt.peer, sizeof attempt.peer)) return;
    if (snapshot.state == NW_STA_KEYS) {
      {
        ScanGuard guard;
        if (gEnterprise.session != attempt.session || gEnterprise.associated) return;
        gEnterprise.associated = true;
      }
      // Expose the MLME association to the system EAP client without
      // reporting authorization or a usable network to other clients.
      if (!__atomic_load_n(&gJoinPending, __ATOMIC_ACQUIRE)) return;
      log_join_progress(JoinProgress, NW_STA_KEYS);
      post_event(kEvSsidChanged, nullptr, 0);
      bssid_changed_event selected{};
      selected.reason = kBssidChangeLinkUpJoin;
      post_event(kEvBssidChanged, &selected, sizeof selected);
      return;
    }
    if (snapshot.state == NW_STA_UP) {
      ScanGuard guard;
      if (gEnterprise.session != attempt.session || !gEnterprise.associated || gEnterprise.authorized) return;
      gEnterprise.authorized = true;
    }
  } else if (attempt.session) cancel_enterprise(attempt.session);
#endif
  if (result == NW_RES_OK && snapshot.state != NW_STA_UP) {
    log(6, "wifi-net: ignore authorization without an active link"); return;
  }
  gAssocResult = result == NW_RES_OK ? kAssocOk : result == NW_RES_BAD_KEY ? kAssocBadKey : result == NW_RES_TIMEOUT ? kAssocTimeout : kAssocFailed;
  const bool pending = __atomic_exchange_n(&gJoinPending, false, __ATOMIC_ACQ_REL);
  if (pending) log_join_progress(JoinComplete, snapshot.state);
  sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinResult, static_cast<uint32_t>(result),
                          snapshot.state, sheng_wifi_channel_number(snapshot.freq_mhz), pending);
  log(6, "wifi-net: join finished: module result %d", result);
  if (result == NW_RES_OK) {
    if (++gConnectionId == 0) gConnectionId = 1;
    __atomic_store_n(&gDhcpLogs, 0u, __ATOMIC_RELAXED);
    log(6, "wifi-net: link authorized: channel %u rssi %d", sheng_wifi_channel_number(snapshot.freq_mhz), snapshot.signal_dbm);
  }
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  if (result != NW_RES_OK && attempt.associated) post_link_down(true, 0);
  else
#endif
  post_link(result == NW_RES_OK);
  if (pending) post_association_result();
  if (result == NW_RES_OK) {
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    if (!attempt.associated)
#endif
    {
      bssid_changed_event bev{}; bev.reason = kBssidChangeLinkUpJoin;
      post_event(kEvSsidChanged, nullptr, 0); post_event(kEvBssidChanged, &bev, sizeof bev);
    }
    nw_wifi_status st; nw_wifi_status_get(&st);
    link_event ev; memset(&ev, 0, sizeof ev); ev.rssi = st.signal_dbm; ev.noise = static_cast<uint16_t>(-95); ev.snr = st.signal_dbm > -95 ? st.signal_dbm + 95 : 0;
    post_event(kEvLinkChanged, &ev, sizeof ev);
  }
}
void on_link_lost(int reason) {
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  const bool notify = current_enterprise().associated && __atomic_exchange_n(&gJoinPending, false, __ATOMIC_ACQ_REL);
  cancel_enterprise();
#endif
  sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinLost, static_cast<uint32_t>(reason), 0, 0, 0);
  log(6, "wifi-net: link lost: reason %d", reason);
  gAssocResult = kAssocFailed;
  post_link_down(true, reason);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  if (notify) post_association_result();
#endif
}
void on_link_update(const nw_wifi_status *status) {
  if (!powered() || link_suppressed() || status->state != NW_STA_UP) return;
#if SHENG_WIFI_ETHERNET
  if (status->tx_rate_100kbps) sheng_ethernet_wifi_speed(static_cast<uint64_t>(status->tx_rate_100kbps) * 100000ULL);
#endif
  if (status->signal_dbm >= 0) return;
  link_event event{}; event.rssi = status->signal_dbm;
  event.noise = static_cast<uint16_t>(-95); event.snr = status->signal_dbm > -95 ? status->signal_dbm + 95 : 0;
  post_event(kEvLinkChanged, &event, sizeof event);
}
// What the address configuration exchanges. Report DHCP message types and
// option presence only. A portal option is not proof of portal login.
struct Kinds { uint32_t arp, ip4, dhcp, ip6, other; } gKindsIn, gKindsOut;
void note_frame(const uint8_t *e, size_t n, bool out) {
  Kinds &k = out ? gKindsOut : gKindsIn; const unsigned type = n >= 14 ? (e[12] << 8 | e[13]) : 0; const char *dir = out ? "out" : "in";
  if (type == 0x0806) { k.arp++; return; }
  if (type == 0x86dd) { k.ip6++; return; }
  if (type != 0x0800 || n < 34) { k.other++; return; }
  k.ip4++; const uint8_t *ip = e + 14; const unsigned ihl = (ip[0] & 15) * 4;
  if (ip[9] != 17 || (ip[0] >> 4) != 4 || ihl < 20 || (ip[6] & 0x3f) || ip[7] || n < 14 + ihl + 8) return;
  const uint8_t *udp = ip + ihl; const unsigned sp = udp[0] << 8 | udp[1], dp = udp[2] << 8 | udp[3];
  if (out ? (sp != 68 || dp != 67) : (sp != 67 || dp != 68)) return;
  const unsigned total = ip[2] << 8 | ip[3], bytes = udp[4] << 8 | udp[5];
  if (bytes < 248 || ihl + bytes > total || total > n - 14) return;
  const uint8_t *b = udp + 8;
  if (b[0] != (out ? 1 : 2) || memcmp(b + 236, "\x63\x82\x53\x63", 4)) return;
  unsigned msg = 0, router = 0, dns = 0, portal = 0;
  const size_t length = bytes - 8;
  for (size_t at = 240; at < length;) {
    const uint8_t code = b[at++];
    if (!code) continue;
    if (code == 255) {
      if (!msg) return;
      ++k.dhcp;
      if (__atomic_fetch_add(&gDhcpLogs, 1u, __ATOMIC_RELAXED) < 32) {
        sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinDhcp, out, msg,
                                router | dns << 1 | portal << 2, 0);
        log(6, "wifi-net: dhcp %s type %u router=%u dns=%u portal=%u", dir, msg, router, dns, portal);
      }
      return;
    }
    if (at == length) return;
    const uint8_t len = b[at++];
    if (len > length - at) return;
    if (code == 53) {
      if (msg || len != 1 || !b[at]) return;
      msg = b[at];
    } else if (code == 3 && len && !(len % 4)) router = 1;
    else if (code == 6 && len && !(len % 4)) dns = 1;
    else if (code == 114 && len) portal = 1;
    at += len;
  }
}
// Receive measurements (log-wifi=1; nothing is read or counted without it).
inline uint64_t rx_now() { return gRxProfile ? mach_absolute_time() : 0; }
// Whether TCP segments reach the stack in sequence order, and how old a gap in the sequence is when its first byte arrives. A frame the
// radio delivered late (a retry inside the block acknowledgement window) follows within milliseconds; a segment lost before the radio,
// or dropped on this board, comes back with the sender's retransmission a round trip later. Flows are told apart by a hash of the
// source address and the ports; the eight most recent are followed, and of each only its oldest open gap.
struct TcpFlow { uint32_t key, next, gap, stamp; uint64_t opened; };
struct { uint32_t inOrder, ahead, late, clock, closed[5]; TcpFlow flow[8]; } gTcp;
void note_order(const uint8_t *e, size_t n) {
  if (n < 14 + 20 + 20) return;
  const unsigned type = e[12] << 8 | e[13]; const uint8_t *ip = e + 14, *tcp; uint32_t key; unsigned payload;
  if (type == 0x0800) {
    const unsigned ihl = (ip[0] & 15) * 4, total = ip[2] << 8 | ip[3];
    if (ip[0] >> 4 != 4 || ihl < 20 || ip[9] != 6 || (ip[6] & 0x3f) || ip[7] || n < 14 + ihl + 20) return;   // TCP, not a fragment
    tcp = ip + ihl; const unsigned header = ihl + (tcp[12] >> 4) * 4;
    if (total < header) return;
    payload = total - header; memcpy(&key, ip + 12, 4);
  } else if (type == 0x86dd) {
    const unsigned length = ip[4] << 8 | ip[5];
    if (ip[0] >> 4 != 6 || ip[6] != 6 || n < 14 + 40 + 20) return;   // TCP right after the fixed header
    tcp = ip + 40; const unsigned header = (tcp[12] >> 4) * 4;
    if (length < header) return;
    payload = length - header; memcpy(&key, ip + 20, 4);
  } else return;
  if (!payload) return;
  uint32_t ports; memcpy(&ports, tcp, 4); key = (key ^ ports) * 2654435761u; if (!key) key = 1;
  const uint32_t seq = static_cast<uint32_t>(tcp[4]) << 24 | tcp[5] << 16 | tcp[6] << 8 | tcp[7], end = seq + payload;
  TcpFlow *flow = nullptr, *oldest = &gTcp.flow[0];
  for (TcpFlow &f : gTcp.flow) {
    if (f.key == key) { flow = &f; break; }
    if (static_cast<int32_t>(f.stamp - oldest->stamp) < 0) oldest = &f;
  }
  const uint32_t stamp = ++gTcp.clock;
  if (!flow) { *oldest = TcpFlow{key, end, 0, stamp, 0}; return; }
  flow->stamp = stamp;
  const int32_t ahead = static_cast<int32_t>(seq - flow->next);
  if (ahead == 0) { gTcp.inOrder++; flow->next = end; return; }
  if (ahead > 0) {   // sequence space was skipped: a gap opens
    gTcp.ahead++;
    if (!flow->opened) { flow->opened = mach_absolute_time(); flow->gap = flow->next; }
    flow->next = end; return;
  }
  gTcp.late++;       // below the highest byte seen: a late or repeated segment
  if (flow->opened && static_cast<int32_t>(seq - flow->gap) <= 0 && static_cast<int32_t>(end - flow->gap) > 0) {
    uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time() - flow->opened, &ns);
    gTcp.closed[ns < 2000000 ? 0 : ns < 10000000 ? 1 : ns < 50000000 ? 2 : ns < 150000000 ? 3 : 4]++;
    flow->opened = 0;
  }
  if (static_cast<int32_t>(end - flow->next) > 0) flow->next = end;
}
void free_rx_list(mbuf_t list) {
  while (list) {
    mbuf_t packet = list; list = mbuf_nextpkt(packet);
    mbuf_setnextpkt(packet, nullptr); mbuf_freem(packet);
  }
}
// The traffic thread, once a second: spare packets that no batch took back during that second go back to the system.
void age_rx_spares() {
  static uint32_t seen;
  const uint32_t batches = gRxBatches;
  if (batches == seen) free_rx_list(__atomic_exchange_n(&gRxSpareParked, static_cast<mbuf_t>(nullptr), __ATOMIC_ACQ_REL));
  seen = batches;
}
void flush_rx() {
  if (gRxHead) {
    mbuf_t packets = gRxHead; const uint32_t count = gRxPendingPackets, bytes = gRxPendingBytes;
    gRxHead = gRxTail = nullptr; gRxPendingPackets = gRxPendingBytes = 0;
    struct ifnet_stat_increment_param inc{}; inc.packets_in = count; inc.bytes_in = bytes;
    const uint64_t began = rx_now();
#if defined(SHENG_WIFI_ETHERNET) && SHENG_WIFI_ETHERNET
    const errno_t error = ifnet_input(gIf, packets, nullptr);
    (void)inc;
#else
    const errno_t error = ifnet_input(gIf, packets, &inc);
#endif
    gRxTime.input += rx_now() - began;
    gRxBatches++; if (count > gRxLargestBatch) gRxLargestBatch = count;
    gRxBatchSizes[count >= 64 ? 6 : count >= 32 ? 5 : count >= 16 ? 4 : count >= 8 ? 3 : count >= 4 ? 2 : count >= 2 ? 1 : 0]++;
    if (error) { gRxErrors += count; gRxLastError = error; }
    else {
#if defined(SHENG_WIFI_ETHERNET) && SHENG_WIFI_ETHERNET
      // IOEthernetInterface attaches a host-only Skywalk compat nexus (IFCAP_SKYWALK set without nx_netif_compat_receive), so
      // dlil_input_sync skips dlil_input_stats_sync and leaves ifi_ipackets at 0 unless incremented here like if_output.
      ifnet_stat_increment_in(gIf, count, bytes, 0);
#endif
      gRxFrames += count;
    }
  }
  // The spare packets of a refill (at most 15) wait for the next batch instead of being freed and allocated again around every
  // batch of a few frames. They are parked where the traffic thread finds them: it frees them when a second passes without a batch.
  if (gRxSpare) {
    free_rx_list(__atomic_exchange_n(&gRxSpareParked, gRxSpare, __ATOMIC_ACQ_REL));
    gRxSpare = nullptr;
  }
}
mbuf_t allocate_rx(size_t length) {
  if (length <= 2048) {
    if (!gRxSpare) gRxSpare = __atomic_exchange_n(&gRxSpareParked, static_cast<mbuf_t>(nullptr), __ATOMIC_ACQ_REL);
    if (!gRxSpare) {
      unsigned chunks = 1;
      if (!mbuf_allocpacket_list(64, MBUF_DONTWAIT, 2048, &chunks, &gRxSpare)) gRxBulkAllocations++;
    }
    if (gRxSpare) {
      mbuf_t packet = gRxSpare; gRxSpare = mbuf_nextpkt(packet);
      mbuf_setnextpkt(packet, nullptr); return packet;
    }
  }
  mbuf_t packet = nullptr;
  if (mbuf_allocpacket(MBUF_DONTWAIT, length, nullptr, &packet)) return nullptr;
  return packet;
}
void note_packet(void *context, size_t length, nw_packet_reader reader, bool out) {
  uint8_t header[64]; const size_t peek = length < sizeof(header) ? length : sizeof(header);
  if (reader(context, 0, header, peek)) return;
  bool dhcp = false;
  if (peek >= 42 && header[12] == 8 && header[13] == 0 && header[23] == 17) {
    const unsigned offset = 14 + (header[14] & 15) * 4;
    if (offset + 4 <= peek) {
      const unsigned source = header[offset] << 8 | header[offset + 1], destination = header[offset + 2] << 8 | header[offset + 3];
      dhcp = (source == 67 || source == 68) && (destination == 67 || destination == 68);
    }
  }
  if (dhcp && length <= 2000) {
    uint8_t frame[2000]; if (!reader(context, 0, frame, length)) note_frame(frame, length, out);
  } else note_frame(header, peek, out);
}
void apply_rx_csum(mbuf_t m, const uint8_t *frame, size_t held, size_t length, uint32_t csum_flags) {
  if (!gHwCsum || !(csum_flags & NW_CSUM_RX_VALID) || held < 34) return;
  const unsigned ethType = static_cast<unsigned>(frame[12]) << 8 | frame[13];
  if (ethType == 0x0800u) {
    const uint8_t *ip = frame + 14;
    const unsigned ihl = static_cast<unsigned>(ip[0] & 0x0fu) * 4u;
    const unsigned total = static_cast<unsigned>(ip[2]) << 8 | ip[3];
    const unsigned frag = (static_cast<unsigned>(ip[6]) << 8 | ip[7]) & 0x3fffu;
    if ((ip[0] >> 4) != 4u || ihl != 20u || frag != 0u || total < 20u || 14u + total > length) return;
    const uint8_t proto = ip[9];
    if (proto == 6u && total >= 40u) {
      mbuf_set_csum_performed(m, MBUF_CSUM_DID_IP | MBUF_CSUM_IP_GOOD | MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);
    } else if (proto == 17u && total >= 28u && held >= 42u && (frame[40] | frame[41]) != 0u) {
      mbuf_set_csum_performed(m, MBUF_CSUM_DID_IP | MBUF_CSUM_IP_GOOD | MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);
    } else {
      mbuf_set_csum_performed(m, MBUF_CSUM_DID_IP | MBUF_CSUM_IP_GOOD, 0u);
    }
  } else if (ethType == 0x86ddu && held >= 62u) {
    const uint8_t *ip6 = frame + 14;
    const unsigned plen = static_cast<unsigned>(ip6[4]) << 8 | ip6[5];
    const uint8_t nh = ip6[6];
    if ((ip6[0] >> 4) != 6u || 14u + 40u + plen > length) return;
    if (nh == 6u && plen >= 20u) {
      mbuf_set_csum_performed(m, MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);
    } else if (nh == 17u && plen >= 8u && (frame[60] | frame[61]) != 0u) {
      mbuf_set_csum_performed(m, MBUF_CSUM_DID_DATA | MBUF_CSUM_PSEUDO_HDR, 0xffffu);
    }
  }
}
void on_rx_packet_ex(void *context, size_t length, nw_packet_reader reader, uint32_t csum_flags) {
#if SHENG_WIFI_ETHERNET
  if (!gIf) gIf = sheng_ethernet_ifnet();
#endif
  if (!gIf || length < 14) return;
  // Two bytes ahead of the Ethernet header put the IP header on a 4-byte boundary. The packet may come back as a chain (a frame larger
  // than one cluster, or no large cluster free): each buffer gets only what fits in it. Setting the whole length on the first one (as
  // before) let the stack read past that buffer's end (i469: a data abort in m_copydata reading across a page).
  enum : size_t { Align = 2 };
  const uint64_t began = rx_now();
  mbuf_t m = allocate_rx(length + Align);
  if (!m && gRxHead) {
    // Hand already received packets to the input thread before retrying once.
    flush_rx(); gRxAllocRetries++; m = allocate_rx(length + Align);
  }
  if (!m) { gRxNoBuffer++; return; }
  const uint64_t allocated = rx_now();
  if (length > gRxLongest) gRxLongest = static_cast<uint32_t>(length);
  if (mbuf_next(m)) gRxChains++;
  size_t done = 0; bool first = true;
  for (mbuf_t n = m; n; n = mbuf_next(n)) {
    size_t room = mbuf_maxlen(n) - mbuf_leadingspace(n);
    if (first) { if (room < Align + 14) break; mbuf_setdata(n, static_cast<uint8_t *>(mbuf_datastart(n)) + mbuf_leadingspace(n) + Align, 0); room -= Align; }
    const size_t take = length - done < room ? length - done : room;
    if (reader(context, done, mbuf_data(n), take)) { done = 0; break; }
    mbuf_setlen(n, take); done += take; first = false;
  }
  if (done != length) { gRxNoBuffer++; mbuf_freem(m); return; }
  gRxTime.alloc += allocated - began; gRxTime.copy += rx_now() - allocated;
  // Classify and inspect headers from the cached mbuf copy. The first buffer holds the whole frame unless it took a chain.
  const uint8_t *frame = static_cast<const uint8_t *>(mbuf_data(m)); const size_t held = mbuf_len(m);
  note_frame(frame, held, false);
  if (gRxProfile) note_order(frame, held);
  mbuf_pkthdr_setlen(m, length); mbuf_pkthdr_setrcvif(m, gIf);
  apply_rx_csum(m, frame, held, length, csum_flags);
  // Deliver inbound Ethernet frames to /dev/bpf before stripping the 14-byte header: ifnet_input() does not call
  // bpf_tap_in(), and macOS IPConfiguration's arp_client_detect() reads router ARP replies through /dev/bpf (without
  // this tap, RouterARPTimedOut stalls IPv4 publish and status-bar Wi-Fi sync for 60 s). Lock-free early return when idle.
  bpf_tap_in(gIf, DLT_EN10MB, m, nullptr, 0);
  mbuf_pkthdr_setheader(m, mbuf_data(m)); mbuf_adj(m, 14);   // the stack wants the Ethernet header apart from the payload
  mbuf_setnextpkt(m, nullptr);
  if (gRxTail) mbuf_setnextpkt(gRxTail, m); else gRxHead = m;
  gRxTail = m; gRxPendingPackets++; gRxPendingBytes += static_cast<uint32_t>(length);
  if (gRxPendingPackets >= 128) flush_rx();
}
void on_rx_packet(void *context, size_t length, nw_packet_reader reader) { on_rx_packet_ex(context, length, reader, 0u); }
int flat_read(void *context, size_t offset, void *destination, size_t length) { memcpy(destination, static_cast<uint8_t *>(context) + offset, length); return 0; }
void on_rx(const uint8_t *eth, size_t length) { on_rx_packet_ex(const_cast<uint8_t *>(eth), length, flat_read, 0u); }
const struct nw_wifi_events gEvents = { on_scan_done, on_connect_done, on_link_lost, on_rx, flush_rx, on_rx_packet, on_link_update, on_rx_packet_ex,
                                        on_scan_cache_updated };

// ---- the interface ----
#endif
int mbuf_read(void *context, size_t offset, void *destination, size_t length) { return mbuf_copydata(static_cast<mbuf_t>(context), offset, length, destination); }
void mbuf_release(void *context) { mbuf_freem(static_cast<mbuf_t>(context)); }
// nw_wifi_tx_packet() returns Linux negative errnos (-ENOMEM=-12, -EINVAL=-22, -ENOBUFS=-105);
// map explicitly to Darwin errno_t so XNU never sees Linux ABI numbers (and -INT_MIN cannot overflow).
errno_t wifi_tx_errno(int result) {
  switch (result) {
    case -12: return ENOMEM;
    case -22: return EINVAL;
    case -105: return ENOBUFS;
    default: return ENOBUFS;
  }
}
errno_t if_output(ifnet_t ifp, mbuf_t m) {
  size_t length = mbuf_pkthdr_len(m);
  errno_t error = EINVAL;
  if (length >= 14 && length <= 2000) {
    // The frame's kind, read in place when its first buffer holds all of it (an acknowledgement does).
    if (mbuf_len(m) >= length) note_frame(static_cast<const uint8_t *>(mbuf_data(m)), length, true);
    else note_packet(m, length, mbuf_read, true);
#if !(defined(SHENG_WIFI_ETHERNET) && SHENG_WIFI_ETHERNET)
    // On macOS (SHENG_WIFI_ETHERNET), IONetworkInterface::dequeueOutputPackets already invokes feedPacketOutputTap
    // before ShengEthernet::outputPacket(); tap outbound frames here only on raw ifnet builds (iPadOS) before handing
    // ownership of m to nw_wifi_tx_packet().
    if (ifp) bpf_tap_out(ifp, DLT_EN10MB, m, nullptr, 0);
#endif
    uint32_t csumFlags = 0;
    if (gHwCsum) {
      mbuf_csum_request_flags_t req = 0;
      uint32_t val = 0;
      mbuf_get_csum_requested(m, &req, &val);
      if (req & MBUF_CSUM_REQ_TCP) csumFlags |= NW_CSUM_TX_TCP4;
      if (req & MBUF_CSUM_REQ_UDP) csumFlags |= NW_CSUM_TX_UDP4;
      if (req & MBUF_CSUM_REQ_TCPIPV6) csumFlags |= NW_CSUM_TX_TCP6;
      if (req & MBUF_CSUM_REQ_UDPIPV6) csumFlags |= NW_CSUM_TX_UDP6;
    }
    // A refused frame is counted (the traffic line shows the count); the first ones are also written out.
    int wakeNeeded = 0;
    int result = nw_wifi_tx_packet_ex(m, length, mbuf_read, mbuf_release, csumFlags, &wakeNeeded);
    if (result) {
      if (gTxRefused++ < 8) log(6, "wifi-net: a frame was dropped (queue full)");
      error = wifi_tx_errno(result);
    } else {
      if (ifp) ifnet_stat_increment_out(ifp, 1, static_cast<uint32_t>(length), 0);
      if (wakeNeeded) sheng_wifi_wake();
      return 0;
    }
  }
  mbuf_freem(m);
  if (ifp) ifnet_stat_increment_out(ifp, 0, 0, 1);
  return error;
}
#ifndef SHENG_WIFI_TX_HOST_TEST
void if_event_stub(ifnet_t, const struct kev_msg *) {}
#if SHENG_WIFI_ETHERNET
int ethernet_output(mbuf_t m) { return if_output(gIf, m); }
#endif

// ---- Apple80211 ----
void fill_channel(channel &c, uint32_t mhz, uint8_t bw_code = NW_BW_UNKNOWN) {
  c.version = 1;
  c.channel = sheng_wifi_channel_number(mhz);
  c.flags = sheng_wifi_channel_flags(mhz, bw_code);
}
// The time the network was heard goes out with the record: now on the clock that counts sleep, less the age (WifiScanResult.h).
void fill_result(scan_result &r, const nw_bss_info &b, uint32_t requestBytes) {
  memset(&r, 0, sizeof r); r.version = 1; fill_channel(r.ch, b.freq_mhz); r.noise_known = 1; r.noise = -95; r.rssi = b.signal_dbm;
  r.snr = b.signal_dbm > -95 ? b.signal_dbm + 95 : 0;
  r.beacon_interval = b.beacon_int; r.capability = b.caps; memcpy(r.bssid, b.bssid, 6);
  r.ssid_length = b.ssid_len <= sizeof r.ssid ? b.ssid_len : 0;
  memcpy(r.ssid, b.ssid, r.ssid_length);
  const size_t held = b.ie_len < sizeof b.ie ? b.ie_len : sizeof b.ie;
  const size_t room = sheng_wifi_scan_elements_room(requestBytes);
  const auto metadata = sheng_wifi_scan_inspect(b.caps, b.ie, held, &r);
  if (metadata.protected_bss) r.capability |= 0x10;
  const size_t complete = held <= room ? metadata.complete : sheng_wifi_scan_inspect(b.caps, b.ie, room, nullptr).complete;
  uint64_t now = 0; absolutetime_to_nanoseconds(mach_continuous_time(), &now);
  sheng_wifi_scan_result_stamp(&r, b.ie, complete, b.age_ms, now, requestBytes);
}
int copy_out(const apple80211req &rq, const void *src, size_t size) {
  if (rq.req_len == 0 || !rq.req_data) return EINVAL;
  const size_t n = rq.req_len < size ? rq.req_len : size;
  if (rq.req_kernel) { memcpy(reinterpret_cast<void *>(rq.req_data), src, n); return 0; }
  return copyout(src, rq.req_data, n);
}
int answer_channels(const apple80211req &rq, bool detailed) {
  if (!rq.req_data || !rq.req_len) return EINVAL;
  if (detailed && (!SHENG_WIFI_ETHERNET || rq.req_len < sizeof(sheng_wifi_channel_info))) {
    // A short reply must not claim entries in arrays outside the caller's buffer.
    const uint32_t header[4] = {1, 0, 0, 0};
    return copy_out(rq, header, sizeof header);
  }
  struct Reply {
    union { sheng_wifi_channel_info info; channels_list list; };
    nw_wifi_channel channels[NW_WIFI_CHANNELS_MAX];
  };
  static_assert(NW_WIFI_CHANNELS_MAX <= 400, "channel snapshot fits both lists");
  Reply *reply = static_cast<Reply *>(IOMallocData(sizeof(Reply)));
  if (!reply) return ENOMEM;
  memset(reply, 0, sizeof *reply);
  if (detailed) reply->info.version = 1;
  else reply->list.version = 1;
  const size_t capacity = rq.req_len >= 8 ? (rq.req_len - 8) / sizeof(channel) : 0;
  const int n = SHENG_WIFI_ETHERNET ? nw_wifi_channels_get(reply->channels, NW_WIFI_CHANNELS_MAX, nullptr) : 0;
  for (int i = 0; i < n && i < NW_WIFI_CHANNELS_MAX; ++i) {
    const nw_wifi_channel &c = reply->channels[i];
    const uint32_t flags = sheng_wifi_primary_flags(&c);
    if (!flags) continue;
    if (detailed) sheng_wifi_channel_info_append(&reply->info, &c, flags);
    else if (reply->list.count < capacity)
      reply->list.list[reply->list.count++] = {1, sheng_wifi_channel_number(c.freq_mhz), flags};
  }
  // Keep the existing basic list until the module has a regulatory snapshot.
  // A present but fully disabled snapshot is authoritative.
  if (!n && !detailed) {
    const uint16_t *known = nullptr;
    const size_t count = sheng_wifi_supported_frequencies(&known);
    for (size_t i = 0; i < count && i < capacity; ++i) {
      channel &entry = reply->list.list[reply->list.count++];
      fill_channel(entry, known[i]);
      if (!SHENG_WIFI_ETHERNET || known[i] < 5260 || known[i] > 5720) entry.flags |= SHENG_APPLE80211_C_FLAG_ACTIVE;
    }
  }
  const int error = detailed ? copy_out(rq, &reply->info, sizeof reply->info) : copy_out(rq, &reply->list, sizeof reply->list);
  IOFreeData(reply, sizeof *reply);
  return error;
}
// A scalar GET uses req_val, a four-byte IO80211 value, or {version, value}.
int answer_value(apple80211req &rq, uint32_t value) {
  if (rq.req_len == 0 || !rq.req_data) { rq.req_val = static_cast<int32_t>(value); return 0; }
#if SHENG_WIFI_ETHERNET
  if (rq.req_len == sizeof value) return copy_out(rq, &value, sizeof value);
#endif
  const uint32_t w[2] = { 1, value }; return copy_out(rq, w, sizeof w);
}
// The raw bytes, their length in req_len.
int answer_bytes(apple80211req &rq, const void *src, uint32_t size) {
  if (!rq.req_data) return EINVAL;
  const uint32_t n = rq.req_len < size ? rq.req_len : size; rq.req_len = size;
  // A request the kernel made (the user client's) carries a kernel buffer: copyout refuses it with EFAULT.
  if (rq.req_kernel) { memcpy(reinterpret_cast<void *>(rq.req_data), src, n); return 0; }
  return copyout(src, rq.req_data, n);
}
int copy_in(const apple80211req &rq, void *dst, size_t size) {
  if (!rq.req_data) return EINVAL;
  memset(dst, 0, size);
  const size_t n = rq.req_len < size ? rq.req_len : size;
  if (rq.req_kernel) { memcpy(dst, reinterpret_cast<const void *>(rq.req_data), n); return 0; }
  return copyin(rq.req_data, dst, n);
}
// Credentials only travel to the station. Clear temporary copies on every exit.
void clear_join_bytes(void *data, size_t bytes) {
  volatile uint8_t *p = static_cast<volatile uint8_t *>(data);
  while (bytes--) *p++ = 0;
}
int copy_association(const apple80211req &rq, assoc_parameters &out, bool &explicitOpen, uint32_t &enterprise) {
  enterprise = 0;
  // Select only an observed wire layout, never infer it from credential contents.
  if (rq.req_len != sizeof(assoc_request) && rq.req_len != sizeof(assoc_request27)) {
    log(4, "wifi-net: unsupported association layout: %u bytes", rq.req_len);
    return EINVAL;
  }
  union { assoc_request legacy; assoc_request27 current; } wire;
  int error = copy_in(rq, &wire, sizeof wire);
  if (!error) {
    const bool modern = rq.req_len == sizeof(assoc_request27);
    const uint32_t version = modern ? wire.current.version : wire.legacy.version;
    const uint32_t lower = modern ? wire.current.auth_lower : wire.legacy.auth_lower;
    const uint32_t upper = modern ? wire.current.auth_upper : wire.legacy.auth_upper;
    const assoc_parameters &network = modern ? wire.current.network : wire.legacy.network;
    // 26C5035r Associate2 can leave the wrapper version zero. Accept only
    // the complete open-system form. The legacy and iPadOS layouts stay at v1.
    const bool openWrapper = SHENG_WIFI_ETHERNET && modern && version == 0 && lower == 1 &&
                             !upper && !network.key_length && !network.key_cipher;
    if (version != 1 && !openWrapper) {
      log(4, "wifi-net: join refused: unsupported association version");
      error = EINVAL;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    } else if (gEnterpriseEnabled && modern && lower == 1 && sheng_enterprise_type(upper) &&
               !network.key_length && !network.key_cipher) {
      out = network;
      enterprise = upper;
#endif
    } else if (upper & (0x0004u | 0x0800u)) {
      // 802.1X / 802.1X-SHA256 must never become key_mgmt=NONE or a PSK.
      log(4, "wifi-net: join refused: 802.1X unsupported");
      error = EOPNOTSUPP;
    } else if (!network.key_length && (upper || lower > 1 || network.key_cipher)) {
      log(4, "wifi-net: join refused: protected request without supported credentials");
      error = EOPNOTSUPP;
    } else {
      out = network;
      explicitOpen = lower == 1 && !upper && !network.key_length && !network.key_cipher;
    }
  }
  clear_join_bytes(&wire, sizeof wire);
  return error;
}
// A requested BSSID remains authoritative. Otherwise keep the peer choice
// with the supplicant, including when a stale AP is stronger than the live ones.
int select_open_candidate(const assoc_parameters &a, bool fixed, bool explicitOpen) {
  int best = -200;
  unsigned open = 0, transition = 0, protectedCount = 0, owe = 0, channelNumber = 0;
  for (int i = 0, n = nw_wifi_bss_count(); i < n; ++i) {
    nw_bss_info b;
    if (nw_wifi_bss_get(i, &b) || b.ssid_len != a.ssid_length || memcmp(b.ssid, a.ssid, b.ssid_len) ||
        (fixed && memcmp(b.bssid, a.bssid, 6))) continue;
    const bool fresh = b.age_ms < SHENG_WIFI_RESCAN_MS;
    const auto m = sheng_wifi_scan_inspect(b.caps, b.ie, b.ie_len < sizeof b.ie ? b.ie_len : sizeof b.ie, nullptr);
    if ((fresh || fixed) && m.protected_bss) {
      ++protectedCount;
      if (m.owe) ++owe;
    }
    if (!sheng_wifi_join_open_bss(&b, b.age_ms)) continue;
    ++open;
    if (m.transition) ++transition;
    if (b.signal_dbm > best) {
      best = b.signal_dbm;
      channelNumber = sheng_wifi_channel_number(b.freq_mhz);
    }
  }
  // No scan entry still permits a directed scan for a hidden network.
  // Never turn a known protected BSS, including the OWE side, into NONE.
  const bool refuse = protectedCount && (fixed || !open || !explicitOpen);
  sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinCandidate, open, protectedCount,
                          channelNumber, refuse ? 3u : fixed ? 1u : 0u);
  log(6, "wifi-net: open candidates: open=%u transition=%u protected=%u owe=%u selected=%s channel=%u",
      open, transition, protectedCount, owe, refuse ? "refused" : fixed ? "fixed" : "any",
      channelNumber);
  if (refuse) return EOPNOTSUPP;
  return 0;
}
// The regulatory country as the access points announce it (802.11d: the Country element, id 7, of the strongest network that has one),
// falling back to the firmware/wiphy regulatory alpha2 when set, else "XX".
void country(char cc[3]) {
  cc[0] = 'X'; cc[1] = 'X'; cc[2] = 0; int best = -200; nw_bss_info b;
  for (int i = 0, n = nw_wifi_bss_count(); i < n; ++i) {
    if (nw_wifi_bss_get(i, &b) || b.signal_dbm <= best) continue;
    for (unsigned o = 0; o + 2 <= b.ie_len && o + 2 + b.ie[o + 1] <= b.ie_len; o += 2 + b.ie[o + 1])
      if (b.ie[o] == 7 && b.ie[o + 1] >= 2 && b.ie[o + 2] >= 'A' && b.ie[o + 2] <= 'Z' && b.ie[o + 3] >= 'A' && b.ie[o + 3] <= 'Z') {
        cc[0] = static_cast<char>(b.ie[o + 2]); cc[1] = static_cast<char>(b.ie[o + 3]); best = b.signal_dbm; break; }
  }
  if (best == -200) {
    char fw[3] = { 'X', 'X', 0 };
    nw_wifi_country_get(fw);
    if (fw[0] >= 'A' && fw[0] <= 'Z' && fw[1] >= 'A' && fw[1] <= 'Z') { cc[0] = fw[0]; cc[1] = fw[1]; }
  }
}
uint32_t effective_power_save() {
  const uint32_t req = __atomic_load_n(&gPowerSaveMode, __ATOMIC_ACQUIRE);
  if (req != 0u) return req;
  return sheng_power_read_mode() == SHENG_PM_LOW_POWER ? 1u : 0u;
}

// Coalesce at the board. A second station submission could start a new scan
// between the worker retiring its first request and calling on_scan_done.
bool scan_covers_locked(const uint8_t *ssid, uint32_t length, const uint32_t *mhz, uint32_t count) {
  if (length != gScan.length || (length && memcmp(ssid, gScan.ssid, length))) return false;
  if (!gScan.count) return true;
  if (!count) return false;
  for (uint32_t i = 0; i < count; ++i) {
    uint32_t j = 0;
    while (j < gScan.count && gScan.mhz[j] != mhz[i]) ++j;
    if (j == gScan.count) return false;
  }
  return true;
}
int start_scan(uint32_t type, const uint8_t *ssid, uint32_t length, const uint32_t *mhz, uint32_t count) {
  nw_wifi_status current; nw_wifi_status_get(&current);
  const bool teardown = nw_wifi_teardown_pending();
  const bool held = nw_wifi_bss_count() > 0;
  const uint64_t now = continuous_ms();
  const uint64_t completedNs = sheng_wifi_completed_step_ns();
  const sheng_wifi_link link = current.state == NW_STA_UP ? ShengWifiLinkUp : current.state >= NW_STA_AUTH ? ShengWifiLinkJoining : ShengWifiLinkNone;
  const uint32_t mode = effective_power_save();
  const bool save = mode == 1u || mode == 2u || sheng_power_read_mode() == SHENG_PM_LOW_POWER;
  uintptr_t ticket = 0;
  {
    ScanGuard guard;
    if (!powered() || gSleepRadioOff || gRadio.sleepLevel) return ENETDOWN;
    if (teardown || link_suppressed()) return EBUSY;
    // The framework reads a type-3 request immediately, without waiting for an event.
    if (type == kScanTypeCached && held) { gScanCursor = 0; gResultsShown = 24; return 0; }
    if (gScan.issuing || gScan.phase == ScanPhase::Posting ||
        __atomic_load_n(&gWaitHardware, __ATOMIC_ACQUIRE)) return EBUSY;
    // A connected scan stays NW_STA_UP, even immediately before scan_done.
    // Retire an orphan only after a full station step past the timeout has
    // returned, including its callbacks. Wall time alone cannot prove that.
    if (gScan.phase != ScanPhase::Idle && completedNs >= gScan.deadlineNs && current.state != NW_STA_SCANNING)
      gScan.phase = ScanPhase::Idle;
    if (gScan.phase == ScanPhase::Aborted || gScan.phase == ScanPhase::Draining) return EBUSY;
    if (link != ShengWifiLinkUp) gLinkUpMs = 0; else if (!gLinkUpMs) gLinkUpMs = now;
    const uint64_t linkMs = now >= gLinkUpMs ? now - gLinkUpMs : 0;
    const bool throttle = link == ShengWifiLinkUp && held && save && gLastPsScanMs &&
                          now >= gLastPsScanMs && now - gLastPsScanMs < 60000u;
    // A directed probe may bypass a wildcard cache after the join and DHCP window.
    const bool directed = length && link == ShengWifiLinkUp && linkMs >= SHENG_WIFI_LINK_SETTLE_MS;
    // The supplicant owns its first scan while a join is pending. An empty
    // UI cache cannot authorize a competing full-band scan in this window.
    const bool cached = __atomic_load_n(&gJoinPending, __ATOMIC_ACQUIRE) ||
                        (!directed && (throttle || !sheng_wifi_scan_on_air(&gAir, link, linkMs, held, mhz, count, now)));
    if (cached && !held) return EBUSY;
    if (gScan.phase == ScanPhase::Radio) return cached || scan_covers_locked(ssid, length, mhz, count) ? 0 : EBUSY;
    if (cached && gScan.ticket) return 0;
    gScanCursor = 0; gResultsShown = link == ShengWifiLinkNone ? 0 : 24;
    gScan.issuing = true;
    gScan.success = false;
    if (cached) {
      if (!++gScan.sequence) ++gScan.sequence;
      ticket = gScan.ticket = gScan.sequence;
    } else {
      gScan.phase = ScanPhase::Radio;
      gScan.count = count;
      if (count) memcpy(gScan.mhz, mhz, count * sizeof(uint32_t));
      gScan.length = length;
      if (length) memcpy(gScan.ssid, ssid, length);
    }
  }
  // Only one caller can arm the shared timer or submit to the station. The
  // worker may complete before the station call returns.
  if (ticket) {
    if (!gScan.timer) gScan.timer = thread_call_allocate(cached_scan_done, nullptr);
    if (gScan.timer) {
      uint64_t at;
      clock_interval_to_deadline(2000, kMillisecondScale, &at);
      thread_call_enter1_delayed(gScan.timer, reinterpret_cast<thread_call_param_t>(ticket), at);
    }
    ScanGuard guard;
    gScan.issuing = false;
    if (!gScan.timer) { gScan.ticket = 0; return ENOMEM; }
    return 0;
  }
  const int error = nw_wifi_scan_frequencies(length ? ssid : nullptr, length, count ? mhz : nullptr, count);
  uint64_t deadline, deadlineNs;
  clock_interval_to_deadline(21000, kMillisecondScale, &deadline);
  absolutetime_to_nanoseconds(deadline, &deadlineNs);
  bool finishCache = false;
  {
    ScanGuard guard;
    gScan.issuing = false;
    gScan.deadlineNs = deadlineNs;
    // A radio reservation suppresses the previous timer. If the station
    // refused it, complete that accepted cache request unless it was cancelled.
    if (error) {
      finishCache = gScan.ticket && can_notify_scan_locked();
      gScan.phase = finishCache ? ScanPhase::Posting : ScanPhase::Idle;
    }
    gScan.ticket = 0;
  }
  if (finishCache) publish_scan_event(kEvScanDone);
  if (error) return ENETDOWN;
  sheng_wifi_wake();
  return 0;
}

#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
int enterprise_peer(assoc_parameters &a, bool fixed, uint32_t upper) {
  int best = -200;
  uint8_t peer[6] = {};
  for (int i=0, n=nw_wifi_bss_count(); i<n; ++i) {
    nw_bss_info b;
    if (nw_wifi_bss_get(i,&b) || (fixed && memcmp(b.bssid,a.bssid,6)) ||
        !sheng_enterprise_bss(&b,a.ssid,a.ssid_length,upper) || b.signal_dbm<=best) continue;
    best=b.signal_dbm;
    memcpy(peer,b.bssid,6);
  }
  if (best==-200) return ENOENT;
  memcpy(a.bssid,peer,6);
  return 0;
}

// Only a successful, complete identity read by a current system EAP client
// can bind it to this association. A generic state query is insufficient.
void enterprise_observed(const nw_wifi_status &st, uint64_t session) {
  if (!session || st.state!=NW_STA_KEYS) return;
  const uint64_t caller=sheng_wifi_eap_caller();
  if (!caller || nw_wifi_external_eap_session()!=session) return;
  ScanGuard guard;
  if (gEnterprise.session==session && gEnterprise.associated && !gEnterprise.authorized &&
      !memcmp(st.bssid,gEnterprise.peer,6) && !gEnterprise.observer) gEnterprise.observer=caller;
}

int enterprise_update(const apple80211req &rq, const nw_wifi_status &st) {
  const auto attempt = current_enterprise();
  // Preserve the non-enterprise binder, but reject stray OS EAP records.
  if (!attempt.session) return rq.req_len == ShengEapRecordSize && sheng_wifi_eap_caller() ? ENOTCONN : 0;
  if (!attempt.associated || rq.req_len != ShengEapRecordSize || !rq.req_data ||
      memcmp(st.bssid,attempt.peer,6) || nw_wifi_external_eap_session()!=attempt.session) return EINVAL;
  const uint64_t caller = sheng_wifi_eap_caller();
  if (!caller || caller != attempt.observer) return EPERM;
  struct Record {
    uint32_t version, bytes, cipher, index;
    uint8_t pmk[ShengEapKeySize];
    ~Record() { clear_join_bytes(this, sizeof *this); }
  } record{};
  static_assert(sizeof record == ShengEapHeaderSize + ShengEapKeySize, "read only the supported prefix");
  if (copy_in(rq,&record,sizeof record)) return EFAULT;
  if (record.version != 1 || record.index || record.cipher != 9 || (record.bytes != 64 && record.bytes)) return EINVAL;
  if (!record.bytes) {
    if (current_enterprise().session != attempt.session) return ENOTCONN;
    disconnect_user();
    return 0;
  }
  if (attempt.authorized || st.state != NW_STA_KEYS) return ENOTCONN;
  if (nw_wifi_set_pmk(record.pmk,sizeof record.pmk,attempt.peer,attempt.session)) return EIO;
  sheng_wifi_wake();
  return 0;
}
#endif
int map_state(unsigned s) { switch (s) { case NW_STA_SCANNING: return 1; case NW_STA_AUTH: return 2; case NW_STA_ASSOC: case NW_STA_KEYS: return 3; case NW_STA_UP: return 4; default: return 0; } }

int apple80211(bool set, apple80211req &rq) {
  const int type = rq.req_type;
  bool claim = set && type == kAssociate;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  claim = claim || (set && gEnterpriseEnabled && type == kCipherKey);
#endif
  ProfileChange change(claim);
  if (claim && !change.acquired) return EBUSY;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  // The IOKit transport must wait for its output descriptor to finish.
  const bool identify = !set && !rq.req_kernel && gEnterpriseEnabled && (type==kAuthType || type==kSsid || type==kBssid);
  const uint64_t observed = identify ? current_enterprise().session : 0;
#endif
  nw_wifi_status st; visible_status(st);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  if (set && type==kCipherKey && gEnterpriseEnabled) return enterprise_update(rq,st);
#endif
  if (!set && (type == kChannelsInfo || type == kSupportedChannels || type == kHwSupportedChannels))
    return answer_channels(rq, type == kChannelsInfo);
  // Keep the scan request and response scratch buffers off the kernel stack.
  union Out { uint8_t raw[5120]; scan_result res; };
  Out *outp = static_cast<Out *>(IOMallocData(sizeof(Out)));
  if (!outp) return ENOMEM;
  memset(outp, 0, sizeof(Out));
  struct Free { Out *p; ~Free() { IOFreeData(p, sizeof(Out)); } } freeOut{outp};
  Out &out = *outp;
  uint32_t *w = reinterpret_cast<uint32_t *>(out.raw);
  if (set) {
    switch (type) {
    case kPower: {
      // Short copy_in buffers are zero-filled. Require the actual power word.
      if (rq.req_len < 3 * sizeof(uint32_t)) return EINVAL;
      uint32_t in[6]; if (copy_in(rq, in, sizeof in)) return EFAULT;
      const bool next = in[2] != 0;
      {
        ScanGuard guard;
        if (gRadio.busy || (next && gSleepRadioOff)) return EBUSY;
        gRadio.busy = true;
      }
      gUserJoin = true;
      nw_wifi_status raw; nw_wifi_status_get(&raw);
      bool apply;
      {
        ScanGuard guard;
        // An explicit off during sleep prevents automatic power-on at wake.
        apply = !gSleepRadioOff && (next != powered() || (next && raw.state == NW_STA_OFF));
        __atomic_store_n(&gPower, next, __ATOMIC_RELEASE);
        if (!next) reset_scans_locked();
      }
      if (apply) {
        log(6, "wifi-net: power set %u", in[2]);
        if (!next) disconnect_user();
        nw_wifi_power(next);
        if (sheng_wifi_awdl_radio_power) sheng_wifi_awdl_radio_power(next ? 1 : 0);
        sheng_wifi_wake();
      }
      post_event(kEvPowerChanged, nullptr, 0);
      gRadio.finish();
      return 0; }
    case kScanReq: case kScanReqMultiple: {
      if (!powered()) return ENETDOWN;
      // The channels asked for go with it (WifiScan.h sheng_wifi_scan_frequencies): every band took longer than the scan is waited for.
      uint32_t ssidLength = 0, scanType = 0, frequencies = 0, mhz[SHENG_WIFI_SCAN_FREQUENCIES]; const uint8_t *ssid = nullptr;
      if (type == kScanReq) {
        const uint32_t copied = SHENG_WIFI_SCAN_ONE_CHANNELS + SHENG_WIFI_SCAN_CHANNELS_READ * SHENG_WIFI_SCAN_CHANNEL_ENTRY;
        if (copy_in(rq, out.raw, copied)) return EFAULT;
        memcpy(&ssidLength, out.raw + 16, 4); ssid = out.raw + 20; memcpy(&scanType, out.raw + 0x34, 4);
        if (ssidLength > 32 || (ssidLength && rq.req_len < 20 + ssidLength)) return EINVAL;
        frequencies = sheng_wifi_scan_frequencies(out.raw, rq.req_len < copied ? rq.req_len : copied, SHENG_WIFI_SCAN_ONE_CHANNEL_COUNT,
                                                  SHENG_WIFI_SCAN_ONE_CHANNELS, mhz);
      } else {
        // Names the networks (WifiScan.h): what airportd sends for a saved network it counts as hidden. The names stay in out.raw,
        // behind the channels read.
        const uint32_t copied = SHENG_WIFI_SCAN_MULTIPLE_CHANNELS + SHENG_WIFI_SCAN_CHANNELS_READ * SHENG_WIFI_SCAN_CHANNEL_ENTRY;
        static_assert(0x900 >= SHENG_WIFI_SCAN_MULTIPLE_CHANNELS + SHENG_WIFI_SCAN_CHANNELS_READ * SHENG_WIFI_SCAN_CHANNEL_ENTRY &&
                      0x900 + sizeof(sheng_wifi_scan_multiple) <= sizeof(Out), "parsed names fit behind the request");
        if (copy_in(rq, out.raw, copied)) return EFAULT;
        sheng_wifi_scan_multiple *names = reinterpret_cast<sheng_wifi_scan_multiple *>(out.raw + 0x900);
        const uint32_t held = rq.req_len < copied ? rq.req_len : copied;
        const int bad = sheng_wifi_scan_multiple_parse(out.raw, held, names);
        if (!bad) frequencies = sheng_wifi_scan_frequencies(out.raw, held, SHENG_WIFI_SCAN_MULTIPLE_CHANNEL_COUNT, SHENG_WIFI_SCAN_MULTIPLE_CHANNELS, mhz);
        if (bad) return EINVAL;
        scanType = names->scan_type; sheng_wifi_scan_multiple_target(names, &ssid, &ssidLength);
      }
      static unsigned said;
      if (__atomic_fetch_add(&said, 1u, __ATOMIC_RELAXED) < 16)
        log(6, "wifi-net: scan request: scan type %u, ssid length %u, %d networks held", scanType, ssidLength, nw_wifi_bss_count());
      return start_scan(scanType, ssid, ssidLength, mhz, frequencies); }
    case kAssociate: {
      assoc_parameters a{};
      struct Clear { void *data; size_t size; ~Clear() { clear_join_bytes(data, size); } } clear{&a, sizeof a};
      bool explicitOpen = false;
      uint32_t enterprise = 0;
      int error = copy_association(rq, a, explicitOpen, enterprise); if (error) return error;
      if (!a.ssid_length || a.ssid_length > 32 || a.key_length > 64) return EINVAL;
      // The station accepts open networks, WPA passphrases and a 32-byte PMK.
      // Do not silently interpret an unknown cipher as a password or an open network.
      if (a.key_length && !((a.key_cipher == 6 && a.key_length == 32) ||
                            (a.key_cipher == 10 && a.key_length >= 8 && a.key_length <= 63))) return EINVAL;
      const bool hasKey = a.key_length != 0;
      // The station takes null for any AP. Passing an all-ones wildcard as
      // a specific AP makes the supplicant reject it as a multicast address.
      static const uint8_t broadcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
      if (!hasKey && !memcmp(a.bssid, broadcast, sizeof broadcast)) memset(a.bssid, 0, sizeof a.bssid);
      if (a.bssid[0] & 1) return EINVAL;
      bool hasBssid = (a.bssid[0] | a.bssid[1] | a.bssid[2] | a.bssid[3] | a.bssid[4] | a.bssid[5]) != 0;
      if (int error = change.check()) return error;
      if (enterprise) {
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
        error = enterprise_peer(a,hasBssid,enterprise);
        if (error) return error;
        hasBssid=true;
#else
        return EOPNOTSUPP;
#endif
      } else if (!hasKey) {
        error = select_open_candidate(a, hasBssid, explicitOpen);
        if (error) return error;
      }
      // Consult the physical snapshot too: a just-requested disconnect may not
      // have drained yet, even though getters already report the link as down.
      nw_wifi_status current; nw_wifi_status_get(&current);
      if (int error = change.check()) return error;
      if (current.state >= NW_STA_AUTH) {
        // A matching name does not authenticate the supplied credential.
        // Each explicit request must obtain its own authorization result.
        log(6, "wifi-net: switching network: draining state %u", current.state);
        if (int error = disconnect_user(&change)) return error;
        if (int error = wait_teardown(change)) return error;
      } else if (nw_wifi_teardown_pending()) {
        // A preceding kDisassociate or radio transition has not yet drained on the worker.
        log(6, "wifi-net: waiting for pending teardown before join");
        if (int error = wait_teardown(change)) return error;
      }
      char pass[65] = {};
      Clear clearPass{pass, sizeof pass};
      if (hasKey) memcpy(pass, a.key, a.key_length);
      // cipher 6: the daemon already derived the pairwise master key (32 bytes); the module takes it as 64 hex digits
      unsigned keyLength = a.key_length;
      if (hasKey && a.key_cipher == 6 && a.key_length == 32) { static const char hex[] = "0123456789abcdef"; for (int i = 0; i < 32; i++) { pass[2 * i] = hex[a.key[i] >> 4]; pass[2 * i + 1] = hex[a.key[i] & 15]; } keyLength = 64; }
      log(6, "wifi-net: join: layout %u, profile %s, bssid given %d", rq.req_len, enterprise ? "enterprise" : hasKey ? "personal" : "open", hasBssid);
      const uint64_t started = continuous_ms();
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
      uint64_t session;
#endif
      {
        ScanGuard guard;
        if (int error = change.check_locked()) return error;
        gAssocResult = kAssocPending; gAssocModern = rq.req_len == sizeof(assoc_request27);
        gUserJoin = true; gKeyed = hasKey || enterprise;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
        session = select_enterprise_locked(enterprise, a.bssid);
#endif
        suppress_link(false);
        __atomic_store_n(&gJoinStartedMs, started, __ATOMIC_RELEASE);
        __atomic_store_n(&gJoinPending, true, __ATOMIC_RELEASE);
      }
      sheng_join_record_event(&native_wifi_joins, started, JoinRequest, rq.req_len, enterprise ? 2u : hasKey, hasBssid, 0);
      int r;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
      if (session) {
        r = nw_wifi_connect_enterprise(a.ssid, a.ssid_length, a.bssid, session, enterprise);
        if (r) cancel_enterprise(session);
      } else
#endif
      r = nw_wifi_connect(a.ssid, a.ssid_length, hasBssid ? a.bssid : nullptr, hasKey ? pass : nullptr, hasKey ? keyLength : 0);
      // A leave can race the unlocked station call and be queued just before
      // it. Restore that teardown without posting a second link-down event.
      // This profile still owns the slot, so no newer JOIN can be affected.
      bool cancelled;
      {
        ScanGuard guard;
        cancelled = change.generation != gProfile.generation;
        if (!cancelled && r) {
          gAssocResult = kAssocFailed;
          __atomic_store_n(&gJoinPending, false, __ATOMIC_RELEASE);
        }
      }
      if (cancelled) {
        if (!r) {
          nw_wifi_status after; nw_wifi_status_get(&after);
          if (after.state >= NW_STA_AUTH) { nw_wifi_disconnect(); sheng_wifi_wake(); }
        }
        return ECANCELED;
      }
      if (!r) sheng_wifi_wake();
      return r ? EINVAL : 0; }
    case kDisassociate: case kDeauth: log(6, "wifi-net: leave"); disconnect_user(); return 0;
    case kPowerSave: {
      // Safe driver-level power-save state (throttles joined background scans & trims idle DMA pool; never powers off PCIe0/WCN).
      uint32_t mode = 0;
      if (rq.req_len >= 8 && rq.req_data) {
        uint32_t v[2] = {};
        if (copy_in(rq, v, sizeof v)) return EFAULT;
        mode = v[1];
      } else if (rq.req_len >= 4 && rq.req_data) {
        if (copy_in(rq, &mode, sizeof mode)) return EFAULT;
      } else {
        mode = static_cast<uint32_t>(rq.req_val);
      }
      if (mode > 7u) return EINVAL;
      const uint32_t prev = __atomic_exchange_n(&gPowerSaveMode, mode, __ATOMIC_ACQ_REL);
      if (mode != 0u && prev == 0u) nw_wifi_buffer_pool_trim();
      log(6, "wifi-net: powersave set %u (pm=%u)", mode, sheng_power_read_mode());
      return 0;
    }
    case kScanCacheClear: { ScanGuard guard; clear_scan_cache_locked(); return 0; }
    case kLocale: case kCountryCode: case kAuthType: case kCipherKey: return 0;
    case kAbortScan: {
      ScanGuard guard;
      gScan.ticket = 0;
      gScan.success = false;
      if (gScan.phase == ScanPhase::Radio) gScan.phase = ScanPhase::Aborted;
      return 0; }   // an on-air scan still reports its end, without refreshing cache age
    case kVirtualIfState: {
      // Verified 26C5035r setVIRTUAL_IF_STATE: 20-byte apple80211_virtual_if_state
      // ({isActive, type, apple80211_channel}) sent by wifip2pd on en0 when awdl0 activates.
      if (rq.req_len != sizeof gVirtualIfState || !rq.req_data) return EINVAL;
      uint32_t vif[5] = {};
      if (copy_in(rq, vif, sizeof vif)) return EFAULT;
      memcpy(gVirtualIfState, vif, sizeof gVirtualIfState);
      return 0;
    }
    case kProtocolCleanupComplete: {
      uint32_t id = 0;
      if (rq.req_len >= sizeof id && rq.req_data) {
        if (copy_in(rq, &id, sizeof id)) return EFAULT;
      } else {
        id = static_cast<uint32_t>(rq.req_val);
      }
      gLastCleanedConnectionId = id;
      return 0;
    }
    default: return EOPNOTSUPP;
    }
  }
  switch (type) {
  case kPower: w[0] = 1; w[1] = 1; w[2] = powered() && st.state != NW_STA_OFF ? 1 : 0; return copy_out(rq, w, 24);
  case kState: return answer_value(rq, static_cast<uint32_t>(powered() ? map_state(st.state) : 0));
  case kOpMode: return answer_value(rq, 1);   // station
  case kAuthType: {
    w[0] = 1; w[1] = 1; w[2] = gKeyed ? 0x10 : 0; w[3] = 0;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    const auto attempt = current_enterprise();
    if (attempt.session) w[2] = attempt.upper;
#endif
    const int rc = copy_out(rq,w,16);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    if (!rc && rq.req_len>=16) enterprise_observed(st,observed);
#endif
    return rc;
  }
  case kPowerSave: return answer_value(rq, effective_power_save());
  case kCardCaps: sheng_wifi_caps_fill(out.raw); return answer_bytes(rq, out.raw, SHENG_WIFI_CAPS_BYTES);   // WifiScan.h
  case kPhyMode: w[0] = 1; w[1] = SHENG_APPLE80211_SUPPORTED_MODES; w[2] = st.state == NW_STA_UP ? sheng_wifi_apple_phy_mode(st.phy_mode, st.freq_mhz) : 0; return copy_out(rq, w, 12);
  case kSsid: case kBssid: {
    if (st.state < NW_STA_ASSOC) return ENOENT;
    const unsigned bytes = type==kSsid ? st.ssid_len : 6u;
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    const bool full = bytes && rq.req_len>=bytes;
#endif
    const int rc = answer_bytes(rq,type==kSsid ? st.ssid : st.bssid,bytes);
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    if (!rc && full) enterprise_observed(st,observed);
#endif
    return rc;
  }
  case kChannel: if (st.state < NW_STA_AUTH) return ENOENT; w[0] = 1; fill_channel(*reinterpret_cast<channel *>(out.raw + 4), st.freq_mhz, st.bw_code); return copy_out(rq, w, 16);
  case kRssi: case kNoise: {   // {version, radios, unit (0: dBm), per chain[4], aggregate, extension per chain[4], its aggregate}
    if (type == kRssi && st.state != NW_STA_UP) return ENOENT;
    const uint32_t v = static_cast<uint32_t>(type == kRssi ? static_cast<int32_t>(st.signal_dbm) : -95);
    w[0] = 1; w[1] = 1; w[2] = 0; for (int i = 3; i < 13; i++) w[i] = v; return copy_out(rq, w, 13 * 4); }
  case kRate: return answer_value(rq, st.state == NW_STA_UP ? st.tx_rate_100kbps / 10 : 0);
  case kMcs: return answer_value(rq, st.state == NW_STA_UP ? st.mcs : 0);
  case kTxPower: return answer_value(rq, 15);
  // {version, minimum, maximum, auto-join threshold} in dBm. Unanswered, the wireless daemon keeps 7 as the threshold and turns down every
  // known network as below the minimum RSSI; -80 is CoreWiFi's own floor for discovering known networks.
  case kRssiBounds: w[0] = 1; w[1] = static_cast<uint32_t>(-100); w[2] = 0; w[3] = static_cast<uint32_t>(-80); return copy_out(rq, w, 16);
  case kDriverVersion: case kHardwareVersion: { const char *v = type == kDriverVersion ? "nativewifi 1" : "WCN7850"; strlcpy(reinterpret_cast<char *>(out.raw), v, 256); return copy_out(rq, out.raw, 256); }
  case kCountryCode: { char cc[3]; country(cc); return answer_bytes(rq, cc, 3); }   // the two letters and a NUL (the daemon asks with a 3-byte buffer)
  case kAssociateResult: return answer_value(rq, static_cast<uint32_t>(gAssocResult));
  case kScanResult: {
    // A held network that has not been heard for a minute is passed over (WifiScanPolicy.h).
    nw_bss_info b; const int count = nw_wifi_bss_count(); unsigned index;
    do {
      {
        ScanGuard guard;
        if (gScanCursor >= static_cast<unsigned>(count)) { gScanCursor = 0; return EIO; }
        index = gScanCursor++;
      }
      if (nw_wifi_bss_get(static_cast<int>(index), &b)) { ScanGuard guard; gScanCursor = 0; return EIO; }
    } while (sheng_wifi_held_stale(b.age_ms));
    fill_result(out.res, b, rq.req_len);
    bool show;
    { ScanGuard guard; show = gResultsShown < 24; if (show) ++gResultsShown; }
    if (show) log(6, "wifi-net: scan result %u: %u MHz, %d dBm", index + 1, b.freq_mhz, b.signal_dbm);
    return copy_out(rq, &out.res, sizeof out.res); }
  case kCurrentNetwork: {
    if (st.state < NW_STA_ASSOC) return ENOENT;
    nw_bss_info b; const int count = nw_wifi_bss_count();
    for (int i = 0; i < count; i++) if (!nw_wifi_bss_get(i, &b) && !memcmp(b.bssid, st.bssid, 6)) {
      fill_result(out.res, b, rq.req_len); out.res.rssi = st.signal_dbm;
      out.res.snr = st.signal_dbm > -95 && st.signal_dbm < 0 ? st.signal_dbm + 95 : 0;
      return copy_out(rq, &out.res, sizeof out.res);
    }
    return ENOENT; }
  case kDeviceTypeInDhcpAllow: {
    // IO80211 passes req_len=0 and reads rq.req_val (0 = false, 1 = true).
    if (rq.req_len == 0 || !rq.req_data) { rq.req_val = 0; return 0; }
    const uint32_t allow = 0;
    return copy_out(rq, &allow, sizeof allow);
  }
  case kConnectionId: {
    // IO80211 passes req_len=4 and reads the raw uint32_t connection ID from req_data.
    const uint32_t id = st.state == NW_STA_UP ? gConnectionId : 0;
    if (rq.req_len == 0 || !rq.req_data) { rq.req_val = static_cast<int32_t>(id); return 0; }
    return copy_out(rq, &id, sizeof id);
  }
  default: return EOPNOTSUPP;
  }
}

// if_ioctl's interface argument for a request whose data is a kernel buffer (wifi_kernel_request).
static const ifnet_t kKernelRequest = reinterpret_cast<ifnet_t>(static_cast<uintptr_t>(1));
errno_t if_ioctl(ifnet_t ifp, unsigned long cmd, void *data) {
  switch (cmd) {
  case SIOCGA80211: case SIOCSA80211: {
    if (!net_ready()) return EBUSY;
    apple80211req *rq = static_cast<apple80211req *>(data);
    if (ifp != kKernelRequest) rq->req_kernel = 0;   // the caller of an ioctl owns those bytes
    const uint32_t len = rq->req_len; const int32_t val = rq->req_val;
    int e = apple80211(cmd == SIOCSA80211, *rq);
    if (cmd == SIOCSA80211 && rq->req_type == kAssociate && e)
      sheng_join_record_event(&native_wifi_joins, continuous_ms(), JoinRefusal, len, static_cast<uint32_t>(e), 0, 0);
    // every request with its answer, for the first few hundred; then a type's first one only
    static unsigned shown; const int type = rq->req_type; const bool first = type >= 0 && type < 256 && !(gLogged[type / 32] & (1u << (type % 32)));
    if (type >= 0 && type < 256) gLogged[type / 32] |= 1u << (type % 32);
    const bool joinState = type == kAssociate || type == kAssociateResult || type == kAuthType || type == kState || type == kDisassociate;
    bool repeat = false;
    if (joinState) {
      nw_wifi_status current; visible_status(current);
      const unsigned pending = __atomic_load_n(&gJoinPending, __ATOMIC_ACQUIRE);
      // airportd polls the join state tens of times a second while a join hangs; an identical poll is logged at most
      // every 2 s, with the number of polls it stands for, so they cannot push everything else out of the 512-line log
      static uint64_t lastSig, lastMs; static unsigned same;
      const uint64_t sig = (uint64_t)(uint8_t)type | (uint64_t)(cmd == SIOCSA80211) << 8 | (uint64_t)(uint8_t)e << 9 |
                           (uint64_t)(uint8_t)current.state << 17 | (uint64_t)(pending & 0xff) << 25 |
                           (uint64_t)(uint8_t)gAssocResult << 33 | (uint64_t)(uint32_t)rq->req_val << 41;
      const uint64_t now = continuous_ms();
      if (pending && type == kAssociateResult) {
        // Keep one control endpoint snapshot per two seconds even during a flood of scan output.
        static uint64_t sampled;
        uint64_t prev = __atomic_load_n(&sampled, __ATOMIC_RELAXED);
        const uint64_t start = __atomic_load_n(&gJoinStartedMs, __ATOMIC_ACQUIRE);
        if ((prev < start || now - prev >= 2000u) &&
            __atomic_compare_exchange_n(&sampled, &prev, now, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED))
          log_join_progress(JoinProgress, current.state);
      }
      if (sig == lastSig && now - lastMs < 2000) { ++same; repeat = true; }
      else {
        log(6, "wifi-net: state op %d %c ret %d sta %u pending %u res %d rssi %d (+%u same)", type,
            cmd == SIOCSA80211 ? 'S' : 'G', e, current.state, pending, gAssocResult, current.signal_dbm, same);
        lastSig = sig; lastMs = now; same = 0;
      }
    }
    // (uc: through the interface's user client, which hands the caller this result; ioctl: the caller sees -1 and errno)
    if (!repeat && (shown < 300 || first || joinState)) { ++shown; log(6, "wifi-net: request %u: %s type %d %s len %u val %d -> %d (len %u val %d)", shown, ifp == kKernelRequest ? "uc" : "ioctl", type, cmd == SIOCSA80211 ? "set" : "get", len, val, e, rq->req_len, rq->req_val); }
    return e;
  }
  case SIOCGIFMEDIA: {
    struct ifmediareq *m = static_cast<struct ifmediareq *>(data);
    nw_wifi_status st; visible_status(st);
    // the framework lists wireless interfaces by this media type
    m->ifm_current = IFM_IEEE80211 | IFM_AUTO; m->ifm_mask = 0; m->ifm_status = IFM_AVALID | (st.state == NW_STA_UP ? IFM_ACTIVE : 0);
    m->ifm_active = IFM_IEEE80211 | IFM_AUTO; m->ifm_count = 1;
    return 0;
  }
  case SIOCSIFFLAGS: case SIOCSIFMTU: case SIOCADDMULTI: case SIOCDELMULTI: case SIOCSIFADDR: case SIOCSIFMEDIA: return 0;
  default: { static unsigned said; if (said++ < 16) log(6, "wifi-net: interface request %lx not handled", cmd); return EOPNOTSUPP; }
  }
}

// ---- registry entries (see the top of the file in the build: the classes are registered late) ----
}  // namespace

#ifdef NW_M3_BUSY
static inline bool wifiM3Available() { return true; }
#else
#define NW_M3_AWAKE 0
#define NW_M3_SUSPENDED 1
#define NW_M3_BUSY 2
extern "C" int nw_wifi_m3_request(int enter) __attribute__((weak_import));
extern "C" int nw_wifi_m3_state(void) __attribute__((weak_import));
static inline bool wifiM3Available() { return &nw_wifi_m3_request != nullptr && &nw_wifi_m3_state != nullptr; }
#endif

// Wi-Fi across platform sleep (kern.unixnu_wifi_sleep_off, default 0):
//   1: turn radio off on will-sleep (explicit link down to BSD/Apple80211, then nw_wifi_power(0)) and back on at wake,
//      leaving gPower untouched so the wireless daemon rejoins automatically after wake.
//   2: after radio teardown drains, queue MHI M3 (WMI WoW handshake + ath12k_hif_suspend, no firmware reload) and leave
//      back to M0 before radio on at wake.
// sheng_wifi_sleep_stats: [0] off, [1] on, [2] already_off, [3] now_off, [4] m3_entered, [5] last_m3_state.
extern "C" {
volatile uint32_t sheng_wifi_sleep_off_enabled;
volatile uint32_t sheng_wifi_sleep_stats[6];
}
static bool gSleepM3;
static bool apply_radio_sleep(unsigned level) {
  if (level) {
    if (!powered()) { sheng_wifi_sleep_stats[2] = sheng_wifi_sleep_stats[2] + 1; return true; }
    log(6, "wifi-net: radio off for sleep");
    disconnect_user();
    nw_wifi_power(0);
    if (sheng_wifi_awdl_radio_power) sheng_wifi_awdl_radio_power(0);
    sheng_wifi_wake();
    gSleepM3 = false;
    sheng_wifi_sleep_stats[0] = sheng_wifi_sleep_stats[0] + 1;
    sheng_wifi_sleep_stats[3] = 1;
    for (unsigned ms = 0; ms < 2000 && nw_wifi_teardown_pending(); ms += 10) { sheng_wifi_wake(); IOSleep(10); }
    if (level < 2u || !wifiM3Available()) return true;
    // nw_wifi_step runs M3 before draining the station's radio request.
    // A late disconnect must never run against a suspended endpoint.
    if (nw_wifi_teardown_pending()) {
      sheng_wifi_sleep_stats[5] = static_cast<uint32_t>(-ETIMEDOUT);
      log(4, "wifi-net: skipping M3 while radio teardown is pending");
      return true;
    }
    const int request = nw_wifi_m3_request(1);
    if (request) { sheng_wifi_sleep_stats[5] = static_cast<uint32_t>(request); return true; }
    int state = NW_M3_BUSY;
    for (unsigned ms = 0; ms < 8000 && (state = nw_wifi_m3_state()) == NW_M3_BUSY; ms += 10) { sheng_wifi_wake(); IOSleep(10); }
    sheng_wifi_sleep_stats[5] = static_cast<uint32_t>(state);
    if (state == NW_M3_SUSPENDED) sheng_wifi_sleep_stats[4] = sheng_wifi_sleep_stats[4] + 1;
    gSleepM3 = (state == NW_M3_SUSPENDED || state == NW_M3_BUSY);
    log(6, "wifi-net: link for sleep: %s (m3 %d)",
        state == NW_M3_SUSPENDED ? "M3" : state == NW_M3_BUSY ? "pending" : "on", state);
    return true;
  }
  if (gSleepM3 && wifiM3Available()) {
    if (!gRadio.resumePending) {
      const int request = nw_wifi_m3_request(0);
      if (request) log(4, "wifi-net: M3 wake request failed (%d)", request);
      for (unsigned ms = 0; !request && ms < 8000; ms += 10) {
        const int state = nw_wifi_m3_state();
        if (state != NW_M3_BUSY && state != NW_M3_SUSPENDED) break;
        sheng_wifi_wake();
        IOSleep(10);
      }
    }
    // The worker may finish after the PM callback's budget. Keep en0 off
    // until it does. A negative terminal result means awake per nw_abi.h.
    const int state = nw_wifi_m3_state();
    sheng_wifi_sleep_stats[5] = static_cast<uint32_t>(state);
    if (state == NW_M3_BUSY || state == NW_M3_SUSPENDED) {
      if (!gRadio.resumePending) log(4, "wifi-net: deferring radio power until M3 exit (%d)", state);
      return false;
    }
    log(6, "wifi-net: M3 exit result %d", state);
  }
  sheng_wifi_sleep_stats[3] = 0;
  gSleepM3 = false;
  if (powered()) {
    log(6, "wifi-net: radio on after sleep");
    nw_wifi_power(1);
    if (sheng_wifi_awdl_radio_power) sheng_wifi_awdl_radio_power(1);
    sheng_wifi_wake();
    sheng_wifi_sleep_stats[1] = sheng_wifi_sleep_stats[1] + 1;
  }
  return true;
}
void RadioTransition::finish() {
  for (;;) {
    unsigned level;
    {
      ScanGuard guard;
      level = sleepLevel;
      if (gSleepRadioOff == (level != 0)) { busy = false; return; }
      if (level) { gSleepRadioOff = true; reset_scans_locked(); }
    }
    const bool completed = apply_radio_sleep(level);
    if (!level) {
      ScanGuard guard;
      resumePending = !completed;
      if (!completed) { busy = false; return; }
      gSleepRadioOff = false;
    }
  }
}
// Called by the existing one-second service thread. Never block the MHI worker.
static void finish_pending_wake() {
  {
    ScanGuard guard;
    if (!gRadio.resumePending || gRadio.busy || gRadio.sleepLevel) return;
    gRadio.busy = true;
  }
  gRadio.finish();
}
extern "C" void sheng_wifi_sleep_radio(int sleeping) {
  if (!net_ready()) return;
  const unsigned level = sleeping ? __atomic_load_n(&sheng_wifi_sleep_off_enabled, __ATOMIC_ACQUIRE) : 0;
  if (sleeping && !level) return;
  {
    ScanGuard guard;
    gRadio.sleepLevel = level;
    if (gRadio.busy) return;
    gRadio.busy = true;
  }
  gRadio.finish();
}

// PM calls this with the worker still runnable. Never take the interface
// or module locks from ArmCpu's final sleep callback.
extern "C" int sheng_wifi_sleep_ready(void) {
  if (!net_ready()) return 1;
  bool expectM3;
  {
    ScanGuard guard;
    if (gRadio.busy || gRadio.resumePending) return 0;
    expectM3 = gRadio.sleepLevel == 2 && powered();
  }
  if (nw_wifi_teardown_pending()) return 0;
  if (!wifiM3Available()) return 1;
  const int state = nw_wifi_m3_state();
  return state != NW_M3_BUSY && (state == NW_M3_SUSPENDED) == expectM3;
}
#if !SHENG_WIFI_ETHERNET

class IO80211Controller : public IOService { OSDeclareDefaultStructors(IO80211Controller); };
OSDefineMetaClassAndStructors(IO80211Controller, IOService);
class IONetworkInterface : public IOService { OSDeclareDefaultStructors(IONetworkInterface); };
OSDefineMetaClassAndStructors(IONetworkInterface, IOService);
// The system's network configuration and wireless daemon tell a wireless interface by its class name.
class IO80211Interface : public IONetworkInterface {
  OSDeclareDefaultStructors(IO80211Interface);
 public:
  IOReturn newUserClient(task_t, void *, UInt32 type, OSDictionary *, IOUserClient **) APPLE_KEXT_OVERRIDE {
    static unsigned said; if (said++ < 4) log(6, "wifi-net: a user client of type %u was asked for: none offered (ioctl path)", static_cast<unsigned>(type));
    return kIOReturnUnsupported;
  }
};
OSDefineMetaClassAndStructors(IO80211Interface, IONetworkInterface);

// The network configuration's interface namer waits for a service of this class, opens it and only then publishes that IOKit is quiet;
// everything that lists interfaces (the wireless daemon among them) waits for that. Interfaces here are named when they are made, so the
// commands it sends (as properties of its connection) are only logged.
class IONetworkStackUserClient : public IOUserClient {
  OSDeclareDefaultStructors(IONetworkStackUserClient);
 public:
  IOReturn setProperties(OSObject *properties) APPLE_KEXT_OVERRIDE {
    static unsigned said;
    if (said++ < 16) {
      char text[200] = "?";
      if (OSSerialize *s = OSSerialize::withCapacity(512)) { if (properties && properties->serialize(s)) strlcpy(text, s->text(), sizeof text); s->release(); }
      log(6, "wifi-net: network stack command %s", text);
    }
    return kIOReturnSuccess;
  }
  IOReturn clientClose() APPLE_KEXT_OVERRIDE { terminate(); return kIOReturnSuccess; }
};
OSDefineMetaClassAndStructors(IONetworkStackUserClient, IOUserClient);
class IONetworkStack : public IOService {
  OSDeclareDefaultStructors(IONetworkStack);
 public:
  IOReturn newUserClient(task_t task, void *security, UInt32 type, OSDictionary *, IOUserClient **handler) APPLE_KEXT_OVERRIDE {
    IONetworkStackUserClient *client = OSTypeAlloc(IONetworkStackUserClient);
    if (!client || !client->initWithTask(task, security, type)) { OSSafeReleaseNULL(client); return kIOReturnNoMemory; }
    if (!client->attach(this)) { client->release(); return kIOReturnError; }
    if (!client->start(this)) { client->detach(this); client->release(); return kIOReturnError; }
    log(6, "wifi-net: the network stack was opened (type %u)", static_cast<unsigned>(type));
    *handler = client; return kIOReturnSuccess;
  }
};
OSDefineMetaClassAndStructors(IONetworkStack, IOService);

namespace {

IOService *publish(IOService *service, IOService *provider, const char *name) {
  if (!service || !service->attach(provider)) { OSSafeReleaseNULL(service); return nullptr; }
  service->setName(name);
  if (!service->start(provider)) { service->detach(provider); service->release(); return nullptr; }
  service->registerService();
  return service;
}
void publish_registry(const char *ifname) {
  IOService *platform = IOService::getPlatform();
  if (IONetworkStack *stack = OSTypeAlloc(IONetworkStack)) {
    if (!stack->init() || !publish(stack, platform, "IONetworkStack")) log(3, "wifi-net: the network stack service did not start"); else stack->release(); }
  IO80211Controller *controller = OSTypeAlloc(IO80211Controller);
  IO80211Interface *wlan = OSTypeAlloc(IO80211Interface);
  if (!platform || !controller || !wlan || !controller->init() || !wlan->init()) { OSSafeReleaseNULL(controller); OSSafeReleaseNULL(wlan); log(3, "wifi-net: registry objects not made"); return; }
  if (OSData *mac = OSData::withBytes(gMac, 6)) { controller->setProperty("IOMACAddress", mac); mac->release(); }
  controller->setProperty("IOBuiltin", true);
  controller = static_cast<IO80211Controller *>(publish(controller, platform, "ShengWLANController"));
  if (!controller) { wlan->release(); log(3, "wifi-net: the controller did not start"); return; }
  wlan->setProperty("IOInterfaceName", ifname); wlan->setProperty("BSD Name", ifname); wlan->setProperty("IOInterfaceNamePrefix", "en");
  if (OSNumber *n = OSNumber::withNumber(static_cast<unsigned long long>(IFT_ETHER), 32)) { wlan->setProperty("IOInterfaceType", n); n->release(); }
  if (OSNumber *n = OSNumber::withNumber(0ULL, 32)) { wlan->setProperty("IOInterfaceUnit", n); n->release(); }
  wlan->setProperty("IOBuiltin", true); wlan->setProperty("IOPrimaryInterface", true); wlan->setProperty("IO80211InterfaceRole", "Infrastructure");
  if (!publish(wlan, controller, "ShengWLAN")) log(3, "wifi-net: the interface service did not start"); else wlan->release();
  controller->release();
}

}  // namespace
#endif  // !SHENG_WIFI_ETHERNET
namespace {

// Report the address state, never the assigned IPv4 address.
void log_traffic() {
  if (!gIf) return;
  const char *text = "none"; ifaddr_t *list = nullptr;
  if (!ifnet_get_address_list_family(gIf, &list, AF_INET) && list) {
    for (size_t i = 0; list[i]; ++i) {
      struct sockaddr_in a{};
      if (ifaddr_address(list[i], reinterpret_cast<struct sockaddr *>(&a), sizeof a) || !a.sin_addr.s_addr) continue;
      const uint8_t *b = reinterpret_cast<const uint8_t *>(&a.sin_addr);
      if (b[0] == 169 && b[1] == 254) text = "link-local";
      else { text = "assigned"; break; }
    }
    ifnet_free_address_list(list); }
  struct ifnet_stats_param stats; memset(&stats, 0, sizeof stats); ifnet_stat(gIf, &stats);
  char tx[160]; nw_wifi_tx_reasons(tx, sizeof tx);
  log(6, "wifi-net: en0 address %s, packets in %llu out %llu; frames to the stack %u, refused %u (last %d)", text, static_cast<unsigned long long>(stats.packets_in),
      static_cast<unsigned long long>(stats.packets_out), gRxFrames, gRxErrors, gRxLastError);
  log(6, "wifi-net: tx %s", tx);
  log(6, "wifi-net: in arp %u ip4 %u dhcp %u ip6 %u other %u", gKindsIn.arp, gKindsIn.ip4, gKindsIn.dhcp, gKindsIn.ip6, gKindsIn.other);
  log(6, "wifi-net: out arp %u ip4 %u dhcp %u ip6 %u other %u", gKindsOut.arp, gKindsOut.ip4, gKindsOut.dhcp, gKindsOut.ip6, gKindsOut.other);
  log(6, "wifi-net: input stalls %u, kicks %u, cleared after a kick %u, longest %u s", gStall.count, gStall.kicks, gStall.cleared, gStall.longest);
  log(6, "wifi-net: rx no buffer %u, chained %u, longest frame %u; tx refused %u", gRxNoBuffer, gRxChains, gRxLongest, gTxRefused);
  log(6, "wifi-net: rx batches %u largest %u", gRxBatches, gRxLargestBatch);
  log(6, "wifi-net: batch 1:%u 2:%u 4:%u 8:%u 16:%u 32:%u 64:%u", gRxBatchSizes[0], gRxBatchSizes[1], gRxBatchSizes[2], gRxBatchSizes[3],
      gRxBatchSizes[4], gRxBatchSizes[5], gRxBatchSizes[6]);
  if (gRxProfile) {
    // Of the WiFi thread's time (WifiProbe's "worker ... active-permille"): what this side of a received frame takes.
    uint64_t alloc = 0, copy = 0, input = 0;
    absolutetime_to_nanoseconds(gRxTime.alloc, &alloc); absolutetime_to_nanoseconds(gRxTime.copy, &copy); absolutetime_to_nanoseconds(gRxTime.input, &input);
    log(6, "wifi-net: rx time ms: buffers %llu copy %llu input %llu", static_cast<unsigned long long>(alloc / 1000000),
        static_cast<unsigned long long>(copy / 1000000), static_cast<unsigned long long>(input / 1000000));
    log(6, "wifi-net: tcp segments in order %u, ahead of a gap %u, late %u", gTcp.inOrder, gTcp.ahead, gTcp.late);
    log(6, "wifi-net: tcp gaps closed after <2ms %u <10ms %u <50ms %u <150ms %u more %u", gTcp.closed[0], gTcp.closed[1], gTcp.closed[2],
        gTcp.closed[3], gTcp.closed[4]);
    // Where the interface's input thread stands at this moment (its frames are those of its last switch away from a processor).
    char where[240];
    if (!boot_kthread_report("dlil_input_en0", where, sizeof where))
      for (size_t at = 0, n = strlen(where); at < n; at += 80) log(6, "wifi-net: input at %u: %.80s", static_cast<unsigned>(at / 80), where + at);
  }
  nw_buffer_stats buffers{}; nw_wifi_buffer_stats_get(&buffers);
  log(6, "wifi-net: buffers live %llu peak %llu dma-alloc %llu failed %llu",
      static_cast<unsigned long long>(buffers.live_dma), static_cast<unsigned long long>(buffers.peak_dma),
      static_cast<unsigned long long>(buffers.dma_allocations), static_cast<unsigned long long>(buffers.allocation_failures));
  log(6, "wifi-net: buffers clones %llu cow %llu expand %llu copied-bytes %llu",
      static_cast<unsigned long long>(buffers.clones), static_cast<unsigned long long>(buffers.cow),
      static_cast<unsigned long long>(buffers.expansions), static_cast<unsigned long long>(buffers.copied_bytes));
  log(6, "wifi-net: dma pool hits %llu misses %llu cached %llu bytes in %llu blocks",
      static_cast<unsigned long long>(buffers.pool_hits), static_cast<unsigned long long>(buffers.pool_misses),
      static_cast<unsigned long long>(buffers.pool_cached_bytes), static_cast<unsigned long long>(buffers.pool_cached_blocks));
  log(6, "wifi-net: rx bulk allocations %u pressure retries %u", gRxBulkAllocations, gRxAllocRetries);
}

// The interface's input thread made runnable and then never run while frames kept coming (i468: from 231 s on, a priority 81 thread with no
// stack, so the DHCP answers never reached the client and the lease was lost). Checked every second: on a stall where that thread is, and
// every processor asked to check its ASTs again, which is what a preemption signal that never arrived would have done.
void check_input() {
  static uint64_t lastIn; static uint32_t lastFrames; static unsigned stalled;
  struct ifnet_stats_param stats; memset(&stats, 0, sizeof stats); ifnet_stat(gIf, &stats);
  const bool moving = stats.packets_in != lastIn, offered = gRxFrames != lastFrames;
  lastIn = stats.packets_in; lastFrames = gRxFrames;
  if (moving) {
    if (stalled) { if (gStall.kicked) gStall.cleared++; log(6, "wifi-net: input moves again after %u s%s", stalled, gStall.kicked ? " and a kick" : ""); }
    stalled = 0; gStall.kicked = false; return;
  }
  if (!offered) return;   // nothing new handed over: an idle link, not a stall
  if (++stalled > gStall.longest) gStall.longest = stalled;
  if (stalled == 1) gStall.count++;
  if (stalled > 3) return;   // reported and kicked twice; the per-ten-seconds line keeps the counts
  char where[240];
  if (boot_kthread_report("dlil_input_en0", where, sizeof where)) log(6, "wifi-net: input thread not found");
  else for (size_t at = 0, n = strlen(where); at < n; at += 90) log(6, "wifi-net: input thread %u: %.90s", static_cast<unsigned>(at / 90), where + at);
  if (stalled < 2) return;   // one quiet second can be a slow thread
  char cpus[240]; const unsigned sent = boot_cpu_kick(cpus, sizeof cpus); gStall.kicks++; gStall.kicked = true;
  for (size_t at = 0, n = strlen(cpus); at < n; at += 90) log(6, "wifi-net: kick %u (%u sent) %u: %.90s", gStall.kicks, sent, static_cast<unsigned>(at / 90), cpus + at);
}

// IOKit's busy services: the network configuration waits for IOKit to be quiet before it names interfaces, and the wireless daemon waits
// for that. Logged each round until the registry is quiet once; leaves first (a busy service whose children are all quiet).
void log_busy() {
  static bool quietSeen; if (quietSeen) return;
  IOService *root = IOService::getServiceRoot(); if (!root) return;
  const UInt32 busy = root->getBusyState();
  if (!busy) { quietSeen = true; log(6, "wifi-net: IOKit is quiet"); return; }
  char line[110]; int at = snprintf(line, sizeof line, "wifi-net: IOKit busy %u:", static_cast<unsigned>(busy)); unsigned shown = 0;
  if (IORegistryIterator *it = IORegistryIterator::iterateOver(gIOServicePlane, kIORegistryIterateRecursively)) {
    while (OSObject *o = it->getNextObject()) {
      IOService *svc = OSDynamicCast(IOService, o); if (!svc || !svc->getBusyState()) continue;
      bool busyChild = false;
      if (OSIterator *ch = svc->getChildIterator(gIOServicePlane)) { while (OSObject *c = ch->getNextObject()) { IOService *cs = OSDynamicCast(IOService, c); if (cs && cs->getBusyState()) { busyChild = true; break; } } ch->release(); }
      if (busyChild) continue;
      if (at < static_cast<int>(sizeof line) - 2) at += snprintf(line + at, sizeof line - at, " %s(%s)", svc->getName(), svc->getMetaClass()->getClassName());
      if (++shown >= 6) break;
    }
    it->release();
  }
  log(6, "%s", line);
}

// While joined, every 10 s: the address, the packet counts and the kinds of traffic (whoever made the join).
void trafficLog(void *, wait_result_t) {
  uint32_t diagnostics = 0; PE_parse_boot_argn("log-wifi", &diagnostics, sizeof diagnostics);
  for (unsigned second = 1;; ++second) {
    IOSleep(1000); finish_pending_wake();
    nw_wifi_status st; nw_wifi_status_get(&st);
    age_rx_spares();
#if SHENG_WIFI_ETHERNET
    if (!gIf) { gIf = sheng_ethernet_ifnet(); if (!gIf) continue; }
#endif
    if (diagnostics && second % 10 == 0) {
      nw_control_stats control{}; nw_wifi_control_stats_get(&control);
      log(6, "wifi-net: control session %llu opened %llu closed %llu", static_cast<unsigned long long>(control.active_session),
          static_cast<unsigned long long>(control.connections), static_cast<unsigned long long>(control.disconnections));
      log(6, "wifi-net: control rx %u tx %u accepted %llu dispatched %llu last %u status %u", control.rx_items, control.tx_items,
          static_cast<unsigned long long>(control.accepted), static_cast<unsigned long long>(control.dispatched), control.last_operation, control.last_status);
    }
    if (st.state != NW_STA_UP) continue;
#if SHENG_WIFI_ETHERNET
    if (st.tx_rate_100kbps) sheng_ethernet_wifi_speed(static_cast<uint64_t>(st.tx_rate_100kbps) * 100000ULL);
#endif
    check_input(); if (second % 10 == 0) log_traffic();
  }
}

// Unattended testing: when the firmware container holds a file named join.txt (the network name on the first line, the key on the second) the
// board joins that network by itself once a scan has found it, with the call the wireless daemon's join makes. Without the file nothing happens.
void autoJoin(void *, wait_result_t) {
  char ssid[33] = {}, psk[65] = {};
  const uint8_t *file = nullptr; size_t length = 0;
  if (sheng_wifi_file("join.txt", &file, &length) || !file || !length) { thread_terminate(current_thread()); return; }
  { size_t i = 0, o = 0; while (i < length && file[i] != '\n' && o < 32) ssid[o++] = static_cast<char>(file[i++]);
    while (i < length && file[i] != '\n') ++i; ++i; o = 0;
    while (i < length && file[i] != '\n' && o < 64) psk[o++] = static_cast<char>(file[i++]); }
  const bool hasPsk = psk[0] != 0; const size_t sl = strlen(ssid), pl = strlen(psk);
  uint32_t mode = 0; PE_parse_boot_argn("wifi-aj", &mode, sizeof mode);
  const bool keep = mode == 2;
  gKeepJoin = keep;
  log(6, "wifi-net: unattended join requested");
  for (unsigned round = 0; round < 40; ++round) {
    IOSleep(3000);
    log_busy();
    // wifi-aj=2 keeps joining beside the wireless daemon: an unattended run needs the network before that daemon can join one.
    if (gUserJoin && !keep) { log(6, "wifi-net: auto join stops: the wireless daemon took over"); break; }
    nw_wifi_status st; nw_wifi_status_get(&st);
    if (st.state == NW_STA_UP) continue;   // the traffic thread logs the address and the packets
    if (st.state >= NW_STA_AUTH) continue;
    bool found = false; nw_bss_info b;
    for (int i = 0, n = nw_wifi_bss_count(); i < n; ++i)
      if (!nw_wifi_bss_get(i, &b) && b.ssid_len == sl && !memcmp(b.ssid, ssid, sl)) { found = true; break; }
    log(6, "wifi-net: auto join round %u: %d networks seen, wanted one %s", round, nw_wifi_bss_count(), found ? "found" : "not found");
    if (found) { gKeyed = hasPsk; const int r = nw_wifi_connect(reinterpret_cast<const uint8_t *>(ssid), sl, nullptr, hasPsk ? psk : nullptr, hasPsk ? pl : 0); log(6, "wifi-net: auto join requested: %d", r); }
    else (void)start_scan(0, nullptr, 0, nullptr, 0);
  }
  clear_join_bytes(psk, sizeof psk);
  thread_terminate(current_thread());
}

}  // namespace

// Rows for the board log (none before the network side started): what the receive path handed to the stack, the sizes of its
// batches and, with log-wifi=1, where its time on the WiFi thread went and in which order TCP segments arrived (note_order).
extern "C" unsigned sheng_wifi_rx_rows(char rows[][120], unsigned max) {
  unsigned n = 0;
  if (!net_ready()) return 0;
  if (n < max) snprintf(rows[n++], 120, "frames %u refused %u/%d nobuf %u batches %u refills %u retries %u chained %u tx-refused %u", gRxFrames, gRxErrors,
                        gRxLastError, gRxNoBuffer, gRxBatches, gRxBulkAllocations, gRxAllocRetries, gRxChains, gTxRefused);
  if (n < max) snprintf(rows[n++], 120, "batch 1:%u 2:%u 4:%u 8:%u 16:%u 32:%u 64:%u", gRxBatchSizes[0], gRxBatchSizes[1], gRxBatchSizes[2],
                        gRxBatchSizes[3], gRxBatchSizes[4], gRxBatchSizes[5], gRxBatchSizes[6]);
  if (!gRxProfile) return n;
  uint64_t alloc = 0, copy = 0, input = 0;
  absolutetime_to_nanoseconds(gRxTime.alloc, &alloc); absolutetime_to_nanoseconds(gRxTime.copy, &copy); absolutetime_to_nanoseconds(gRxTime.input, &input);
  if (n < max) snprintf(rows[n++], 120, "time ms buffers %llu copy %llu input %llu | tcp in-order %u ahead %u late %u", static_cast<unsigned long long>(alloc / 1000000),
                        static_cast<unsigned long long>(copy / 1000000), static_cast<unsigned long long>(input / 1000000), gTcp.inOrder, gTcp.ahead, gTcp.late);
  if (n < max) snprintf(rows[n++], 120, "tcp gaps closed after <2ms %u <10ms %u <50ms %u <150ms %u more %u", gTcp.closed[0], gTcp.closed[1], gTcp.closed[2],
                        gTcp.closed[3], gTcp.closed[4]);
  return n;
}

static bool attach_wifi(const uint8_t mac[6]) {
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
  uint32_t enterprise = 0;
  PE_parse_boot_argn("wifi-eap", &enterprise, sizeof enterprise);
  gEnterpriseEnabled = enterprise == 1 && sheng_wifi_eap_supported();
#endif
  memcpy(gMac, mac, 6);
  { uint32_t diagnostics = 0; PE_parse_boot_argn("log-wifi", &diagnostics, sizeof diagnostics); gRxProfile = diagnostics != 0; }
  { uint32_t hwCsum = 1; PE_parse_boot_argn("wifi-hw-csum", &hwCsum, sizeof hwCsum); gHwCsum = hwCsum != 0; }
#if SHENG_WIFI_ETHERNET
  (void)if_event_stub;
  // ShengEthernet starts with the late probes, long before the module's firmware is up; it is waited for a little all the same.
  // Its interface hands the wireless framework's Apple80211 requests to the same handler as the module's own interface elsewhere.
  int (*const request)(unsigned long, void *) = [](unsigned long cmd, void *data) -> int { return if_ioctl(nullptr, cmd, data); };
  // The same request from the interface's user client: the 40-byte request and its data in a kernel buffer of `capacity` bytes.
  int (*const kernelRequest)(unsigned long, void *, void *, uint32_t) = [](unsigned long cmd, void *req, void *buffer, uint32_t capacity) -> int {
    if (cmd != SIOCGA80211 && cmd != SIOCSA80211) return EOPNOTSUPP;
    apple80211req rq; memcpy(&rq, req, sizeof rq);
    rq.req_kernel = 1; rq.req_data = reinterpret_cast<user_addr_t>(buffer);
    if (rq.req_len > capacity) rq.req_len = capacity;
    if (!rq.req_len) rq.req_data = 0;
    const int e = if_ioctl(kKernelRequest, cmd, &rq);
    static_cast<apple80211req *>(req)->req_val = rq.req_val; static_cast<apple80211req *>(req)->req_len = rq.req_len;
    return e;
  };
  // The worker retries attachment without sleeping inside the station loop.
  if (!sheng_ethernet_wifi_attach(ethernet_output, request, kernelRequest)) return false;
  gIf = sheng_ethernet_ifnet();
  log(6, "wifi-net: carried by en0 (ShengEthernet), ifnet %s", gIf ? "attached" : "not yet named");
#else
  struct ifnet_init_eparams p; memset(&p, 0, sizeof p);
  p.ver = IFNET_INIT_CURRENT_VERSION; p.len = sizeof p; p.flags = IFNET_INIT_LEGACY | IFNET_INIT_NX_NOAUTO; p.name = "en"; p.unit = 0; p.family = IFNET_FAMILY_ETHERNET; p.subfamily = IFNET_SUBFAMILY_WIFI; p.type = IFT_ETHER;
  p.output = if_output; p.demux = ether_demux; p.add_proto = ether_add_proto; p.del_proto = ether_del_proto; p.check_multi = ether_check_multi; p.framer = ether_frameout;
  p.ioctl = if_ioctl; p.event = if_event_stub; static const uint8_t bcast[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff }; p.broadcast_addr = bcast; p.broadcast_len = 6;
  // Without NX_NOAUTO the stack puts a compatibility nexus in front of a Wi-Fi "en" interface, and its input no longer goes through the
  // interface's own input thread.
  ifnet_t ifp = nullptr; errno_t e = ifnet_allocate_extended(&p, &ifp);
  if (e || !ifp) { log(3, "wifi-net: ifnet allocation failed: %d", e); return false; }
  ifnet_set_mtu(ifp, 1500); ifnet_set_flags(ifp, IFF_BROADCAST | IFF_SIMPLEX | IFF_MULTICAST, 0xffff); ifnet_set_baudrate(ifp, 54000000ULL);
  ifnet_set_hdrlen(ifp, 14); ifnet_set_addrlen(ifp, 6); ifnet_set_eflags(ifp, IFEF_ENQUEUE_MULTI, IFEF_ENQUEUE_MULTI);
  e = ifnet_attach(ifp, nullptr);
  if (e) { log(3, "wifi-net: ifnet attach failed: %d", e); ifnet_release(ifp); return false; }
  ifnet_set_lladdr(ifp, mac, 6);
  // A driver of its own interface attaches the packet filter itself: the DHCP client sends through it while the interface has no address.
  e = bpf_attach(ifp, DLT_EN10MB, 14, nullptr, nullptr); if (e) log(3, "wifi-net: packet filter attach failed: %d", e);
  gIf = ifp; ifnet_set_flags(ifp, IFF_UP, IFF_UP);
  log(6, "wifi-net: en0 is up, capabilities 0x%x", ifnet_capabilities_enabled(ifp));
#endif
  return true;
}

// The station worker installs callbacks once. Sleep and ioctl paths may run
// before attachment finishes, including on a failed attach followed by retry.
#if SHENG_WIFI_ETHERNET
extern "C" uint64_t sheng_wifi_observation_session(void) {
#if defined(SHENG_WIFI_NATIVE_EAP)
  if (net_ready() && gEnterpriseEnabled) {
    const auto attempt = current_enterprise();
    if (attempt.associated && !attempt.authorized) return attempt.session;
  }
#endif
  return 0;
}
extern "C" void sheng_wifi_observation_complete(uint64_t session, int type, uint32_t written) {
#if defined(SHENG_WIFI_NATIVE_EAP)
  if (!session || sheng_wifi_observation_session()!=session) return;
  nw_wifi_status current; visible_status(current);
  if ((type==kSsid && current.ssid_len && written==current.ssid_len) ||
      (type==kBssid && written==6) || (type==kAuthType && written>=16))
    enterprise_observed(current,session);
#else
  (void)session; (void)type; (void)written;
#endif
}
extern "C" bool sheng_wifi_accepts_eap_record(uint64_t caller) {
#if defined(SHENG_WIFI_NATIVE_EAP)
  if (!caller || !net_ready() || !gEnterpriseEnabled) return false;
  const auto attempt=current_enterprise();
  return attempt.associated && attempt.observer==caller && attempt.session &&
         nw_wifi_external_eap_session()==attempt.session;
#else
  (void)caller;
  return false;
#endif
}
#endif

extern "C" bool sheng_wifi_net_start(const uint8_t mac[6]) {
  unsigned expected = NetStopped;
  if (!__atomic_compare_exchange_n(&gNetState, &expected, NetStarting, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
    return expected == NetReady;
  gScanLock = IOSimpleLockAlloc();
  if (!gScanLock || !attach_wifi(mac)) {
    if (gScanLock) IOSimpleLockFree(gScanLock);
    else log(3, "wifi-net: scan lock allocation failed");
    gScanLock = nullptr;
    __atomic_store_n(&gNetState, NetStopped, __ATOMIC_RELEASE);
    return false;
  }
  nw_wifi_set_events(&gEvents);
  __atomic_store_n(&gNetState, NetReady, __ATOMIC_RELEASE);
#if !SHENG_WIFI_ETHERNET
  publish_registry("en0");
#endif
  uint32_t aj = 0; PE_parse_boot_argn("wifi-aj", &aj, sizeof aj);
  thread_t t = nullptr; if (aj && kernel_thread_start(autoJoin, nullptr, &t) == KERN_SUCCESS) thread_deallocate(t);
  t = nullptr; if (kernel_thread_start(trafficLog, nullptr, &t) == KERN_SUCCESS) thread_deallocate(t);
  return true;
}
#endif
