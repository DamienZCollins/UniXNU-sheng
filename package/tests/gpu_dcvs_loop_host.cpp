// SPDX-License-Identifier: BSD-2-Clause-Patent
// Exercise the production GPU worker with synthetic time, counters and HFI votes.
#include <cassert>
#include <cstdio>
#include <cstring>
#include "../GpuDcvsPolicy.h"
#include "../ThermalPolicy.h"

#define GP_RO_CONST
using wait_result_t = int;
struct ShengGmuIo {
    void *cookie;
    void write32(void *, unsigned, unsigned, unsigned) {}
    int read32(void *, unsigned, unsigned, uint32_t *out) { *out = 0; return 0; }
    void barrier(void *) {}
};
static struct { ShengGmuIo io; } gColdDevice;
enum { ShengGmuCore, kGxStatus, kIfpcFlagWanted, kIfpcFlagEnabled, kIfpcFlagLoadKeepalive, kIfpcFlagPaused,
       A740_CP_RB_RPTR, A740_CP_RB_WPTR };
static unsigned kGmuReg(unsigned r) { return r; }
static unsigned bootArg(const char *name, unsigned def) {
    return !std::strcmp(name, "gpu-dcvs-boost-ms") ? 1000u : def;
}
static uint32_t native_gpu_perf_vote[2] = {8, 0}, native_gpu_dcvs[16], native_gpu_dcvs_extra[5];
static uint32_t native_gpu_dcvs_windows[8], native_gpu_ifpc[5], native_gpu_dcvs_log_count, native_gpu_dcvs_reasons[9];
static uint64_t native_gpu_dcvs_log[256][2], gDcvsLastDisplayWait, gDcvsPendingDisplayWait;
static bool gDcvsDisplayWake, have = true;
static uint64_t now = 5000000000ull, busy;
static unsigned step, wakeCount;
static uint32_t sheng_gpu_busy_pm;
#define OPTIONAL __attribute__((weak))
OPTIONAL uint32_t sheng_system_sleeping, sheng_thermal_pressure_level, sheng_bright_save;
OPTIONAL uint32_t native_thermal_info[9] = {2}, native_adreno_method_stats[22][4], native_hid_input_events[8];
OPTIONAL int32_t native_keyboard_hid_stats[6];
OPTIONAL uint32_t native_external_display_active, native_legacy_panel_off;
static uint64_t mach_absolute_time() { return now; }
static uint64_t gpuBusyTicks() { return busy; }
static void nanoseconds_to_absolutetime(uint64_t a, uint64_t *b) { *b = a; }
static void absolutetime_to_nanoseconds(uint64_t a, uint64_t *b) { *b = a; }
OPTIONAL uint32_t native_adreno_submit_count() { return 0; }
OPTIONAL bool sheng_sched_has_active_gpu_render() { return false; }
static uint32_t sheng_power_read_mode() { return SHENG_GPU_PM_HIGH_POWER; }
static bool ifpcFlag(unsigned) { return false; }
static void ifpcPauseForLoad() { assert(false); }
static void ifpcResumeFromLoad() { assert(false); }
static bool sheng_gpu_ifpc_should_pause(...) { return false; }
static void gpuPerfTick(uint64_t) { assert(false); }
static bool gxOn() { return false; }
static bool gmuAhbClean() { return false; }
static uint32_t gpuRd(unsigned) { assert(false); return 0; }
static bool ringPendingNoMmio() { return false; }
static void boot_latency_record(...) {}
static bool gpuVote(unsigned level) {
    assert(!sheng_system_sleeping && level >= 1 && level <= 8);
    native_gpu_perf_vote[0] = level;
    return true;
}
static void sheng_gpu_sleep_quiesce() { native_gpu_perf_vote[0] = 1; }
static void IOSleep(unsigned ms) {
    assert(ms == 50 && sheng_system_sleeping);
    ++wakeCount;
    sheng_system_sleeping = 0;
}
static ShengThermalBoostSnapshot ts;
OPTIONAL bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *out) { *out = ts; return have; }
struct Stop {};
static bool waitForGpuDemand(bool, unsigned, uint64_t) {
    // Vote observed at the start of each window, before injecting the next sample.
    static const unsigned expected[] = {8, 1, 1, 1, 1, 8, 5, 5, 2, 1, 8, 1, 1, 8};
    assert(step < sizeof expected / sizeof *expected && native_gpu_perf_vote[0] == expected[step]);
    now += 16000000ull;
    if (step != 11) busy += 307200; // saturated 19.2 MHz counter, except the first quiet window after wake
    ts = {};
    ts.sample_count = step + 1;
    ts.sample_ns = now;
    ts.gpu_mc = 60000;
    have = true;
    sheng_thermal_pressure_level = 0;
    switch (step++) {
        case 0: ts.gpu_mc = 95000; break;
        case 1: have = false; break;
        case 2: ts.over_any = THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU); break;
        case 3: ts.gpu_mc = 91000; break;
        case 4: ts.gpu_mc = 90000; break;
        case 5: ts.sample_ns -= 2000000001ull; break;
        case 6: ts.sample_ns += 100000001ull; break;
        case 7: ts.pressure_level = 3; break;
        case 8: sheng_thermal_pressure_level = 4; break;
        case 9: ++native_hid_input_events[6]; break;
        case 10: sheng_system_sleeping = 1; break;
        case 11: assert(wakeCount == 1); break;
        case 12: ++native_hid_input_events[6]; break;
        default: throw Stop{};
    }
    return false;
}

#include "gpu_worker.inc"

int main() {
    try { gpuDcvsThread(nullptr, 0); } catch (const Stop &) {}
    assert(step == 14 && wakeCount == 1);
    std::puts("PASS gpuDcvsThread (partial, stale, future, lost, live and snapshot pressure, PM recovery)");
}
