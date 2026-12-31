// SPDX-License-Identifier: BSD-2-Clause-Patent
// Manual sheng acceptance test. Only generates synthetic NV12 surfaces.
#import <Foundation/Foundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <sys/sysctl.h>
#include <chrono>
#include <cinttypes>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include <mutex>
#include <thread>
#include "acceptance.h"

using namespace acceptance;
namespace {
constexpr OSType limited = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
constexpr OSType full = kCVPixelFormatType_420YpCbCr8BiPlanarFullRange;
using Clock = std::chrono::steady_clock;

uint64_t nowUs() {
    return uint64_t(std::chrono::duration_cast<std::chrono::microseconds>(Clock::now().time_since_epoch()).count());
}

bool snapshot(Snapshot &result) {
    char line[160];
    size_t size = sizeof line;
    if (sysctlbyname("kern.unixnu_video_enc_diag", line, &size, nullptr, 0) ||
        !size || size > sizeof line || line[size - 1] || !parse({line, size - 1}, result)) {
        fprintf(stderr, "An enabled sheng encoder with readable version 1 counters is required.\n");
        return false;
    }
    printf("starts=%u accepted=%u queued=%u errors=%u dropped=%u\n",
           result.starts, result.accepted, result.queued, result.errors, result.dropped);
    return true;
}

bool hardware(VTCompressionSessionRef session) {
    CFTypeRef value = nullptr;
    OSStatus status = VTSessionCopyProperty(session, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder,
                                            kCFAllocatorDefault, &value);
    const bool ok = status == noErr && value == kCFBooleanTrue;
    if (value) CFRelease(value);
    return ok;
}

bool realtimeSettings(VTCompressionSessionRef session, bool set) {
    if (@available(macOS 13, *)) {
        auto check = [&](CFStringRef key, CFTypeRef requested) {
            CFTypeRef actual = nullptr;
            if (set && VTSessionSetProperty(session, key, requested)) return false;
            const OSStatus status = VTSessionCopyProperty(session, key, kCFAllocatorDefault, &actual);
            const bool equal = !status && actual && CFEqual(requested, actual);
            if (actual) CFRelease(actual);
            return equal;
        };
        return check(kVTCompressionPropertyKey_RealTime, kCFBooleanTrue) &&
               check(kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse) &&
               check(kVTCompressionPropertyKey_ExpectedFrameRate, (__bridge CFNumberRef)@(fps)) &&
               check(kVTCompressionPropertyKey_ConstantBitRate, (__bridge CFNumberRef)@6000000);
    }
    return false;
}

bool fill(CVPixelBufferRef image, unsigned frame) {
    if (CVPixelBufferGetPlaneCount(image) != 2 || CVPixelBufferGetHeightOfPlane(image, 0) != height ||
        CVPixelBufferGetHeightOfPlane(image, 1) != height / 2 || CVPixelBufferLockBaseAddress(image, 0)) return false;
    auto *y = static_cast<uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(image, 0));
    auto *uv = static_cast<uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(image, 1));
    const size_t yStride = CVPixelBufferGetBytesPerRowOfPlane(image, 0);
    const size_t uvStride = CVPixelBufferGetBytesPerRowOfPlane(image, 1);
    const bool ok = y && uv && yStride >= width && uvStride >= width;
    if (ok) {
        for (unsigned row = 0; row < height; ++row)
            for (unsigned col = 0; col < columns; ++col)
                memset(y + yStride * row + col * step, bright(frame, col, row >= height / 2) ? 200 : 48, step);
        for (unsigned row = 0; row < height / 2; ++row) memset(uv + uvStride * row, 128, width);
    }
    CVPixelBufferUnlockBaseAddress(image, 0);
    return ok;
}

struct Run {
    std::mutex lock;
    CMVideoCodecType codec;
    bool realtime;
    Timing timing;
    unsigned encoded = 0, decoded = 0;
    size_t bytes = 0;
    bool failed = false;
    CMSampleBufferRef samples[frames] = {};
    Run(CMVideoCodecType type, bool rt) : codec(type), realtime(rt) {}
    ~Run() { for (auto sample : samples) if (sample) CFRelease(sample); }
};

bool expectedTime(CMTime pts, unsigned frame) {
    return CMTIME_IS_NUMERIC(pts) && CMTimeCompare(pts, CMTimeMake(frame, fps)) == 0;
}

void encoded(void *ref, void *, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sample) {
    const uint64_t callback = nowUs();
    Run &run = *static_cast<Run *>(ref);
    std::lock_guard<std::mutex> guard(run.lock);
    if (run.failed || status || (flags & kVTEncodeInfo_FrameDropped) || !sample ||
        !CMSampleBufferDataIsReady(sample) || run.encoded >= frames ||
        !expectedTime(CMSampleBufferGetPresentationTimeStamp(sample), run.encoded)) {
        run.failed = true;
        return;
    }
    const size_t bytes = CMSampleBufferGetTotalSampleSize(sample);
    auto fmt = CMSampleBufferGetFormatDescription(sample);
    if (!fmt || CMFormatDescriptionGetMediaSubType(fmt) != run.codec || !bytes ||
        bytes > (32u << 20) - run.bytes || CMSampleBufferGetNumSamples(sample) != 1) {
        run.failed = true;
        return;
    }
    if (run.encoded == 0 || (run.realtime && run.encoded == frames / 2)) {
        CFArrayRef a = CMSampleBufferGetSampleAttachmentsArray(sample, false);
        if (a && CFArrayGetCount(a)) {
            auto first = static_cast<CFDictionaryRef>(CFArrayGetValueAtIndex(a, 0));
            if (CFDictionaryGetValue(first, kCMSampleAttachmentKey_NotSync) == kCFBooleanTrue) {
                run.failed = true;
                return;
            }
        }
    }
    if (!run.timing.finish(run.encoded, callback)) { run.failed = true; return; }
    run.bytes += bytes;
    CFRetain(sample);
    run.samples[run.encoded++] = sample;
}

void decoded(void *ref, void *, OSStatus status, VTDecodeInfoFlags flags, CVImageBufferRef image,
             CMTime pts, CMTime) {
    Run &run = *static_cast<Run *>(ref);
    std::lock_guard<std::mutex> guard(run.lock);
    if (run.failed || status || (flags & kVTDecodeInfo_FrameDropped) || !image ||
        run.decoded >= frames || !expectedTime(pts, run.decoded) ||
        CVPixelBufferGetWidth(image) != width || CVPixelBufferGetHeight(image) != height ||
        CVPixelBufferGetPlaneCount(image) != 2 ||
        (CVPixelBufferGetPixelFormatType(image) != limited && CVPixelBufferGetPixelFormatType(image) != full) ||
        CVPixelBufferLockBaseAddress(image, kCVPixelBufferLock_ReadOnly)) {
        run.failed = true;
        return;
    }
    auto y = static_cast<const uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(image, 0));
    if (!picture(y, CVPixelBufferGetBytesPerRowOfPlane(image, 0), run.decoded)) run.failed = true;
    CVPixelBufferUnlockBaseAddress(image, kCVPixelBufferLock_ReadOnly);
    ++run.decoded;
}

bool encode(Run &run, OSType pixelFormat) {
    NSDictionary *requirements = @{(__bridge NSString *)kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: @YES};
    NSDictionary *surface = @{(__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey: @{}};
    NSMutableDictionary *attrs = [surface mutableCopy];
    attrs[(__bridge NSString *)kCVPixelBufferPixelFormatTypeKey] = @(pixelFormat);
    VTCompressionSessionRef session = nullptr;
    OSStatus rc = VTCompressionSessionCreate(nullptr, width, height, run.codec, (__bridge CFDictionaryRef)requirements,
        (__bridge CFDictionaryRef)attrs, nullptr, encoded, &run, &session);
    if (rc || !session) { fprintf(stderr, "Cannot start hardware encoder (%d)\n", (int)rc); return false; }
    bool ok = !run.realtime || realtimeSettings(session, true);
    if (ok) rc = VTCompressionSessionPrepareToEncodeFrames(session);
    ok = ok && !rc && hardware(session);
    NSDictionary *key = @{(__bridge NSString *)kVTEncodeFrameOptionKey_ForceKeyFrame: @YES};
    const auto start = Clock::now();
    for (unsigned i = 0; ok && i < frames; ++i) {
        std::this_thread::sleep_until(start + std::chrono::microseconds(1000000LL * i / fps));
        CVPixelBufferRef image = nullptr;
        rc = CVPixelBufferCreate(nullptr, width, height, pixelFormat, (__bridge CFDictionaryRef)surface, &image);
        ok = !rc && image && fill(image, i);
        if (ok) {
            std::lock_guard<std::mutex> guard(run.lock);
            ok = !run.failed && run.timing.submit(i, nowUs());
        }
        if (ok) {
            VTEncodeInfoFlags flags = {};
            CFDictionaryRef options = run.realtime && i == frames / 2 ? (__bridge CFDictionaryRef)key : nullptr;
            rc = VTCompressionSessionEncodeFrame(session, image, CMTimeMake(i, fps), CMTimeMake(1, fps),
                                                  options, nullptr, &flags);
            ok = !rc && !(flags & kVTEncodeInfo_FrameDropped);
        }
        if (image) CFRelease(image);
        std::lock_guard<std::mutex> guard(run.lock);
        if (run.failed || i + 1 > run.encoded + (run.realtime ? 4u : 24u)) ok = false;
    }
    if (ok) {
        rc = VTCompressionSessionCompleteFrames(session, kCMTimeInvalid);
        ok = !rc && hardware(session) && (!run.realtime || realtimeSettings(session, false));
    }
    VTCompressionSessionInvalidate(session);
    CFRelease(session);
    if (!ok) fprintf(stderr, "Encoder setup, property readback, queue limit or submission failed (%d)\n", (int)rc);
    return ok && !run.failed && run.encoded == frames;
}

bool decode(Run &run) {
    VTDecompressionSessionRef session = nullptr;
    VTDecompressionOutputCallbackRecord cb = {decoded, &run};
    NSDictionary *attrs = @{(__bridge NSString *)kCVPixelBufferPixelFormatTypeKey: @(limited)};
    auto fmt = CMSampleBufferGetFormatDescription(run.samples[0]);
    OSStatus rc = VTDecompressionSessionCreate(nullptr, fmt, nullptr, (__bridge CFDictionaryRef)attrs, &cb, &session);
    if (rc || !session) { fprintf(stderr, "Cannot start decoder (%d)\n", (int)rc); return false; }
    for (auto sample : run.samples) {
        rc = VTDecompressionSessionDecodeFrame(session, sample, kVTDecodeFrame_EnableAsynchronousDecompression,
                                              nullptr, nullptr);
        if (rc) break;
    }
    if (!rc) rc = VTDecompressionSessionFinishDelayedFrames(session);
    OSStatus wait = VTDecompressionSessionWaitForAsynchronousFrames(session);
    VTDecompressionSessionInvalidate(session);
    CFRelease(session);
    return !rc && !wait && !run.failed && run.decoded == frames;
}
}

int main(int argc, char **argv) {
    const bool realtime = argc == 2 && !strcmp(argv[1], "--realtime");
    if (argc != 1 && !realtime) { fprintf(stderr, "usage: sheng-video-verify [--realtime]\n"); return 2; }
    printf("mode=%s\n", realtime ? "realtime-cbr" : "default");
    for (auto codec : {kCMVideoCodecType_H264, kCMVideoCodecType_HEVC}) {
        for (auto pixel : {limited, full}) @autoreleasepool {
            printf("%s %s %ux%u %u frames, input pacing %u fps\n",
                   codec == kCMVideoCodecType_H264 ? "H.264" : "HEVC", pixel == full ? "420f" : "420v",
                   width, height, frames, fps);
            Snapshot before{}, after{};
            Run run(codec, realtime);
            if (!snapshot(before)) return 2;
            const bool ok = encode(run, pixel) && decode(run);
            const bool verified = snapshot(after) && matches(before, after);
            uint64_t p50, p95, maximum;
            if (run.timing.summarize(p50, p95, maximum)) {
                printf("enqueue-to-callback (us) p50=%" PRIu64 " p95=%" PRIu64 " max=%" PRIu64 " peak_outstanding=%u\n",
                       p50, p95, maximum, run.timing.peak);
            }
            printf("%s encoded=%u decoded=%u bytes=%zu counters=%s\n", ok && verified ? "PASS" : "FAIL",
                   run.encoded, run.decoded, run.bytes, verified ? "match" : "mismatch");
            if (!ok || !verified) return 1;
        }
    }
    return 0;
}
