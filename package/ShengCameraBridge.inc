// SPDX-License-Identifier: BSD-2-Clause-Patent
// Included in a pinned temporary copy of QcomCameraDarwin.cpp. Use its
// mappings, CCI master and board lock. Never map a second camera aperture.
#include "ShengCamera.h"
#include "ShengCameraFocus.h"

namespace shengcam {
constexpr unsigned IrqClosed = 1u << 31;
static unsigned irqUsers = IrqClosed;
static unsigned afStatus;
static uint32_t actuatorRail;
static Lens lens;
static Search search;

// A stream shutdown prevents new ISR users before draining old ones.
// No blocking, allocation, or holding of the bridge IOLock in the ISR.
static bool enterIrq()
{
    unsigned currently = __atomic_load_n(&irqUsers, __ATOMIC_ACQUIRE);
    while (!(currently & IrqClosed)) {
        if (__atomic_compare_exchange_n(&irqUsers, &currently, currently + 1u, false,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return true;
    }
    return false;
}

static void exitIrq() { __atomic_fetch_sub(&irqUsers, 1u, __ATOMIC_RELEASE); }
static void status(FocusState value) { __atomic_store_n(&afStatus, unsigned(value), __ATOMIC_RELEASE); }

static bool parked()
{
    const auto reset = [](unsigned gpio) {
        const unsigned off = gpio * 0x1000u;
        return (mmioRd32(&gCam, QCOM_CAM_REG_TLMM, off) & 0x23cu) == 0x200u &&
               !(mmioRd32(&gCam, QCOM_CAM_REG_TLMM, off + 4u) & 2u);
    };
    return reset(SHENG_CAM_GPIO_RST_REAR) && reset(SHENG_CAM_GPIO_RST_FRONT) &&
           !(mmioRd32(&gCam, QCOM_CAM_REG_CAMCC, CAMCC_MCLK2_CBCR) & 1u) &&
           !(mmioRd32(&gCam, QCOM_CAM_REG_CAMCC, CAMCC_MCLK4_CBCR) & 1u);
}

static void findSupply(const uint8_t *db)
{
    actuatorRail = 0;
    // PM8010 L7M (VDD) is dedicated to this lens. Its parent BOB2 and
    // shared VIN L4B already belong to the camera's existing RPMh votes.
    constexpr unsigned required = (1u << 3) | (1u << 8);
    if (!sheng_camera_af_enabled() || !&sm8550_apps_smmu_lock || !&sm8550_apps_smmu_unlock ||
        (gCam.pipe.bringup.rpmh_mask & required) != required) return;
    QcomCamRpmhRes supply{};
    if (!qcom_cam_cmd_db_find(db, SM8550_CAM_SZ_CMD_DB, "ldom7", &supply) ||
        (supply.addr & 0xffff000fu) != 0x40000u) return; // aligned VRM slave
    const char *shared[] = { "bobb2", "ldob4", "ldom1", "ldom2", "ldom3", "ldom4", "ldom5" };
    for (const auto name : shared) {
        QcomCamRpmhRes other{};
        if (!qcom_cam_cmd_db_find(db, SM8550_CAM_SZ_CMD_DB, name, &other) ||
            (other.addr & ~15u) == supply.addr) return;
    }
    actuatorRail = supply.addr;
}

struct LensBus {
    bool setSupply() const
    {
        return actuatorRail && qcom_cam_rpmh_send_tcs(&gCam.pipe.ops, kDefaultTcsIdx, actuatorRail + 8u, 7u) &&
               qcom_cam_rpmh_send_tcs(&gCam.pipe.ops, kDefaultTcsIdx, actuatorRail, 2856u);
    }
    bool enable(bool on) const
    {
        return actuatorRail && qcom_cam_rpmh_send_tcs(&gCam.pipe.ops, kDefaultTcsIdx,
                                                       actuatorRail + 4u, unsigned(on));
    }
    bool read(uint8_t reg, uint8_t *data, uint32_t count) const
    {
        return !qcom_cam_cci_read_reg(&gCam.pipe.ops, QCOM_CAM_REG_CCI0, 1, 0x0c, reg, 1, data, count);
    }
    bool write(const uint8_t *msg, uint32_t size) const
    {
        return !qcom_cam_cci_write(&gCam.pipe.ops, QCOM_CAM_REG_CCI0, 1, 0x0c, msg, size);
    }
    void sleep(unsigned ms) const { IOSleep(ms); }
};

// Reject only a completely untouched, zero-filled DMA slot. A genuine
// dark scene still has RAW10 black level and remains a valid picture.
static bool hasRaw(const uint8_t *raw, size_t bytes)
{
    if (!raw) return false;
    for (size_t i = 0; i < bytes; ++i) if (raw[i]) return true;
    return false;
}

static int copyFresh(uint32_t index, uint8_t *out, uint32_t width, uint32_t height, uint32_t &sequence)
{
    IOLockLock(gCam.lock);
    const auto &stream = gCam.pipe.streams[index];
    const auto *desc = qcom_cam_sensor_desc(stream.sensor_id);
    sequence = __atomic_load_n(&gCam.frameSeq[index], __ATOMIC_ACQUIRE);
    // Snapshot the slot once. The ISR can change ready_buf between cache
    // invalidation and conversion, and the two must address the same slot.
    const uint32_t slot = __atomic_load_n(&stream.ready_buf, __ATOMIC_ACQUIRE) & 1u;
    const auto *raw = stream.dma_va[slot];
    // The CSID interrupt runs outside the bridge lock. An IRQ can return the
    // previous slot to VFE before publishing the incremented frame counter.
    const auto stable = [&] {
        return !__atomic_load_n(&irqUsers, __ATOMIC_ACQUIRE) &&
               __atomic_load_n(&gCam.frameSeq[index], __ATOMIC_ACQUIRE) == sequence &&
               (__atomic_load_n(&stream.ready_buf, __ATOMIC_ACQUIRE) & 1u) == slot &&
               __atomic_load_n(&stream.streaming, __ATOMIC_ACQUIRE);
    };
    int result = -2;
    if (desc && raw && desc->raw_bytes <= stream.dma_bytes &&
        stable()) {
        dcacheInval(raw, desc->raw_bytes);
        if (stable() && hasRaw(raw, desc->raw_bytes)) {
            result = qcom_cam_debayer_raw10_to_yuy2(raw, desc->raw_width, desc->raw_height,
                                                     desc->raw_stride, desc->bayer_fmt, out, width, height);
            __atomic_thread_fence(__ATOMIC_SEQ_CST);
            if (!stable()) {
                memset(out, 0, sheng_uvc::kFrameBytes);
                result = -2;
            }
        }
    }
    IOLockUnlock(gCam.lock);
    return result;
}
} // namespace shengcam

extern "C" unsigned sheng_camera_focus_status(void)
{
    return __atomic_load_n(&shengcam::afStatus, __ATOMIC_ACQUIRE);
}

extern "C" int sheng_camera_grab(uint32_t index, uint8_t *out, uint32_t *sequence, uint32_t timeoutMs)
{
    if (!gCam.initialized || index >= QCOM_CAM_ACTIVE_STREAMS || !out || !sequence ||
        !__atomic_load_n(&gCam.pipe.streams[index].streaming, __ATOMIC_ACQUIRE)) return -1;
    auto *counter = &gCam.frameSeq[index];
    if (__atomic_load_n(counter, __ATOMIC_ACQUIRE) == *sequence && timeoutMs) {
        event_t event = reinterpret_cast<event_t>(const_cast<uint32_t *>(counter));
        (void)assert_wait_timeout(event, THREAD_UNINT, timeoutMs, 1000000u);
        if (__atomic_load_n(counter, __ATOMIC_ACQUIRE) != *sequence)
            (void)thread_wakeup_thread(event, current_thread());
        (void)thread_block(THREAD_CONTINUE_NULL);
    }
    if (__atomic_load_n(counter, __ATOMIC_ACQUIRE) == *sequence) return 0;
    const int rc = shengcam::copyFresh(index, out, sheng_uvc::kFrameWidth, sheng_uvc::kFrameHeight, *sequence);
    return rc ? rc : 1;
}

extern "C" int sheng_camera_available(uint32_t index)
{
    if (!gCam.initialized || index >= QCOM_CAM_ACTIVE_STREAMS || !gCam.irqAttached[index]) return 0;
    const auto &stream = gCam.pipe.streams[index];
    const auto *desc = qcom_cam_sensor_desc(stream.sensor_id);
    return desc && stream.probed && !stream.probe_err && stream.chip_id == desc->expected_chip_id;
}

extern "C" int sheng_camera_open(uint32_t index, uint32_t *sequence)
{
    using namespace shengcam;
    if (!sequence || !sheng_camera_available(index) || !sheng_camera_awake()) return -1;
    const auto &stream = gCam.pipe.streams[index];
    *sequence = __atomic_load_n(&gCam.frameSeq[index], __ATOMIC_ACQUIRE);
    __atomic_store_n(&irqUsers, 0u, __ATOMIC_RELEASE);
    const int rc = qcom_camera_start(index);
    if (rc) return rc;
    if (!stream.sensor_wr_ok || stream.sensor_wr_err) return -6;
    lens = {};
    search = {};
    status(index == sheng_uvc::kCamRear && sheng_camera_af_enabled() ?
           (actuatorRail ? Waiting : Fault) : Off);
    return 0;
}

extern "C" void sheng_camera_focus_frame(const uint8_t *yuy2, uint64_t ns)
{
    using namespace shengcam;
    if (!yuy2 || !sheng_camera_af_enabled() || !actuatorRail || lens.failed ||
        !gCam.initialized || !sheng_camera_awake()) return;
    IOLockLock(gCam.lock);
    const auto &rear = gCam.pipe.streams[0];
    if (rear.probed && rear.chip_id == 0x38e1u && rear.sensor_id == QCOM_CAM_REAR_MAIN &&
        __atomic_load_n(&rear.streaming, __ATOMIC_ACQUIRE) && gCam.pipe.shared_dma_owner == 1u) {
        LensBus bus;
        if (lens.position == search.goal && ns >= search.sampleAfter)
            search.sample(contrast(yuy2), lens.position, ns);
        if (lens.position != search.goal) {
            if ((!lens.configured && !lens.start(bus)) || !lens.move(bus, search.goal)) {
                lens.failed = true;
                (void)lens.off(bus);
            } else search.moved(ns);
        }
        status(lens.failed ? Fault : search.state);
    }
    IOLockUnlock(gCam.lock);
}

extern "C" int sheng_camera_park(void)
{
    using namespace shengcam;
    if (!gCam.initialized) return 0;
    __atomic_fetch_or(&irqUsers, IrqClosed, __ATOMIC_ACQ_REL);
    for (unsigned i = 0; __atomic_load_n(&irqUsers, __ATOMIC_ACQUIRE) != IrqClosed; ++i) {
        if (i >= 50u) return 0; // retain gate, no MMIO or DMA recycling under a live ISR
        IOSleep(1);
    }
    IOLockLock(gCam.lock);
    qcom_cam_pipeline_idle(&gCam.pipe);
    // Early SMMU/VFE start errors clear streaming before pipeline_stop,
    // leaving a reservation in the shared pool. Release it only after idle.
    for (auto &stream : gCam.pipe.streams) {
        if (stream.dma_shared && !__atomic_load_n(&stream.streaming, __ATOMIC_ACQUIRE)) {
            stream.dma_va[0] = stream.dma_va[1] = nullptr;
            stream.dma_pa[0] = stream.dma_pa[1] = 0;
            stream.dma_bytes = stream.dma_shared = 0;
        }
    }
    gCam.pipe.shared_dma_owner = 0;
    LensBus bus;
    const bool off = lens.off(bus);
    if (lens.failed) status(Fault);
    else if (sheng_camera_focus_status() != Fault) status(Off);
    search = {};
    const bool idle = parked();
    if (!idle) {
        gCam.pipe.sensors_awake = 1;
    } else {
        // Retain the wired pool, not the last user's sensor data. The ISP
        // and both DMA producers are stopped before clearing cache lines.
        for (const auto &dma : gCam.sharedDma) if (dma.va && dma.bytes) {
            memset(dma.va, 0, dma.bytes);
            dcacheCleanInv(dma.va, dma.bytes);
        }
    }
    syncStats();
    IOLockUnlock(gCam.lock);
    return idle && off;
}
