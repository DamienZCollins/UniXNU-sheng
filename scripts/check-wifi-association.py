#!/usr/bin/env python3
"""Exercise WifiNet's association decoder and scan lifecycle with fixed wire fixtures."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sheng_wifi_join

root = Path(__file__).resolve().parents[1]
out = root / 'build/wifi-association'
out.mkdir(parents=True, exist_ok=True)
(out / 'report.json').unlink(missing_ok=True)
source = (root / 'package/WifiNet.cpp').read_text()
module = root / 'drivers/Ath12kWifi'
station = sheng_wifi_join.station(sheng_wifi_join.verified(module, 'src/nw_mainline.c'))
frontend = sheng_wifi_join.frontend(sheng_wifi_join.verified(module, 'userspace/nw_supplicant_frontend.c'))


def excerpt(text, first, following):
    start = text.index(first)
    return text[start:text.index(following, start)]


# Use the same OPEN station queue, event attributes, control codec and profile
# builder that run on the target. The two endpoints stay in this host process.
(out / 'station.inc').write_text(
    excerpt(station, 'struct ui_request {', 'static struct { bool pending, enabled;') +
    excerpt(station, 'int nw_wifi_connect(', 'void nw_wifi_disconnect('))
(out / 'encode.inc').write_text(excerpt(
    station, 'result = nw_control_put(&b, NW_CONTROL_ATTR_SSID, pending.ssid,', '\n      }'))
(out / 'frontend.inc').write_text(excerpt(frontend, 'static int join(', 'int nw_supplicant_request('))
open_objects = []
for path in (root / 'package/tests/wifi_open_host.c', module / 'src/nw_control_wire.c'):
    obj = out / (path.stem + '.o')
    subprocess.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O1', '-g',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                    '-I', str(module / 'include'), '-I', str(root / 'package'), '-I', str(out), '-c', str(path), '-o', str(obj)], check=True)
    open_objects.append(str(obj))


def section(start, end):
    return source.split(start, 1)[1].split(end, 1)[0]


types = section('// request types\n', 'ifnet_t gIf;')
dispatch = section('// ---- Apple80211 ----', '// if_ioctl\'s interface argument')
notifications = 'int post_event(' + section('int post_event(', '// ---- what the module tells us ----')
state = 'bool gPower = true;' + section('bool gPower = true;', 'bool gKeepJoin;')
state += 'IOSimpleLock *gScanLock;' + section('IOSimpleLock *gScanLock;', 'uint64_t continuous_ms()')
callbacks = 'void publish_scan_event(' + section('void publish_scan_event(', '// Receive measurements')
callbacks += 'extern "C" {\nvolatile uint32_t sheng_wifi_sleep_off_enabled;' + section('volatile uint32_t sheng_wifi_sleep_off_enabled;', '#if !SHENG_WIFI_ETHERNET')
observations = excerpt(source, '#if SHENG_WIFI_ETHERNET\nextern "C" uint64_t sheng_wifi_observation_session(void) {',
                       'extern "C" bool sheng_wifi_net_start(')
startup = 'extern "C" bool sheng_wifi_net_start(' + source.split('extern "C" bool sheng_wifi_net_start(', 1)[1].rsplit('#endif', 1)[0]
for symbol in ('_nw_mainline_p2p_coex_get', '_nw_wifi_channels_get'):
    assert repr(symbol) in (root / 'scripts/build-ath12k-wifi.py').read_text()

prefix = r'''
#include <cassert>
#include <cstdint>
#include <cstdarg>
#include <cstring>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>
#include "nw_abi.h"
#include "nw_p2p_awdl.h"
#include "nw_control_endpoint.h"
#include "WifiScan.h"
#include "WifiScanPolicy.h"
#include "WifiScanResult.h"
#include "WifiLink.h"
#include "WifiJoinHistory.h"
#include "WifiJoinScan.h"
#include "WifiEnterprise.h"
struct sheng_join_history native_wifi_joins;
#define SHENG_POWER_POLICY_IMPL 1
#include "ShengPowerPolicy.h"
volatile uint32_t sheng_power_mode = SHENG_PM_AUTO;
static volatile uint32_t gPowerSaveMode;
static uint64_t mock_now_ms = 100000;
static int mock_bss_count, pool_trims;
static void nw_wifi_buffer_pool_trim_mock() { ++pool_trims; }
#define nw_wifi_buffer_pool_trim nw_wifi_buffer_pool_trim_mock
using test_user_addr_t = uintptr_t;
#define user_addr_t test_user_addr_t
struct apple80211req { uint32_t req_len; user_addr_t req_data; uint32_t req_kernel = 0; int32_t req_val = 0, req_type = 0; };
static bool copy_fault, gUserJoin, gKeyed, gKeepJoin, had_bssid, had_key;
static uint64_t continuous_ms() { return mock_now_ms; }
static bool gAssocModern, gJoinPending;
static uint64_t gJoinStartedMs;
static void nw_wifi_control_stats_get_mock(nw_control_stats *out) {
    out->active_session = 65;
    out->last_operation = NW_CONTROL_ASSOCIATE;
}
#define nw_wifi_control_stats_get nw_wifi_control_stats_get_mock
using IOSimpleLock = std::mutex;
static IOSimpleLock testLock;
static thread_local bool locked;
static bool hardware_scanning;
static void nw_mainline_p2p_coex_get(nw_sta_coex_state *out) {
    assert(!locked);
    out->scanning = hardware_scanning;
}
static bool lock_failure, attach_failure;
static unsigned live_locks, attachments, registrations;
static IOSimpleLock *IOSimpleLockAlloc() {
    if (lock_failure) return nullptr;
    assert(live_locks == 0); ++live_locks; return &testLock;
}
static void IOSimpleLockFree(IOSimpleLock *p) { assert(p == &testLock && !locked && live_locks == 1); --live_locks; }
static void IOSimpleLockLock(IOSimpleLock *p) { assert(p && !locked); p->lock(); locked = true; }
static void IOSimpleLockUnlock(IOSimpleLock *p) { assert(locked); locked = false; p->unlock(); }
static uint32_t gConnectionId, gLastCleanedConnectionId;
static unsigned gDhcpLogs;
static uint32_t gVirtualIfState[5];
static int gAssocResult, calls, connect_error;
static int disconnects;
static bool disconnect_queued, hold_disconnect;
static unsigned sleep_ms;
static nw_wifi_status physical;
static std::function<void()> during_sleep, during_connect;
static void run_once(std::function<void()> &hook) {
    assert(!locked);
    auto call = std::exchange(hook, nullptr);
    if (call) call();
}
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
static uint64_t caller_id, native_session;
static unsigned native_associations, key_deliveries;
static uint64_t sheng_wifi_eap_caller() { assert(!locked); return caller_id; }
extern "C" uint64_t nw_wifi_external_eap_session() { assert(!locked); return native_session; }
extern "C" int nw_wifi_connect_enterprise(const uint8_t *ssid, size_t length, const uint8_t *peer,
                                          uint64_t session, uint32_t auth) {
    assert(!locked && session && length==8 && !memcmp(ssid,"test-net",8) && peer && sheng_enterprise_type(auth));
    run_once(during_connect);
    if (connect_error) return connect_error;
    disconnect_queued = false;
    physical.state = NW_STA_AUTH;
    physical.ssid_len = uint8_t(length);
    memcpy(physical.ssid, ssid, length);
    memcpy(physical.bssid, peer, 6);
    native_session = session;
    ++native_associations;
    return 0;
}
extern "C" int nw_wifi_set_pmk(const uint8_t *key, size_t length, const uint8_t *peer, uint64_t session) {
    assert(!locked && key && length==32 && !memcmp(physical.bssid,peer,6));
    assert(native_session && session==native_session && physical.state==NW_STA_KEYS);
    if (key_deliveries) return -EBUSY;
    ++key_deliveries;
    return 0;
}
#endif
static std::function<void()> during_disconnect;
static std::function<void(int)> during_power;
static void nw_wifi_status_get_mock(nw_wifi_status *st) { assert(!locked); *st = physical; }
static void nw_wifi_disconnect_mock() {
    assert(!locked); if (during_disconnect) during_disconnect();
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    native_session = 0;
#endif
    ++disconnects; disconnect_queued = true;
}
static int nw_wifi_teardown_pending_mock() { return disconnect_queued ? 1 : 0; }
static int power_calls, last_power, last_awdl;
static void nw_wifi_power_mock(int enabled) {
    assert(!locked); if (during_power) during_power(enabled);
    power_calls++; last_power = enabled;
}
static void (*sheng_wifi_awdl_radio_power)(int) = nullptr;
static bool have_m3, delay_exit;
static int m3_state = NW_M3_AWAKE;
static unsigned enter_count, exit_count;
static bool wifiM3Available() { return have_m3; }
static int nw_wifi_m3_state_mock() { assert(!locked); return m3_state; }
static int nw_wifi_m3_request_mock(int enter) {
    assert(!locked && !disconnect_queued);
    if (enter) { ++enter_count; m3_state = NW_M3_SUSPENDED; }
    else { ++exit_count; m3_state = delay_exit ? NW_M3_BUSY : NW_M3_AWAKE; }
    return 0;
}
#define nw_wifi_m3_state nw_wifi_m3_state_mock
#define nw_wifi_m3_request nw_wifi_m3_request_mock
static void sheng_wifi_wake() { assert(!locked); }
static unsigned scan_calls;
static int scan_error;
static std::function<void()> on_submit, on_arm, before_post;
static unsigned fail_event;
using thread_call_t = void *;
using thread_call_param_t = void *;
static constexpr int kMillisecondScale = 1;
static bool allocation_failure;
static bool heap_failure;
static void *IOMallocData(size_t size) { return heap_failure ? nullptr : malloc(size); }
static void IOFreeData(void *p, size_t) { free(p); }
static std::vector<nw_wifi_channel> channels;
static int nw_wifi_channels_get_mock(nw_wifi_channel *out, int capacity, char *) {
    assert(!locked && size_t(capacity) >= channels.size());
    if (!channels.empty()) memcpy(out, channels.data(), channels.size() * sizeof *out);
    return int(channels.size());
}
#define nw_wifi_channels_get nw_wifi_channels_get_mock
static void *scheduled;
static unsigned timers;
static void *thread_call_allocate(void (*)(void *, void *), void *) { assert(!locked); return allocation_failure ? nullptr : reinterpret_cast<void *>(1); }
static uint64_t mock_awake_ms = 1000;
static uint64_t mach_continuous_time() { return mock_now_ms; }
static uint64_t completed_step_ms;
static uint64_t sheng_wifi_completed_step_ns() { return completed_step_ms * 1000000ull; }
static void absolutetime_to_nanoseconds(uint64_t value, uint64_t *ns) { *ns = value * 1000000ull; }
static void clock_interval_to_deadline(unsigned ms, int, uint64_t *value) { assert(!locked); *value = mock_awake_ms + ms; }
static void thread_call_enter1_delayed(void *, void *ticket, uint64_t) {
    assert(!locked); if (on_arm) on_arm(); ++timers; scheduled = ticket;
}
static std::vector<nw_bss_info> candidates;
static int nw_wifi_bss_count_mock() { return candidates.empty() ? mock_bss_count : int(candidates.size()); }
static int nw_wifi_bss_get_mock(int index, nw_bss_info *out) {
    assert(!locked);
    if (index < 0 || size_t(index) >= candidates.size()) return -1;
    *out = candidates[index];
    return 0;
}
#define nw_wifi_bss_get nw_wifi_bss_get_mock
static int nw_wifi_scan_mock(const uint8_t *, size_t length) {
    assert(!locked && length <= 32); scan_calls++; if (on_submit) on_submit(); return scan_error;
}
#define nw_wifi_bss_count nw_wifi_bss_count_mock
static int nw_wifi_scan_frequencies_mock(const uint8_t *ssid, size_t length, const uint32_t *, size_t) {
    return nw_wifi_scan_mock(ssid, length);
}
#define nw_wifi_scan_frequencies nw_wifi_scan_frequencies_mock
static void IOSleep(unsigned ms) {
    sleep_ms += ms;
    run_once(during_sleep);
    if (disconnect_queued && !hold_disconnect) { physical.state = NW_STA_IDLE; disconnect_queued = false; }
}
#define nw_wifi_status_get nw_wifi_status_get_mock
#define nw_wifi_disconnect nw_wifi_disconnect_mock
#define nw_wifi_teardown_pending nw_wifi_teardown_pending_mock
#define nw_wifi_power nw_wifi_power_mock
// Stand-ins for the BSD event sink; production event serialization runs below.
static int gIf = 1;
static constexpr unsigned IFF_RUNNING = 0x40;
static constexpr unsigned KEV_VENDOR_APPLE = 1, KEV_NETWORK_CLASS = 1, KEV_DL_SUBCLASS = 2;
static constexpr unsigned KEV_DL_LINK_ON = 16, KEV_DL_LINK_OFF = 17;
#if !SHENG_WIFI_ETHERNET
static constexpr unsigned IFNET_FAMILY_ETHERNET = 2;
#endif
static unsigned if_flags;
struct net_event_data { uint32_t if_family, if_unit; char if_name[16]; };
struct kev_msg {
    uint32_t vendor_code, kev_class, kev_subclass, event_code;
    struct { uint32_t data_length; void *data_ptr; } dv[5];
};
struct Event { uint32_t cls, code; std::vector<uint8_t> data; };
static std::vector<Event> sent;
static int ifnet_set_flags(int, unsigned flags, unsigned mask) {
    if_flags = (if_flags & ~mask) | (flags & mask); return 0;
}
static int sheng_kev_post(kev_msg *msg) {
    assert(!locked);
    if (msg->kev_class == 6 && msg->event_code == 10 && before_post) before_post();
    if (fail_event == msg->event_code) return ENOBUFS;
    Event event{msg->kev_class, msg->event_code, {}};
    for (auto &v : msg->dv) {
      if (!v.data_length) break;
      auto p = static_cast<uint8_t *>(v.data_ptr); event.data.insert(event.data.end(), p, p + v.data_length);
    }
    sent.push_back(event); return 0;
}
#if SHENG_WIFI_ETHERNET
static void sheng_ethernet_wifi_speed(uint64_t) {}
static void sheng_ethernet_wifi_link(bool up) {
    ifnet_set_flags(gIf, up ? IFF_RUNNING : 0, IFF_RUNNING);
    kev_msg msg{}; msg.kev_class = KEV_NETWORK_CLASS; msg.kev_subclass = KEV_DL_SUBCLASS;
    msg.event_code = up ? KEV_DL_LINK_ON : KEV_DL_LINK_OFF;
    sheng_kev_post(&msg);
}
#else
static void publish_registry(const char *) {}
#endif
static uint8_t seen_ssid[32], seen_bssid[6];
extern "C" unsigned host_open_join(const uint8_t *, size_t, const uint8_t *, const nw_bss_info *, unsigned);
static unsigned first_scan;
static char seen_key[64];
static size_t seen_ssid_length, seen_key_length;
static char observed[160];
static bool capture;
static void log(int, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void log(int, const char *fmt, ...) {
    assert(!locked);
    if (!capture) return;
    va_list args; va_start(args, fmt);
    vsnprintf(observed, sizeof observed, fmt, args);
    va_end(args);
}
static int copyin(user_addr_t src, void *dst, size_t size) {
    if (copy_fault) return EFAULT;
    memcpy(dst, reinterpret_cast<const void *>(src), size); return 0;
}
static int copyout(const void *src, user_addr_t dst, size_t size) {
    if (copy_fault) return EFAULT;
    memcpy(reinterpret_cast<void *>(dst), src, size); return 0;
}
static void nw_wifi_country_get_mock(char cc[3]) { memcpy(cc, "XX", 3); }
#define nw_wifi_country_get nw_wifi_country_get_mock
static size_t host_strlcpy(char *dst, const char *src, size_t size) {
    return size_t(snprintf(dst, size, "%s", src));
}
#define strlcpy host_strlcpy
static int nw_wifi_connect_mock(const uint8_t *ssid, size_t length, const uint8_t *bssid,
                           const char *key, size_t key_length) {
    run_once(during_connect);
    ++calls; seen_ssid_length = length; seen_key_length = key_length;
    assert(length <= sizeof seen_ssid && key_length <= sizeof seen_key);
    memcpy(seen_ssid, ssid, length); had_bssid = bssid != nullptr; had_key = key != nullptr;
    if (bssid) memcpy(seen_bssid, bssid, 6);
    if (key) memcpy(seen_key, key, key_length);
    if (!key && !connect_error) {
        assert(!key_length);
        first_scan = host_open_join(ssid, length, bssid, candidates.data(), unsigned(candidates.size()));
    }
    if (!connect_error) { physical.state = NW_STA_AUTH; disconnect_queued = false; }
    return connect_error;
}
#define nw_wifi_connect nw_wifi_connect_mock
using thread_t = void *;
static constexpr int KERN_SUCCESS = 0, autoJoin = 1, trafficLog = 2, gEvents = 3;
static void PE_parse_boot_argn(const char *, uint32_t *, size_t) {}
static int kernel_thread_start(int, void *, thread_t *) { return -1; }
static void thread_deallocate(thread_t) { assert(false); }
static void nw_wifi_set_events_mock(const int *) { ++registrations; }
#define nw_wifi_set_events nw_wifi_set_events_mock
static bool attach_wifi(const uint8_t *);
'''
fixtures = r'''
// Route each fixture through the production Apple80211 switch, including
// its allocation, versioned/scalar GETs, copy boundaries and error paths.
static int set_req(int type, apple80211req rq = {}) { rq.req_type = type; return apple80211(true, rq); }
static int get_req(int type, apple80211req &rq) { rq.req_type = type; return apple80211(false, rq); }
static int associate(apple80211req &rq) { return set_req(kAssociate, rq); }
static int scan(apple80211req &rq, int type = kScanReq) { return set_req(type, rq); }
static int clear_cache() { return set_req(kScanCacheClear); }
static int abort_scan() { return set_req(kAbortScan); }
static int power(apple80211req &rq) { return set_req(kPower, rq); }
static int powersave_set(apple80211req &rq) { return set_req(kPowerSave, rq); }
static int virtual_if_state_set(apple80211req &rq) { return set_req(kVirtualIfState, rq); }
static int protocol_cleanup_set(apple80211req &rq) { return set_req(kProtocolCleanupComplete, rq); }
static int power_get(apple80211req &rq) { return get_req(kPower, rq); }
static int powersave_get(apple80211req &rq) { return get_req(kPowerSave, rq); }
static int auth(apple80211req &rq) { return get_req(kAuthType, rq); }
static int bounds(apple80211req &rq) { return get_req(kRssiBounds, rq); }
static int dhcp_allow_get(apple80211req &rq) { return get_req(kDeviceTypeInDhcpAllow, rq); }
static int connection_id_get(apple80211req &rq) { return get_req(kConnectionId, rq); }
static bool attach_wifi(const uint8_t *mac) {
    assert(!net_ready() && live_locks == 1);
    ++attachments;
    assert(!sheng_wifi_net_start(mac)); // reentry must not publish an unfinished attachment
    sheng_wifi_sleep_radio(1);
    return !attach_failure;
}
static uint8_t wire[656];
static void put32(unsigned offset, uint32_t value) { memcpy(wire + offset, &value, 4); }
static apple80211req fixture(unsigned length, unsigned key_length, unsigned cipher) {
    memset(wire, 0, sizeof wire); calls = 0; copy_fault = false; connect_error = 0;
    gUserJoin = false; gKeyed = false; gPower = true; gLinkSuppressed = false; gJoinPending = false;
    physical = {}; physical.state = NW_STA_IDLE; sent.clear(); disconnects = 0; if_flags = 0;
    disconnect_queued = hold_disconnect = false; sleep_ms = 0;
    // Fixed offsets from the legacy wire contract and 24A446 IO80211 disassembly.
    const bool modern = length == 656;
    put32(0, 1);
    put32(modern ? 0x10 : 0x0c, 8);
    memcpy(wire + (modern ? 0x14 : 0x10), "test-net", 8);
    memcpy(wire + (modern ? 0x34 : 0x30), "\x02\x11\x22\x33\x44\x55", 6);
    put32(modern ? 0x3c : 0x38, 1);
    put32(modern ? 0x40 : 0x3c, key_length);
    put32(modern ? 0x44 : 0x40, cipher);
    for (unsigned i = 0; i < 64; ++i) wire[(modern ? 0x4c : 0x48) + i] = uint8_t(i);
    return {length, reinterpret_cast<user_addr_t>(wire)};
}
int main() {
    uint8_t mac[6]{};
    sheng_wifi_sleep_off_enabled = 1;
    sheng_wifi_sleep_radio(1); sheng_wifi_sleep_radio(0);
    lock_failure = true; assert(!sheng_wifi_net_start(mac));
    assert(!net_ready() && !gScanLock && !live_locks && !attachments);
    lock_failure = false; attach_failure = true; assert(!sheng_wifi_net_start(mac));
    assert(!net_ready() && !gScanLock && !live_locks && attachments == 1 && !registrations);
    sheng_wifi_sleep_radio(1);
    attach_failure = false; assert(sheng_wifi_net_start(mac)); assert(sheng_wifi_net_start(mac));
    assert(net_ready() && live_locks == 1 && attachments == 2 && registrations == 1);
    assert(!power_calls && !gSleepRadioOff); sheng_wifi_sleep_off_enabled = 0;
    // IO80211 receives the 27.3 Associate2 record inline. A wrapper can leave
    // the first word zero while retaining the open-system selector at +8.
    for (unsigned kernel : {0u, 1u}) {
        auto open = fixture(656, 0, 0);
        open.req_kernel = kernel;
        put32(0, 0); put32(8, 1);
#if SHENG_WIFI_ETHERNET
        assert(associate(open) == 0 && calls == 1 && !had_key && had_bssid);
        assert(gJoinPending && gAssocResult == 0 && !(if_flags & IFF_RUNNING));
        physical.state = NW_STA_ASSOC;
        on_connect_done(NW_RES_OK);
        assert(gJoinPending && sent.empty() && !(if_flags & IFF_RUNNING));
        physical.state = NW_STA_UP;
        on_connect_done(NW_RES_OK);
        assert(!gJoinPending && gAssocResult == 1 && (if_flags & IFF_RUNNING));
        gConnectionId = 0;
#else
        assert(associate(open) == EINVAL && !calls);
#endif
    }
    for (unsigned length : {592u, 656u}) {
        const bool modern = length == 656;
        const unsigned bssid = modern ? 0x34 : 0x30;
        auto open = fixture(length, 0, 0);
        if (modern) put32(8, 1); else wire[6] = 1;
        memset(wire + bssid, 0xff, 6);
        assert(associate(open) == 0 && calls == 1 && !had_key && !had_bssid);
        open = fixture(length, 0, 0);
        wire[bssid] = 1;
        assert(associate(open) == EINVAL && !calls);
        for (unsigned flags : {4u, 0x0800u, 0x804u, 8u, 0x1000u, 0x8000u}) {
            open = fixture(length, 0, 0);
            put32(modern ? 12 : 8, flags);
            physical.state = NW_STA_UP;
            gKeyed = true; gAssocResult = 1;
            assert(associate(open) == EOPNOTSUPP && !calls && !disconnects);
            assert(gKeyed && gAssocResult == 1 && !gJoinPending && sent.empty());
        }
        for (unsigned flags : {4u, 0x0800u}) {
            open = fixture(length, 32, 6);
            put32(modern ? 12 : 8, flags);
            assert(associate(open) == EOPNOTSUPP && !calls);
        }
        open = fixture(length, 0, 6);
        assert(associate(open) == EOPNOTSUPP && !calls);
        open = fixture(length, 0, 0);
        put32(0, 0);
        assert(associate(open) == EINVAL && !calls);
        if (!modern) {
            wire[6] = 1;
            assert(associate(open) == EINVAL && !calls);
        }
    }
    for (unsigned field : {4u, 8u, 0x0800u, 0x1000u}) {
        auto open = fixture(656, 0, 0);
        put32(0, 0); put32(8, 1); put32(12, field);
        assert(associate(open) == EINVAL && !calls);
    }
    for (unsigned result : {0u, 1u, 2u, 9u, 21u}) {
        uint32_t values[2] = {99, 77};
        apple80211req get = {4, reinterpret_cast<user_addr_t>(values)};
        gAssocResult = int(result);
        assert(get_req(kAssociateResult, get) == 0 && values[0] == (SHENG_WIFI_ETHERNET ? result : 1u) && values[1] == 77);
        get.req_len = 8;
        assert(get_req(kAssociateResult, get) == 0 && values[0] == 1 && values[1] == result);
    }
    puts("PASS: OPEN, wildcard, 27.3 wrapper, protected refusal, link authorization and scalar replies");
#if SHENG_WIFI_ETHERNET && defined(SHENG_WIFI_NATIVE_EAP)
    {
        // Only explicit enterprise selectors with a matching RSNE are eligible.
        // No real credentials, sockets, handshake computations or radio operations.
        gEnterpriseEnabled = true;  // attach_wifi is outside the transport fixture.
        nw_bss_info candidate{};
        const uint8_t rsn[] = {48,20,1,0,0,15,172,4,1,0,0,15,172,4,1,0,0,15,172,1,0x80,0};
        memcpy(candidate.ie,rsn,sizeof rsn);
        candidate.ie[sizeof rsn]=0; candidate.ie[sizeof rsn+1]=8;
        memcpy(candidate.ie+sizeof rsn+2,"test-net",8);
        candidate.ie_len=sizeof rsn+10;
        candidate.caps=0x11; candidate.ssid_len=8; memcpy(candidate.ssid,"test-net",8);
        candidate.freq_mhz=5745; candidate.signal_dbm=-42;
        memcpy(candidate.bssid,"\x02\x11\x22\x33\x44\x55",6);
        auto attempt = [&] (unsigned flags=4, bool wildcard=false) {
            auto r=fixture(656,0,0);
            put32(8,1); put32(12,flags);
            if(wildcard) memset(wire+0x34,0,6);
            return associate(r);
        };
        for (int i=0;i<13;i++) {
            auto b=candidate;
            switch(i) {
                case 0: b.ssid[2]='!';break;
                case 1: b.bssid[5]^=4;break;
                case 2: b.ie_len--;break;
                case 3: b.caps=1;break;
                case 4: b.caps=0x13;break;
                case 5: b.age_ms=SHENG_WIFI_RESCAN_MS;break;
                case 6: b.ie[19]=2;break;
                case 7: b.ie[19]=5;break;
                case 8: b.ie[19]=18;break;
                case 9: b.freq_mhz=5975;break;
                case 10: b.ie_len=500;break;
                case 11: b.ie_len=sizeof rsn;break;
                case 12: b.ie[sizeof rsn+3]^=1;break;
            }
            candidates={b};
            assert(attempt()==ENOENT && !calls && !native_associations);
        }
        auto alt=candidate;
        alt.signal_dbm=-72;
        alt.bssid[5]=77;
        candidates={alt,candidate};
        assert(attempt(0x804u)==EOPNOTSUPP);
        assert(attempt(0x800u)==ENOENT);
        assert(!attempt(4,true) && !calls && native_associations==1);
        assert(!memcmp(physical.bssid,candidate.bssid,6));
        const uint64_t first=native_session;
        assert(!sheng_wifi_observation_session());
        physical.state=NW_STA_KEYS;
        on_connect_done(NW_RES_OK);
        assert(gJoinPending && gEnterprise.associated && !gEnterprise.authorized);
        assert(!(if_flags & IFF_RUNNING) && gAssocResult==0 && sent.size()==2);
        assert(sent[0].code==kEvSsidChanged && sent[1].code==kEvBssidChanged);
        const auto first_events=sent.size();
        on_connect_done(NW_RES_OK);
        assert(first_events==sent.size());
        uint32_t record[37]={1,64,9,0};
        apple80211req key={sizeof record,reinterpret_cast<user_addr_t>(record)};
        assert(set_req(kCipherKey,key)==EPERM && !key_deliveries);
        uint32_t auth_words[4]={};
        apple80211req get={sizeof auth_words,reinterpret_cast<user_addr_t>(auth_words)};
        caller_id=33;
        // A kernel-buffer GET is only the first half of the IOKit transfer.
        // Failed or short descriptor writes cannot claim the association.
        auto iouc_read = [&](int type) {
            const uint64_t session=sheng_wifi_observation_session();
            apple80211req inner={sizeof auth_words,reinterpret_cast<user_addr_t>(auth_words),1};
            assert(session && !get_req(type,inner) && !gEnterprise.observer);
            return session;
        };
        assert(iouc_read(kAuthType)==first && auth_words[2]==4);
        assert(!sheng_wifi_accepts_eap_record(caller_id));
        sheng_wifi_observation_complete(first,kAuthType,15);
        sheng_wifi_observation_complete(first,kState,16);
        sheng_wifi_observation_complete(iouc_read(kBssid),kBssid,5);
        sheng_wifi_observation_complete(iouc_read(kSsid),kSsid,7);
        assert(!gEnterprise.observer);
        assert(!get_req(kState,get) && auth_words[0]==1 && auth_words[1]==3);
        assert(!gEnterprise.observer);
        get.req_len=4;
        assert(!get_req(kAuthType,get) && !gEnterprise.observer);
        assert(!get_req(kBssid,get) && !gEnterprise.observer);
        get.req_len=sizeof auth_words;
        copy_fault=true;
        assert(get_req(kAuthType,get)==EFAULT && !gEnterprise.observer);
        copy_fault=false;
        assert(!get_req(kAuthType,get) && auth_words[2]==4 && gEnterprise.observer==33);
        assert(sheng_wifi_accepts_eap_record(33) && !sheng_wifi_accepts_eap_record(34));
        {
            ProfileChange busy(true);
            assert(busy.acquired && set_req(kCipherKey,key)==EBUSY);
            assert(set_req(kAssociate,key)==EBUSY && gEnterprise.session==first);
        }
        caller_id=34;
        assert(set_req(kCipherKey,key)==EPERM);
        caller_id=33;
        for (unsigned i=0;i<4;++i) {
            const auto saved=record[i];
            record[i]=7;
            assert(set_req(kCipherKey,key)==EINVAL);
            record[i]=saved;
        }
        for (unsigned n:{0u,4u,47u,64u,147u,149u}) {
            auto short_key=key; short_key.req_len=n;
            assert(set_req(kCipherKey,short_key)==EINVAL);
        }
        ++native_session;
        assert(set_req(kCipherKey,key)==EINVAL && !key_deliveries);
        native_session=first;
        copy_fault=true;
        assert(set_req(kCipherKey,key)==EFAULT && !key_deliveries);
        copy_fault=false;
        assert(!set_req(kCipherKey,key) && key_deliveries==1);
        physical.state=NW_STA_UP;
        on_connect_done(NW_RES_OK);
        assert(!gJoinPending && gAssocResult==1 && (if_flags & IFF_RUNNING));
        assert(gEnterprise.authorized && set_req(kCipherKey,key)==ENOTCONN);
        assert(!sheng_wifi_observation_session());
        const auto final_events=sent.size();
        on_connect_done(NW_RES_OK);
        assert(final_events==sent.size());
        unsigned notices=0;
        for (const auto &event:sent) if (event.cls==6 && event.code==kEvAssocDone) ++notices;
        assert(notices==1);
        disconnect_user();
        assert(!gEnterprise.session);
        assert(!sheng_wifi_observation_session() && !sheng_wifi_accepts_eap_record(33));
        // A leave during the old link's teardown cancels an enterprise JOIN
        // before any new EAP session or station selection is published.
        auto switching = fixture(656,0,0);
        put32(8,1); put32(12,4);
        physical.state=NW_STA_UP;
        during_sleep=[&] { assert(!set_req(kDisassociate)); };
        assert(associate(switching)==ECANCELED && sleep_ms==10 && !calls && native_associations==1);
        assert(!gEnterprise.session && !gJoinPending && !native_session && !gProfile.changing);
        during_connect=[&] { assert(!set_req(kDeauth)); };
        assert(associate(switching)==ECANCELED && !calls && native_associations==2);
        assert(!gEnterprise.session && !gJoinPending && !native_session && disconnect_queued);
        candidate.ie[19]=5;
        candidate.ie[20]=0;
        candidates={candidate};
        assert(attempt(0x800u)==ENOENT);
        candidates[0].ie[20]=0x80;
        assert(!attempt(0x800u) && native_session!=first);
        physical.state=NW_STA_KEYS;
        on_connect_done(NW_RES_OK);
        assert(set_req(kCipherKey,key)==EPERM && key_deliveries==1);
        // Same peer, new session. A delayed full descriptor completion for
        // the previous session must not bind the system client again.
        const auto second=iouc_read(kBssid);
        sheng_wifi_observation_complete(first,kBssid,6);
        assert(!gEnterprise.observer && !sheng_wifi_accepts_eap_record(33));
        caller_id=0;
        sheng_wifi_observation_complete(second,kBssid,6);
        assert(!gEnterprise.observer);
        caller_id=34;
        sheng_wifi_observation_complete(iouc_read(kBssid),kBssid,6);
        assert(gEnterprise.observer==34 && sheng_wifi_accepts_eap_record(34));
        caller_id=33;
        sheng_wifi_observation_complete(second,kAuthType,16);
        assert(gEnterprise.observer==34 && !sheng_wifi_accepts_eap_record(33));
        on_link_lost(3);
        assert(!gEnterprise.session && !gJoinPending && !(if_flags & IFF_RUNNING) && gAssocResult==2);
        assert(sent.back().code==kEvAssocDone);
        assert(!attempt(0x800u));
        physical.state=NW_STA_KEYS;
        on_connect_done(NW_RES_OK);
        sheng_wifi_observation_complete(iouc_read(kSsid),kSsid,8);
        assert(gEnterprise.observer==33 && sheng_wifi_accepts_eap_record(33));
        on_connect_done(NW_RES_TIMEOUT);
        assert(!gEnterprise.session && !gJoinPending && !(if_flags & IFF_RUNNING) && gAssocResult==9);
        assert(sent.back().code==kEvAssocDone);
        assert(!attempt(0x800u));
        physical.state=NW_STA_KEYS;
        on_connect_done(NW_RES_OK);
        sheng_wifi_observation_complete(iouc_read(kAuthType),kAuthType,16);
        assert(gEnterprise.observer==33 && sheng_wifi_accepts_eap_record(33));
        record[1]=0;
        assert(!set_req(kCipherKey,key) && !gEnterprise.session && !native_session && !gJoinPending);
        assert(!sheng_wifi_accepts_eap_record(33));
        gEnterpriseEnabled=false;
        caller_id=0; native_session=0; gConnectionId=0;
        candidates.clear();
        (void)fixture(656,0,0);
        puts("PASS optional enterprise mode, strict RSN/PMF selection, session, caller and controlled-port transitions");
    }
#elif SHENG_WIFI_ETHERNET
    sheng_wifi_observation_complete(1,kBssid,6);
    assert(!sheng_wifi_observation_session() && !sheng_wifi_accepts_eap_record(33));
#endif
    {
        uint8_t buffer[128]{};
        apple80211req background = {sizeof buffer, reinterpret_cast<user_addr_t>(buffer)};
        auto open = fixture(656, 0, 0);
        assert(!associate(open));
        assert(scan(background) == EBUSY && !scan_calls && !gScan.ticket);
        mock_now_ms += 10000;
        assert(scan(background) == EBUSY && !scan_calls);
        physical.state = NW_STA_UP;
        fail_event = kEvAssocDone;
        on_connect_done(NW_RES_OK);
        fail_event = 0;
        apple80211req result{};
        assert(!get_req(kAssociateResult, result) && result.req_val == kAssocOk);
        assert(!get_req(kState, result) && result.req_val == 4);
        assert(scan(background) == EBUSY && !scan_calls);
        gConnectionId = 0;
        mock_now_ms -= 10000;
        puts("PASS: empty-cache scan exclusion during association/DHCP and status after association event delivery error");
    }
    {
        capture = true;
        uint8_t f[320]{};
        f[12] = 8; f[14] = 0x45; f[23] = 17;
        f[16] = 1; f[17] = 50; // IP length 306
        f[38] = 1; f[39] = 30; // UDP length 286
        uint8_t *b = f + 42;
        const uint8_t opts[] = {99, 130, 83, 99, 0, 53, 1, 5, 3, 4, 1, 2, 3, 4,
                                6, 4, 5, 6, 7, 8, 114, 6, 's', 'e', 'c', 'r', 'e', 't', 255};
        memcpy(b + 236, opts, sizeof opts);
        f[35] = 67; f[37] = 68; b[0] = 2;
        note_frame(f, sizeof f, false);
        assert(!strcmp(observed, "wifi-net: dhcp in type 5 router=1 dns=1 portal=1"));
        assert(gKindsIn.dhcp == 1);
        observed[0] = 0;
        for (size_t n = 0; n < sizeof f; ++n) note_frame(f, n, false);
        b[236] = 0; note_frame(f, sizeof f, false); b[236] = 99;
        b[242] = 0; note_frame(f, sizeof f, false); b[242] = 1;
        b[257] = 255; note_frame(f, sizeof f, false); b[257] = 6;
        f[20] = 0x20; note_frame(f, sizeof f, false); f[20] = 0;
        assert(!observed[0] && gKindsIn.dhcp == 1);
        f[35] = 68; f[37] = 67; b[0] = 1; b[243] = 1; b[244] = 255;
        note_frame(f, sizeof f, true);
        assert(!strcmp(observed, "wifi-net: dhcp out type 1 router=0 dns=0 portal=0"));
        capture = false;
        puts("PASS: DHCP stage and option presence, truncated and malformed data, no address or portal payload");
    }
    {
        // Same public network on channels 44/149/157, with 2.4 GHz nearby.
        // All names, addresses and IEs below are synthetic.
        auto ap = [](unsigned freq, int signal, uint8_t last) {
            nw_bss_info b{};
            b.ssid_len = 8; memcpy(b.ssid, "test-net", 8);
            b.caps = 1; b.signal_dbm = int8_t(signal); b.freq_mhz = freq;
            b.bssid[0] = 2; b.bssid[5] = last;
            return b;
        };
        auto request = [](const nw_bss_info *fixed = nullptr) {
            auto join = fixture(656, 0, 0);
            put32(8, 1);
            if (fixed) memcpy(wire + 0x34, fixed->bssid, 6);
            else memset(wire + 0x34, 0, 6);
            return join;
        };
        candidates = {ap(5220, -60, 1), ap(5745, -41, 2), ap(5785, -54, 3), ap(2437, -70, 4)};
        scan_result visible{};
        apple80211req result = {sizeof visible, reinterpret_cast<user_addr_t>(&visible)};
        for (unsigned channel : {44u, 149u, 157u, 6u})
            assert(!get_req(kScanResult, result) && visible.ch.channel == channel);
        assert(get_req(kScanResult, result) == EIO);
        auto open = request();
        assert(!associate(open) && !had_bssid && !had_key && first_scan == 5745);
        for (auto &entry : candidates) {
            open = request(&entry);
            assert(!associate(open) && had_bssid && !memcmp(seen_bssid, entry.bssid, 6));
            assert(first_scan == entry.freq_mhz);
        }
        // No unrequested second join after a terminal failure. A new
        // wildcard request re-evaluates the current candidates from scratch.
        for (int failure : {NW_RES_NOT_FOUND, NW_RES_TIMEOUT, NW_RES_REJECTED, NW_RES_UNSUPPORTED, NW_RES_FAILED}) {
            open = request(&candidates[1]);
            assert(!associate(open));
            physical.state = NW_STA_IDLE;
            on_connect_done(failure);
            assert(calls == 1 && !gJoinPending && !(if_flags & IFF_RUNNING));
            assert(gAssocResult == (failure == NW_RES_TIMEOUT ? kAssocTimeout : kAssocFailed));
        }
        // A stale high-RSSI AP must not send the first scan to a dead channel.
        candidates[1].age_ms = 70000;
        open = request();
        assert(!associate(open) && !had_bssid && !had_key);
        assert(first_scan == 5785);
        candidates[1].age_ms = 0;
        candidates[1].caps = 0x11;
        const uint8_t owe[] = {48, 18, 1, 0, 0, 15, 172, 4, 1, 0, 0, 15, 172, 4, 1, 0, 0, 15, 172, 18};
        memcpy(candidates[1].ie, owe, sizeof owe); candidates[1].ie_len = sizeof owe;
        const uint8_t transition[] = {221, 11, 0x50, 0x6f, 0x9a, 0x1c, 2, 0, 0, 0, 0, 2, 0};
        memcpy(candidates[2].ie, transition, sizeof transition); candidates[2].ie_len = sizeof transition;
        open = request();
        assert(!associate(open) && !had_bssid && !had_key);
        assert(first_scan == 5785);
        open = request(); put32(8, 0); // ambiguous profile plus protected AP
        assert(associate(open) == EOPNOTSUPP && !calls);
        open = request(&candidates[1]); physical.state = NW_STA_UP;
        assert(associate(open) == EOPNOTSUPP && !calls && !disconnects && sent.empty());
        open = request(&candidates[0]);
        assert(!associate(open) && seen_bssid[5] == 1);
        // No unprotected peer exists. The board must not try a different
        // name, follow a transition element, or send an open join.
        candidates.erase(candidates.begin());
        candidates.resize(1);
        for (unsigned selector : {1u, 2u, 8u, 18u}) {
            candidates[0].ie[19] = uint8_t(selector);
            candidates[0].caps = 1; // still protected by its RSN element
            open = request();
            assert(associate(open) == EOPNOTSUPP && !calls && !disconnects);
        }
        candidates[0].ie_len = 3;
        open = request();
        assert(associate(open) == EOPNOTSUPP && !calls);
        candidates[0].ssid[0] = 'x';
        open = request();
        assert(!associate(open) && !had_bssid && !had_key && first_scan == 0);
        candidates.clear();
        // A cut-off vendor element must not be handed to CoreWiFi. Retain
        // every complete IE, including the transition marker and rates.
        auto entry = ap(5220, -102, 7);
        const uint8_t rates[] = {1, 3, 0x82, 0x84, 11, 50, 2, 12, 108, 221, 20, 1};
        memcpy(entry.ie, transition, sizeof transition);
        memcpy(entry.ie + sizeof transition, rates, sizeof rates);
        entry.ie_len = sizeof transition + sizeof rates;
        scan_result scanResult{};
        fill_result(scanResult, entry, sizeof scanResult);
        assert(scanResult.elements_length == sizeof transition + 9 && !memcmp(entry.ie, scanResult.elements, scanResult.elements_length));
        assert(scanResult.rate_count == 5 && scanResult.rates[0] == 1 && scanResult.rates[2] == 5 && scanResult.rates[4] == 54);
        assert(scanResult.ch.channel == 44 && scanResult.snr == 0 && scanResult.capability == 1);
        fill_result(scanResult, entry, SHENG_WIFI_SCAN_ELEMENTS + sizeof transition + 1);
        assert(scanResult.elements_length == sizeof transition);
        puts("PASS: dual band, same-name channels 44/149/157, stale hints, explicit BSSID, OWE isolation and bounded scan IEs");
        puts("PASS: OPEN station request, first scan frequency, wire codec and supplicant key_mgmt NONE through SELECT_NETWORK");
    }
    for (unsigned length : {592u, 656u}) {
        const unsigned shift = length == 656 ? 4 : 0;
        auto rq = fixture(length, 32, 6);
        assert(associate(rq) == 0 && calls == 1 && gUserJoin && gKeyed);
        assert(seen_ssid_length == 8 && !memcmp(seen_ssid, "test-net", 8));
        assert(had_bssid && !memcmp(seen_bssid, "\x02\x11\x22\x33\x44\x55", 6));
        assert(had_key && seen_key_length == 64);
        assert(!memcmp(seen_key, "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f", 64));

        for (unsigned n : {8u, 63u}) {
            rq = fixture(length, n, 10); memset(wire + 0x48 + shift, 'p', n);
            assert(associate(rq) == 0 && calls == 1 && seen_key_length == n);
            assert(!memcmp(seen_key, wire + 0x48 + shift, n));
        }
        rq = fixture(length, 0, 0); memset(wire + 0x30 + shift, 0, 6);
        assert(associate(rq) == 0 && calls == 1 && !had_key && !had_bssid && !gKeyed);
        for (unsigned n : {1u, 7u, 64u, 65u}) {
            rq = fixture(length, n, 10); assert(associate(rq) == EINVAL && calls == 0);
        }
        rq = fixture(length, 31, 6); assert(associate(rq) == EINVAL && calls == 0);
        rq = fixture(length, 32, 32); assert(associate(rq) == EINVAL && calls == 0);
        for (unsigned n : {0u, 33u}) {
            rq = fixture(length, 32, 6); put32(0x0c + shift, n);
            assert(associate(rq) == EINVAL && calls == 0);
        }
        rq = fixture(length, 32, 6); put32(0, 2);
        assert(associate(rq) == EINVAL && calls == 0);
        rq = fixture(length, 32, 6); rq.req_data = 0;
        assert(associate(rq) == EINVAL && calls == 0);
        rq = fixture(length, 32, 6); copy_fault = true;
        assert(associate(rq) == EFAULT && calls == 0);
        rq = fixture(length, 32, 6); connect_error = -1;
        assert(associate(rq) == EINVAL && calls == 1);
    }
    for (unsigned n : {0u, 136u, 591u, 593u, 655u, 657u}) {
        auto rq = fixture(656, 32, 6); rq.req_len = n;
        assert(associate(rq) == EINVAL && calls == 0);
    }
    auto rq = fixture(656, 32, 6);
    assert(associate(rq) == 0);
    physical.state = NW_STA_UP; physical.ssid_len = 8;
    memcpy(physical.ssid, "test-net", 8);
    memcpy(physical.bssid, "\x02\x11\x22\x33\x44\x55", 6);
    on_connect_done(NW_RES_OK);
    assert(gAssocResult == 1 && (if_flags & IFF_RUNNING));
    assert(sent.size() == 5 && sent[1].cls == 6 && sent[1].code == 9);
    assert(sent[1].data.size() == 564 && !memcmp(sent[1].data.data(), "en0\0", 4));
    // APPLE80211_M_BSSID_CHANGED (code 3) carries the 28-byte payload with reason = 3 (LINK_UP_JOIN) at offset 0x18.
    assert(sent[3].cls == 6 && sent[3].code == 3 && sent[3].data.size() == 16 + 28);
    uint32_t bssid_reason = 0;
    memcpy(&bssid_reason, sent[3].data.data() + 16 + 0x18, 4);
    assert(bssid_reason == 3);
    // Offsets and result mapping are from the actual 26C5035r IO80211 / wifip2pd consumer (548 B).
    uint32_t actual, valid;
    memcpy(&actual, sent[1].data.data() + 16 + 0x214, 4);
    memcpy(&valid, sent[1].data.data() + 16 + 0x218, 4);
    assert(actual == 1 && valid == 1);
    assert(!memcmp(sent[1].data.data() + 16 + 0x21c, "\x02\x11\x22\x33\x44\x55", 6));
    int32_t result = -1;
    // Even a same-name request must authenticate; never synthesize success.
    sent.clear(); const int queued = calls;
    assert(associate(rq) == 0 && calls == queued + 1 && gAssocResult == 0);
    for (const auto &event : sent) assert(event.code != 9 || event.cls != 6);
    // Switching targets drains the previous connection before queuing another join.
    wire[0x14] = 'X'; sent.clear();
    assert(associate(rq) == 0 && calls == queued + 2 && disconnects == 2 && sleep_ms == 20);
    assert(physical.state == NW_STA_AUTH && !gLinkSuppressed && seen_ssid[0] == 'X');
    // Change the AP while keeping its address unicast.
    wire[0x14] = 't'; physical.state = NW_STA_UP; wire[0x39] ^= 1; hold_disconnect = true;
    const unsigned before_sleep = sleep_ms;
    assert(associate(rq) == ETIMEDOUT && calls == queued + 2 && sleep_ms - before_sleep == 2000);
    wire[0x39] ^= 1; hold_disconnect = false; disconnect_queued = false;
    gLinkSuppressed = false; calls = queued; sent.clear(); disconnects = 0;
    physical.state = NW_STA_KEYS; gAssocResult = 2;
    assert(associate(rq) == 0 && calls == queued + 1 && gAssocResult == 0);
    for (const auto &event : sent) assert(event.code != 9 || event.cls != 6);
    calls = queued; sent.clear(); disconnects = 0;
    // Power-off publishes a voluntary link-down and hides the asynchronous old snapshot.
    physical.state = NW_STA_UP;
    uint32_t off[6] = {1, 1, 0}; apple80211req pr = {sizeof off, reinterpret_cast<user_addr_t>(off)};
    for (uint32_t length : {0u, 8u, 11u}) {
        pr.req_len = length;
        assert(power(pr) == EINVAL && powered() && !disconnects && !power_calls && sent.empty());
    }
    pr.req_len = 12;
    assert(power(pr) == 0 && disconnects == 1 && !gPower && gLinkSuppressed);
    pr.req_len = sizeof off;
    assert(power_calls == 1 && last_power == 0);
    assert(!(if_flags & IFF_RUNNING) && sent.size() == 6);
    assert(sent[0].cls == 1 && sent[0].code == KEV_DL_LINK_OFF);
    assert(sent[1].cls == 6 && sent[1].code == 4 && sent[1].data.size() == 48);
    assert(sent[1].data[16] == 1 && sent[1].data[32] == 0);
    assert(sent[2].code == 2 && sent[3].code == 3 && sent[4].code == 9 && sent[5].code == 1);
    assert(sent[3].data.size() == 16 + 28);
    memcpy(&bssid_reason, sent[3].data.data() + 16 + 0x18, 4);
    assert(bssid_reason == 2);
    nw_wifi_status visible; visible_status(visible);
    assert(visible.state == NW_STA_IDLE && !visible.ssid_len && !visible.bssid[0]);
    sent.clear(); on_connect_done(NW_RES_OK);
    assert(sent.empty() && !(if_flags & IFF_RUNNING));
    assert(associate(rq) == ENETDOWN && calls == queued);
    off[2] = 1; assert(power(pr) == 0 && gPower);
    assert(power_calls == 2 && last_power == 1);
    visible_status(visible); assert(visible.state == NW_STA_IDLE);
    assert(associate(rq) == 0 && calls == queued + 1 && !gLinkSuppressed); // drain, then rejoin
    physical.state = NW_STA_UP; on_connect_done(NW_RES_OK);
    sent.clear(); disconnect_user(); assert(!(if_flags & IFF_RUNNING) && sent.size() == 4 && gLinkSuppressed);
    // Once asynchronous teardown reaches < NW_STA_AUTH, gLinkSuppressed clears without waiting for kAssociate.
    IOSleep(10); assert(physical.state == NW_STA_IDLE);
    visible_status(visible); assert(visible.state == NW_STA_IDLE && !gLinkSuppressed);
    sent.clear(); on_link_lost(16);
    assert(sent.size() == 4 && sent[1].data[32] == 1 && gAssocResult == 2);
    memcpy(&result, sent[1].data.data() + 36, 4); assert(result == 16);
    uint32_t authentication[4] = {}; apple80211req ar = {sizeof authentication, reinterpret_cast<user_addr_t>(authentication)};
    gKeyed = true; assert(auth(ar) == 0);
    assert(authentication[0] == 1 && authentication[1] == 1 && authentication[2] == 0x10 && authentication[3] == 0);
    ar.req_len = 12; authentication[3] = 123; gKeyed = false;
    assert(auth(ar) == 0 && authentication[2] == 0 && authentication[3] == 123);
    gPower = true; gLinkSuppressed = false; physical.state = NW_STA_OFF;
    uint32_t radio[6]{}; apple80211req rr = {sizeof radio, reinterpret_cast<user_addr_t>(radio)};
    assert(power_get(rr) == 0 && radio[2] == 0);
    physical.state = NW_STA_IDLE; assert(power_get(rr) == 0 && radio[2] == 1);
    uint8_t scan_wire[128]{}; apple80211req sr = {sizeof scan_wire, reinterpret_cast<user_addr_t>(scan_wire)};
    scan_error = -1; assert(scan(sr) == ENETDOWN && scan_calls == 1 && gScan.phase == ScanPhase::Idle);
    scan_error = 0; assert(scan(sr) == 0 && scan_calls == 2 && gScan.phase == ScanPhase::Radio);
    gPower = false; assert(scan(sr) == ENETDOWN && scan_calls == 2);
    on_scan_done(0);
    gPower = true; gLinkSuppressed = false; gAssocModern = true; physical.state = NW_STA_IDLE;
    {
        int32_t words[5] = {0, 0, 0, 0, 54321};
        apple80211req br = {16, reinterpret_cast<user_addr_t>(words)};
        assert(bounds(br) == 0 && words[0] == 1 && words[1] == -100 && words[2] == 0 && words[3] == -80);
        assert(words[4] == 54321);
        words[3] = 123; br.req_len = 12;
        assert(bounds(br) == 0 && words[3] == 123);
    }
    sent.clear(); on_connect_done(NW_RES_OK);
    assert(sent.empty()); // A callback cannot manufacture authorization from an idle snapshot.
    gJoinPending = true; on_connect_done(NW_RES_BAD_KEY);
    assert(!(if_flags & IFF_RUNNING) && gAssocResult == 21 && sent.size() == 2);
    assert(sent[1].code == 9 && sent[1].data.size() == 564);
    memcpy(&actual, sent[1].data.data() + 16 + 0x214, 4);
    memcpy(&valid, sent[1].data.data() + 16 + 0x218, 4); assert(actual == 21 && valid == 1);
    // Redundant SET POWER ON while already powered and connected must NOT nuke the live association.
    gPower = true; gLinkSuppressed = false; physical.state = NW_STA_UP;
    const int pcalls_before = power_calls, disc_before = disconnects;
    off[2] = 1; assert(power(pr) == 0 && gPower && power_calls == pcalls_before && disconnects == disc_before);
    // SET POWER ON while gPower==true but radio state is NW_STA_OFF still recovers the radio.
    physical.state = NW_STA_OFF;
    assert(power(pr) == 0 && gPower && power_calls == pcalls_before + 1 && last_power == 1);
    {
        // A concurrent ON may retry, but cannot overtake an accepted OFF.
        uint32_t on[6] = {1, 1, 1};
        apple80211req enable = {sizeof on, reinterpret_cast<user_addr_t>(on)};
        sheng_wifi_awdl_radio_power = [](int enabled) { assert(!locked); last_awdl = enabled; };
        physical.state = NW_STA_UP; off[2] = 0;
        during_disconnect = [&]() {
            std::thread contender([&]() { assert(power(enable) == EBUSY); });
            contender.join();
        };
        assert(power(pr) == 0 && !powered() && !last_power && !last_awdl && !gRadio.busy);
        during_disconnect = nullptr;
        // Sleep also blocks retries when the user had already turned the radio off.
        physical.state = NW_STA_OFF; sheng_wifi_sleep_off_enabled = 1;
        int previous = power_calls;
        sheng_wifi_sleep_radio(1);
        assert(gSleepRadioOff && power(enable) == EBUSY);
        sheng_wifi_sleep_radio(0);
        assert(!gSleepRadioOff && power_calls == previous && !powered());
        // A sleep racing an accepted ON is applied after the station call returns.
        during_power = [&](int enabled) { if (enabled) sheng_wifi_sleep_radio(1); };
        assert(power(enable) == 0 && powered() && gSleepRadioOff && !gRadio.busy);
        assert(!last_power && !last_awdl && power_calls == previous + 2);
        during_power = nullptr;
        previous = power_calls;
        assert(power(enable) == EBUSY && power_calls == previous);
        assert(power(pr) == 0 && !powered());
        sheng_wifi_sleep_radio(0);
        assert(!gSleepRadioOff && !last_power && !last_awdl && power_calls == previous);
        // Wake/cancellation during sleep entry must leave the radio on.
        assert(power(enable) == 0 && powered());
        during_power = [&](int enabled) { if (!enabled) sheng_wifi_sleep_radio(0); };
        sheng_wifi_sleep_radio(1);
        assert(!gSleepRadioOff && !gRadio.busy && powered() && last_power && last_awdl);
        during_power = nullptr;
        previous = power_calls;
        sheng_wifi_sleep_radio(0);
        assert(power_calls == previous);
        sheng_wifi_awdl_radio_power = nullptr; sheng_wifi_sleep_off_enabled = 0;
        off[2] = 1;
        puts("PASS: radio power ordering, sleep interleaving, explicit off and cancellation");
    }
    // Preceding kDisassociate that synchronously cleared physical.state to IDLE still drains worker teardown before kAssociate.
    rq = fixture(656, 32, 6);
    physical.state = NW_STA_IDLE; disconnect_queued = true; hold_disconnect = false; gLinkSuppressed = true;
    assert(associate(rq) == 0 && calls == 1 && !disconnect_queued && !gLinkSuppressed && sleep_ms == 10);
    // Stalled pending teardown after kDisassociate times out kAssociate instead of overwriting the disconnect slot.
    rq = fixture(656, 32, 6);
    physical.state = NW_STA_IDLE; disconnect_queued = true; hold_disconnect = true; gLinkSuppressed = true;
    assert(associate(rq) == ETIMEDOUT && calls == 0 && sleep_ms == 2000);
    hold_disconnect = false; disconnect_queued = false; gLinkSuppressed = false;
    {
        // Pause the first JOIN in IOSleep and finish the competing request
        // on another thread. No wall-clock assumptions or real radio calls.
        enum Cancel { Leave, Deauth, Off, Restart, Sleep, Resume };
        for (bool switching : {false,true}) {
            for (auto action : {Leave,Deauth,Off,Restart,Sleep,Resume}) {
                auto next = fixture(656, switching ? 0 : 32, switching ? 0 : 6);
                put32(8,1);
                physical.state = switching ? NW_STA_UP : NW_STA_IDLE;
                disconnect_queued = !switching;
                hold_disconnect = action == Leave;
                gLinkSuppressed = !switching;
                sheng_wifi_sleep_off_enabled = 1;
                during_sleep = [&] {
                    std::thread contender([&] {
                        assert(associate(next)==EBUSY);
                        if (action==Leave || action==Deauth) {
                            assert(!set_req(action==Leave ? kDisassociate : kDeauth));
                        } else if (action==Off || action==Restart) {
                            off[2]=0; assert(!power(pr));
                            if (action==Restart) { off[2]=1; assert(!power(pr)); }
                        } else {
                            sheng_wifi_sleep_radio(1);
                            if (action==Resume) sheng_wifi_sleep_radio(0);
                        }
                    });
                    contender.join();
                };
                const int expected = action==Off || action==Sleep ? ENETDOWN : ECANCELED;
                assert(associate(next)==expected && !calls && !during_sleep);
                assert(!gJoinPending && !gProfile.changing && !gProfile.leaving && !(if_flags & IFF_RUNNING));
                assert(sleep_ms <= 20 && !gRadio.busy);
                if (hold_disconnect) {
                    assert(disconnect_queued && sleep_ms==10);
                    hold_disconnect=false;
                }
                for (const auto &event : sent)
                    assert(event.code!=kEvAssocDone && event.code!=KEV_DL_LINK_ON);
                if (action==Off) { off[2]=1; assert(!power(pr)); }
                if (action==Sleep) sheng_wifi_sleep_radio(0);
                assert(powered() && !gSleepRadioOff);
                assert(!associate(next) && calls==1 && gJoinPending && !gLinkSuppressed);
                assert(had_key!=switching);
            }
        }
        sheng_wifi_sleep_off_enabled=0;
        // Leave exactly while the module is accepting the selection. Its
        // single request slot must end with DISCONNECT and only one result.
        auto next = fixture(656,0,0);
        put32(8,1);
        during_connect = [&] { assert(!set_req(kDisassociate)); };
        assert(associate(next)==ECANCELED && calls==1 && disconnects==2 && disconnect_queued);
        assert(!gJoinPending && gLinkSuppressed && gAssocResult==kAssocFailed);
        assert(sent.size()==5 && sent.back().code==kEvAssocDone);
        on_connect_done(NW_RES_OK);
        assert(sent.size()==5 && !(if_flags & IFF_RUNNING));
        IOSleep(10);
        assert(!associate(next) && calls==2 && gJoinPending && !gLinkSuppressed);
        // A leave already in progress must also exclude a new selection.
        during_disconnect = [&] { assert(associate(next)==EBUSY); };
        assert(!set_req(kDeauth) && !gProfile.leaving && !gJoinPending);
        during_disconnect=nullptr;
        (void)fixture(656,0,0);
        puts("PASS: bounded JOIN cancellation by leave, power cycles and sleep, in-flight teardown and fresh retry");
    }
    // Connection ID, protocol cleanup complete, DHCP allow, and channels info IOCTLs.
    gConnectionId = 0; gLastCleanedConnectionId = 0;
    physical.state = NW_STA_UP; gJoinPending = true; on_connect_done(NW_RES_OK);
    assert(gConnectionId == 1);
    uint32_t cid = 0; apple80211req crq = {sizeof cid, reinterpret_cast<user_addr_t>(&cid)};
    assert(connection_id_get(crq) == 0 && cid == 1);
    apple80211req pcrq = {sizeof cid, reinterpret_cast<user_addr_t>(&cid)};
    assert(protocol_cleanup_set(pcrq) == 0 && gLastCleanedConnectionId == 1);
    // kVirtualIfState (503) SET on en0: 20-byte apple80211_virtual_if_state required.
    {
        memset(gVirtualIfState, 0, sizeof gVirtualIfState);
        uint32_t vif[5] = {1u, 6u, 1u, 149u, 0x10u};
        apple80211req vrq = {sizeof vif, reinterpret_cast<user_addr_t>(vif)};
        assert(virtual_if_state_set(vrq) == 0);
        assert(gVirtualIfState[0] == 1u && gVirtualIfState[1] == 6u && gVirtualIfState[3] == 149u);
        vrq.req_len = 16; assert(virtual_if_state_set(vrq) == EINVAL);
        vrq.req_len = 24; assert(virtual_if_state_set(vrq) == EINVAL);
        vrq.req_len = 20; vrq.req_data = 0; assert(virtual_if_state_set(vrq) == EINVAL);
        vrq.req_data = reinterpret_cast<user_addr_t>(vif); copy_fault = true;
        assert(virtual_if_state_set(vrq) == EFAULT);
        copy_fault = false;
    }
    apple80211req drq = {0, 0, 0, 77};
    assert(dhcp_allow_get(drq) == 0 && drq.req_val == 0);
    uint8_t chbuf[32]; memset(chbuf, 0xaa, sizeof chbuf);
    apple80211req chq = {sizeof chbuf, reinterpret_cast<user_addr_t>(chbuf)};
    assert(get_req(kChannelsInfo, chq) == 0);
    uint32_t ch_ver = 0; uint16_t ch_cnt = 0xffff;
    memcpy(&ch_ver, chbuf, 4); memcpy(&ch_cnt, chbuf + 0xc, 2);
    assert(ch_ver == 1 && ch_cnt == 0);
    {
        sheng_wifi_channel_info info{};
        channels_list basic{};
        apple80211req detail = {sizeof info, reinterpret_cast<user_addr_t>(&info)};
        apple80211req list = {sizeof basic, reinterpret_cast<user_addr_t>(&basic)};
        assert(!get_req(kChannelsInfo, detail) && info.version == 1 && !info.count);
        assert(!get_req(kSupportedChannels, list) && basic.version == 1 && basic.count == 38);
        channels = {{2412, 0, 0, NW_BAND_2GHZ, 1, 0, 0},
                    {5260, NW_CHAN_NO_IR | NW_CHAN_RADAR, 0, NW_BAND_5GHZ, 52, 0, 0},
                    {5180, NW_CHAN_INDOOR, 0, NW_BAND_5GHZ, 36, 0, 0},
                    {5200, NW_CHAN_DISABLED, 0, NW_BAND_5GHZ, 40, 0, 0},
                    {5955, 0, 0, NW_BAND_6GHZ, 1, 0, 0}};
        assert(!get_req(kChannelsInfo, detail) && !get_req(kHwSupportedChannels, list));
#if SHENG_WIFI_ETHERNET
        assert(info.count == 3 && basic.count == 3);
        for (unsigned i = 0; i < info.count; ++i)
            assert(info.channel[i] == basic.list[i].channel && info.bitmap[i] == basic.list[i].flags);
        assert(info.spec[0] == 0x1001 && info.spec[1] == 0xd034 && info.spec[2] == 0xd024);
        assert(info.dfs[1] && info.passive[1] && !(info.bitmap[1] & SHENG_APPLE80211_C_FLAG_ACTIVE));
        assert(info.indoor[2] && !info.passive[2] && info.width80[2] && !info.width80[0]);
        channels = {{5180, NW_CHAN_DISABLED, 0, NW_BAND_5GHZ, 36, 0, 0}};
        assert(!get_req(kSupportedChannels, list) && !basic.count);
#else
        assert(info.count == 0 && basic.count == 38);
#endif
        channels.clear();
        list.req_len = 8 + sizeof(channel);
        assert(!get_req(kSupportedChannels, list) && basic.count == 1);
        heap_failure = true;
        assert(get_req(kSupportedChannels, list) == ENOMEM);
        heap_failure = false;
    }
    // kPowerSave SET/GET, SHENG_PM_LOW_POWER policy integration, DMA trim on entry, and PS joined-scan throttle (never drops link/power).
    {
        gPowerSaveMode = 0; sheng_power_mode = SHENG_PM_AUTO; pool_trims = 0;
        const int pcalls0 = power_calls, disc0 = disconnects;
        apple80211req psq = {0, 0, 0, 99};
        assert(powersave_get(psq) == 0 && psq.req_val == 0);
        // Low Power Mode enables effective power save without mutating explicit kPowerSave or dropping link/power.
        sheng_power_mode = SHENG_PM_LOW_POWER;
        assert(powersave_get(psq) == 0 && psq.req_val == 1);
        sheng_power_mode = SHENG_PM_AUTO;
        assert(powersave_get(psq) == 0 && psq.req_val == 0);
        // Explicit SET via req_val, 4B buffer, 8B {version, val} buffer, Apple80211 MAX_THROUGHPUT (7), and invalid >7 rejection.
        apple80211req pss = {0, 0, 0, 1};
        assert(powersave_set(pss) == 0 && pool_trims == 1 && powersave_get(psq) == 0 && psq.req_val == 1);
        uint32_t ps8[2] = {1, 2}; apple80211req pss8 = {sizeof ps8, reinterpret_cast<user_addr_t>(ps8)};
        assert(powersave_set(pss8) == 0 && pool_trims == 1 && powersave_get(psq) == 0 && psq.req_val == 2);
        apple80211req pss7 = {0, 0, 0, 7};
        assert(powersave_set(pss7) == 0 && powersave_get(psq) == 0 && psq.req_val == 7);
        uint32_t ps4 = 8; apple80211req pss4 = {sizeof ps4, reinterpret_cast<user_addr_t>(&ps4)};
        assert(powersave_set(pss4) == EINVAL && powersave_get(psq) == 0 && psq.req_val == 7);
        ps4 = 0; assert(powersave_set(pss4) == 0 && powersave_get(psq) == 0 && psq.req_val == 0);
        assert(power_calls == pcalls0 && disconnects == disc0);
        // Joined background scan is served from cache for 60 s under PS (1/2) or LPM, but NOT throttled to 60 s under MAX_THROUGHPUT (7).
        gPower = true; gLinkSuppressed = false; physical.state = NW_STA_UP;
        mock_bss_count = 3; mock_now_ms = 200000; gLinkUpMs = 100000; gLastPsScanMs = 175000;
        sheng_power_mode = SHENG_PM_LOW_POWER;
        const unsigned sc0 = scan_calls;
        allocation_failure = true;
        assert(scan(sr) == ENOMEM && scan_calls == sc0 && gScan.phase == ScanPhase::Idle && !gScan.ticket);
        allocation_failure = false;
        assert(scan(sr) == 0 && scan_calls == sc0);   // 25 s < 60 s -> throttled to cache
        void *late = scheduled;
        sheng_power_mode = SHENG_PM_AUTO; gPowerSaveMode = 7;
        memset(&gAir, 0, sizeof gAir);
        assert(scan(sr) == 0 && scan_calls == sc0 + 1);
        on_scan_done(1);
        assert(gLastPsScanMs == 200000 && gAir.every_ms == 200000);
        const auto completed = sent.size();
        cached_scan_done(nullptr, late);
        assert(sent.size() == completed); // radio finished before the cache timer
        mock_now_ms = 240000; gPowerSaveMode = 0; sheng_power_mode = SHENG_PM_LOW_POWER;
        memset(&gAir, 0, sizeof gAir);
        assert(scan(sr) == 0 && scan_calls == sc0 + 1); // 40 s < 60 s under LPM -> throttled to cache
        mock_now_ms = 265000;
        memset(&gAir, 0, sizeof gAir);
        assert(scan(sr) == 0 && scan_calls == sc0 + 2); // 65 s >= 60 s -> on-air scan allowed
        sent.clear(); on_scan_done(0); on_scan_cache_updated();
        assert(sent.size() == 1 && sent[0].code == kEvScanDone && gScan.phase == ScanPhase::Idle && !gAir.every_ms);
        assert(gLastPsScanMs == 200000); // failed scans cannot start a new throttle interval
        scan_error = -1;
        assert(scan(sr) == ENETDOWN && gScan.phase == ScanPhase::Idle && gLastPsScanMs == 200000);
        scan_error = 0;
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio);
        assert(abort_scan() == 0 && gScan.phase == ScanPhase::Aborted && scan(sr) == EBUSY);
        on_scan_done(1); on_scan_cache_updated();
        assert(gLastPsScanMs == 200000 && !gAir.every_ms && sent.size() == 2);
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio);
        const unsigned running = scan_calls;
        assert(scan(sr) == 0 && scan_calls == running && gScan.phase == ScanPhase::Radio);
        sent.clear(); on_scan_done(1); on_scan_cache_updated(); on_scan_cache_updated();
        assert(sent.size() == 2 && sent[0].code == kEvScanDone && sent[1].code == kEvScanCacheUpdated);
        assert(gAir.every_ms == 265000 && gLastPsScanMs == 265000);
        assert(scan(sr) == 0 && gScan.ticket); // cached response outstanding
        mock_now_ms += 65000;
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio);
        sent.clear(); cached_scan_done(nullptr, scheduled);
        assert(gScan.phase == ScanPhase::Radio && sent.empty());
        on_scan_done(1); on_scan_cache_updated();
        assert(gAir.every_ms == mock_now_ms && sent.size() == 2 && gScan.phase == ScanPhase::Idle);
        mock_now_ms += 65000;
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio);
        post_link_down(true, 0); sent.clear();
        assert(gScan.phase == ScanPhase::Draining && scan(sr) == EBUSY);
        on_scan_done(1); on_scan_cache_updated();
        assert(!gAir.every_ms && !gLastPsScanMs && sent.empty() && gScan.phase == ScanPhase::Idle);
        gLinkUpMs = mock_now_ms; sent.clear();
        const unsigned timer0 = timers;
        assert(scan(sr) == 0 && scan(sr) == 0 && timers == timer0 + 1);
        late = scheduled;
        post_link_down(true, 0); sent.clear();
        cached_scan_done(nullptr, late);
        assert(sent.empty());
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Idle);
        cached_scan_done(nullptr, late); // an older response cannot consume a newer request
        assert(sent.empty());
        cached_scan_done(nullptr, scheduled); cached_scan_done(nullptr, scheduled);
        assert(sent.size() == 1 && sent[0].code == kEvScanDone);
        sent.clear();
        assert(scan(sr) == 0 && abort_scan() == 0);
        cached_scan_done(nullptr, scheduled); assert(sent.empty());
        mock_now_ms += 65000; gLastPsScanMs = mock_now_ms - 5000;
        scan_wire[16] = 4; memcpy(scan_wire + 20, "test", 4);
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio && gScan.length == 4);
        on_scan_done(1); on_scan_cache_updated();
        assert(!gAir.every_ms && gLastPsScanMs == mock_now_ms - 5000 && sent.size() == 2);
        scan_wire[16] = 33; assert(scan(sr) == EINVAL && gScan.phase == ScanPhase::Idle);
        memset(scan_wire, 0, sizeof scan_wire);

        uint8_t directed_wire[128]{};
        directed_wire[16] = 4; memcpy(directed_wire + 20, "test", 4);
        apple80211req directed = {sizeof directed_wire, reinterpret_cast<user_addr_t>(directed_wire)};
        // Pause inside the real event path after the final ticket and power checks.
        // Another thread must never be able to start a radio scan behind this event.
        sent.clear();
        assert(scan(sr) == 0 && gScan.ticket);
        late = scheduled;
        unsigned attempts = 0;
        before_post = [&]() {
            ++attempts;
            const unsigned submitted = scan_calls;
            std::thread contender([&]() {
                assert(scan(directed) == EBUSY && scan(sr) == EBUSY);
                assert(scan_calls == submitted && gScan.phase == ScanPhase::Posting);
            });
            contender.join();
        };
        cached_scan_done(nullptr, late);
        assert(attempts == 1 && sent.size() == 1 && sent[0].code == kEvScanDone);
        sent.clear();
        assert(scan(directed) == 0 && gScan.phase == ScanPhase::Radio);
        cached_scan_done(nullptr, late); assert(sent.empty());
        on_scan_done(1); on_scan_done(1);
        assert(attempts == 2 && sent.size() == 1 && sent[0].code == kEvScanDone);
        before_post = nullptr;
        on_scan_cache_updated(); on_scan_cache_updated();
        assert(sent.size() == 2 && sent[1].code == kEvScanCacheUpdated);

        // Reentry can cancel work or clear the cache without releasing the
        // reservation for the event already being delivered.
        sent.clear();
        assert(scan(sr) == 0 && gScan.ticket);
        before_post = [&]() {
            assert(abort_scan() == 0 && clear_cache() == 0 && scan(directed) == EBUSY);
        };
        fail_event = kEvScanDone;
        cached_scan_done(nullptr, scheduled);
        assert(sent.empty() && gScan.phase == ScanPhase::Idle && !gScan.ticket);
        before_post = nullptr;
        assert(scan(directed) == 0); on_scan_done(1); on_scan_cache_updated();
        assert(sent.empty() && gScan.phase == ScanPhase::Idle);
        fail_event = 0;

        // Concurrent submission of another request cannot steal a pending
        // timer or release its caller's reservation. A failed radio request
        // still owes the original cached caller exactly one completion.
        gLastPsScanMs = mock_now_ms;
        on_arm = [&]() { assert(scan(directed) == EBUSY && scan(sr) == EBUSY); };
        assert(scan(sr) == 0 && gScan.ticket);
        on_arm = nullptr;
        late = scheduled;
        scan_error = -1;
        on_submit = [&]() {
            assert(scan(directed) == EBUSY && scan(sr) == EBUSY);
            cached_scan_done(nullptr, late);
            assert(sent.empty());
        };
        assert(scan(directed) == ENETDOWN && !gScan.ticket && gScan.phase == ScanPhase::Idle);
        on_submit = nullptr; scan_error = 0;
        cached_scan_done(nullptr, late);
        assert(sent.size() == 1 && sent[0].code == kEvScanDone);
        sent.clear();
        on_submit = [&]() {
            on_scan_done(1); on_scan_cache_updated();
            assert(scan(directed) == EBUSY);
        };
        assert(scan(directed) == 0 && gScan.phase == ScanPhase::Idle && sent.size() == 2);
        on_submit = nullptr; sent.clear();

        // Matching names and covered channels share one station submission.
        // A different target must retry rather than receive the first scan's event.
        directed_wire[0x44] = 2;
        directed_wire[0x4c] = 1; directed_wire[0x50] = SHENG_WIFI_CHANNEL_2GHZ;
        directed_wire[0x58] = 6; directed_wire[0x5c] = SHENG_WIFI_CHANNEL_2GHZ;
        const unsigned before_merge = scan_calls;
        assert(scan(directed) == 0 && gScan.count == 2 && gScan.mhz[1] == 2437);
        directed_wire[0x44] = 1;
        assert(scan(directed) == 0 && scan(sr) == 0);
        directed_wire[0x4c] = 11; assert(scan(directed) == EBUSY);
        directed_wire[0x4c] = 1;
        directed_wire[20] = 'X'; assert(scan(directed) == EBUSY);
        directed_wire[20] = 't';
        directed_wire[0x44] = 0; assert(scan(directed) == EBUSY);
        assert(scan_calls == before_merge + 1);
        on_scan_done(1); on_scan_cache_updated();
        assert(sent.size() == 2 && !gAir.every_ms);
        sent.clear();
        scan_wire[0x34] = kScanTypeCached;
        assert(scan(sr) == 0 && !gScan.ticket && scan_calls == before_merge + 1);
        scan_wire[0x34] = 0;
        assert(scan(sr) == 0 && gScan.ticket && clear_cache() == 0);
        cached_scan_done(nullptr, scheduled); assert(sent.empty() && !gLastPsScanMs);

        // Power off invalidates queued timers even when the test join
        // suppresses disconnect_user. Drain an old station completion after
        // power on without consuming or refreshing a new scan.
        gLastPsScanMs = mock_now_ms; gKeepJoin = true;
        assert(scan(sr) == 0 && gScan.ticket);
        late = scheduled;
        off[2] = 0; assert(power(pr) == 0 && scan(directed) == ENETDOWN);
        off[2] = 1; assert(power(pr) == 0);
        sent.clear(); cached_scan_done(nullptr, late); assert(sent.empty());
        gLinkUpMs = mock_now_ms - 60000;
        assert(scan(directed) == 0);
        off[2] = 0; assert(power(pr) == 0);
        off[2] = 1; assert(power(pr) == 0);
        sent.clear();
        assert(scan(directed) == EBUSY && gScan.phase == ScanPhase::Draining);
        on_scan_done(1); on_scan_cache_updated();
        assert(sent.empty() && gScan.phase == ScanPhase::Idle && !gLastPsScanMs);
        assert(scan(sr) == 0 && gScan.ticket);
        late = scheduled;
        sheng_wifi_sleep_off_enabled = 1;
        sheng_wifi_sleep_radio(1); assert(powered() && scan(sr) == ENETDOWN);
        sheng_wifi_sleep_radio(0); cached_scan_done(nullptr, late); assert(sent.empty());
        gKeepJoin = false;
        assert(scan(sr) == 0 && gScan.ticket);
        late = scheduled; on_scan_done(1); // unsolicited station completion
        assert(sent.empty() && gScan.ticket);
        cached_scan_done(nullptr, late);
        assert(sent.size() == 1 && sent[0].code == kEvScanDone && !gScan.ticket && !gScan.issuing);

        // A connected scan remains UP while scan_done is pending. Reaching
        // the deadline during that station step cannot let B consume A's event.
        physical.state = NW_STA_UP; mock_bss_count = 1;
        clear_cache(); gLinkUpMs = mock_now_ms - 60000; sent.clear();
        directed_wire[20] = 'A';
        assert(scan(directed) == 0 && gScan.phase == ScanPhase::Radio);
        mock_awake_ms += 21000; mock_now_ms += 21000;
        completed_step_ms = mock_awake_ms - 1;
        directed_wire[20] = 'B';
        assert(scan(directed) == EBUSY && sent.empty());
        on_scan_done(0);
        completed_step_ms = mock_awake_ms;
        assert(sent.size() == 1 && scan(directed) == 0 && gScan.phase == ScanPhase::Radio);
        on_scan_done(1);
        assert(sent.size() == 2 && gScan.phase == ScanPhase::Idle);

        // Software timeout while cfg80211 still owns the scan. A second
        // completion must be consumed before another scan can be accepted.
        sent.clear(); clear_cache(); directed_wire[20] = 'A';
        assert(scan(directed) == 0);
        hardware_scanning = true;
        mock_awake_ms += 20000; mock_now_ms += 20000;
        on_scan_done(0); sheng_wifi_drain_step();
        directed_wire[20] = 'B';
        assert(sent.size() == 1 && scan(directed) == EBUSY);
        mock_awake_ms += 2000; completed_step_ms = mock_awake_ms;
        sheng_wifi_drain_step();
        assert(scan(directed) == EBUSY);
        hardware_scanning = false;
        on_scan_done(1); on_scan_cache_updated();
        assert(scan(directed) == EBUSY && sent.size() == 1);
        sheng_wifi_drain_step();
        assert(scan(directed) == 0);
        on_scan_done(1);
        assert(sent.size() == 2 && gScan.phase == ScanPhase::Idle);

        // Missing callbacks must not strand the board. Sleep is not part of
        // the worker deadline. Neither teardown nor a live scan can be bypassed.
        sent.clear();
        physical.state = NW_STA_IDLE; mock_bss_count = 0;
        assert(scan(sr) == 0); post_link_down(true, 0); sent.clear();
        mock_now_ms += 60000; mock_awake_ms += 20999;
        assert(scan(sr) == EBUSY && gScan.phase == ScanPhase::Draining);
        ++mock_awake_ms;
        assert(scan(sr) == EBUSY); // overdue, but the station worker has not drained
        completed_step_ms = mock_awake_ms;
        disconnect_queued = true; assert(scan(sr) == EBUSY);
        disconnect_queued = false;
        physical.state = NW_STA_SCANNING; assert(scan(sr) == EBUSY);
        physical.state = NW_STA_IDLE; assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio);
        assert(abort_scan() == 0); mock_awake_ms += 21000; completed_step_ms = mock_awake_ms;
        assert(scan(sr) == 0 && gScan.phase == ScanPhase::Radio && sent.empty());
        mock_awake_ms += 21000; completed_step_ms = mock_awake_ms;
        const unsigned lost = scan_calls;
        assert(scan(sr) == 0 && scan_calls == lost + 1 && sent.empty());
        on_scan_done(1); assert(sent.size() == 1 && gScan.phase == ScanPhase::Idle);
        mock_bss_count = 0; sheng_power_mode = SHENG_PM_AUTO;
    }
    {
        auto open = fixture(656, 0, 0);
        physical.state = NW_STA_UP;
        sheng_wifi_sleep_off_enabled = 0;
        const int before = power_calls;
        sheng_wifi_sleep_radio(1); sheng_wifi_sleep_radio(0);
        assert(physical.state == NW_STA_UP && power_calls == before && !disconnects);
        have_m3 = true; sheng_wifi_sleep_off_enabled = 2;
        hold_disconnect = true;
        sheng_wifi_sleep_radio(1);
        assert(!enter_count && !gSleepM3 && gSleepRadioOff && sleep_ms == 2000);
        assert(!sheng_wifi_sleep_ready());
        hold_disconnect = false; IOSleep(10);
        sheng_wifi_sleep_radio(0);
        assert(!exit_count && last_power && !gSleepRadioOff);
        for (bool user_off : {false, true}) {
            open = fixture(656, 0, 0);
            physical.state = NW_STA_UP;
            delay_exit = true;
            const unsigned submits = exit_count;
            sheng_wifi_sleep_radio(1);
            assert(gSleepM3 && m3_state == NW_M3_SUSPENDED && !last_power);
            assert(sheng_wifi_sleep_ready());
            const int asleep = power_calls;
            sheng_wifi_sleep_radio(0);
            assert(gRadio.resumePending && gSleepRadioOff && !gRadio.busy && sheng_wifi_sleep_stats[3]);
            assert(!sheng_wifi_sleep_ready());
            assert(power_calls == asleep && exit_count == submits + 1);
            assert(associate(open) == ENETDOWN && !calls);
            finish_pending_wake();
            assert(exit_count == submits + 1 && power_calls == asleep);
            if (user_off) {
                uint32_t words[] = {1, 1, 0};
                apple80211req off = {sizeof words, reinterpret_cast<user_addr_t>(words)};
                assert(power(off) == 0 && !powered());
            }
            m3_state = NW_M3_AWAKE;
            finish_pending_wake(); finish_pending_wake();
            assert(!gSleepM3 && !gRadio.resumePending && !gSleepRadioOff && !sheng_wifi_sleep_stats[3]);
            assert(power_calls == asleep + !user_off && last_power == !user_off && exit_count == submits + 1);
        }
        puts("PASS: keep-link sleep, teardown before M3, late M3 completion, no duplicate wake or user-off override");
    }
    puts("PASS: scan event interleaving, reentry, coalescing, stale tickets, abort, link down, power, sleep and delivery failures");
    puts("PASS: wire layouts, credentials, real duplicate/switch joins, pending result, full async success/failure events, unauthorized callback rejection, idempotent power, teardown drain, power save and Apple80211 status IOCTLs");
}
'''
unit = prefix + '#include <initializer_list>\n' + types + state + notifications + callbacks + startup + dispatch + observations + fixtures
(out / 'test.cpp').write_text(unit)
for ethernet, native_eap in ((0, False), (1, False), (1, True)):
    print(f'SHENG_WIFI_ETHERNET={ethernet}, native EAP={native_eap}', flush=True)
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-O1', '-g', '-pthread',
                    '-fsanitize=address,undefined', '-fno-sanitize-recover=all', f'-DSHENG_WIFI_ETHERNET={ethernet}',
                    *(['-DSHENG_WIFI_NATIVE_EAP=1'] if native_eap else []),
                    '-I', str(root / 'drivers/Ath12kWifi/include'), '-I', str(root / 'package'),
                    str(out / 'test.cpp'), *open_objects, '-o', str(out / 'test')], check=True)
    subprocess.run([str(out / 'test')], check=True, timeout=30)
(out / 'report.json').write_text(json.dumps({
    'passed': True, 'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
    'open_station_and_frontend': True, 'supplicant_command_sink_simulated': True,
    'join_cancellation_simulated': True, 'iouc_completion_simulated': True,
    'copyin_and_station_substituted': True, 'hardware_verified': False,
}, indent=2) + '\n')
