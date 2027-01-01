# sheng 8 GiB maintenance validation

This report covers Xiaomi Pad 6S Pro 12.4, SM8550, an existing single-system macOS
27.3 (26C5035r) installation, 8 GiB RAM, 16 KiB CPU pages and 4 KiB GPU
pages. The 256 GB storage checks are deliberately narrower than the upstream
product matrix. Confirm the actual table and active slot separately.

## Final build record

[Run 42](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52995597277) built revision `dbe4e1f` after the host checks below. The encrypted 8 GiB package passed local verification of its image, menu, revision and installation inputs. The separately delivered application archives also passed local inspection. The final image was never booted on the tablet. The table preserves the earlier host-test scope.

## What was checked

| Evidence | Result | What remains |
| --- | --- | --- |
| Source boundaries | The board uses [locked companions](../configs/companion-pins.toml) and the SM8550 feed. Seven directly selected driver revisions are checked. Four driver gitlinks differ from the release. | Real Xcode, SDK, static link, signing and release behavior. |
| Original installation | The retained 8 GiB package matches the original archive, boot and kernel digests. Eighteen IOHIDFamily bindings, two embedded input firmware images and four wireless firmware members match. | An archive cannot identify the running slot. The earlier kernel did not export the new revision. |
| Open Wi-Fi | The prior installation timed out before receiving an address. The pinned software model reproduces and corrects a stale protected-to-open transition. | Recheck the same sequence with the new boot and adopted supplicant. See the [wireless report](sheng-open-wifi-26C5035r.md). |
| Slots | Synthetic dual tables cover count, priority, conflicting evidence, four array lengths, rejected writes, direct readback and interrupted recovery. Separate mocked fastboot cases cover one-command retry restoration on the same selected slot. | No real table collected or modified. A retry reset never proves successful startup. See [A/B operations](../tools/sheng-slots/README.md). |
| Charging and thermal policy | The battery manager passed 19,659 checks and 25 contracts. Charging passed 488 checks and 13 contracts. CPU, GPU, DDR, power transitions and partially missing sensor groups have separate cases. | Normal charger and unplug behavior, actual current, clocks, wake rate and energy use. |
| Touch and pen | The original panel firmware passed parsing and simulated transfer with retries. The keyboard firmware passed 99 transfer blocks. Focus Pen testing covers 10 stroke groups, 140 BLE checks, split contact failure injection, power and reconnect. | Pairing, pressure response, tilt, handoff to fingers and delivery to an application. |
| Desktop | The Power parser and policy passed 166 checks. The OSK model passed 119 cases in each language. Both display-helper modes and the desktop diagnostic parsers passed. | Cocoa execution, ad hoc signing, Accessibility permission and actual panel confirmation. |
| Display and USB | DP core C and C++ tests, 948 external registrations and 2,795 combined DP/USB model checks. The full 16-mode report retains handoff, scaling, audio and debug rows. | Physical receivers, lane count, USB 3 recovery and negotiated signal quality. No DP playback endpoint. |
| Camera and audio | UVC completion and teardown, synthetic CCI and lens responses, color planes, stall recovery, microphone isolation, mute retries and channel remapping. Mock arm64e syntax checks supplement host simulations. | Real privacy indication, accurate color, motor calibration, playback, recording and mute. |
| GPU and codecs | Local compute tools check selected backend and CPU agreement. Both decoder-only and opt-in 8-bit encode paths have simulated firmware and VideoToolbox host coverage. | GPU correctness and memory pressure, real hardware codec selection, latency, sustained operation and output quality. |
| Apple services | Local store snapshots, 2,048 concurrent cache reads, process and service policy observations, proxy handling and synthetic TLS outcomes. | All account-specific results. A mounted Data volume, running service and network response answer different questions. |
| Guests and recovery | 96 guest lifecycle cases, 50 Gunyah metadata cases, synthetic EFI and archive tests. The base profile fits the existing menu. Each of ten independent options preserves the installation profile. | Actual guest execution and performance. No Gunyah RM handoff, automatic fallback image or system updater. |

### Thermal regression

A held 44 °C pack reading limited the charge request to 1 A. An unconfirmed
34 °C reading previously cleared the internal release latch, so a later
43.999 °C sample could raise the request to 4 A. The revised code preserves
the limit until a valid reading reaches the original 43.5 °C release point.
A new 47 °C model reply now queues the existing 300 mA and level 15 limits
without waiting for the rest of the query cycle. These are synthetic driver
inputs and requests. No test heated the tablet. The transport still cannot
distinguish arbitrary late, unnumbered replies.

A missing or partial domain can tighten a thermal limit through surviving
hot readings. It cannot demonstrate cooling. The CPU governor enforces
the cap on its first vote. The GPU retains hot and warm hysteresis. DDR
keeps its limit when its sensor disappears. A repeated TSENS sample cannot
count as several new over-temperature events. The service reports a new
sleep epoch before reusing timestamps. A service registration failure
cannot be displayed as normal thermal pressure.

### DisplayPort audio

[The sheng board tree](https://github.com/ianchb/sm8550-mainline/blob/42f3b40c702abbc37c3a04c95af008cd283aeaf3/arch/arm64/boot/dts/qcom/sm8550-xiaomi-sheng.dts#L304-L318)
describes a Q6APM connection to DP0. The
[SM8550 HDK topology](https://github.com/linux-msm/audioreach-topology/blob/35e482d209ecacdda205eea75866a957396e7b0a/SM8550-HDK.m4#L83-L87)
and a different SM8750 project cannot establish the actual sheng firmware
topology. The optional diagnostic queries
[DISPLAY_PORT_SINK](https://github.com/torvalds/linux/blob/v6.18/sound/soc/qcom/qdsp6/audioreach.h#L30)
after the baseline PCM module responds. Inspect `dp-audio boot-amdb` and the
EDID `lpcm2x48k` field separately. The query waits up to 100 ms for a response.
The firmware can [briefly load a module to read version data](https://github.com/AudioReach/audioreach-engine/blob/d416046c2acc858400adcc605b86954c63c34cae/fwk/spf/amdb/ext/src/amdb_dynamic_loading.c#L523-L555).
The route still needs a verified playback graph, DMA ownership, clock and
packet control, hot-unplug handling and a separate CoreAudio endpoint.

## Reproduce the host coverage

Use a recursive source checkout and the fixed companion revisions on Linux
with Python 3.12, Clang 20, sanitizers, Git, Bash, awk and the normal host
utilities. Keep inputs and output logs outside the source tree.
[The suite](../scripts/check-maintenance-suite.py) copies tracked board
files to a fresh directory. It runs host models, static checks, stubbed
platform calls and synthetic package verification. It creates no bootable
image and does not contact the tablet or run a guest.

```sh
python3 -I -B scripts/check-maintenance-suite.py \
  --core ../UniXNU --soc ../UniXNU-sm8550-common --uefi ../uefi-sheng \
  --board-sources "$BOARD_REFERENCES" --iris-sources "$IRIS_LINUX" \
  --supplicant-archive "$WPA_212" --firmware "$FIRMWARE" \
  --results "$PRIVATE/new-results"
```

The suite has 112 top-level checks. Individual checks contain different
numbers of assertions. A successful run cannot establish a percentage of
working hardware. The board references are the pinned DTS, PMIC and LED
files listed in the [rear light guide](../tools/sheng-torch/README.md).
Use the four verified [Iris Linux inputs](../tools/sheng-video/README.md),
the wpa_supplicant 2.12 archive and the six pinned files from the
`novatek`, `nanosic` and `wcn7850` subdirectories. Omitting `--firmware`
runs only the corresponding software models. Darwin-only SDK and HAL work
still needs a Mac. The suite does not run a privileged operation.

On a host with the [pinned maintenance reader](../scripts/maintenance-requirements.txt),
also exercise the private, non-bootable synthetic FAT fixtures and optionally
verify an existing trusted archive without writing its firmware out.

```sh
python3 -B scripts/check-sheng-recovery-efi.py
python3 -B scripts/check-sheng-trial.py --efi
python3 -B scripts/check-sheng-hid-bindings.py --core ../UniXNU --reference-archive "$ORIGINAL_ARCHIVE"
python3 -B ../UniXNU/scripts/porting-record.py check --device . --base 14c2eed
git diff --check 14c2eed HEAD
```

No new OS image or application was built. No remote dispatch, account
change, partition write, flash, slot change or device restart was part of
the checks.

## Reference work and scope

The earlier [14-port integration](8gb-macos-integration.md) remains in
history. Later work revisits these proposals without asserting that each
pull request was merged unmodified.

| Source | Adaptation |
| --- | --- |
| [#318](https://github.com/UniXNU/UniXNU-sheng/pull/318), [HID #12](https://github.com/UniXNU/ShengHidInput/pull/12), [Novatek #9](https://github.com/UniXNU/ShengNovatekTouch/pull/9) | Focus Pen input, timing and BLE. See [pen verification](../tools/sheng-pen/README.md). |
| [#360](https://github.com/UniXNU/UniXNU-sheng/pull/360), [#377](https://github.com/UniXNU/UniXNU-sheng/pull/377), [#321](https://github.com/UniXNU/UniXNU-sheng/pull/321) | Four-way rotation, optional ambient warmth and external scaling. Desktop input uses system Accessibility options. |
| [#261](https://github.com/UniXNU/UniXNU-sheng/pull/261), [#262](https://github.com/UniXNU/UniXNU-sheng/pull/262) | Explicit enterprise integration, AWDL diagnostics, lifetime and coexistence tests. |
| [#191](https://github.com/UniXNU/UniXNU-sheng/pull/191), [Iris changes](../tools/sheng-video/README.md) | Separate 8-bit encoder experiment with decoder regressions. |
| [DWC3 #8](https://github.com/UniXNU/QcomDwc3/pull/8), [#6](https://github.com/UniXNU/QcomDwc3/pull/6) | Host guard and USB 3 restoration adapted to the shared camera clock. |
| [OnePlus Pad 2 Pro v1.2.0](https://github.com/yzddmr6/onepluspad-2pro-macos/tree/f54fbf6c57a8a744725562eb211d82712d6c9869) | Comparison of feature coverage, desktop ergonomics, boot acknowledgement and acceptance criteria. Its SM8750 storage, firmware and display timings are not interchangeable with sheng. |
