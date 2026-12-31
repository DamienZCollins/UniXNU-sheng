# sheng graphics and compute checks

These standalone tests target Xiaomi Pad 6S Pro, SM8550, Adreno 740 and
macOS 27.3 (26C5035r). They use the
[pinned NativeMetal driver](https://github.com/UniXNU/NativeMetal/tree/2ff51c48d99817a3ae586108388e8a3af4cd219b).
No image, boot argument, kernel setting or installed framework is changed.
There is no model loader or network download. Metal and the frameworks may
populate their ordinary shader caches.

## Inventory and native checks

Build on a Mac with Xcode. Use the resulting executable on the tablet as a
regular user. The first command on the tablet only reports capabilities.

```sh
bash tools/sheng-compute/build.sh ./sheng-compute
./sheng-compute
```

The device name and registry ID must match the pinned plugin and the
system must expose a single Metal device before a test can run.
`single_a740` checks this contract. The device ID convention is specific
to this driver. A later plugin may need a fresh check. The probe refuses
the driver's Apple family test override.

On a matching device, `sgx_visible`, `display_scan_type`, `model_a740`,
`shader_processors_6` and `native_plugin` check the accessible IORegistry
node and first child. A missing field is unknown. The
[model and count](https://github.com/UniXNU/UniXNU-sheng/pull/289) come
from the board. [The display scan](https://github.com/UniXNU/UniXNU-sheng/pull/371)
also requires the sgx device type, which can cause System Information to
show the CPU brand. If this optional node cannot be attached, the kernel
tries registering the accelerator directly under its original provider.
If the provider and platform are both absent, publication stops before
[IOService can replace the service root](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/Kernel/IOService.cpp#L927-L930).

Family and ray tracing fields are the driver's answers. Older SDKs may
omit `metal4`. They do not establish shader, presentation or ML correctness.
Start with an idle desktop, save open work and run each requested case.
One command submits one fixed test. Stop after a crash, timeout, GPU reset,
display corruption or signs of memory pressure.

```sh
./sheng-compute render
./sheng-compute compute
./sheng-compute reduce
./sheng-compute simd
./sheng-compute affine
./sheng-compute mps
./sheng-compute mps-rms32
./sheng-compute mps-rms16
```

| Test | CPU comparison |
| --- | --- |
| `render` | Every RGBA byte of an offscreen 64 × 32 checkerboard |
| `compute` | 64 × 64 FP32 product using a scalar Metal kernel |
| `reduce` | Each of 128 lanes reports its SIMD width and group sum. A width of 64 or 128 can be correct here |
| `simd` | One 8 × 8 FP32 SIMD matrix product with the driver's 32-lane matrix pipeline |
| `affine` | Per-element scaling and offset on an 8 × 8 FP16 SIMD matrix |
| `mps` | MPSMatrixMultiplication on the selected Metal queue |
| `mps-rms32`, `mps-rms16` | Six synchronous MPSGraph runs per precision, each normalizing three rows of 2,048 values with changing scales |

The output is one JSON line per test. Inspect `status`, `step`, `checked`,
`mismatches`, `nonfinite` and `max_finite_error`. A native command succeeds
only after completion and comparison. Products use exact binary fractions.
RMS uses epsilon 2^-10 and absolute error limits 0.00002 for FP32 and
0.008 for FP16. Any nonfinite output fails. Named tests have exit codes
0 for success, 1 for failure and 2 for unavailable. The binary limits each
process to 30 seconds. The OS may terminate a hung client without JSON.

## Optional framework checks

With an existing Python 3 environment on the tablet, the wrapper launches
one child at a time and prints JSON lines. `native` expands to the eight
native checks above. Select `mlx` and `torch` only in an environment that
already contains those packages. Python isolated mode ignores the user
site directory. The wrapper reports a missing package as unavailable.

```sh
python3 -I tools/sheng-compute/check.py ./sheng-compute native
python3 -I tools/sheng-compute/check.py ./sheng-compute mlx torch
```

MLX uses the GPU stream. PyTorch requires MPS tensors and disables its
optional CPU fallback before importing torch. Each backend must expose
the matching Metal name and a memory limit API. The tests compare the
product, gradient of the summed product with respect to the input, and
row argmin/argmax against Python scalar arithmetic. The tests request a
128 MiB allocator budget per child. Import overhead, compiler memory and
the OS lie outside that budget. The largest explicit native data buffers
are 24 KiB each. `working_set_bytes` is a per-process recommendation.
It does not measure free system memory. The wrapper stops scheduling
after a signal, timeout, malformed report or Metal command error.

For [llama.cpp](https://github.com/ggml-org/llama.cpp/tree/master/ggml),
use a matching installation of the ggml headers and shared libraries on
both the build host and tablet. The second argument is an optional prefix.

```sh
bash tools/sheng-compute/build.sh ./sheng-compute-ggml "$GGML_PREFIX"
./sheng-compute-ggml ggml-f32
./sheng-compute-ggml ggml-q4
```

This directly initializes ggml-metal and executes one 64 × 64 MUL_MAT
graph with FP32 or exactly representable Q4_0 weights. There is no ggml
CPU scheduler. A pass applies only to this operation. It cannot establish
model accuracy, token rate, GPU-only execution inside other frameworks,
Metal 4, ray tracing, WebGPU or Hexagon availability.

## Host evidence and limits

```sh
python3 scripts/check-sheng-compute-host.py
python3 scripts/check-gpu-power-host.py
```

The first command runs the board registration helper against simulated
services for macOS and iPadOS, checks the scalar references under
ASan/UBSan, simulates stale partial sums and tests failed worker reports.
The second uses the existing GPU board fixtures and needs the matching
UniXNU checkout. Neither command accesses the GPU.

The separate [OnePlus release](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6/CHANGELOG.en.md)
describes an Adreno 830 stack. NativeMetal proposals
[#108](https://github.com/UniXNU/NativeMetal/pull/108) (SIMD reduction),
[#121](https://github.com/UniXNU/NativeMetal/pull/121) (matrix constants)
and [#122](https://github.com/UniXNU/NativeMetal/pull/122) (barriers)
do not apply cleanly to the pinned source. All three edit an older AIR
cache tag. This tool applies none of them. The
[optional HTP backend](https://github.com/UniXNU/NativeMetal/pull/170)
also requires a separate driver and CDSP stack. No HTP call is made.

An Apple SDK build, runtime shader compilation and actual tablet tests
remain pending. Record the board revision, image build, driver revision,
framework versions and JSON results together when validating on hardware.
