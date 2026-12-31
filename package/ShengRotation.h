/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Shared by the 26C5035r console agent and the sheng ALS, touch and pen paths. */
#ifndef SHENG_ROTATION_H
#define SHENG_ROTATION_H
#include <stdint.h>

#define SHENG_ROTATION_KEY "ShengRotationCommand"
#define SHENG_ORIENTATION_KEY "ShengOrientation"
#define SHENG_ROTATION_SHOWN_KEY "ShengDisplayRotation"
#define SHENG_ROTATION_TOUCH_KEY "ShengTouchRotation"
#define SHENG_ROTATION_LATCH_KEY "ShengDisplayLatches"
#define SHENG_WARMTH_KEY "ShengPanelWarmth"
#define SHENG_WARMTH_STATUS_KEY "ShengPanelWarmthStatus"
#define SHENG_AMBIENT_KEY "ShengAmbientTone"
#define SHENG_AMBIENT_KELVIN_KEY "ShengAmbientKelvin"
#define SHENG_AMBIENT_TARGET_KEY "ShengAmbientTarget"
#define SHENG_ROTATION_SERVICE "ShengAlsHidService"

enum {
    SHENG_ROTATION_ANGLE = 511u, /* low bits are CGDisplayRotation in clockwise degrees */
    SHENG_ROTATION_SUBSCRIBE = 512u,
    SHENG_ROTATION_COMPENSATE = 1024u,
    SHENG_ROTATION_UNKNOWN = 511u,
    SHENG_ROTATION_LEASE_MS = 4000u
};

static inline int sheng_rotation_valid(uint64_t degrees)
{
    return degrees == 0u || degrees == 90u || degrees == 180u || degrees == 270u;
}

/* A write without SUBSCRIBE or COMPENSATE releases the lease. */
static inline int sheng_rotation_command_valid(uint64_t value)
{
    return value < 2048u && sheng_rotation_valid(value & SHENG_ROTATION_ANGLE);
}

/* Rotate physical coordinates in a fixed HID descriptor. The short and long axes
 * keep their own logical ranges even when the system displays portrait content.
 * Call after board-specific inversion and only when the OS does not rotate HID. */
static inline void sheng_rotate_xy(uint32_t degrees, uint32_t xmax, uint32_t ymax,
                                   uint32_t *x, uint32_t *y)
{
    if (!xmax || !ymax || !degrees || !sheng_rotation_valid(degrees)) return;
    const uint32_t a = *x > xmax ? xmax : *x;
    const uint32_t b = *y > ymax ? ymax : *y;
    if (degrees == 180u) {
        *x = xmax - a;
        *y = ymax - b;
    } else {
        const uint32_t u = degrees == 90u ? ymax - b : b;
        const uint32_t v = degrees == 90u ? a : xmax - a;
        *x = (uint32_t)(((uint64_t)u * xmax + ymax / 2u) / ymax);
        *y = (uint32_t)(((uint64_t)v * ymax + xmax / 2u) / xmax);
    }
}

#ifdef __cplusplus
extern "C" {
#endif
/* The driver publishes an observed angle. Compensation defaults to zero because
 * WindowServer normally rotates this display's paired HID service itself. */
uint32_t sheng_display_rotation(void);
uint32_t sheng_touch_rotation(void);
uint32_t sheng_orientation_read(void);
int sheng_rotation_request(uint32_t command);
int sheng_ambient_request(uint32_t command);
uint32_t sheng_ambient_kelvin(void);
uint32_t sheng_ambient_warmth(uint32_t fallback);
int sheng_orientation_service(void);
void sheng_orientation_wake(void);
void sheng_als_link_down(void);
#ifdef __cplusplus
}
#endif
#endif
