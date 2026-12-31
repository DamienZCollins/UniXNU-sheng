# Offline boot package recovery for sheng

This tool protects **local boot packages** for the existing 8 GiB, 16 KiB
macOS 27.3 (26C5035r) installation. It has no device transport, installer,
partition editor or key handling. It cannot recover personal files, a
running Data volume, an Apple account, the user's passcode or an A/B slot.

Use Python 3.12 with the repository's
[pinned verification dependencies](../../scripts/maintenance-requirements.txt).
Keep sources, outputs, temporary files and receipts in private storage
outside the checkout. Use a trusted local directory without competing
writers. Backup and restore need hard links within the output filesystem.
Use an independently protected copy on separate storage. Backups of
decrypted packages remain plaintext and contain private installation data.
The tool never extracts the seed to a standalone file.

## Accepted inputs

| Package | Verification and recovery |
| --- | --- |
| Original Actions ZIP | The archive, image and old kernel must match the pins in [maintenance-boot.py](../../scripts/maintenance-boot.py). The historical menu and AKS parameters differ. It remains an archive for input recovery only. |
| RC1 ZIP or directory | Exact pinned RC1 image with its checksum and optional matching manifest. An image-only ZIP also works for this pin. A temporary checksum is derived for verification only. Restoration preserves the actual members. |
| Source build | Decrypted uncompressed tar from the [maintenance workflow](../../.github/workflows/package.yml), a ZIP or a directory with precisely `boot-8gb.img`, `boot-8gb.img.sha256` and `boot-8gb.json`. The final SHA-256 and full kernel commit must come from an independent trusted record. |

The tool reads only bounded, regular package members at the archive root.
It rejects unrelated files, links, duplicate names and missing checksums
for new builds. Keep encrypted `.age` files and private keys separate.
Use the [existing decryption instructions](../../FORK.md#github-actions) first.

## Commands

Run from the checkout. The examples use shell variables for private
paths and trusted values. On Windows, use the same arguments with the
Python executable from the maintenance environment.

```sh
TOOL=tools/sheng-recovery/recovery.py
python3 "$TOOL" check "$PRIVATE/rc1.zip"
python3 "$TOOL" backup "$PRIVATE/rc1.zip" --out "$BACKUPS/rc1"
python3 "$TOOL" backup "$PRIVATE/sheng-8gb.tar" --out "$BACKUPS/new" \
  --expected-commit "$SOURCE_COMMIT" --expected-sha256 "$BOOT_SHA"
```

Save each printed `receipt_sha256` outside its backup. The receipt binds
the container, all members, boot size, digest and kernel revision.
It contains no installation seed digest, absolute path or device serial.
For directories, backup copies the original files. For archives it keeps
the exact ZIP or tar bytes. The receipt is published last. A folder with
no verified receipt is incomplete.

```sh
python3 "$TOOL" verify "$BACKUPS/rc1" --receipt-sha256 "$RC_RECEIPT"
python3 "$TOOL" compare "$BACKUPS/rc1" "$BACKUPS/new" \
  --receipt-sha256 "$RC_RECEIPT" --other-receipt-sha256 "$NEW_RECEIPT"
python3 "$TOOL" restore "$BACKUPS/new" --receipt-sha256 "$NEW_RECEIPT" \
  --out "$PRIVATE/restored-new"
```

Every restore checks the receipt, package bytes and boot contents before
publishing. It requires an unused directory and publishes the image last.
For RC1 or source archives, add `--keep-archive` to restore the unchanged
archive instead of its files. After a crash, keep the verified source,
treat any partial destination as untrusted and select a fresh destination.
A package that fits 192 MiB still needs device-specific validation.

To compare with an **existing** 192 MiB regular-file readback, add
`--readback "$PRIVATE/boot.full"` to `check`. This verifies only the
packaged length. With `--partition-sha256 "$FULL_SHA"` the entire partition
copy including trailing bytes must also match its independent digest.
A prefix match does not establish padding, slot, device identity or
successful startup. For A/B metadata see [sheng-slots](../sheng-slots/README.md).

## Why the system layout stays fixed

The [OnePlus menu](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/boot/menu/config.py)
and [installer](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/tools/installer/main.py#L1153-L1178)
rely on Stage 0, an ESP, separate NVRAM and a macOS container. They can
replace ESP components or paired System and Preboot volumes, with separate
Data preservation checks. sheng embeds its menu and payload in the boot
image and uses a 210 GiB Data store in userdata. A local package restore
cannot perform those OS updates.

[PR #396](https://github.com/UniXNU/UniXNU-sheng/pull/396/files) at
`c761fcc3` targets a 144 GiB unixnu partition, rewrites the UFS root
selector during packaging and chooses 120 GiB Data.
[PR #375](https://github.com/UniXNU/UniXNU-sheng/pull/375/files) at
`f5c1cc1e` selects a UFS fork, a 120 GiB unixnu partition and 100 GiB Data.
The macOS 15 setting selects a CI host. Both layouts require an existing
separate root and compatible boot chain. The [experimental partitioner](https://unixnu.com/porting/dual-system-partition)
expects Android F2FS, while the current sheng userdata starts with a UniXNU
root manifest. Keep the single-system layout intact.

## One feature per temporary boot

Use a new source build with the exact `kern.unixnu_sheng_trials` catalog.
An original ZIP, RC1, an older kernel, an existing trial or a modified
maintenance menu cannot be used. Verify the source commit and SHA-256
independently. The example produces a separate private directory.

```sh
python3 -B tools/sheng-recovery/trial.py "$PRIVATE/restored-new" adaptive-panel \
  --expected-commit "$SOURCE_COMMIT" --expected-sha256 "$BOOT_SHA" \
  --out "$PRIVATE/panel-trial"
```

| Selection | Only change to the original profile |
| --- | --- |
| `focus-pen` | `touch-pen=4` |
| `adaptive-panel` | `panel-auto=1` |
| `external-hidpi` | `dp-hidpi=1` |
| `dp-audio-check` | `dp-audio-check=1` queries DSP module availability at boot. No audio stream is created. |
| `slot-read` | `sheng-slot-read=1` permits a separate privileged observation. No automatic I/O. See the [shared storage risk](../sheng-slots/README.md). |
| `wifi-retention` | `wifi-pcie-retain=1` |
| `enterprise` | `wifi-eap=1` |
| `rear-autofocus` | `sheng-cam-af=1` |
| `idle-usb` | `disp-standby=3 usb-idle=1` |
| `wake-after-120` | `platform-sleep-wake-after=120 platform-sleep-psci=0` |

Each output has a new digest and receipt. Only the menu changes. All seven
payload files must match the verified source after the change. Keep the
original bundle unchanged and prepare every trial from it. The image carries
private installation data. It is intended only for an authorized temporary
boot. The normal maintenance verifier rejects a trial. The helper does not
boot, flash, switch slots or confirm successful startup.

An open network with a captive portal does not need `enterprise`. The timed
wake trial uses an interruptible wait and cannot test RTC or deep sleep.
The optional video encoder requires a distinct source build.

## Reproduce the checks

The first two commands use Python's standard library. The last two need the
pinned packages and room for two temporary 256 MiB FAT copies. All fixtures
are synthetic. No firmware, personal images, real keys, device or network
are needed during the checks.

```sh
python3 -B scripts/check-maintenance-boot.py
python3 -B scripts/check-sheng-recovery.py
python3 -B scripts/check-sheng-recovery-efi.py
python3 -B scripts/check-sheng-trial.py --efi
```

The EFI test supplies a test seed digest and synthetic firmware metadata.
It runs the real 256-chunk EFI decoder, FAT reader, menu, seven-file payload
and build-record checks. It then restores the three original files and
compares every byte. These checks establish host behavior only.
