// SPDX-License-Identifier: BSD-2-Clause-Patent
// Run the production PM callback, GLINK inbox, timers and publication path without hardware.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define XNU_TARGET_OS_OSX 1
#if !defined(__APPLE__) && !defined(weak_import)
#define weak_import weak
#endif
#define OSDeclareDefaultStructors(name) public:
#define OSDefineMetaClassAndStructors(name, base)
#define OSDynamicCast(type, value) static_cast<type *>(value)
#define OSTypeAlloc(type) new type
#define OSSafeReleaseNULL(obj) ((obj) = nullptr)
using UInt32 = uint32_t;
using natural_t = uint32_t;
using vm_size_t = size_t;
using IOReturn = int;
enum { kIOReturnSuccess, kIOMessageSystemWillSleep, kIOMessageSystemWillNotSleep,
       kIOMessageSystemHasPoweredOn, kIOPMSetACAdaptorConnected, kIOPMSetValue,
       kIOMapAnywhere, kIOMapInhibitCache };
static const char *kIOPMPSBatteryHealthKey = "", *kIOPMPSAdapterDetailsFamilyKey = "",
    *kIOPMPSAdapterDetailsKey = "", *kIOPMPSAdapterDetailsWattsKey = "",
    *kIOPMPSAdapterDetailsVoltage = "", *kIOPMPSAdapterDetailsAmperageKey = "";
static uint64_t nowMs;
uint64_t mach_absolute_time() { return nowMs * 1000000; }
void absolutetime_to_nanoseconds(uint64_t t, uint64_t *out) { *out = t; }
void IOLog(const char *, ...) {}
void IODelay(unsigned) {}
void read_random(void *, unsigned) {}
bool PE_parse_boot_argn(const char *, void *, size_t) { return false; }
struct SHA256_CTX {};
void SHA256_Init(SHA256_CTX *) {}
void SHA256_Update(SHA256_CTX *, const void *, size_t) {}
void SHA256_Final(void *, SHA256_CTX *) {}
struct IOSimpleLock {};
IOSimpleLock *IOSimpleLockAlloc() { static IOSimpleLock lock; return &lock; }
void IOSimpleLockLock(IOSimpleLock *) {}
void IOSimpleLockUnlock(IOSimpleLock *) {}

struct OSObject {
    void release() const {}
    static OSObject *withCString(const char *) { return nullptr; }
    static OSObject *withNumber(uint64_t, int) { return nullptr; }
    static OSObject *withCapacity(int) { return nullptr; }
    OSObject *copyProperty(const char *) { return nullptr; }
    OSObject *getObject(const char *) { return nullptr; }
    OSObject *getNextObject() { return nullptr; }
    void setObject(const char *, OSObject *) {}
    unsigned unsigned32BitValue() { return 0; }
    bool isTrue() { return false; }
    bool isEqualTo(const char *) { return false; }
};
using OSBoolean = OSObject; using OSString = OSObject; using OSSymbol = OSObject;
using OSNumber = OSObject; using OSDictionary = OSObject; using OSIterator = OSObject;
using IORegistryEntry = OSObject; using IONotifier = OSObject;
OSObject *kOSBooleanTrue, *kOSBooleanFalse;
struct IOPMrootDomain {
    void receivePowerNotification(unsigned) {}
    void requestUserActive(void *, const char *) {}
};
struct IOService : OSObject {
    static IOPMrootDomain *getPMRootDomain() { return nullptr; }
    static OSObject *serviceMatching(const char *) { return nullptr; }
    static OSIterator *getMatchingServices(OSDictionary *) { return nullptr; }
    static IOService *getPlatform() { return nullptr; }
};
struct IOPMPowerSource : IOService {
    bool init() { return true; }
    bool attach(IOService *) { return true; }
    void detach(IOService *) {}
    void setPSProperty(const OSSymbol *, OSObject *) {}
    void setSerial(OSSymbol *) {}
    void setBatteryInstalled(bool) {}
    void setExternalConnected(bool) {}
    void setExternalChargeCapable(bool) {}
    void setIsCharging(bool) {}
    void setAtWarnLevel(bool) {}
    void setAtCriticalLevel(bool) {}
    void setCurrentCapacity(unsigned) {}
    void setMaxCapacity(unsigned) {}
    void setVoltage(unsigned) {}
    void setAmperage(int) {}
    void setCycleCount(unsigned) {}
    void setTimeRemaining(int) {}
    void setAdapterInfo(int) {}
    void registerService() {}
    void updateStatus() {}
};
IONotifier *registerSleepWakeInterest(IOReturn (*)(void *, void *, natural_t, IOService *, void *, vm_size_t),
                                     void *, void *) { return nullptr; }
struct IOMemoryMap : OSObject { uintptr_t getVirtualAddress() { return 0; } };
struct IODeviceMemory : OSObject {
    static IODeviceMemory *withRange(uint64_t, uint64_t) { return nullptr; }
    IOMemoryMap *map(unsigned) { return nullptr; }
};
struct IOWorkLoop {
    static IOWorkLoop *workLoop() { static IOWorkLoop loop; return &loop; }
    int addEventSource(void *) { return kIOReturnSuccess; }
};
struct IOInterruptEventSource {
    static IOInterruptEventSource *interruptEventSource(OSObject *, void (*)(OSObject *, IOInterruptEventSource *, int)) {
        static IOInterruptEventSource event;
        return &event;
    }
    void interruptOccurred(void *, void *, int) {}
};
struct IOTimerEventSource {
    unsigned ms = 0;
    void setTimeoutMS(unsigned t) { ms = t; }
    void cancelTimeout() { ms = 0; }
    static IOTimerEventSource *timerEventSource(OSObject *, void (*)(OSObject *, IOTimerEventSource *)) {
        static IOTimerEventSource timers[12];
        static size_t count;
        assert(count < 12);
        return &timers[count++];
    }
};

#include "../ShengBattery.cpp"
// Keep the host executable self-contained when linking Mach-O weak imports.
extern "C" {
volatile int32_t native_battery_stats[16];
volatile uint32_t sheng_charge_limit_pct;
volatile uint32_t native_legacy_panel_off, sheng_gpu_busy_pm, sheng_pm_settings_mask;
bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *) { return false; }
void sheng_power_policy_set_ac(int) {}
void sheng_touch_charger_changed(int) {}
void qcom_dwc3_vbus(int) {}
uint32_t qcom_ucsi_start(uint8_t *) { return 0; }
uint32_t qcom_ucsi_receive(const uint8_t *, uint32_t, uint8_t *) { return 0; }
uint32_t qcom_ucsi_tick(uint8_t *) { return 0; }
bool qcom_ucsi_polling() { return false; }
uint32_t qcom_ucsi_request_data_host(uint8_t *) { return 0; }
int qcom_ucsi_data_host() { return 0; }
bool qcom_ucsi_connection(uint32_t *, uint32_t *) { return false; }
uint32_t sheng_dp_altmode_start(uint8_t *) { return 0; }
uint32_t sheng_dp_altmode_receive(const uint8_t *, uint32_t, uint8_t *) { return 0; }
bool sheng_dp_altmode_is_acked() { return false; }
void sheng_dp_altmode_note_sent(uint32_t) {}
void sheng_dp_altmode_reset_link() {}
bool sheng_dp_is_active() { return false; }
struct ShengAdspChannel { int unused; };
ShengAdspChannel *sheng_adsp_channel(const char *, uint32_t, uint32_t, int, const ShengAdspClient *, void *) {
    static ShengAdspChannel channel;
    return &channel;
}
static int sendResult;
static uint32_t lastRequest[6];
static uint32_t pmicSession;
static bool pmicBlocked;
uint32_t sheng_adsp_pmic_session() { return pmicSession; }
int sheng_adsp_pmic_resume(ShengAdspChannel *, uint32_t session) {
    if (!session || session != pmicSession) return -1;
    pmicBlocked = false;
    return 0;
}
int sheng_adsp_send(ShengAdspChannel *, const void *data, uint32_t size) {
    assert(!pmicBlocked);
    if (!sendResult && size == sizeof lastRequest) memcpy(lastRequest, data, size);
    return sendResult;
}
}

struct Fixture : ShengBattery {
    void drain() { inboxAction(this, inbox, 1); }
    void power(unsigned msg) { sleepWake(this, nullptr, msg, nullptr, nullptr, 0); }
    void link(bool up) {
        if (up) ++pmicSession;
        else pmicBlocked = true;
        dspState(this, up);
    }
    void sample(int field, int value) {
        bm.valid |= UINT64_C(1) << field;
        bm.value[field] = value;
    }
    void temperature(int value, int result = 0) {
        bm.cursor = BmTemperature;
        bm.in_flight = 0;
        pump();
        assert(temperatureRequested == (freshCycle && !sendResult));
        const uint32_t reply[] = {SHENG_BATTMGR_OWNER, 1, SHENG_BATTMGR_OP_BATTERY_GET,
                                  13, (uint32_t)value, (uint32_t)result};
        dspReceive(this, (const uint8_t *)reply, sizeof reply);
    }
    // Feed the requests the production pump actually issued, including smart-charge writes.
    enum UsbReply { Normal, BeforeSleep, Timeout, Failed };
    void cycle(int online, UsbReply mode = Normal) {
        if (!sheng_battmgr_busy(&bm)) refreshAction(this, refresh);
        const uint32_t before = bm.cycles_done;
        unsigned reads = 0, usbReads = 0;
        while (bm.cycles_done == before) {
            assert(++reads <= BmFields + 8 && sheng_battmgr_busy(&bm));
            uint32_t reply[] = {SHENG_BATTMGR_OWNER, 1, lastRequest[2], lastRequest[4], 0, 0};
            if (bm.in_flight) {
                switch (bm.cursor) {
                case BmStatus: case BmPresent: reply[4] = 1; break;
                case BmCapacity: reply[4] = 8000; break;
                case BmTemperature: reply[4] = 4700; break;
                case BmSmartChg: reply[4] = 2; break;
                case BmUsbOnline:
                    ++usbReads;
                    if (mode == BeforeSleep) {
                        power(kIOMessageSystemWillSleep);
                        power(kIOMessageSystemHasPoweredOn);
                        drain();
                        assert(!freshCycle && bm.in_flight && bm.cursor == BmUsbOnline);
                    } else if (mode == Timeout) {
                        requestAction(this, request);
                        continue;
                    }
                    reply[4] = (uint32_t)online;
                    reply[5] = mode == Failed;
                    break;
                }
            }
            dspReceive(this, (const uint8_t *)reply, sizeof reply);
            drain();
        }
        assert(usbReads == 1);
    }
};

int main() {
    Fixture d;
    assert(d.startBattery());
    d.link(true);
    d.drain();
    assert(sheng_battery_temp_age_ms(0) == -1 && sheng_battery_charge_inhibited() == -1);
    nowMs = UINT32_MAX - 2u;
    d.temperature(0);
    nowMs += 12;
    d.drain();
    assert(sheng_battery_temp_age_ms(0) == -1);
    d.publish();
    assert(sheng_battery_temp_age_ms(0) == 12 && sheng_battery_temp_age_ms(1) == -1);
    nowMs += 30000;
    d.bm.responses++;
    d.counters();
    assert(sheng_battery_temp_age_ms(0) == 30012);
    d.temperature(0, 1);
    d.drain();
    d.publish();
    assert(sheng_battery_temp_age_ms(0) == -1);
    d.temperature(-4001);
    d.drain();
    d.publish();
    assert(sheng_battery_temp_age_ms(-4001) == -1);
    d.temperature(-100);
    d.drain();
    d.publish();
    assert(sheng_battery_temp_age_ms(-100) == 0);
    nowMs--;
    assert(sheng_battery_temp_age_ms(-100) == -1);
    nowMs += (uint64_t)INT32_MAX + 2u;
    assert(sheng_battery_temp_age_ms(-100) == -1);
    d.temperature(3100);
    d.drain();
    d.publish();
    d.bm.cursor = BmTemperature;
    d.requestAction(&d, d.request);
    assert(sheng_battery_temp_age_ms(3100) == -1);

    sendResult = -1;
    d.temperature(3100);  // Stale reply for a request that was never queued.
    d.drain();
    sendResult = 0;
    d.publish();
    assert(sheng_battery_temp_age_ms(3100) == -1);
    d.temperature(3100);
    d.power(kIOMessageSystemWillSleep);
    d.power(kIOMessageSystemHasPoweredOn);
    d.drain();
    d.publish();
    assert(!d.freshCycle && sheng_battery_temp_age_ms(3100) == -1);
    assert(!(d.bm.valid & (UINT64_C(1) << BmTemperature)));
    d.link(true);
    d.link(false);
    d.drain();
    assert(!d.wasUp && !d.chargeThermalArmed);
    d.link(true);
    ++pmicSession;  // Another OPEN overtook this event before the work loop consumed it.
    d.drain();
    assert(pmicBlocked && !d.wasUp && !d.chargeThermalArmed);
    d.link(false);
    d.link(true);
    d.drain();
    assert(!pmicBlocked && d.freshCycle && !d.chargeThermalArmed);
    d.temperature(3000);
    d.drain();
    d.publish();
    assert(sheng_battery_temp_age_ms(3000) == 0);
    d.temperature(3100);
    d.link(false);
    d.link(true);
    d.drain();
    assert(d.freshCycle && !d.ringCount && sheng_battery_temp_age_ms(3000) == -1);
    assert(sheng_battery_temp_age_ms(3100) == -1);
    d.temperature(4700);
    d.drain();
    d.sample(BmStatus, 1);
    d.sample(BmUsbOnline, 1);
    d.sample(BmPresent, 1);
    d.sample(BmCurrent, 0);
    d.sample(BmCapacity, 8000);
    d.sample(BmSmartChg, 2);
    d.thermalBypassState.active = 1;
    d.bm.charge_suspended_by_us = 1;
    d.bm.charge_limit_pct = 60;
    d.publish();
    assert(sheng_battery_temp_age_ms(4700) == 0);
    assert(sheng_battery_charge_inhibited() == 1 && d.chargeThermalTimer->ms == SHENG_CT_POLL_MS);
    d.sample(BmCurrent, -151000);
    d.publish();
    assert(sheng_battery_charge_inhibited() == 0);
    d.bm.valid &= ~(UINT64_C(1) << BmCurrent);
    d.publish();
    assert(sheng_battery_charge_inhibited() == -1);
    assert(d.chargeThermal.applied_fcc_ua == 300000u && d.chargeThermal.applied_level == 15);
    d.sample(BmCurrent, 0);
    d.publish();
    assert(sheng_battery_charge_inhibited() == 1);
    // A partial capacity update must not lift bypass against an earlier hot pack reading.
    d.sample(BmCapacity, 5700);
    d.syncChargeLimit();
    assert(d.thermalBypassState.active && d.bm.charge_limit_pct == 60);
    d.sample(BmCapacity, 8000);

    // A cool response can sit in the inbox. A delayed sample must not clear
    // the JEITA limit or thermal bypass even after the glitch filter settles.
    d.bm.thermal_acked = 15;
    d.bm.fcc_acked = 300000u;
    d.temperature(3100);
    nowMs += 25001;
    d.drain();
    d.publish();
    assert(sheng_battery_temp_age_ms(3100) == 25001);
    assert(!d.canRelaxChargeLimits(d.temperatureMs - 1));
    assert(d.canRelaxChargeLimits(d.temperatureMs + 25000));
    for (int i = 0; i < 4; ++i) {
        d.chargeThermalAction(&d, d.chargeThermalTimer);
        assert(d.chargeThermal.jeita_tier == 3 && d.bm.fcc_wanted == 300000u);
        assert(d.thermalBypassState.active && d.bm.charge_limit_pct == 60);
        nowMs += 2000;
    }
    d.temperature(3100);
    d.drain();
    // The previous online bit still exists while the new USB read is pending.
    d.chargeThermalAction(&d, d.chargeThermalTimer);
    assert(d.chargeThermal.jeita_tier == 3 && d.bm.fcc_wanted == 300000u && d.thermalBypassState.active);
    d.publish();
    d.chargeThermalAction(&d, d.chargeThermalTimer);
    assert(!d.chargeThermal.jeita_tier && d.bm.fcc_wanted == SHENG_CT_FCC_DEFAULT_UA);
    assert(!d.thermalBypassState.active && !d.bm.charge_limit_pct);
    // An uncertain status must still permit tightening on a new hot reading.
    d.bm.thermal_acked = 0;
    d.bm.fcc_acked = SHENG_CT_FCC_DEFAULT_UA;
    d.bm.suspend_wanted = -1;
    d.bm.valid &= ~(UINT64_C(1) << BmStatus);
    d.temperature(4700);
    d.drain();
    d.chargeThermalAction(&d, d.chargeThermalTimer);
    assert(d.chargeThermal.jeita_tier == 3 && d.bm.fcc_wanted == 300000u);
    d.thermalBypassState.active = 1;
    d.sample(BmStatus, 1);
    d.publish();

    d.power(kIOMessageSystemWillSleep);
    d.drain();
    assert(d.systemSleeping && !d.chargeThermalArmed && !d.chargeThermalTimer->ms);
    assert(sheng_battery_temp_age_ms(4700) == -1 && sheng_battery_charge_inhibited() == -1);
    d.power(kIOMessageSystemWillNotSleep);
    d.drain();
    assert(!d.systemSleeping && d.chargeThermalArmed && d.chargeThermalTimer->ms == SHENG_CT_POLL_MS);
    d.publish();  // Remaining fields from before sleep cannot make inhibition current.
    assert(sheng_battery_charge_inhibited() == -1 && !d.freshCycle);
    d.power(kIOMessageSystemWillNotSleep);
    d.power(kIOMessageSystemWillSleep);
    d.drain();
    assert(d.systemSleeping && !d.chargeThermalArmed);
    d.power(kIOMessageSystemHasPoweredOn);
    d.drain();
    assert(!d.systemSleeping && d.chargeThermalArmed);

    d.chargeThermal.usb_hot = 1;
    d.link(false);
    d.link(true);
    d.drain();
    assert(d.wasUp && d.chargeThermalArmed && d.chargeThermal.usb_hot);
    assert(d.bm.fcc_wanted == 300000u && d.bm.thermal_wanted == 15);
    assert(!d.bm.fcc_acked && d.bm.thermal_acked == -1);
    assert(d.thermalBypassState.active && d.bm.charge_limit_pct == 60);
    d.sample(BmTemperature, 3100);
    d.chargeThermalAction(&d, d.chargeThermalTimer);
    assert(d.chargeThermal.usb_hot && d.bm.fcc_wanted == 300000u && d.bm.thermal_wanted == 15);

    // Each replay must complete before the new read cycle begins.
    const uint32_t replay[] = {SHENG_BATTMGR_PROP_THERMAL_LEVEL, SHENG_BATTMGR_PROP_CHARGE_CURRENT};
    for (uint32_t prop : replay) {
        const uint32_t reply[] = {SHENG_BATTMGR_OWNER, 1, SHENG_BATTMGR_OP_BATTERY_SET, prop, 0, 0};
        d.dspReceive(&d, (const uint8_t *)reply, sizeof reply);
        d.drain();
    }
    assert(d.freshCycle && d.bm.fcc_acked == 300000u && d.bm.thermal_acked == 15);
    // An old cycle can fill charge_known with USB=0 after wake. The first
    // post-wake timeout must not publish that cached zero as a confirmed unplug.
    d.cycle(0, Fixture::BeforeSleep);
    assert(d.lastExternal == 1 && d.acDebounce.effective == 1 && !d.acDebounce.drop_pending);
    assert(!d.usbDisconnected && !(native_battery_raw[7] & (1 << BmUsbOnline)) && native_charger_stats[0] == -1);
    d.cycle(0, Fixture::Timeout);
    assert(d.bm.last_timeout == BmUsbOnline && !(d.bm.valid & (UINT64_C(1) << BmUsbOnline)));
    assert((d.bm.charge_known & (UINT64_C(1) << BmUsbOnline)) && !d.bm.value[BmUsbOnline]);
    assert(d.lastExternal == 1 && d.chargeThermalArmed && d.chargeThermal.jeita_tier == 3);
    assert(d.chargeThermal.usb_hot && d.bm.fcc_wanted == 300000u && d.bm.thermal_wanted == 15);
    assert(sheng_battery_ac_connected == 1 && sheng_battery_charge_inhibited() == -1);
    assert((native_battery_stats[5] & 2) && native_charger_stats[0] == -1);
    d.cycle(0, Fixture::Failed);
    assert(d.lastExternal == 1 && !d.acDebounce.drop_pending);
    d.cycle(0);
    assert(d.acDebounce.drop_pending && d.lastExternal == 1 && d.acDebounceArmed);
    const int badOnline[] = {-1, 2, 0};
    for (int value : badOnline) {
        nowMs += 500;
        d.acDebounceAction(&d, d.acDebounceTimer);
        d.cycle(value, value ? Fixture::Normal : Fixture::Timeout);
        assert(d.acDebounce.drop_pending && d.acDebounceArmed && !d.acDebounce.confirms);
        assert(d.lastExternal == 1 && d.chargeThermal.usb_hot && d.chargeThermalArmed);
        assert(d.acDebounceTimer->ms == SHENG_AC_DEBOUNCE_STEP_MS && native_charger_stats[0] == -1);
        assert((native_battery_stats[5] & 2) && !(native_battery_raw[7] & (1 << BmUsbOnline)));
    }
    d.cycle(0);
    assert(d.acDebounce.confirms == 1 && d.chargeThermalArmed);
    nowMs += 500;
    d.cycle(0);
    assert(d.lastExternal == 0 && !d.chargeThermalArmed && !d.chargeThermal.usb_hot);
    assert(!d.acDebounceArmed && !sheng_battery_ac_connected && !native_charger_stats[0]);
    assert(d.bm.fcc_wanted == SHENG_CT_FCC_DEFAULT_UA && d.bm.thermal_wanted == 0);
    d.power(kIOMessageSystemWillSleep);
    d.power(kIOMessageSystemWillNotSleep);
    d.drain();
    assert(!d.systemSleeping && !d.chargeThermalArmed);

    // Missing temperature cannot infer cooling, but a confirmed low battery
    // or a manual limit must retain the original precedence.
    d.link(false);
    d.link(true);
    d.drain();
    d.sample(BmStatus, 1);
    d.sample(BmUsbOnline, 1);
    d.sample(BmPresent, 1);
    d.sample(BmCapacity, 5800);
    d.publish();
    d.thermalBypassState.active = 1;
    d.publish();
    assert(d.bm.charge_limit_pct == 60);
    d.sample(BmCapacity, 5700);
    d.syncChargeLimit();
    assert(d.bm.charge_limit_pct == 60);
    d.publish();
    assert(!d.bm.charge_limit_pct && !d.thermalBypassState.active);
    d.thermalBypassState.active = 1;
    sheng_charge_limit_pct = 80;
    d.syncChargeLimit();
    assert(d.bm.charge_limit_pct == 80 && !d.thermalBypassState.active);
    puts("PASS ShengBattery work loop: samples, inhibition, sleep cancellation, GLINK loss and AC confirmation");
    return 0;
}
