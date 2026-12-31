// SPDX-License-Identifier: BSD-2-Clause-Patent
// Read-only temperature measurement for the sheng board, off by default. `thermal=1` maps the three SM8550 TSENS controllers and the
// three EPSS frequency domains and samples them whenever the boot log asks (sheng_thermal_sample, once a log round);
// `thermal-ms=<n>` adds a thread that samples every n milliseconds, which is what gives the limit statistics below enough samples.
// Nothing is written to any of these blocks and no interrupt is taken.
//
// Why: the firmware lowers the CPU clusters under load (the governor's throttle count in CpuFreqProbe.cpp: the domain state register
// under 80 % of the vote while the cluster is busy), and nothing in the package read the SoC's own sensors, so whether that limit is
// thermal was not known. The battery row's temperature does not answer it: it is the pack's, and the charging firmware refreshes the
// value it reports only every several minutes (ShengBattmgr.c reads it in every 60 s cycle and gets the same number; macOS runs 49 and
// 51 show one step each, 32.0 to 34.5 and 25.3 to 32.5 degrees, 480 s into the run, together with the capacity and three firmware
// notifications; run 61 ended at 458 s without one). This probe puts the die temperatures next to the frequency the hardware runs:
//   - every sensor of the three controllers in millidegrees, and the hottest of each group (ThermalProbe.h has the register layout,
//     the sensor table and its sources);
//   - per frequency domain the running frequency (qcom-cpufreq-hw.c "epss": reg_domain_state 0x20, bits 7:0 times 19.2 MHz, the
//     register its LMh code reads as the throttled frequency) and the voted one (reg_perf_state 0x320, one row per CPU when
//     reg_dcvs_ctrl 0xb0 bit 0 is set, looked up in reg_freq_lut 0x100);
//   - per domain, whether the firmware's limit interrupt is pending in the interrupt controller. sm8550.dtsi gives cpufreq@17d91000
//     three level interrupts "dcvsh-irq-0..2" (SPI 30, 31, 19); the Linux driver takes one when the hardware limits the domain and
//     clears it by writing reg_intr_clr 0x308. Nothing here handles or clears it, so a pending bit (GICD_ISPENDR of the distributor at
//     0x17100000) says the hardware has limited that domain at least once since it was last cleared. A clear bit proves nothing:
//     whether the block has the interrupt enabled is not known;
//   - the three words next to that clear register (0x300, 0x304, 0x30c), raw: mainline names only 0x308, so their meaning is not
//     established; they are logged so that a status bit that follows the pending interrupt can be recognised;
//   - the limit statistics (ThermalProbe.h thermal_limit): the temperature of a domain's hottest core in the samples where its
//     busiest CPU was at least 90 % busy and it ran under 80 % of its vote, against the busy samples where it did not.
// The mainline device tree's trip points for comparison: CPU cores 90 and 95 degrees (passive) and 110 (critical), GPU 85, 90, 110.
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <mach/mach_time.h>
#include <pexpert/pexpert.h>
#include "ThermalProbe.h"

extern "C" {
// [0] stage (0 off, 1 mapped, 2 sampled; 0x10 + n: window n did not map, n = controller for TM, 3 + controller for SROT),
// [1] samples, [2] thermal | thermal-ms << 8, [3..5] SROT hardware version per controller, [6..8] SROT control word.
volatile uint32_t native_thermal_info[9];
// Every sensor in millidegrees Celsius, THERMAL_NONE (INT32_MIN) when disabled or without a stable value.
volatile int32_t native_thermal_mc[THERMAL_CONTROLLERS][THERMAL_SENSORS];
// Per controller, the sensors whose status word reports a threshold crossed: bits 15:0 upper, bits 31:16 critical or max.
volatile uint32_t native_thermal_over[THERMAL_CONTROLLERS];
// The hottest sensor of each group (ThermalProbe.h thermal_group_name) at the last sample, and since boot.
volatile int32_t native_thermal_now[THERMAL_GROUPS], native_thermal_peak[THERMAL_GROUPS];
// Per frequency domain: [0] running kHz, [1] voted kHz, [2] enable register bit 0, [3] dcvs control, [4..6] the words at 0x300, 0x304
// and 0x30c, [7] limit interrupt pending (0 or 1; 2: the distributor is not mapped).
volatile uint32_t native_thermal_lmh[3][8];
// Per frequency domain, the limit statistics: [0] busy samples, [1] limited ones, [2..4] minimum, mean and maximum temperature over
// the limited samples, [5..6] mean and maximum over the busy samples that were not limited (millidegrees, THERMAL_NONE when there is
// no such sample), [7] the lowest running frequency in a limited sample (kHz).
volatile int32_t native_thermal_limit[3][8];
// Idle time of a CPU since boot in mach units (the kernel helper the governor uses).
uint64_t sheng_cpu_idle_mach(int cpu) __attribute__((weak_import));
extern volatile uint32_t sheng_system_sleeping __attribute__((weak_import));
extern volatile int32_t sheng_sleep_stats[8] __attribute__((weak_import));
extern volatile uint32_t native_legacy_panel_off __attribute__((weak_import));
extern volatile uint32_t native_external_display_active __attribute__((weak_import));
extern volatile uint32_t sheng_thermal_pressure_level __attribute__((weak_import));
extern volatile int32_t native_thermal_level_state __attribute__((weak_import));
void sheng_thermal_level_tick(void) __attribute__((weak_import));
void sheng_thermal_probe(void);
void sheng_thermal_sample(void);
unsigned sheng_thermal_row(unsigned index, char *row, unsigned size);
bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *out);
bool sheng_thermal_group_snapshot(ShengThermalGroupSnapshot *out);
}

namespace {
static const uint64_t kDomainBase[3] SHENG_THERMAL_RO_CONST = {0x17d91000, 0x17d92000, 0x17d93000};
static const unsigned kDomainFirstCpu[3] SHENG_THERMAL_RO_CONST = {0, 3, 7};
static const unsigned kDomainCpus[3] SHENG_THERMAL_RO_CONST = {3, 4, 1};
constexpr unsigned kCpus = 8;
constexpr uint32_t kRegEnable = 0x0, kRegDomainState = 0x20, kRegDcvsCtrl = 0xb0, kRegFreqLut = 0x100, kRegPerfState = 0x320;
static const uint32_t kRegNearIntrClr[3] SHENG_THERMAL_RO_CONST = {0x300, 0x304, 0x30c};
constexpr unsigned kLutEntries = 40;
constexpr uint32_t kXoKHz = 19200;
// The distributor's set-pending register that holds interrupt IDs 32 to 63, and the three limit interrupts in it (SPI n is ID 32 + n).
constexpr uint64_t kGicd = 0x17100000;
constexpr uint32_t kGicdIspendr1 = 0x204;
static const unsigned kLimitSpi[3] SHENG_THERMAL_RO_CONST = {30, 31, 19};

struct Window {IOMemoryMap *map; volatile uint32_t *va;};
Window gTm[THERMAL_CONTROLLERS], gSrot[THERMAL_CONTROLLERS], gDomain[3], gGicd;
uint32_t gCtrl[THERMAL_CONTROLLERS];
bool gReady;
volatile uint8_t gBusy;                 // one sampler at a time: a second caller leaves the values of the one in progress
unsigned gPeriodMs;
uint64_t gLastAbs, gLastIdle[kCpus];
thermal_limit gLimit[3];

bool mapWindow(Window &w, uint64_t base) {
    IODeviceMemory *memory = IODeviceMemory::withRange(base, THERMAL_WINDOW);
    w.map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
    if (memory) memory->release();
    w.va = w.map ? reinterpret_cast<volatile uint32_t *>(w.map->getVirtualAddress()) : nullptr;
    return w.va != nullptr;
}
uint32_t rd(const Window &w, uint32_t reg) {return w.va[reg / 4];}

uint32_t sampleTemperatures() {
    int32_t mc[THERMAL_CONTROLLERS][THERMAL_SENSORS];
    uint32_t partial = 0;
    for (unsigned c = 0; c < THERMAL_CONTROLLERS; ++c) {
        uint32_t upper = 0, critical = 0;
        for (unsigned s = 0; s < THERMAL_SENSORS; ++s) {
            mc[c][s] = THERMAL_NONE;
            if (!thermal_sensor_enabled(gCtrl[c], s)) continue;
            uint32_t status[THERMAL_READ_TRIES];
            unsigned reads = 0;
            do status[reads] = rd(gTm[c], THERMAL_TM_STATUS + 4 * s);
            while (!(status[reads++] & THERMAL_STATUS_VALID) && reads < THERMAL_READ_TRIES);
            int32_t value = THERMAL_NONE;
            if (thermal_pick(status, reads, &value)) mc[c][s] = value;
            else partial |= THERMAL_PARTIAL_GROUP(thermal_group_of[c][s]);
            native_thermal_mc[c][s] = mc[c][s];
            // threshold bits of the last word read: bit 2 upper, bits 3 and 4 critical and max
            const uint32_t flags = (status[reads - 1] >> THERMAL_STATUS_FLAGS_SHIFT) & THERMAL_STATUS_FLAGS_MASK;
            if (flags & 4) upper |= 1u << s;
            if (flags & 0x18) critical |= 1u << s;
        }
        native_thermal_over[c] = upper | critical << 16;
    }
    int32_t now[THERMAL_GROUPS];
    thermal_groups(mc, now);
    for (unsigned g = 0; g < THERMAL_GROUPS; ++g) {
        native_thermal_now[g] = now[g];
        if (now[g] != THERMAL_NONE && (native_thermal_peak[g] == THERMAL_NONE || now[g] > native_thermal_peak[g])) native_thermal_peak[g] = now[g];
    }
    return partial;
}

// The busiest CPU of each domain over the time since the last sample, in per mille; false when there is no interval to measure over.
bool busyShares(unsigned busy[3]) {
    if (!sheng_cpu_idle_mach) return false;
    const uint64_t t = mach_absolute_time(), dt = t - gLastAbs;
    const bool measured = gLastAbs != 0 && dt != 0;
    gLastAbs = t;
    for (unsigned d = 0; d < 3; ++d) {
        busy[d] = 0;
        for (unsigned c = kDomainFirstCpu[d]; c < kDomainFirstCpu[d] + kDomainCpus[d]; ++c) {
            const uint64_t idle = sheng_cpu_idle_mach((int)c), spent = idle - gLastIdle[c];
            gLastIdle[c] = idle;
            if (!measured) continue;
            const unsigned share = spent >= dt ? 0 : (unsigned)(1000 - spent * 1000 / dt);
            if (share > busy[d]) busy[d] = share;
        }
    }
    return measured;
}

void sampleDomains() {
    unsigned busy[3] = {0, 0, 0};
    const bool measured = busyShares(busy);
    const uint32_t pending = gGicd.va ? rd(gGicd, kGicdIspendr1) : 0;
    for (unsigned d = 0; d < 3; ++d) {
        const Window &w = gDomain[d];
        if (!w.va) continue;
        const uint32_t enable = rd(w, kRegEnable) & 1, ctrl = rd(w, kRegDcvsCtrl);
        const uint32_t running = (rd(w, kRegDomainState) & 0xff) * kXoKHz;
        uint32_t voted = 0;
        const unsigned rows = (ctrl & 1) ? kDomainCpus[d] : 1;
        for (unsigned i = 0; i < rows; ++i) {
            const uint32_t level = rd(w, kRegPerfState + 4 * i);
            if (level >= kLutEntries) continue;
            const uint32_t khz = thermal_lut_khz(rd(w, kRegFreqLut + 4 * level));
            if (khz > voted) voted = khz;
        }
        native_thermal_lmh[d][0] = running;
        native_thermal_lmh[d][1] = voted;
        native_thermal_lmh[d][2] = enable;
        native_thermal_lmh[d][3] = ctrl;
        for (unsigned i = 0; i < 3; ++i) native_thermal_lmh[d][4 + i] = rd(w, kRegNearIntrClr[i]);
        native_thermal_lmh[d][7] = gGicd.va ? (pending >> kLimitSpi[d] & 1) : 2;
        if (!enable || !measured) continue;
        thermal_limit &l = gLimit[d];
        thermal_limit_add(&l, busy[d], running, voted, native_thermal_now[THERMAL_GROUP_CPU_D0 + d]);
        native_thermal_limit[d][0] = (int32_t)l.busy;
        native_thermal_limit[d][1] = (int32_t)l.limited;
        native_thermal_limit[d][2] = l.limited_min;
        native_thermal_limit[d][3] = thermal_limit_limited_mean(&l);
        native_thermal_limit[d][4] = l.limited_max;
        native_thermal_limit[d][5] = thermal_limit_free_mean(&l);
        native_thermal_limit[d][6] = l.free_max;
        native_thermal_limit[d][7] = (int32_t)l.lowest_khz;
    }
}

IOLock *gBoostLock = nullptr;
IOLock *gBoostSnapLock = nullptr; // Release-published after gBoostLock is initialized and the first sample is published.
ShengThermalBoostSnapshot gBoostSnap = {};
ShengThermalGroupSnapshot gGroupSnap = {};
uint64_t gLastEpoch;

uint32_t readPanelOff() {
    const uint32_t internalOff =
        (&native_legacy_panel_off && __atomic_load_n(&native_legacy_panel_off, __ATOMIC_ACQUIRE) != 0) ? 1u : 0u;
    const uint32_t extActive =
        (&native_external_display_active && __atomic_load_n(&native_external_display_active, __ATOMIC_ACQUIRE) != 0) ? 1u : 0u;
    return (internalOff && !extActive) ? 1u : 0u;
}

uint32_t readSleeping() {
    return (&sheng_system_sleeping && __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE) != 0) ? 1u : 0u;
}

// WillSleep also covers a cancelled transition. The physical sleep count covers
// a dark re-sleep without WillSleep, including a complete cycle between polls.
uint64_t sleepEpoch() {
    if (!&sheng_sleep_stats) return 0;
    const uint32_t will = (uint32_t)__atomic_load_n(&sheng_sleep_stats[6], __ATOMIC_ACQUIRE);
    const uint32_t slept = (uint32_t)__atomic_load_n(&sheng_sleep_stats[1], __ATOMIC_ACQUIRE);
    return ((uint64_t)will << 32) | slept;
}

void publishBoostSnapshot(uint32_t sampleCount, uint32_t partial, uint64_t epoch) {
    uint64_t doneNs = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &doneNs);
    const uint32_t effPeriodMs = gPeriodMs ? thermal_sampler_period_ms(gPeriodMs, 0u, readPanelOff()) : 0u;
    if (gBoostLock) IOLockLock(gBoostLock);
    gGroupSnap.sample_ns = doneNs;
    gGroupSnap.sleep_epoch = epoch;
    gGroupSnap.sample_count = sampleCount;
    gGroupSnap.partial = partial;
    for (unsigned g = 0; g < THERMAL_GROUPS; ++g) gGroupSnap.groups[g] = native_thermal_now[g];
    gBoostSnap.sample_ns = doneNs;
    gBoostSnap.period_ms = effPeriodMs;
    gBoostSnap.sample_count = sampleCount;
    gBoostSnap.over_any = partial & (THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D0) |
                                     THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D1) |
                                     THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D2) |
                                     THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU));
    if (native_thermal_over[0] | native_thermal_over[1] | native_thermal_over[2])
        gBoostSnap.over_any |= THERMAL_SNAPSHOT_OVER;
    for (unsigned d = 0; d < 3; ++d) {
        gBoostSnap.cpu_mc[d] = native_thermal_now[THERMAL_GROUP_CPU_D0 + d];
        gBoostSnap.lmh_pending[d] = native_thermal_lmh[d][7];
    }
    gBoostSnap.gpu_mc = native_thermal_now[THERMAL_GROUP_GPU];
    gBoostSnap.mem_mc = native_thermal_mc[1][9];
    gBoostSnap.pressure_level = &sheng_thermal_pressure_level
        ? __atomic_load_n(&sheng_thermal_pressure_level, __ATOMIC_ACQUIRE) : 0u;
    if (gBoostLock) IOLockUnlock(gBoostLock);
}

void samplerThread(void *, wait_result_t) {
    bool wasSleeping = false;
    unsigned tickAccumMs = 500u;
    for (;;) {
        const uint32_t sleeping = readSleeping();
        const uint32_t panelOff = readPanelOff();
        const uint32_t period = thermal_sampler_period_ms(gPeriodMs, sleeping, panelOff);
        if (period == 0u) {
            wasSleeping = true;
            IOSleep(100);
            continue;
        }
        if (wasSleeping) {
            wasSleeping = false;
            tickAccumMs = 500u;
        } else IOSleep(period);
        if (readSleeping()) {
            wasSleeping = true;
            continue;
        }
        sheng_thermal_sample();
        tickAccumMs += period;
        if (tickAccumMs >= 500u) {
            tickAccumMs = 0u;
            if (sheng_thermal_level_tick) sheng_thermal_level_tick();
        }
    }
}

}  // namespace

extern "C" bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *out) {
    if (!out || readSleeping()) return false;
    IOLock *lock = __atomic_load_n(&gBoostSnapLock, __ATOMIC_ACQUIRE);
    if (!lock) return false;
    IOLockLock(lock);
    const ShengThermalBoostSnapshot copy = gBoostSnap;
    const uint64_t epoch = gGroupSnap.sleep_epoch;
    IOLockUnlock(lock);
    if (!copy.sample_count || !copy.sample_ns || readSleeping() || epoch != sleepEpoch()) return false;
    *out = copy;
    if (&native_thermal_level_state && __atomic_load_n(&native_thermal_level_state, __ATOMIC_ACQUIRE) < 0) {
        // A failed pressure service cannot establish cooling, though a
        // surviving high reading must still be able to tighten a limit.
        for (unsigned d=0; d<3; ++d) out->over_any |= THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D0+d);
        out->over_any |= THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU);
    }
    if (&sheng_thermal_pressure_level) {
        const uint32_t live = __atomic_load_n(&sheng_thermal_pressure_level, __ATOMIC_ACQUIRE);
        if (live > out->pressure_level) out->pressure_level = live;
    }
    return true;
}

// Cached observations only. A UI read must never wake hardware or extend
// the expiry of a sample. Never present a partial group as a cool die.
extern "C" size_t sheng_thermal_summary(char *line, size_t cap) {
    if (!line || !cap) return 0;
    line[0] = 0;
    if (!&native_thermal_level_state || !&sheng_thermal_pressure_level ||
        __atomic_load_n(&native_thermal_level_state,__ATOMIC_ACQUIRE) != 1) return 0;
    ShengThermalBoostSnapshot s = {};
    if (!sheng_thermal_boost_snapshot(&s) || !s.period_ms || s.period_ms > 1000u ||
        s.pressure_level > 4u) return 0;
    uint64_t now = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &now);
    const uint64_t threePeriods = (uint64_t)s.period_ms * 3000000ull;
    const uint64_t allowed = threePeriods > 1000000000ull ? threePeriods : 1000000000ull;
    if (now < s.sample_ns || now - s.sample_ns > allowed) return 0;
    int32_t cpu = s.cpu_mc[0];
    bool cpuValid = true;
    for (unsigned i=0; i<3; ++i) {
        if (s.cpu_mc[i] == THERMAL_NONE ||
            (s.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_CPU_D0 + i))) cpuValid = false;
        if (s.cpu_mc[i] > cpu) cpu = s.cpu_mc[i];
    }
    const bool gpuValid = s.gpu_mc != THERMAL_NONE && !(s.over_any & THERMAL_PARTIAL_GROUP(THERMAL_GROUP_GPU));
    const int n = snprintf(line, cap,
        "version=1 age_ms=%u cpu_mc=%d gpu_mc=%d mem_mc=%d pressure=%u over=%u",
        (unsigned)((now - s.sample_ns) / 1000000ull), cpuValid ? cpu : THERMAL_NONE,
        gpuValid ? s.gpu_mc : THERMAL_NONE, s.mem_mc, s.pressure_level, s.over_any & THERMAL_SNAPSHOT_OVER);
    if (n <= 0 || (size_t)n >= cap) { line[0] = 0; return 0; }
    return (size_t)n;
}

extern "C" bool sheng_thermal_group_snapshot(ShengThermalGroupSnapshot *out) {
    if (!out || readSleeping()) return false;
    IOLock *lock = __atomic_load_n(&gBoostSnapLock, __ATOMIC_ACQUIRE);
    // Keep pressure reporting available even if the optional boost lock failed.
    if (lock) IOLockLock(lock);
    else if (__atomic_test_and_set(&gBusy, __ATOMIC_ACQUIRE)) return false;
    const ShengThermalGroupSnapshot copy = gGroupSnap;
    if (lock) IOLockUnlock(lock);
    else __atomic_clear(&gBusy, __ATOMIC_RELEASE);
    if (!copy.sample_count || !copy.sample_ns || readSleeping() || copy.sleep_epoch != sleepEpoch()) return false;
    *out = copy;
    return true;
}

extern "C" void sheng_thermal_sample(void) {
    if (!gReady || readSleeping() || __atomic_test_and_set(&gBusy, __ATOMIC_ACQUIRE)) return;
    const uint64_t epoch = sleepEpoch();
    if (readSleeping()) {
        __atomic_clear(&gBusy, __ATOMIC_RELEASE);
        return;
    }
    if (epoch != gLastEpoch) gLastAbs = 0;
    gLastEpoch = epoch;
    const uint32_t partial = sampleTemperatures();
    if (readSleeping() || epoch != sleepEpoch()) {
        __atomic_clear(&gBusy, __ATOMIC_RELEASE);
        return;
    }
    sampleDomains();
    uint32_t count = native_thermal_info[1] + 1u;
    if (!count) count = 1u;
    native_thermal_info[1] = count;
    native_thermal_info[0] = 2;
    publishBoostSnapshot(count, partial, epoch);
    __atomic_clear(&gBusy, __ATOMIC_RELEASE);
}

extern "C" void sheng_thermal_probe(void) {
    unsigned mode = 0, periodMs = 0, cpufreqBoost = 0;
    const bool hasThermal = PE_parse_boot_argn("thermal", &mode, sizeof(mode)) != 0;
    PE_parse_boot_argn("thermal-ms", &periodMs, sizeof(periodMs));
    if (!hasThermal && PE_parse_boot_argn("cpufreq-boost", &cpufreqBoost, sizeof(cpufreqBoost)) && cpufreqBoost) {
        mode = 1;
        if (!periodMs) periodMs = 200;
    }
    if (!mode || gReady || native_thermal_info[0]) return;
    native_thermal_info[2] = (mode & 0xff) | periodMs << 8;
    for (unsigned c = 0; c < THERMAL_CONTROLLERS; ++c) {
        if (!mapWindow(gTm[c], thermal_tm_base[c])) {native_thermal_info[0] = 0x10 + c; return;}
        if (!mapWindow(gSrot[c], thermal_srot_base[c])) {native_thermal_info[0] = 0x13 + c; return;}
        native_thermal_info[3 + c] = rd(gSrot[c], THERMAL_SROT_VERSION);
        gCtrl[c] = rd(gSrot[c], THERMAL_SROT_CTRL);
        native_thermal_info[6 + c] = gCtrl[c];
        for (unsigned s = 0; s < THERMAL_SENSORS; ++s) native_thermal_mc[c][s] = THERMAL_NONE;
    }
    for (unsigned g = 0; g < THERMAL_GROUPS; ++g) {native_thermal_now[g] = THERMAL_NONE; native_thermal_peak[g] = THERMAL_NONE;}
    for (unsigned d = 0; d < 3; ++d) {
        mapWindow(gDomain[d], kDomainBase[d]);
        thermal_limit_init(&gLimit[d]);
        for (unsigned i = 2; i < 7; ++i) native_thermal_limit[d][i] = THERMAL_NONE;
    }
    mapWindow(gGicd, kGicd);
    gBoostLock = IOLockAlloc();
    if (periodMs) gPeriodMs = periodMs < 10 ? 10 : periodMs;   // a sample is about seventy register reads; faster than this measures the probe
    native_thermal_info[0] = 1;
    gReady = true;
    sheng_thermal_sample();
    if (gBoostLock) __atomic_store_n(&gBoostSnapLock, gBoostLock, __ATOMIC_RELEASE);
    if (periodMs) {
        thread_t thread = nullptr;
        if (kernel_thread_start(samplerThread, nullptr, &thread) == KERN_SUCCESS) thread_deallocate(thread);
    }
}

// The boot log's rows, one per index from 0 (ThermalProbe.h describes each): [thermal], [thermal lmh], [thermal limit] and one
// [thermal raw] per controller. Returns the row's length, 0 when there is no row with that index.
extern "C" unsigned sheng_thermal_row(unsigned index, char *row, unsigned size) {
    if (!gReady || !row || size < 2) return 0;
    if (index == 0) {
        int32_t now[THERMAL_GROUPS], peak[THERMAL_GROUPS];
        for (unsigned g = 0; g < THERMAL_GROUPS; ++g) {now[g] = native_thermal_now[g]; peak[g] = native_thermal_peak[g];}
        return thermal_row_groups(row, size, native_thermal_info[1], now, peak);
    }
    if (index == 1) {
        uint32_t lmh[3][8];
        for (unsigned d = 0; d < 3; ++d) for (unsigned i = 0; i < 8; ++i) lmh[d][i] = native_thermal_lmh[d][i];
        return thermal_row_lmh(row, size, lmh);
    }
    if (index == 2) {
        int32_t limit[3][8];
        for (unsigned d = 0; d < 3; ++d) for (unsigned i = 0; i < 8; ++i) limit[d][i] = native_thermal_limit[d][i];
        return thermal_row_limit(row, size, limit);
    }
    const unsigned c = index - 3;
    if (c >= THERMAL_CONTROLLERS) return 0;
    int32_t mc[THERMAL_SENSORS];
    for (unsigned s = 0; s < THERMAL_SENSORS; ++s) mc[s] = native_thermal_mc[c][s];
    return thermal_row_raw(row, size, c, native_thermal_info[3 + c], native_thermal_info[6 + c], native_thermal_over[c], mc);
}
