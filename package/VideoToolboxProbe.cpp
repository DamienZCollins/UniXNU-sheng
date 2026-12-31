/* SPDX-License-Identifier: GPL-2.0-only */
/* The board half of VideoToolbox's paravirtualized codecs on sheng: once VideoProbe.cpp has the iris platform up, the transport
 * registers its classes and publishes AppleVideoToolboxParavirtualizationDriver (drivers/QcomIris/kernel/VtParavirt.cpp), whose
 * host (VtHost.cpp) uses the IrisMedia devices. vt-paravirt=0 leaves VideoToolbox its own codecs. */
#include "ShengVideoEncoder.h"
#ifdef QCOM_IRIS_ENABLE_ENCODER
#include <IOKit/IOLib.h>
#include "VtWire.h"

using VtSend = bool (*)(void *, const uint8_t *, uint32_t);
extern "C" void *vt_host_client_open(void *, VtSend, task_t, int);
extern "C" {
volatile struct sheng_video_encoder_stats sheng_video_encoder;
}

namespace {
// The pinned VtParavirt has one static sendToGuest function. Keep the original
// per-client transport and callback result. There is no session table here.
VtSend vtSend;

void count(volatile uint32_t &field) {
    __atomic_fetch_add(&field, 1u, __ATOMIC_RELAXED);
}

void recordReply(const uint8_t *m, uint32_t n, bool sent) {
    using namespace vtwire;
    if (!m || n < HeaderBytes || be32(m) != HeaderBytes || be32(m + 4) != cc("vtpv")) return;
    const uint32_t type = be32(m + 8), flags = be32(m + 12);
    int32_t error = 0;
    if (flags == FlagReply && (type == cc("esta") || type == cc("efrm") ||
                               type == cc("ecfr") || type == cc("efin"))) {
        if (!sent || !paramS32(m, n, cc(",err"), error) || error) count(sheng_video_encoder.errors);
        else if (type == cc("esta")) count(sheng_video_encoder.starts);
        else if (type == cc("efrm")) count(sheng_video_encoder.accepted);
        return;
    }
    if (type != cc("Eemt")) return;
    // Large samples arrive in multiple messages. Only the final host request
    // counts as an output. Inspect atom headers and status, never sample bytes.
    Param sample;
    int32_t info = 0;
    if (!sent || (flags != FlagHostRequest && flags != 0x10u) ||
        (paramS32(m, n, cc(",err"), error) && error) ||
        (paramS32(m, n, cc(",efl"), info) && (info & 2)) ||
        !param(m, n, cc(",sbf"), sample) || sample.type != cc("=sbf") || !sample.size) {
        count(sheng_video_encoder.dropped);
    } else if (flags == FlagHostRequest) {
        count(sheng_video_encoder.queued);
    }
}

bool measuredSend(void *transport, const uint8_t *message, uint32_t size) {
    const bool sent = __atomic_load_n(&vtSend, __ATOMIC_ACQUIRE)(transport, message, size);
    recordReply(message, size, sent);
    return sent;
}
}

// Only VtParavirt.cpp calls this entry. A different transport keeps its own
// callback and explicitly invalidates the diagnostic acceptance check.
extern "C" void *sheng_vt_host_client_open(void *transport, VtSend send, task_t task, int pid) {
    VtSend expected = nullptr;
    if (!send) return nullptr;
    if (!__atomic_compare_exchange_n(&vtSend, &expected, send, false,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE) && expected != send) {
        count(sheng_video_encoder.errors);
        return vt_host_client_open(transport, send, task, pid);
    }
    return vt_host_client_open(transport, measuredSend, task, pid);
}
#endif

// Provide a real definition in both link variants. A missing counter
// symbol cannot be left to a runtime weak binding in the kernel fileset.
extern "C" int sheng_video_encoder_snapshot(struct sheng_video_encoder_stats *out) {
    if (!out) return 0;
#ifdef QCOM_IRIS_ENABLE_ENCODER
    out->starts = __atomic_load_n(&sheng_video_encoder.starts, __ATOMIC_RELAXED);
    out->accepted = __atomic_load_n(&sheng_video_encoder.accepted, __ATOMIC_RELAXED);
    out->queued = __atomic_load_n(&sheng_video_encoder.queued, __ATOMIC_RELAXED);
    out->errors = __atomic_load_n(&sheng_video_encoder.errors, __ATOMIC_RELAXED);
    out->dropped = __atomic_load_n(&sheng_video_encoder.dropped, __ATOMIC_RELAXED);
    return 1;
#else
    *out = {};
    return 0;
#endif
}

extern "C" int vt_paravirt_attach(void);
/* 1 attached, -1 failed, 0 not reached */
extern "C" volatile int native_vtpv_stats[4];
volatile int native_vtpv_stats[4];

/* Called by VideoProbe.cpp once the iris platform is ready. */
extern "C" void qcom_iris_video_publish(void)
{
    native_vtpv_stats[0] = vt_paravirt_attach() ? -1 : 1;
}
