/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef SHENG_AUDIO_ROUTE_H
#define SHENG_AUDIO_ROUTE_H

#include <stdint.h>
#include "ShengAudioAbi.h"

/* The DSP takes two program channels even when it drives four TDM slots.
 * Reverse the stereo image in inverted landscape. In portrait the two
 * physical groups are above and below the listener, so center the image.
 * Crossfade over 20 ms for a full reversal, including across period edges. */
enum { ShengAudioSwapFrames = SHENG_AUDIO_RATE / 50u };

static inline uint32_t sheng_audio_swap_target(uint32_t degrees) {
    if (degrees == 180) return ShengAudioSwapFrames;
    if (degrees == 90 || degrees == 270) return ShengAudioSwapFrames / 2;
    return 0;
}

static inline void sheng_audio_rotate(uint32_t *mix, int16_t *pcm, uint32_t frames, uint32_t degrees) {
    const int32_t target = (int32_t)sheng_audio_swap_target(degrees);
    int32_t weight = (int32_t)*mix;
    if (!weight && !target) return;
    for (uint32_t i = 0; i < frames; ++i, pcm += 2) {
        weight += (weight < target) - (weight > target);
        const int32_t l = pcm[0], r = pcm[1], direct = ShengAudioSwapFrames - weight;
        pcm[0] = (int16_t)((direct * l + weight * r) / ShengAudioSwapFrames);
        pcm[1] = (int16_t)((direct * r + weight * l) / ShengAudioSwapFrames);
    }
    *mix = (uint32_t)weight;
}

/* Optional soft gate for quiet intervals on AMIC3. Process each sample once
 * before it fans out to HAL clients. At 48 kHz, peaks above -48 dBFS open
 * the gate in 5 ms. Hold for 120 ms, then take 100 ms to attenuate by 12 dB.
 * No makeup gain. Bypass ramps back to unity without discarding samples. */
typedef struct {uint32_t attenuation, hold;} ShengMicGate;

static inline int16_t sheng_audio_gate_sample(ShengMicGate *gate, int16_t sample, int enabled) {
    const int32_t v = sample;
    if (!enabled) gate->hold = 0;
    else if (v >= 128 || v <= -128) gate->hold = 5760;
    if (!enabled || gate->hold) {
        if (gate->hold) --gate->hold;
        gate->attenuation = gate->attenuation > 20 ? gate->attenuation - 20 : 0;
    } else if (gate->attenuation < 4800) {
        ++gate->attenuation;
    }
    return (int16_t)(v * (6400 - (int32_t)gate->attenuation) / 6400);
}
#endif
