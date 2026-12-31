// SPDX-License-Identifier: BSD-2-Clause-Patent
// CameraProbe owns the board gate. Only the UVC worker opens a stream.
#pragma once
#include <stdint.h>

extern "C" {
int sheng_camera_idle(void);
int sheng_camera_pm_acquire(void);
void sheng_camera_pm_release(void);
int sheng_camera_torch_acquire(void);
void sheng_camera_torch_release(void);

int sheng_camera_awake(void);
int sheng_camera_stream_acquire(void);
void sheng_camera_stream_release(int parked);
int sheng_camera_af_enabled(void);

// Defined only in the 26C5035r bridge prepared by build-qcom-camera.py.
int sheng_camera_available(uint32_t index);
int sheng_camera_open(uint32_t index, uint32_t *sequence);
int sheng_camera_grab(uint32_t index, uint8_t *out, uint32_t *sequence, uint32_t timeoutMs);
int sheng_camera_park(void);
void sheng_camera_focus_frame(const uint8_t *yuy2, uint64_t ns);
unsigned sheng_camera_focus_status(void);
}
