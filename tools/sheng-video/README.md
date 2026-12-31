# Optional sheng VideoToolbox encoder

The default build compiles the unmodified decoder in QcomIris
`3944d594347d39c4723e6fb41ac37018483e13e5`. The opt-in experiment
targets arm64e macOS 27.3 (26C5035r) with 16 KiB pages. It uses the board's
existing VPU firmware and paravirtualized VideoToolbox service.

For a separately approved experimental build, pass `--encoder` as the final
argument to `scripts/build-maintenance.sh` or explicitly select
`encoder-experiment` in the manual workflow. The maintenance entry point resets
`UNIXNU_QCOM_IRIS_ENABLE_ENCODER` before applying this choice. An inherited
environment variable cannot select an encoder. The two builders reject
invalid selections, conflicting inherited macros and mismatched C/C++ modes.
Check `qcom_iris_encoder_enabled` and `qcom_iris_overlay_sha256` in the display
build report against `encoder_enabled` and `overlay_sha256` in
`board/qcom-iris/c/report.json`. The default has a null overlay hash.
Keep the known working decoder-only boot image available.
Reverting the option requires returning
to that image or rebuilding without the option. This utility never changes
partitions or switches images.

The pinned driver accepts **8-bit H.264 and HEVC** from NV12 surfaces
(`420v` limited range and `420f` full range). It clamps HEVC Main10 to Main,
rejects `x420` input and disables B-frames. See the
[QcomIris input format change](https://github.com/UniXNU/QcomIris/pull/5).

## What the experiment changes

`scripts/sheng_video_iris.py` verifies the names and SHA-256 digests of all
26 pinned source, header, shim and Linux input metadata files. It applies
`scripts/sheng_video_iris.patch` in a temporary build directory, adds
`package/ShengVideoControl.inc` and verifies the full resulting tree before
both compile stages. A modified input, patch, control file or cached output
stops the experiment. The driver checkout and gitlink stay unchanged.

| Upstream reference | Board behavior with the experiment enabled |
| --- | --- |
| [#10, eadf6ad](https://github.com/UniXNU/QcomIris/pull/10) | Advertise six typed encoder controls and handle single and bulk requests. Accept per-frame keyframe requests in `,fpr` and legacy `,prp`. Range changes retain static controls and never request an extra keyframe. Report submission and allocation failures to the guest. |
| [#6, 1e8b549](https://github.com/UniXNU/QcomIris/pull/6) | Start a decoder at a sync sample. Keep the device open across per-frame finishes. After one idle second a finished session with a complete replay window can release the device. The normal eviction budget still applies. |
| [#8, 8433573](https://github.com/UniXNU/QcomIris/pull/8) | Answer HEVC `dcap` with Main and Main 10 through level 5.0 only when the decoder is available and HEVC is offered. `vt-hevc=0` suppresses the reply data. |
| [#13, beb985f](https://github.com/UniXNU/QcomIris/pull/13) | Power down after firmware refusal or timeout and allow the next open to retry. An overlapping init returns busy. A watchdog schedules one recovery and only signals an active init waiter. |

When the guest requests [RealTime](https://developer.apple.com/documentation/videotoolbox/kvtcompressionpropertykey_realtime),
the host limits unretired encoder frames to its four RAW buffers. Excess
submissions return `-12911` before looking up another surface. Offline sessions
keep the 64-entry ring. This is backpressure and can increase rejections when
the consumer stalls. An explicit [ConstantBitRate](https://developer.apple.com/documentation/videotoolbox/kvtcompressionpropertykey_constantbitrate)
request selects the firmware's CBR/CFR mode before streaming. A client may set
an average rate instead. The remaining controls are `ExpectedFrameRate`,
`MaxKeyFrameInterval` and `AllowFrameReordering`. Rates use whole fps
(for example, 59.94 rounds to 60) and a maximum of 160 Mbit/s.
Reordering stays off. Both workers check the queue again after a finish
reply because the guest can submit its next frame during that callback.
The bridge keeps its UniXNU encoder identifiers. Apple AVE routing, client
QP and reference-picture management, temporal layers and Main 10 encoding
remain outside this experiment. The [OnePlus Pad 2 Pro comparison](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/docs/CAPABILITIES.en.md#video)
describes a different SoC. Its reference-picture features and measured
latency have no corresponding sheng hardware evidence.

## Read-only diagnostics

`sysctl -n kern.unixnu_video_enc_diag` reports `version=1 enabled=0` when the
encoder adapter is absent. An enabled build reports five cumulative counters.
The enabled bit describes compilation. It cannot prove VPU availability.

| Field | Count |
| --- | --- |
| `starts` | Successful encoder start replies sent to the guest |
| `accepted` | Successful input frame replies |
| `queued` | Non-empty encoded samples queued to the guest, counted at the last fragment |
| `errors` | Rejected or undelivered start, input and finish replies, or a changed transport callback |
| `dropped` | Invalid, dropped or undelivered encoded output messages |

The board observes the existing transport callback only in the enabled
build. Each client's original transport and send result pass through.
The counters inspect message headers and status fields. They store no media,
session identifiers or application names. Queue delivery alone cannot prove
the bitstream decodes. Counts are sampled independently and can wrap.

## Host checks

Run `python3 scripts/check-qcom-iris-encoder-optin.py` with Clang. It uses a
mock compiler recipe for flag propagation, exercises the actual diagnostic
handler and transport with synthetic messages and tests the acceptance checks.
It never runs the kernel builder or accesses hardware.

For a full firmware simulation, pass `--stack drivers/QcomIris/deps/linux`
or another prepared Linux source directory matching the four hashes in the
component's `tools/source-lock.json`. The simulation uses the pinned component's
own VtHost, IrisMedia, session and buffer code with stub IOKit and firmware.
The same command runs the original decoder-only configuration and the staged
experiment. Add `--repeat 5` to repeat each stack without rebuilding.

- Both configurations exercise H.264, HEVC, VP9 and AV1. The default must
  expose one device, return an empty encoder list and reject encoder frames.
- The original encode and concurrent cases expect three starts, 63 accepted
  and 63 queued frames, two deliberate 10-bit rejections and zero drops.
- Additional 720p cases exercise 120 ordered timestamps per codec, four
  outstanding frames under a stalled firmware model, one keyframe request,
  two range changes and HFI CBR/CFR settings. Invalid inputs, a failed sync
  control and two allocation failures per codec bring the total to five
  starts, 311 accepted frames, 305 queued samples, ten deliberate rejections
  and six injected drops. A subsequent frame must succeed in each session.
- A decoder test covers per-frame finish, a pause past the 16-frame replay
  window and replay after an idle release. Both codecs receive a frame while
  the finish callback is still running. The core register model exercises
  refusal, timeout, overlapping init, watchdog and stale recovery. Python's
  `plistlib` checks the capability and property dictionaries independently.

Only temporary host-test copies adapt the x86 memory barrier, glibc thread
type and BSD string routine. The pinned full-stack fixture still expects
UBWC stride for linear AV1. The temporary test checks its absence, matching
`tests/session_host.c` and the pinned linear-output fix. This is an adapted
simulation. It does not validate ARM barriers, real DMA or the macOS IOSurface
traps. The mock firmware generates prepared NAL units. It cannot establish
picture quality, real-time performance or sustained bitrate.

## Manual device acceptance

The following commands are for a future hardware test after build approval.
Compile the standalone probe on a Mac with Xcode.

```sh
xcrun --sdk macosx clang++ -arch arm64 -std=c++17 -O2 -Wall -Wextra -Werror -fobjc-arc \
  -framework Foundation -framework CoreFoundation -framework CoreMedia \
  -framework CoreVideo -framework VideoToolbox tools/sheng-video/verify.mm -o sheng-video-verify
```

On the target tablet, close all other encoders and run `./sheng-video-verify`.
Then repeat with `./sheng-video-verify --realtime`. The second run sets and
reads back RealTime, no frame reordering, 60 fps and 6 Mbit/s CBR. It requests
another keyframe halfway through each case. Both runs report local submission
to callback times in microseconds (p50, p95 and maximum) and peak outstanding
frames. Compare matched runs on the same image at similar temperatures.
These measurements include the framework and transport. They do not isolate
VPU time or measure network and display latency.

The probe produces synthetic 1280 × 720 input at a requested 60 frames per second
for 120 frames per codec and color range. It requires hardware acceleration,
checks the encoder property before and after encoding, then decodes and
checks every frame's timestamp, dimensions and luminance pattern. Each case
requires exact counter deltas with no rejection or drop. Missing or disabled
telemetry, reset, rollover and unrelated encoding invalidate the result.
Decoding here checks integrity and may use a software decoder. The patterns
do not establish color fidelity or throughput.

Record the source revision, boot image and results for all four cases.
Check ordinary playback, application fallback, heat and memory pressure
separately. An actual macOS SDK compile, kernel link, available kernel text
space, VPU operation and tablet acceptance remain unverified.
