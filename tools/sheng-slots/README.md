# sheng A/B state, recovery rehearsal and success acknowledgement

The maintenance profile is macOS 27.3 (26C5035r), 8 GiB RAM, 16 KiB CPU pages and the
unmodified 256 GB userdata geometry. The macOS observer and the
`slots.py` tools are read-only on the device. `repair.py` contains an
explicitly gated one-time Linux repair. The separate `rearm.py` is only for
the dual-exhaustion case. There is no automatic success service.
The offline model and captured backups are metadata records. Never flash
these files. Keep all captures outside the checkout on private storage.
Use Python 3.11 or later from the device repository.

## What the sources establish

- [Issue #379](https://github.com/UniXNU/UniXNU-sheng/issues/379) reports
  a fixed sheng installation reaching the desktop while both retry counters
  eventually ran down. AOSP defines [fastboot slot state](https://source.android.com/docs/core/ota/ab/ab_implement)
  and [bootloader retry semantics](https://source.android.com/docs/core/architecture/bootloader/updating).
  The active slot is a bootloader choice. It cannot identify the operating
  system that reached user space. A successful slot can have zero retries.
- [Xiaomi's sheng-u-oss device tree](https://github.com/MiCode/kernel_devicetree/blob/c4e85e1569f8acbbfe8e6dd694623aa56e424c60/qcom/kalama.dtsi#L1914-L1922)
  describes the UFS controller at 0x1d84000. [Xiaomi's Linux GPT reader](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/29db5d592c5b577aa9d9611da988a5e071d100dd/block/partitions/efi.c#L326-L448)
  checks headers and entry CRCs. Neither supplies this tablet's boot map.
  [ShengUfs](https://github.com/UniXNU/ShengUfs/blob/d9cdb02ce0f9a601224612cbbc791dc71c101801/NativeUfs.cpp#L2252-L2296)
  searches LUNs 0 through 5 by label. Its [write policy](https://github.com/UniXNU/ShengUfs/blob/d9cdb02ce0f9a601224612cbbc791dc71c101801/RootCommands.h#L649-L687)
  restricts ordinary writes to the Data and log windows on LUN 0.
  [ShengBootGuardDxe](https://github.com/UniXNU/uefi-sheng/blob/f8cd5789f33614fabee0901fbb512b050efbaa58/Platforms/Xiaomi/shengPkg/Drivers/ShengBootGuardDxe/ShengBootGuardDxe.c)
  services the watchdog. It does not acknowledge an A/B boot.
- [Debian sheng #18](https://github.com/ianchb/debian-sheng/pull/18)
  describes a successful A-slot test with qbootctl after partition links appeared.
  [NixOS sheng](https://github.com/DotRedstone/nixos-sheng/blob/aa082a774b258997f7a8e2ca80be10e26ea19556/nixos/modules/sheng-boot-slot.nix)
  checks B before its user-space service runs. Its [restore log](https://github.com/DotRedstone/nixos-sheng/blob/aa082a774b258997f7a8e2ca80be10e26ea19556/docs/uboot-efi-experiment_zh.md#L197-L209)
  records a 192 MiB boot partition. A [separate sheng report](https://github.com/CrossDarwin/macOS-ForSheng/blob/ca57db73c066162323e77156a9f0f1d72b1de4ff/docs/history/status-before-panic-qr.md#L722-L725)
  associates boot attributes with sde, [identified as LUN 4 there](https://github.com/CrossDarwin/macOS-ForSheng/blob/ca57db73c066162323e77156a9f0f1d72b1de4ff/docs/history/status-before-panic-qr.md#L1331-L1335).
  Device letters, partition numbers and that LUN assignment are never used as defaults here.
- [Qualcomm EDK2](https://github.com/edk2-porting/edk2-msm/blob/e1952621f419f8db60ed28271264e1b5184c571d/GPLDrivers/Include/Library/BootSlotLib/PartitionTableUpdate.h#L94-L114)
  defines priority on bits 48–49, active on 50, retries on 51–53, success on
  54 and unbootable on 55. The [OnePlus installer](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/tools/installer/boot_slot.py)
  sets a whole attribute byte for A. Its [separate guard](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/boot/guard/boot_guard.h)
  counts failed payload starts on a dedicated partition.
  The [AOSP misc control structure](https://android.googlesource.com/platform/hardware/interfaces/+/refs/heads/main/boot/1.1/default/boot_control/include/private/boot_control_definition.h)
  is another implementation choice. We have no proof that the sheng ABL uses this
  structure or has an equivalent payload guard. Neither is modified here.
- **Do not substitute a generic mark command.** The reviewed
  [qbootctl list](https://github.com/linux-msm/qbootctl/blob/39a6e6daaf029fb0a083777679a15ea2c18f72de/gpt-utils.h#L79-L88)
  includes abl, tz, vbmeta and modem. Its [mark implementation](https://github.com/linux-msm/qbootctl/blob/39a6e6daaf029fb0a083777679a15ea2c18f72de/bootctrl_impl.c#L169-L262)
  can update many partitions across LUNs. Only the queries `-c`, `-n` and
  `-b` are used. The current-slot query can fall back to the GPT.

## Collect and compare

Use existing evidence first. [The original reader](../../scripts/maintenance-slots.py)
takes ten named fastboot fields. Rehearsal and post-change verification
also require `serialno`, `slot-count`, `has-slot:boot`, `partition-size:boot_a`
and `partition-size:boot_b` in the same private snapshot. The original
`--serial` mode still queries only ten fields. Avoid collecting unrelated
variables. Both readers reject reported command failures, duplicate fields,
unknown slots and contradictory topology. Older ten-field snapshots remain
usable for audit. Do not repeat boots to manufacture matching counts.

On an already trusted sheng Linux recovery environment, use a private output
directory on **independent storage**. Use an environment without an automatic
marking service. The trusted system must supply a root-owned
`/usr/bin/qbootctl`, the mainline sheng device tree with a consistent firmware serial
from the device tree, bootconfig or kernel command line and unique udev links for both boots and userdata. The collector
checks the resolved SCSI LUN, Linux device numbers and 512-byte sysfs units,
then reads only the GPT windows and both boot partitions for hashing.
No payload bytes are saved. It rechecks device identity and geometry.

```sh
python3 tools/sheng-slots/slots.py capture --manifest "$PRIVATE/boot-8gb.json" --out "$PRIVATE/before.sgpt"
python3 tools/sheng-slots/slots.py audit --backup "$PRIVATE/before.sgpt" --snapshot "$PRIVATE/before.txt"
```

With `--manifest`, capture checks the schema 1 or 2 source record, the exact
payload file list, the installation seed digest and the active image prefix
length and SHA-256. A mismatch stops capture before it publishes a file.
Verify the package independently before trusting its record. For a legacy
or unidentified installation, omit `--manifest` to collect the full partition
hashes without a separate packaged image prefix. Rehearsal still requires
a matching, tagged source build. Use the same capture options for readback.

Save the printed backup SHA-256 separately. The 48 KiB backup contains a
4 KiB private header, the first six sectors and the last five sectors.
The supported subset uses 4096-byte logical sectors, a protective MBR,
two 92-byte GPT 1.0 headers, two matching arrays of 32, 64, 96 or 128
entries of 128 bytes inside four-sector reservations and
both boot, init_boot, vendor_boot and dtbo pairs. Boot must be 192 MiB
per slot. Any deviation needs manual review. The tool never guesses a
disk from a name such as sde. [Qualcomm ptool](https://github.com/guspan-tanadi/qcom-ptoolfromqualcomm-linux/blob/main/ptool.py#L731-L788) can round the entry count up to a whole sector. The [Xiaomi Linux reader](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/29db5d592c5b577aa9d9611da988a5e071d100dd/block/partitions/efi.c#L194-L211) recognizes protective lengths of disk size minus one or 0xffffffff.

For an existing whole boot-LUN image, replace `--backup` in `audit`
with `--image`. This checks a regular file's two GPT windows without
claiming any physical device identity. Audit returns 0 for an already
successful active slot, 1 for an unconfirmed slot and 2 on error. An active
GPT entry with zero priority fails audit even if its success bit is set.

## Offline rehearsal

Independently verify the source-built `boot-8gb.json` and image with
[maintenance-boot.py](../../scripts/maintenance-boot.py). Use a trusted
prior observation of a **fixed** macOS boot on this tablet. The private
`desktop.json` must have exactly these fields.

| Field | Value |
| --- | --- |
| `device_tag` | SHA-256 hex of ASCII `sheng`, one NUL and the lowercase fastboot serial from the independent observation |
| `slot` | `a` or `b` from that fixed boot |
| `source` | `fixed` |
| `desktop`, `persistent_data` | Both JSON booleans set to true after independent checks |
| `image_sha256` | Trusted packaged image digest |
| `sheng_build` | Observed `kern.unixnu_sheng_build` value matching `sheng/26C5035r/8gb/16k/<40-digit commit>` |

A temporary boot, an untagged legacy image or an inferred slot is insufficient.
The record is an operator observation, with no cryptographic attestation.
Supply independently saved **whole** boot partition files, including padding.
They must match the capture. Their hashes alone cannot prove either boots.

```sh
python3 tools/sheng-slots/slots.py rehearse \
  --backup "$PRIVATE/before.sgpt" --backup-sha256 "$BEFORE_SHA" \
  --manifest "$PRIVATE/boot-8gb.json" --desktop "$PRIVATE/desktop.json" \
  --snapshot "$PRIVATE/before.txt" --rollback-a "$PRIVATE/boot_a.full" \
  --rollback-b "$PRIVATE/boot_b.full" --out "$PRIVATE/model.sgpt"
python3 tools/sheng-slots/slots.py restore \
  --backup "$PRIVATE/before.sgpt" --backup-sha256 "$BEFORE_SHA" \
  --interrupted "$PRIVATE/model.sgpt" --out "$PRIVATE/restored.sgpt"
```

The model sets **only bit 54** on the matched active boot entry. It updates
the alternate array sector and header, checks that copy, then does the
same for the primary. `--stop-after 1` through `4` selects an interruption
point. Recovery accepts these states and prefix tears of one affected sector.
It creates a byte-identical copy of the original backup. Unknown damage,
a stale backup or an exhausted active slot stops the operation. Each output
uses a new filename outside the checkout and a verified temporary file on
a filesystem with hard link support. Model files carry a separate magic.

## One-time success acknowledgement

`repair.py` is a separate, experimental **physical metadata writer** for
a trusted, independently booted arm64 Linux recovery environment on sheng.
It never runs as part of macOS, a build, an update, a boot, or an audit.
No physical success mark has been attempted by this development work.
The existing desktop and a positive retry count do not by themselves
authorize a write.

### Scope and stop conditions

- The purpose is to stop consuming retries **before** exhaustion. ABL can
  leave a successful slot with zero retries. There is no reason to refill a
  successful slot. This utility never resets counts or changes priority,
  unbootable flags, the other slot, boot payloads or the UFS boot selection.
- Stop on an unconfirmed active slot with zero retries, either copy damaged
  before preparation, a slot that is not bootable, ambiguous partition names,
  conflicting state, a changed seed or a different device. A device with
  both slots marked unbootable requires a separate recovery assessment.
  Do not keep rebooting to test the counter.
- Require a current 15-field bootloader snapshot for this **same** unit,
  trusted evidence of the fixed slot actually reaching the desktop with
  known persistent user data, an independent recovery method, reliable
  power and private storage on a second physical medium. The current slot
  reported in fastboot is the selection for the next boot. It is not proof
  of the previous boot source. A temporary boot is never eligible.
- The recovery environment must have no other raw writer, automatic marking
  service or mounted boot-LUN partitions. A normal Linux installation may
  already run [qbootctl.service](https://github.com/ianchb/debian-sheng/pull/18).
  The utility rejects active or enabled known systemd writers. An exclusive
  block open and an advisory lock cannot prevent all uncooperative writers.
  A competing service or intervening boot invalidates the evidence.
- Require Python 3.11+, actual sheng UFS and kernel-supplied identity, udev
  by-partlabel links, the read-only queries of a trusted qbootctl installation
  and a physical backup volume that supports hard links, owner-only permissions
  and fsync. Disk paths and offsets cannot be supplied to the writer.
  Never install an alternative OS or alter the current layout for this tool.

### Read-only steps

The dedicated `slot-read` trial on a new maintenance kernel permits one
explicit root request with `sudo /usr/sbin/sysctl -n kern.unixnu_boot_slots`.
It prints active GPT selection, priority, retry count, success and unbootable
flags for both entries. The node is masked from enumeration and refuses
requests in the normal profile. There is no timer or boot-time disk access.
It reads two fixed windows, verifies the UFS descriptor, CRCs, labels and
both boot extents, and discards a sample that overlaps a power transition.
**A transport timeout can take the root controller offline.** Its one-second
budget stops starting more work. It cannot cancel an existing storage wait.
Prefer an existing bootloader snapshot. Starting a trial solely to inspect
a low retry count adds risk and provides no fixed-boot evidence.

If already in bootloader fastboot with a known serial, the following reads
only the named fields. Keep the snapshot private. Exit 1 means the complete
snapshot was collected but the selected slot is unconfirmed. Exit 2 means
an error. Without the independent observations above, stop after this step.

```sh
python3 tools/sheng-slots/slots.py snapshot --serial "$SERIAL" --out "$PRIVATE/before.txt"
```

The offline `observe` command records the operator's independent observation.
Only supply `--confirmed-desktop-and-data` after verifying both. It does
not boot or inspect a device. For a normal schema 2 maintenance build,
use the independently recorded SHA-256, running build tag and source manifest.

```sh
python3 tools/sheng-slots/slots.py observe --snapshot "$PRIVATE/before.txt" \
  --fixed-slot "$FIXED_SLOT" --confirmed-desktop-and-data --observed-build "$OBSERVED_BUILD" \
  --manifest "$PRIVATE/boot-8gb.json" --expected-sha256 "$BOOT_SHA" \
  --out "$PRIVATE/desktop.sheng-slot.json"
```

For the original `2a3fb9c` only, replace the manifest and observed-build
arguments with `--original-archive "$PRIVATE/images-macos-16k-8gb.zip"`.
The tool checks the pinned archive hash and full original boot digest.
It records this case as `legacy-2a3fb9c`, with the archive hash instead of
inventing an observed build tag. The installed prefix must separately match
all 71,995,392 bytes of that image. RC1, a trial, a different legacy image
and an encoder experiment are rejected. No fresh build is required for
the exact pinned original.

### Prepare, check, then decide

In the trusted recovery environment, prepare an **empty** owner-only
directory on independent storage for the backup. Select the full 40-character
commit and 64-character boot SHA from trusted records. Commands below use a
Bash array to avoid repeating private paths. For the historical case set
`origin=(--original-2a3fb9c)` instead of the manifest line.

```bash
origin=(--manifest "$PRIVATE/boot-8gb.json")
evidence=(--snapshot "$PRIVATE/before.txt" --desktop "$PRIVATE/desktop.sheng-slot.json"
          --folder "$BACKUP" --expected-sha256 "$BOOT_SHA" --expected-commit "$COMMIT"
          "${origin[@]}")
python3 -B tools/sheng-slots/repair.py prepare "${evidence[@]}"
```

Preparation does not open any device for writing. It saves both complete
192 MiB boot partitions including padding and a 48 KiB metadata backup.
The files may contain private installation material. Save the printed
`backup_sha256` separately. If success is already set, no change is needed.
Confirm an independent copy and a compatible rescue environment before
considering a write. Verify the exact device, fixed boot and remaining
attempts again. The user must authorize the actual modification separately.

### Physical transaction and recovery

Only the `apply` and `recover` subcommands of `repair.py` may open the
verified boot LUN for writing. Both require the same full evidence array,
`--backup-sha256` and an operation-specific `--confirm` string. For an
authorized mark the string is `mark-successful-a` or `mark-successful-b`
and must identify the independently verified active slot. Check `apply
--help` first. Nothing in this repository invokes a write automatically.

The transaction rechecks the live geometry, both complete partition hashes,
the installed prefix and both GPT copies on an exclusive descriptor.
It sets bit 54 on the active boot entry only. There are four 4 KiB sector
writes, alternate entries and header, then primary entries and header.
Each write is followed by fsync and direct readback of both windows.
The other copy must validate before every write. All unaffected bytes are
compared, including other flags, unused bytes and unrelated entries. A
second independent capture using Linux and qbootctl must match before
`after.sgpt` is published.

Exit 3 means the result may be incomplete. **Do not restart, cut power or
blindly repeat the operation.** Preserve the session and original evidence.
`recover` is reserved for an interrupted transaction, after independent
review. It requires `recover-interrupted-a` or `recover-interrupted-b`
and both original payloads. It accepts only known intermediate states and
contiguous partial sectors of this exact operation, including interrupted
reversal. It reverses the verified steps, then checks the original metadata.
It never unmarks a complete success or attempts arbitrary disk repair.
Any saved readback closes that transaction. A further attempt requires new
evidence and backups. An unrecoverable controller failure, different payload
or unrelated damaged sector needs independent recovery.

## Separate emergency case after both slots are exhausted

The Linux success marker deliberately refuses an exhausted or unbootable
slot. The [same-model report](https://github.com/UniXNU/UniXNU-sheng/issues/379)
also describes a later failure with both counters at zero and both slots
flagged unbootable. The standard [bootloader set-active operation](https://source.android.com/docs/core/architecture/bootloader/updating)
can restore attempts. It clears the unbootable and success flags. It cannot
confirm that a system has booted successfully or that the installed
payload is healthy.

The separate [rearm tool](rearm.py) defaults to an offline plan. It is for
a tablet already in bootloader fastboot. It requires a full current
snapshot and a prior independent record of the **same** confirmed fixed
installation. Both slots must report zero attempts, unbootable yes and
successful no. Any usable alternative, missing field, different selected
slot or different identity stops the plan. Use a known trusted original
archive or a verified standard schema 2 package. Do not make a new fixed
boot assertion from the failed bootloader session.

```sh
python3 -B tools/sheng-slots/rearm.py --snapshot "$PRIVATE/exhausted.txt" \
  --desktop "$PRIVATE/desktop.sheng-slot.json" --expected-commit "$COMMIT" \
  --expected-sha256 "$BOOT_SHA" --manifest "$PRIVATE/boot-8gb.json"
```

For the matching original, use the pinned `--original-archive` input in
place of the manifest. Source-package verification needs the maintenance
reader dependencies. A plan never runs fastboot. Fastboot getvar cannot
verify that bytes on the tablet are unchanged. If the installed image,
boot chain or layout has changed, do not proceed.

The optional physical action requires a separate authorization. It needs
`--apply`, an explicit `--serial`, an unused private `--attempt` receipt,
an explicit `--unchanged` statement and the matching confirmation from
`--help`. The trusted workstation must have Android platform-tools on PATH.
The tool repeats all named observations, persists an attempt receipt and
a fixed marker beside the snapshot, checks
once more and sends at most one `set_active` for the already selected slot.
It does not request a flash, erase, reboot or switch to the other slot.
The bootloader owns side effects on other firmware metadata. The tool checks
all reported fields again and rejects any unexpected change. The readback
file contains a private serial number. A changed receipt filename cannot
reuse a marked snapshot in the same directory. This is local bookkeeping,
not a cross-machine lock. Exit 3 means the outcome is uncertain.
Do not retry a timed-out command blindly. A restored retry budget still
needs a successful fixed-boot validation and a later success acknowledgement.

No physical command has been issued during development. The synthetic
tests intercept every transport call, including negative and timeout cases.

## Physical validation still required

Confirm that this device's ABL accepts this flag without any changes on
other LUNs. Direct I/O, actual power-loss behavior, the recovery environment
and cold boots remain unverified. No count reset is part of acceptance.

For independently obtained post-change evidence, compare an actual fresh
Linux capture and fastboot snapshot against the original. This checks the
exact predicted delta. The command rejects model files. Trusted provenance
and subsequent cold-boot observations still require separate verification.

```sh
python3 tools/sheng-slots/slots.py verify --backup "$PRIVATE/before.sgpt" \
  --backup-sha256 "$BEFORE_SHA" --observed "$PRIVATE/after.sgpt" --snapshot "$PRIVATE/after.txt"
```

Run the synthetic checks without any device or platform tools.

```sh
python3 -B scripts/check-maintenance-slots.py
python3 -B scripts/check-sheng-slots.py
python3 -B scripts/check-sheng-slot-repair.py
python3 -B scripts/check-sheng-slot-observer-host.py
```
