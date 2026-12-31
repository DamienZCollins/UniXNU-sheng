// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "acceptance.h"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

using namespace acceptance;

int main() {
    Timing timing;
    uint64_t p50, p95, maximum;
    assert(!timing.finish(0, 99) && !timing.submit(1, 100) && !timing.summarize(p50, p95, maximum));
    for (unsigned i = 0; i < frames; i += 4) {
        for (unsigned j = 0; j < 4; ++j) {
            assert(timing.submit(i + j, 1000 + i));
            assert(!timing.submit(i + j, 1000 + i));
        }
        assert(!timing.finish(i, 999 + i) && !timing.finish(i + 1, 1000 + i));
        for (unsigned j = 0; j < 4; ++j) assert(timing.finish(i + j, 1000 + i + frames - (i + j)));
    }
    assert(!timing.submit(frames, 2000) && !timing.finish(frames, 3000));
    assert(timing.summarize(p50, p95, maximum) && timing.peak == 4 && p50 == 60 && p95 == 114 && maximum == 120);
    puts("PASS callback latency percentiles, peak outstanding and invalid timing samples");
    const std::string good = "version=1 enabled=1 starts=3 accepted=203 queued=203 errors=2 dropped=4";
    Snapshot start{}, finish{};
    assert(parse(good, start));
    assert(parse("version=1 enabled=1 starts=4 accepted=323 queued=323 errors=2 dropped=4", finish));
    assert(matches(start, finish));
    assert(!parse("version=1 enabled=0", start));
    assert(!parse(good + " queued=203", start));
    assert(!parse(good + "\n", start));
    assert(!parse(good.substr(0, good.size() - 1), start));
    assert(!parse("version=1 enabled=1 starts=1 accepted=3 queued=3 errors=0 dropped=4294967296", start));
    assert(!parse("version=1 enabled=1 starts=1 accepted=3 queued=3 errors=-1 dropped=0", start));
    assert(!parse("version=2 enabled=1 starts=1 accepted=3 queued=3 errors=0 dropped=0", start));
    assert(matches(start, finish) && !matches(finish, start));
    for (auto field : {&Snapshot::starts, &Snapshot::accepted, &Snapshot::queued,
                       &Snapshot::errors, &Snapshot::dropped}) {
        Snapshot extra = finish;
        ++(extra.*field);
        assert(!matches(start, extra));
        --(extra.*field);
        --(extra.*field);
        assert(!matches(start, extra));
    }
    assert(!matches({UINT32_MAX, 0, 0, 0, 0}, {0, frames, frames, 0, 0}));
    assert(!matches({0, UINT32_MAX, UINT32_MAX, 0, 0}, {1, frames-1, frames-1, 0, 0}));
    const size_t stride = width + 64;
    std::vector<uint8_t> y(stride * height);
    assert(!picture(nullptr, stride, 0));
    assert(!picture(y.data(), width - 1, 0));
    assert(!picture(y.data(), SIZE_MAX, 0));
    assert(!picture(y.data(), stride, 0));
    assert(!picture(y.data(), stride, frames));
    for (unsigned i = 0; i < frames; ++i) {
        for (unsigned row = 0; row < height; ++row)
            for (unsigned col = 0; col < columns; ++col)
                memset(y.data() + row * stride + col * step, bright(i, col, row >= height / 2) ? 182 : 70, step);
        assert(picture(y.data(), stride, i));
        assert(!picture(y.data(), stride, (i + 1) % frames));
        y[(height/4) * stride + step/2] = 0;
        assert(!picture(y.data(), stride, i));
    }
    puts("PASS hardware verifier counters, reset, extra traffic, malformed rows and 120 unique luma patterns");
}
