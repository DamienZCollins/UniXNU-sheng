// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan tests for hal/ShengAudioMic.h (input latency/safety offset, gain curve, ring wrap, underrun silence).
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "../../hal/ShengAudioMic.h"
#include "ShengAudioRoute.h"

int main(void)
{
    /* Input latency & safety offset stay decoupled from 300 ms output lead */
    assert(SHENG_AUDIO_MIC_LATENCY_FRAMES == 960u);
    assert(SHENG_AUDIO_MIC_SAFETY_FRAMES == 1920u);

    /* Gain curve: 0 -> mute, 0.75 -> 0 dB (1.0x), 1.0 -> +12 dB (~3.98x) */
    assert(sheng_mic_linear_gain(0.0f) == 0.0f);
    assert(fabsf(sheng_mic_volume_to_db(SHENG_AUDIO_MIC_DEFAULT_SCALAR) - 0.0f) < 1e-5f);
    assert(fabsf(sheng_mic_linear_gain(SHENG_AUDIO_MIC_DEFAULT_SCALAR) - 1.0f) < 1e-5f);
    assert(fabsf(sheng_mic_volume_to_db(1.0f) - 12.0f) < 1e-5f);
    assert(fabsf(sheng_mic_db_to_scalar(0.0f) - 0.75f) < 1e-5f);
    assert(sheng_mic_db_to_scalar(-40.0f) == 0.0f);
    assert(sheng_mic_db_to_scalar(20.0f) == 1.0f);

    /* Ring wrap-around & saturation */
    int16_t ring[8] = {0, 16384, -16384, 32767, -32768, 8192, -8192, 4096};
    float out[6] = {0};
    /* Start at timeline 6 (ring[6], ring[7], ring[0], ring[1]) with in_written=10 -> no miss */
    uint32_t miss = sheng_mic_read_frames(ring, 8, 10, 1, 6, 4, 1.0f, out);
    assert(miss == 0);
    assert(fabsf(out[0] - (-0.25f)) < 1e-4f);
    assert(fabsf(out[1] - 0.125f) < 1e-4f);
    assert(fabsf(out[2] - 0.0f) < 1e-4f);
    assert(fabsf(out[3] - 0.5f) < 1e-4f);

    /* Saturation at +12 dB (~3.98x) clamps to [-1.0, 1.0] */
    float gain_hi = sheng_mic_linear_gain(1.0f);
    miss = sheng_mic_read_frames(ring, 8, 8, 1, 1, 4, gain_hi, out);
    assert(miss == 0);
    assert(out[0] == 1.0f);   /* +0.5 * 3.98 -> +1.0 */
    assert(out[1] == -1.0f);  /* -0.5 * 3.98 -> -1.0 */
    assert(out[2] == 1.0f);
    assert(out[3] == -1.0f);

    /* Partial underrun: frames >= in_written are zero-filled and miss=1 */
    miss = sheng_mic_read_frames(ring, 8, 9, 1, 7, 4, 1.0f, out);
    assert(miss == 1);
    assert(fabsf(out[0] - 0.125f) < 1e-4f);
    assert(fabsf(out[1] - 0.0f) < 1e-4f);
    assert(out[2] == 0.0f && out[3] == 0.0f);

    /* Not ready -> silence and miss=1 */
    out[0] = 0.9f;
    miss = sheng_mic_read_frames(ring, 8, 100, 0, 0, 4, 1.0f, out);
    assert(miss == 1);
    for (int i = 0; i < 4; ++i) assert(out[i] == 0.0f);

    /* Requests before the oldest retained frame cannot alias newer audio. */
    miss = sheng_mic_read_frames(ring, 8, 14, 1, 4, 4, 1.0f, out);
    assert(miss && out[0] == 0 && out[1] == 0 && out[2] == -0.25f && out[3] == 0.125f);
    assert(sheng_mic_read_frames(ring, 8, 14, 1, UINT64_MAX - 2, 6, 1.0f, out));
    for (int i = 0; i < 6; ++i) assert(out[i] == 0.0f);
    assert(sheng_mic_read_frames(ring, 8, 14, 1, 6, 4, NAN, out));
    for (int i = 0; i < 4; ++i) assert(out[i] == 0.0f);

    ShengMicGate gate = {0};
    for (int v = INT16_MIN; v <= INT16_MAX; ++v) assert(sheng_audio_gate_sample(&gate, (int16_t)v, 0) == v);
    for (int i = 0; i < 4800; ++i) assert(sheng_audio_gate_sample(&gate, 80, 1) <= 80);
    assert(sheng_audio_gate_sample(&gate, -80, 1) == -20);
    for (int i = 0; i < 240; ++i) assert(sheng_audio_gate_sample(&gate, INT16_MIN, 1) < 0);
    assert(!gate.attenuation && gate.hold == 5759);
    for (int i = 0; i < 5759; ++i) assert(sheng_audio_gate_sample(&gate, 50, 1) == 50);
    for (int i = 0; i < 4800; ++i) (void)sheng_audio_gate_sample(&gate, 20, 1);
    assert(gate.attenuation == 4800);
    for (int i = 0; i < 240; ++i) (void)sheng_audio_gate_sample(&gate, 20, 0);
    assert(!gate.attenuation && !gate.hold);

    /* Arbitrary switch points and full-scale inputs. No overshoot or sudden
     * full-scale reversal, including mid-ramp changes. */
    const uint32_t angles[] = {0, 90, 180, 270, 511, 180, 0};
    uint32_t mix = 0;
    int prev = INT16_MAX;
    for (unsigned n = 0; n < sizeof angles / sizeof *angles; ++n) {
        for (unsigned i = 0; i < ShengAudioSwapFrames; ++i) {
            int16_t stereo[] = {INT16_MAX, INT16_MIN};
            sheng_audio_rotate(&mix, stereo, 1, angles[n]);
            assert(stereo[0] - prev <= 69 && prev - stereo[0] <= 69);
            prev = stereo[0];
        }
        assert(mix == sheng_audio_swap_target(angles[n]));
        if (angles[n] == 180) assert(prev == INT16_MIN);
        else if (angles[n] == 90 || angles[n] == 270) assert(prev == 0);
        else assert(prev == INT16_MAX);
    }
    for (unsigned i = 0; i < 50000; ++i) {
        int16_t stereo[] = {21000, -7000};
        const uint32_t before = mix;
        sheng_audio_rotate(&mix, stereo, 1, angles[i / 321 % 7]);
        assert(mix <= before + 1 && before <= mix + 1 && mix <= ShengAudioSwapFrames);
        assert(stereo[0] >= -7000 && stereo[0] <= 21000 && stereo[1] >= -7000 && stereo[1] <= 21000);
    }
    printf("audio mic host tests: gain, wrap, stale frames, quiet gate and rotation ramps verified\n");
    return 0;
}
