// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <algorithm>
#include <array>
#include <charconv>
#include <cstddef>
#include <cstdint>
#include <string_view>

namespace acceptance {
constexpr unsigned width = 1280, height = 720, frames = 120, fps = 60;
constexpr unsigned columns = 10, step = width / columns;
static_assert(width % columns == 0 && frames <= 256);

// Called under Run's mutex. Track local enqueue-to-callback time separately
// from media timestamps, including synchronous callbacks during EncodeFrame.
struct Timing {
    std::array<uint64_t, frames> starts{}, delays{};
    unsigned submitted = 0, completed = 0, peak = 0;
    bool submit(unsigned frame, uint64_t us) {
        if (frame != submitted || frame >= frames || (frame && us < starts[frame - 1])) return false;
        starts[submitted++] = us;
        peak = std::max(peak, submitted - completed);
        return true;
    }
    bool finish(unsigned frame, uint64_t us) {
        if (frame != completed || frame >= submitted || us < starts[frame]) return false;
        delays[completed++] = us - starts[frame];
        return true;
    }
    bool summarize(uint64_t &p50, uint64_t &p95, uint64_t &maximum) const {
        if (completed != frames) return false;
        auto ranked = delays;
        std::sort(ranked.begin(), ranked.end());
        p50 = ranked[(frames * 50 + 99) / 100 - 1];
        p95 = ranked[(frames * 95 + 99) / 100 - 1];
        maximum = ranked.back();
        return true;
    }
};

// Encode the frame number between two constant stripes. The bottom half
// is inverted so even frame zero exposes an orientation or flat-image error.
inline bool bright(unsigned frame, unsigned column, bool lower) {
    const bool upper = column == 0 || (column < columns - 1 && (frame & (1u << (column - 1))));
    return upper != lower;
}

inline bool picture(const uint8_t *y, size_t stride, unsigned frame) {
    if (!y || stride < width || stride > SIZE_MAX / height || frame >= frames) return false;
    for (unsigned row = 0; row < 2; ++row) {
        const uint8_t *line = y + (height / 4 + row * (height / 2)) * stride;
        for (unsigned x = 0; x < columns; ++x) {
            unsigned sample = line[x * step + step / 2];
            if (bright(frame, x, row != 0) ? sample < 155 : sample > 100) return false;
        }
    }
    return true;
}

struct Snapshot {
    uint32_t starts, accepted, queued, errors, dropped;
};

inline bool parse(std::string_view row, Snapshot &out) {
    auto field = [&](std::string_view label, uint32_t &value) {
        if (row.substr(0, label.size()) != label) return false;
        row.remove_prefix(label.size());
        const auto result = std::from_chars(row.data(), row.data() + row.size(), value);
        if (result.ec != std::errc{}) return false;
        row.remove_prefix(size_t(result.ptr - row.data()));
        return true;
    };
    Snapshot s{};
    if (!field("version=1 enabled=1 starts=", s.starts) || !field(" accepted=", s.accepted) ||
        !field(" queued=", s.queued) || !field(" errors=", s.errors) || !field(" dropped=", s.dropped) ||
        !row.empty()) return false;
    out = s;
    return true;
}

// A concurrent encode, reset or counter rollover invalidates attribution.
inline bool matches(Snapshot before, Snapshot after) {
    return uint64_t(before.starts) + 1 == after.starts &&
           uint64_t(before.accepted) + frames == after.accepted &&
           uint64_t(before.queued) + frames == after.queued &&
           before.errors == after.errors && before.dropped == after.dropped;
}
}
