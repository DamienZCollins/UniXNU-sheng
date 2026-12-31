// SPDX-License-Identifier: BSD-2-Clause-Patent
// Include the staged ISP so the actual internal chroma pass can be isolated.
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <QcomCamIsp.c>

int main(void)
{
    uint8_t yuy2[] = { 8, 100, 50, 120, 9, 104, 54, 124, 10, 100, 50, 120,
                       8, 100, 50, 120, 9, 104, 54, 124, 10, 100, 50, 120 };
    uint8_t before[sizeof(yuy2)];
    memcpy(before, yuy2, sizeof(yuy2));
    denoise_chroma_pairs(yuy2 + 1, 3, 2, 12, 4, 1);
    for (size_t i = 0; i < sizeof(yuy2); i += 2) assert(yuy2[i] == before[i]);
    assert(yuy2[5] == 102 && yuy2[7] == 122);
    uint8_t nv12[] = {100, 120, 104, 124, 100, 120};
    denoise_chroma_pairs(nv12, 3, 1, 6, 2, 1);
    assert(nv12[2] == 102 && nv12[3] == 122);
    uint8_t luma[] = {50, 128, 59, 128, 50, 128, 200, 128, 200, 128, 200, 128};
    denoise_luma_plane(luma, 6, 1, 12, 2, 2);
    assert(luma[2] == 55 && luma[4] == 50 && luma[6] == 200);
    for (size_t i = 1; i < sizeof(luma); i += 2) assert(luma[i] == 128);
    puts("PASS YUY2 U/V horizontal and vertical filtering, untouched Y, NV12 offsets");
}
