// SPDX-License-Identifier: BSD-2-Clause-Patent
// PM8550 flash block on sheng. Only the rear white torch, source 1 (channel 0).
// Register fields: Linux leds-qcom-flash.c, mvflash_4ch_regs.
#ifndef SHENG_TORCH_H
#define SHENG_TORCH_H
#include "ShengLed.h"
#include "ThermalProbe.h"

namespace shengtorch {
constexpr uint32_t Ppid = 0x1ee; // PM8550 SID 1, peripheral 0xee00
constexpr unsigned LimitMa = 25, StepMa = 5, LimitCode = LimitMa / StepMa - 1;
constexpr uint64_t LimitNs = 10000000000ull;
constexpr uint32_t PollMs = 100;
static_assert(LimitMa <= 400 && LimitMa % StepMa == 0, "sheng led-max-microamp");
enum : uint8_t {
    Status1 = 0x06, Status2 = 0x07, Status3 = 0x09, Timer = 0x3e, Target = 0x42,
    Module = 0x46, Resolution = 0x49, Strobe = 0x4a, Channels = 0x4e, Clamp = 0xed
};
enum Reason : unsigned { User, Timeout, Suspended, Thermal, Identity, InUse, Fault, Transfer };

// The published pack temperature is in hundredths of a degree. Refuse stale,
// unavailable or hot samples. This adds admission limits, never changes PMIC trips.
inline bool cool(const ShengThermalBoostSnapshot &s, uint64_t now, int pack, int ageMs, bool external) {
    if (!s.sample_count || !s.sample_ns || !s.period_ms || s.period_ms > 1000u ||
        now < s.sample_ns || now - s.sample_ns > 2000000000ull || s.over_any || s.pressure_level ||
        pack <= 0 || pack >= 4000 || ageMs < 0 || ageMs > (external ? 25000 : 80000)) return false;
    for (unsigned i = 0; i < 3; ++i)
        if (s.cpu_mc[i] < 0 || s.cpu_mc[i] >= 80000) return false;
    return s.gpu_mc >= 0 && s.gpu_mc < 80000 && s.mem_mc >= 0 && s.mem_mc < 80000;
}

struct Bus {
    br_arbiter arb;
    volatile uint32_t *observer, *channels;
    uint32_t mapped;
};

class Controller {
    int apid_ = -1;
    uint64_t started_ = 0;
    uint8_t target_ = 0;
    bool armed_ = false, channelAttempted_ = false, live_ = false;
    Reason reason_ = User;

    bool owns(const Bus &b) const {
        uint32_t count = 0;
        if (!b.observer || !b.channels || !b.arb.core || !b.arb.cnfg ||
            b.arb.ee != SHENG_LED_SPMI_EE || sheng_led_check_arbiter(&b.arb, nullptr, &count) ||
            b.mapped != count || apid_ < 0 || uint32_t(apid_) >= count) return false;
        const uint32_t map = b.arb.core[BR_APID_MAP / 4 + unsigned(apid_)];
        const uint32_t owner = b.arb.cnfg[BR_CNFG_OWNER / 4 + unsigned(apid_)];
        return ((map >> 8) & 0xfff) == Ppid && (owner & 7u) == b.arb.ee;
    }

    bool read(const Bus &b, uint8_t reg, uint8_t &value) const {
        return owns(b) && !br_read8(b.observer, &b.arb, apid_, reg, &value);
    }

    bool identified(const Bus &b) const {
        uint8_t type, subtype;
        return read(b, SHENG_LED_REG_PERPH_TYPE, type) && type == 0x18 &&
               read(b, SHENG_LED_REG_PERPH_SUBTYPE, subtype) && subtype == 0x07;
    }

    bool discover(const Bus &b) {
        uint32_t count = 0;
        if (!b.arb.core || !b.arb.cnfg || b.arb.ee != SHENG_LED_SPMI_EE ||
            sheng_led_check_arbiter(&b.arb, nullptr, &count) || b.mapped != count) return false;
        int owner = -1;
        apid_ = sheng_led_find_apid(&b.arb, count, Ppid, &owner);
        return owner == SHENG_LED_SPMI_EE && identified(b);
    }

    bool healthy(const Bus &b) const {
        uint8_t s1, s2, s3, timer;
        // Ch0 short/open, supply/current and all module thermal flags, ch0 timeout.
        // Refuse a pre-armed flash timer rather than disabling it for torch mode.
        return read(b, Status1, s1) && !(s1 & 3u) && read(b, Status2, s2) && !(s2 & 0x7fu) &&
               read(b, Status3, s3) && !(s3 & 1u) && read(b, Timer, timer) && !(timer & 0x80u);
    }

    // No write path to flash timers, current clamps, thermal trips, other sinks,
    // LPG, TRILED or PMIC scratch memory. All supported writes need readback.
    bool put(const Bus &b, uint8_t reg, uint8_t value) {
        uint8_t mask;
        switch (reg) {
        case Target: if (value > LimitCode) return false; mask = 0x7f; break;
        case Resolution: if (value != 1) return false; mask = 1; break;
        case Strobe: if (value != 1) return false; mask = 0x7f; break;
        case Module: mask = 0x80; break;
        case Channels: mask = 1; break;
        default: return false;
        }
        uint8_t old, check;
        if ((value & ~mask) || !read(b, reg, old)) return false;
        if (reg == Strobe || reg == Target || reg == Resolution) {
            uint8_t module, sinks;
            if (!read(b, Module, module) || (module & 0x80u) ||
                !read(b, Channels, sinks) || (sinks & 0x0fu)) return false;
        }
        if (reg == Channels && value && (old & 0x0f)) return false;
        if (reg == Module) {
            uint8_t sinks;
            if (!read(b, Channels, sinks) || (sinks & 0x0e) || ((sinks & 1u) && !channelAttempted_) ||
                (value && ((sinks & 1u) || (old & mask)))) return false;
        }
        const uint8_t next = uint8_t((old & ~mask) | value);
        if (old == next) return true;
        if (!owns(b)) return false;
        // A failed write can still have reached the peripheral. Only undo
        // enables we attempted, including during a concurrent camera start.
        if (reg == Module && value) armed_ = true;
        if (reg == Channels && value) channelAttempted_ = true;
        return !br_write8(b.channels, apid_, reg, next) && read(b, reg, check) && check == next;
    }

    bool configured(const Bus &b) const {
        uint8_t limit, step, current, sw;
        return read(b, Clamp, limit) && (limit & 0x7fu) >= target_ &&
               read(b, Resolution, step) && (step & 1u) &&
               read(b, Target, current) && (current & 0x7fu) == target_ &&
               read(b, Strobe, sw) && (sw & 0x7fu) == 1u;
    }

    bool lit(const Bus &b) const {
        uint8_t module, sinks;
        return identified(b) && healthy(b) && configured(b) &&
               read(b, Module, module) && (module & 0x80u) &&
               read(b, Channels, sinks) && (sinks & 0x0fu) == 1u;
    }

    bool clear(const Bus &b) {
        if (!identified(b)) return false;
        // If clearing ch0 failed, still try the master enable when no other
        // channel is using it. Re-read both gates before reporting a clean off.
        if (channelAttempted_) (void)put(b, Channels, 0);
        (void)put(b, Module, 0);
        uint8_t sinks, module;
        if (!read(b, Channels, sinks) || (channelAttempted_ && (sinks & 1u))) return false;
        return (sinks & 0x0fu) || (read(b, Module, module) && !(module & 0x80u));
    }

    bool refuse(Reason r) { reason_ = r; return false; }

public:
    int state() const { return live_ ? 1 : armed_ ? -1 : 0; }
    unsigned ma() const { return live_ ? (target_ + 1u) * StepMa : 0u; }
    Reason reason() const { return reason_; }
    unsigned remaining(uint64_t now) const {
        if (!live_ || now < started_ || now - started_ >= LimitNs) return 0;
        return unsigned((LimitNs - (now - started_) + 999999u) / 1000000u);
    }

    bool stop(const Bus &b, Reason why) {
        live_ = false;
        reason_ = why;
        if (armed_ && (clear(b) || clear(b))) armed_ = channelAttempted_ = false;
        return !armed_;
    }

    bool start(const Bus &b, uint64_t now, bool awake, bool safe) {
        // Repeated requests never extend a deadline or skip an outstanding off.
        if (armed_) return false;
        if (!awake) return refuse(Suspended);
        if (!safe || !now) return refuse(Thermal);
        if (!discover(b)) return refuse(Identity);
        uint8_t sinks, module, limit;
        if (!read(b, Channels, sinks) || !read(b, Module, module) || !read(b, Clamp, limit)) return refuse(Transfer);
        if ((sinks & 0x0fu) || (module & 0x80u)) return refuse(InUse);
        if (!healthy(b)) return refuse(Fault);
        target_ = uint8_t((limit & 0x7fu) < LimitCode ? (limit & 0x7fu) : LimitCode);
        if (!put(b, Strobe, 1) || !put(b, Target, target_) || !put(b, Resolution, 1) ||
            !configured(b) || !healthy(b)) return refuse(Transfer);
        started_ = now;
        if (!put(b, Module, 0x80) || !put(b, Channels, 1) || !lit(b)) {
            stop(b, Transfer);
            return false;
        }
        live_ = true;
        reason_ = User;
        return true;
    }

    void poll(const Bus &b, uint64_t now, bool awake, bool safe) {
        if (!armed_) return;
        if (!live_) { stop(b, reason_); return; }
        if (!awake) stop(b, Suspended);
        else if (!remaining(now)) stop(b, Timeout);
        else if (!safe) stop(b, Thermal);
        else if (!lit(b)) stop(b, Fault);
    }
};
} // namespace shengtorch
#endif
