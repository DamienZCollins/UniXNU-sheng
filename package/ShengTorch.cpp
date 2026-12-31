// SPDX-License-Identifier: BSD-2-Clause-Patent
// Single, root-requested rear torch. The privacy LED has its own worker and APIDs.
#include <IOKit/IOLib.h>
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
#include <IOKit/IOService.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMessage.h>
#include <IOKit/IOLocks.h>
#include <IOKit/pwr_mgt/RootDomain.h>
#include <kern/clock.h>
#include <kern/thread_call.h>
#include <sys/errno.h>
#include "ShengTorch.h"

extern "C" {
extern volatile uint32_t sheng_system_sleeping __attribute__((weak_import));
extern volatile int32_t native_thermal_level_state __attribute__((weak_import));
extern volatile int32_t native_battery_stats[16] __attribute__((weak_import));
extern volatile int32_t native_battery_raw[10] __attribute__((weak_import));
bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *) __attribute__((weak_import));
int32_t sheng_battery_temp_age_ms(int32_t) __attribute__((weak_import));
int sheng_camera_torch_acquire(void) __attribute__((weak_import));
void sheng_camera_torch_release(void) __attribute__((weak_import));
int sheng_sleep_torch_guard(int) __attribute__((weak_import));
}

namespace {
using namespace shengtorch;
struct Window {
    IOMemoryMap *map;
    volatile uint32_t *open(uint64_t base, uint64_t size) {
        IODeviceMemory *memory = IODeviceMemory::withRange(base, size);
        map = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
        if (memory) memory->release();
        return map ? reinterpret_cast<volatile uint32_t *>(map->getVirtualAddress()) : nullptr;
    }
    void close() {
        if (map) map->release();
        map = nullptr;
    }
};

Window core, config, observer, channels;
Bus bus;
Controller torch;
IOLock *guard;
thread_call_t timer;
volatile unsigned initialized, powerBlocked;
uint64_t resumedNs;
bool torchHeld;

// Keep the camera and the USB power transition blocked until OFF is confirmed.
void releaseIfDark() {
    if (torchHeld && !torch.state()) {
        if (!sheng_sleep_torch_guard(0)) return;
        torchHeld = false;
        sheng_camera_torch_release();
    }
}

uint64_t nowNs() {
    uint64_t now;
    absolutetime_to_nanoseconds(mach_absolute_time(), &now);
    return now;
}

bool awake() {
    return !__atomic_load_n(&powerBlocked, __ATOMIC_ACQUIRE) && &sheng_system_sleeping &&
           !__atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE);
}

bool allowLight() {
    ShengThermalBoostSnapshot s;
    if (!awake() || !&native_thermal_level_state || native_thermal_level_state != 1 ||
        !sheng_thermal_boost_snapshot || !sheng_thermal_boost_snapshot(&s) || s.sample_ns < resumedNs ||
        !&native_battery_stats || !&native_battery_raw || !sheng_battery_temp_age_ms) return false;
    const int pack = native_battery_raw[5], flags = native_battery_stats[5];
    // BmTemperature and BmUsbOnline must both be valid in the current export.
    if (native_battery_stats[0] != 4 || !(flags & 1) || (native_battery_raw[7] & 0xa0) != 0xa0 ||
        native_battery_stats[4] != pack) return false;
    return cool(s, nowNs(), pack, sheng_battery_temp_age_ms(pack), flags & 2);
}

// Called under guard. A pending off remains a failure until readback succeeds.
void schedule() {
    uint64_t deadline;
    const unsigned left = torch.remaining(nowNs());
    clock_interval_to_deadline(left && left < PollMs ? left : PollMs, kMillisecondScale, &deadline);
    (void)thread_call_enter_delayed(timer, deadline);
}

void tick(thread_call_param_t, thread_call_param_t) {
    IOLockLock(guard);
    if (torchHeld && !__atomic_load_n(&powerBlocked, __ATOMIC_ACQUIRE)) {
        const bool safe = torch.state() > 0 && allowLight();
        if (torch.state()) torch.poll(bus, nowNs(), awake(), safe);
        releaseIfDark();
        // Driver power callbacks need not run in the same order. Keep a
        // pending OFF scheduled if our wake callback preceded the board's.
        if (torchHeld) schedule();
    }
    IOLockUnlock(guard);
}

IOReturn power(void *, void *, natural_t message, IOService *, void *, vm_size_t) {
    switch (message) {
    case kIOMessageSystemWillSleep:
    case kIOMessageSystemWillPowerOff:
    case kIOMessageSystemWillRestart:
        __atomic_store_n(&powerBlocked, 1u, __ATOMIC_RELEASE);
        IOLockLock(guard);
        (void)thread_call_cancel(timer);
        for (unsigned attempt=0; attempt<4 && torch.state(); ++attempt) {
            if (attempt) IOSleep(2);
            (void)torch.stop(bus, Suspended);
        }
        releaseIfDark();
        IOLockUnlock(guard);
        break;
    case kIOMessageSystemWillNotSleep:
    case kIOMessageSystemHasPoweredOn:
        IOLockLock(guard);
        __atomic_store_n(&powerBlocked, 0u, __ATOMIC_RELEASE);
        resumedNs = nowNs();
        if (torchHeld) schedule(); // retry only OFF or releasing a hold, never relight
        IOLockUnlock(guard);
        break;
    }
    return kIOReturnSuccess;
}

// Published once on the first ON request. A read or an idle OFF never maps
// the arbiter. All resources are in place before an enable can reach the PMIC.
int prepare() {
    unsigned expected = 0;
    if (!__atomic_compare_exchange_n(&initialized, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return expected == 2u ? 0 : EBUSY;
    bus.arb = {core.open(SHENG_LED_SPMI_CORE, SHENG_LED_SPMI_CORE_BYTES),
               config.open(SHENG_LED_SPMI_CNFG, SHENG_LED_SPMI_CNFG_BYTES), SHENG_LED_SPMI_EE};
    if (bus.arb.core && bus.arb.cnfg && !sheng_led_check_arbiter(&bus.arb, nullptr, &bus.mapped)) {
        bus.observer = observer.open(SHENG_LED_SPMI_OBS, uint64_t(BR_OBS_APID_STRIDE) * bus.mapped);
        bus.channels = channels.open(SHENG_LED_SPMI_CHN, uint64_t(BR_CHNL_APID_STRIDE) * bus.mapped);
        guard = bus.observer && bus.channels ? IOLockAlloc() : nullptr;
        timer = guard ? thread_call_allocate_with_options(tick, nullptr, THREAD_CALL_PRIORITY_KERNEL,
                                                         THREAD_CALL_OPTIONS_ONCE) : nullptr;
        // Shutdown and restart are delivered only to priority power clients.
        if (timer && IOService::getPMRootDomain() && registerPrioritySleepWakeInterest(power, nullptr, nullptr)) {
            __atomic_store_n(&initialized, 2u, __ATOMIC_RELEASE);
            return 0;
        }
        if (timer) thread_call_free(timer);
        if (guard) IOLockFree(guard);
        observer.close();
        channels.close();
    }
    core.close();
    config.close();
    __atomic_store_n(&initialized, 0u, __ATOMIC_RELEASE);
    return ENOTSUP;
}
} // namespace

extern "C" int sheng_torch_control(int value) {
    if (value != 0 && value != 1) return EINVAL;
    const unsigned stage = __atomic_load_n(&initialized, __ATOMIC_ACQUIRE);
    if (!value && stage != 2u) return stage ? EBUSY : 0;
    if (!awake()) return EBUSY;
    if (value) {
        if (int rc = prepare()) return rc;
    }
    IOLockLock(guard);
    int rc = 0;
    if (!awake() || (value && (torch.state() || torchHeld))) {
        rc = EBUSY;
    } else if (value && (!sheng_camera_torch_acquire || !sheng_camera_torch_release || !sheng_camera_torch_acquire())) {
        rc = EBUSY;
    } else if (value && (!sheng_sleep_torch_guard || !sheng_sleep_torch_guard(1))) {
        sheng_camera_torch_release();
        rc = ENOTSUP;
    } else {
        if (value) {
            torchHeld = true;
            schedule();
            const bool safe = allowLight();
            if (!torch.start(bus, nowNs(), awake(), safe)) rc = EIO;
            if (!awake() && torch.state()) {
                (void)torch.stop(bus, shengtorch::Suspended);
                rc = EBUSY;
            }
        } else if (!torch.stop(bus, shengtorch::User)) {
            rc = EIO;
        }
        if (!torch.state()) (void)thread_call_cancel(timer);
        releaseIfDark();
        if (torchHeld && !torch.state()) schedule();
    }
    IOLockUnlock(guard);
    return rc;
}

extern "C" int sheng_torch_read(unsigned *reason, unsigned *ma, unsigned *leftMs) {
    *reason = *ma = *leftMs = 0;
    if (__atomic_load_n(&initialized, __ATOMIC_ACQUIRE) != 2u) return 0;
    IOLockLock(guard);
    const int state = torch.state();
    *reason = torch.reason();
    *ma = torch.ma();
    *leftMs = torch.remaining(nowNs());
    IOLockUnlock(guard);
    return state;
}
#endif
