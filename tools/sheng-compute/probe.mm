// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <MetalPerformanceShaders/MetalPerformanceShaders.h>
#import <MetalPerformanceShadersGraph/MetalPerformanceShadersGraph.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "reference.h"

// One test per process. A failed compiler or framework must not cause a
// later CPU-only result to be attributed to the requested Metal operation.
static NSMutableDictionary *report;
static Comparison comparison;

static int finish(NSString *status, NSString *detail) {
    report[@"status"] = status;
    if (detail) report[@"detail"] = detail;
    NSData *json = [NSJSONSerialization dataWithJSONObject:report options:0 error:nil];
    if (!json || fwrite(json.bytes, 1, json.length, stdout) != json.length) return 1;
    putchar('\n');
    return [status isEqualToString:@"ok"] ? 0 : [status isEqualToString:@"unavailable"] ? 2 : 1;
}

static bool failed(NSString *step, NSError *error = nil) {
    report[@"step"] = step;
    if (error) {
        report[@"domain"] = error.domain;
        report[@"code"] = @(error.code);
    }
    return false;
}

static bool complete(id<MTLCommandBuffer> cmd) {
    if (!cmd) return failed(@"command-buffer");
    [cmd commit];
    [cmd waitUntilCompleted];
    if (cmd.status != MTLCommandBufferStatusCompleted || cmd.error)
        return failed(@"command-completion", cmd.error);
    return true;
}

static id<MTLLibrary> library(id<MTLDevice> device, const char *source) {
    NSError *error = nil;
    NSString *text = [NSString stringWithUTF8String:source];
    id<MTLLibrary> lib = [device newLibraryWithSource:text options:nil error:&error];
    if (!lib) failed(@"msl-library", error);
    return lib;
}

static bool render(id<MTLCommandQueue> queue) {
    id<MTLDevice> device = queue.device;
    id<MTLLibrary> lib = library(device, R"msl(
        #include <metal_stdlib>
        using namespace metal;
        vertex float4 fullscreen(uint i [[vertex_id]]) {
            float2 xy = float2((i << 1) & 2, i & 2);
            return float4(xy * 2.0f - 1.0f, 0.0f, 1.0f);
        }
        fragment float4 checker(float4 pos [[position]]) {
            uint bit = ((uint(pos.x) >> 3) ^ (uint(pos.y) >> 2)) & 1;
            return float4(float(bit), float(1 - bit), 0.0f, 1.0f);
        }
    )msl");
    if (!lib) return false;
    MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
    desc.vertexFunction = [lib newFunctionWithName:@"fullscreen"];
    desc.fragmentFunction = [lib newFunctionWithName:@"checker"];
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
    NSError *error = nil;
    id<MTLRenderPipelineState> pso = [device newRenderPipelineStateWithDescriptor:desc error:&error];
    if (!pso) return failed(@"render-pipeline", error);
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                  width:PixelsWide height:PixelsHigh mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    td.usage = MTLTextureUsageRenderTarget;
    id<MTLTexture> target = [device newTextureWithDescriptor:td];
    if (!target) return failed(@"render-target");
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    pass.colorAttachments[0].texture = target;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 1, 1);
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cmd renderCommandEncoderWithDescriptor:pass];
    if (!enc) return failed(@"render-encoder");
    [enc setRenderPipelineState:pso];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    if (!complete(cmd)) return false;
    uint8_t pixels[PixelsWide * PixelsHigh * 4] = {};
    [target getBytes:pixels bytesPerRow:PixelsWide*4
            fromRegion:MTLRegionMake2D(0, 0, PixelsWide, PixelsHigh) mipmapLevel:0];
    check_pixels(&comparison, pixels);
    return true;
}

static const char *matmul = R"msl(
    #include <metal_stdlib>
    using namespace metal;
    kernel void test(device const float *a [[buffer(0)]], device const float *b [[buffer(1)]],
                     device float *dst [[buffer(2)]], uint i [[thread_position_in_grid]]) {
        float acc = 0;
        for (uint k = 0; k < 64; ++k) acc += a[(i/64)*64+k] * b[k*64+i%64];
        dst[i] = acc;
    }
)msl";

// Keep the ordinary FP32 and SIMD libraries separate. A rejected SIMD
// intrinsic says nothing about ordinary load, store and arithmetic.
static const char *matrixMSL = R"msl(
    #include <metal_stdlib>
    #include <metal_simdgroup_matrix>
    using namespace metal;
    kernel void test(device const float *a [[buffer(0)]], device const float *b [[buffer(1)]],
                     device float *dst [[buffer(2)]]) {
        simdgroup_float8x8 x, y, z;
        simdgroup_load(x, a, 8);
        simdgroup_load(y, b, 8);
        simdgroup_multiply(z, x, y);
        simdgroup_store(z, dst, 8);
    }
)msl";

static const char *affine = R"msl(
    #include <metal_stdlib>
    #include <metal_simdgroup_matrix>
    using namespace metal;
    kernel void test(device const half *a [[buffer(0)]], device half *dst [[buffer(2)]]) {
        simdgroup_half8x8 x;
        simdgroup_load(x, a, 8);
        for (uint j = 0; j < 2; ++j)
            x.thread_elements()[j] = x.thread_elements()[j] * 0.5h + 3.0h;
        simdgroup_store(x, dst, 8);
    }
)msl";

static const char *reduction = R"msl(
    #include <metal_stdlib>
    #include <metal_simdgroup>
    using namespace metal;
    kernel void test(device float *dst [[buffer(2)]], uint i [[thread_index_in_threadgroup]],
                     uint width [[threads_per_simdgroup]]) {
        dst[i] = simd_sum(float(i + 1));
        dst[128+i] = float(width);
    }
)msl";

static bool compute(id<MTLCommandQueue> queue, NSString *test) {
    bool tile = [test isEqualToString:@"simd"];
    bool half = [test isEqualToString:@"affine"];
    bool sum = [test isEqualToString:@"reduce"];
    id<MTLDevice> device = queue.device;
    id<MTLLibrary> lib = library(device, tile ? matrixMSL : half ? affine : sum ? reduction : matmul);
    if (!lib) return false;
    id<MTLFunction> fn = [lib newFunctionWithName:@"test"];
    if (!fn) return failed(@"compute-function");
    NSError *error = nil;
    id<MTLComputePipelineState> pso = [device newComputePipelineStateWithFunction:fn error:&error];
    if (!pso) return failed(@"compute-pipeline", error);
    NSUInteger width = pso.threadExecutionWidth;
    report[@"execution_width"] = @(width);
    if (!width || width > Lanes || Lanes % width != 0) return failed(@"execution-width");
    if ((tile || half) && width != 32) return failed(@"simd-matrix-width");
    NSUInteger group = sum ? Lanes : width;
    if (group > pso.maxTotalThreadsPerThreadgroup) return failed(@"group-limit");
    int n = tile || half ? Tile : Side;
    float a[Elements], b[Elements];
    matrices(n, a, b);
    NSUInteger bytes = sum ? 2*Lanes*sizeof(float) : n*n*(half ? sizeof(_Float16) : sizeof(float));
    id<MTLBuffer> out = [device newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    if (!out.contents) return failed(@"compute-output");
    memset(out.contents, 0xff, bytes);
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
    if (!enc) return failed(@"compute-encoder");
    [enc setComputePipelineState:pso];
    if (!sum) {
        _Float16 small[Tile*Tile];
        if (half) for (int i = 0; i < Tile*Tile; ++i) small[i] = (_Float16)a[i];
        const void *lhs = half ? (const void *)small : (const void *)a;
        id<MTLBuffer> x = [device newBufferWithBytes:lhs length:bytes options:MTLResourceStorageModeShared];
        id<MTLBuffer> y = half ? nil : [device newBufferWithBytes:b length:bytes options:MTLResourceStorageModeShared];
        if (!x || (!half && !y)) { [enc endEncoding]; return failed(@"compute-input"); }
        [enc setBuffer:x offset:0 atIndex:0];
        if (!half) [enc setBuffer:y offset:0 atIndex:1];
    }
    [enc setBuffer:out offset:0 atIndex:2];
    NSUInteger groups = tile || half || sum ? 1 : Elements / width;
    [enc dispatchThreadgroups:MTLSizeMake(groups,1,1) threadsPerThreadgroup:MTLSizeMake(group,1,1)];
    [enc endEncoding];
    if (!complete(cmd)) return false;
    const float *values = (const float *)out.contents;
    if (sum) {
        report[@"width_32"] = @(width == 32);
        check_reduction(&comparison, values, width);
    } else if (half) {
        for (int i = 0; i < Tile*Tile; ++i)
            check_sample(&comparison, ((const _Float16 *)out.contents)[i], a[i]*0.5+3.0, 0);
    } else {
        check_product(&comparison, n, a, b, values);
    }
    return true;
}

static bool matrixMPS(id<MTLCommandQueue> queue) {
    id<MTLDevice> device = queue.device;
    float a[Elements], b[Elements];
    matrices(Side, a, b);
    id<MTLBuffer> lhs = [device newBufferWithBytes:a length:sizeof a options:MTLResourceStorageModeShared];
    id<MTLBuffer> rhs = [device newBufferWithBytes:b length:sizeof b options:MTLResourceStorageModeShared];
    id<MTLBuffer> out = [device newBufferWithLength:sizeof a options:MTLResourceStorageModeShared];
    if (!lhs || !rhs || !out.contents) return failed(@"mps-buffers");
    memset(out.contents, 0xff, sizeof a);
    MPSMatrixDescriptor *desc = [MPSMatrixDescriptor matrixDescriptorWithRows:Side columns:Side
                                 rowBytes:Side*sizeof(float) dataType:MPSDataTypeFloat32];
    MPSMatrix *x = [[MPSMatrix alloc] initWithBuffer:lhs descriptor:desc];
    MPSMatrix *y = [[MPSMatrix alloc] initWithBuffer:rhs descriptor:desc];
    MPSMatrix *z = [[MPSMatrix alloc] initWithBuffer:out descriptor:desc];
    MPSMatrixMultiplication *op = [[MPSMatrixMultiplication alloc] initWithDevice:device
                                    resultRows:Side resultColumns:Side interiorColumns:Side];
    if (!op || !x || !y || !z) return failed(@"mps-product");
    id<MTLCommandBuffer> cmd = [queue commandBuffer];
    if (!cmd) return failed(@"mps-command-buffer");
    [op encodeToCommandBuffer:cmd leftMatrix:x rightMatrix:y resultMatrix:z];
    if (!complete(cmd)) return false;
    check_product(&comparison, Side, a, b, (const float *)out.contents);
    return true;
}

static bool rmsGraph(id<MTLCommandQueue> queue, bool fp16) {
    MPSDataType type = fp16 ? MPSDataTypeFloat16 : MPSDataTypeFloat32;
    NSUInteger bytes = Samples * (fp16 ? sizeof(_Float16) : sizeof(float));
    id<MTLBuffer> input = [queue.device newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    id<MTLBuffer> output = [queue.device newBufferWithLength:bytes options:MTLResourceStorageModeShared];
    if (!input.contents || !output.contents) return failed(@"graph-buffers");
    void *source = input.contents;
    const void *destination = output.contents;
    NSArray<NSNumber *> *shape = @[@(Rows), @(Width)];
    MPSGraph *g = [MPSGraph new];
    MPSGraphTensor *x = [g placeholderWithShape:shape dataType:type name:nil];
    MPSGraphTensor *square = [g squareWithTensor:x name:nil];
    MPSGraphTensor *mean = [g meanOfTensor:square axes:@[@1] name:nil];
    MPSGraphTensor *epsilon = [g constantWithScalar:1.0/1024 dataType:type];
    MPSGraphTensor *stable = [g additionWithPrimaryTensor:mean secondaryTensor:epsilon name:nil];
    MPSGraphTensor *inv = [g reciprocalSquareRootWithTensor:stable name:nil];
    MPSGraphTensor *y = [g multiplicationWithPrimaryTensor:x secondaryTensor:inv name:nil];
    MPSGraphTensorData *feed = [[MPSGraphTensorData alloc] initWithMTLBuffer:input shape:shape dataType:type];
    MPSGraphTensorData *result = [[MPSGraphTensorData alloc] initWithMTLBuffer:output shape:shape dataType:type];
    if (!x || !y || !feed || !result) return failed(@"graph-construction");
    unsigned badRounds = 0;
    for (int round = 0; round < Rounds; ++round) @autoreleasepool {
        for (int i = 0; i < Samples; ++i) {
            float value = rms_input(i, round);
            if (fp16) ((_Float16 *)source)[i] = (_Float16)value;
            else ((float *)source)[i] = value;
        }
        memset(output.contents, 0xff, bytes);
        // This overload is synchronous and uses this device's queue.
        [g runWithMTLCommandQueue:queue feeds:@{x:feed} targetOperations:nil resultsDictionary:@{y:result}];
        float values[Samples];
        for (int i = 0; i < Samples; ++i)
            values[i] = fp16 ? ((const _Float16 *)destination)[i] : ((const float *)destination)[i];
        size_t before = comparison.mismatches;
        check_rms(&comparison, values, round, fp16);
        if (comparison.mismatches != before) ++badRounds;
    }
    report[@"rounds"] = @(Rounds);
    report[@"failed_rounds"] = @(badRounds);
    return true;
}

// Follow only the public IORegistry path used for the macOS display report.
// Report matches, never the contents of unrelated registry properties.
static bool matches(io_registry_entry_t entry, CFStringRef key, id expected) {
    id value = CFBridgingRelease(IORegistryEntryCreateCFProperty(entry, key, kCFAllocatorDefault, 0));
    return [value isEqual:expected];
}

static void displayIdentity() {
    CFMutableDictionaryRef query = IOServiceNameMatching("sgx");
    if (!query) return;
    io_service_t sgx = IOServiceGetMatchingService(kIOMainPortDefault, query);
    report[@"sgx_visible"] = @(sgx != IO_OBJECT_NULL);
    if (!sgx) return;
    report[@"display_scan_type"] = @(matches(sgx, CFSTR("device_type"), @"sgx"));
    io_registry_entry_t accelerator = IO_OBJECT_NULL;
    if (IORegistryEntryGetChildEntry(sgx, kIOServicePlane, &accelerator) == KERN_SUCCESS && accelerator) {
        report[@"model_a740"] = @(matches(accelerator, CFSTR("model"), @"Adreno 740"));
        report[@"shader_processors_6"] = @(matches(accelerator, CFSTR("gpu-core-count"), @6));
        report[@"native_plugin"] = @(matches(accelerator, CFSTR("MetalPluginName"), @"NativeAdrenoMetal"));
        IOObjectRelease(accelerator);
    }
    IOObjectRelease(sgx);
}

static int run(NSString *test) {
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (!device) return finish(@"unavailable", @"no-metal-device");
    NSArray<id<MTLDevice>> *devices = MTLCopyAllDevices();
    report[@"device"] = device.name;
    report[@"device_count"] = @(devices.count);
    report[@"physical_bytes"] = @(NSProcessInfo.processInfo.physicalMemory);
    report[@"working_set_bytes"] = @(device.recommendedMaxWorkingSetSize);
    report[@"allocated_bytes"] = @(device.currentAllocatedSize);
    report[@"unified_memory"] = @(device.hasUnifiedMemory);
    report[@"mac2"] = @([device supportsFamily:MTLGPUFamilyMac2]);
    report[@"metal3"] = @([device supportsFamily:MTLGPUFamilyMetal3]);
    report[@"ray_tracing"] = @(device.supportsRaytracing);
#if __MAC_OS_X_VERSION_MAX_ALLOWED >= 260000
    if (@available(macOS 26.0, *)) report[@"metal4"] = @([device supportsFamily:MTLGPUFamilyMetal4]);
#endif
    // NativeMetal 2ff51c48 sets registryID to its 32-bit chip_id. This
    // check is specific to that plugin, not a generic Metal ID convention.
    bool target = devices.count == 1 && device.registryID == 0x43050a01 &&
                  device.registryID == devices.firstObject.registryID &&
                  [device.name isEqualToString:@"Qualcomm Adreno 740 (NativeMetal V2)"] &&
                  [devices.firstObject.name isEqualToString:device.name];
    report[@"single_a740"] = @(target);
    if ([test isEqualToString:@"info"]) {
        if (target) displayIdentity();
        return finish(@"ok", nil);
    }
    if (!target) return finish(@"unavailable", @"expected-one-native-adreno-740");
    if (getenv("NM_V2_TEST_APPLE_FAMILY")) return finish(@"unavailable", @"family-override-present");
    // Leave at least 16 MiB of this process's recommended budget unused
    // before issuing a small test. It is not a global free-memory counter.
    uint64_t cap = device.recommendedMaxWorkingSetSize;
    uint64_t used = device.currentAllocatedSize;
    if (used >= cap || cap - used < 16u*1024u*1024u)
        return finish(@"unavailable", @"low-metal-budget");
    bool ok;
#if defined(SHENG_WITH_GGML)
    if ([test hasPrefix:@"ggml-"]) {
        extern bool check_ggml(Comparison *, bool, const char *);
        ok = check_ggml(&comparison, [test isEqualToString:@"ggml-q4"], device.name.UTF8String);
        if (!ok) failed(@"ggml-metal");
    } else
#else
    if ([test hasPrefix:@"ggml-"]) return finish(@"unavailable", @"ggml-not-linked");
#endif
    {
        id<MTLCommandQueue> queue = [device newCommandQueue];
        if (!queue) return finish(@"failed", @"command-queue");
        if ([test isEqualToString:@"render"]) ok = render(queue);
        else if ([test hasPrefix:@"mps"]) {
            if (!MPSSupportsMTLDevice(device)) return finish(@"unavailable", @"mps-unsupported");
            ok = [test isEqualToString:@"mps"] ? matrixMPS(queue) : rmsGraph(queue, [test hasSuffix:@"16"]);
        } else ok = compute(queue, test);
    }
    if (!ok) return finish(@"failed", @"operation");
    report[@"checked"] = @(comparison.checked);
    report[@"nonfinite"] = @(comparison.nonfinite);
    report[@"mismatches"] = @(comparison.mismatches);
    report[@"max_finite_error"] = @(comparison.max_error);
    if (!comparison.checked || comparison.mismatches) return finish(@"failed", @"cpu-comparison");
    return finish(@"ok", nil);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        NSArray *cases = @[@"info", @"render", @"compute", @"reduce", @"simd", @"affine",
                           @"mps", @"mps-rms32", @"mps-rms16", @"ggml-f32", @"ggml-q4"];
        NSString *test = argc == 1 ? @"info" : [NSString stringWithUTF8String:argv[1]];
        if (argc > 2 || !test || ![cases containsObject:test]) {
            fprintf(stderr, "Choose one of %s\n", [cases componentsJoinedByString:@", "].UTF8String);
            return 64;
        }
        report = [@{@"test":test} mutableCopy];
        alarm(30);
        @try {
            return run(test);
        } @catch (NSException *exception) {
            report[@"exception"] = exception.name;
            return finish(@"failed", @"framework-exception");
        }
    }
}
