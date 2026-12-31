// SPDX-License-Identifier: BSD-2-Clause-Patent
// Native macOS IOHIDEventService for the SM8550 ADSP QSH Ambient Light Sensor.
// Publishes a built-in AppleVendor ALS service (UsagePage 0xFF00 / Usage 0x04, Built-In = true,
// kUSBContainerID matching the built-in display) so CoreBrightness exposes the native
// System Settings "Automatically adjust brightness" switch and consumes live hardware lux events.
#include <IOKit/hid/IOHIDEventService.h>
#include <IOKit/hid/IOHIDEvent.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOUserClient.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <mach/mach_time.h>
#include <string.h>
#include "ShengAlsHidCore.h"
#include "ShengRotation.h"

// [0] stage (0=off, 1=started, <0=err), [1] reports_in, [2] events_dispatched, [3] copy_events,
// [4] report_interval_sets, [5] last_lux, [6] report_interval_us, [7] reserved
extern "C" {
volatile int32_t native_als_hid_stats[8];
extern volatile int32_t native_dpu9_stats[8];
uint32_t sheng_dpu9_warmth(uint32_t strength);
uint32_t sheng_dpu9_tone_status(void);
}

class ShengAlsHidService;
static ShengAlsHidService *volatile gAlsHidService = nullptr;
// The registration lock outlives individual services. It closes the window
// between lookup and retain without making the DSP thread take a work loop.
static IOLock *gAlsRegistration = nullptr;
static IOLock *alsRegistrationLock() {
    IOLock *lock = __atomic_load_n(&gAlsRegistration, __ATOMIC_ACQUIRE);
    if (lock) return lock;
    IOLock *candidate = IOLockAlloc();
    if (!candidate) return nullptr;
    if (__atomic_compare_exchange_n(&gAlsRegistration, &lock, candidate, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return candidate;
    IOLockFree(candidate);
    return lock;
}

class ShengAlsHidService : public IOHIDEventService {
    OSDeclareDefaultStructors(ShengAlsHidService)

    IOWorkLoop *workLoop = nullptr;
    IOTimerEventSource *dispatchTimer = nullptr;
    IOLock *stateLock = nullptr;
    OSString *transportStr = nullptr;
    OSString *manufacturerStr = nullptr;
    OSString *productStr = nullptr;

    ShengAlsHidFilter filter{};
    uint32_t pendingMlux = 0u;
    uint32_t lastLux = 0u;
    bool pendingValid = false;
    bool hasSample = false;

    static uint64_t nowMs() {
        uint64_t ns = 0;
        absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
        return ns / NSEC_PER_MSEC;
    }

    void publishContainerID() {
        uint64_t seed = 0;
        if (IORegistryEntry *chosen = IORegistryEntry::fromPath("/chosen", gIODTPlane)) {
            OSData *id = OSDynamicCast(OSData, chosen->getProperty("unique-chip-id"));
            if (id && id->getLength() >= sizeof(seed)) {
                memcpy(&seed, id->getBytesNoCopy(), sizeof(seed));
            }
            chosen->release();
        }
        char uuid[37];
        sheng_als_format_container_uuid(seed, uuid);
        setProperty("kUSBContainerID", uuid);
    }

    static void dispatchTimerFired(OSObject *owner, IOTimerEventSource *) {
        ShengAlsHidService *self = OSDynamicCast(ShengAlsHidService, owner);
        if (self) self->flushPending();
    }

    void flushPending() {
        if (!stateLock) return;
        uint32_t mlux = 0u;
        bool valid = false;
        IOLockLock(stateLock);
        if (pendingValid) {
            mlux = pendingMlux;
            pendingValid = false;
            valid = true;
        }
        IOLockUnlock(stateLock);
        if (!valid) return;

        const uint32_t lux = sheng_als_mlux_to_lux(mlux);
        const uint64_t ms = nowMs();
        bool emit = false;
        IOLockLock(stateLock);
        lastLux = lux;
        hasSample = true;
        emit = sheng_als_hid_filter_accept(&filter, lux, ms) != 0;
        IOLockUnlock(stateLock);

        native_als_hid_stats[5] = static_cast<int32_t>(lux);
        if (!emit) return;

        setProperty("CurrentLux", static_cast<unsigned long long>(lux), 32);
        IOHIDEvent *event = IOHIDEvent::ambientLightSensorEvent(
            mach_absolute_time(), lux, 0u, 0u, 0u, 0u, 0u);
        if (event) {
            dispatchEvent(event, 0u);
            event->release();
            native_als_hid_stats[2] = native_als_hid_stats[2] + 1;
        }
    }

public:
    IOWorkLoop *getWorkLoop() const override {
        return workLoop;
    }

    bool handleStart(IOService *provider) override {
        if (!IOHIDEventService::handleStart(provider)) return false;

        stateLock = IOLockAlloc();
        workLoop = IOWorkLoop::workLoop();
        if (!stateLock || !workLoop) return false;

        dispatchTimer = IOTimerEventSource::timerEventSource(this, &ShengAlsHidService::dispatchTimerFired);
        if (!dispatchTimer || workLoop->addEventSource(dispatchTimer) != kIOReturnSuccess) {
            OSSafeReleaseNULL(dispatchTimer);
            return false;
        }

        transportStr = OSString::withCString("ADSP");
        manufacturerStr = OSString::withCString("Xiaomi");
        productStr = OSString::withCString("als");
        if (!transportStr || !manufacturerStr || !productStr) return false;

        sheng_als_hid_filter_init(&filter, SHENG_ALS_HID_DEFAULT_INTERVAL_US);

        setProperty("Built-In", true);
        setProperty("HIDServiceSupport", true);
        setProperty("Orientation", 1ULL, 32);
        setProperty("Placement", 1ULL, 32);
        setProperty("ALSSensorType", 0ULL, 32);
        setProperty(SHENG_ORIENTATION_KEY, static_cast<unsigned long long>(SHENG_ROTATION_UNKNOWN), 32);
        setProperty(SHENG_ROTATION_SHOWN_KEY, 0ULL, 32);
        setProperty(SHENG_ROTATION_TOUCH_KEY, 0ULL, 32);
        // Desk checks for this capability before requesting the first CCT
        // sample. 101 means no verified dual-panel latch has been observed.
        setProperty(SHENG_WARMTH_STATUS_KEY, 101ULL, 32);
        publishContainerID();

        native_als_hid_stats[6] = static_cast<int32_t>(filter.report_interval_us);
        IOLock *lock = alsRegistrationLock();
        if (!lock) return false;
        IOLockLock(lock);
        const bool vacant = __atomic_load_n(&gAlsHidService, __ATOMIC_RELAXED) == nullptr;
        if (vacant) {
            __atomic_store_n(&gAlsHidService, this, __ATOMIC_RELEASE);
            native_als_hid_stats[0] = 1;
        }
        IOLockUnlock(lock);
        return vacant;
    }

    void unpublish() {
        IOLock *lock = __atomic_load_n(&gAlsRegistration, __ATOMIC_ACQUIRE);
        if (lock) {
            IOLockLock(lock);
            if (__atomic_load_n(&gAlsHidService, __ATOMIC_RELAXED) == this) {
                __atomic_store_n(&gAlsHidService, nullptr, __ATOMIC_RELEASE);
                (void)sheng_rotation_request(0u);
                (void)sheng_ambient_request(0u);
                native_als_hid_stats[0] = 0;
            }
            IOLockUnlock(lock);
        }
        // A retained sender may be entering onLuxSample now. Serialize
        // removal with arming, then drain the timer outside both locks.
        if (!stateLock) return;
        IOLockLock(stateLock);
        auto *timer = dispatchTimer;
        dispatchTimer = nullptr;
        pendingValid = false;
        IOLockUnlock(stateLock);
        if (timer) {
            timer->cancelTimeout();
            if (workLoop) workLoop->removeEventSource(timer);
            timer->release();
        }
    }

    void handleStop(IOService *provider) override {
        unpublish();
        IOHIDEventService::handleStop(provider);
    }

    void free() override {
        unpublish();
        OSSafeReleaseNULL(transportStr);
        OSSafeReleaseNULL(manufacturerStr);
        OSSafeReleaseNULL(productStr);
        OSSafeReleaseNULL(workLoop);
        if (stateLock) {
            IOLockFree(stateLock);
            stateLock = nullptr;
        }
        IOHIDEventService::free();
    }

    OSString *getTransport() override { return transportStr; }
    OSString *getManufacturer() override { return manufacturerStr; }
    OSString *getProduct() override { return productStr; }
    UInt32 getLocationID() override { return 5u; }
    UInt32 getVendorID() override { return 0u; }
    UInt32 getProductID() override { return 0u; }
    UInt32 getPrimaryUsagePage() override { return SHENG_ALS_HID_USAGE_PAGE_APPLE_VENDOR; }
    UInt32 getPrimaryUsage() override { return SHENG_ALS_HID_USAGE_ALS; }

    UInt32 getReportInterval() override {
        if (!stateLock) return SHENG_ALS_HID_DEFAULT_INTERVAL_US;
        IOLockLock(stateLock);
        const UInt32 interval = filter.report_interval_us;
        IOLockUnlock(stateLock);
        return interval;
    }

    // Console-only orientation heartbeat. Publish on the caller's thread,
    // never allocate registry objects from a QRTR receive callback.
    IOReturn setProperties(OSObject *properties) override {
        auto *dict = OSDynamicCast(OSDictionary, properties);
        const bool warmth = dict && dict->getObject(SHENG_WARMTH_KEY);
        const bool ambient = dict && dict->getObject(SHENG_AMBIENT_KEY);
        if (!dict || (!warmth && !ambient && !dict->getObject(SHENG_ROTATION_KEY)))
            return IOHIDEventService::setProperties(properties);
        const char *key = warmth ? SHENG_WARMTH_KEY : ambient ? SHENG_AMBIENT_KEY : SHENG_ROTATION_KEY;
        auto *value = OSDynamicCast(OSNumber, dict->getObject(key));
        if (dict->getCount() != 1u || !value ||
            (warmth ? value->unsigned64BitValue() > 100u :
             ambient ? value->unsigned64BitValue() > 2u : !sheng_rotation_command_valid(value->unsigned64BitValue())))
            return kIOReturnBadArgument;
        if (IOUserClient::clientHasPrivilege(current_task(), kIOClientPrivilegeAdministrator) != kIOReturnSuccess &&
            IOUserClient::clientHasPrivilege(current_task(), "console") != kIOReturnSuccess)
            return kIOReturnNotPrivileged;
        lockForArbitration();
        IOReturn result = kIOReturnNotReady;
        // Serialize only lease mutations with unpublish. No DPU or registry
        // operations may run while the registration lock is held.
        IOLock *lock = __atomic_load_n(&gAlsRegistration, __ATOMIC_ACQUIRE);
        bool accepted = false;
        if (lock) {
            IOLockLock(lock);
            if (__atomic_load_n(&gAlsHidService, __ATOMIC_RELAXED) == this) {
                accepted = warmth ? sheng_ambient_request(0u) :
                    ambient ? sheng_ambient_request(value->unsigned32BitValue()) :
                              sheng_rotation_request(value->unsigned32BitValue());
            }
            IOLockUnlock(lock);
        }
        if (accepted && warmth) {
            const uint32_t status = sheng_dpu9_warmth(value->unsigned32BitValue());
            result = setProperty(SHENG_WARMTH_STATUS_KEY, status, 32) ? kIOReturnSuccess : kIOReturnNoMemory;
        } else if (accepted && ambient) {
            const bool ok = setProperty(SHENG_AMBIENT_KELVIN_KEY, sheng_ambient_kelvin(), 32) &&
                setProperty(SHENG_AMBIENT_TARGET_KEY, sheng_ambient_warmth(101u), 32) &&
                setProperty(SHENG_WARMTH_STATUS_KEY, sheng_dpu9_tone_status(), 32);
            result = ok ? kIOReturnSuccess : kIOReturnNoMemory;
        } else if (accepted) {
            const uint32_t latched = __atomic_load_n(&native_dpu9_stats[0], __ATOMIC_RELAXED) == 1
                ? static_cast<uint32_t>(__atomic_load_n(&native_dpu9_stats[4], __ATOMIC_RELAXED)) : 0u;
            const bool ok = setProperty(SHENG_ORIENTATION_KEY, sheng_orientation_read(), 32) &&
                setProperty(SHENG_ROTATION_SHOWN_KEY, sheng_display_rotation(), 32) &&
                setProperty(SHENG_ROTATION_TOUCH_KEY, sheng_touch_rotation(), 32) &&
                setProperty(SHENG_ROTATION_LATCH_KEY, latched, 32);
            result = ok ? kIOReturnSuccess : kIOReturnNoMemory;
        }
        unlockForArbitration();
        return result;
    }

    IOReturn setSystemProperties(OSDictionary *properties) override {
        if (properties && stateLock) {
            if (OSNumber *ri = OSDynamicCast(OSNumber, properties->getObject("ReportInterval"))) {
                const uint32_t clamped = sheng_als_clamp_report_interval_us(ri->unsigned32BitValue());
                IOLockLock(stateLock);
                sheng_als_hid_filter_set_interval(&filter, clamped);
                IOLockUnlock(stateLock);
                setProperty("ReportInterval", static_cast<unsigned long long>(clamped), 32);
                native_als_hid_stats[4] = native_als_hid_stats[4] + 1;
                native_als_hid_stats[6] = static_cast<int32_t>(clamped);
            }
        }
        return IOHIDEventService::setSystemProperties(properties);
    }

    IOHIDEvent *copyEvent(IOHIDEventType type, IOHIDEvent *, IOOptionBits) override {
        if (type != kIOHIDEventTypeAmbientLightSensor || !stateLock) return nullptr;
        IOLockLock(stateLock);
        const bool ok = hasSample;
        const uint32_t lux = lastLux;
        IOLockUnlock(stateLock);
        if (!ok) return nullptr;
        native_als_hid_stats[3] = native_als_hid_stats[3] + 1;
        return IOHIDEvent::ambientLightSensorEvent(mach_absolute_time(), lux, 0u, 0u, 0u, 0u, 0u);
    }

    IOHIDEvent *copyMatchingEvent(OSDictionary *matching) override {
        if (matching) {
            if (OSNumber *typeNum = OSDynamicCast(OSNumber, matching->getObject("EventType"))) {
                if (typeNum->unsigned32BitValue() != kIOHIDEventTypeAmbientLightSensor) return nullptr;
            }
        }
        return copyEvent(kIOHIDEventTypeAmbientLightSensor, nullptr, 0u);
    }

    void onLuxSample(uint32_t mlux) {
        if (!stateLock) return;
        IOLockLock(stateLock);
        if (dispatchTimer) {
            pendingMlux = mlux;
            pendingValid = true;
            native_als_hid_stats[1] = native_als_hid_stats[1] + 1;
            dispatchTimer->setTimeoutUS(1);
        }
        IOLockUnlock(stateLock);
    }
};

OSDefineMetaClassAndStructors(ShengAlsHidService, IOHIDEventService)

extern "C" IOService *sheng_als_hid_allocate(void) {
    return new ShengAlsHidService;
}

extern "C" int sheng_als_hid_active(void) {
    return __atomic_load_n(&gAlsHidService, __ATOMIC_ACQUIRE) != nullptr ? 1 : 0;
}

extern "C" void sheng_als_hid_report_lux(uint32_t mlux) {
    IOLock *lock = __atomic_load_n(&gAlsRegistration, __ATOMIC_ACQUIRE);
    if (!lock) return;
    IOLockLock(lock);
    ShengAlsHidService *svc = __atomic_load_n(&gAlsHidService, __ATOMIC_RELAXED);
    if (svc) svc->retain();
    IOLockUnlock(lock);
    if (!svc) return;
    svc->onLuxSample(mlux);
    svc->release();
}
