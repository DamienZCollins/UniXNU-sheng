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
static unsigned testPenMode;
bool PE_parse_boot_argn(const char *key, void *value, size_t size) {
    if (testPenMode && !strcmp(key, "touch-pen") && size == sizeof testPenMode) {
        memcpy(value, &testPenMode, size);
        return true;
    }
    return false;
}
struct SHA256_CTX {};
void SHA256_Init(SHA256_CTX *) {}
void SHA256_Update(SHA256_CTX *, const void *, size_t) {}
void SHA256_Final(void *, SHA256_CTX *) {}
struct IOSimpleLock {};
IOSimpleLock *IOSimpleLockAlloc() { static IOSimpleLock lock; return &lock; }
void IOSimpleLockLock(IOSimpleLock *) {}
void IOSimpleLockUnlock(IOSimpleLock *) {}

struct OSObject {
    uint32_t number = 0, penValid = UINT32_MAX, penSoc = UINT32_MAX;
    void release() const {}
    static OSObject *withCString(const char *) { return nullptr; }
    static OSObject *withNumber(uint64_t value, int) {
        if (!testPenMode) return nullptr;
        static OSObject n;
        n.number = (uint32_t)value;
        return &n;
    }
    static OSObject *withCapacity(int size) {
        if (!testPenMode || size != 9) return nullptr;
        static OSObject pen;
        pen = {};
        return &pen;
    }
    OSObject *copyProperty(const char *) { return nullptr; }
    OSObject *getObject(const char *) { return nullptr; }
    OSObject *getNextObject() { return nullptr; }
    void setObject(const char *key, OSObject *value) {
        assert(!strstr(key, "Mac"));
        if (!strcmp(key, "Valid")) penValid = value->number;
        if (!strcmp(key, "SoC")) penSoc = value->number;
    }
    unsigned unsigned32BitValue() { return 0; }
    bool isTrue() { return false; }
    bool isEqualTo(const char *) { return false; }
};
using OSBoolean = OSObject; using OSString = OSObject; using OSSymbol = OSObject;
using OSNumber = OSObject; using OSDictionary = OSObject; using OSIterator = OSObject;
using IORegistryEntry = OSObject; using IONotifier = OSObject;
OSObject *kOSBooleanTrue, *kOSBooleanFalse;
struct IOPMrootDomain {
    unsigned acUpdates = 0, wakes = 0;
    void receivePowerNotification(unsigned) { ++acUpdates; }
    void requestUserActive(void *, const char *) { ++wakes; }
};
static IOPMrootDomain *powerDomain;
static int connector = -1;
struct IOService : OSObject {
    static IOPMrootDomain *getPMRootDomain() { return powerDomain; }
    static OSObject *serviceMatching(const char *) { return nullptr; }
    static OSIterator *getMatchingServices(OSDictionary *) { return nullptr; }
    static IOService *getPlatform() { return nullptr; }
};
struct IOPMPowerSource : IOService {
    unsigned lastCapacity = UINT32_MAX;
    bool critical = false, charging = false;
    bool setProperty(const char *name, OSDictionary *state) {
        assert(!strcmp(name, "ShengPenState") && !(state->penValid & 3u));
        penValid = state->penValid;
        penSoc = state->penSoc;
        return true;
    }
    bool init() { return true; }
    bool attach(IOService *) { return true; }
    void detach(IOService *) {}
    void setPSProperty(const OSSymbol *, OSObject *) {}
    void setSerial(OSSymbol *) {}
    void setBatteryInstalled(bool) {}
    void setExternalConnected(bool) {}
    void setExternalChargeCapable(bool) {}
    void setIsCharging(bool value) { charging = value; }
    void setAtWarnLevel(bool) {}
    void setAtCriticalLevel(bool value) { critical = value; }
    void setCurrentCapacity(unsigned value) { lastCapacity = value; }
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
        static IOTimerEventSource timers[36];
        static size_t count;
        assert(count < sizeof timers / sizeof timers[0]);
        return &timers[count++];
    }
};

#include "../ShengBattery.cpp"
// Keep the host executable self-contained when linking Mach-O weak imports.
extern "C" {
volatile int32_t native_battery_stats[16];
volatile uint32_t sheng_charge_limit_pct;
volatile uint32_t native_legacy_panel_off, sheng_gpu_busy_pm, sheng_pm_settings_mask;
static ShengThermalBoostSnapshot testThermal;
bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *s) {
    *s = testThermal;
    return testThermal.sample_count != 0;
}
void sheng_power_policy_set_ac(int) {}
void sheng_touch_charger_changed(int) {}
void qcom_dwc3_vbus(int) {}
uint32_t qcom_ucsi_start(uint8_t *) { return 0; }
uint32_t qcom_ucsi_receive(const uint8_t *, uint32_t, uint8_t *) { return 0; }
uint32_t qcom_ucsi_tick(uint8_t *) { return 0; }
bool qcom_ucsi_polling() { return false; }
uint32_t qcom_ucsi_request_data_host(uint8_t *) { return 0; }
int qcom_ucsi_data_host() { return 0; }
bool qcom_ucsi_connection(uint32_t *generation, uint32_t *status) {
    if (connector < 0) return false;
    *generation = 1u + (uint32_t)connector;
    *status = (uint32_t)connector << 19;
    return true;
}
uint32_t sheng_dp_altmode_start(uint8_t *) { return 0; }
uint32_t sheng_dp_altmode_receive(const uint8_t *, uint32_t, uint8_t *) { return 0; }
bool sheng_dp_altmode_is_acked() { return false; }
void sheng_dp_altmode_note_sent(uint32_t) {}
void sheng_dp_altmode_reset_link() {}
bool sheng_dp_is_active() { return false; }
struct ShengAdspChannel { int unused; };
ShengAdspChannel *sheng_adsp_channel(const char *, uint32_t, uint32_t, int, const ShengAdspClient *, void *owner) {
    // The ADSP worker can signal OPEN as soon as the client is published.
    if (testPenMode == 4) assert(static_cast<ShengBattery *>(owner)->penTimer);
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
    void cycle(int online, UsbReply mode = Normal, int packCenti = 4700) {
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
                case BmTemperature: reply[4] = (uint32_t)packCenti; break;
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
    {
        Fixture t;
        nowMs = UINT32_MAX - 1000u;
        assert(t.startBattery());
        t.link(true); t.drain();
        t.cycle(1, Fixture::Normal, 4400);
        assert(t.bm.thermal_in_flight == 14 && t.bm.fcc_wanted == 1000000u);
        t.refreshAction(&t, t.refresh);
        t.cycle(1, Fixture::Normal, 3400);
        assert(t.bm.thermal_acked == 14 && t.bm.fcc_acked == 1000000u);
        t.stepChargeThermal(true);
        assert(t.bm.thermal_wanted < 14 && t.bm.fcc_wanted > 1000000u);
        t.power(kIOMessageSystemWillSleep); t.drain();
        assert(t.bm.thermal_wanted == 14 && t.bm.fcc_wanted == 1000000u);
        assert(t.bm.thermal_in_flight < 0 && !t.bm.fcc_in_flight);
        assert(native_charge_thermal_stats[1] == -999999);
        t.power(kIOMessageSystemHasPoweredOn); t.drain();
        t.cycle(1, Fixture::Normal, 3400);
        t.stepChargeThermal(true);
        assert(t.bm.thermal_wanted < 14 && t.bm.fcc_wanted > 1000000u);
        nowMs += kMaxChargeSampleAgeMs + 1u;
        t.pump();
        assert(t.bm.thermal_wanted == 14 && t.bm.fcc_wanted == 1000000u);
        assert(t.bm.thermal_in_flight < 0 && !t.bm.fcc_in_flight);

        // A delayed GLINK reply may beat the work loop's timeout callback.
        t.bm.cursor = BmTemperature;
        t.pump();
        assert(t.temperatureRequested);
        nowMs += kRequestMs + 1;
        const uint32_t delayed[] = {SHENG_BATTMGR_OWNER, 1, SHENG_BATTMGR_OP_BATTERY_GET, 13, 3100, 0};
        t.dspReceive(&t, (const uint8_t *)delayed, sizeof delayed);
        t.drain(); t.publish();
        assert(!t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(3100) == -1);

        // A timed-out pack GET and its successor can have the same
        // property, opcode and millisecond timestamp. Discount the first.
        t.temperature(3100);
        t.requestAction(&t, t.request);
        t.temperature(3100); t.drain();
        t.publish();
        assert(!t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(3100) == -1);
        t.stepChargeThermal(true);
        assert(t.bm.fcc_wanted == 1000000u && t.bm.thermal_wanted == 14);
        t.temperature(3990); t.drain(); t.publish();
        assert(t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(3990) == 0);
        t.sample(BmPresent, 0); t.publish();
        assert(!t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(3990) == -1);
        t.sample(BmPresent, 1); t.publish();
        t.sample(BmTemperature, 9001);
        assert(!t.canRelaxChargeLimits(nowMs));
        t.sample(BmTemperature, 3990);

        // A stale TSENS sample cannot certify that all domains have cooled.
        // Check the exact three-period boundary, partial data and a future clock.
        testThermal.sample_count = 1;
        testThermal.period_ms = 500;
        for (auto &v : testThermal.cpu_mc) v = 65000;
        testThermal.gpu_mc = 65000;
        const auto expectHold = [&]() {
            t.thermalBypassState.active = 1;
            t.syncChargeLimit();
            assert(t.thermalBypassState.active && t.bm.charge_limit_pct == 60);
        };
        testThermal.sample_ns = mach_absolute_time() - 1500000001ull;
        expectHold();
        testThermal.sample_ns = mach_absolute_time() + 1;
        expectHold();
        testThermal.sample_ns = mach_absolute_time() - 1500000000ull;
        testThermal.cpu_mc[1] = THERMAL_NONE;
        expectHold();
        testThermal.cpu_mc[1] = 65000;
        testThermal.gpu_mc = THERMAL_NONE;
        expectHold();
        testThermal.gpu_mc = 65000;
        for (unsigned bit = 0; bit < 5; ++bit) {
            testThermal.over_any = 1u << bit;
            expectHold();
        }
        testThermal.over_any = 0;
        t.syncChargeLimit();
        assert(!t.thermalBypassState.active && !t.bm.charge_limit_pct);
        t.thermalResumeNs = mach_absolute_time();
        expectHold();
        ++nowMs;
        testThermal.sample_ns = mach_absolute_time();
        t.syncChargeLimit();
        assert(!t.thermalBypassState.active && !t.bm.charge_limit_pct);
        // A connector change with an idle request cursor invalidates the
        // pack reading before the next refresh has a chance to start.
        t.cableKnown = true; t.cableGeneration = 1;
        t.bm.in_flight = 0; t.bm.cursor = 0xffu;
        connector = 1;
        assert(t.observeCable() && !t.canRelaxChargeLimits(nowMs));
        assert(sheng_battery_temp_age_ms(3990) == -1);
        connector = -1;
        testThermal = {};
        t.link(false); t.drain();
        t.link(true); t.drain();
        t.cycle(1, Fixture::Normal, 3990);
        // A latched hot connector cannot be followed by an SDP input increase.
        t.chargeThermal.usb_hot = 1;
        t.bm.limit_due = t.bm.sdp_limit_ua;
        t.pump();
        assert(!t.bm.limit_due && !t.bm.limit_in_flight);
        for (unsigned i = 0; i < SHENG_BATTMGR_THERMAL_MAX_TRIES; ++i) {
            t.bm.in_flight = 0;
            t.bm.cursor = BmTemperature;
            t.pump();
            assert(t.temperatureRequested);
            t.requestAction(&t, t.request);
        }
        for (unsigned i = 0; i < SHENG_BATTMGR_THERMAL_MAX_TRIES; ++i) {
            const int value = i + 1 == SHENG_BATTMGR_THERMAL_MAX_TRIES ? 4700 : 3100;
            t.temperature(value); t.drain(); t.publish();
            assert(!t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(value) == -1);
        }
        // Uncertain heat can still tighten the request without becoming a
        // published sample. A full subsequent poll restores trust.
        assert(t.chargeThermal.jeita_tier == 3 && t.bm.fcc_wanted == 300000u);
        t.cycle(1);
        t.cycle(1);
        assert(t.canRelaxChargeLimits(nowMs) && sheng_battery_temp_age_ms(4700) == 0);
        t.link(false); t.drain();
        puts("PASS queued charge guards, ambiguous GET, pack presence, TSENS age, completeness and clock reversal");
    }
    Fixture d;
    assert(d.startBattery());
    assert(!d.penTimer);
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
    // The stale and incomplete cool replies above cannot prime the 10 C glitch filter.
    for (unsigned tick = 0; tick < SHENG_CT_GLITCH_MAX_SKIPS; ++tick) {
        nowMs += SHENG_CT_POLL_MS;
        d.chargeThermalAction(&d, d.chargeThermalTimer);
        assert(d.chargeThermal.virtual_mc == 47000 && d.bm.fcc_wanted == 300000u);
        assert(d.thermalBypassState.active && d.bm.charge_limit_pct == 60);
    }
    nowMs += SHENG_CT_POLL_MS;
    d.chargeThermalAction(&d, d.chargeThermalTimer);
    assert(!d.chargeThermal.jeita_tier && d.bm.fcc_wanted == SHENG_CT_FCC_DEFAULT_UA);
    assert(!d.thermalBypassState.active && !d.bm.charge_limit_pct);
    // A release is final only after each corresponding firmware reply.
    d.bm.in_flight = 0;
    d.bm.suspend_wanted = -1;
    d.pump();
    const uint32_t release[] = {SHENG_BATTMGR_PROP_THERMAL_LEVEL, SHENG_BATTMGR_PROP_CHARGE_CURRENT};
    for (uint32_t prop : release) {
        assert(lastRequest[2] == SHENG_BATTMGR_OP_BATTERY_SET && lastRequest[4] == prop);
        const uint32_t reply[] = {SHENG_BATTMGR_OWNER, 1, SHENG_BATTMGR_OP_BATTERY_SET, prop, 0, 0};
        d.dspReceive(&d, (const uint8_t *)reply, sizeof reply);
        d.drain();
    }
    assert(!d.guardedLevel && d.guardedFccUa == SHENG_CT_FCC_DEFAULT_UA);
    // An uncertain status must still permit tightening on a new hot reading.
    d.bm.valid &= ~(UINT64_C(1) << BmStatus);
    d.temperature(4700);
    d.drain();
    assert(d.chargeThermal.jeita_tier == 3 && d.bm.fcc_wanted == 300000u);
    assert(d.bm.thermal_in_flight == 15 && lastRequest[2] == SHENG_BATTMGR_OP_BATTERY_SET);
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
    // A late USB=0 after the timeout has no request ID. It cannot count
    // toward unplug debounce. The queued refresh must confirm it.
    d.cycle(0);
    assert(!d.acDebounce.confirms && d.acDebounce.drop_pending && d.chargeThermalArmed);
    assert(d.lastExternal == 1 && d.chargeThermal.usb_hot && native_charger_stats[0] == -1);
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
    {
        IOPMrootDomain root;
        powerDomain = &root;
        native_legacy_panel_off = 1;
        sheng_pm_settings_mask = SHENG_PM_BIT_WAKE_ON_AC;
        connector = 0;
        d.chargeThermalEnabled = false;
        auto publishUsb = [&](int online, int status = 2) {
            d.freshCycle = true;
            d.sample(BmUsbOnline, online);
            d.sample(BmStatus, status);
            d.publish();
        };
        publishUsb(0);
        const unsigned before = root.wakes, updates = root.acUpdates;
        publishUsb(1);
        assert(d.pendingUsbWake && d.lastExternal == 1 && sheng_battery_ac_connected == 1);
        assert(root.wakes == before && root.acUpdates == updates + 1);
        publishUsb(0);
        assert(!d.pendingUsbWake && root.wakes == before && root.acUpdates == updates + 2);
        publishUsb(1);
        connector = 1;
        assert(d.observeCable() && d.observeCable());
        assert(root.wakes == before + 1 && !d.pendingUsbWake);
        connector = 0;
        publishUsb(0);  // an actual unplug after the confirmed connection
        assert(root.wakes == before + 2);
        publishUsb(1);
        publishUsb(1);
        assert(d.pendingUsbWake && root.wakes == before + 2);
        ++d.bm.cycles_done;
        publishUsb(1);
        assert(!d.pendingUsbWake && root.wakes == before + 3);
        publishUsb(0);
        connector = -1;
        publishUsb(1);  // unknown connector state is not an empty connector
        assert(root.wakes == before + 5 && !d.pendingUsbWake);
        connector = 0;
        publishUsb(0); publishUsb(1);
        sheng_pm_settings_mask = 0;
        connector = 1;
        assert(d.observeCable() && !d.pendingUsbWake && root.wakes == before + 6);
        connector = 0;
        publishUsb(0); publishUsb(1);
        assert(d.pendingUsbWake);
        d.power(kIOMessageSystemWillNotSleep); d.drain();
        assert(!d.pendingUsbWake);
        powerDomain = nullptr;
        connector = -1;
        puts("PASS: USB wake suppression, real attach and unplug, late UCSI, second cycle, AC policy and wake cancellation");
    }
    {
        // No reading is distinct from an empty pack. The public capacity survives
        // a failed poll, but diagnostics must say that the value is unavailable.
        d.freshCycle = true;
        connector = 0;
        d.sample(BmPresent, 1);
        d.sample(BmCapacity, 6700);
        d.sample(BmUsbOnline, 0);
        d.publish();
        assert(d.lastCapacity == 67 && !d.critical);
        d.bm.valid &= ~((UINT64_C(1) << BmCapacity) | (UINT64_C(1) << BmGauge1Remaining));
        d.publish();
        assert(d.lastCapacity == 67 && !d.critical && native_battery_stats[1] == -1);
        d.sample(BmCapacity, 0);
        d.publish();
        assert(!d.lastCapacity && d.critical && native_battery_stats[1] == 0);
        connector = -1;
        d.sample(BmCapacity, 6700);
        d.sample(BmUsbOnline, 1);
        d.bm.valid &= ~(UINT64_C(1) << BmStatus);
        d.bm.charge_known &= ~(UINT64_C(1) << BmStatus);
        d.publish();
        assert(!d.critical && !d.charging && d.lastCapacity == 67);
        d.sample(BmStatus, 1);
        d.sample(BmUsbAdapter, 1);
        d.sample(BmCurrent, 1039000);
        d.publish();
        assert(!d.charging && d.lastExternal == 1 && native_battery_stats[3] == -1039);

        // The GLINK queue refused this USB query. A matching packet for an
        // earlier query cannot publish an unplug, even if UCSI reports empty.
        sheng_charge_limit_pct = 0;
        d.link(false); d.link(true); d.drain();
        d.bm.in_flight = 0;
        d.bm.cursor = BmUsbOnline;
        sendResult = -1;
        d.pump();
        sendResult = 0;
        assert(d.requestRefused && d.request->ms == kRequestMs);
        const uint32_t stale[] = {SHENG_BATTMGR_OWNER, 1, SHENG_BATTMGR_OP_USB_GET, 0, 0, 0};
        const uint32_t note[] = {SHENG_BATTMGR_OWNER, 2, SHENG_BATTMGR_OP_NOTIFICATION, 0x80};
        d.dspReceive(&d, (const uint8_t *)stale, sizeof stale);
        d.dspReceive(&d, (const uint8_t *)note, sizeof note);
        d.drain();
        assert(!d.hasUsbSample() && d.lastExternal == 1 && d.bm.notifications == 1);
        assert(d.bm.cursor == BmUsbOnline && d.bm.in_flight && d.request->ms == kRequestMs);
        d.requestAction(&d, d.request);
        assert(!d.requestRefused && d.bm.last_timeout == BmUsbOnline && d.bm.cursor == BmUsbType);

        d.bm.limit_due = d.bm.sdp_limit_ua;
        d.power(kIOMessageSystemWillSleep);
        assert(d.transitionPending() && !d.canRelaxChargeLimits(nowMs));
        d.power(kIOMessageSystemWillNotSleep);
        d.drain();
        assert(!d.bm.limit_due);
        d.bm.limit_due = d.bm.sdp_limit_ua;
        connector = 1;
        assert(d.observeCable() && !d.bm.limit_due);
        d.sample(BmUsbOnline, 1);
        d.freshCycle = true;
        assert(d.bm.cursor == BmUsbType && d.hasUsbSample());
        connector = 0;
        assert(d.observeCable() && !d.hasUsbSample() && !((d.bm.valid >> BmUsbOnline) & 1u));
        assert(d.bm.refresh_wanted == 2);
        connector = -1;
        puts("PASS missing capacity, USB net drain, refused request, sleep and cable invalidation");
    }
    {
        testPenMode = 4;
        sheng_charge_limit_pct = 0;
        gKeyboardAttached = -1;
        native_legacy_panel_off = 0;
        sendResult = 0;
        Fixture p;
        assert(p.startBattery() && p.penTimer);
        p.link(true);
        p.drain();
        assert(p.penTimer->ms == p.kPenPollMs && !p.penPower.active);
        assert(sheng_battmgr_busy(&p.bm));
        p.penAction(&p, p.penTimer);
        assert(p.penPower.active && !p.penPower.in_flight);
        // Finish the outstanding battery poll. No pen traffic may overtake it.
        p.cycle(0);
        assert(p.penPower.in_flight && p.request->ms == p.kPenRequestMs);
        uint32_t reply[] = {32778, 1, 0x50, 0, 0, 0};
        const auto respond = [&](unsigned property, unsigned value) {
            reply[3] = property; reply[4] = value;
            p.dspReceive(&p, (const uint8_t *)reply, sizeof reply);
            p.drain();
        };
        respond(0x54, 0);
        assert(p.penPower.cursor == 0 && p.penPower.in_flight && p.request->ms == p.kPenRequestMs);
        for (unsigned i = 0; i < PenPowerFields + 2; ++i) {
            const unsigned field = pen_power_field(&p.penPower);
            assert(lastRequest[2] == 0x50 && lastRequest[4] == 0x53u + field);
            respond(lastRequest[4], field == PenMacLow ? 0x44332211 : field == PenMacHigh ? 0x6655 : 42);
        }
        uint8_t address[6]; uint32_t profile = 1;
        assert(!p.penPower.active && p.penPower.valid == 0x1ffu);
        assert(p.penValid == 0x1fcu && p.penSoc == 42u);
        assert(sheng_pen_ble_adv_target(address, &profile) && !profile && address[0] == 0x11 && address[5] == 0x66);
        // The main battery owns the channel for an entire dock poll window.
        nowMs += p.kPenPollMs;
        p.refreshAction(&p, p.refresh);
        p.penAction(&p, p.penTimer);
        assert(p.bm.in_flight && p.penPower.active && !p.penPower.in_flight && p.penSoc == 42u);
        nowMs += p.kPenPollMs;
        p.penAction(&p, p.penTimer);
        assert(p.bm.in_flight && p.request->ms == kRequestMs && !p.penPower.in_flight);
        assert(!p.penValid && p.penSoc == UINT32_MAX && !p.penPower.valid);
        assert(p.penPower.active && p.penPower.started_ms == nowMs && !p.penPower.cursor);
        assert(sheng_pen_ble_adv_target(address, &profile) && address[0] == 0x11 && address[5] == 0x66);
        p.cycle(0);
        assert(p.penPower.in_flight && lastRequest[4] == 0x53u);
        sheng_battmgr_keyboard(&p.bm, 1);
        p.pump();
        assert(p.penPower.in_flight && p.bm.keyboard_in_flight == -1);
        p.requestAction(&p, p.request);
        assert(!p.penPower.active && !p.penPower.valid && p.bm.keyboard_in_flight == 1);
        respond(0x53, 99);
        assert(p.bm.keyboard_in_flight == 1 && !p.penPower.valid);
        p.cycle(0);
        // A keyboard update schedules an additional refresh after the current cycle.
        if (sheng_battmgr_busy(&p.bm)) p.cycle(0);
        assert(!sheng_battmgr_busy(&p.bm));
        sendResult = -1;
        p.penAction(&p, p.penTimer);
        assert(!p.penPower.active && !p.penPower.valid);
        sendResult = 0;
        p.penAction(&p, p.penTimer);
        assert(p.penPower.in_flight);
        respond(0x53, 0x01020304);
        assert(p.penPower.pending_valid == 1 && p.penPower.in_flight);
        // A queued high half of the address cannot complete a poll across
        // coalesced sleep/wake notifications or cancel the battery deadline.
        reply[3] = 0x54; reply[4] = 0x0506;
        p.dspReceive(&p, (const uint8_t *)reply, sizeof reply);
        p.power(kIOMessageSystemWillSleep);
        p.power(kIOMessageSystemHasPoweredOn);
        p.drain();
        assert(!p.penPower.active && !p.penPower.pending_valid && !p.penPower.in_flight);
        assert(p.bm.in_flight && p.bm.cursor == BmStatus && p.request->ms == kRequestMs);
        assert(sheng_pen_ble_adv_target(address, &profile) && address[0] == 0x11 && address[5] == 0x66);
        assert(p.penTimer->ms == p.kPenPollMs);
        p.cycle(0);
        p.penAction(&p, p.penTimer);
        assert(p.penPower.in_flight);
        p.power(kIOMessageSystemWillSleep); p.drain();
        assert(!p.penPower.active && !p.penTimer->ms);
        p.penAction(&p, p.penTimer);
        assert(!p.penPower.active);
        p.power(kIOMessageSystemWillNotSleep); p.drain();
        assert(p.penTimer->ms == p.kPenPollMs);
        p.power(kIOMessageSystemWillSleep);
        p.penAction(&p, p.penTimer);
        assert(!p.penPower.active);
        p.power(kIOMessageSystemWillNotSleep); p.drain();
        p.link(false); p.drain();
        assert(!p.penTimer->ms && !p.penPower.valid && !sheng_pen_ble_adv_target(address, &profile));
        p.link(true); p.drain();
        assert(p.penTimer->ms == p.kPenPollMs && !p.penPower.active);
        puts("PASS pen dock polling, battery priority, errors, timeout, sleep and session reset");
    }
    puts("PASS ShengBattery work loop: samples, inhibition, sleep cancellation, GLINK loss and AC confirmation");
    return 0;
}
