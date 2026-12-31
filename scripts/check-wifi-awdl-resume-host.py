#!/usr/bin/env python3
"""Run AWDL board attachment, power callbacks and the mode sysctl with mock KPIs."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
pkg = root / 'package'
wifi = root / 'drivers/Ath12kWifi'
src = (pkg / 'WifiAwdl.cpp').read_text()
diag = (pkg / 'BootDiagExport.c').read_text()
bridge = (wifi / 'src/nw_awdl_bridge.c').read_text()
builder = (root / 'scripts/build-ath12k-wifi.py').read_text()


def section(source, begin, end):
    start = source.index(begin)
    return source[start:source.index(end, start)]


keep = section(builder, 'keep = {', 'objs = [')
for symbol in ('_nw_awdl_get_dp_mode', '_nw_awdl_set_dp_mode'):
    assert repr(symbol) in keep, symbol
assert 'src/nw_awdl_bridge.c' in (wifi / 'tools/sources.txt').read_text().splitlines()
oid = section(diag, 'SYSCTL_PROC(_kern, OID_AUTO, unixnu_awdl_dp_mode,', ');')
assert 'CTLFLAG_RW' in oid and 'CTLFLAG_ANYBODY' not in oid

board = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include "WifiAwdlCore.h"
#include "WifiAwdl.h"
using IOLock = bool;
using IOReturn = int;
using natural_t = unsigned;
using vm_size_t = size_t;
enum { kIOReturnSuccess, kIOMessageSystemWillSleep, kIOMessageSystemHasPoweredOn, kIOMessageSystemWillNotSleep };
struct IOService { static bool getPMRootDomain() { return true; } };
static unsigned allocations, failAt, live, attaches, registrations, notifications, enabled, available;
static bool controller, attachOK;
static void *IOMallocData(size_t bytes) {
    if (++allocations == failAt) return nullptr;
    ++live;
    return calloc(1, bytes);
}
static void IOFreeData(void *p, size_t) { assert(live && p); --live; free(p); }
static IOLock *IOLockAlloc() { return static_cast<IOLock *>(IOMallocData(sizeof(IOLock))); }
static void IOLockFree(IOLock *p) { assert(!*p); IOFreeData(p, sizeof *p); }
static void IOLockLock(IOLock *p) { assert(!*p); *p = true; }
static void IOLockUnlock(IOLock *p) { assert(*p); *p = false; }
static bool PE_parse_boot_argn(const char *name, unsigned *v, size_t n) {
    assert(!strcmp(name, "awdl") && n == sizeof *v); *v = enabled; return true;
}
static void postAwdlEvent(void *, uint32_t code, const void *arg, size_t n) {
    if (code == SHENG_A80211_EV_DRIVER_AVAILABLE) {
        assert(arg && n == sizeof available);
        memcpy(&available, arg, n);
    }
}
static sheng_awdl_ops kAwdlOps{};
static const nw_wifi_awdl_events kAwdlDriverEvents{};
static bool sheng_ethernet_awdl_mac(uint8_t out[6]) {
    if (!controller) return false;
    memset(out, 2, 6); return true;
}
static void awdlLog(int, const char *, ...) {}
static void awdlOutput() {}
static void awdlIoctlRequest() {}
static void awdlKernelRequest() {}
static bool sheng_ethernet_awdl_attach(void (*)(), void (*)(), void (*)()) {
    ++attaches; return attachOK;
}
extern "C" void nw_wifi_awdl_set_events(const nw_wifi_awdl_events *e) {
    assert(e && attachOK); ++registrations;
}
extern "C" void nw_wifi_status_get(nw_wifi_status *s) { *s = {}; }
static void drainAwdlNodes() {}
template<class T> static void registerSleepWakeInterest(T, void *, void *) { ++notifications; }
''' + section(src, 'IOLock *gAwdlLock;', 'uint32_t gAwdlNodeLogCount;') + \
    section(src, 'void clearAwdlNodes()', 'const sheng_awdl_ops kAwdlOps') + \
    section(src, 'IOReturn awdlSleepInterest(', '}  // namespace') + \
    section(src, 'extern "C" int sheng_wifi_awdl_ready(', '#else') + r'''
int main() {
    kAwdlOps.post_event = postAwdlEvent;
    const uint8_t mac[] = {2,1,2,3,4,5};
    assert(sheng_wifi_awdl_try_start(mac) && !sheng_wifi_awdl_ready() && !live);
    enabled = 1;
    sheng_wifi_awdl_panel_power(0);
    assert(!sheng_wifi_awdl_try_start(mac) && !live && !registrations);
    controller = true;
    for (unsigned i = 1; i <= 5; ++i) {
        failAt = i;
        allocations = 0;
        assert(!sheng_wifi_awdl_try_start(mac) && !live && !registrations);
        assert(!gAwdlState && !gAwdlNodes && !gAwdlLock && !gAwdlNodeLock);
    }
    failAt = 0;
    attachOK = true;
    assert(sheng_wifi_awdl_try_start(mac) && sheng_wifi_awdl_ready() && !available);
    unsigned count = attaches;
    assert(sheng_wifi_awdl_try_start(mac) && attaches == count && registrations == 1 && notifications == 1);
    sheng_wifi_awdl_sleep_quiesce();
    sheng_wifi_awdl_panel_power(1);
    assert(!available);
    awdlSleepInterest(nullptr, nullptr, kIOMessageSystemWillNotSleep, nullptr, nullptr, 0);
    assert(available);
    awdlSleepInterest(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    sheng_wifi_awdl_radio_power(0);
    awdlSleepInterest(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    sheng_wifi_awdl_panel_power(0);
    sheng_wifi_awdl_panel_power(1);
    assert(!available && !gAwdlState->power_on);
    sheng_wifi_awdl_radio_power(1);
    assert(available && gAwdlState->power_on);
    IOFreeData(gAwdlNodes, sizeof *gAwdlNodes);
    IOFreeData(gAwdlState, sizeof *gAwdlState);
    IOLockFree(gAwdlNodeLock);
    IOLockFree(gAwdlLock);
    assert(!live);
    puts("PASS: late awdl0, attachment rollback, one event binding, pre-attach blanking, cancelled and completed sleep");
}
'''

sysctl = r'''
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include "nw_abi.h"
''' + section(bridge, 'static uint32_t g_awdl_dp_mode =', 'static struct {') + \
    section(bridge, 'void nw_awdl_set_dp_mode(', 'void nw_awdl_get_dp_stats(') + r'''
struct request { const int *newptr; size_t newlen; int result; };
static unsigned enabled, ready, wakes, fault;
static int PE_parse_boot_argn(const char *key, unsigned *v, size_t n) {
    assert(!strcmp(key, "awdl") && n == sizeof *v); *v = enabled; return 1;
}
static int sysctl_handle_int(int oidp, int *value, int unused, struct request *req) {
    (void)oidp; (void)unused;
    req->result = *value;
    if (req->newptr) *value = *req->newptr;
    return fault ? EFAULT : 0;
}
static int is_ready(void) { return ready; }
static void wake(void) { ++wakes; }
static int (*probe)(void);
static void (*notify)(void);
static uint32_t (*read_mode)(void);
static void (*write_mode)(uint32_t);
#define sheng_wifi_awdl_ready (*probe)
#define sheng_wifi_wake (*notify)
#define nw_awdl_get_dp_mode (*read_mode)
#define nw_awdl_set_dp_mode (*write_mode)
#define SYSCTL_HANDLER_ARGS (int oidp, int arg1, int arg2, struct request *req)
''' + section(diag, 'static int unixnu_awdl_dp_mode SYSCTL_HANDLER_ARGS', 'static const char d_awdl_dp_mode') + r'''
#undef nw_awdl_get_dp_mode
#undef nw_awdl_set_dp_mode
int main(void) {
    struct request r = {0};
    #define RUN() unixnu_awdl_dp_mode(0, 0, 0, &r)
    enabled = 1;
    for (unsigned bits = 0; bits < 16; ++bits) {
        read_mode = bits & 1 ? nw_awdl_get_dp_mode : NULL;
        write_mode = bits & 2 ? nw_awdl_set_dp_mode : NULL;
        probe = bits & 4 ? is_ready : NULL;
        notify = bits & 8 ? wake : NULL;
        assert(RUN() == (bits == 15 ? EBUSY : ENOTSUP));
    }
    ready = 1;
    enabled = 0; assert(RUN() == ENOTSUP);
    enabled = 2; assert(RUN() == ENOTSUP);
    enabled = 1; assert(!RUN() && r.result == 1 && !wakes);
    int next = 4;
    r.newptr = &next;
    for (size_t n = 0; n < 9; ++n) {
        r.newlen = n;
        if (n != sizeof next) assert(RUN() == EINVAL);
    }
    r.newlen = sizeof next;
    fault = 1; assert(RUN() == EFAULT); fault = 0;
    next = -1; assert(RUN() == EINVAL);
    next = 5; assert(RUN() == EINVAL);
    assert(nw_awdl_get_dp_mode() == 1 && !wakes);
    for (next = 0; next <= 4; ++next) {
        assert(!RUN() && nw_awdl_get_dp_mode() == (unsigned)next);
        assert(wakes == (unsigned)next + 1u);
    }
    puts("PASS: AWDL mode exports, readiness, default 1, 16 symbol sets, invalid writes and 0..4 selection");
}
'''

with tempfile.TemporaryDirectory() as tmp:
    for compiler, lang, std, source in [('clang', 'c', 'c11', sysctl), ('clang++', 'c++', 'c++17', board)]:
        exe = Path(tmp) / 'model'
        subprocess.run([compiler, '-std=' + std, '-Wall', '-Wextra', '-Werror', '-O1', '-g',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-I' + str(pkg),
                        '-I' + str(wifi / 'include'), '-x', lang, '-', '-o', exe],
                       input=source, text=True, check=True)
        subprocess.run([exe], check=True, timeout=15)
