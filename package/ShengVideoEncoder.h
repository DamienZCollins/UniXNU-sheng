// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef SHENG_VIDEO_ENCODER_H
#define SHENG_VIDEO_ENCODER_H

#include <stdint.h>

// Encoder replies handed to the guest queue, independent of decoder traffic.
struct sheng_video_encoder_stats {
    uint32_t starts, accepted, queued, errors, dropped;
};

#ifdef __cplusplus
extern "C"
#endif
int sheng_video_encoder_snapshot(struct sheng_video_encoder_stats *out);

#endif
