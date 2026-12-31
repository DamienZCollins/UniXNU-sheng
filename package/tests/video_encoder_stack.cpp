// SPDX-License-Identifier: GPL-2.0-only
// The same call-site substitution used by the board for VtParavirt.cpp.
#include <functional>
#include <atomic>
#include <cstdint>
#include <cstddef>
struct GuestHarness;
static void testSheng(GuestHarness &g);
#ifdef QCOM_IRIS_ENABLE_ENCODER
static bool disableHevc, stallFirmware;
static std::atomic<bool> failSync;
static std::atomic<size_t> failSize;
static std::atomic<uint32_t> rcMode, rcWrites, peakRate, holdFinish;
bool failVideoAlloc(size_t n) { return n && failSize.compare_exchange_strong(n, 0); }
#define vt_host_client_open sheng_vt_host_client_open
#endif
#define main runIrisModel
#include "vthost_host.cpp"
#undef main
#include "ShengVideoEncoder.h"

extern "C" int vt_paravirt_attach(void) { return 0; }
extern "C" volatile struct sheng_video_encoder_stats sheng_video_encoder;

struct Wire {
    GuestHarness &g;
    uint8_t uuid[16] = {0x75, 0x23};
    using Body = std::function<void(Writer &)>;

    GuestMsg send(uint32_t type, int expected = 0, Body body = {}, uint32_t sid = 0,
                  uint32_t key = 0, uint32_t format = 0, const uint8_t *bytes = nullptr, size_t size = 0) {
        std::vector<uint8_t> raw(2048);
        Writer w(raw.data(), uint32_t(raw.size()));
        const uint64_t id = g.nextReq++;
        w.header(type, FlagRequest, uuid, id);
        if (body) body(w);
        CHECK(w.ok());
        raw.resize(w.size());
        if (key) appendRawPara(raw, key, format, bytes, uint32_t(size));
        CHECK(!vt_host_message(g.host, raw.data(), uint32_t(raw.size()), sid ? &sid : nullptr, sid ? 1 : 0));
#ifdef QCOM_IRIS_ENABLE_ENCODER
        if (type == cc("dfrm") || type == cc("efrm")) holdFinish = 0;
#endif
        auto reply = g.waitReply(type, id);
        int32_t error;
        CHECK(paramS32(reply.raw.data(), uint32_t(reply.raw.size()), cc(",err"), error) && error == expected);
        return reply;
    }
    void create(uint32_t codec, bool encoder) {
        g.resetStats();
        send(encoder ? cc("+enc") : cc("+dec"), 0, [&](Writer &w) { w.s32(cc(",cod"), int32_t(codec)); });
    }
    void close(bool encoder) {
        send(encoder ? cc("einv") : cc("dinv"));
        g.sendSimple(encoder ? cc("-enc") : cc("-dec"), uuid);
        destroyAllSurfaces();
        CHECK(gIovaMap.empty());
    }
};

static void savePlist(const GuestMsg &response, uint32_t key, const char *name) {
    Param p;
    CHECK(param(response.raw.data(), uint32_t(response.raw.size()), key, p) && p.type == cc("=pls"));
    FILE *f = fopen(name, "wb");
    CHECK(f && fwrite(p.value, 1, p.size, f) == p.size && !fclose(f));
}

static uint32_t decoderId() {
    IOLockLock(&gDeviceLock);
    CHECK(gFwSessions.size() <= 1);
    const uint32_t id = gFwSessions.empty() ? 0 : gFwSessions.begin()->first;
    IOLockUnlock(&gDeviceLock);
    return id;
}

static void awaitClose() {
    for (unsigned i = 0; i < 600 && decoderId(); ++i) IOSleep(5);
    CHECK(!decoderId());
}

static void pauseResume(GuestHarness &g) {
    Wire wire{g};
    gNextDecBitDepth = (8u << 16) | 8;
    gNextEmitNoshowOnce = false;
    g.poolFormat = cc("420v");
    g.poolWidth = 640;
    g.poolHeight = 480;
    wire.create(cc("avc1"), false);
    std::vector<uint8_t> avcc = {1, 100, 0, 40, 255, 225, 0, sizeof kH264Sps};
    avcc.insert(avcc.end(), kH264Sps, kH264Sps + sizeof kH264Sps);
    avcc.insert(avcc.end(), {1, 0, sizeof kH264Pps});
    avcc.insert(avcc.end(), kH264Pps, kH264Pps + sizeof kH264Pps);
    const auto desc = makeImageDesc(cc("avc1"), 640, 480, cc("avcC"), avcc.data(), uint32_t(avcc.size()));
    wire.send(cc("dsta"), 0, {}, 0, cc(",fds"), cc("=fds"), desc.data(), desc.size());
    auto frame = [&](unsigned number, bool key) {
        std::vector<uint8_t> data(4);
        put32(data.data(), key ? sizeof kH264Idr : sizeof kH264NonIdr);
        if (key) data.insert(data.end(), kH264Idr, kH264Idr + sizeof kH264Idr);
        else data.insert(data.end(), kH264NonIdr, kH264NonIdr + sizeof kH264NonIdr);
        auto sample = makeSampleBuf(data.data(), uint32_t(data.size()));
        wire.send(cc("dfrm"), 0, [&](Writer &w) { w.s64(cc(",frm"), number); w.s32(cc(",dfl"), 1); },
                  0, cc(",sbf"), cc("=sbf"), sample.data(), sample.size());
        g.waitCondition([&] { return g.demtCount >= number; });
#ifdef QCOM_IRIS_ENABLE_ENCODER
        if (number == 1) holdFinish = cc("dfin");
#endif
        wire.send(cc("dfin"));
    };
#ifdef QCOM_IRIS_ENABLE_ENCODER
    frame(0, false);  // A new decoder cannot reconstruct a P frame.
    g.waitCondition([&] { return g.demtDropCount == 1; });
    frame(1, true);
    const uint32_t first = decoderId();
    CHECK(first);
    for (unsigned i = 2; i <= 20; ++i) {
        frame(i, false);
        CHECK(decoderId() == first);
    }
    IOSleep(1100);  // The 16-frame replay window cannot recover this GOP.
    CHECK(decoderId() == first);
    frame(21, false);
    frame(22, true);
    awaitClose();
    wire.send(cc("dfin"));  // A finish after the worker closes must still complete.
    frame(23, false);
    CHECK(decoderId() && decoderId() != first && g.demtCount == 23 && g.demtDropCount == 1);
    puts("PASS one decoder across 21 per-frame finishes and >1s pause, sync gate and idle replay");
#else
    for (unsigned i = 1; i <= 3; ++i) {
        frame(i, true);
        awaitClose();
    }
    CHECK(g.demtCount == 3 && !g.demtDropCount);
    puts("PASS pinned decoder-only control closes after each of three finishes");
#endif
    wire.close(false);
}

#ifdef QCOM_IRIS_ENABLE_ENCODER
static void capabilities(GuestHarness &g) {
    Wire wire{g};
    auto ask = [&](uint32_t codec, int expected) {
        return wire.send(cc("dcap"), expected, [&](Writer &w) { w.s32(cc(",cod"), int32_t(codec)); });
    };
    wire.send(cc("dcap"), -12900);
    ask(cc("avc1"), -12900);
    auto response = ask(cc("hvc1"), disableHevc ? -12900 : 0);
    if (!disableHevc) savePlist(response, cc(",dca"), "dcap.plist");
    else {
        Param p;
        CHECK(!param(response.raw.data(), uint32_t(response.raw.size()), cc(",dca"), p));
        puts("PASS vt-hevc=0 suppresses HEVC capabilities");
    }
}

static void realtime(GuestHarness &g, uint32_t codec) {
    Wire wire{g};
    wire.create(codec, true);
    savePlist(wire.send(cc("esup")), cc(",sup"), "esup.plist");
    auto realtimeEnabled = [&]() {
        auto reply = wire.send(cc("ecop"), 0, [](Writer &w) {
            Plist p; w.plist(cc(",key"), p, p.string("RealTime"));
        });
        Param value;
        CHECK(param(reply.raw.data(), uint32_t(reply.raw.size()), cc(",val"), value));
        CHECK(value.size >= 41 && (value.value[8] == 8 || value.value[8] == 9));
        return value.value[8] == 9;
    };
    CHECK(!realtimeEnabled());
    // Binary plist doubles must represent whole values. A malformed input
    // cannot partially enable the queue limit.
    Plist bad;
    uint8_t encoded[128];
    const uint32_t length = bad.write(bad.integer(1), encoded, sizeof encoded);
    CHECK(length > 17);
    encoded[8] = 0x23;
    for (uint64_t bits : {0x3ff8000000000000ULL, 1ULL, 0x7ff0000000000000ULL, 0x7ff8000000000000ULL}) {
        put64(encoded + 9, bits);
        wire.send(cc("eset"), -12902, [](Writer &w) {
            Plist p; w.plist(cc(",key"), p, p.string("RealTime"));
        }, 0, cc(",val"), cc("=pls"), encoded, length);
    }
    CHECK(!realtimeEnabled());
    wire.send(cc("emul"), -12902, {}, 0, cc(",pro"), cc("=pls"), encoded, 15);
    wire.send(cc("eset"), -12900, [](Writer &w) {
        Plist k, v;
        w.plist(cc(",key"), k, k.string("UseLongTermReference"));
        w.plist(cc(",val"), v, v.boolean(true));
    });
    for (bool duplicate : {true, false}) {
        wire.send(cc("emul"), duplicate ? -12902 : 0, [&](Writer &w) {
            Plist p;
            const int keys[] = {p.string("RealTime"), p.string(duplicate ? "RealTime" : "ExpectedFrameRate"),
                                p.string("ConstantBitRate"), p.string("AllowFrameReordering")};
            const int vals[] = {p.boolean(true), p.integer(duplicate ? 0 : 60), p.integer(6000000), p.boolean(false)};
            w.plist(cc(",pro"), p, p.dict(keys, vals, 4));
        });
        CHECK(realtimeEnabled() == !duplicate);
    }
    // A native CFNumber frame rate can be fractional. The HFI input uses
    // the nearest whole fps while the sample timestamps retain their scale.
    put64(encoded + 9, 0x404df851eb851eb8ULL);  // 59.94
    wire.send(cc("eset"), 0, [](Writer &w) {
        Plist p; w.plist(cc(",key"), p, p.string("ExpectedFrameRate"));
    }, 0, cc(",val"), cc("=pls"), encoded, length);
    rcMode = UINT32_MAX;
    rcWrites = peakRate = 0;
    uint8_t size[8];
    put32(size, 1280); put32(size + 4, 720);
    wire.send(cc("esta"), 0, {}, 0, cc(",vdi"), cc("=dat"), size, sizeof size);
    wire.send(cc("eset"), -12902, [](Writer &w) {
        Plist k, v;
        w.plist(cc(",key"), k, k.string("ConstantBitRate"));
        w.plist(cc(",val"), v, v.integer(7000000));
    });
    for (unsigned i = 0; i < 5; ++i) createSurface(800 + i, i == 4 ? cc("420f") : cc("420v"), 1280, 720);
    auto frame = [&](int64_t number, int expected, bool key = false, bool invalid = false) {
        uint8_t pts[24] = {};
        put64(pts, uint64_t(number)); put32(pts + 8, 60); put32(pts + 12, 1);
        wire.send(cc("efrm"), expected, [&](Writer &w) {
            w.s64(cc(",frm"), number);
            uint8_t uuid[16] = {};
            put64(uuid, uint64_t(number));
            w.uuid(cc(",uui"), uuid);
            if (key) {
                Plist p;
                const int keys[] = {p.string("EncoderForceKeyframe"), p.string("ForceKeyFrame")};
                const int vals[] = {p.boolean(true), p.boolean(false)};
                w.plist(cc(",fpr"), p, p.dict(keys, vals, invalid ? 2 : 1));
            }
        }, number >= 60 && number <= 80 ? 804 : 800 + (uint32_t(number) & 3), cc(",pts"), cc("=dat"), pts, sizeof pts);
    };
    { std::lock_guard<std::mutex> guard(gFwCmdMu); stallFirmware = true; }
    for (int i = 1; i <= 4; ++i) frame(i, 0);
    frame(2, -12902);  // Duplicate frame identifier.
    frame(5, -12911);  // RealTime caps outstanding work at four.
    frame(5, -12902, true, true);
    frame(INT64_MIN, -12902);
    { std::lock_guard<std::mutex> guard(gFwCmdMu); stallFirmware = false; }
    gFwCmdCv.notify_all();
    g.waitCondition([&] { return g.eemtCount == 4; });
    CHECK(rcMode == HFI_RC_CBR_CFR && peakRate == 6000000 && rcWrites > 0);
    const unsigned startupWrites = rcWrites;
    for (unsigned i = 5; i <= 120; ++i) {
        frame(i, 0, i == 40);
        g.waitCondition([&] { return g.eemtCount == i; });
        CHECK(!g.lastEemtErr && !g.lastEemtSbuf.empty());
        CHECK(containsBytes(g.lastEemtSbuf, reinterpret_cast<const uint8_t *>("NotSync"), 7) == (i != 40));
        if (i == 45) {
            holdFinish = cc("ecfr");
            wire.send(cc("ecfr"));
        }
    }
    {
        std::lock_guard<std::mutex> guard(g.mu);
        int64_t expected = 0;
        for (const auto &msg : g.received) {
            if (msg.h.type != cc("Eemt") || msg.h.flags != FlagHostRequest) continue;
            int64_t number, pts;
            uint32_t scale;
            Param sample;
            Atom sbuf, timing;
            CHECK(paramS64(msg.raw.data(), uint32_t(msg.raw.size()), cc(",frm"), number) && number == ++expected);
            CHECK(param(msg.raw.data(), uint32_t(msg.raw.size()), cc(",sbf"), sample));
            CHECK(find(sample.value, sample.size, cc("sbuf"), sbuf));
            CHECK(find(sbuf.body, sbuf.size, cc("stia"), timing) && timing.size == 72);
            memcpy(&pts, timing.body + 24, 8);
            memcpy(&scale, timing.body + 32, 4);
            CHECK(pts == number && scale == 60);
        }
        CHECK(expected == 120);
    }
    IOLockLock(&gDeviceLock);
    CHECK(gFwSessions.size() == 1);
    const FwSession &fw = gFwSessions.begin()->second;
    CHECK(fw.encodedFrames == 120 && fw.syncFrameRequests == 1 && !fw.sawMaxBFrames);
    CHECK(fw.sawFrameRate == (60u << 16) && fw.sawBitrate == 6000000 && rcWrites == startupWrites);
    CHECK(fw.signalColorInfoCount == 3);
    IOLockUnlock(&gDeviceLock);
    failSync = true;
    frame(121, 0, true);
    g.waitCondition([&] { return g.eemtCount == 121; });
    CHECK(!failSync && g.lastEemtErr == -12911 && g.lastEemtSbuf.empty());
    for (unsigned i = 122; i <= 123; ++i) {
        failSize = i == 122 ? 77 : 16384;  // AVCC conversion and guest message.
        frame(i, 0);
        g.waitCondition([&] { return g.eemtCount == i; });
        CHECK(!failSize && g.lastEemtErr == -12912 && g.lastEemtSbuf.empty());
    }
    frame(124, 0);
    g.waitCondition([&] { return g.eemtCount == 124; });
    CHECK(!g.lastEemtErr && !g.lastEemtSbuf.empty());
    wire.send(cc("efin"));
    wire.close(true);
    printf("PASS %s 120 frames, four in flight, CBR/60, one explicit IDR, two range changes, control failure and OOM recovery\n",
           codec == cc("avc1") ? "H.264" : "HEVC");
}
#endif

static void testSheng(GuestHarness &g) {
    pauseResume(g);
#ifdef QCOM_IRIS_ENABLE_ENCODER
    const volatile auto &s = sheng_video_encoder;
    // H.264 (58), HEVC (4), and one concurrent frame. Each codec also
    // deliberately submits an unsupported 10-bit surface and expects -12902.
    CHECK(s.starts == 3 && s.accepted == 63 && s.queued == 63 && s.errors == 2 && !s.dropped);
    printf("PASS sheng encoder counts: starts=%u accepted=%u queued=%u expected_errors=%u dropped=%u\n",
           s.starts, s.accepted, s.queued, s.errors, s.dropped);
    capabilities(g);
    realtime(g, cc("avc1"));
    realtime(g, cc("hvc1"));
    CHECK(s.starts == 5 && s.accepted == 311 && s.queued == 305 && s.errors == 10 && s.dropped == 6);
    puts("PASS five sessions, 311 accepted, 305 queued, ten expected rejections and six injected drops");
#else
    Wire wire{g};
    CHECK(iris_media_devices() == 1 && iris_media_is_up(IrisMediaDecoder));
    savePlist(g.waitReply(cc("encs"), g.sendSimple(cc("encs"), wire.uuid)), cc(",enc"), "encs.plist");
    wire.create(cc("avc1"), true);
    wire.send(cc("esta"), -12906);
    wire.send(cc("efrm"), -12903);
    wire.close(true);
    puts("PASS default has one decoder device and refuses encoder start and frames");
#endif
}

int main(int argc, char **argv) {
#ifdef QCOM_IRIS_ENABLE_ENCODER
    if (argc == 2 && !strcmp(argv[1], "--no-hevc")) {
        disableHevc = true;
        GuestHarness g;
        g.host = vt_host_client_open(&g, GuestHarness::onHostSend, current_task(), proc_selfpid());
        capabilities(g);
        vt_host_client_close(g.host);
        return 0;
    }
#endif
    return runIrisModel();
}
