/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Integer-only orientation filter. Axis signs follow the 26C5035r sheng
 * calibration in UniXNU-sheng PR 360 (634f8aa), not the keyboard cover. */
#ifndef SHENG_ORIENTATION_H
#define SHENG_ORIENTATION_H
#include "ShengRotation.h"
#include "QcomQshAls.h"

typedef struct {
    int32_t x, y, z;
    uint32_t samples, candidate;
    uint64_t first_ms, last_ms;
} ShengOrientationFilter;

static inline int sheng_orientation_axis(uint32_t bits, int32_t *axis)
{
    uint32_t value = 0;
    /* Use the signed magnitude of a float without enabling the kernel FPU. */
    if (!qsh_f32_bits_to_millilux(bits & 0x7fffffffu, &value) || value > 13240u) return 0;
    *axis = bits >> 31 ? -(int32_t)value : (int32_t)value;
    return 1;
}

static inline int32_t sheng_orientation_norm2(int32_t x, int32_t y, int32_t z)
{
    /* The decoder bounds each input by 13240 milli-m/s^2. */
    return x * x + y * y + z * z;
}

/* Return a direction only after a continuous dwell. Bad, flat or ambiguous
 * samples cancel the pending change. A delayed batch alone cannot satisfy time. */
static inline uint32_t sheng_orientation_sample(ShengOrientationFilter *f, const uint32_t *bits,
                                                uint32_t count, uint64_t now)
{
    int32_t x = 0, y = 0, z = 0;
    if (count != 3u || !sheng_orientation_axis(bits[0], &x) ||
        !sheng_orientation_axis(bits[1], &y) || !sheng_orientation_axis(bits[2], &z)) {
        f->samples = 0;
        return SHENG_ROTATION_UNKNOWN;
    }
    const int32_t norm = sheng_orientation_norm2(x, y, z);
    if (norm >= 800 * 800 && norm <= 1200 * 1200) {
        x = x * 9807 / 1000;
        y = y * 9807 / 1000;
        z = z * 9807 / 1000;
    } else if (norm < 6865 * 6865 || norm > 13239 * 13239) {
        f->samples = 0;
        return SHENG_ROTATION_UNKNOWN;
    }
    if (!f->last_ms || now < f->last_ms || now - f->last_ms > 350u) {
        f->x = x;
        f->y = y;
        f->z = z;
        f->samples = 0;
    } else {
        f->x = (f->x + x) / 2;
        f->y = (f->y + y) / 2;
        f->z = (f->z + z) / 2;
    }
    f->last_ms = now;
    const int32_t ax = f->x < 0 ? -f->x : f->x, ay = f->y < 0 ? -f->y : f->y;
    const int32_t major = ax > ay ? ax : ay, minor = ax > ay ? ay : ax;
    if (sheng_orientation_norm2(f->x, f->y, f->z) < 6865 * 6865 ||
        z > 8042 || z < -8042 || f->z > 8042 || f->z < -8042 ||
        major < 4000 || major * 100 < minor * 196) {
        f->samples = 0;
        return SHENG_ROTATION_UNKNOWN;
    }
    const uint32_t angle = ax > ay ? (f->x > 0 ? 0u : 180u) : (f->y > 0 ? 90u : 270u);
    if (!f->samples || f->candidate != angle) {
        f->candidate = angle;
        f->samples = 1;
        f->first_ms = now;
    } else if (f->samples < 5u) {
        ++f->samples;
    }
    return f->samples >= 5u && now - f->first_ms >= 350u ? angle : SHENG_ROTATION_UNKNOWN;
}
#endif
