#!/usr/bin/env python3
"""Host tests of sheng's platform sleep wake sources (package/tests/sheng_sleep_host.c, package/ShengSleep.h)
and real ShengSleep.cpp callbacks, timed WFI policy and the read-only experiment tools."""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'kits/sheng' if (ROOT / 'kits/sheng').is_dir() else ROOT / 'package'
TOOLS = ROOT / 'tools/sheng-sleep'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--armcpu', type=Path, help='Also exercise the selected ArmCpuSleep.h timer logic')
parser.add_argument('--arm64e-syntax', action='store_true', help='Check the real source with Clang and mock IOKit headers')
options = parser.parse_args()
armcpu = options.armcpu
extra_flags = []
if armcpu:
    source = (armcpu / 'ArmCpu.cpp').read_text()
    for needle in ('kVirtualTimerPpi = 27;', 'PE_parse_boot_argn ("platform-sleep-wake-after"',
                   'armcpu_sleep_deadline (start, gSleepWakeAfterS, gCounterHz)', 'st.last_reason = ArmcpuWakePowerdown;',
                   'if (!armcpu_sleep_armed (keep) && wakeAt == ARMCPU_SLEEP_NEVER)',
                   '__atomic_store_n (&gSleepBoard, board, __ATOMIC_RELEASE)'):
        if needle not in source:
            raise SystemExit('Recheck ArmCpu timing or ABI: ' + needle)
    extra_flags = ['-DCHECK_ARMCPU', '-I', str(armcpu)]

with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'sheng-sleep-host'
    subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined',
                    str(PACKAGE / 'tests/sheng_sleep_host.c'), '-o', str(exe)], check=True)
    result = subprocess.run([str(exe)], capture_output=True, text=True)
sys.stderr.write(result.stderr)
if result.returncode != 0:
    raise SystemExit('FAIL: sheng sleep host tests')
print(result.stdout.strip())
sleep_src = (PACKAGE / 'ShengSleep.cpp').read_text()
if 'armcpu_sleep_psci_control(1, 0x40000004u)' not in sleep_src:
    raise SystemExit('FAIL: ShengSleep.cpp must default platform-sleep-psci to core-level 0x40000004u')
if 'armcpu_sleep_psci_control(1, 0x41000044u)' in sleep_src:
    raise SystemExit('FAIL: ShengSleep.cpp must not default to cluster 0x41000044u (resets to fastboot on wake)')
if sleep_src.index('sheng_dp_sleep_quiesce()') > sleep_src.index('sheng_display_standby_sleep_quiesce_gen('):
    raise SystemExit('FAIL: ShengSleep.cpp must call sheng_dp_sleep_quiesce() BEFORE sheng_display_standby_sleep_quiesce_gen()')
if sleep_src.index('sheng_dp_sleep_quiesce()') > sleep_src.index('sheng_display_standby_sleep_quiesce()'):
    raise SystemExit('FAIL: ShengSleep.cpp legacy weak fallback must appear after sleepWake()')
psci_patch = (ROOT / 'patches/xnu-12377/sheng-psci-idle.patch').read_text()
for marker in ('+\t\t\tsheng_clean_poc(cpu_data_ptr, sizeof(cpu_data_t));',
               '+\t\t\tsheng_clean_poc(CpuDataEntries, sizeof(CpuDataEntries));',
               '+\t\t\tsheng_clean_poc(&cpu_ttep, sizeof(cpu_ttep));',
               '+\t\t\tsheng_clean_poc(&wake_abstime, sizeof(wake_abstime));'):
    if marker not in psci_patch:
        raise SystemExit(f'FAIL: sheng-psci-idle.patch missing sleep-hook PoC clean: {marker!r}')

MOCK_HEADERS = {
    'IOKit/IOLib.h': r'''
#pragma once
#include <stdint.h>
typedef int IOReturn;
typedef uint32_t natural_t;
typedef uint32_t IOOptionBits;
typedef uint64_t IOByteCount;
typedef size_t vm_size_t;
constexpr IOReturn kIOReturnSuccess = 0;
constexpr uint32_t kIOMapAnywhere = 0;
constexpr uint32_t kIOMapInhibitCache = 0;
#include <cstdarg>
static char lastLog[512];
static inline void IOLog(const char *format, ...) __attribute__((format(printf,1,2)));
static inline void IOLog(const char *format, ...) {
    va_list ap;
    va_start(ap, format);
    vsnprintf(lastLog, sizeof lastLog, format, ap);
    va_end(ap);
}
static inline void IOSleep(unsigned) {}
''',
    'IOKit/IOMemoryDescriptor.h': r'''
#pragma once
static uintptr_t fakeMap;
class IOMemoryMap { public: uintptr_t getVirtualAddress() const { return fakeMap; } };
''',
    'IOKit/IODeviceMemory.h': r'''
#pragma once
#include <IOKit/IOMemoryDescriptor.h>
class IODeviceMemory {
public:
    static IODeviceMemory *withRange(uint64_t, IOByteCount) { static IODeviceMemory mem; return &mem; }
    IOMemoryMap *map(uint32_t) { static IOMemoryMap m; return &m; }
    void release() {}
};
''',
    'IOKit/IOMessage.h': r'''
#pragma once
constexpr uint32_t kIOMessageSystemWillSleep = 0xe0000280u;
constexpr uint32_t kIOMessageSystemWillNotSleep = 0xe0000290u;
constexpr uint32_t kIOMessageSystemWillPowerOn = 0xe0000320u;
constexpr uint32_t kIOMessageSystemHasPoweredOn = 0xe0000300u;
''',
    'kern/thread.h': r'''
#pragma once
typedef void *thread_t;
typedef int wait_result_t;
typedef int kern_return_t;
constexpr kern_return_t KERN_SUCCESS = 0;
typedef void (*thread_continue_t)(void *, wait_result_t);
static inline thread_t current_thread(void) { return nullptr; }
static inline void thread_set_thread_name(thread_t, const char *) {}
static inline void thread_deallocate(thread_t) {}
static inline kern_return_t kernel_thread_start(thread_continue_t fn, void *p, thread_t *) { fn(p,0); return KERN_SUCCESS; }
''',
    'kern/clock.h': '#pragma once\n',
    'pexpert/pexpert.h': r'''
#pragma once
#include <stdint.h>
static bool platformEnabled, psciExplicit;
static uint32_t wakeAfterArg, psciArgValue;
static inline int PE_parse_boot_argn(const char *arg, void *out, int size) {
    if (size != 4) return 0;
    if (!strcmp(arg,"platform-sleep") && platformEnabled) *(unsigned *)out = 1;
    else if (!strcmp(arg,"platform-sleep-wake-after") && wakeAfterArg) *(uint32_t *)out = wakeAfterArg;
    else if (!strcmp(arg,"platform-sleep-psci") && psciExplicit) *(uint32_t *)out = psciArgValue;
    else return 0;
    return 1;
}
''',
    'IOKit/pwr_mgt/RootDomain.h': r'''
#pragma once
#include <IOKit/IOLib.h>
#include <string>
#include <vector>
class IOService;
class IONotifier {};
class IOPMrootDomain {
public:
    std::vector<std::string> userActiveReasons;
    std::vector<std::string> wakeEventReasons;
    void requestUserActive(void *, const char *reason) {
        userActiveReasons.push_back(reason ? reason : "");
    }
    void claimSystemWakeEvent(void *, IOOptionBits, const char *reason) {
        wakeEventReasons.push_back(reason ? reason : "");
    }
};
''',
    'IOKit/IOService.h': r'''
#pragma once
#include <IOKit/pwr_mgt/RootDomain.h>
class IOService {
public:
    static inline IOPMrootDomain *mockRoot = nullptr;
    static IOPMrootDomain *getPMRootDomain() { return mockRoot; }
};
typedef IOReturn (*IOServiceInterestHandler)(void *, void *, natural_t, IOService *, void *, vm_size_t);
static inline IONotifier *registerSleepWakeInterest(IOServiceInterestHandler, void *, void *) {
    static IONotifier notifier;
    return &notifier;
}
''',
}

INTEGRATION_DRIVER = r'''
#ifndef __APPLE__
#define weak_import weak
#endif
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
static uint32_t fakeHz = 1234567u;
#include "ShengSleep_host.cpp"
#ifdef CHECK_ARMCPU
namespace cpu {
#include "ArmCpuSleep.h"
}
static_assert(sizeof(cpu::armcpu_sleep_board) == sizeof(armcpu_sleep_board));
static_assert(sizeof(cpu::armcpu_sleep_stats) == sizeof(struct armcpu_sleep_stats));
static_assert(cpu::ArmcpuWakeTimer == SHENG_SLEEP_ARMCPU_TIMER && cpu::ArmcpuWakePowerdown == SHENG_SLEEP_ARMCPU_POWERDOWN);
static_assert(cpu::ArmcpuDeepSlotCount == 8 && cpu::ArmcpuDeepTickRefused == 6);
#endif

static unsigned gChecks = 0;
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "sheng_sleep_int:%d: FAILED: %s\n", __LINE__, #x); exit(1); } ++gChecks; } while (0)

// Injectable board/platform hooks observed by the real ShengSleep.cpp callbacks.
static std::vector<std::string> gOrder;
static unsigned gPowerKeyPressed = 0;
static unsigned gKbReconcileCalls = 0;
static unsigned releasesOnSleep;
static bool dpActive;
static const armcpu_sleep_board *registeredBoard;
static unsigned gBacklightReconcileCalls = 0;
static uint32_t gBacklightLastGen = 0;
static uint32_t gFakeWakeGen = 0;
static int wifiReady = 1, radioSleeping, watchdogStops;
static bool screenIdle, cameraIdle, cameraHeld;
static int usbResult = 1, usbFailures, parks, resumes;
static unsigned int deepRegistrations, psciChanges, pings;

extern "C" {
volatile uint32_t sheng_pm_settings_mask = SHENG_PM_SETTINGS_DEFAULT;
volatile struct armcpu_sleep_stats armcpu_sleep_stats = {};
volatile uint32_t armcpu_sleep_deep[8] = {};
volatile int32_t native_buttons_stats[10] = {3};
volatile int32_t native_keyboard_stats[17] = {7};
int armcpu_sleep_register(const struct armcpu_sleep_board *board) {
    CHECK(board && (board == &gBoard ? board->tick && board->tick_s : !board->wake_spi_count));
    registeredBoard=board;
    return 0;
}
int armcpu_sleep_register_deep(int (*stop)(void), void (*resume)(void)) {
    CHECK(stop && resume); ++deepRegistrations; return 0;
}
int armcpu_sleep_psci_control(int set, uint32_t state) {
    if (!set) return (int)armcpu_sleep_deep[0];
    ++psciChanges; armcpu_sleep_deep[0] = state; return 0;
}
int sheng_buttons_sleep_check(void) { return gPowerKeyPressed ? 1 : 0; }
void sheng_audio_sleep_quiesce(void) {}
void sheng_bt_sleep_quiesce(void) {}
void sheng_gpu_sleep_quiesce(void) {}
void sheng_cpufreq_sleep_quiesce(void) {}
void sheng_wifi_awdl_sleep_quiesce(void) {}
void sheng_wifi_sleep_radio(int sleeping) { radioSleeping = sleeping; }
int sheng_wifi_sleep_ready(void) { CHECK(radioSleeping); return wifiReady; }
bool sheng_display_standby_usb_idle(void) { return screenIdle; }
bool sheng_dp_is_active(void) { return dpActive; }
int sheng_camera_pm_acquire(void) {
    CHECK(!cameraHeld);
    cameraHeld = cameraIdle;
    return cameraHeld;
}
void sheng_camera_pm_release(void) { CHECK(cameraHeld); cameraHeld = false; }
int qcom_dwc3_sleep_quiesce(void) {
    CHECK(cameraHeld && screenIdle && wifiReady && radioSleeping && gOrder.back()=="standby_quiesce");
    ++parks;
    gOrder.push_back("usb_quiesce");
    return usbResult;
}
int qcom_dwc3_sleep_wake(void) {
    CHECK(cameraHeld);
    ++resumes;
    gOrder.push_back("usb_wake");
    if (usbFailures) { --usbFailures; return -1; }
    return 1;
}
void sheng_dp_sleep_quiesce(void) { gOrder.push_back("dp_quiesce"); }
void sheng_dp_sleep_wake(void) { gOrder.push_back("dp_wake"); }
void sheng_display_standby_sleep_quiesce(void) { gOrder.push_back("standby_quiesce"); }
extern uint32_t gStrongFakeWakeGen;
void sheng_display_standby_wake_async(void) { ++gStrongFakeWakeGen; gOrder.push_back("standby_wake"); }
void sheng_backlight_reconcile_wake(uint32_t wake_gen) { ++gBacklightReconcileCalls; gBacklightLastGen = wake_gen; }
void sheng_keyboard_blank_changed(void) { ++gKbReconcileCalls; }
void sheng_keyboard_sleep_release(void) { CHECK(sheng_system_sleeping); ++releasesOnSleep; }
void boot_reset_watchdog_ping(void) { ++pings; }
int boot_reset_watchdog_sleep_suspend(void) { ++watchdogStops; return 0; }
void boot_reset_watchdog_sleep_resume(void) {}
void sheng_power_policy_probe(void) {}
void sheng_led_probe(void) {}
}

static uint8_t gTlmmMem[SHENG_SLEEP_GPIO_COUNT * TB_GPIO_STRIDE];
static void setLidOpen(bool open) {
    *reg(SHENG_SLEEP_LID_GPIO, kIo) = open ? 1u : 0u;
}
static void resetTlmm(bool lidOpen) {
    memset(gTlmmMem, 0, sizeof gTlmmMem);
    gTlmm = reinterpret_cast<uintptr_t>(gTlmmMem);
    *reg(SHENG_SLEEP_LID_GPIO, kIntrCfg) = 0x7fu;
    *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 1u;
    setLidOpen(lidOpen);
}

int main() {
    IOPMrootDomain root;
    IOService::mockRoot = &root;
    resetTlmm(false);

    // 1. 30 s WillSleep window + lid open + prepare() + WillNotSleep reconciliation.
    gOrder.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    CHECK(sheng_system_sleeping == 1u);
    CHECK(gOrder.size() == 2 && gOrder[0] == "dp_quiesce" && gOrder[1] == "standby_quiesce");
    const uint64_t gen1State = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
    CHECK(sheng_sleep_state_active(gen1State) == 1u && sheng_sleep_state_intent(gen1State) == 0u);

    // Lid opens during WillSleep with WakeOnClamshell=1: records intent without clearing sheng_system_sleeping.
    setLidOpen(true);
    sheng_sleep_note_lid_state(false);
    CHECK(sheng_system_sleeping == 1u);
    CHECK(sheng_sleep_state_intent(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE)) == 1u);

    // prepare() keeps lid armed level-high enabled and preserves latched INTR_STATUS for immediate exit.
    *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 1u;
    prepare();
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrCfg) == 0x73u);
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) == 1u);
    restore();

    // WillNotSleep clears sleeping, notifies keyboard & backlight, and requests user activity.
    gKbReconcileCalls = 0; gBacklightReconcileCalls = 0;
    root.userActiveReasons.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemWillNotSleep, nullptr, nullptr, 0);
    CHECK(sheng_system_sleeping == 0u);
    CHECK(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE) == 0ull);
    CHECK(gKbReconcileCalls == 1u && gBacklightReconcileCalls == 1u && gBacklightLastGen == gStrongFakeWakeGen && gStrongFakeWakeGen == 1u);
    CHECK(root.userActiveReasons.size() == 1 && root.userActiveReasons[0] == "sheng lid");
    // A dark sleep may enter prepare() without a new WillSleep. The canceled
    // sleep's closed lid must not arm a level-high interrupt on an open lid.
    const uint32_t awakeLidCfg = *reg(SHENG_SLEEP_LID_GPIO, kIntrCfg);
    prepare();
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrCfg) == awakeLidCfg);
    restore();

    // 2. Lid open then re-close during WillSleep must clear intent and suppress requestUserActive.
    setLidOpen(false);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    const uint32_t gen2 = sheng_sleep_state_active(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE));
    CHECK(gen2 == 2u);
    setLidOpen(true);
    sheng_sleep_note_lid_state(false);
    CHECK(sheng_sleep_state_intent(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE)) == 2u);
    setLidOpen(false);
    sheng_sleep_note_lid_state(true);
    CHECK(sheng_sleep_state_intent(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE)) == 0u);
    *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 1u;
    prepare();
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) == 0u);
    restore();
    root.userActiveReasons.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(root.userActiveReasons.empty());

    // 3. Packed 64-bit gSleepGenState: delayed gen-N CAS cannot overwrite gen-(N+1)'s intent.
    setLidOpen(false);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    uint64_t staleGen3 = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
    CHECK(sheng_sleep_state_active(staleGen3) == 3u);
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    setLidOpen(true);
    sheng_sleep_note_lid_state(false);
    const uint64_t liveGen4 = __atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE);
    CHECK(sheng_sleep_state_active(liveGen4) == 4u && sheng_sleep_state_intent(liveGen4) == 4u);
    // Simulate delayed writer from gen 3 trying to CAS staleGen3 -> pack(3, 3): MUST fail and preserve pack(4, 4).
    const bool staleCasOk = __atomic_compare_exchange_n(
        &gSleepGenState, &staleGen3, sheng_sleep_state_pack(3u, 3u), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    CHECK(!staleCasOk);
    CHECK(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE) == liveGen4);
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);

    // 4. Stale ShengWakePower cleared at WillSleep so reversed sleep without prepare() does NOT wake full.
    setLidOpen(false);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    prepare();
    gPowerKeyPressed = 1;
    CHECK(shouldWake(SHENG_SLEEP_POWER_INTID) == 1);
    CHECK(gSource == ShengWakePower);
    gPowerKeyPressed = 0;
    restore();
    root.userActiveReasons.clear();
    root.wakeEventReasons.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemWillPowerOn, nullptr, nullptr, 0);
    CHECK(root.wakeEventReasons.size() == 1 && root.wakeEventReasons[0] == "sheng power");
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(root.userActiveReasons.size() == 1 && root.userActiveReasons[0] == "sheng power");
    // A later transition cannot replay the previous physical wake source.
    sleepWake(nullptr, nullptr, kIOMessageSystemWillPowerOn, nullptr, nullptr, 0);
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(root.wakeEventReasons.size() == 1 && root.userActiveReasons.size() == 1);
    setLidOpen(true);
    prepare();
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrCfg) == awakeLidCfg);
    restore();
    setLidOpen(false);
    // Now start next sleep (WillSleep) and reverse straight to HasPoweredOn WITHOUT calling prepare().
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    CHECK(gSource == ShengWakeNone);
    root.userActiveReasons.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(root.userActiveReasons.empty());

    // 5. WakeOnClamshell=0 suppresses lid intent, masks lid IRQ, rejects lid shouldWake, and skips lid userActive,
    //    while still waking keyboard thread on HasPoweredOn and honoring power-key wake.
    __atomic_store_n(&sheng_pm_settings_mask, SHENG_PM_SETTINGS_DEFAULT & ~SHENG_PM_BIT_WAKE_ON_CLAMSHELL, __ATOMIC_RELEASE);
    setLidOpen(false);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    setLidOpen(true);
    sheng_sleep_note_lid_state(false);
    CHECK(sheng_sleep_state_intent(__atomic_load_n(&gSleepGenState, __ATOMIC_ACQUIRE)) == 0u);
    *reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) = 1u;
    prepare();
    CHECK((*reg(SHENG_SLEEP_LID_GPIO, kIntrCfg) & SHENG_SLEEP_INTR_ENABLE) == 0u);
    CHECK(*reg(SHENG_SLEEP_LID_GPIO, kIntrStatus) == 0u);
    CHECK(shouldWake(SHENG_SLEEP_LID_INTID) == 0);
    gPowerKeyPressed = 1;
    CHECK(shouldWake(SHENG_SLEEP_POWER_INTID) == 1);
    gPowerKeyPressed = 0;
    restore();
    gKbReconcileCalls = 0;
    root.userActiveReasons.clear();
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(gKbReconcileCalls == 1u);
    CHECK(root.userActiveReasons.size() == 1 && root.userActiveReasons[0] == "sheng power");

    // The last CPU reads only the PM snapshot. A late progress update
    // cannot change the decision or strand a future sleep in shallow idle.
    wifiReady = 0;
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    wifiReady = 1;
    CHECK(tickSuspend() != 0 && watchdogStops == 0);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillNotSleep, nullptr, nullptr, 0);
    CHECK(!radioSleeping);
    sleepWake(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0);
    CHECK(tickSuspend() == 0 && watchdogStops == 1);
    tickResume();
    sleepWake(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0);
    CHECK(!radioSleeping);
    CHECK(!parks && !resumes && !cameraHeld);
    const auto notify = [](natural_t msg) { sleepWake(nullptr, nullptr, msg, nullptr, nullptr, 0); };
    gUsbIdleEnabled = true;
    notify(kIOMessageSystemWillSleep);
    CHECK(!parks && tickSuspend() != 0);
    notify(kIOMessageSystemWillNotSleep);
    screenIdle = true;
    notify(kIOMessageSystemWillSleep);
    CHECK(!parks && tickSuspend() != 0);
    notify(kIOMessageSystemWillNotSleep);
    cameraIdle = true;
    dpActive = true;
    notify(kIOMessageSystemWillSleep);
    CHECK(!parks && tickSuspend()!=0 && !cameraHeld);
    notify(kIOMessageSystemWillNotSleep);
    dpActive = false;
    wifiReady = 0;
    notify(kIOMessageSystemWillSleep);
    CHECK(!parks && tickSuspend() != 0);
    notify(kIOMessageSystemWillNotSleep);
    wifiReady = 1;
    for (int rc: {0,-1}) {
        usbResult = rc;
        notify(kIOMessageSystemWillSleep);
        CHECK(!cameraHeld && !gUsbOwnsCamera && tickSuspend() != 0);
        notify(kIOMessageSystemWillNotSleep);
    }
    CHECK(parks==2 && resumes==2);
    usbResult = 1;
    notify(kIOMessageSystemWillSleep);
    CHECK(cameraHeld && tickSuspend()==0 && parks==3);
    tickResume();
    gOrder.clear();
    notify(kIOMessageSystemWillNotSleep);
    CHECK(!cameraHeld && gOrder.front()=="usb_wake" && resumes==3);
    notify(kIOMessageSystemWillSleep);
    usbFailures = 3;
    notify(kIOMessageSystemWillPowerOn);
    CHECK(cameraHeld && gUsbOwnsCamera && resumes==6);
    gOrder.clear();
    notify(kIOMessageSystemHasPoweredOn);
    CHECK(!cameraHeld && !gUsbOwnsCamera && resumes==7 && gOrder.front()=="usb_wake");
    notify(kIOMessageSystemHasPoweredOn);
    CHECK(resumes==7);
    notify(kIOMessageSystemWillSleep);
    notify(kIOMessageSystemWillPowerOn);
    notify(kIOMessageSystemHasPoweredOn);
    CHECK(!cameraHeld && parks==5 && resumes==8);

    // Inject the real probe and sleep thread. Neither the default board nor
    // an explicit WFI request invents a timer. An unknown state is refused.
    fakeMap = reinterpret_cast<uintptr_t>(gTlmmMem);
    sheng_sleep_probe();
    CHECK(!sheng_sleep_stats[0] && !sheng_sleep_timer_active());
    CHECK(!sheng_sleep_torch_guard(1) && releasesOnSleep > 0);
    platformEnabled = true;
    const auto probe = [](bool explicitState, uint32_t requestedState, uint32_t seconds) {
        sheng_sleep_stats[0] = 0;
        psciExplicit = explicitState;
        psciArgValue = requestedState;
        wakeAfterArg = seconds;
        psciChanges = deepRegistrations = 0;
        armcpu_sleep_deep[0] = explicitState ? requestedState : 0;
        sheng_sleep_probe();
        CHECK(sheng_sleep_stats[0] == 2 && sheng_sleep_timer_active() == (seconds != 0));
    };
    probe(false,0,0);
    CHECK(sheng_sleep_torch_guard(1) && registeredBoard != &gBoard);
#ifdef CHECK_ARMCPU
    {
        uint32_t saved[ARMCPU_SLEEP_SPI_WORDS], keep[ARMCPU_SLEEP_SPI_WORDS];
        memset(saved,0xff,sizeof saved);
        cpu::armcpu_sleep_keep(saved,registeredBoard->wake_spis,registeredBoard->wake_spi_count,keep);
        CHECK(!cpu::armcpu_sleep_armed(keep));
    }
#endif
    CHECK(sheng_sleep_torch_guard(0) && registeredBoard == &gBoard);
    CHECK(deepRegistrations == 1 && psciChanges == 1 && armcpu_sleep_deep[0] == 0x40000004u);
    probe(true,0,0);
    CHECK(deepRegistrations == 1 && !psciChanges && !armcpu_sleep_deep[0]);
    probe(true,0x41000044u,0);
    CHECK(!deepRegistrations && psciChanges == 1 && !armcpu_sleep_deep[0]);
    for (uint32_t requested : {0u,0x40000004u,0x41000044u}) {
        probe(true,requested,120);
        CHECK(!sheng_sleep_torch_guard(1) && registeredBoard == &gBoard);
        CHECK(!deepRegistrations && psciChanges == 1 && !armcpu_sleep_deep[0]);
    }
    probe(false,0,120);
    CHECK(!deepRegistrations && !armcpu_sleep_deep[0]);
    const int stops = watchdogStops;
    CHECK(tickSuspend() < 0 && watchdogStops == stops);
    gBoard.tick();
    CHECK(pings == 1);

    // Counter conversion uses the reported rate. Avoid both division by
    // zero at a low rate and multiplying the full 64-bit tick count.
    CHECK(sheng_sleep_counter_ms(100,0) == 0);
    CHECK(sheng_sleep_counter_ms(2,3) == 666);
    CHECK(sheng_sleep_counter_ms(UINT64_MAX,1) == 0);
    CHECK(sheng_sleep_counter_ms(UINT64_MAX,UINT32_MAX) == (UINT64_C(1)<<32)*1000 + 1000);
    CHECK(sheng_sleep_counter_ms(120ull*fakeHz + 1235, fakeHz) == 120001);
    CHECK(!strcmp(sheng_sleep_woke_by(SHENG_SLEEP_ARMCPU_POWERDOWN, ShengWakeNone),"powerdown"));
    CHECK(!strcmp(sheng_sleep_woke_by(SHENG_SLEEP_ARMCPU_POWERDOWN, ShengWakeLid),"lid"));

    char diag[768] = {};
    CHECK(sheng_sleep_diag(diag, sizeof diag) > 0);
    printf("before %s", diag);
    root.wakeEventReasons.clear();
    root.userActiveReasons.clear();
    notify(kIOMessageSystemWillSleep);
    prepare();
#ifdef CHECK_ARMCPU
    // Simulate only deadline dispatch, without issuing WFI, PSCI or an IRQ.
    const uint64_t start = UINT64_C(1)<<40;
    const uint64_t deadline = cpu::armcpu_sleep_deadline(start, gWakeAfterSeconds, fakeHz);
    const uint64_t interval = uint64_t(gBoard.tick_s)*fakeHz;
    uint64_t next = start + interval;
    CHECK(cpu::armcpu_sleep_deep_state(0x40000004u, 1, 1, tickSuspend() == 0) == 0);
    CHECK(cpu::armcpu_sleep_timer(next-1, deadline, &next, interval) == cpu::ArmcpuTimerNothing);
    for (;;) {
        const uint64_t now = cpu::armcpu_sleep_next(deadline, next);
        const auto event = cpu::armcpu_sleep_timer(now, deadline, &next, interval);
        if (event == cpu::ArmcpuTimerWake) { CHECK(now == deadline); break; }
        CHECK(event == cpu::ArmcpuTimerTick && armcpu_sleep_stats.ticks < 12);
        gBoard.tick();
        ++armcpu_sleep_stats.ticks;
    }
    CHECK(pings == 12 && armcpu_sleep_stats.ticks == 11 && watchdogStops == stops);
#else
    armcpu_sleep_stats.ticks = 11;
#endif
    restore();
    armcpu_sleep_stats.phase = 5;
    armcpu_sleep_stats.entries = 1;
    armcpu_sleep_stats.last_reason = SHENG_SLEEP_ARMCPU_TIMER;
    armcpu_sleep_stats.last_intid = 27;
    armcpu_sleep_stats.asleep_ticks = 120ull*fakeHz;
    notify(kIOMessageSystemWillPowerOn);
    notify(kIOMessageSystemHasPoweredOn);
    CHECK(root.wakeEventReasons.empty() && root.userActiveReasons.empty());
    CHECK(strstr(lastLog, "woke by timer (intid 27) after 120000 ms"));
    const int n = sheng_sleep_diag(diag, sizeof diag);
    CHECK(n > 0 && (size_t)n == strlen(diag) && n < (int)sizeof diag);
    printf("after %s", diag);
    CHECK(strstr(diag, "stage=2 sleeping=0 wake_after_s=120 hz=1234567 psci=0 "));
    CHECK(strstr(diag, "entries=1 phase=5 reason=2 source=0 intid=27 asleep_ticks=148148040 "));
    CHECK(!sheng_sleep_diag(nullptr, sizeof diag) && !sheng_sleep_diag(diag,0));
    CHECK(!sheng_sleep_diag(diag, n) && sheng_sleep_diag(diag, n+1) == n);
    ++gPmSequence;
    CHECK(!sheng_sleep_diag(diag, sizeof diag));
    ++gPmSequence;
    notify(kIOMessageSystemWillSleep);
    notify(kIOMessageSystemHasPoweredOn);
    CHECK(strstr(lastLog,"woke by nothing (intid 0) after 0 ms"));
    // ArmCpu leaves the old duration and INTID in memory on an unarmed wait.
    ++armcpu_sleep_stats.unarmed;
    armcpu_sleep_stats.last_reason = 0;
    CHECK(sheng_sleep_diag(diag,sizeof diag) && strstr(diag,"reason=0 source=0 intid=0 asleep_ticks=0 "));
    armcpu_sleep_stats.last_reason = SHENG_SLEEP_ARMCPU_POWERDOWN;
    armcpu_sleep_stats.last_intid = 1023;
    armcpu_sleep_stats.asleep_ticks = UINT64_MAX;
    armcpu_sleep_stats.entries = armcpu_sleep_stats.ticks = UINT32_MAX;
    for (auto &slot : armcpu_sleep_deep) slot = UINT32_MAX;
    CHECK(sheng_sleep_diag(diag,sizeof diag) && strstr(diag,"reason=4 source=0 intid=1023 asleep_ticks=18446744073709551615 "));
    printf("sheng sleep integration host: %u checks PASS\n", gChecks);
    return 0;
}
'''

with tempfile.TemporaryDirectory() as tmp:
    tmp_path = Path(tmp)
    mock_inc = tmp_path / 'mock_inc'
    if options.arm64e_syntax:
        # Keep the actual inline assembly, weak imports and platform guards.
        # No system SDK, linking, signing or target execution is involved.
        headers = dict(MOCK_HEADERS)
        headers['IOKit/IOLib.h'] = '#include <stddef.h>\n' + headers['IOKit/IOLib.h'].split('#include <cstdarg>')[0] + r'''
void IOLog(const char *, ...) __attribute__((format(printf,1,2)));
int snprintf(char *, size_t, const char *, ...) __attribute__((format(printf,3,4)));
void IOSleep(unsigned);
'''
        headers['IOKit/pwr_mgt/RootDomain.h'] = r'''
#pragma once
class IONotifier {};
class IOPMrootDomain {
public:
    void requestUserActive(void *, const char *);
    void claimSystemWakeEvent(void *, IOOptionBits, const char *);
};
'''
        headers['pexpert/pexpert.h'] = 'bool PE_parse_boot_argn(const char *, void *, int);\n'
        for rel, content in headers.items():
            dst = mock_inc / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content)
        for macos in (0, 1):
            subprocess.run([os.environ.get('CXX', 'clang++'), '-target', 'arm64e-apple-macos27.0',
                            '-mkernel', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                            '-std=gnu++2b', f'-DXNU_TARGET_OS_OSX={macos}', '-Wall', '-Wextra', '-Werror',
                            '-fsyntax-only', '-I', str(mock_inc), str(PACKAGE / 'ShengSleep.cpp')], check=True)
        print('PASS: arm64e syntax for both XNU_TARGET_OS_OSX branches (mock headers)')
    for rel, content in MOCK_HEADERS.items():
        dst = mock_inc / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content)
    sanitized = (sleep_src
                 .replace('__asm__ volatile("dsb sy" ::: "memory");', '__atomic_thread_fence(__ATOMIC_SEQ_CST);')
                 .replace('__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));', 'hz = fakeHz;'))
    (tmp_path / 'ShengSleep_host.cpp').write_text(sanitized)
    driver = tmp_path / 'sheng_sleep_integration_host.cpp'
    driver.write_text(INTEGRATION_DRIVER)
    strong_wake = tmp_path / 'sleep_strong_wake_gen.cpp'
    strong_wake.write_text(r'''
#include <cstdint>
extern "C" {
uint32_t gStrongFakeWakeGen = 0u;
uint32_t sheng_display_standby_wake_gen(void) { return gStrongFakeWakeGen; }
}
''')
    exe = tmp_path / 'sheng-sleep-integration-host'
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-DXNU_TARGET_OS_OSX=1', '-Wall', '-Wextra', '-Werror',
                    '-Wno-unused-function', '-Wno-unused-variable', '-O1', '-g',
                    '-fsanitize=address,undefined', '-I', str(tmp_path), '-I', str(mock_inc),
                    '-I', str(PACKAGE), *extra_flags, str(driver), str(strong_wake), '-o', str(exe)], check=True)
    res = subprocess.run([str(exe)], capture_output=True, text=True)
    sys.stderr.write(res.stderr)
    if res.returncode != 0:
        raise SystemExit('FAIL: sheng sleep integration host tests')
    before, after, summary = res.stdout.splitlines()
    print(summary)
    if TOOLS.is_dir():
        # Feed the production diagnostic formatter into the offline parser.
        paths = []
        for i, line in enumerate((before, after)):
            path = tmp_path / f'sample-{i}'
            path.write_text(f'capture=1 boot=00000000-0000-4000-8000-000000000001 '
                            f'build=sheng/26C5035r/8gb/16k/{"a" * 40} epoch_s={1000+130*i} mode=0\n'
                            f'sleep {line.split(" ",1)[1]}\n')
            paths.append(path)
        subprocess.run([sys.executable, '-B', str(TOOLS / 'compare.py'), *paths],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([sys.executable, '-B', str(TOOLS / 'test_compare.py')], check=True)
        print('PASS: timed diagnostic rows, capture and offline comparison')

print('PASS: sheng sleep host tests')
