// SPDX-License-Identifier: BSD-2-Clause-Patent
// Stock timing and sequence live in ShengPanelRate.h. Without either
// panel-hz or panel-auto no thread runs and no register is touched here.
// panel-hz=60 boots at the boot loader's 120 Hz and switches once the
// compositor's frames reach the panel; panel-hz=120 only enables the run-time switch kern.unixnu_panel_hz. The clients must already be
// paced at 60 Hz (vsync=60). Separately, panel-auto=1 on the paired 26C5035r
// frontend coordinates 60/120 with its work loop. ShengDisplayStandby.cpp owns the mapped
// registers and says when they may be touched, and tells this file about a wake or an external display change.
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <kern/thread.h>
#include <mach/mach_time.h>
#include <pexpert/pexpert.h>
#include "ShengPanelRate.h"
#include "ShengDisplayStandby.h"

extern "C" {
bool sheng_dpu9_panel_try_enter(void);
void sheng_dpu9_panel_leave(void);
extern volatile int32_t native_dpu9_stats[8];   // ShengDpu9Backend.cpp: [0] registered, [4] frames latched
extern volatile uint32_t native_touch_count, native_touch_filter[5];
uint32_t sheng_pen_hid_event_count(void) __attribute__((weak_import));
bool sheng_dp_dpu_is_active(void);
bool sheng_dpu9_cadence_supported(void);
bool sheng_dpu9_set_cadence(unsigned hz);
boolean_t ml_set_interrupts_enabled(boolean_t enable);
}

namespace {
struct PanelRate {
    IOLock *lock;    // the fields below
    uint32_t want;
    bool recheck, retry, asleep, adaptive;
    ShengPanelRateState shown;
};
PanelRate *volatile gRate;   // on the heap: the kernel's __DATA is short of room

int enter(void *, int exclusive) {
    if (!sheng_display_live_enter()) return -1;
    if (exclusive && !sheng_dpu9_panel_try_enter()) {
        sheng_display_live_leave();
        return -1;
    }
    return 0;
}
void leave(void *, int exclusive) {
    if (exclusive) sheng_dpu9_panel_leave();
    sheng_display_live_leave();
}
uint32_t readReg(void *, unsigned block, uint32_t offset) {return sheng_display_live_read(block, offset);}
void writeReg(void *, unsigned block, uint32_t offset, uint32_t value) {sheng_display_live_write(block, offset, value);}
uint64_t nowNs(void *) {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns;
}
void delayUs(void *, uint32_t us) {
    if (us >= 1000) IOSleep(us / 1000);
    else IODelay(us);
}
uint32_t irqOff(void *) {return ml_set_interrupts_enabled(FALSE) ? 1u : 0u;}
void irqOn(void *, uint32_t state) {(void)ml_set_interrupts_enabled(state ? TRUE : FALSE);}

void rateThread(void *arg, wait_result_t) {
    PanelRate *g = static_cast<PanelRate *>(arg);
    thread_set_thread_name(current_thread(), "sheng panel rate");
    const ShengPanelRateIo io = {g, enter, leave, readReg, writeReg, nowNs, delayUs, irqOff, irqOn};
    ShengPanelRateState s = {};
    ShengPanelActivity activity = {};
    uint32_t paced = 120;
    while (native_dpu9_stats[0] != 1 || native_dpu9_stats[4] < 120) IOSleep(500);
    for (;;) {
        IOLockLock(g->lock);
        const uint32_t request = g->want;
        s.want_hz = request;
        if (g->recheck) s.recheck = 1;
        if (g->retry) s.fallback = 0;
        g->recheck = g->retry = false;
        IOLockUnlock(g->lock);

        if (g->adaptive && !request) {
            const auto frames = static_cast<uint32_t>(__atomic_load_n(&native_dpu9_stats[1], __ATOMIC_RELAXED));
            const uint32_t pen = &sheng_pen_hid_event_count ? sheng_pen_hid_event_count() :
                __atomic_load_n(&native_touch_filter[0], __ATOMIC_RELAXED);
            const bool contact = __atomic_load_n(&native_touch_count, __ATOMIC_ACQUIRE) != 0u;
            s.want_hz = sheng_panel_idle_target(&activity, nowNs(nullptr) / 1000000u, frames, pen, contact,
                                                  sheng_dp_dpu_is_active(), s.recheck || s.phase != ShengPanelRateReady);
        }
        // Pace clients down before changing the panel. Do not start a
        // lower rate during boot qualification or without a live frontend.
        const bool qualifying = g->adaptive && s.phase == ShengPanelRateWaiting;
        if (g->adaptive && s.phase != ShengPanelRateReady) s.want_hz = 120u;
        if (g->adaptive && s.want_hz == 60u && !s.fallback && (paced != 60u || s.recheck)) {
            if (!sheng_dpu9_set_cadence(60u)) { IOSleep(250); continue; }
            paced = 60u;
        }
        const uint32_t was = s.hz, checks = s.rechecks;
        const int phase = s.phase, reason = s.reason;
        uint32_t again = sheng_panel_rate_service(&io, &s);
        // Never advance the compositor to 120 until both links confirm it,
        // including the automatic rollback after a failed 60 Hz change.
        if (g->adaptive && s.phase == ShengPanelRateReady && s.hz == 120u && paced != 120u) {
            if (sheng_dpu9_set_cadence(120u)) paced = 120u;
            else again = 250u;
        }
        if (g->adaptive && !request && !again && s.phase == ShengPanelRateReady && !s.fallback)
            again = s.hz == 60u ? 64u : 250u;
        if (g->adaptive && !again && s.phase == ShengPanelRateReady &&
            ((qualifying && request == 60u) || (s.hz == 60u && s.want_hz == 120u && s.reason == ShengPanelRateBusy)))
            again = 100u;
        if (s.hz != was || s.phase != phase || s.reason != reason || s.rechecks != checks) {
            char row[256];
            sheng_panel_rate_row(&s, row, sizeof row);
            IOLog("%s\n", row);
        }

        IOLockLock(g->lock);
        g->shown = s;
        if (!again && !g->recheck && !g->retry && g->want == request) {
            g->asleep = true;
            (void)IOLockSleep(g->lock, g, THREAD_UNINT);
            g->asleep = false;
        }
        IOLockUnlock(g->lock);
        IOSleep(again ? again : 500);   // after an event: let the display settle before measuring it
    }
}

void wake(PanelRate *g) {if (g->asleep) IOLockWakeup(g->lock, g, true);}
}  // namespace

extern "C" void sheng_panel_rate_probe(void) {
    unsigned hz = 0, vsync = 0, automatic = 0;
    const bool fixed = PE_parse_boot_argn("panel-hz", &hz, sizeof hz);
    const bool adaptive = PE_parse_boot_argn("panel-auto", &automatic, sizeof automatic) && automatic == 1;
    if (__atomic_load_n(&gRate, __ATOMIC_ACQUIRE) || fixed == adaptive ||
        (fixed && hz != 60 && hz != 120) || (adaptive && !sheng_dpu9_cadence_supported())) return;
    if (!PE_parse_boot_argn("vsync", &vsync, sizeof vsync) || (adaptive ? vsync != 120 : vsync != 60)) {
        IOLog("[panel rate] off: panel-hz needs vsync=60, panel-auto needs vsync=120 (vsync=%u)\n", vsync);
        return;
    }
    PanelRate *g = static_cast<PanelRate *>(IOMallocZero(sizeof(PanelRate)));
    if (!g) return;
    g->lock = IOLockAlloc();
    g->adaptive = adaptive;
    g->want = g->shown.want_hz = hz;
    thread_t thread = nullptr;
    if (!g->lock) {
        IOFree(g, sizeof(PanelRate));
        return;
    }
    // The single standby probe owns startup. No sysctl user may see a
    // writable panel controller until a worker exists to handle requests.
    if (kernel_thread_start(rateThread, g, &thread) != KERN_SUCCESS) {
        IOLockFree(g->lock);
        IOFree(g, sizeof(PanelRate));
        return;
    }
    __atomic_store_n(&gRate, g, __ATOMIC_RELEASE);
    thread_deallocate(thread);
}

// After a wake, a standby exit, or an external display coming or going: confirm the rate, and put it back if the registers were lost.
extern "C" void sheng_panel_rate_recheck(void) {
    PanelRate *g = __atomic_load_n(&gRate, __ATOMIC_ACQUIRE);
    if (!g) return;
    IOLockLock(g->lock);
    g->recheck = true;
    wake(g);
    IOLockUnlock(g->lock);
}

// A read returns the confirmed rate (0 none yet). Write 60/120, or 0 to
// resume automatic operation on a panel-auto boot. -1 disabled, -2 invalid.
extern "C" int sheng_panel_rate_control(int set, int value) {
    PanelRate *g = __atomic_load_n(&gRate, __ATOMIC_ACQUIRE);
    if (!g) return -1;
    if (set && value != 60 && value != 120 && !(g->adaptive && value == 0)) return -2;
    IOLockLock(g->lock);
    const int now = static_cast<int>(g->shown.hz);
    if (set) {
        g->want = static_cast<uint32_t>(value);
        g->retry = true;
        wake(g);
    }
    IOLockUnlock(g->lock);
    return set ? 0 : now;
}

extern "C" unsigned sheng_panel_rate_diag_row(char *row, unsigned size) {
    PanelRate *g = __atomic_load_n(&gRate, __ATOMIC_ACQUIRE);
    if (!g || !row || !size) return 0;
    IOLockLock(g->lock);
    const ShengPanelRateState copy = g->shown;
    IOLockUnlock(g->lock);
    return sheng_panel_rate_row(&copy, row, size);
}
