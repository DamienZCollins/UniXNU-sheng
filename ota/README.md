# Experimental sheng updates

The former `dev` branch is preserved in `main` as source only. This experiment targets an existing 8 GiB / 256 GB Xiaomi Pad 6S Pro running single-system macOS 27.3, build 26C5035r, with 16 KiB CPU pages. It has offline source checks and simulated transactions. **No OTA-enabled kernel, firmware, helper, live feed or successful hardware update has been demonstrated.** The ordinary workflow on `main` does not include the boot selector.

| Goal | Start here | What changes |
| --- | --- | --- |
| Check or update Desk, Power and Tools | [Desktop guide in Chinese](../tools/sheng-ota/desktop.zh-CN.md) and [client distribution](../tools/sheng-ota/distribution.md) | User-owned applications and cache. No system helper required. |
| Check kernel eligibility | [Storage layout](common/geometry.md) and [first deployment](BOOTSTRAP.md) | The old `2a3fb9c` installation can download a candidate. It cannot stage one. |
| Prepare a first or replacement bootstrap | [Source inputs](SOURCES.md), [maintainer guide](../tools/sheng-ota/README.md), [helper deployment](../tools/sheng-ota/helper.md) | A separate, explicitly requested macOS build and a separately authorized fixed installation are required. |
| Test a staged kernel | [Kernel menu](../tools/sheng-ota/desktop.zh-CN.md#区分两个入口) | The helper calls a restricted kernel control. User-space tools never request a reboot. |
| Recover | [First deployment and rescue](BOOTSTRAP.md#one-boot-rescue) and [package recovery](../tools/sheng-recovery/README.md) | Keep the original system, verified backups and private receipts available. |

## Update sequence

1. Enroll a 32-byte Ed25519 **public** key, its independently verified SHA-256 and a minimum positive release number. Releases may be on a fixed HTTPS host list or supplied locally. The public key, profile, release number, issue time and expiry are checked before downloads. An expired catalogue can still identify a past boot for confirmation and recovery.
2. A desktop release switches all three archives together under `~/Applications/Sheng OTA`. Rollback retains the highest accepted sequence. It leaves manually installed applications in place. macOS code signing is checked separately from release authorization.
3. A kernel release is an age-encrypted, verified three-file maintenance package. The operator's separate age identity stays on the owner's machine. The client verifies the original installation seed, board inputs, build revision, release floor and owner. Only the packed `UNXNFAT1` payload is eligible for staging. Changing the firmware selector, boot shim, DTB, public key or base floor requires an independently validated new bootstrap.
4. A fixed cold boot and persistent Data must be observed before activation. This is a local owner assertion supported by bootloader and build evidence. It is not remote hardware attestation. A temporary boot alone cannot authorize installation. Keep the successful physical boot slot under the [separate A/B procedure](../tools/sheng-slots/README.md).
5. Stage checks the full input, writes the inactive 192 MiB bank and checks input and stored SHA-512 values before publishing a new 4 KiB record. The running confirmed bank and embedded baseline remain available. A write interruption after reuse begins may destroy the **older** fallback in that inactive bank. Never assume three complete bootable versions.
6. The firmware checks the layout, binding, signed ticket, payload digest and framing. It durably increments the trial count before handing off the candidate. After **two unconfirmed starts**, the next start selects a verified fallback. A hang may still require recovery and another manual start. The firmware can request a cold reset if DMA ownership cannot be released safely.
7. Confirm from the actual trial desktop after checking input, networking and Data. The client checks the running revision, mode, journal generation and five installed files. Check the next cold boot. For an interrupted action, first inspect the live journal. Reconcile repairs local receipts only. An unrecognized transition remains blocked.

The publisher and tablet compare a digest of the fixed firmware, boot shim and device tree against the activated installation. Only the variable ARM image size is excluded. Ordinary temporary options such as `focus-pen` require a regular maintenance boot. The trial generator rejects OTA images because the firmware could select another bank and consume a trial attempt.

The firmware uses modes 0 for the embedded baseline, 1/2 for trials and 3/4 for confirmed banks. A deliberate key rescue skips the OTA handoff, so even status may be unavailable. Low battery, heat, invalid sensors, sleep and storage faults can temporarily prevent status or writes. See [the transport notes](firmware/transport/README.md) for device assumptions.

The two banks are distinct from Android `boot_a` and `boot_b`. Staging and confirmation never edit the GPT or the physical slot retry counter. The firmware verifies signed tickets offline. Journal generations and the local high-water mark protect normal update ordering. They cannot establish anti-rollback against someone with unrestricted physical storage access. The encrypted download protects transport and archives. Treat the unpacked on-device bank, private cache and verification scratch files as confidential.

## Reproduce offline checks

Use Python 3.12, a supported `cryptography` wheel, initialized board submodules, the [pinned companion sources](../configs/companion-pins.toml) and the [verified external dependency cache](SOURCES.md). Run from the device checkout.

```bash
python3 -I -B -W error scripts/check-sheng-ota.py --strict-posix \
  --core ../UniXNU --uefi ../uefi-sheng --sources "$SOURCES"
```

Use `--json` for a path-free summary. On Windows omit `--strict-posix`. Add `--require-parser` with `pycparser` installed to check the transport's C grammar with stubbed types. The suite checks signed synthetic releases, private file rules, interrupted downloads, mocked helper calls, trial and rollback transitions, storage boundaries, firmware choices and pinned source selection. It never compiles the product, requests elevated access or touches a block device. The synthetic EFI, FAT and hardware interfaces do not establish that macOS can boot.

Before any daily use, verify the actual FD and kernel link margins, controller ownership and SMMU handoff, root mount, observed UFS geometry, recovery buttons, macOS helper, Data persistence, code signatures and a full upgrade and rollback on suitable test hardware. A prototype that fails any check should stay off the daily installation.
