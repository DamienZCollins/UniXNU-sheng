/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * CameraProbe.cpp - Board entry point for SM8550 dual cameras (drivers/QcomCamera).
 *
 * On macOS 27.3, enabled by default (pass cam=0 to disable) and started asynchronously
 * after USB host family initialization so boot is never blocked. Exposes physically
 * probed sensors through the pure-kernel Virtual UVC 1.1 host controller.
 * On other targets, remains gated behind cam=1.
 */
#include <IOKit/IOLib.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include "QcomCameraDarwin.h"
#include "ShengCamera.h"

extern "C" {
extern volatile uint32_t sheng_system_sleeping __attribute__((weak_import));
void sheng_led_refresh(void) __attribute__((weak_import));
volatile uint32_t sheng_camera_active;
}

namespace {
enum Owner : unsigned { Free, Probe, Stream, Torch, Power, Unconfirmed };
unsigned owner;
unsigned autofocus;

bool reserve(Owner who)
{
    unsigned expected = Free;
    return __atomic_compare_exchange_n(&owner, &expected, unsigned(who), false,
                                       __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}

void release(Owner who, Owner next = Free)
{
    unsigned expected = who;
    (void)__atomic_compare_exchange_n(&owner, &expected, unsigned(next), false,
                                      __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}

bool sensorsParked()
{
    QcomCameraInfo info{};
    qcom_camera_get_info(&info);
    return !info.bringup_error && !info.sensors_awake && !info.rear_streaming && !info.front_streaming;
}

bool reserveIdle(Owner who)
{
    if (!reserve(who)) return false;
    if (sensorsParked()) return true;
    release(who);
    return false;
}

void setActivity(uint32_t active)
{
    __atomic_store_n(&sheng_camera_active, active, __ATOMIC_RELEASE);
    if (&sheng_led_refresh) sheng_led_refresh();
}
} // namespace

// A diagnostic sample cannot protect a transition. Hold the matching
// reservation through XO restore or until the torch is confirmed dark.
extern "C" int sheng_camera_idle(void)
{
    if (!reserveIdle(Probe)) return 0;
    release(Probe);
    return 1;
}

extern "C" int sheng_camera_pm_acquire(void) { return reserveIdle(Power); }
extern "C" void sheng_camera_pm_release(void) { release(Power); }
extern "C" int sheng_camera_torch_acquire(void) { return reserveIdle(Torch); }
extern "C" void sheng_camera_torch_release(void) { release(Torch); }

extern "C" int sheng_camera_awake(void)
{
    return !&sheng_system_sleeping || !__atomic_load_n(&sheng_system_sleeping, __ATOMIC_ACQUIRE);
}

extern "C" int sheng_camera_stream_acquire(void)
{
    if (!reserveIdle(Stream)) return 0;
    if (!sheng_camera_awake()) { release(Stream); return 0; }
    setActivity(1);
    return 1;
}

extern "C" void sheng_camera_stream_release(int parked)
{
    if (__atomic_load_n(&owner, __ATOMIC_ACQUIRE) != Stream) return;
    const bool idle = sensorsParked();
    if (idle) setActivity(0);
    release(Stream, parked && idle ? Free : Unconfirmed);
}

extern "C" int sheng_camera_af_enabled(void) { return autofocus == 1u; }

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
extern "C" void sheng_uvc_start(void) __attribute__((weak_import));

static void cameraWorker(void *, wait_result_t)
{
    /* Wait for QcomDwc3 / IOUSBHostFamily initial load to settle before attaching virtual UVC. */
    IOSleep(4500);
    for (unsigned attempts = 0;; ++attempts) {
        if (sheng_camera_awake() && reserve(Probe)) {
            if (sheng_camera_awake()) break;
            release(Probe);
        }
        if (attempts >= 240 || __atomic_load_n(&owner, __ATOMIC_ACQUIRE) == Unconfirmed) {
            thread_terminate(current_thread());
            return;
        }
        IOSleep(250);
    }
    const bool probed = qcom_camera_probe() == 0;
    const bool idle = sensorsParked();
    release(Probe, idle ? Free : Unconfirmed);
    if (probed && idle && &sheng_uvc_start) {
        sheng_uvc_start();
    }
    thread_terminate(current_thread());
}
#endif

extern "C" void sheng_camera_probe(void)
{
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
    unsigned enabled = 1;
    PE_parse_boot_argn("cam", &enabled, sizeof(enabled));
    if (!enabled) return;
    PE_parse_boot_argn("sheng-cam-af", &autofocus, sizeof(autofocus));
    thread_t thread = nullptr;
    if (kernel_thread_start(cameraWorker, nullptr, &thread) == KERN_SUCCESS) {
        thread_deallocate(thread);
    }
#else
    unsigned enabled = 0;
    PE_parse_boot_argn("cam", &enabled, sizeof(enabled));
    if (!enabled) return;
    if (reserve(Probe)) {
        (void)qcom_camera_probe();
        release(Probe, sensorsParked() ? Free : Unconfirmed);
    }
#endif
}
