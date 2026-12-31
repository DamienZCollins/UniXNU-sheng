// SPDX-License-Identifier: BSD-2-Clause-Patent
// Production ThermalProbe with synthetic register windows and power transitions.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include "../ThermalProbe.h"

struct IOLock { std::mutex mutex; };
static IOLock lock;
static bool failLock;
static IOLock *IOLockAlloc() { return failLock ? nullptr : &lock; }
static void IOLockLock(IOLock *p) { p->mutex.lock(); }
static void IOLockUnlock(IOLock *p) { p->mutex.unlock(); }
static uint64_t nowNs = 1000000000ull;
static uint64_t mach_absolute_time() { return nowNs; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t; }
static int PE_parse_boot_argn(const char *key, void *out, int) {
    if (!std::strcmp(key, "thermal")) *static_cast<unsigned *>(out) = 1;
    else if (!std::strcmp(key, "thermal-ms")) *static_cast<unsigned *>(out) = 100;
    else return 0;
    return 1;
}
using wait_result_t = int;
using thread_t = void *;
constexpr unsigned KERN_SUCCESS = 0, kIOMapAnywhere = 1, kIOMapInhibitCache = 2;
struct IOMemoryMap {
    uint32_t words[THERMAL_WINDOW / 4];
    uintptr_t getVirtualAddress() const { return reinterpret_cast<uintptr_t>(words); }
};
struct IODeviceMemory {
    IOMemoryMap memory;
    static IODeviceMemory *withRange(uint64_t base, uint64_t size);
    IOMemoryMap *map(unsigned) { return &memory; }
    void release() {}
};
static IODeviceMemory tm[3], srot[3], domain[3], gic;
static void (*sampler)(void *, wait_result_t);
static unsigned kernel_thread_start(void (*entry)(void *, wait_result_t), void *, thread_t *) {
    sampler = entry;
    return KERN_SUCCESS;
}
static void thread_deallocate(thread_t) {}
static void IOSleep(unsigned);

#include "../ThermalProbe.cpp"

static_assert(sizeof(ShengThermalBoostSnapshot) == 56);
static unsigned ticks, sleeps;
extern "C" {
volatile uint32_t sheng_system_sleeping, native_legacy_panel_off, native_external_display_active;
volatile uint32_t sheng_thermal_pressure_level;
volatile int32_t native_thermal_level_state = 1;
volatile int32_t sheng_sleep_stats[8];
uint64_t sheng_cpu_idle_mach(int) { return 0; }
void sheng_thermal_level_tick(void) { ++ticks; }
}
IODeviceMemory *IODeviceMemory::withRange(uint64_t base, uint64_t size) {
    assert(size == THERMAL_WINDOW);
    for (unsigned c = 0; c < 3; ++c) {
        if (base == thermal_tm_base[c]) return &tm[c];
        if (base == thermal_srot_base[c]) return &srot[c];
        if (base == kDomainBase[c]) return &domain[c];
    }
    assert(base == kGicd);
    return &gic;
}

struct Done {};
static void IOSleep(unsigned ms) {
    if (sleeps++) throw Done{};
    assert(ms == 100 && sheng_system_sleeping);
    nowNs += 100000000ull;
    sheng_system_sleeping = 0;
}

int main(int argc, char **) {
    failLock = argc > 1;
    for (unsigned c = 0; c < 3; ++c) {
        srot[c].memory.words[THERMAL_SROT_CTRL / 4] = 1u | (0xffffu << THERMAL_CTRL_SENSOR_SHIFT);
        for (unsigned n = 0; n < 16; ++n)
            tm[c].memory.words[THERMAL_TM_STATUS / 4 + n] = THERMAL_STATUS_VALID | 500u;
        domain[c].memory.words[kRegEnable / 4] = 1;
    }
    srot[0].memory.words[THERMAL_SROT_CTRL / 4] &= ~(1u << (THERMAL_CTRL_SENSOR_SHIFT + 5u));
    tm[0].memory.words[THERMAL_TM_STATUS / 4 + 5u] = 0;
    sheng_thermal_probe();
    ShengThermalBoostSnapshot boost = {};
    ShengThermalGroupSnapshot group = {};
    assert(sampler && sheng_thermal_group_snapshot(&group) && group.sample_count == 1u);
    assert(group.groups[THERMAL_GROUP_GPU] == 50000 && group.partial == 0);
    assert(sheng_thermal_boost_snapshot(&boost) == !failLock);
    char row[192]={};
    assert((sheng_thermal_summary(row,sizeof row)>0)==!failLock);
    if (!failLock) {
        assert(!strcmp(row,"version=1 age_ms=0 cpu_mc=50000 gpu_mc=50000 mem_mc=50000 pressure=0 over=0"));
        for (int state=-12; state<=0; ++state) {
            native_thermal_level_state=state;
            assert(!sheng_thermal_summary(row,sizeof row) && !*row);
            ShengThermalBoostSnapshot guarded = {};
            assert(sheng_thermal_boost_snapshot(&guarded));
            if (state < 0) {
                assert(guarded.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU));
                assert(guarded.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D0));
                assert(guarded.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D1));
                assert(guarded.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D2));
            }
        }
        native_thermal_level_state=1;
        assert(!sheng_thermal_summary(row,8) && !*row);
        nowNs+=1000000001ull;
        assert(!sheng_thermal_summary(row,sizeof row));
        nowNs-=1000000002ull;
        assert(!sheng_thermal_summary(row,sizeof row));
        ++nowNs;
        assert(boost.sample_ns == nowNs && boost.period_ms == 100 && !boost.over_any);
        sheng_thermal_pressure_level = 3;
        assert(sheng_thermal_boost_snapshot(&boost) && boost.pressure_level == 3);
        sheng_thermal_pressure_level = 0;
    }
    // An incomplete set preserves hot survivors. Disabled sensors do not count as failures.
    tm[2].memory.words[THERMAL_TM_STATUS / 4 + 1] = 0;
    tm[2].memory.words[THERMAL_TM_STATUS / 4 + 2] = THERMAL_STATUS_VALID | 960u;
    tm[0].memory.words[THERMAL_TM_STATUS / 4 + 13] = 0;
    native_legacy_panel_off = 1;
    nowNs += 100000000ull;
    sheng_thermal_sample();
    const uint32_t missing = THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU) | THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D2);
    if (!failLock) {
        assert(sheng_thermal_summary(row,sizeof row));
        assert(strstr(row,"cpu_mc=-2147483648 gpu_mc=-2147483648 mem_mc=50000"));
    }
    assert(sheng_thermal_group_snapshot(&group) && group.partial == missing);
    assert(group.groups[THERMAL_GROUP_GPU] == 96000 && group.sample_count == 2u);
    if (!failLock) {
        assert(sheng_thermal_boost_snapshot(&boost) && boost.over_any == missing);
        assert(boost.gpu_mc == 96000 && boost.cpu_mc[2] == 50000 && boost.period_ms == 1000u);
    }
    sheng_system_sleeping = 1;
    sheng_sleep_stats[6] = 1;
    sheng_thermal_sample();
    assert(native_thermal_info[1] == 2 && !sheng_thermal_group_snapshot(&group) && !sheng_thermal_boost_snapshot(&boost));
    sheng_system_sleeping = 0;
    assert(!sheng_thermal_group_snapshot(&group) && !sheng_thermal_boost_snapshot(&boost));
    native_external_display_active = 1;
    sheng_thermal_sample();
    assert(sheng_thermal_group_snapshot(&group) && group.sample_count == 3 && group.sleep_epoch);
    if (!failLock) assert(sheng_thermal_boost_snapshot(&boost) && boost.period_ms == 100);
    // Physical re-sleep can happen without a second WillSleep notification.
    sheng_sleep_stats[1] = 1;
    assert(!sheng_thermal_group_snapshot(&group) && !sheng_thermal_boost_snapshot(&boost));
    sheng_system_sleeping = 1;
    try { sampler(nullptr, 0); } catch (const Done &) {}
    assert(ticks == 1 && sheng_thermal_group_snapshot(&group) && group.sample_count == 4);
    native_thermal_info[1] = UINT32_MAX;
    sheng_thermal_sample();
    assert(sheng_thermal_group_snapshot(&group) && group.sample_count == 1);
    std::printf("PASS thermal_probe_host (sleep, partial groups, pressure, wrap, lock=%u)\n", !failLock);
}
