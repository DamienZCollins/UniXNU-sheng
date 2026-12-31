/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include "RotationPolicy.h"

typedef struct {
    int shown, requested;
    uint32_t count;
    unsigned calls, ticks;
    int refuse, lost, manual, noProgress, frozen, restore;
} MockDisplay;

static int read_panel(void *ctx, uint32_t *count)
{
    MockDisplay *d = ctx;
    if (d->lost) return -1;
    *count = d->count;
    return d->shown;
}
static int change_panel(void *ctx, uint32_t angle)
{
    MockDisplay *d = ctx;
    ++d->calls;
    if (d->refuse) return 0;
    d->requested = (int)angle;
    return 1;
}
static void wait_panel(void *ctx, unsigned ms)
{
    MockDisplay *d = ctx;
    assert(ms == 100u);
    ++d->ticks;
    if (d->manual) d->shown = 180;
    else if (!d->noProgress || (d->restore && d->calls == 2u)) d->shown = d->requested;
    if (!d->frozen || (d->restore && d->calls == 2u)) ++d->count;
}

static void test_change(void)
{
    MockDisplay d = {.count = 10};
    const RotationIO io = {&d, read_panel, change_panel, wait_panel};
    assert(rotation_apply(&io, -1) == SR_UNAVAILABLE && d.calls == 0);
    assert(rotation_apply(&io, 89) == SR_UNAVAILABLE && d.calls == 0);
    assert(rotation_apply(&io, 0) == SR_OK && d.calls == 0);
    d.lost = 1;
    assert(rotation_apply(&io, 90) == SR_UNAVAILABLE && d.calls == 0);
    d = (MockDisplay){.count = 10, .refuse = 1};
    assert(rotation_apply(&io, 90) == SR_REJECTED && d.calls == 1 && d.shown == 0);
    d = (MockDisplay){.count = 10};
    assert(rotation_apply(&io, 90) == SR_OK && d.calls == 1 && d.shown == 90);
    d = (MockDisplay){.count = 10, .manual = 1};
    assert(rotation_apply(&io, 90) == SR_MANUAL && d.shown == 180 && d.calls == 1);
    d = (MockDisplay){.count = 10, .frozen = 1, .restore = 1};
    assert(rotation_apply(&io, 270) == SR_RESTORED && d.shown == 0 && d.calls == 2);
    d = (MockDisplay){.count = 10, .noProgress = 1, .restore = 1};
    assert(rotation_apply(&io, 270) == SR_RESTORED && d.shown == 0 && d.calls == 2);
    d = (MockDisplay){.count = 10, .frozen = 1};
    assert(rotation_apply(&io, 270) == SR_UNCONFIRMED && d.calls == 2 && d.ticks == 60);
    d = (MockDisplay){.shown = 90, .frozen = 1};
    assert(rotation_apply(&io, 270) == SR_UNAVAILABLE && d.calls == 0);
    assert(rotation_apply(&io, 0) == SR_UNCONFIRMED && d.calls == 1 && d.shown == 0);
}

static void test_cover(void)
{
    RotationPolicy p;
    rotation_policy_init(&p);
    assert(rotation_target(&p, 0, SR_UNKNOWN, 0, 90) < 0);
    assert(rotation_target(&p, 10, SR_DETACHED, 0, -1) < 0);
    assert(rotation_target(&p, 20, SR_DETACHED, 0, 90) == 90);
    p.shown = 90; /* confirmed change */
    assert(rotation_target(&p, 30, SR_DETACHED, 90, 90) < 0);
    assert(rotation_target(&p, 40, SR_DETACHED, 180, 90) < 0); /* changed manually */
    assert(rotation_target(&p, 50, SR_DETACHED, 180, 90) < 0);
    assert(rotation_target(&p, 60, SR_DETACHED, 180, 270) == 270);
    p.failed = 270;
    assert(rotation_target(&p, 70, SR_DETACHED, 180, 270) < 0);
    assert(rotation_target(&p, 80, SR_ATTACHED, 180, 270) == 0);
    p.shown = 0;
    assert(rotation_target(&p, 90, SR_UNKNOWN, 0, 270) < 0);
    assert(rotation_target(&p, 100, SR_DETACHED, 0, 270) < 0);
    assert(rotation_target(&p, 1599, SR_DETACHED, 0, 270) < 0);
    assert(rotation_target(&p, 1600, SR_DETACHED, 0, 270) == 270);
}

static void test_touch(void)
{
    const uint32_t xmax = 30479u, ymax = 20319u;
    const uint32_t corners[][2] = {{0,0},{xmax,0},{xmax,ymax},{0,ymax}};
    for (unsigned i = 0; i < 4; ++i) {
        for (unsigned q = 0; q < 4; ++q) {
            uint32_t x = corners[i][0], y = corners[i][1];
            sheng_rotate_xy(q * 90u, xmax, ymax, &x, &y);
            assert(x == corners[(i + q) & 3][0] && y == corners[(i + q) & 3][1]);
        }
    }
    for (uint32_t i = 0; i <= xmax; ++i) {
        uint32_t x = i, y = i % (ymax + 1);
        sheng_rotate_xy(90, xmax, ymax, &x, &y);
        assert(x <= xmax && y <= ymax);
        sheng_rotate_xy(270, xmax, ymax, &x, &y);
        assert(x <= i + 1u && x + 1u >= i && y == i % (ymax + 1));
    }
    uint32_t x = 60000u, y = 90000u;
    sheng_rotate_xy(0, xmax, ymax, &x, &y);
    assert(x == 60000u && y == 90000u);
    sheng_rotate_xy(180, xmax, ymax, &x, &y);
    assert(!x && !y);
}

int main(void)
{
    test_change();
    test_cover();
    test_touch();
    puts("PASS rotation, frame confirmation, rollback, cover, manual hold and fixed-range HID mapping");
    return 0;
}
