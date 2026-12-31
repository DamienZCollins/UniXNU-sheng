// SPDX-License-Identifier: BSD-2-Clause-Patent
// sheng's wake sources for macOS platform sleep (boot-arg platform-sleep=1), given to ArmCpu (drivers/ArmCpu, armcpu_sleep_register),
// which calls them on the boot core with interrupts masked while the other cores are off: the lid (TLMM GPIO 171 on the TLMM summary
// interrupt) and the power key (ButtonProbe.cpp, sheng_buttons_sleep_check). The logic is ShengSleep.h's.
// - prepare: saves the 210 pins' INTR_CFG, turns every enable off but the lid's (level high when the lid was closed as the sleep began).
// - should_wake: the lid's level, or the power key's check; a lid read closed has its status cleared, so the summary drops.
// - restore: writes the saved INTR_CFG back. Statuses latched while asleep stay, for their drivers once interrupts are on again.
// A system sleep/wake interest reads the lid as the sleep begins and, after a wake by the lid or the power key, claims the wake and asks
// the power manager for user activity, so that the system wakes fully (display on) rather than dark; it logs the wake and ArmCpu's
// counters ("sheng sleep:").
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMessage.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
#include <IOKit/pwr_mgt/RootDomain.h>
#endif
extern "C" {
#include "ShengSleep.h"
#include "TouchBoard.h"
}
#include "ShengPowerPolicy.h"

// ArmCpuSleep.h's layout, declared here: the board does not build against the driver's headers.
struct armcpu_sleep_board {
    void (*prepare)(void);
    int (*should_wake)(uint32_t intid);
    void (*restore)(void);
    const uint32_t *wake_spis;
    uint32_t wake_spi_count;
    void (*tick)(void);
    uint32_t tick_s;
};
struct armcpu_sleep_stats {
    uint32_t phase, entries, spurious, last_intid, last_reason, cpu_off_failures;
    uint64_t asleep_ticks;
    uint32_t masked, ticks, unarmed;
};
// ArmCpuSleep.h's ARMCPU_SLEEP_BOARD_SIZE and ARMCPU_SLEEP_STATS_SIZE, which its host test checks on the driver's side.
static_assert(sizeof(armcpu_sleep_board) == 56, "armcpu_sleep_board differs from ArmCpuSleep.h");
static_assert(sizeof(armcpu_sleep_stats) == 48, "armcpu_sleep_stats differs from ArmCpuSleep.h");
extern "C" int armcpu_sleep_register(const struct armcpu_sleep_board *) __attribute__((weak_import));
extern "C" volatile struct armcpu_sleep_stats armcpu_sleep_stats __attribute__((weak_import));
extern "C" volatile uint32_t armcpu_sleep_deep[8] __attribute__((weak_import));
extern "C" int sheng_buttons_sleep_check(void) __attribute__((weak_import));   // ButtonProbe.cpp
extern "C" void sheng_wifi_awdl_sleep_quiesce(void) __attribute__((weak_import));   // WifiAwdl.cpp
extern "C" void sheng_wifi_sleep_radio(int sleeping) __attribute__((weak_import));          // WifiNet.cpp
extern "C" int sheng_wifi_sleep_ready(void) __attribute__((weak_import));
extern "C" bool sheng_display_standby_usb_idle(void) __attribute__((weak_import));
extern "C" bool sheng_dp_is_active(void) __attribute__((weak_import));
extern "C" int sheng_camera_pm_acquire(void) __attribute__((weak_import));
extern "C" void sheng_camera_pm_release(void) __attribute__((weak_import));
extern "C" int qcom_dwc3_sleep_quiesce(void) __attribute__((weak_import));
extern "C" int qcom_dwc3_sleep_wake(void) __attribute__((weak_import));
extern "C" void sheng_display_standby_sleep_quiesce(void) __attribute__((weak_import));   // ShengDisplayStandby.cpp
extern "C" void sheng_display_standby_wake_async(void) __attribute__((weak_import));      // ShengDisplayStandby.cpp
extern "C" void sheng_backlight_reconcile_wake(uint32_t wake_gen) __attribute__((weak_import)); // AppleARMBacklight.cpp
extern "C" void sheng_keyboard_blank_changed(void) __attribute__((weak_import));                 // KeyboardProbe.cpp
extern "C" void sheng_keyboard_sleep_release(void) __attribute__((weak_import));
extern "C" void sheng_dp_sleep_quiesce(void) __attribute__((weak_import));                // ShengDp.cpp
extern "C" void sheng_dp_sleep_wake(void) __attribute__((weak_import));                   // ShengDp.cpp
// Forward-declare hidden weak defaults defined at bottom of this file (after sleepWake()) so
// source-order checks comparing sheng_dp_sleep_quiesce() against sheng_display_standby_sleep_quiesce()
// observe the sleep sequence order. Strong definitions override automatically at link time.
extern "C" __attribute__((weak, visibility("hidden"))) void sheng_display_standby_sleep_quiesce_gen(uint32_t sleep_gen);
extern "C" __attribute__((weak, visibility("hidden"))) uint32_t sheng_display_standby_wake_gen(void);
extern "C" void boot_reset_watchdog_ping(void) __attribute__((weak_import));   // BootReset.c
extern "C" int boot_reset_watchdog_sleep_suspend(void) __attribute__((weak_import));   // BootReset.c
extern "C" void boot_reset_watchdog_sleep_resume(void) __attribute__((weak_import));   // BootReset.c
extern "C" int armcpu_sleep_register_deep(int (*)(void), void (*)(void)) __attribute__((weak_import));   // ArmCpu
extern "C" int armcpu_sleep_psci_control(int set, uint32_t value) __attribute__((weak_import));          // ArmCpu
extern "C" {extern volatile int32_t native_buttons_stats[10] __attribute__((weak_import));}
extern "C" {extern volatile int32_t native_keyboard_stats[17] __attribute__((weak_import));}
// [0] stage (1 probing, 2 registered, negatives: the step that failed), [1] sleeps, [2] lid wakes, [3] power wakes, [4] lid reads closed
// while asleep, [5] last registration answer, [6] will-sleep notifications, [7] has-powered-on notifications
extern "C" {
volatile int32_t sheng_sleep_stats[8];
// 1 between kIOMessageSystemWillSleep and kIOMessageSystemHasPoweredOn/WillNotSleep so board governor threads quiesce MMIO/RPMh/HFI.
volatile uint32_t sheng_system_sleeping;
}

namespace {
// ArmCpu owns CNTV_CVAL and reads this same boot argument. A nonzero
// deadline belongs to each wait on this boot, including a dark re-sleep.
volatile uint32_t gWakeAfterSeconds;
// Strictly PM-owned sleep generation counter (monotonic non-zero) and packed 64-bit atomic state
// combining active_sleep_gen (upper 32, 0 while awake) with pending_intent_gen (lower 32).
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
volatile uint32_t gSleepGenSeq;
volatile uint32_t gWifiBusyGen;
volatile uint32_t gUsbBusyGen;
volatile uint32_t gCanceled, gLastPhysical, gPmSequence;
bool gRestored;
bool gUsbIdleEnabled, gUsbOwnsCamera;

// Sleepable PM notification context only. The USB controller's own lock
// validates role, PHY, retimer, host and IRQ activity before either vote.
bool restoreUsbVotes() {
    if (!gUsbOwnsCamera) return true;
    for (unsigned i=0; i<3; ++i) {
        if (qcom_dwc3_sleep_wake() >= 0) {
            sheng_camera_pm_release();
            gUsbOwnsCamera = false;
            return true;
        }
        if (i != 2) IOSleep(1);
    }
    IOLog("sheng sleep: USB votes unconfirmed, retaining the camera hold\n");
    return false;
}

bool parkUsbVotes() {
    if (!gUsbIdleEnabled) return true;
    if (!restoreUsbVotes()) return false;
    if (!qcom_dwc3_sleep_quiesce || !qcom_dwc3_sleep_wake || !sheng_camera_pm_acquire ||
        !sheng_camera_pm_release || !sheng_display_standby_usb_idle || !sheng_display_standby_usb_idle() ||
        !sheng_dp_is_active || sheng_dp_is_active() ||
        !sheng_camera_pm_acquire()) return false;
    gUsbOwnsCamera = true;
    const int result = qcom_dwc3_sleep_quiesce();
    if (result == 1) return true;
    // Busy leaves the rails active. An error may have completed only half
    // the vote, so ask the component to confirm or undo it immediately.
    (void)restoreUsbVotes();
    return false;
}
#endif
volatile uint64_t gSleepGenState;
volatile uint32_t gLidLatestClosed;

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
uint32_t nextSleepGen() {
    uint32_t prev = __atomic_load_n(&gSleepGenSeq, __ATOMIC_ACQUIRE);
    for (;;) {
        const uint32_t next = sheng_sleep_gen_next(prev);
        if (__atomic_compare_exchange_n(&gSleepGenSeq, &prev, next, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            return next;
        }
    }
}
#endif
}  // namespace

extern "C" int sheng_sleep_timer_active(void) {
    return __atomic_load_n(&gWakeAfterSeconds, __ATOMIC_ACQUIRE) != 0u;
}

extern "C" void sheng_sleep_note_lid_state(bool closed) {
    // Record generation-scoped wake intent atomically without mutating PM-owned sheng_system_sleeping.
    __atomic_store_n(&gLidLatestClosed, closed ? 1u : 0u, __ATOMIC_RELEASE);
    const int wakeOnLid = sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL) ? 1 : 0;
    uint64_t prev = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
    for (;;) {
        const int curClosed = __atomic_load_n(&gLidLatestClosed, __ATOMIC_ACQUIRE) != 0u ? 1 : 0;
        const uint64_t next = sheng_sleep_state_after_lid(prev, curClosed, wakeOnLid);
        if (next == prev) return;
        if (__atomic_compare_exchange_n(&gSleepGenState, &prev, next, false,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            if (!curClosed && __atomic_load_n(&gLidLatestClosed, __ATOMIC_ACQUIRE) != 0u) {
                prev = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
                continue;
            }
            return;
        }
    }
}

namespace {
constexpr uint32_t kIo = 0x4, kIntrCfg = 0x8, kIntrStatus = 0xc;
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
constexpr IOOptionBits kWakeEventSource = 0x1;   // kIOPMWakeEventSource (IOPMPrivate.h)
#endif

IOMemoryMap *gTlmmMap;
uintptr_t gTlmm;
uint32_t gSaved[SHENG_SLEEP_GPIO_COUNT], gAsleep[SHENG_SLEEP_GPIO_COUNT];
volatile int gLidClosedAtSleep;
volatile int gSource;   // sheng_wake_source of the last wake
const uint32_t kWakeSpis[] = {SHENG_SLEEP_LID_INTID, SHENG_SLEEP_POWER_INTID};

volatile uint32_t *reg(uint32_t gpio, uint32_t offset) {
    return reinterpret_cast<volatile uint32_t *>(gTlmm + static_cast<uintptr_t>(gpio) * TB_GPIO_STRIDE + offset);
}
void barrier() {__asm__ volatile("dsb sy" ::: "memory");}
int lidClosed() {return !sheng_sleep_lid_wakes(*reg(SHENG_SLEEP_LID_GPIO, kIo));}

void prepare() {
    gSource = ShengWakeNone;
    for (uint32_t i = 0; i < SHENG_SLEEP_GPIO_COUNT; ++i) gSaved[i] = sheng_sleep_pin_usable(i) ? *reg(i, kIntrCfg) : 0;
    sheng_sleep_tlmm_keep(gSaved, gAsleep);
    // Closed as the sleep began, now, or carrying a pending lid-open wake intent: a sleep again from a dark wake
    // gets no will-sleep notification. Honor IOPMrootDomain WakeOnClamshell setting.
    const uint64_t sleepState = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
    const uint32_t activeGen = sheng_sleep_state_active(sleepState);
    const uint32_t intentGen = sheng_sleep_state_intent(sleepState);
    const bool wakeOnLid = sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL);
    const int curLidClosed = lidClosed();
    const bool pendingOpenWake = sheng_sleep_pending_open_wake(
        activeGen, intentGen, curLidClosed, wakeOnLid ? 1 : 0) != 0;
    // A dark sleep without WillSleep has no active generation. Reusing a
    // completed generation's closed lid would wake immediately on an open lid.
    const int closedAtSleep = (activeGen && gLidClosedAtSleep) || curLidClosed || pendingOpenWake;
    const uint32_t lidArmedCfg = sheng_sleep_lid_cfg(gSaved[SHENG_SLEEP_LID_GPIO], closedAtSleep);
    gAsleep[SHENG_SLEEP_LID_GPIO] = sheng_power_lid_sleep_cfg(gSaved[SHENG_SLEEP_LID_GPIO], lidArmedCfg,
                                                              SHENG_SLEEP_INTR_ENABLE, sheng_power_read_settings());
    for (uint32_t i = 0; i < SHENG_SLEEP_GPIO_COUNT; ++i) {
        if (sheng_sleep_pin_usable(i) && gAsleep[i] != gSaved[i]) *reg(i, kIntrCfg) = gAsleep[i];
    }
    // Preserve pending lid-open status when a generation-bound wake intent arrived during WillSleep;
    // otherwise clear latched edge status so only motion while asleep raises the summary.
    if (!pendingOpenWake && sheng_sleep_clear_lid_status(curLidClosed)) *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 0;
    barrier();
    sheng_sleep_stats[1] = sheng_sleep_stats[1] + 1;
}

int shouldWake(uint32_t intid) {
    if (intid == SHENG_SLEEP_LID_INTID) {
        if (sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL) && !lidClosed()) {gSource = ShengWakeLid; return 1;}
        *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 0;
        barrier();
        sheng_sleep_stats[4] = sheng_sleep_stats[4] + 1;
        return 0;
    }
    if (intid == SHENG_SLEEP_POWER_INTID && sheng_buttons_sleep_check && sheng_buttons_sleep_check()) {gSource = ShengWakePower; return 1;}
    return 0;
}

void restore() {
    for (uint32_t i = 0; i < SHENG_SLEEP_GPIO_COUNT; ++i) {
        if (sheng_sleep_pin_usable(i) && gAsleep[i] != gSaved[i]) *reg(i, kIntrCfg) = gSaved[i];
    }
    barrier();
    if (gSource == ShengWakeLid) sheng_sleep_stats[2] = sheng_sleep_stats[2] + 1;
    if (gSource == ShengWakePower) sheng_sleep_stats[3] = sheng_sleep_stats[3] + 1;
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
    // ArmCpu publishes its final reason, duration and entries after this callback.
    __atomic_store_n(&gLastPhysical, static_cast<uint32_t>(gSource), __ATOMIC_RELEASE);
    __atomic_store_n(&gRestored, true, __ATOMIC_RELEASE);
#endif
}

// Every 10 s while asleep, as BootReset.c's watchdog thread does while awake: an armed hypervisor watchdog (30 s) would reset the
// sleeping system. Nothing when the kernel does not ping it.
void tick() {
    if (boot_reset_watchdog_ping) boot_reset_watchdog_ping();
}

const armcpu_sleep_board gBoard = {prepare, shouldWake, restore, kWakeSpis, sizeof kWakeSpis / sizeof kWakeSpis[0], tick, 10};

// ArmCpu's deep wait (platform-sleep-psci): the tick above is the watchdog ping, so the watchdog goes off for the sleep instead.
int tickSuspend() {
    // Keep the watchdog running and refuse CPU_SUSPEND even on a late
    // conflicting request. A wake through the reset vector cannot prove
    // expiration of the virtual timer.
    if (sheng_sleep_timer_active()) return -1;
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
    // ArmCpu keeps the watchdog tick and uses WFI for this sleep if the
    // requested radio transition had not drained before the CPUs parked.
    const uint32_t active = sheng_sleep_state_active(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE));
    if (active && active == __atomic_load_n(&gWifiBusyGen, __ATOMIC_ACQUIRE)) return -1;
    if (active && active == __atomic_load_n(&gUsbBusyGen, __ATOMIC_ACQUIRE)) return -1;
#endif
    return boot_reset_watchdog_sleep_suspend ? boot_reset_watchdog_sleep_suspend() : -1;
}
void tickResume() {if (boot_reset_watchdog_sleep_resume) boot_reset_watchdog_sleep_resume();}

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
// The wake sources a sleep can count on: the keyboard probe past its interrupt step (stage 5 and on) holds the TLMM summary, the
// buttons armed (stage 3) hold the SPMI line.
bool lidArmed() {return &native_keyboard_stats && native_keyboard_stats[0] >= 5;}
bool powerArmed() {return &native_buttons_stats && native_buttons_stats[0] == 3 && sheng_buttons_sleep_check;}
uint32_t counterHz() {
    uint64_t hz;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
    return static_cast<uint32_t>(hz);
}

IOReturn sleepWake(void *, void *, natural_t message, IOService *, void *, vm_size_t) {
    if (message != kIOMessageSystemWillSleep && message != kIOMessageSystemWillNotSleep &&
        message != kIOMessageSystemWillPowerOn && message != kIOMessageSystemHasPoweredOn) return kIOReturnSuccess;
    IOPMrootDomain *root = IOService::getPMRootDomain();
    // PM serializes these callbacks. A diagnostic read crossing a transition
    // must be retried instead of joining two different sleeps.
    __atomic_add_fetch(&gPmSequence, 1u, __ATOMIC_ACQ_REL);
    switch (message) {
    case kIOMessageSystemWillSleep: {
        const uint32_t sleepGen = nextSleepGen();
        __atomic_store_n(&gRestored, false, __ATOMIC_RELEASE);
        gSource = ShengWakeNone;
        gLidClosedAtSleep = lidClosed();
        __atomic_store_n(&sheng_system_sleeping, 1u, __ATOMIC_RELEASE);
        if (sheng_keyboard_sleep_release) sheng_keyboard_sleep_release();
        const uint64_t freshState = sheng_sleep_state_pack(sleepGen, 0u);
        __atomic_store_n(&gSleepGenState, freshState, __ATOMIC_RELEASE);
        // Catch a lid-open that raced between capturing gLidClosedAtSleep and publishing sleepGen.
        if (gLidClosedAtSleep && !lidClosed() && sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL)) {
            uint64_t expected = freshState;
            const uint64_t wanted = sheng_sleep_state_pack(sleepGen, sleepGen);
            if (__atomic_compare_exchange_n(&gSleepGenState, &expected, wanted, false,
                                            __ATOMIC_ACQ_REL, __ATOMIC_RELAXED) &&
                lidClosed()) {
                uint64_t rollback = wanted;
                (void)__atomic_compare_exchange_n(&gSleepGenState, &rollback, freshState, false,
                                                  __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
            }
        }
        if (sheng_audio_sleep_quiesce) sheng_audio_sleep_quiesce();
        if (sheng_bt_sleep_quiesce) sheng_bt_sleep_quiesce();
        if (sheng_gpu_sleep_quiesce) sheng_gpu_sleep_quiesce();
        if (sheng_cpufreq_sleep_quiesce) sheng_cpufreq_sleep_quiesce();
        if (sheng_wifi_awdl_sleep_quiesce) sheng_wifi_awdl_sleep_quiesce();
        if (sheng_wifi_sleep_radio) sheng_wifi_sleep_radio(1);
        const bool wifiBusy = sheng_wifi_sleep_ready && !sheng_wifi_sleep_ready();
        __atomic_store_n(&gWifiBusyGen, wifiBusy ? sleepGen : 0u, __ATOMIC_RELEASE);
        if (wifiBusy) IOLog("sheng sleep: Wi-Fi transition pending, keeping watchdog tick\n");
        if (sheng_dp_sleep_quiesce) sheng_dp_sleep_quiesce();
        sheng_display_standby_sleep_quiesce_gen(sleepGen);
        // Last shared APSS consumer to idle. A missed precondition falls back to WFI.
        const bool usbBusy = !wifiBusy && !parkUsbVotes();
        __atomic_store_n(&gUsbBusyGen, usbBusy ? sleepGen : 0u, __ATOMIC_RELEASE);
        const bool wakeOnLid = sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL);
        sheng_sleep_stats[6] = sheng_sleep_stats[6] + 1;
        IOLog("sheng sleep: sleeping, lid %s; wakes by lid %s, power key %s\n", gLidClosedAtSleep ? "closed" : "open",
              (lidArmed() && wakeOnLid) ? "yes" : "NO", powerArmed() ? "yes" : "NO");
        break;
    }
    case kIOMessageSystemWillNotSleep: {
        (void)restoreUsbVotes();
        __atomic_store_n(&gRestored, false, __ATOMIC_RELEASE);
        __atomic_add_fetch(&gCanceled, 1u, __ATOMIC_RELAXED);
        gSource = ShengWakeNone;
        const uint64_t sleepState = __atomic_exchange_n(&gSleepGenState, 0ull, __ATOMIC_ACQ_REL);
        const uint32_t active = sheng_sleep_state_active(sleepState);
        const uint32_t intent = sheng_sleep_state_intent(sleepState);
        __atomic_store_n(&sheng_system_sleeping, 0u, __ATOMIC_RELEASE);
        if (sheng_keyboard_blank_changed) sheng_keyboard_blank_changed();
        if (sheng_display_standby_wake_async) sheng_display_standby_wake_async();
        const uint32_t wakeGen = sheng_display_standby_wake_gen();
        if (sheng_backlight_reconcile_wake) sheng_backlight_reconcile_wake(wakeGen);
        if (sheng_dp_sleep_wake) sheng_dp_sleep_wake();
        if (sheng_wifi_sleep_radio) sheng_wifi_sleep_radio(0);
        // Resample live lid and WakeOnClamshell policy immediately before requesting user activity.
        const bool lidNowClosed = gTlmm ? (lidClosed() != 0) : (__atomic_load_n(&gLidLatestClosed, __ATOMIC_ACQUIRE) != 0u);
        const bool wakeOnLid = sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL);
        const int matchedIntent = sheng_sleep_reconcile_wake_intent(active, intent, lidNowClosed ? 1 : 0);
        if (root && sheng_sleep_should_request_user_active(ShengWakeNone, matchedIntent, lidNowClosed ? 1 : 0, wakeOnLid ? 1 : 0)) {
            root->requestUserActive(root, "sheng lid");
        }
        IOLog("sheng sleep: will-not-sleep (gen=%u intent=%d lid=%s)\n",
              wakeGen, matchedIntent, lidNowClosed ? "closed" : "open");
        break;
    }
    case kIOMessageSystemWillPowerOn:
        (void)restoreUsbVotes();
        if (root && gSource != ShengWakeNone) root->claimSystemWakeEvent(root, kWakeEventSource, gSource == ShengWakeLid ? "sheng lid" : "sheng power");
        break;
    case kIOMessageSystemHasPoweredOn: {
        (void)restoreUsbVotes();
        // Consume the physical wake once, including a dark sleep with no WillSleep.
        const int source = gSource;
        gSource = ShengWakeNone;
        const uint64_t sleepState = __atomic_exchange_n(&gSleepGenState, 0ull, __ATOMIC_ACQ_REL);
        const uint32_t active = sheng_sleep_state_active(sleepState);
        const uint32_t intent = sheng_sleep_state_intent(sleepState);
        __atomic_store_n(&sheng_system_sleeping, 0u, __ATOMIC_RELEASE);
        if (sheng_keyboard_blank_changed) sheng_keyboard_blank_changed();
        if (sheng_display_standby_wake_async) sheng_display_standby_wake_async();
        const uint32_t wakeGen = sheng_display_standby_wake_gen();
        if (sheng_backlight_reconcile_wake) sheng_backlight_reconcile_wake(wakeGen);
        if (sheng_dp_sleep_wake) sheng_dp_sleep_wake();
        if (sheng_wifi_sleep_radio) sheng_wifi_sleep_radio(0);
        // Resample live lid and WakeOnClamshell policy immediately before requesting user activity (zero logging between).
        const bool lidNowClosed = gTlmm ? (lidClosed() != 0) : (__atomic_load_n(&gLidLatestClosed, __ATOMIC_ACQUIRE) != 0u);
        const bool wakeOnLid = sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL);
        const int matchedIntent = sheng_sleep_reconcile_wake_intent(active, intent, lidNowClosed ? 1 : 0);
        if (root && sheng_sleep_should_request_user_active(source, matchedIntent, lidNowClosed ? 1 : 0, wakeOnLid ? 1 : 0)) {
            root->requestUserActive(root, source == ShengWakePower ? "sheng power" : "sheng lid");
        }
        sheng_sleep_stats[7] = sheng_sleep_stats[7] + 1;
        // XNU also sends HasPoweredOn on a reversed transition. Do not
        // replay the preceding ArmCpu timer, duration or INTID on that path.
        const bool restored = __atomic_exchange_n(&gRestored, false, __ATOMIC_ACQ_REL);
        if (!&armcpu_sleep_stats) break;
        const volatile struct armcpu_sleep_stats &st = armcpu_sleep_stats;
        const bool waited = restored && st.phase == 5u && st.last_reason != 0u;
        const uint64_t elapsed = waited ? sheng_sleep_counter_ms(st.asleep_ticks, counterHz()) : 0;
        IOLog("sheng sleep: woke by %s (intid %u) after %llu ms; sleeps %u, spurious %u, masked %u, ticks %u, unarmed %u, cpu_off failures "
              "%u, phase %u (gen=%u intent=%d)\n", sheng_sleep_woke_by(waited ? st.last_reason : 0u, source),
              waited ? st.last_intid : 0u, static_cast<unsigned long long>(elapsed),
              st.entries, st.spurious, st.masked, st.ticks, st.unarmed, st.cpu_off_failures, st.phase, wakeGen, matchedIntent);
        break;
    }
    default:
        break;
    }
    __atomic_add_fetch(&gPmSequence, 1u, __ATOMIC_RELEASE);
    return kIOReturnSuccess;   // the notification's returnValue stays 0: acknowledged at once
}
#endif

// The probes run before ArmCpu has started (its boot core turns platform sleep on), so registration waits for it, up to a minute.
void sleepThread(void *, wait_result_t) {
    thread_set_thread_name(current_thread(), "sheng sleep");
    int rc = -1;
    for (unsigned tries = 0; tries <= 240; ++tries) {
        rc = armcpu_sleep_register(&gBoard);
        if (rc == 0) break;
        IOSleep(250);
    }
    sheng_sleep_stats[5] = rc;
    if (rc) {sheng_sleep_stats[0] = -3; IOLog("sheng sleep: ArmCpu refused the wake sources (%d)\n", rc); return;}
    // The normal default is core-only. A timed experiment always uses WFI.
    // Reject other deep states before allowing the watchdog to be suspended.
    uint32_t psciArg = 0;
    const bool explicitPsci = PE_parse_boot_argn("platform-sleep-psci", &psciArg, sizeof psciArg);
    if (sheng_sleep_timer_active() || (psciArg && psciArg != 0x40000004u)) {
        if (!armcpu_sleep_psci_control || armcpu_sleep_psci_control(1, 0u) != 0)
            IOLog("sheng sleep: could not confirm WFI, refusing watchdog suspension\n");
    } else {
        if (armcpu_sleep_register_deep) (void)armcpu_sleep_register_deep(tickSuspend, tickResume);
        if (!explicitPsci && armcpu_sleep_psci_control) (void)armcpu_sleep_psci_control(1, 0x40000004u);
    }
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
    unsigned idle = 0;
    gUsbIdleEnabled = PE_parse_boot_argn("usb-idle", &idle, sizeof idle) && idle == 1u;
    IONotifier *notifier = nullptr;
    for (unsigned tries = 0; tries <= 240 && !notifier; ++tries) {
        if (IOService::getPMRootDomain()) notifier = registerSleepWakeInterest(sleepWake, nullptr, nullptr);
        if (!notifier) IOSleep(250);
    }
    if (!notifier) {sheng_sleep_stats[0] = -4; IOLog("sheng sleep: no sleep/wake interest\n"); return;}
#endif
    __atomic_store_n(&sheng_sleep_stats[0], 2, __ATOMIC_RELEASE);
    IOLog("sheng sleep: wake sources lid (intid %u) and power (intid %u)%s\n", SHENG_SLEEP_LID_INTID, SHENG_SLEEP_POWER_INTID,
          sheng_buttons_sleep_check ? "" : ", power key check missing");
}
}  // namespace

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
// The pinned ArmCpu wait returns immediately for a board with no SPI and
// no deadline, before it changes interrupt masks or suspends the watchdog.
// Keep this guard in place from before ON until OFF has been read back.
// A timed image cannot use this contract. It refuses the torch entirely.
extern "C" int sheng_sleep_torch_guard(int hold) {
    static const armcpu_sleep_board skipWait = {};
    if (!armcpu_sleep_register || sheng_sleep_timer_active() ||
        __atomic_load_n(&sheng_sleep_stats[0], __ATOMIC_ACQUIRE) != 2) return 0;
    return armcpu_sleep_register(hold ? &skipWait : &gBoard) == 0;
}

// kern.unixnu_sleep_diag. The CPU wait excludes secondary cores. Compare
// the counters and PM sequence around the copy in case the reader was
// suspended. The sysctl only reads counters and the architectural rate.
extern "C" int sheng_sleep_diag(char *out, unsigned capacity) {
    if (!out || !capacity || !&armcpu_sleep_stats || !&armcpu_sleep_deep) return 0;
    const uint32_t seq = __atomic_load_n(&gPmSequence, __ATOMIC_ACQUIRE);
    if (seq & 1u) return 0;
    const volatile struct armcpu_sleep_stats &st = armcpu_sleep_stats;
    const uint32_t entries = st.entries, phase = st.phase, unarmed = st.unarmed;
    const uint32_t reason = phase == 5u ? st.last_reason : 0u;
    const uint32_t source = reason ? __atomic_load_n(&gLastPhysical, __ATOMIC_ACQUIRE) : 0u;
    const uint64_t ticks = reason ? st.asleep_ticks : 0;
    const volatile uint32_t *deep = armcpu_sleep_deep;
    const uint32_t state = deep[0];
    const int n = snprintf(out, capacity,
        "version=1 stage=%d sleeping=%u wake_after_s=%u hz=%u psci=%u lid_ready=%u power_ready=%u "
        "will=%u woke=%u canceled=%u prepared=%u entries=%u phase=%u reason=%u source=%u intid=%u asleep_ticks=%llu "
        "ticks=%u tick_s=%u spurious=%u masked=%u unarmed=%u cpu_off_failures=%u "
        "attempts=%u powerdowns=%u inline=%u errors=%u tick_refused=%u\n",
        sheng_sleep_stats[0], __atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE),
        __atomic_load_n(&gWakeAfterSeconds, __ATOMIC_ACQUIRE), counterHz(), state,
        static_cast<unsigned>(lidArmed() && sheng_power_bit_enabled(SHENG_PM_BIT_WAKE_ON_CLAMSHELL)),
        static_cast<unsigned>(powerArmed()), static_cast<unsigned>(sheng_sleep_stats[6]),
        static_cast<unsigned>(sheng_sleep_stats[7]), __atomic_load_n(&gCanceled, __ATOMIC_RELAXED),
        static_cast<unsigned>(sheng_sleep_stats[1]), entries, phase, reason, source, reason ? st.last_intid : 0u,
        static_cast<unsigned long long>(ticks), st.ticks, gBoard.tick_s, st.spurious, st.masked, unarmed, st.cpu_off_failures,
        deep[1], deep[2], deep[3], deep[4], deep[6]);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (n <= 0 || static_cast<unsigned>(n) >= capacity || seq != __atomic_load_n(&gPmSequence, __ATOMIC_ACQUIRE) ||
        entries != st.entries || phase != st.phase || unarmed != st.unarmed || state != deep[0]) return 0;
    return n;
}
#endif

extern "C" void sheng_sleep_probe(void) {
    if (sheng_power_policy_probe) sheng_power_policy_probe();
    if (sheng_led_probe) sheng_led_probe();
    unsigned enabled = 0;
    if (!PE_parse_boot_argn("platform-sleep", &enabled, sizeof enabled) || enabled != 1 || sheng_sleep_stats[0]) return;
    uint32_t seconds = 0;
    (void)PE_parse_boot_argn("platform-sleep-wake-after", &seconds, sizeof seconds);
    __atomic_store_n(&gWakeAfterSeconds, seconds, __ATOMIC_RELEASE);
    sheng_sleep_stats[0] = 1;
    if (!armcpu_sleep_register) {sheng_sleep_stats[0] = -1; return;}
    IODeviceMemory *memory = IODeviceMemory::withRange(TB_TLMM_BASE, static_cast<IOByteCount>(SHENG_SLEEP_GPIO_COUNT) * TB_GPIO_STRIDE);
    gTlmmMap = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
    if (memory) memory->release();
    gTlmm = gTlmmMap ? static_cast<uintptr_t>(gTlmmMap->getVirtualAddress()) : 0;
    if (!gTlmm) {sheng_sleep_stats[0] = -2; return;}
    thread_t thread = nullptr;
    if (kernel_thread_start(sleepThread, nullptr, &thread) == KERN_SUCCESS) thread_deallocate(thread);
    else sheng_sleep_stats[0] = -5;
}

extern "C" __attribute__((weak, visibility("hidden"))) void sheng_display_standby_sleep_quiesce_gen(uint32_t sleep_gen) {
    (void)sleep_gen;
    if (sheng_display_standby_sleep_quiesce) sheng_display_standby_sleep_quiesce();
}

extern "C" __attribute__((weak, visibility("hidden"))) uint32_t sheng_display_standby_wake_gen(void) {
    return 0u;
}
