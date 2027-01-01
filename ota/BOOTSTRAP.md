# Set up kernel updates on sheng

**Experimental. No device validation yet.** This guide covers an existing
single-system Xiaomi Pad 6S Pro with 8 GiB RAM, 256 GB storage,
16 KiB CPU pages and macOS 27.3 build 26C5035r. Desktop updates can use the
[desktop updater](../tools/sheng-ota/desktop.zh-CN.md) without this setup.

The [Linux provisioner](../tools/sheng-ota/provision.py) initializes two
records. The [macOS activator](../tools/sheng-ota/activate.py) records a
verified fixed boot. **Neither installs the bootstrap image.** Stop before
writing if you lack an independently validated way to install and recover
that image on this specific tablet. Each live device step requires separate
owner authorization. These examples grant none.

## 1. Prepare trusted inputs offline

Run Bash from the root of a trusted, complete board checkout.
Use Python 3.12 with [the verification dependencies](../scripts/maintenance-requirements.txt)
and Ed25519 support in `cryptography`. Use private absolute paths outside the
checkout, without symlinks. Keep the files local. Adjust the paths on each
machine and rebuild the Bash arrays there.

| Variable | Required input |
| --- | --- |
| `P` | Private evidence directory containing the original `data.dbr` and raw 32-byte Ed25519 public key `owner.pub`. Keep a separate verified backup of personal Data. |
| `CURRENT`, `OLD_REV`, `OLD_SHA` | Installed schema-2 maintenance package directory, trusted 40-hex commit and 64-hex image SHA-256. Exclude encoder experiments and RC1. |
| `BASE`, `BASE_REV`, `BASE_SHA` | OTA bootstrap directory, independently verified commit and image SHA-256. Only `boot-8gb.img`, `boot-8gb.img.sha256` and `boot-8gb.json` belong here. |
| `PIN`, `FLOOR` | Independently verified lowercase SHA-256 of `owner.pub` and the bootstrap's release floor (`0` through `2^53 − 2`). Future tickets must match both and carry a higher sequence. |
| `BACKUP` | Empty root-owned directory (mode `0700`) on separate, writable physical storage with hard links. Allow space for two 192 MiB partitions, verification copies and temporary FAT data. |

Check the bootstrap locally. Use the [package recovery guide](../tools/sheng-recovery/README.md)
to back up the current package and independently retain its receipt digest.
Package recovery produces local files only.

```bash
python3.12 -I -B tools/sheng-recovery/recovery.py check "$BASE" \
  --expected-commit "$BASE_REV" --expected-sha256 "$BASE_SHA"
```

## 2. Collect evidence and inspect without writing UFS

Use an existing matching 15-field snapshot or collect it in bootloader
Fastboot for the verified `SERIAL`. Proceed only on exit 0 with a successful,
bootable `OLD_SLOT` (`a` or `b`). Run `observe` offline after a fixed desktop
boot and persistence check across restarts. Use the actual `OLD_TAG` from
`kern.unixnu_sheng_build` (`sheng/26C5035r/8gb/16k/<commit>`).

```bash
python3.12 -B tools/sheng-slots/slots.py snapshot --serial "$SERIAL" --out "$P/before.txt"
python3.12 -B tools/sheng-slots/slots.py observe --snapshot "$P/before.txt" \
  --fixed-slot "$OLD_SLOT" --confirmed-desktop-and-data --observed-build "$OLD_TAG" \
  --manifest "$CURRENT/boot-8gb.json" --expected-sha256 "$OLD_SHA" --out "$P/before.json"
```

For the exact original `2a3fb9c` only, follow the
[legacy observation instructions](../tools/sheng-slots/README.md). Replace
the two `observe` options `--manifest` and `--observed-build` with
`--original-archive "$P/images-macos-16k-8gb.zip"`. In the array below use
`--original-2a3fb9c` instead of `--manifest "$CURRENT/boot-8gb.json"`.
Keep the trusted original full commit and image digest.

Use trusted, isolated arm64 sheng Linux recovery as root with external power,
verified device identity, udev partition labels and root-owned
`/usr/bin/qbootctl`. Stop for automatic slot marking, mounted or claimed
partitions on either UFS unit, or competing raw readers. The USB log reader
lacks this environment.

```bash
setup=(python3.12 -I -B tools/sheng-ota/provision.py
  --folder "$BACKUP" --snapshot "$P/before.txt" --desktop "$P/before.json"
  --manifest "$CURRENT/boot-8gb.json" --expected-commit "$OLD_REV" --expected-sha256 "$OLD_SHA"
  --seed "$P/data.dbr" --public-key "$P/owner.pub" --fingerprint "$PIN" --floor "$FLOOR"
  --bootstrap "$BASE" --bootstrap-commit "$BASE_REV" --bootstrap-sha256 "$BASE_SHA")
"${setup[@]}" --prepare
```

`--prepare` writes only external backups. Keep `boot_a.full`, `boot_b.full`,
`current.sgpt` and `current.sgpt.sha256` together. Retain the independently
checked SHA-256 of `current.sgpt` separately as `BACKUP_SHA`. With those
backups available, the first invocation below checks files offline.
The second repeats the live inspection in Linux.

```bash
checked=("${setup[@]}" --backup-sha256 "$BACKUP_SHA")
"${checked[@]}"
"${checked[@]}" --inspect
```

Stop on any mismatch or unexplained nonzero byte in the
[reserved pool](common/geometry.md). Never clear the pool to pass inspection.
Do not guess a disk, change a GPT, switch slots or reset retry counts.

## 3. Separately authorized Linux writes

Only after a clean inspection, a verified Data backup and explicit approval
for this device, initialize the two 4 KiB journal records. Only those two
blocks are writable. Require successful readback of both.

```bash
"${checked[@]}" --apply --isolated-recovery --data-backed-up \
  --confirm "initialize-sheng-ota-$OLD_SLOT"
```

On error or exit 3, preserve power, session, backups and all receipts.
Stop before any restart or retry. Review `--inspect` with the same inputs.
Two matching records need no further write. Only a recognized incomplete
initialization with its matching `ota-initializing.sha256` receipt is eligible
for the following **separately approved recovery**. Unknown damage, missing
evidence or a changed slot requires independent review.

```bash
"${checked[@]}" --recover --isolated-recovery --data-backed-up \
  --confirm "recover-sheng-ota-$OLD_SLOT"
```

## 4. Manual installation and new evidence

Use the [offline handover check](HANDOVER.md) for saved backup, setup and
readback evidence. Keep the verified bootstrap's `features.ota_transport_sha256`
for later publication. Do not substitute a candidate's own digest.

Have the authorized installer use the separately validated installation and
recovery procedure. A temporary boot cannot prove a fixed installation.
Verify cold boot, persistent Data and slot success again. Repeat `snapshot`
and `observe` with fresh `after.txt`, `after.json`, `NEW_SLOT`, `NEW_TAG`,
`BASE/boot-8gb.json` and `BASE_SHA`. Always use the schema-2 observation.
If success is absent, stop and consult the
[slot evidence guide](../tools/sheng-slots/README.md) before another boot.

## 5. Activate in the owner's macOS desktop

Use the signed-in Finder session, with the trusted executable from the
[helper deployment guide](../tools/sheng-ota/helper.md) already installed by an authorized
administrator at `/Library/PrivilegedHelperTools/org.unixnu.sheng-ota`.
Require root ownership and no group or other writes on the helper and its
parent directories. Authorize the helper's `sudo -n` status request in the
same Terminal. Run Python as the signed-in user.

If already enrolled, keep that enrollment. Otherwise the first command
enrolls for offline releases using the trusted minimum release number
`MIN_SEQUENCE`. For HTTPS enrollment see the desktop guide.

```bash
python3.12 -I -B tools/sheng-ota/updater.py enroll \
  --public-key "$P/owner.pub" --fingerprint "$PIN" --min-sequence "$MIN_SEQUENCE"
python3.12 -I -B tools/sheng-ota/kernel_update.py inspect
```

Expect `mode=0`, `count=2`, `high=FLOOR`, `good=pending=previous=3`,
`attempts=0` and `matched=1`. Activation checks the running build, five
installed runtime files and writable persistent Data before saving the binding.

```bash
python3.12 -I -B tools/sheng-ota/activate.py \
  --snapshot "$P/after.txt" --desktop "$P/after.json" --manifest "$BASE/boot-8gb.json" \
  --expected-commit "$BASE_REV" --expected-sha256 "$BASE_SHA" \
  --confirm "fixed-cold-boot-$NEW_SLOT" --persistent-data-survived-reboot
```

Preserve `~/.sheng-ota`, including `bootstrap.json` and signed release
receipts. Activation accepts only the initial journal. If a later kernel
transaction is interrupted, use `kernel_update.py inspect` and review
`kernel_update.py reconcile` before another operation. Never reinitialize
the journal to clear an error.

## One-boot rescue

At the handoff to sheng EFI, hold **both volume keys** with power released.
The [early check](firmware/ShengOtaRescue.h) requires six consecutive samples
20 ms apart, spanning 100 ms. Release promptly to avoid menu input. A failed
read, timeout or different chord continues normal selection. The stock
bootloader may intercept the keys, and the timing is unverified.

A detected chord uses the embedded FAT for this boot, skips OTA storage
and omits the OTA handoff. It cannot change the next selection, repair
Data or activate the updater. Keep an independent recovery path available.
