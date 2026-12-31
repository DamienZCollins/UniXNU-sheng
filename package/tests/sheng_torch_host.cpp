// SPDX-License-Identifier: BSD-2-Clause-Patent
// Register, timer and power models. No access to a physical bus.
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <initializer_list>
#include "../BootResetCore.h"

static unsigned checks;
#define CHECK(x) do { ++checks; if (!(x)) { fprintf(stderr, "torch: %d: %s\n", __LINE__, #x); abort(); } } while (0)
enum { Count = 12, Apid = 5 };
struct Model {
    uint32_t map[0x3000 / 4], cfg[0x4000 / 4], obs, chn;
    uint8_t reg[256];
    int reads, writes, failRead, ignoreWrite, failAfterWrite;
    bool rejectOff;
} chip;

static int observe(volatile uint32_t *obs, const br_arbiter *a, int apid, uint8_t reg, uint8_t *value) {
    CHECK(obs == &chip.obs && a->ee == 0 && apid == Apid);
    if (++chip.reads == chip.failRead) return 2;
    *value = chip.reg[reg];
    return 0;
}
static int send(volatile uint32_t *chan, int apid, uint8_t reg, uint8_t value) {
    CHECK(chan == &chip.chn && apid == Apid && chip.cfg[apid] == 0);
    CHECK(((chip.map[BR_APID_MAP / 4 + apid] >> 8) & 0xfff) == 0x1ee);
    uint8_t mask = 0;
    switch (reg) {
    case 0x42: mask = 0x7f; CHECK((value & 0x7f) <= 4); break;
    case 0x49: mask = 1; CHECK(value & 1); break;
    case 0x4a: mask = 0x7f; CHECK((value & 0x7f) == 1); break;
    case 0x46: mask = 0x80; CHECK(!(chip.reg[0x4e] & 0x0e)); break;
    case 0x4e: mask = 1; break;
    default: CHECK(false);
    }
    CHECK(!((chip.reg[reg] ^ value) & ~mask));
    if (++chip.writes == chip.ignoreWrite) return 0;
    if (chip.rejectOff && (reg == 0x46 || reg == 0x4e) && !(value & mask)) return 2;
    chip.reg[reg] = value;
    return chip.writes == chip.failAfterWrite ? 2 : 0;
}

// The production runtime only needs the following IOKit operations.
using IOReturn = int;
using natural_t = unsigned;
using vm_size_t = unsigned long;
enum { kIOMessageSystemWillSleep, kIOMessageSystemWillPowerOff, kIOMessageSystemWillRestart,
       kIOMessageSystemWillNotSleep, kIOMessageSystemHasPoweredOn, kMillisecondScale = 1000000,
       kIOMapAnywhere = 1, kIOMapInhibitCache = 2, kIOReturnSuccess = 0, THREAD_CALL_PRIORITY_KERNEL = 3,
       THREAD_CALL_OPTIONS_ONCE = 1 };
struct IOService { static bool getPMRootDomain() { return true; } };
struct IOLock { bool held; };
static IOLock *IOLockAlloc() { return new IOLock{}; }
static void IOLockFree(IOLock *p) { delete p; }
static void IOLockLock(IOLock *p) { CHECK(p && !p->held); p->held = true; }
static void IOLockUnlock(IOLock *p) { CHECK(p && p->held); p->held = false; }
static unsigned mappings;
struct IOMemoryMap {
    uint32_t *ptr;
    uintptr_t getVirtualAddress() const { return reinterpret_cast<uintptr_t>(ptr); }
    void release() { --mappings; delete this; }
};
struct IODeviceMemory {
    uint32_t *ptr;
    static IODeviceMemory *withRange(uint64_t addr, uint64_t size) {
        switch (addr) {
        case 0x0c400000: CHECK(size == sizeof chip.map); return new IODeviceMemory{chip.map};
        case 0x0c42d000: CHECK(size == sizeof chip.cfg); return new IODeviceMemory{chip.cfg};
        case 0x0c440000: CHECK(size == Count * BR_OBS_APID_STRIDE); return new IODeviceMemory{&chip.obs};
        case 0x0c500000: CHECK(size == Count * BR_CHNL_APID_STRIDE); return new IODeviceMemory{&chip.chn};
        default: CHECK(false); return nullptr;
        }
    }
    IOMemoryMap *map(unsigned flags) { CHECK(flags == 3); ++mappings; return new IOMemoryMap{ptr}; }
    void release() { delete this; }
};
using thread_call_param_t = void *;
using Callback = void (*)(void *, void *);
struct Alarm { Callback fn; uint64_t deadline; };
using thread_call_t = Alarm *;
static uint64_t clockNs = 1000000000ull;
static bool noTimer, noNotifier;
static Alarm *thread_call_allocate_with_options(Callback fn, void *, int, int) {
    return noTimer ? nullptr : new Alarm{fn, 0};
}
static void thread_call_free(Alarm *t) { delete t; }
static void thread_call_cancel(Alarm *t) { t->deadline = 0; }
static void thread_call_enter_delayed(Alarm *t, uint64_t deadline) { t->deadline = deadline; }
static void clock_interval_to_deadline(unsigned period, unsigned scale, uint64_t *v) { *v = clockNs + period * scale; }
static uint64_t mach_absolute_time() { return clockNs; }
static unsigned waitOff;
static void IOSleep(unsigned ms) { CHECK(ms==2); ++waitOff; }
static void absolutetime_to_nanoseconds(uint64_t value, uint64_t *out) { *out = value; }
using PowerEvent = int (*)(void *, void *, unsigned, IOService *, void *, vm_size_t);
static PowerEvent notifyPower;
static bool registerPrioritySleepWakeInterest(PowerEvent callback, void *, void *) {
    if (noNotifier) return false;
    notifyPower = callback;
    return true;
}

#define XNU_TARGET_OS_OSX 1
#define br_read8 observe
#define br_write8 send
#include "../ShengTorch.cpp"
#undef br_read8
#undef br_write8

using namespace shengtorch;
extern "C" {
volatile uint32_t sheng_system_sleeping;
volatile int32_t native_thermal_level_state = 1;
volatile int32_t native_battery_stats[16] = {4, 78, 3700, 100, 3000, 1};
volatile int32_t native_battery_raw[10] = {0, 0, 0, 0, 0, 3000, 0, 0xa0};
static int packAge;
static bool cameraBusy, cameraLease;
static bool guardBusy, waitingBlocked;
int sheng_sleep_torch_guard(int hold) {
    if (guardBusy) return 0;
    CHECK(cameraLease && waitingBlocked != (hold!=0));
    waitingBlocked=hold!=0;
    return 1;
}
int sheng_camera_torch_acquire(void) {
    CHECK(!cameraLease);
    return cameraBusy ? 0 : (cameraLease = true);
}
void sheng_camera_torch_release(void) { CHECK(cameraLease); cameraLease = false; }
int32_t sheng_battery_temp_age_ms(int32_t sample) { return sample == 3000 ? packAge : -1; }
static ShengThermalBoostSnapshot snapshot;
bool sheng_thermal_boost_snapshot(ShengThermalBoostSnapshot *out) { *out = snapshot; return true; }
}

static Bus reset() {
    chip = {};
    chip.map[0] = BR_VERSION_V7_MIN;
    chip.map[1] = Count;
    chip.map[BR_APID_MAP / 4 + 3] = chip.map[BR_APID_MAP / 4 + Apid] = 0x1ee00;
    chip.cfg[3] = 1; // An earlier mapping belongs to another EE.
    chip.reg[0x04] = 0x18;
    chip.reg[0x05] = 0x07;
    chip.reg[Timer] = 0x1b;
    chip.reg[Target] = 0xcc;
    chip.reg[Module] = 3;
    chip.reg[Resolution] = 4;
    chip.reg[Strobe] = 0xa6;
    chip.reg[Channels] = 0x80;
    chip.reg[Clamp] = 79;
    snapshot = {clockNs, 100, 1, 0, {43000, 45000, 48000}, {0, 0, 0}, 41000, 37000, 0};
    return {{chip.map, chip.cfg, 0}, &chip.obs, &chip.chn, Count};
}

static void portable() {
    Bus b = reset();
    Controller c;
    CHECK(!c.start(b, clockNs, false, true) && c.reason() == Suspended);
    CHECK(!c.start(b, clockNs, true, false) && c.reason() == Thermal && !chip.reads && !chip.writes);
    CHECK(c.start(b, clockNs, true, true));
    const int reads = chip.reads, writes = chip.writes;
    CHECK(c.state() == 1 && c.ma() == 25 && c.remaining(clockNs) == 10000);
    CHECK(chip.reg[Target] == 0x84 && chip.reg[Strobe] == 0x81 && chip.reg[Resolution] == 5);
    CHECK(chip.reg[Module] == 0x83 && chip.reg[Channels] == 0x81 && chip.reg[Clamp] == 79 && chip.reg[Timer] == 0x1b);
    CHECK(!c.start(b, clockNs + LimitNs - 1, true, true) && chip.writes == writes);
    c.poll(b, clockNs + LimitNs - 1, true, true);
    CHECK(c.state() == 1 && c.remaining(clockNs + LimitNs - 1) == 1);
    c.poll(b, clockNs + LimitNs, true, true);
    CHECK(!c.state() && c.reason() == Timeout && chip.reg[Module] == 3 && chip.reg[Channels] == 0x80);
    reset();
    chip.reg[Clamp] = 1;
    CHECK(c.start(b, clockNs, true, true) && c.ma() == 10 && chip.reg[Clamp] == 1);
    c.poll(b, clockNs - 1, true, true);
    CHECK(!c.state() && c.reason() == Timeout);

    for (int n = 0; n < 15; ++n) {
        b = reset();
        switch (n) {
        case 0: chip.map[0] = BR_VERSION_V8_MIN; break;
        case 1: chip.map[1] = 0; break;
        case 2: chip.map[1] = Count + 1; break;
        case 3: chip.cfg[Apid] = 2; break;
        case 4: b.arb.ee = 1; break;
        case 5: chip.reg[0x04] = 0x19; break;
        case 6: chip.reg[0x05] = 4; break;
        case 7: chip.reg[Channels] |= 2; break;
        case 8: chip.reg[Channels] |= 1; break;
        case 9: chip.reg[Module] |= 0x80; break;
        case 10: chip.reg[Timer] |= 0x80; break;
        case 11: chip.reg[Status1] = 1; break;
        case 12: chip.reg[Status1] = 2; break;
        case 13: chip.reg[Status3] = 1; break;
        case 14: chip.map[BR_APID_MAP / 4 + Apid] = 0x1ef00; break;
        }
        CHECK(!c.start(b, clockNs, true, true) && !chip.writes && !c.state());
    }
    for (unsigned i = 0; i < 7; ++i) {
        b = reset();
        chip.reg[Status2] = uint8_t(1u << i);
        CHECK(!c.start(b, clockNs, true, true) && !chip.writes);
        chip.reg[Status2] = 0;
        CHECK(c.start(b, clockNs, true, true));
        chip.reg[Status2] = uint8_t(1u << i);
        c.poll(b, clockNs, true, true);
        CHECK(!c.state() && c.reason() == Fault);
    }
    for (int mode = 0; mode < 3; ++mode) {
        for (int i = 1; i <= (mode ? writes : reads); ++i) {
            b = reset();
            if (mode == 0) chip.failRead = i;
            if (mode == 1) chip.ignoreWrite = i;
            if (mode == 2) chip.failAfterWrite = i;
            CHECK(!c.start(b, clockNs, true, true));
            CHECK(!c.state() && chip.reg[Module] == 3 && chip.reg[Channels] == 0x80);
        }
    }
    b = reset();
    CHECK(c.start(b, clockNs, true, true));
    chip.reg[Channels] |= 2;
    c.poll(b, clockNs, true, true);
    CHECK(!c.state() && chip.reg[Channels] == 0x82 && chip.reg[Module] == 0x83);
    b = reset();
    CHECK(c.start(b, clockNs, true, true));
    chip.cfg[Apid] = 1;
    c.poll(b, clockNs, true, true);
    CHECK(c.state() == -1 && chip.writes == writes);
    CHECK(!c.start(b, clockNs, true, true));
    chip.cfg[Apid] = 0;
    c.poll(b, clockNs, true, true);
    CHECK(!c.state() && chip.reg[Channels] == 0x80);
    CHECK(cool(snapshot, clockNs, 3999, 80000, false));
    CHECK(!cool(snapshot, clockNs, 4000, 0, false));
    CHECK(!cool(snapshot, clockNs, 3999, 25001, true));
    CHECK(!cool(snapshot, clockNs, 3999, -1, false));
    CHECK(!cool(snapshot, clockNs + 2000000001ull, 3000, 0, false));
    snapshot.over_any = 1;
    CHECK(!cool(snapshot, clockNs, 3000, 0, false));
    snapshot.over_any = 0;
    snapshot.cpu_mc[1] = THERMAL_NONE;
    CHECK(!cool(snapshot, clockNs, 3000, 0, false));
}

static void advance() {
    CHECK(timer && timer->deadline > clockNs);
    clockNs = timer->deadline;
    snapshot.sample_ns = clockNs;
    timer->deadline = 0;
    timer->fn(nullptr, nullptr);
}

static void runtime() {
    reset();
    unsigned why,ma,left;
    CHECK(!sheng_torch_read(&why, &ma, &left) && !sheng_torch_control(0));
    CHECK(sheng_torch_control(2) == EINVAL && !mappings);
    noTimer = true;
    CHECK(sheng_torch_control(1) == ENOTSUP && !mappings && !chip.writes);
    noTimer = false;
    noNotifier = true;
    CHECK(sheng_torch_control(1) == ENOTSUP && !mappings && !chip.writes);
    noNotifier = false;
    cameraBusy = true;
    CHECK(sheng_torch_control(1) == EBUSY && !chip.writes && !cameraLease);
    cameraBusy = false;
    guardBusy = true;
    CHECK(sheng_torch_control(1) == ENOTSUP && !chip.writes && !cameraLease && !waitingBlocked);
    guardBusy = false;
    CHECK(!sheng_torch_control(1));
    CHECK(cameraLease && waitingBlocked);
    CHECK(sheng_torch_read(&why,&ma,&left) == 1 && why == User && ma == 25 && left == 10000);
    for (int n = 0; n < 100; ++n) {
        CHECK(sheng_torch_control(1) == EBUSY);
        advance();
    }
    CHECK(!sheng_torch_read(&why,&ma,&left) && why == Timeout && !timer->deadline);
    CHECK(!cameraLease);
    for (unsigned message : {kIOMessageSystemWillSleep, kIOMessageSystemWillPowerOff, kIOMessageSystemWillRestart}) {
        CHECK(!sheng_torch_control(1));
        CHECK(!notifyPower(nullptr, nullptr, message, nullptr, nullptr, 0));
        CHECK(!timer->deadline && sheng_torch_control(1) == EBUSY);
        ++clockNs;
        CHECK(!notifyPower(nullptr, nullptr, kIOMessageSystemHasPoweredOn, nullptr, nullptr, 0));
        CHECK(!sheng_torch_read(&why,&ma,&left) && why == Suspended);
        CHECK(sheng_torch_control(1) == EIO && !timer->deadline);
        snapshot.sample_ns = clockNs;
    }
    CHECK(!sheng_torch_control(1));
    snapshot.pressure_level = 1;
    advance();
    CHECK(!sheng_torch_read(&why,&ma,&left) && why == Thermal && !timer->deadline);
    snapshot.pressure_level = 0;
    packAge = 80001;
    CHECK(sheng_torch_control(1) == EIO && !timer->deadline);
    packAge = 0;
    CHECK(!sheng_torch_control(1));
    chip.rejectOff = true;
    CHECK(sheng_torch_control(0) == EIO && sheng_torch_read(&why,&ma,&left) == -1);
    CHECK(cameraLease);
    CHECK(sheng_torch_control(1) == EBUSY);
    advance();
    CHECK(timer->deadline && sheng_torch_read(&why,&ma,&left) == -1);
    chip.rejectOff = false;
    advance();
    CHECK(!timer->deadline && !sheng_torch_read(&why,&ma,&left) && !cameraLease);
    CHECK(chip.reg[Channels] == 0x80 && chip.reg[Module] == 3);
    CHECK(!sheng_torch_control(1));
    chip.rejectOff = true;
    CHECK(!notifyPower(nullptr, nullptr, kIOMessageSystemWillSleep, nullptr, nullptr, 0));
    CHECK(!timer->deadline && sheng_torch_read(&why,&ma,&left) == -1);
    CHECK(waitingBlocked && cameraLease && waitOff==3);
    chip.rejectOff = false;
    CHECK(!notifyPower(nullptr, nullptr, kIOMessageSystemWillNotSleep, nullptr, nullptr, 0));
    advance();
    CHECK(!timer->deadline && !sheng_torch_read(&why,&ma,&left) && !waitingBlocked && !cameraLease);
}

int main() {
    portable();
    runtime();
    printf("PASS %u sheng torch register, ownership, thermal, deadline, sleep and retry checks\n", checks);
}
