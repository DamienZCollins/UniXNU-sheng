// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>
#include "../ShengCameraFocus.h"

using namespace shengcam;
struct Bus {
    uint8_t regs[8] = {0, 0, 1, 2, 0, 0, 0x19, 0};
    bool supply = true, enableOk = true, disableOk = true, active = false, nack = false;
    unsigned writes = 0, enables = 0, disables = 0, moves = 0, elapsed = 0, lastStep = 0;
    bool setSupply() const { return supply; }
    bool enable(bool on) {
        if (on) { ++enables; active = true; return enableOk; }
        ++disables;
        if (disableOk) active = false;
        return disableOk;
    }
    void sleep(unsigned ms) { elapsed += ms; }
    bool read(uint8_t r, uint8_t *data, unsigned count) const {
        assert(active && elapsed && r + count <= sizeof(regs));
        if (nack) return false;
        memcpy(data, regs + r, count);
        return true;
    }
    bool write(const uint8_t *bytes, unsigned count) {
        assert(active && elapsed);
        const unsigned reg = bytes[0];
        assert(reg == 2 || reg == 3 || reg == 6 || reg == 7);
        assert(count == (reg == 3 ? 3u : 2u));
        if (reg == 3) {
            const unsigned next = unsigned(bytes[1]) * 256 + bytes[2];
            const unsigned prev = unsigned(regs[3]) * 256 + regs[4];
            assert(next >= Low && next <= High && (next + Step == prev || prev + Step == next));
            if (moves++) assert(elapsed - lastStep >= MoveMs);
            lastStep = elapsed;
        }
        ++writes;
        memcpy(regs + reg, bytes + 1, count - 1);
        return !nack;
    }
};

static void actuator()
{
    Bus b;
    Lens lens;
    assert(lens.start(b));
    assert(b.regs[2] == 2 && b.regs[6] == 0x58 && b.regs[7] == 0x6a);
    assert(!lens.move(b, High + Step) && !lens.move(b, Low - Step) && !lens.move(b, Park + 1));
    for (unsigned i = 0; i < 8; ++i) assert(lens.move(b, High));
    assert(lens.position == High && b.moves == 8);
    assert(lens.off(b) && b.moves == 16 && !b.active && b.regs[2] == 1);
    assert(lens.off(b) && b.disables == 1);

    lens = {}; b = {}; b.supply = false;
    assert(!lens.start(b) && !b.enables && !b.writes);
    lens = {}; b = {}; b.enableOk = false;
    assert(!lens.start(b) && !b.writes && b.disables == 1);
    lens = {}; b = {}; b.regs[2] = 0xff;
    assert(!lens.start(b) && !b.writes && !b.active);
    lens = {}; b = {}; b.regs[4] = 1;
    assert(!lens.start(b) && !b.moves && !b.active);
    lens = {}; b = {}; b.nack = true;
    assert(!lens.start(b) && !b.moves && !b.active);
    lens = {}; b = {};
    assert(lens.start(b));
    b.nack = true;
    assert(!lens.move(b, Low) && lens.off(b) && !b.active);
    lens = {}; b = {};
    assert(lens.start(b));
    b.disableOk = false;
    assert(!lens.off(b) && b.disables == 2 && lens.powered);
    b.disableOk = true;
    assert(lens.off(b) && !b.active);
}

static unsigned chart(uint8_t *frame, unsigned amplitude)
{
    using namespace sheng_uvc;
    for (unsigned y = kFrameHeight / 4 - 4; y < kFrameHeight * 3 / 4 + 4; ++y)
        for (unsigned x = kFrameWidth / 4 - 4; x < kFrameWidth * 3 / 4 + 4; ++x) {
            const unsigned i = (y * kFrameWidth + x) * 2;
            frame[i] = uint8_t((x / 8u + y / 8u) % 2u ? 125u + amplitude : 125u - amplitude);
            frame[i + 1] = uint8_t(x + y);
        }
    return contrast(frame);
}

int main()
{
    actuator();
    std::vector<uint8_t> frame(sheng_uvc::kFrameBytes, 16);
    assert(!contrast(nullptr) && !contrast(frame.data()));
    memset(frame.data(), 235, frame.size());
    assert(!contrast(frame.data()));
    assert(chart(frame.data(), 0) == 1);
    assert(chart(frame.data(), 50) > 2 * chart(frame.data(), 25));
    for (unsigned target : { Low, Park - 48, Park, Park + 80, High }) {
        Bus bus;
        Lens lens;
        Search search;
        assert(lens.start(bus));
        uint64_t now = 0;
        for (unsigned i = 0; i < 130; ++i) {
            now += 33333334ull;
            if (lens.position == search.goal && now >= search.sampleAfter) {
                const unsigned d = lens.position > target ? lens.position - target : target - lens.position;
                search.sample(chart(frame.data(), 90u - d / 4u), lens.position, now);
            }
            if (lens.position != search.goal) {
                assert(lens.move(bus, search.goal));
                search.moved(now);
            }
        }
        assert(search.state == Held && lens.position == target);
        const unsigned before = bus.moves;
        for (unsigned i = 0; i < 30; ++i) search.sample(1, target, now += 1000000);
        assert(search.state == Held && bus.moves == before);
        now += 6000000000ull;
        for (unsigned i = 0; i < 10; ++i) search.sample(20, target, now += 34000000);
        assert(search.state == Waiting && search.goal == Park);
        assert(lens.off(bus) && lens.position == Park);
    }
    Search dark;
    for (unsigned n = 0; n < 300; ++n) dark.sample(n & 1u, Park, n * 33000000ull);
    assert(dark.state == Waiting && dark.goal == Park);
    puts("PASS GT9764 readback, fault cleanup, parking and five synthetic focus peaks");
}
