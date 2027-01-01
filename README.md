# UniXNU-sheng · Xiaomi Pad 6S Pro 12.4

[Simplified Chinese](README.zh-CN.md) · [Upstream](https://github.com/UniXNU/UniXNU-sheng) · [Validation](reports/sheng-8gb-maintenance-validation.md) · [Changelog](CHANGELOG.md)

**Maintenance ended on 1 January 2027.** For ongoing device support, follow [UniXNU-sheng](https://github.com/UniXNU/UniXNU-sheng).

This fork preserves the source code, tools and test results for an existing macOS installation on the **8 GB / 256 GB Xiaomi Pad 6S Pro** (`sheng`, Snapdragon 8 Gen 2). It targets macOS 27.3 build `26C5035r` with 16 KiB CPU pages and NativeMetal.

> **Do not use the partitioning tools on Android or dual-boot devices.**
>
> The maintenance image expects macOS in `userdata` and requires the original installation seed. Writing the single-system root image to `userdata` erases Android data. This repository provides no general-purpose installer, dual-boot image or public update feed.

## Fixes submitted upstream

Each patch is independent of this fork's installation profile. The linked pull requests track review and merge status.

| Area | What the patch addresses |
| --- | --- |
| [Fingerprint packaging · #411](https://github.com/UniXNU/UniXNU-sheng/pull/411) | A clean build can prepare the runtime before the FPC and KeyMint firmware files are available. |
| [USB-C charging · #412](https://github.com/UniXNU/UniXNU-sheng/pull/412) | A missing connector temperature reading can release a previously triggered current limit. |
| [Wi-Fi · Ath12kWifi #36](https://github.com/UniXNU/Ath12kWifi/pull/36) | A previously selected WPA protocol can survive a switch to an open network and cause association to fail. |

## Versions and verification

`main` contains the maintenance history, the optional [OTA experiment](ota/README.md) and both sheng fixes submitted above. The original build and test results refer to the exact revisions below. The two sheng PR branches remain available for upstream review.

| Source | Scope and evidence |
| --- | --- |
| [Build #42 · `dbe4e1f`](https://github.com/DamienZCollins/UniXNU-sheng/tree/dbe4e1f89e8e4761fa3a4b7038d5e42d5641548a) | Last maintenance build. [Actions run #42](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52995597277) produced an encrypted boot package and three desktop archives. Package verification passed. The final image was never tested on the tablet. |
| [OTA · `cdaeac9`](https://github.com/DamienZCollins/UniXNU-sheng/tree/cdaeac96b9547a5054bab72a54c3e75ce18041eb/ota) | Experimental signed desktop and kernel updates. The offline suite passed 241 tests on Linux. The OTA firmware, helper and kernel have not been built or tested on the tablet. |
| [Upstream v1.1.2](https://github.com/UniXNU/UniXNU-sheng/releases/tag/v1.1.2) | Common starting point. The [integration notes](reports/8gb-macos-integration.md) credit earlier community work. |

## Code and tools

- **Connectivity and input** · [Open Wi-Fi analysis](reports/sheng-open-wifi-26C5035r.md), Bluetooth keyboard readiness, cover key mapping, display wake and an optional [Focus Pen M80p driver](tools/sheng-pen/README.md).
- **Display and media** · [Rotation and ambient color](tools/sheng-rotation/README.md), 60/120 Hz trials, external display recovery, [separate speaker and microphone devices](tools/sheng-audio/README.md), camera recovery and [rear light controls](tools/sheng-torch/README.md).
- **Power and diagnostics** · Charging and thermal policy, [sleep measurements](tools/sheng-sleep/README.md), [Apple service checks](tools/sheng-apple/README.md) and [A/B recovery evidence](tools/sheng-slots/README.md).
- **Desktop** · [Sheng Desk](tools/sheng-desk/README.md) integrates the menu bar, [on-screen keyboard](tools/sheng-osk/README.md) and [Sheng Power](tools/sheng-power/README.md). These are separate user applications.

The standard build keeps 120 Hz and hardware decoding. Pen input, adaptive refresh and other [single-option trials](tools/sheng-recovery/README.md) require separate selection. [8-bit video encoding](tools/sheng-video/README.md) needs a separate build. DisplayPort audio playback, chip-level deep sleep and hardware virtualization remain unverified or incomplete.

## For readers and maintainers

Start with the [maintenance notes](FORK.md), [device record](porting.toml) and [pinned companion revisions](configs/companion-pins.toml). The build history documents previous work. There is no scheduled release or support commitment. Never post private installation seeds, decrypted boot packages, credentials or device backups.

Thanks to the [UniXNU project](https://github.com/UniXNU/UniXNU) and the sheng driver, firmware and community contributors. See the [BSD-2-Clause-Patent license](LICENSE) and the notices in individual source files.
