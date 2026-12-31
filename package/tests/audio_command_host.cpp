// SPDX-License-Identifier: BSD-2-Clause-Patent
// Real AudioProbe functions with a deterministic clock, GLINK peer and locks.
#include <cstdint>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include "ShengGpr.h"
#include "ShengAudioReach.h"

static unsigned checks;
#define CHECK(v) do { ++checks; if (!(v)) { std::fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #v); std::exit(1); } } while (0)
constexpr uint32_t kMessage = GPR_MAX_PACKET, kRing = 16, kPort = 0x2001;
constexpr int kMillisecondScale = 1, THREAD_UNINT = 0;
static uint64_t clockMs;
static uint64_t nowMs() { return clockMs++; }
static void IOSimpleLockLock(void *) {}
static void IOSimpleLockUnlock(void *) {}
static void IOLockLock(void *) {}
static void IOLockUnlock(void *) {}
static void IOLockWakeup(void *, void *, bool) {}
static void clock_interval_to_deadline(uint32_t ms, int, uint64_t *deadline) { *deadline = clockMs + ms; }
static void IOLockSleepDeadline(void *, void *, uint64_t deadline, int) { clockMs = deadline; }
static struct {
    void *lock, *ringLock, *channel;
    struct RingSlot { uint32_t length; uint8_t data[kMessage]; };
    RingSlot ringStorage[kRing];
    RingSlot *ring;
    uint32_t ringHead, ringCount, token, handle, rxRejected, rxOverflow, serving;
    struct {uint32_t endpoint;} playback, capture;
} gAudio;
static int32_t native_audio_stats[16], native_mic_stats[16], native_audio_passed;
static std::vector<std::vector<uint8_t>> replies;
static std::vector<std::vector<uint8_t>> startupReplies;
static std::vector<uint32_t> handled;
static std::vector<uint8_t> sent;
static int sendResult;
static unsigned sendCount;
static int failedStage;
static void IOSleep(unsigned ms) { clockMs += ms; }
static void fail(int stage) { failedStage = stage; }
static int sheng_adsp_send(void *, const void *, uint32_t);
static void handle(const ArAnswer &a) { handled.push_back(a.opcode); }
static const struct { unsigned available, subgraph_count, firmware_count; } native_stock_audio = {};
static char lastLog[512];
static void IOLog(const char *format, ...) __attribute__((format(printf, 1, 2)));
static void IOLog(const char *format, ...) {
    va_list ap;
    va_start(ap, format);
    std::vsnprintf(lastLog, sizeof lastLog, format, ap);
    va_end(ap);
}
static unsigned dpCheck;
#if XNU_TARGET_OS_OSX
static bool PE_parse_boot_argn(const char *key, void *value, int length) {
    CHECK(!std::strcmp(key, "dp-audio-check") && length == sizeof dpCheck);
    if (dpCheck == UINT32_MAX) return false;
    std::memcpy(value, &dpCheck, sizeof dpCheck);
    return true;
}
#endif
#include "audio-command-production.inc"

static int sheng_adsp_send(void *, const void *data, uint32_t size) {
    const auto *bytes = static_cast<const uint8_t *>(data);
    ++sendCount;
    sent.assign(bytes, bytes + size);
    if (!sendResult && sendCount <= startupReplies.size()) {
        const auto &r = startupReplies[sendCount - 1];
        dspReceive(nullptr, r.data(), (uint32_t)r.size());
    }
    if (!sendResult) for (const auto &reply : replies) dspReceive(nullptr, reply.data(), (uint32_t)reply.size());
    return sendResult;
}
static void reset() {
    std::memset(&gAudio, 0, sizeof gAudio);
    gAudio.ring = gAudio.ringStorage;
    std::memset(native_audio_stats, 0, sizeof native_audio_stats);
    std::memset(native_mic_stats, 0, sizeof native_mic_stats);
    native_audio_passed = 0; clockMs = 0; sendResult = 0; sendCount = 0; failedStage = 0;
    replies.clear(); startupReplies.clear(); handled.clear(); sent.clear();
    dpCheck = UINT32_MAX;
#if XNU_TARGET_OS_OSX
    gDpAudioBootAmdb = nullptr;
#endif
    gAudio.playback.endpoint=AR_IID_PLAY_SHMEM; gAudio.capture.endpoint=AR_IID_CAP_SHMEM;
}
static void put32(std::vector<uint8_t> &b, size_t at, uint32_t v) {
    CHECK(at + 4 <= b.size());
    for (unsigned i = 0; i < 4; ++i) b[at + i] = (uint8_t)(v >> (i * 8));
}
static std::vector<uint8_t> reply(uint32_t opcode, uint32_t token, uint32_t src, const std::vector<uint8_t> &payload) {
    std::vector<uint8_t> b(GPR_MAX_PACKET);
    GprPacket p = {};
    p.version = GPR_VERSION; p.header_bytes = GPR_HEADER_BYTES;
    p.src_domain = GPR_DOMAIN_ADSP; p.dst_domain = GPR_DOMAIN_APPS;
    p.src_port = src; p.dst_port = kPort; p.token = token; p.opcode = opcode;
    const uint32_t n = gpr_encode(b.data(), (uint32_t)b.size(), &p, payload.data(), (uint32_t)payload.size());
    CHECK(n); b.resize(n); return b;
}
static std::vector<uint8_t> basic(uint32_t opcode, uint32_t token, uint32_t src, uint32_t status = 0) {
    std::vector<uint8_t> p(8); put32(p, 0, opcode); put32(p, 4, status);
    return reply(GPR_OP_BASIC_RESULT, token, src, p);
}
static std::vector<uint8_t> request(uint32_t opcode, uint32_t token) {
    std::vector<uint8_t> b(GPR_MAX_PACKET);
    uint32_t n = opcode == AR_OP_MEM_MAP ? ar_map(b.data(), (uint32_t)b.size(), kPort, token, 0x1d0000000ULL, 4096) :
        ar_graph_command(b.data(), (uint32_t)b.size(), kPort, token, opcode, AR_SG_PLAY);
    CHECK(n); b.resize(n); return b;
}
static std::vector<uint8_t> getReply(uint32_t token, uint32_t mid, uint32_t present = 1) {
    std::vector<uint8_t> p(60);
    put32(p, 4, AR_AMDB_IID); put32(p, 8, AR_PARAM_MODULE_VERSION_INFO); put32(p, 12, 40);
    put32(p, 20, GPR_DOMAIN_ADSP); put32(p, 24, 1); put32(p, 28, mid);
    put32(p, 36, present); put32(p, 40, 2); put32(p, 44, 7);
    return reply(AR_OP_GET_CFG_DONE, token, AR_AMDB_IID, p);
}
static void testDpModule() {
    constexpr uint32_t dp = 0x07001069u, dap = 0x100108dbu;
    for (unsigned arg : {UINT32_MAX, 0u, 2u, 1u}) {
        reset();
        dpCheck = arg;
        startupReplies = {getReply(1, AR_MOD_PCM_CNV), getReply(2, dap), getReply(3, dp)};
        probeAudioModules();
        const bool enabled = XNU_TARGET_OS_OSX && arg == 1;
        CHECK(sendCount == (enabled ? 3u : 2u) && !gAudio.ringCount);
        uint8_t packet[96];
        CHECK(ar_amdb_module_version(packet, sizeof packet, kPort, sendCount, enabled ? dp : dap) == sizeof packet);
        CHECK(sent.size() == sizeof packet && !std::memcmp(sent.data(), packet, sizeof packet));
#if XNU_TARGET_OS_OSX
        CHECK(!std::strcmp(sheng_audio_dp_boot_amdb(), enabled ? "present" : "unqueried"));
        if (enabled) {
            CHECK(std::strstr(lastLog, "boot-amdb=present status=0") && std::strstr(lastLog, "version=2.7"));
            probeDpAudioModule(ArModulePresent);
            CHECK(sendCount == 3 && !std::strcmp(sheng_audio_dp_boot_amdb(), "present"));
        }
#endif
    }
#if XNU_TARGET_OS_OSX
    for (const auto &pcm : {getReply(1, AR_MOD_PCM_CNV, 0), getReply(1, dp), basic(AR_OP_GET_CFG, 1, AR_AMDB_IID, 7)}) {
        reset(); dpCheck = 1;
        startupReplies = {pcm, getReply(2, dap)};
        probeAudioModules();
        CHECK(sendCount == 2 && !std::strcmp(sheng_audio_dp_boot_amdb(), "skipped"));
    }
    auto badVersion = getReply(1, dp);
    put32(badVersion, GPR_HEADER_BYTES + 32, 2); // Dynamic-link error with the presence bit set.
    const auto check = [](const std::vector<uint8_t> &r, const char *label) {
        reset(); dpCheck = 1;
        native_audio_stats[1] = 23;
        replies = {r};
        probeDpAudioModule(ArModulePresent);
        CHECK(sendCount == 1 && !std::strcmp(sheng_audio_dp_boot_amdb(), label));
        CHECK(native_audio_stats[1] == 23 && !failedStage && !gAudio.handle);
    };
    check(getReply(1, dp, 0), "absent");
    check(getReply(1, AR_MOD_PCM_CNV), "invalid");
    check(badVersion, "failed");
    CHECK(std::strstr(lastLog, "error=0x2 module-valid=1 raw-present=1"));
    check(basic(AR_OP_GET_CFG, 1, AR_AMDB_IID, 6), "failed");
    check(basic(AR_OP_GET_CFG, 1, AR_AMDB_IID), "failed");
    CHECK(clockMs >= 100 && clockMs <= 110 && std::strstr(lastLog, "status=-60"));
    // A late query answer must not satisfy the next speaker command or update the snapshot.
    auto b = request(AR_OP_GRAPH_START, nextToken());
    replies = {getReply(1, dp), basic(AR_OP_GRAPH_START, 2, AR_APM_IID)};
    CHECK(command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_START));
    CHECK(sendCount == 2 && !gAudio.ringCount && !std::strcmp(sheng_audio_dp_boot_amdb(), "failed"));
    reset(); dpCheck = 1; sendResult = -1;
    probeDpAudioModule(ArModulePresent);
    CHECK(!clockMs && sendCount == 1 && !std::strcmp(sheng_audio_dp_boot_amdb(), "failed"));
#endif
}
int main() {
    testDpModule();
    reset();
    std::vector<uint8_t> full(kMessage + 1, 0x5a);
    dspReceive(nullptr, nullptr, kMessage);
    dspReceive(nullptr, full.data(), GPR_HEADER_BYTES - 1);
    dspReceive(nullptr, full.data(), (uint32_t)full.size());
    CHECK(gAudio.rxRejected == 3 && !gAudio.ringCount);
    dspReceive(nullptr, full.data(), kMessage);
    CHECK(gAudio.ringCount == 1 && gAudio.ring[0].length == kMessage);
    CHECK(!std::memcmp(gAudio.ring[0].data, full.data(), kMessage));
    for (uint32_t i = 1; i < kRing; ++i) dspReceive(nullptr, full.data(), kMessage);
    dspReceive(nullptr, full.data(), kMessage);
    CHECK(gAudio.ringCount == kRing && gAudio.rxOverflow == 1 && gAudio.rxRejected == 3);

    reset();
    auto b = request(AR_OP_GRAPH_START, 9);
    replies = {basic(AR_OP_GRAPH_START, 8, AR_APM_IID), basic(AR_OP_GRAPH_STOP, 9, AR_APM_IID),
               basic(AR_OP_GRAPH_START, 9, AR_AMDB_IID), basic(AR_OP_GRAPH_START, 9, AR_APM_IID)};
    CHECK(command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_START));
    CHECK(gAudio.ringCount == 0 && native_audio_stats[1] == 0);

    reset();
    b = request(AR_OP_GRAPH_START, 9);
    auto wrong = basic(AR_OP_GRAPH_START, 9, AR_APM_IID); wrong[4] = GPR_DOMAIN_MODEM;
    replies = {wrong};
    CHECK(!command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_START));
    CHECK(native_audio_stats[1] == -60 && clockMs <= 2010);

    reset();
    b = request(AR_OP_GRAPH_START, 9);
    replies = {basic(AR_OP_GRAPH_START, 9, AR_APM_IID, 5)};
    CHECK(!command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_START));
    CHECK(native_audio_stats[1] == 5);

    reset();
    b = request(AR_OP_MEM_MAP, 12);
    replies = {basic(AR_OP_MEM_MAP, 12, AR_APM_IID)};
    CHECK(!command((uint32_t)b.size(), b.data(), AR_OP_MEM_MAP));
    CHECK(!gAudio.handle && native_audio_stats[1] == -60);
    reset();
    std::vector<uint8_t> map(4); put32(map, 0, 0xabc);
    replies = {basic(AR_OP_MEM_MAP, 12, AR_APM_IID), reply(AR_OP_MEM_MAP_DONE, 11, AR_APM_IID, map),
               reply(AR_OP_MEM_MAP_DONE, 12, AR_APM_IID, map)};
    CHECK(command((uint32_t)b.size(), b.data(), AR_OP_MEM_MAP));
    CHECK(gAudio.handle == 0xabc && native_audio_stats[3] == 0xabc);

    reset();
    b = request(AR_OP_GRAPH_STOP, 13); gAudio.serving = 1;
    std::vector<uint8_t> written(16), captured(24);
    replies = {reply(AR_OP_WRITE_DONE, 100, AR_IID_PLAY_SHMEM, written),
               reply(AR_OP_READ_DONE, 101, AR_IID_CAP_SHMEM, captured),
               reply(AR_OP_WRITE_DONE, 102, AR_AMDB_IID, written), basic(AR_OP_GRAPH_STOP, 13, AR_APM_IID)};
    CHECK(command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_STOP));
    CHECK(handled.size() == 2 && native_audio_passed == 2);
    CHECK(handled[0] == AR_OP_WRITE_DONE && handled[1] == AR_OP_READ_DONE);

    // A stock writer has a different IID. It must progress during any command.
    reset();gAudio.serving=1;gAudio.playback.endpoint=0x4001;
    b=request(AR_OP_GRAPH_STOP,14);
    replies={reply(AR_OP_WRITE_DONE,100,0x4001,written),
             reply(AR_OP_WRITE_DONE,101,AR_IID_PLAY_SHMEM,written),
             basic(AR_OP_GRAPH_STOP,14,AR_APM_IID)};
    CHECK(command((uint32_t)b.size(),b.data(),AR_OP_GRAPH_STOP));
    CHECK(handled.size()==1 && native_audio_passed==1 && handled[0]==AR_OP_WRITE_DONE);

    reset();
    ArModuleVersion version;
    replies = {basic(AR_OP_GET_CFG, 1, AR_AMDB_IID), getReply(0, AR_MOD_PCM_CNV), getReply(1, AR_MOD_PCM_CNV)};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModulePresent);
    CHECK(version.module_id == AR_MOD_PCM_CNV && version.major == 2 && version.minor == 7);
    CHECK(gAudio.ringCount == 0);
    reset();
    replies = {basic(AR_OP_GET_CFG, 1, AR_AMDB_IID)};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleQueryFailed);
    CHECK(!version.is_present && native_audio_stats[1] == -60);
    reset(); replies = {getReply(1, AR_MOD_PCM_CNV, 0)};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleAbsent);
    reset(); replies = {getReply(1, AR_MOD_PCM_DEC)};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleQueryBad);
    CHECK(!version.response_valid && !version.parameter_valid && !version.module_valid);

    reset();
    auto remoteError = getReply(1, AR_MOD_PCM_CNV);
    put32(remoteError, GPR_HEADER_BYTES, 7);
    put32(remoteError, GPR_HEADER_BYTES + 32, 9);
    replies = {remoteError};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleQueryFailed);
    CHECK(version.response_valid && version.parameter_valid && version.module_valid);
    CHECK(version.response_status == 7 && version.parameter_error == 0 && version.error_code == 9);
    CHECK(version.is_present == 1 && version.module_id == AR_MOD_PCM_CNV);

    reset();
    remoteError = getReply(1, AR_MOD_PCM_CNV);
    put32(remoteError, GPR_HEADER_BYTES + 16, 4);
    replies = {remoteError};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleQueryFailed);
    CHECK(version.module_valid && version.is_present == 1 && version.parameter_error == 4);

    reset(); replies = {basic(AR_OP_GET_CFG, 1, AR_AMDB_IID, 6)};
    CHECK(queryModuleVersion(AR_MOD_PCM_CNV, version) == ArModuleQueryFailed);
    CHECK(version.response_valid && version.response_status == 6 && !version.parameter_valid && !version.module_valid);

    reset();
    std::vector<uint8_t> state(4); put32(state, 0, 1);
    auto wrongState = reply(GPR_OP_APM_SPF_STATE, 1, GPR_PORT_APM, state);
    wrongState[4] = GPR_DOMAIN_MODEM;
    replies = {reply(GPR_OP_APM_SPF_STATE, 0, GPR_PORT_APM, state), wrongState,
               reply(GPR_OP_APM_SPF_STATE, 1, AR_AMDB_IID, state), basic(GPR_OP_APM_GET_SPF_STATE, 0, GPR_PORT_APM, 5),
               basic(GPR_OP_APM_GET_SPF_STATE, 1, GPR_PORT_APM), reply(GPR_OP_APM_SPF_STATE, 1, GPR_PORT_APM, state)};
    CHECK(dspReady() && sendCount == 1 && !failedStage && native_audio_stats[1] == 1);
    CHECK(gAudio.ringCount == 0);

    reset(); replies = {reply(GPR_OP_APM_SPF_STATE, 0, GPR_PORT_APM, state)};
    CHECK(!dspReady() && sendCount == 100 && failedStage == 51);
    CHECK(clockMs <= 111000);
    reset(); replies = {basic(GPR_OP_APM_GET_SPF_STATE, 1, GPR_PORT_APM)};
    CHECK(!dspReady() && failedStage == 51 && clockMs >= 1000);
    reset(); sendResult = -1;
    CHECK(!dspReady() && sendCount == 100 && failedStage == 51);

    reset();
    uint8_t cfg[GPR_MAX_PACKET];
    const ArParam param = {AR_IID_PLAY_CNV, 0x08001008u, 200, nullptr};
    const uint32_t n = ar_get_cfg(cfg, sizeof cfg, kPort, 20, AR_APM_IID, &param, 1);
    CHECK(n);
    std::vector<uint8_t> payload(220, 0);
    put32(payload, 4, param.module_instance_id); put32(payload, 8, param.param_id); put32(payload, 12, 200);
    for (size_t i = 20; i < payload.size(); ++i) payload[i] = (uint8_t)i;
    replies = {reply(AR_OP_GET_CFG_DONE, 20, AR_APM_IID, payload)};
    CHECK(replies[0].size() > 128);
    ArAnswer answer;
    CHECK(exchange(n, cfg, AR_OP_GET_CFG, answer));
    CHECK(answer.payload_bytes == payload.size() && answer.param_count == 1);
    CHECK(!std::memcmp(answer.payload, payload.data(), payload.size()));

    reset(); b = request(AR_OP_GRAPH_START, 30);
    CHECK(!command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_STOP));
    CHECK(sent.empty() && native_audio_stats[1] == -61);
    reset(); sendResult = -1;
    CHECK(!command((uint32_t)b.size(), b.data(), AR_OP_GRAPH_START));
    CHECK(clockMs == 0);
    reset();
    std::vector<uint8_t> malformed(GPR_HEADER_BYTES, 0);
    dspReceive(nullptr, malformed.data(), (uint32_t)malformed.size());
    CHECK(!nextAnswer(answer, 10) && clockMs <= 15);
    std::printf("PASS audio command: %u checks\n", checks);
}
