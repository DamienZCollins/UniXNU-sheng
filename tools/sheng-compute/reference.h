// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once

#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// All shapes are fixed. Inputs are small exact binary fractions. Each
// 32-element column segment of B contains -1 and never exceeds 7/8, so
// quantizing B-transpose as GGML Q4_0 is exact with a scale of 1/8.
enum {
    Tile = 8, Side = 64, Elements = Side * Side,
    Rows = 3, Width = 2048, Samples = Rows * Width, Rounds = 6,
    PixelsWide = 64, PixelsHigh = 32, Lanes = 128
};

typedef struct {
    size_t checked, mismatches, nonfinite;
    double max_error;
} Comparison;

static inline void check_sample(Comparison *c, double actual, double expected, double atol) {
    ++c->checked;
    if (!isfinite(actual) || !isfinite(expected)) {
        ++c->nonfinite;
        ++c->mismatches;
        return;
    }
    double error = fabs(actual - expected);
    if (error > c->max_error) c->max_error = error;
    if (error > atol) ++c->mismatches;
}

static inline void matrices(int n, float *a, float *b) {
    for (int row = 0; row < n; ++row) {
        for (int col = 0; col < n; ++col) {
            a[row*n + col] = ((row*19 + col*7 + row*col + 3) % 23 - 11) / 8.f;
            b[row*n + col] = ((row*5 + col*3 + (row/16)*(col+1)) % 16 - 8) / 8.f;
        }
    }
}

static inline void check_product(Comparison *c, int n, const float *a, const float *b,
                                 const float *result) {
    for (int row = 0; row < n; ++row) {
        for (int col = 0; col < n; ++col) {
            double expected = 0;
            for (int k = 0; k < n; ++k) expected += (double)a[row*n+k] * b[k*n+col];
            check_sample(c, result[row*n+col], expected, 0);
        }
    }
}

// Metal permits several SIMD widths. MPS kernels can still assume 32, so
// check the public Metal result against its own advertised width first.
static inline void check_reduction(Comparison *c, const float *values, size_t width) {
    for (size_t i = 0; i < Lanes; ++i) {
        size_t start = (i / width) * width;
        check_sample(c, values[i], width * (2*start + width + 1) / 2, 0);
        check_sample(c, values[Lanes+i], width, 0);
    }
}

static inline float rms_input(int i, int round) {
    const int row = i / Width;
    const float x = ((i*13 + (i/32)*19 + 7*round) % 31 - 15) / 16.f;
    return x * (1 << ((row + round) % 3)) / 2.f;
}

// Alternate scales and values across runs so stale partial sums do not
// accidentally match the next dispatch. The epsilon is exactly 2^-10.
static inline void check_rms(Comparison *c, const float *result, int round, bool fp16) {
    for (int row = 0; row < Rows; ++row) {
        double sum = 0;
        for (int j = 0; j < Width; ++j) {
            double x = rms_input(row*Width + j, round);
            sum += x*x;
        }
        double denom = sqrt(sum / Width + 1.0/1024);
        for (int j = 0; j < Width; ++j) {
            int i = row*Width+j;
            check_sample(c, result[i], rms_input(i, round) / denom, fp16 ? 0.008 : 0.00002);
        }
    }
}

static inline void check_pixels(Comparison *c, const uint8_t *pixels) {
    for (int y = 0; y < PixelsHigh; ++y) {
        for (int x = 0; x < PixelsWide; ++x) {
            int bit = ((x / 8) ^ (y / 4)) & 1;
            int pixel = 4 * (y*PixelsWide+x);
            check_sample(c, pixels[pixel], bit ? 255 : 0, 0);
            check_sample(c, pixels[pixel+1], bit ? 0 : 255, 0);
            check_sample(c, pixels[pixel+2], 0, 0);
            check_sample(c, pixels[pixel+3], 255, 0);
        }
    }
}
