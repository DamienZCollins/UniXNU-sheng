// SPDX-License-Identifier: BSD-2-Clause-Patent
// Run the probe's scan-mode and wait paths against the real Novatek protocol.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "../TouchLid.h"
#include "../TouchDoze.h"
#include "../TouchPen.h"
#include "../TouchPenStroke.h"
extern "C" {
#include "NvtProtocol.h"
#include "NvtTouchCore.h"
}
#include "pen-globals.inc"
} // namespace

static uint64_t now, alarmAt;
static bool resting, injectIrq;
enum { TouchFrameReady = 1, TouchDisplayWake = 2, TouchPowerChanged = 4, TouchLidChanged = 8 };
static uint32_t gTouchWork;
static int gTouchCharger = -1;
static uint64_t mach_absolute_time() { return now; }
#include "pen-link.inc"
static uint64_t penTicksToNs(uint64_t t) { return t; }
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *ticks) { *ticks = ns; }
static bool touchResting() { return resting; }
using event_t = void *;
enum { THREAD_WAITING, THREAD_UNINT, THREAD_AWAKENED, THREAD_CONTINUE_NULL };
static int assert_wait_deadline(event_t event, int, uint64_t deadline) {
    assert(event == &gTouchWork);
    alarmAt = deadline;
    if (injectIrq) gTouchWork = TouchFrameReady;
    return THREAD_WAITING;
}
static int assert_wait(event_t event, int flag) { return assert_wait_deadline(event, flag, 0); }
static int current_thread() { return 1; }
static void clear_wait(int, int) { assert(gTouchWork); alarmAt = 0; }
static void thread_block(int) {
    assert(!gTouchWork);
    if (alarmAt > now) now = alarmAt;
}

struct Chip {
    bool rejectEnable, rejectModel, rejectActive, rejectFinger, rejectReload, stylus, game;
    unsigned attempts, rollbacks, reloads;
    uint8_t status;
};
static int transfer(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    Chip &chip = *static_cast<Chip *>(ctx);
    if (tx[0] == 0xff) return 0;
    if (rx) {
        memset(rx, 0, len);
        if (tx[0] == NVT_EVENT_HOST_CMD) rx[2] = chip.status;
        return 0;
    }
    if (tx[0] != (NVT_EVENT_HOST_CMD | 0x80)) return 0;
    chip.status = 0;
    if (tx[1] == 0x7b) {
        assert(len == 3 && tx[2] == 1 && chip.stylus);
        if (chip.rejectModel) chip.status = 0x7b;
    } else if (tx[1] == 0xbf) {
        assert(len == 6);
        if (tx[2] == 0x04) {
            if (tx[4]) {
                ++chip.attempts;
                assert(!chip.game);
                if (chip.rejectEnable) return -1;
            } else {
                ++chip.rollbacks;
                if (chip.rejectFinger) return -1;
            }
            chip.stylus = tx[4] != 0;
        }
        if (tx[2] == 0x01 && tx[4] == 1 && chip.stylus && chip.rejectActive) return -1;
        if (tx[2] == 0x0f) chip.game = tx[4] != 0;
    }
    return 0;
}
static void delay(void *, unsigned ms) { now += uint64_t(ms) * 1000000u; }
static int reloadChip(nvt_chip *chip, int *) {
    Chip &bus = *static_cast<Chip *>(chip->bus->ctx);
    ++bus.reloads;
    if (bus.rejectReload) return NVT_ERR_BUS;
    bus.rejectFinger = false;
    bus.game = bus.stylus = false;
    return 0;
}
#define nvt_download_firmware reloadChip
#define IOLog(...) ((void)0)
static nvt_touch_core touchCore;
static const nvt_contact kNoContacts[1] = {};
static unsigned fingers, fingerUps;
static void publish(unsigned count, const nvt_contact *) {
    if (!count && fingers) ++fingerUps;
    fingers = count;
}

enum Scenario { Default, Transient, EnableFailure, ActiveFailure, Persistent, RollbackFailure, ReloadFailure, WakeFailure, Lid };

static void check(Scenario scenario) {
    Chip chip{};
    chip.rejectModel = scenario != WakeFailure && scenario != ActiveFailure;
    chip.rejectActive = scenario == ActiveFailure;
    chip.rejectEnable = scenario == EnableFailure;
    chip.rejectReload = scenario == ReloadFailure;
    chip.rejectFinger = scenario == RollbackFailure || chip.rejectReload;
    nvt_map map{};
    map.event_buf = 0x11c400;
    nvt_bus bus{&chip, transfer, delay};
    uint8_t tx[128]{}, rx[128]{};
    struct { nvt_chip chip; nvt_touch_core *core; } obj{}, *s = &obj;
    s->core = &touchCore;
    s->chip.bus = &bus;
    s->chip.map = &map;
    s->chip.scratch = tx;
    s->chip.rxbuf = rx;
    now = 1000000;
    alarmAt = gTouchWork = 0;
    resting = injectIrq = false;
    const unsigned requestedPenMode = scenario == Default ? 0u : 4u;
    unsigned penMode = requestedPenMode, penModel = 1, penInit = 0;
    const int penInitRc = penMode ? nvt_set_pen_mode(&s->chip, 1) : 0;
    const bool highResponse = true;
    bool hadContacts = false;
    unsigned releases = 0;
    penStroke::StrokeState penStrokeState{};
    shengPen::PalmCooldown penPalmCooldown{};
    const auto releasePen = [&](uint64_t ns) {
        assert(penMode == requestedPenMode && penMode != 0 && ns == now);
        penStrokeState.releaseRange(ns);
        ++releases;
    };
    touch_lid_feed lidFeed{};
    touch_doze_state doze{};
    nvt_fw_info info{};
    int fw = 0;
    uint32_t lastCounter = 0, native_touch_contacts = 0, native_touch_wake_diag[6]{}, native_touch_filter[5]{};
#include "pen-modes.inc"
    (void)syncModes();
    const auto step = [&](uint32_t event = 0) {
        gTouchWork = event;
#include "pen-wait.inc"
        const uint32_t work = __atomic_exchange_n(&gTouchWork, 0u, __ATOMIC_ACQ_REL);
        do {
#include "pen-step.inc"
        } while (false);
    };
    assert(!lastAuxResetTicks && !busErrors && !auxFrameRun && !badHeaders && !native_touch_contacts && !lastCounter);
    if (scenario == Default) {
        step();
        assert(!alarmAt && !chip.attempts && !penMode && fingerModeConfirmed && chip.game);
        return;
    }
    if (scenario == WakeFailure) {
        assert(penMode == 4 && chip.stylus);
        penStrokeState.inRange = true;
        penPalmCooldown.arm(now);
        chip.rejectModel = true;
        armPenReapply();
        step(TouchDisplayWake);
        assert(releases == 1 && !penStrokeState.inRange && !penPalmCooldown.untilNs);
    }
    const int expected = chip.rejectEnable || chip.rejectActive ? NVT_ERR_BUS : NVT_ERR_TIMEOUT;
    assert(!penMode && gPenDiag.cmdRc == expected && penRetryAt > now);
    assert(chip.attempts == (scenario == WakeFailure ? 2u : 1u));
    assert(!chip.game && (chip.rejectFinger || (!chip.stylus && fingerModeConfirmed)));
    if (scenario == Lid) {
        resting = true;
        step(TouchLidChanged);
        step();
        assert(!alarmAt && chip.attempts == 1);
        resting = chip.rejectModel = false;
        step(TouchLidChanged);
        assert(chip.attempts == 2 && penMode == 4 && !penRetryAt);
        return;
    }
    const uint64_t retry = penRetryAt;
    now = retry - 1;
    injectIrq = true;
    step();
    injectIrq = false;
    assert(!alarmAt && penRetryAt == retry && !penMode);
    if (scenario == Transient || scenario == WakeFailure || scenario == EnableFailure) {
        chip.rejectEnable = chip.rejectModel = false;
        step();
        assert(alarmAt == retry && !penRetryAt && penMode == 4 && !gPenDiag.cmdRc && chip.stylus && !chip.game);
        step();
        assert(!alarmAt && !chip.reloads);
        return;
    }
    for (unsigned i = 2; i <= 4; ++i) {
        const auto due = penRetryAt;
        step();
        assert(due && alarmAt == due && chip.attempts == i && !penMode);
    }
    step();
    assert(!alarmAt && !penModeNeedsReapply && !penRetryAt && chip.attempts == 4);
    if (scenario == ReloadFailure) {
        assert(chip.reloads == 1 && !fingerModeConfirmed && gPenDiag.cmdRc == NVT_ERR_BUS);
        for (unsigned i = 0; i < 10; ++i) step();
        assert(!alarmAt && chip.reloads == 1 && chip.attempts == 4);
        return;
    }
    assert(!chip.stylus && chip.game && fingerModeConfirmed && chip.rollbacks >= 4);
    assert(chip.reloads == (scenario == RollbackFailure ? 1u : 0u));
    chip.rejectActive = chip.rejectModel = false;
    if (scenario == Persistent) {
        armPenReapply();
        step(TouchDisplayWake);
    } else {
        assert(!restoreScan(true, true));
    }
    assert(penMode == 4 && chip.attempts == 5 && chip.stylus && !chip.game);
}

static unsigned displayAngle, touchAngle;
extern "C" uint32_t sheng_display_rotation() { return displayAngle; }
extern "C" uint32_t sheng_touch_rotation() { return touchAngle; }
static uint64_t pressureAt;
static uint32_t pressure, buttons;
static bool connected;
bool __attribute__((weak)) native_hid_pen_ble_sample(uint32_t *p, uint64_t *ts, uint32_t *b) {
    *p = pressure;
    *ts = pressureAt;
    *b = buttons;
    return connected;
}
struct Report { int x, y; unsigned force, flags; int tx, ty; };
static Report last;
static unsigned reports, rejectReports;
int __attribute__((weak)) sheng_pen_hid_report(int x, int y, unsigned force, unsigned flags, int tx, int ty) {
    if (rejectReports) { --rejectReports; return 0; }
    last = {x, y, force, flags, tx, ty};
    ++reports;
    return 1;
}
bool __attribute__((weak)) native_hid_pen_report(int x, int y, unsigned force, unsigned flags, int tx, int ty) {
    return sheng_pen_hid_report(x, y, force, flags, tx, ty) != 0;
}
static uint64_t touchTicks() { return now; }
static void put16(uint8_t *where, unsigned value) {
    where[0] = uint8_t(value);
    where[1] = uint8_t(value >> 8);
}

static void checkFrames() {
    constexpr uint64_t ms = 1000000;
    struct {
        uint8_t frame[NVT_THP_FRAME_LEN];
        int16_t matrix[NVT_NODES];
        nvt_touch_core *core;
        unsigned bad, lastType;
        int mn, mx;
    } session{}, *s = &session;
    s->core = &touchCore;
    nvt_touch_reset(s->core);
    unsigned penMode = 4, native_touch_contacts = 0, native_touch_filter[5]{};
    unsigned native_touch_valid = 0, native_touch_loop_step = 0, lastCounter = ~0u;
    bool hadContacts = false, gScriptedDown = false;
    bool fingerModeConfirmed = true;
    const auto touchTickleUserActivity = [] {};
#include "pen-output.inc"
    const auto expire = [&] {
#include "pen-expire.inc"
    };
    auto *payload = s->frame + NVT_THP_HEADER_LEN;
    unsigned counter = 0;
    const auto process = [&] {
        put16(payload + 2, ++counter);
        put16(payload + 12, 0xffff);
        memset(payload + 16, 0xff, 4);
        assert(nvt_frame_header_valid(s->frame));
        do {
#include "pen-frame.inc"
            (void)processAt;
            (void)merges;
            (void)healed;
#include "pen-finger.inc"
            if (n >= 0 && touch_should_publish(n, &hadContacts)) {
                native_touch_contacts = unsigned(n);
                publish(unsigned(n), out);
            }
        } while (false);
    };
    const auto matrix = [&](unsigned type, bool finger, bool corrupt = false) {
        memset(payload, 0, NVT_THP_PAYLOAD_LEN);
        payload[24] = uint8_t(type);
        auto *p = s->frame + NVT_THP_MATRIX_OFFSET;
        for (unsigned i = 0; i < NVT_NODES; ++i) put16(p + 2 * i, 10000);
        if (finger) {
            put16(p + 2 * (20 * NVT_COLUMNS + 15), 10800);
            put16(p + 2 * (20 * NVT_COLUMNS + 16), 10400);
        }
        if (corrupt) put16(p, 0xffff);
        process();
    };
    const auto pen = [&](unsigned strength, unsigned column = 30) {
        memset(payload, 0, NVT_THP_PAYLOAD_LEN);
        payload[NVT_THP_DATA_TYPE] = NVT_DATA_TYPE_STYLUS;
        auto *p = payload + shengPen::planeOffset;
        put16(p + 2 * (20 * 12 + 4), strength);
        put16(p + shengPen::planeBytes + 2 * (3 * 60 + column), strength);
        put16(p + 2 * shengPen::planeBytes + 2 * (19 * 12 + 4), strength);
        put16(p + 3 * shengPen::planeBytes + 2 * (3 * 60 + column + 1), strength);
        process();
    };

    now = 1000 * ms;
    connected = true;
    matrix(2, false);
    matrix(4, true);
    assert(fingers == 1 && hadContacts);
    // A 0x1d header alone is not proof of pen activity.
    pen(0);
    assert(fingers == 1 && !fingerUps && !penPalmCooldown.untilNs);
    displayAngle = 90;
    pressureAt = now;
    pressure = 500;
    buttons = 1;
    pen(1200);
    assert(!fingers && !hadContacts && fingerUps == 1 && !native_touch_contacts);
    assert(reports == 1 && last.flags == 7 && last.force == pressure);
    assert(last.x == 15490 && last.y == 9759 && last.tx == -15 && last.ty == 15);
    const auto down = last;
    now += 4 * ms;
    matrix(7, false);
    matrix(4, true, true);
    matrix(4, true);
    assert(penStrokeState.tipDown && reports == 1 && !fingers);
    now += 4 * ms;
    pen(1200);
    assert(last.flags == 7 && reports == 2);
    // An apparent lift far from the contact must not draw a hook on either frame.
    displayAngle = touchAngle = 180;
    now += 4 * ms;
    pen(400, 42);
    assert(last.x == down.x && last.y == down.y && penStrokeState.tipDown);
    now += 4 * ms;
    pen(400, 44);
    assert(!(last.flags & shengPen::tip) && !last.force && last.x == down.x && last.y == down.y);
    assert(last.tx == down.tx && last.ty == down.ty);
    // A continuous switch back to matrix scans must not leave a pen in range.
    now += 8 * ms;
    matrix(4, true);
    now += 8 * ms;
    matrix(4, true);
    assert(!penStrokeState.inRange && !last.flags && !fingers);
    now += shengPen::palmCooldownNs;
    pen(0);
    matrix(4, true);
    assert(fingers == 1 && native_touch_contacts == 1 && fingerUps == 1);
    matrix(4, false);
    assert(!fingers && fingerUps == 2);

    // Failure to hand off the first down must not convert hover noise into a drag.
    pressureAt = now;
    rejectReports = 1;
    pen(1200);
    assert(!penStrokeState.inRange && !penStrokeState.tipDown && !reportedTip);
    now += 4 * ms;
    pressure = 120;
    pressureAt = now;
    pen(400);
    assert(last.flags == 5 && !last.force);
    assert(last.x == shengPen::longMax - down.x && last.y == shengPen::shortMax - down.y);
    assert(last.tx == -15 && last.ty == -15);
    // A failed down after a successful hover has the same recovery requirement.
    now += 4 * ms;
    pressure = 500;
    pressureAt = now;
    rejectReports = 1;
    pen(1200);
    assert(!penStrokeState.tipDown && !reportedTip);
    now += 4 * ms;
    pressureAt = now;
    pen(1200);
    assert(last.flags == 7 && penStrokeState.tipDown);
    rejectReports = 1;
    now += 155 * ms;
    expire();
    assert(!last.flags && !last.force && !penStrokeState.inRange && gPenDiag.hidFailures == 3);
    const auto released = reports;
    expire();
    releasePen(now);
    assert(reports == released && native_touch_valid && native_touch_loop_step && fingerModeConfirmed);
    // A lost IRQ and a late delivery of the first matrix must not restart
    // a fresh 250 ms block after the last real position.
    now += 95 * ms;
    matrix(4, true);
    assert(fingers == 1);
    matrix(4, false);
    // Edge contact can bridge 300 ms with fresh force. Real fingers
    // still regain the panel after 250 ms without a pen position.
    now += 4 * ms;
    pressureAt = now;
    pen(1200, 0);
    assert(penStrokeState.edgeStarted && reportedTip);
    now += 249 * ms;
    pressureAt = now;
    expire();
    matrix(4, true);
    assert(!fingers && reportedTip);
    now += ms;
    pressureAt = now;
    matrix(4, true);
    assert(fingers == 1 && !reportedTip && !last.flags);
    matrix(4, false);
    // The HID endpoint also closes contact if a drag allocation fails.
    now += 4 * ms;
    pressureAt = now;
    pen(1200);
    assert(reportedTip);
    rejectReports = 1;
    now += 4 * ms;
    pen(1200, 32);
    assert(!reportedTip && !last.flags && !penStrokeState.inRange && gPenDiag.hidFailures == 4);
    now += 4 * ms;
    pen(1200, 33);
    assert(!reportedTip && !last.force);
    puts("PASS Novatek THP interleaving, palm handoff, tilt, lift and HID failure recovery");
}

int main() {
    check(Default);
    check(Transient);
    check(EnableFailure);
    check(ActiveFailure);
    check(Persistent);
    check(RollbackFailure);
    check(ReloadFailure);
    check(WakeFailure);
    check(Lid);
    checkFrames();
    puts("PASS Novatek pen retry deadlines, lost IRQ, partial command rollback, finger recovery and wake");
}
