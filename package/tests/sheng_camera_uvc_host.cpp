// SPDX-License-Identifier: BSD-2-Clause-Patent
// Execute CameraProbe and ShengVirtualUvc against a deterministic fake
// work loop. A submitted worker runs when dispatch() is called.
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>
#include <vector>
#include "QcomCameraDarwin.h"
#include "../ShengUvcProto.h"

using IOReturn = int;
using AbsoluteTime = uint64_t;
using thread_t = void *;
using wait_result_t = int;
constexpr int kIOReturnSuccess = 0, kIOReturnNoMemory = -1, kIOReturnBadArgument = -2;
constexpr int kIOReturnNotResponding = -3, kIOReturnUnsupported = -4, kIOReturnNoResources = -5;
constexpr int kIOReturnAborted = -6, kIOReturnNoDevice = -7, kIOReturnIOError = -8, kIOReturnBusy = -9;
constexpr unsigned kIOPMDeviceUsable = 1, kIOPMPowerOn = 2;
constexpr int THREAD_UNINT = 0, THREAD_TIMED_OUT = 1, KERN_SUCCESS = 0;
constexpr unsigned kMillisecondScale = 1000000;
static uint64_t ticks;
static bool allocFail, threadFail;
static void (*worker)(void *, int);
static void *workerArg;
static int kernel_thread_start(void (*func)(void *, int), void *arg, thread_t *thread) {
    if (threadFail) return -1;
    assert(!worker);
    worker = func; workerArg = arg; *thread = arg;
    return KERN_SUCCESS;
}
static void dispatch() {
    const auto task = worker;
    assert(task);
    worker = nullptr;
    task(workerArg, 0);
}
static thread_t current_thread() { return nullptr; }
static void thread_terminate(thread_t) {}
static void thread_deallocate(thread_t) {}
static uint64_t mach_absolute_time() { return ticks; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *out) { *out = t; }
static void clock_interval_to_deadline(unsigned n, unsigned unit, uint64_t *dl) { *dl = ticks + n * unit; }
static void IOSleep(unsigned ms) { ticks += ms * 1000000ull; }
static void *IOMallocData(size_t n) { return allocFail ? nullptr : malloc(n); }
static void IOFreeData(void *p, size_t) { free(p); }
struct IOLock { bool held = false; };
static IOLock *IOLockAlloc() { return new IOLock; }
static void IOLockFree(IOLock *lk) { assert(!lk->held); delete lk; }
static void IOLockLock(IOLock *lk) { assert(!lk->held); lk->held = true; }
static void IOLockUnlock(IOLock *lk) { assert(lk->held); lk->held = false; }
static void IOLockWakeup(IOLock *lk, void *, bool) { assert(lk->held); }
static int IOLockSleepDeadline(IOLock *lk, void *, uint64_t dl, int) {
    assert(lk->held);
    ticks = dl;
    return THREAD_TIMED_OUT;
}
static unsigned bootCam = 1, bootAf;
static void PE_parse_boot_argn(const char *name, unsigned *out, size_t size) {
    assert(size == sizeof(*out));
    if (!strcmp(name, "cam")) *out = bootCam;
    else { assert(!strcmp(name, "sheng-cam-af")); *out = bootAf; }
}

#define OSDeclareDefaultStructors(name)
#define OSDefineMetaClassAndStructors(name, base)
#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p) = nullptr; } while (false)
struct OSObject {
    int refs = 1;
    void retain() { ++refs; }
    void release() { assert(refs > 0); --refs; }
};
struct OSData : OSObject { static OSData *withBytes(const void *, size_t) { return nullptr; } };
struct OSNumber : OSObject { static OSNumber *withNumber(uint64_t, int) { return nullptr; } };
struct OSDictionary : OSObject {
    static OSDictionary *withCapacity(unsigned) { return nullptr; }
    void setObject(const char *, OSObject *) {}
};
struct OSMetaClass {
    static void *preModLoad(const char *) { return nullptr; }
    static int postModLoad(void *) { return 0; }
};
struct IOWorkLoop {
    using Action = IOReturn (*)(OSObject *, void *, void *, void *, void *);
    bool inGate() const { return true; }
    IOReturn runAction(Action action, OSObject *obj, void *arg) {
        return action(obj, arg, nullptr, nullptr, nullptr);
    }
};
struct IOPMPowerState { unsigned a, b, c, d, e, f, g, h, i, j, k, l; };
struct kmod_info_t { const char *name; };
kmod_info_t g_kernel_kmod_info{"model"};
static int OSKextLoadKextWithIdentifier(const char *) { return 0; }
struct IOService : OSObject {
    virtual bool init(OSDictionary * = nullptr) { return true; }
    virtual bool start(IOService *) { return true; }
    virtual void stop(IOService *) {}
    virtual void free() {}
    static IOService *getPlatform() { return nullptr; }
    IOService *getProvider() const { return nullptr; }
    IOWorkLoop *getWorkLoop() const { static IOWorkLoop wl; return &wl; }
    void setName(const char *) {}
    bool attach(IOService *) { return true; }
    void detach(IOService *) {}
    void registerService() {}
    void PMinit() {}
    void joinPMtree(IOService *) {}
    int registerPowerDriver(IOService *, IOPMPowerState *, unsigned) { return 0; }
    void makeUsable() {}
    void changePowerStateTo(int) {}
    void changePowerStateToPriv(int) {}
    unsigned long getPowerState() const { return 3; }
    int setPowerState(int, IOService *) { return 0; }
    int powerStateWillChangeTo(unsigned, int, IOService *) { return 0; }
    int powerStateDidChangeTo(unsigned, int, IOService *) { return 0; }
    bool isOpen(IOService *) const { return false; }
    void open(IOService *) {}
};
struct IOMemoryDescriptor {
    std::vector<uint8_t> bytes = std::vector<uint8_t>(sheng_uvc::kMaxPayloadBytes, 0xcd);
    bool shortWrite = false;
    size_t writeBytes(size_t off, const void *ptr, size_t count) {
        assert(off + count <= bytes.size());
        if (shortWrite && off) return count - 1;
        memcpy(bytes.data() + off, ptr, count);
        return count;
    }
    size_t readBytes(size_t off, void *ptr, size_t count) {
        assert(off + count <= bytes.size());
        memcpy(ptr, bytes.data() + off, count);
        return count;
    }
};
struct Request {
    IOService *dev = nullptr;
    void *pipe = nullptr;
    IOMemoryDescriptor buf;
    uint32_t length = sheng_uvc::kMaxPayloadBytes, sent = 0;
    int status = 999, done = 0;
    Request(IOService &d, void *p) : dev(&d), pipe(p) {}
};
static Request &req(void *p) { return *static_cast<Request *>(p); }
static void *uvc_req_get_pipe(void *p) { return req(p).pipe; }
static IOService *uvc_req_get_device(void *p) { return req(p).dev; }
static void uvc_req_complete(void *p) { assert(++req(p).done == 1); }
static IOMemoryDescriptor *uvc_req_get_buffer(void *p) { return &req(p).buf; }
static uint32_t uvc_req_get_io_length(void *p) { return req(p).length; }
static const void *uvc_req_get_setup(void *) { return nullptr; }
static void uvc_req_set_status(void *p, int value) { req(p).status = value; }
static void uvc_req_set_bytes_transferred(void *p, uint32_t value) { req(p).sent = value; }
static void uvc_req_set_timestamp(void *, uint64_t) {}
static uint16_t uvc_dev_get_address(IOService *) { return 1; }
static void *uvc_pipe_create(const void *, const void *, IOService *, IOService *, IOService *, uint8_t, uint16_t) {
    return nullptr;
}
static const void *uvc_pipe_get_ep_desc(void *p, int) { return p; }
static IOReturn uvc_port_reset(IOService *, int, int) { return 0; }

#include "../CameraProbe.cpp"
#include "../ShengVirtualUvc.cpp"
extern "C" void sheng_virtual_uvc_static_init(void) {}
extern "C" { volatile uint32_t sheng_system_sleeping; }

static QcomCameraInfo hw;
static std::atomic<unsigned> refreshCount{};
static int captureResult = 1;
static bool failOpen, busyPark;
static unsigned opens, parks, focusCalls, probes;
static void (*grabHook)();
static void (*parkHook)();
extern "C" void sheng_led_refresh(void) { ++refreshCount; }
extern "C" int qcom_camera_probe(void) {
    assert(!sheng_camera_pm_acquire() && !sheng_camera_torch_acquire() && !sheng_camera_active);
    ++probes;
    return 0;
}
extern "C" void qcom_camera_get_info(QcomCameraInfo *out) { *out = hw; }
extern "C" int sheng_camera_available(uint32_t) { return 0; }
extern "C" int sheng_camera_open(uint32_t idx, uint32_t *seq) {
    assert(sheng_camera_active && !sheng_camera_pm_acquire() && !sheng_camera_torch_acquire());
    ++opens;
    hw.sensors_awake = 1;
    if (failOpen) return -1;
    hw.front_streaming = idx;
    hw.rear_streaming = 1u - idx;
    *seq = 100;
    return 0;
}
extern "C" int sheng_camera_park(void) {
    assert(sheng_camera_active && !sheng_camera_torch_acquire() && !sheng_camera_pm_acquire());
    ++parks;
    hw = {};
    if (parkHook) { auto func = parkHook; parkHook = nullptr; func(); }
    return !busyPark;
}
extern "C" int sheng_camera_grab(uint32_t idx, uint8_t *buf, uint32_t *seq, uint32_t timeout) {
    assert(sheng_camera_active && hw.sensors_awake && hw.front_streaming == idx);
    ++*seq;
    IOSleep(captureResult == 1 ? 33u : timeout);
    if (grabHook) { auto func = grabHook; grabHook = nullptr; func(); }
    if (captureResult == 1) memset(buf, idx ? 0xf2 : 0xad, sheng_uvc::kFrameBytes);
    return captureResult;
}
extern "C" void sheng_camera_focus_frame(const uint8_t *pixels, uint64_t) {
    assert(pixels[0] == 0xad && hw.rear_streaming);
    ++focusCalls;
}
extern "C" unsigned sheng_camera_focus_status(void) { return 0; }

static ShengVirtualUvcController controller;
static IOService rear, front, other;
static uint8_t rearPipe[] = {7, 5, 0x81, 2}, frontPipe[] = {7, 5, 0x81, 2};
static Request *queuedAtClose;

static void checkGate()
{
    bootCam = 0;
    sheng_camera_probe();
    assert(!worker && !probes && !sheng_camera_af_enabled());
    bootCam = 1;
    bootAf = 2;
    sheng_camera_probe();
    dispatch();
    assert(probes == 1 && gUvcStats.stage == 2 && !sheng_camera_af_enabled());
    bootAf = 1;
    sheng_camera_probe();
    dispatch();
    assert(probes == 2 && sheng_camera_af_enabled());
    assert(sheng_camera_idle() && sheng_camera_pm_acquire());
    sheng_camera_torch_release();
    assert(!sheng_camera_idle() && !sheng_camera_torch_acquire() && !sheng_camera_stream_acquire());
    sheng_camera_pm_release();
    hw.sensors_awake = 1;
    assert(!sheng_camera_idle() && !sheng_camera_pm_acquire() && !sheng_camera_torch_acquire());
    hw = {};
    hw.bringup_error = -3;
    assert(!sheng_camera_pm_acquire() && !sheng_camera_stream_acquire());
    hw = {};
    sheng_system_sleeping = 1;
    assert(!sheng_camera_stream_acquire());
    sheng_system_sleeping = 0;
    std::atomic<unsigned> critical{};
    auto contend = [&](int (*enter)(), void (*leave)()) {
        for (unsigned i = 0; i < 20000; ++i) if (enter()) {
            assert(critical.fetch_add(1) == 0);
            assert(critical.fetch_sub(1) == 1);
            leave();
        }
    };
    std::thread a(contend, sheng_camera_pm_acquire, sheng_camera_pm_release);
    std::thread b(contend, sheng_camera_torch_acquire, sheng_camera_torch_release);
    std::thread c(contend, sheng_camera_stream_acquire, +[] { sheng_camera_stream_release(1); });
    a.join(); b.join(); c.join();
    assert(sheng_camera_idle() && !sheng_camera_active);
}

int main()
{
    checkGate();
    assert(controller.init());
    controller.devByCam[0] = &rear;
    controller.devByCam[1] = &front;
    auto submit = [](Request &r) { assert(controller.HC_IO_GATED(&r) == kIOReturnSuccess); };
    Request unknown(other, rearPipe), tiny(rear, rearPipe);
    tiny.length = sheng_uvc::kHeaderBytes;
    assert(controller.HC_IO_GATED(&unknown) == kIOReturnNoDevice);
    assert(controller.HC_IO_GATED(&tiny) == kIOReturnBadArgument);
    assert(!worker && !opens);
    std::vector<Request> reads;
    reads.reserve(29);
    const unsigned led = refreshCount;
    Request competing(front, frontPipe);
    for (unsigned i = 0; i < 29; ++i) {
        reads.emplace_back(rear, rearPipe);
        submit(reads.back());
        if (i == 4) submit(competing);
    }
    dispatch();
    unsigned total = 0;
    for (const auto &r : reads) {
        assert(r.done == 1 && !r.status && r.sent > 12 && r.buf.bytes[12] == 0xad);
        assert((r.buf.bytes[1] & 0x40) == 0);
        total += r.sent - 12;
    }
    assert(total == sheng_uvc::kFrameBytes && gUvcStats.bulkFramesSent == 1);
    assert(competing.done && !competing.sent && competing.status == kIOReturnBusy);
    assert(refreshCount == led + 2 && focusCalls == 1 && opens == parks && sheng_camera_idle());

    Request fail(rear, rearPipe), throttled(rear, rearPipe), good(front, frontPipe);
    failOpen = true;
    submit(fail); submit(throttled);
    dispatch();
    failOpen = false;
    assert(fail.sent == 12 && throttled.sent == 12 && gUvcStats.failedOpens == 1);
    assert((fail.buf.bytes[1] & 0x42) == 0x42 && fail.buf.bytes[12] == 0xcd);
    submit(good);
    dispatch();
    assert(good.sent > 12 && good.buf.bytes[12] == 0xf2 && focusCalls == 1);

    Request stale1(front, frontPipe), stale2(front, frontPipe), stale3(front, frontPipe);
    captureResult = 0;
    submit(stale1); submit(stale2); submit(stale3);
    dispatch();
    captureResult = 1;
    assert(stale1.sent == 12 && stale2.sent == 12 && stale3.sent == 12);
    assert(gUvcStats.restarts == 1 && gUvcStats.lostFrames == 3 && gUvcStats.bulkFramesSent == 1);
    Request noLight(front, frontPipe);
    assert(sheng_camera_torch_acquire());
    const unsigned before = opens;
    submit(noLight);
    dispatch();
    assert(opens == before && noLight.sent == 12);
    sheng_camera_torch_release();
    Request cancel(rear, rearPipe), pending(rear, rearPipe);
    grabHook = [] { controller.HC_CLOSE_PIPE_GATED(rearPipe); };
    submit(cancel); submit(pending);
    dispatch();
    assert(cancel.status == kIOReturnAborted && !cancel.sent && pending.status == kIOReturnAborted && !pending.sent);
    assert(cancel.buf.bytes[12] == 0xcd && focusCalls == 1 && sheng_camera_idle());

    Request suspended(rear, rearPipe);
    grabHook = [] { sheng_system_sleeping = 1; controller.HC_SUSPEND_PIPES_GATED(nullptr); };
    submit(suspended); dispatch();
    assert(suspended.status == kIOReturnAborted && !suspended.sent && !sheng_camera_active);
    assert(sheng_camera_pm_acquire());
    sheng_camera_pm_release();
    sheng_system_sleeping = 0;
    Request gone(front, frontPipe);
    grabHook = [] { controller.HC_DESTROY_DEVICE(&front); };
    submit(gone); dispatch();
    assert(gone.status == kIOReturnAborted && !gone.sent && !controller.devByCam[1]);
    assert(controller.HC_IO_GATED(&gone) == kIOReturnNoDevice);
    controller.devByCam[1] = &front;

    Request first(front, frontPipe), late(rear, rearPipe);
    queuedAtClose = &late;
    parkHook = [] { assert(controller.HC_IO_GATED(queuedAtClose) == 0); };
    submit(first);
    dispatch();
    assert(first.buf.bytes[12] == 0xf2 && late.buf.bytes[12] == 0xad && !controller.streamerRunning);
    Request shortIo(rear, rearPipe);
    shortIo.buf.shortWrite = true;
    submit(shortIo); dispatch();
    assert(shortIo.status == kIOReturnIOError && !shortIo.sent && gUvcStats.shortWrites == 1);

    Request oom(front, frontPipe), noThread(front, frontPipe);
    allocFail = true; submit(oom); dispatch(); allocFail = false;
    threadFail = true; submit(noThread); threadFail = false;
    assert(oom.status == kIOReturnNoResources && noThread.status == kIOReturnNoResources);
    assert(!controller.qCount && controller.refs == 1 && !controller.yuy2Buf);
    Request failedPark(rear, rearPipe);
    busyPark = true; submit(failedPark); dispatch();
    assert(!sheng_camera_pm_acquire() && !sheng_camera_torch_acquire() && !sheng_camera_stream_acquire());
    char row[512];
    const size_t n = sheng_uvc_report(row, sizeof(row));
    assert(n && n < sizeof(row) && !row[n] && strstr(row, "parkerr=1") && strstr(row, "lost=3"));
    assert(sheng_uvc_report(row, 4) == 3 && !row[3]);
    assert(!sheng_uvc_report(nullptr, sizeof(row)));
    controller.stop(nullptr);
    controller.free();
    puts("PASS real camera gate, synthetic USB queue, cancellation, contention, retries, short I/O and telemetry");
}
