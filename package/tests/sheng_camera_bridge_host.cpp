// SPDX-License-Identifier: BSD-2-Clause-Patent
// Use the staged bridge and the submodule's fake memory/IRQ implementation.
#include <QcomCameraDarwin.cpp>
#define main qcom_camera_baseline
#include <cam_darwin_host.cpp>
#undef main
#include <vector>

static bool optIn;
extern "C" int sheng_camera_af_enabled(void) { return optIn; }
extern "C" int sheng_camera_awake(void) { return 1; }

static unsigned votes;
static uint32_t lensAddr, lensReg, moves;
static uint8_t lensRegisters[8] = {0, 0, 1, 2, 0, 0, 1, 0};
static unsigned transactions, nackBudget, nackFrom = 4;
static bool nack;

static void writeSensor(void *ctx, uint32_t region, uint32_t off, uint32_t word)
{
    if (region == QCOM_CAM_REG_CCI0 && off == CCI2_QUEUE_START && word == 4) {
        // The first three rear writes precede the large init table.
        nack = ++transactions >= nackFrom && nackBudget;
        if (nack) --nackBudget;
    }
    mmioWr32(ctx, region, off, word);
}

static uint32_t readSensor(void *ctx, uint32_t region, uint32_t off)
{
    if (nack && region == QCOM_CAM_REG_CCI0 && off == CCI2_IRQ_STATUS_0) return CCI2_IRQ_M1_Q0_NACK_ERR;
    return mmioRd32(ctx, region, off);
}

static int vote(void *, uint32_t addr, uint32_t data)
{
    const unsigned offsets[] = {8, 0, 4, 4};
    const unsigned values[] = {7, 2856, 1, 0};
    assert(votes < 4 && addr == 0x45700 + offsets[votes] && data == values[votes]);
    ++votes;
    return 1;
}

static uint32_t readMock(void *ctx, uint32_t region, uint32_t off)
{
    if (region == QCOM_CAM_REG_CCI0 && off == CCI2_READ_DATA(1) && lensAddr == 0x0c) {
        return (uint32_t(lensRegisters[lensReg]) << 8) |
               (lensReg == 3 ? uint32_t(lensRegisters[4]) << 16 : 0u);
    }
    return mmioRd32(ctx, region, off);
}

static void writeMock(void *ctx, uint32_t region, uint32_t off, uint32_t word)
{
    if (region == QCOM_CAM_REG_CCI0 && off == CCI2_Q_LOAD_DATA(1, 0)) {
        if ((word & 15u) == CCI2_OP_SET_PARAM) lensAddr = (word >> 4) & 127u;
        if ((word & 15u) == CCI2_OP_WRITE && lensAddr == 0x0c) {
            assert(votes == 3);
            const unsigned count = (word >> 4) & 15u;
            lensReg = (word >> 8) & 255u;
            assert(lensReg == 2 || lensReg == 3 || lensReg == 6 || lensReg == 7);
            if (count > 1) {
                assert(count == (lensReg == 3 ? 3u : 2u));
                lensRegisters[lensReg] = uint8_t(word >> 16);
                if (lensReg == 3) { lensRegisters[4] = uint8_t(word >> 24); ++moves; }
            }
        }
    }
    mmioWr32(ctx, region, off, word);
}

static void setChip(uint64_t addr, uint32_t id)
{
    *regWord(addr, CCI2_READ_BUF_LEVEL(1)) = 1;
    *regWord(addr, CCI2_READ_DATA(1)) = id;
}

static void frame(unsigned index)
{
    const auto base = index ? SM8550_CAM_PA_CSID_LITE1 : SM8550_CAM_PA_CSID_LITE0;
    const auto irq = index ? 408u : 637u;
    *regWord(base, CSID780_BUF_DONE_IRQ_STATUS) = CSID780_LITE_BUF_DONE_RDI(0u);
    gIrqHandlers[irq](gIrqCtx[irq]);
}

#ifdef SHENG_INJECT_DMA
static unsigned interruptCam = UINT32_MAX;
extern "C" void rotateDmaDuringConversion(void)
{
    if (interruptCam == UINT32_MAX) return;
    const unsigned index=interruptCam;
    interruptCam=UINT32_MAX;
    auto &s=gCam.pipe.streams[index];
    unsigned old=s.ready_buf & 1u;
    frame(index);
    assert(s.active_buf == old && s.dma_va[old]);
    memset(s.dma_va[old],172,s.dma_bytes);
}
#endif

int main()
{
    initHardwareMocks();
    setChip(SM8550_CAM_PA_CCI0, 0x00e13800u);
    setChip(SM8550_CAM_PA_CCI1, 0x44325600u);
    auto *db = findOrAllocRegion(SM8550_CAM_PA_CMD_DB, SM8550_CAM_SZ_CMD_DB);
    auto *entry = db + 144u + 24u * db[14];
    memcpy(entry, "ldom7", 5);
    putLe16(db + 14, uint16_t(db[14] + 1u));
    putLe32(entry + 16, 0x45700u);
    assert(qcom_camera_probe() == 0 && shengcam::parked());
    assert(sheng_camera_available(0) && sheng_camera_available(1) && !sheng_camera_available(2));
    assert(gCam.pipe.streams[0].probed && gCam.pipe.streams[1].probed);
    assert(!shengcam::actuatorRail);
    optIn = true;
    putLe32(entry + 16, 0x35700u);
    shengcam::findSupply(db);
    assert(!shengcam::actuatorRail);
    putLe32(entry + 16, 0x45700u);
    shengcam::findSupply(db);
    assert(shengcam::actuatorRail == 0x45700u);
    std::vector<uint8_t> pixels(sheng_uvc::kFrameBytes, 0xa5);
    uint32_t sequence = 0;

    gCam.irqAttached[1] = false;
    assert(!sheng_camera_available(1) && sheng_camera_open(1, &sequence) < 0);
    gCam.irqAttached[1] = true;
    ++gCam.pipe.streams[1].chip_id;
    assert(sheng_camera_open(1, &sequence) < 0);
    --gCam.pipe.streams[1].chip_id;
    // A failed start must not leave ownership behind and poison a switch.
    auto savedLock = gCam.pipe.ops.smmu_lock;
    gCam.pipe.ops.smmu_lock = [](void *) { return 0; };
    assert(sheng_camera_open(0, &sequence) < 0 && gCam.pipe.shared_dma_owner == 1u);
    assert(sheng_camera_park() && !gCam.pipe.shared_dma_owner && shengcam::parked());
    gCam.pipe.ops.smmu_lock = savedLock;

    // A recovered table write remains usable. A missing device fails fast
    // and frees the pool without attempting an entire table of dead writes.
    const auto originalOps = gCam.pipe.ops;
    gCam.pipe.ops.rd32 = readSensor;
    gCam.pipe.ops.wr32 = writeSensor;
    nackBudget = 1;
    assert(!sheng_camera_open(0, &sequence) && !nackBudget && !gCam.pipe.streams[0].sensor_wr_err);
    assert(sheng_camera_park());
    transactions = 0;
    nackBudget = 30;
    assert(sheng_camera_open(0, &sequence) < 0 && transactions <= 7 && gCam.pipe.streams[0].sensor_wr_err);
    assert(sheng_camera_park() && !gCam.pipe.shared_dma_owner);
    for (nackFrom=1; nackFrom<=3; ++nackFrom) {
        nack=false; transactions=0; nackBudget=1;
        assert(sheng_camera_open(0,&sequence)<0 && !nackBudget && gCam.pipe.streams[0].sensor_wr_err);
        assert(sheng_camera_park() && !gCam.pipe.shared_dma_owner);
    }
    gCam.pipe.ops = originalOps;

    for (unsigned index : {1u, 0u, 1u}) {
        const auto previous = __atomic_load_n(&gCam.frameSeq[index], __ATOMIC_ACQUIRE);
        assert(sheng_camera_open(index, &sequence) == 0);
        assert(sequence == previous && !shengcam::parked());
        assert(sheng_camera_grab(index, pixels.data(), &sequence, 50) == 0);
        frame(index);
        assert(sheng_camera_grab(index, pixels.data(), &sequence, 50) < 0);
        assert(sequence == previous + 1u);
        // Legitimately dark RAW10 includes the sensor black offset.
        memset(gCam.sharedDma[1].va, 16, gCam.sharedDma[1].bytes);
        frame(index);
        assert(sheng_camera_grab(index, pixels.data(), &sequence, 50) == 1);
        assert(pixels[0] == 16 && pixels[1] == 128 && pixels[2] == 16 && pixels[3] == 128);
        assert(sheng_camera_grab(index, pixels.data(), &sequence, 50) == 0);
        assert(sequence == previous + 2u);
#ifdef SHENG_INJECT_DMA
        memset(gCam.sharedDma[0].va,16,gCam.sharedDma[0].bytes);
        frame(index);
        interruptCam=index;
        assert(sheng_camera_grab(index,pixels.data(),&sequence,50)<0 && interruptCam==UINT32_MAX);
        assert(sequence == previous + 3u && !shengcam::hasRaw(pixels.data(),pixels.size()));
        assert(sheng_camera_grab(index,pixels.data(),&sequence,50)==1 && sequence==previous+4u);
#endif
        for (unsigned x = 0; x < sheng_uvc::kFrameBytes; x += 2)
            pixels[x] = (x / 16u) & 1u ? 50 : 180;
        auto savedOps = gCam.pipe.ops;
        gCam.pipe.ops.rpmh_send = vote;
        gCam.pipe.ops.rd32 = readMock;
        gCam.pipe.ops.wr32 = writeMock;
        const unsigned before = votes;
        optIn = false;
        for (unsigned i = 0; i < 10; ++i) sheng_camera_focus_frame(pixels.data(), i * 34000000ull);
        assert(votes == before);
        optIn = true;
        for (unsigned i = 0; i < 10; ++i) sheng_camera_focus_frame(pixels.data(), i * 34000000ull);
        if (index) assert(votes == before && sheng_camera_focus_status() == shengcam::Off);
        else {
            assert(votes == 3 && moves && sheng_camera_focus_status() == shengcam::Coarse);
            assert(lensRegisters[6] == 0x40 && lensRegisters[7] == 0x6a);
        }
        assert(sheng_camera_park() && shengcam::parked() && gCam.pipe.shared_dma_owner == 0);
        assert(!shengcam::hasRaw(gCam.sharedDma[1].va, gCam.sharedDma[1].bytes));
        if (!index) assert(votes == 4 && lensRegisters[2] == 1 && lensRegisters[3] == 2 && lensRegisters[4] == 0);
        gCam.pipe.ops = savedOps;
        frame(index);
        assert(__atomic_load_n(&gCam.frameSeq[index], __ATOMIC_ACQUIRE) == sequence);
    }
    uint8_t out = 0;
    *regWord(SM8550_CAM_PA_CCI0, CCI2_READ_BUF_LEVEL(1)) = UINT32_MAX;
    assert(qcom_cam_cci_read(&gCam.pipe.ops, QCOM_CAM_REG_CCI0, 1, 0x0c, &out, 1) == CCI2_ERR_SHORT_READ);
    assert(gCam.lock->depth == 0 && gSmmuLockCnt == gSmmuUnlockCnt);
    qcom_camera_shutdown();
    assert(gDmaAllocs == gDmaFrees && gLockAllocs == gLockFrees);
    for (int i = 0; i < gRegionCnt; ++i) free(gRegions[i].buf);
    puts("PASS sheng bridge mock CCI0/1, L7M, DMA, IRQ, no stale frames and safe park");
}
