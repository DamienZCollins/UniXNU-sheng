// SPDX-License-Identifier: BSD-2-Clause-Patent
// SM8550 LM0/1 feed DSPP0/1. See ianchb/sm8550-mainline @ 42f3b40c,
// dpu_9_0_sm8550.h, dpu_hw_dspp.c and dpu_hw_ctl.c. The pinned kit's
// 0x1000 DSPP stride would overlap the preceding 0x1800-byte block.
#pragma once
#include <stdint.h>
#include "dpu/Sm8550Dpu9Catalog.h"

namespace sheng_warmth {
constexpr uint32_t kFlush = 1u << 29;
constexpr uint32_t kPcc = 1u << 4;
constexpr uint32_t kMax = 100u;
constexpr uint32_t kPending = 101u;
constexpr uint32_t kRefused = 102u;
constexpr uint32_t base(unsigned side) {
    return sm8550_dpu9::kDsppBase + side * 0x2000u + sm8550_dpu9::kDsppPccOffset;
}
static_assert(base(0) == 0x55700u && base(1) == 0x57700u, "SM8550 internal panel DSPP pair");

struct Calibration {
    uint32_t mode = 0;
    uint32_t linear[9]{};
};

struct State {
    Calibration boot[2]{};
    uint32_t requested = 0, applied = 0, pending = 0;
    bool captured = false, staged = false, reapply = false, refused = false;
    void wake() { reapply = captured || requested != 0; refused = false; }
    void confirm(uint32_t mask) {
        if (!staged || !(mask & kFlush)) return;
        applied = pending;
        staged = false;
        if (!applied) captured = false;
    }
};

inline uint32_t scale(uint32_t word, unsigned output, uint32_t strength) {
    // S3.15 in 18 bits. Scale the output channels of the original
    // calibration. Preserve red and limit reductions to 10% green, 28% blue.
    const int32_t c = (word & 0x20000u) ? int32_t(word) - 0x40000 : int32_t(word);
    const int32_t gain = 10000 - int32_t(strength) * (output == 0u ? 0 : output == 1u ? 10 : 28);
    const int32_t result = (c * gain + (c < 0 ? -5000 : 5000)) / 10000;
    return uint32_t(result) & 0x3ffffu;
}

template <typename Io>
bool capture(Io &io, Calibration (&out)[2]) {
    for (unsigned s = 0; s < 2; ++s) {
        const uint32_t b = base(s);
        auto &cal = out[s];
        cal.mode = io.rdMdp(io.cookie, b);
        if (cal.mode > 1u) return false;
        // Enabling a bypassed PCC must not expose leftover offsets or
        // nonlinear terms. Limit changes to a known linear calibration.
        for (unsigned i = 0; i < 33u; ++i) {
            const uint32_t word = io.rdMdp(io.cookie, b + 4u + i * 4u);
            if (i < 3u || i >= 12u) {
                if (word) return false;
            } else {
                if (word & ~0x3ffffu) return false;
                if (cal.mode && (i - 3u) % 4u == 0u && (word < 0x4000u || word > 0x10000u)) return false;
                cal.linear[i - 3u] = word;
            }
        }
    }
    return true;
}

// Called with the DPU lock, an MMIO reader and an accepted nonblank present.
// Do not issue a separate CTL flush. The caller merges our mask into its own.
template <typename Io>
uint32_t stage(Io &io, State &state, bool nativePanel) {
    if (state.staged || state.refused || (!state.reapply && state.requested == state.applied)) return 0u;
    const uint32_t ctl = sm8550_dpu9::ctlBase(0u);
    if (!nativePanel || state.requested > kMax ||
        io.rdMdp(io.cookie, ctl + 0x0f4u) != 0x6u ||
        (!state.captured && !capture(io, state.boot))) {
        state.refused = true;
        return 0u;
    }
    state.captured = true;
    for (unsigned s = 0; s < 2; ++s) {
        const auto &cal = state.boot[s];
        const uint32_t b = base(s);
        for (unsigned i = 0; i < 9u; ++i) {
            const uint32_t input = cal.mode ? cal.linear[i] : (i % 4u == 0u ? 0x8000u : 0u);
            const uint32_t word = state.requested ? scale(input, i % 3u, state.requested) : cal.linear[i];
            io.wrMdp(io.cookie, b + 0x10u + 4u * i, word);
        }
        io.wrMdp(io.cookie, b, state.requested ? 1u : cal.mode);
        io.wrMdp(io.cookie, ctl + sm8550_dpu9::kCtlDsppFlushBase + 4u * s, kPcc);
    }
    state.staged = true;
    state.pending = state.requested;
    state.reapply = false;
    return kFlush;
}
}  // namespace sheng_warmth
