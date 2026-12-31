// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <cassert>
#include <cmath>
#include <cstring>
#include "reference.h"

// The host script extracts this registration helper from GpuPowerProbe.cpp.
enum Fault { None, Init, Property, NodeAttach, ChildAttach, AllAttach };
static Fault fault;
static int liveNodes, detaches, publications;
struct IOService {
    IOService *parent = nullptr;
    bool auxiliary = false;
    bool model = false, cores = false, name = false, deviceType = false;
    int refs = 1;
    bool init() { ++liveNodes; auxiliary = true; return fault != Init; }
    void setName(const char *text) { name = !strcmp(text, "sgx"); }
    bool setProperty(const char *key, const char *value) {
        if (auxiliary) {
            deviceType = !strcmp(key, "device_type") && !strcmp(value, "sgx");
            return deviceType && fault != Property;
        }
        return model = !strcmp(key, "model") && !strcmp(value, "Adreno 740");
    }
    bool setProperty(const char *key, int count, int bits) {
        return cores = !strcmp(key, "gpu-core-count") && count == 6 && bits == 32;
    }
    bool attach(IOService *p) {
        assert(p && !parent);
        if ((auxiliary && fault == NodeAttach) ||
            (!auxiliary && (fault == AllAttach || (fault == ChildAttach && p->auxiliary)))) return false;
        if (auxiliary) ++refs;
        parent = p;
        return true;
    }
    void release() {
        assert(auxiliary && refs > 0);
        if (!--refs) { --liveNodes; delete this; }
    }
    void detach(IOService *p) {
        assert(parent == p && auxiliary);
        parent = nullptr;
        ++detaches;
        release();
    }
    void registerService() {
        assert(parent);
        if (auxiliary) assert(name && deviceType && publications == 1);
        else assert(publications == 0);
        ++publications;
    }
};

#define OSSafeReleaseNULL(p) do { if (p) (p)->release(); (p) = nullptr; } while (0)
#include "registration.inc"

static void publication(Fault mode) {
    fault = mode;
    publications = detaches = 0;
    IOService provider, accelerator;
    assert(!registerMetalAccelerator(&accelerator, nullptr));
    assert(!publications && !liveNodes && !detaches);
    bool result = registerMetalAccelerator(&accelerator, &provider);
    assert(result == (mode != AllAttach));
#if XNU_TARGET_OS_OSX
    assert(accelerator.model && accelerator.cores);
    if (mode == None) {
        assert(publications == 2 && liveNodes == 1);
        IOService *node = accelerator.parent;
        assert(node && node->auxiliary && node->parent == &provider);
        node->detach(&provider);
        assert(!liveNodes);
        return;
    }
    assert(detaches == (mode == ChildAttach || mode == AllAttach));
#else
    assert(!accelerator.model && !accelerator.cores && !detaches);
#endif
    assert(!liveNodes && publications == (int)result);
    assert(accelerator.parent == (result ? &provider : nullptr));
}

static void numerics() {
    float a[Elements], b[Elements], out[Elements];
    matrices(Side, a, b);
    for (int col = 0; col < Side; ++col) {
        for (int first = 0; first < Side; first += 32) {
            unsigned mask = 0;
            for (int i = first; i < first+32; ++i) {
                float v = b[i*Side+col] * 8;
                assert(v == trunc(v) && v >= -8 && v <= 7);
                mask |= 1u << (8+int(v));
            }
            assert(mask == 0xffffu);
        }
        for (int row = 0; row < Side; ++row) {
            int dot = 0;
            for (int k = 0; k < Side; ++k) dot += int(8*a[row*Side+k]) * int(8*b[k*Side+col]);
            out[row*Side+col] = dot / 64.f;
        }
    }
    Comparison c{};
    check_product(&c, Side, a, b, out);
    assert(c.checked == Elements && !c.mismatches);
    out[0] = NAN;
    out[10] = INFINITY;
    out[Elements-1] += 1.f/64;
    check_product(&c, Side, a, b, out);
    assert(c.nonfinite == 2 && c.mismatches == 3 && c.max_error == 1.0/64);

    for (int width = 32; width <= Lanes; width *= 2) {
        float values[2*Lanes];
        for (int start=0; start<Lanes; start+=width) {
            float sum = 0;
            for (int k = 0; k < width; ++k) sum += start+k+1;
            for (int k = 0; k < width; ++k) {
                values[start+k] = sum;
                values[Lanes+start+k] = (float)width;
            }
        }
        Comparison simd{};
        check_reduction(&simd, values, width);
        assert(simd.checked == 2*Lanes && !simd.mismatches);
        if (width != 32) {
            check_reduction(&simd, values, 32);
            assert(simd.mismatches >= Lanes);
        }
    }

    float y[Samples];
    for (int round = 0; round < Rounds; ++round) {
        for (int row = 0; row < Rows; ++row) {
            double sum = 0;
            for (int j = 0; j < Width; ++j) {
                double x = rms_input(row*Width+j, round);
                sum += x*x;
            }
            double inv = 1.0/sqrt(sum/Width + 1.0/1024);
            for (int j = 0; j < Width; ++j) y[row*Width+j] = float(rms_input(row*Width+j, round)*inv);
        }
        Comparison rms{};
        check_rms(&rms, y, round, false);
        for (float &v : y) v = float((_Float16)v);
        check_rms(&rms, y, round, true);
        assert(rms.checked == Samples*2 && !rms.mismatches);
        check_rms(&rms, y, (round + 1) % Rounds, true);
        assert(rms.mismatches > Samples/2);
    }
    // Model #108. A consumer adds Width/32 slots after only Width/64 or
    // Width/128 producers overwrite previous dispatch partial sums.
    for (int width = 32; width <= Lanes; width *= 2) {
        for (int row = 0; row < Rows; ++row) {
            double partial[Width/32] = {};
            for (int j = 0; j < Width; ++j) {
                double x = rms_input(row*Width+j, 0);
                partial[j/32] += x*x;
            }
            for (int j = 0; j < Width; ++j) {
                if (j % width == 0) partial[j/width] = 0;
                double x = rms_input(row*Width+j, 1);
                partial[j/width] += x*x;
            }
            double sum = 0;
            for (double value : partial) sum += value;
            double inv = 1.0/sqrt(sum/Width + 1.0/1024);
            for (int j = 0; j < Width; ++j)
                y[row*Width+j] = float(rms_input(row*Width+j, 1)*inv);
        }
        Comparison stale{};
        check_rms(&stale, y, 1, true);
        assert(width == 32 ? !stale.mismatches : stale.mismatches > Samples/2);
    }
    uint8_t image[PixelsWide*PixelsHigh*4] = {};
    for (int i = 0; i < PixelsWide*PixelsHigh; ++i) {
        bool red = (i%PixelsWide/8 + i/PixelsWide/4) % 2;
        image[4*i + (red ? 0 : 1)] = image[4*i+3] = 255;
    }
    Comparison frame{};
    check_pixels(&frame, image);
    assert(!frame.mismatches && frame.checked == sizeof image);
    image[2] = 255;
    check_pixels(&frame, image);
    assert(frame.mismatches == 1);
}

int main() {
    for (int mode = None; mode <= AllAttach; ++mode) publication(Fault(mode));
    numerics();
}
