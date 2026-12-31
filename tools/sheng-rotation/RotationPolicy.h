/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef SHENG_ROTATION_POLICY_H
#define SHENG_ROTATION_POLICY_H
#include "ShengRotation.h"

enum { SR_UNKNOWN = -1, SR_DETACHED = 0, SR_ATTACHED = 1 };
typedef struct {
    int cover, shown, manual, manualSensor, failed;
    uint64_t allowAfter;
} RotationPolicy;

static inline void rotation_policy_init(RotationPolicy *p)
{
    p->cover = p->shown = p->manualSensor = p->failed = SR_UNKNOWN;
    p->manual = 0;
    p->allowAfter = 0;
}

/* Preserve a manual change until the tablet changes orientation. Never
 * assume that losing a previously attached keyboard means detach. */
static inline int rotation_target(RotationPolicy *p, uint64_t now, int cover, int shown, int sensor)
{
    if (!sheng_rotation_valid((uint32_t)shown)) return SR_UNKNOWN;
    if (cover != SR_UNKNOWN && p->cover != cover) {
        if (p->cover == SR_ATTACHED) p->allowAfter = now + 1500u;
        p->cover = cover;
        p->manual = 0;
    } else if (p->shown >= 0 && shown != p->shown && cover != SR_ATTACHED) {
        p->manual = 1;
        p->manualSensor = sensor;
    }
    p->shown = shown;
    if (cover == SR_UNKNOWN || now < p->allowAfter) return SR_UNKNOWN;
    if (cover == SR_ATTACHED) sensor = 0;
    if (!sheng_rotation_valid((uint32_t)sensor)) return SR_UNKNOWN;
    if (p->manual) {
        if (!sheng_rotation_valid((uint32_t)p->manualSensor)) p->manualSensor = sensor;
        if (p->manualSensor == sensor) return SR_UNKNOWN;
        p->manual = 0;
    }
    if (p->failed == sensor) return SR_UNKNOWN;
    p->failed = SR_UNKNOWN;
    return shown == sensor ? SR_UNKNOWN : sensor;
}

typedef struct {
    void *ctx;
    int (*read)(void *, uint32_t *latches); /* observed degrees, negative on loss */
    int (*set)(void *, uint32_t degrees);   /* nonzero if the API accepted the request */
    void (*wait)(void *, unsigned ms);
} RotationIO;

enum { SR_OK, SR_UNAVAILABLE, SR_REJECTED, SR_RESTORED, SR_UNCONFIRMED, SR_MANUAL };

/* A successful setter alone does not confirm presentation. Require the
 * observed angle and a new DPU latch. Do not overwrite a third, manual angle.
 * A failed change gets one bounded attempt to restore the last known angle. */
static inline int rotation_apply(const RotationIO *io, int target)
{
    uint32_t before = 0;
    const int old = io->read(io->ctx, &before);
    if (!sheng_rotation_valid((uint32_t)target) || !sheng_rotation_valid((uint32_t)old))
        return SR_UNAVAILABLE;
    if (old == target) return SR_OK;
    if (!before && target != 0) return SR_UNAVAILABLE;
    const int accepted = io->set(io->ctx, (uint32_t)target);
    uint32_t count = before;
    for (unsigned i = 0; i < 30u; ++i) {
        io->wait(io->ctx, 100u);
        const int shown = io->read(io->ctx, &count);
        if (shown == target && count && count != before) return SR_OK;
        if (shown >= 0 && shown != old && shown != target) return SR_MANUAL;
        if (!accepted && shown == old) return SR_REJECTED;
    }
    /* A manual rescue to native landscape is allowed even when the frame
     * counter is unavailable. Never reapply a failed portrait mode then. */
    if (!before && target == 0) return SR_UNCONFIRMED;
    if (!io->set(io->ctx, (uint32_t)old)) return SR_UNCONFIRMED;
    before = count;
    for (unsigned i = 0; i < 30u; ++i) {
        io->wait(io->ctx, 100u);
        const int shown = io->read(io->ctx, &count);
        if (shown == old && count && count != before) return SR_RESTORED;
        if (shown >= 0 && shown != target && shown != old) return SR_MANUAL;
    }
    return SR_UNCONFIRMED;
}

#endif
