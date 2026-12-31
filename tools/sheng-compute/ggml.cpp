// SPDX-License-Identifier: BSD-2-Clause-Patent
// Optional. Link directly to an existing llama.cpp ggml-metal backend.
#include "reference.h"
#include <ggml-metal.h>
#include <cstdlib>
#include <cstring>
#include <memory>

bool check_ggml(Comparison *comparison, bool q4, const char *name) {
    if (std::getenv("GGML_METAL_DEVICES")) return false;
    std::unique_ptr<struct ggml_backend, decltype(&ggml_backend_free)> backend(
        ggml_backend_metal_init(), ggml_backend_free);
    if (!backend || !ggml_backend_is_metal(backend.get())) return false;
    ggml_backend_dev_t device = ggml_backend_get_device(backend.get());
    const char *description = device ? ggml_backend_dev_description(device) : nullptr;
    if (!description || !name || std::strcmp(description, name) != 0) return false;

    // No model loader, scheduler or CPU backend. Metadata and all tensors
    // fit in a small fixed graph. Never load a backend by searching paths.
    constexpr int nodes = 8;
    size_t metadata = 4 * ggml_tensor_overhead() + ggml_graph_overhead_custom(nodes, false);
    if (!metadata || metadata > 256*1024) return false;
    std::unique_ptr<struct ggml_context, decltype(&ggml_free)> ctx(
        ggml_init({metadata, nullptr, true}), ggml_free);
    if (!ctx) return false;
    ggml_type type = q4 ? GGML_TYPE_Q4_0 : GGML_TYPE_F32;
    ggml_tensor *weights = ggml_new_tensor_2d(ctx.get(), type, Side, Side);
    ggml_tensor *input = ggml_new_tensor_2d(ctx.get(), GGML_TYPE_F32, Side, Side);
    if (!input || !weights) return false;
    ggml_tensor *output = ggml_mul_mat(ctx.get(), weights, input);
    if (!output || !ggml_backend_supports_op(backend.get(), output)) return false;
    ggml_cgraph *graph = ggml_new_graph_custom(ctx.get(), nodes, false);
    if (!graph) return false;
    ggml_build_forward_expand(graph, output);
    std::unique_ptr<struct ggml_backend_buffer, decltype(&ggml_backend_buffer_free)> buffer(
        ggml_backend_alloc_ctx_tensors(ctx.get(), backend.get()), ggml_backend_buffer_free);
    if (!buffer) return false;

    float a[Elements], b[Elements], bt[Elements], result[Elements];
    matrices(Side, a, b);
    // ggml stores dimension 0 contiguously and multiplies rows against
    // rows. Transpose B on upload to read the result in CPU row order.
    for (int i = 0; i < Elements; ++i) bt[i] = b[(i%Side)*Side + i/Side];
    size_t bytes = ggml_nbytes(weights);
    if (ggml_nbytes(input) != sizeof a || ggml_nbytes(output) != sizeof result ||
        !bytes || bytes > sizeof bt) return false;
    if (q4) {
        alignas(64) uint8_t packed[sizeof bt];
        if (ggml_quantize_chunk(type, bt, packed, 0, Side, Side, nullptr) != bytes) return false;
        ggml_backend_tensor_set(weights, packed, 0, bytes);
    } else {
        if (bytes != sizeof bt) return false;
        ggml_backend_tensor_set(weights, bt, 0, bytes);
    }
    ggml_backend_tensor_set(input, a, 0, sizeof a);
    ggml_backend_tensor_memset(output, 0xff, 0, sizeof result);
    if (ggml_backend_graph_compute(backend.get(), graph) != GGML_STATUS_SUCCESS) return false;
    ggml_backend_synchronize(backend.get());
    std::memset(result, 0xff, sizeof result);
    ggml_backend_tensor_get(output, result, 0, sizeof result);
    check_product(comparison, Side, a, b, result);
    return true;
}
