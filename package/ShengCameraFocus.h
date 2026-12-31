// SPDX-License-Identifier: BSD-2-Clause-Patent
// Xiaomi sheng only. Wiring and actuator timing from sm8550-xiaomi-sheng.dts
// and dw9768.c at the revision in scripts/fetch-sheng-dts.py. The limits
// around the DTS park point are a trial window, not factory calibration.
#pragma once
#include <stdint.h>
#include "ShengUvcProto.h"

namespace shengcam {
constexpr unsigned Park = 0x200, Step = 16, Low = Park - 128, High = Park + 128;
constexpr unsigned MoveMs = 7;
enum FocusState : unsigned { Off, Waiting, Coarse, Fine, Held, Fault };

// Only Y in the central half of a newly captured YUY2 frame is sampled.
// Average opposite sides of a 2x2 cell. Squared gradients reject a small
// noise floor, and normalizing by light reduces exposure-driven changes.
inline unsigned contrast(const uint8_t *image)
{
    if (!image) return 0;
    constexpr unsigned w = sheng_uvc::kFrameWidth, h = sheng_uvc::kFrameHeight;
    constexpr int stride = 2 * int(w);
    unsigned cells = 0, light = 0;
    uint64_t edges = 0;
    for (unsigned y = h / 4; y < 3 * h / 4; y += 5) {
        for (unsigned x = w / 4; x < 3 * w / 4; x += 5) {
            const uint8_t *p = image + (y * w + x) * 2u;
            const auto cell = [](const uint8_t *q) {
                return (q[0] + q[2] + q[stride] + q[stride + 2] + 2) >> 2;
            };
            const int a = cell(p - 4), b = cell(p + 4);
            const int c = cell(p - 2 * stride), d = cell(p + 2 * stride);
            if (a >= 231 || b >= 231 || c >= 231 || d >= 231) continue;
            const int v = (a + b + c + d) / 4 - 16;
            if (v < 12) continue;
            const int e = (a - b) * (a - b) + (c - d) * (c - d);
            if (e > 64) edges += unsigned(e - 64);
            light += unsigned(v);
            ++cells;
        }
    }
    if (cells < 2304) return 0;
    const unsigned mean = light / cells;
    return 1u + unsigned(edges * 4096u / (uint64_t(cells) * mean * mean));
}

// Integer-only, bounded centre contrast search. A step takes at most one
// command per fresh frame. Wait two nominal frame periods after a move
// before scoring so exposure and readout pre-dating it are ignored.
struct Search {
    FocusState state = Waiting;
    unsigned goal = Park, peak = Park, best = 0, baseline = 0;
    unsigned fineEnd = Park, changed = 0, invalid = 0, stable = 0;
    uint64_t sampleAfter = 0, rescanAfter = 0;

    // now was sampled before the CCI transaction. Include the move delay
    // and power-up waits as well as two periods of the 30 Hz stream.
    void moved(uint64_t now) { sampleAfter = now + 80000000ull; }

    void hold(unsigned position, uint64_t now)
    {
        state = Held;
        goal = position;
        changed = stable = invalid = baseline = 0;
        rescanAfter = now + 5000000000ull;
    }

    void sample(unsigned score, unsigned position, uint64_t now)
    {
        if (now < sampleAfter || position != goal) return;
        if (!score || (score < 8 && state == Waiting)) {
            stable = changed = 0;
            if ((state == Coarse || state == Fine) && ++invalid >= 4) hold(Park, now);
            return;
        }
        invalid = 0;
        if (state == Held) {
            if (!baseline) baseline = score;
            if (now < rescanAfter) return;
            if (uint64_t(score) * 3 > uint64_t(baseline) * 2 &&
                uint64_t(baseline) * 3 > uint64_t(score) * 2) {
                changed = 0;
                return;
            }
            if (++changed < 10) return;
            state = Waiting;
            goal = Park;
            stable = 0;
            return;
        }
        if (state == Waiting) {
            if (++stable < 3) return;
            state = Coarse;
            best = baseline = score;
            peak = Park;
            goal = Low;
            return;
        }
        if (score > best) { best = score; peak = position; }
        if (state == Coarse) {
            if (position < High) { goal += Step * 2; return; }
            if (uint64_t(best) * 100 < uint64_t(baseline) * 115) {
                hold(Park, now);
                return;
            }
            state = Fine;
            goal = peak == Low ? Low : peak - Step;
            fineEnd = peak == High ? High : peak + Step;
        } else if (state == Fine) {
            if (position < fineEnd) goal += Step;
            else hold(peak, now);
        }
    }
};

// The GT9764 uses an 8-bit register address. The sensor's helper encodes
// 16-bit addresses, so the lens sends its own two- or three-byte writes.
struct Lens {
    bool powered = false, configured = false, failed = false;
    unsigned position = Park;

    template<class Bus> bool move(Bus &bus, unsigned target)
    {
        if (!configured || target < Low || target > High || target % Step) return false;
        if (position == target) return true;
        const unsigned next = target > position ? position + Step : position - Step;
        const uint8_t msg[] = { 3, uint8_t(next >> 8), uint8_t(next) };
        const bool sent = bus.write(msg, sizeof(msg));
        // A failed transaction may still have moved the coil.
        bus.sleep(MoveMs);
        unsigned actual;
        if (!readPosition(bus, actual) || actual != next) {
            configured = false;
            return false;
        }
        position = actual;
        return sent;
    }

    template<class Bus> bool off(Bus &bus)
    {
        if (!powered) return true;
        while (configured && position != Park) {
            if (!move(bus, Park)) { failed = true; break; }
        }
        if (configured) {
            if (!put(bus, 2, 1)) failed = true;
            bus.sleep(1);
        }
        configured = false;
        if (!bus.enable(false) && !bus.enable(false)) { failed = true; return false; }
        powered = false;
        return true;
    }

    template<class Bus> bool start(Bus &bus)
    {
        if (powered || failed) return false;
        if (!bus.setSupply()) { failed = true; return false; }
        powered = true;
        if (bus.enable(true)) {
            bus.sleep(1);
            if (setup(bus)) { configured = true; return true; }
        }
        failed = true;
        (void)off(bus);
        return false;
    }
private:
    template<class Bus> static bool readPosition(Bus &bus, unsigned &out)
    {
        uint8_t value[2]{};
        if (!bus.read(3, value, 2)) return false;
        out = unsigned(value[0]) * 256u + value[1];
        return out <= 1023u;
    }
    template<class Bus> static bool put(Bus &bus, uint8_t reg, uint8_t val)
    {
        const uint8_t msg[] = { reg, val };
        uint8_t check = 0;
        if (!bus.write(msg, sizeof(msg))) return false;
        if (reg == 2 && val == 0) bus.sleep(1);
        return bus.read(reg, &check, 1) && check == val;
    }
    template<class Bus> bool setup(Bus &bus)
    {
        // No documented unique chip ID. Require the board-specific wiring,
        // sane PD/RING bits and the expected initial DAC before any motion.
        uint8_t mode = 0, prescale = 0;
        if (!bus.read(2, &mode, 1) || mode > 3 || !put(bus, 2, 0) ||
            !readPosition(bus, position) || position != Park ||
            !put(bus, 2, 2) || !bus.read(6, &prescale, 1)) return false;
        return put(bus, 6, uint8_t((prescale & 0x18u) | 0x40u)) && put(bus, 7, 0x6a);
    }
};
} // namespace shengcam
