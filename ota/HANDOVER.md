# Check a first sheng OTA installation offline

Use [bootstrap_plan.py](../tools/sheng-ota/bootstrap_plan.py) on a trusted host
with previously saved files. It checks an existing sheng 8 GB / 256 GB
single-system installation of macOS 27.3 (26C5035r, 16 KiB pages). It never
collects evidence, opens a device, starts an installer, requests privileges
or saves an image. It cannot authorize a write or establish that hardware
boots. Installation and recovery still need independent validation.

Use the complete reviewed source checkout, Python 3.12 and the local
[verification dependencies](../tools/sheng-ota/requirements-kernel.txt).
Keep all evidence on private local storage outside the checkout. Supply
absolute paths without links. Use the original public key and Data seed.
No signing or decryption key is needed. Never publish the files.

## Before installation

Use the variables and evidence from [first deployment](BOOTSTRAP.md).
The backup folder must contain `current.sgpt`, `current.sgpt.sha256`,
`boot_a.full` and `boot_b.full`. Each full backup is exactly 192 MiB.
Retain the trusted SHA-256 of `current.sgpt` independently as `BACKUP_SHA`.
Keep a separate backup of personal Data.

```bash
handover=(python3.12 -I -B tools/sheng-ota/bootstrap_plan.py
  --folder "$BACKUP" --backup-sha256 "$BACKUP_SHA"
  --snapshot "$P/before.txt" --desktop "$P/before.json"
  --manifest "$CURRENT/boot-8gb.json" --expected-commit "$OLD_REV" --expected-sha256 "$OLD_SHA"
  --seed "$P/data.dbr" --public-key "$P/owner.pub" --fingerprint "$PIN" --floor "$FLOOR"
  --bootstrap "$BASE" --bootstrap-commit "$BASE_REV" --bootstrap-sha256 "$BASE_SHA")
"${handover[@]}" plan
```

For the exact original `2a3fb9c` only, replace the two arguments
`--manifest "$CURRENT/boot-8gb.json"` with `--original-2a3fb9c` and use
the original fixed-boot observation described in the
[slot guide](../tools/sheng-slots/README.md). RC1 and encoder experiments
are outside this procedure.

The plan checks the original fixed desktop and persistence statement,
all 15 bootloader fields, a successful active slot, both boot GPT copies,
the original image prefix and both complete backup hashes. It checks the
target package, menu, kernel, owner, floor, seed, runtime files and fixed
transport digest. The transport covers the shim, firmware and DTB with
only the arm64 ImageSize normalized. Use an independently verified target
commit and image digest. The tool cannot inspect a live firmware handoff.

The comparison models replacement of the prefix on the **same physical
slot**, retaining every original byte past the target length. It predicts
the complete resulting hash in memory. The other slot, GPT and Data must
remain unchanged. A method that clears or rewrites the tail needs separate
review. The plan reports byte counts and the slot without exposing private
identifiers. A successful plan alone makes no statement about initialization.

## Check initialization evidence

After the separately authorized provisioning process, retain the 64 lower-case
hex digits **inside** `ota-initialized.sha256` independently as `INIT_SHA`.
Both `ota-initializing.sha256` and `ota-initialized.sha256` must agree.
A lone receipt or disagreement stops the check. Preserve the recovery session.

| Reported initialization | Evidence checked |
| --- | --- |
| `not-recorded` | Neither receipt was supplied. Plan only. |
| `matching-receipts-only` | Both files match. No independent digest. Plan only. |
| `pinned-receipts-only` | Both files match the retained digest. Their binding to LUN 0 has not been recomputed. |
| `recomputed-with-genesis` | The independent metadata snapshot also reproduces both initial records and the exact provisioning receipt. |

For the strongest check, add `--metadata "$P/lun0.meta" --metadata-sha256 "$META_SHA"`
alongside `--init-sha256 "$INIT_SHA"`. Supply a separately trusted SHA-256 and
an existing private 61,440-byte snapshot from the same initialization. The
snapshot concatenates the first six and last five blocks of LUN 0, the
SHNGROOT and SHNGDATA headers and both journal records in that order.
Each block is 4096 bytes. See [geometry](common/geometry.md). The provisioner
does not export this snapshot. The boot-LUN backup cannot reconstruct it.
If unavailable, leave both metadata options out and retain the lower evidence
level. Never infer live storage state from the receipts alone.

## Compare a completed installation

Only after the independently validated installation and fixed cold boot,
use a new target-bound `SHNGGPT1` capture from the existing
[slot reader](../tools/sheng-slots/slots.py) and its independently retained
SHA-256. The capture must describe the target manifest's prefix length.
Use fresh bootloader and desktop records for that same device and slot.

```bash
"${handover[@]}" verify --init-sha256 "$INIT_SHA" \
  --readback "$P/after.sgpt" --readback-sha256 "$AFTER_SHA" \
  --after-snapshot "$P/after.txt" --after-desktop "$P/after.json"
```

`verify` requires the complete predicted active hash, the target prefix hash,
unchanged peer hash, identical GPT windows and matching device, LUN and
capacity. It rechecks the success flag, fixed desktop observation, running
revision statement and Data persistence statement. File provenance and
freshness remain the operator's responsibility. A matching report still
requires the separate [macOS activation checks](BOOTSTRAP.md#5-activate-in-the-owners-macos-desktop).

## Assess an interrupted installation

Preserve the current session and both backups. Do not restart or retry.
Use an existing independent full-length `SHNGGPT1` capture collected without
a target manifest. If an independently saved 192 MiB active partition copy
is available, include it to distinguish a possible forward interruption.

```bash
"${handover[@]}" assess --init-sha256 "$INIT_SHA" \
  --readback "$P/interrupted.sgpt" --readback-sha256 "$INTERRUPTED_SHA" \
  --active-copy "$P/observed.full"
```

| Result | Meaning |
| --- | --- |
| `original` | The full active hash matches the original backup. |
| `target` | The full active hash matches the predicted replacement. Assessment does not confirm a fixed boot. |
| `possible-prefix` | The authenticated copy is consistent with a single target prefix followed by the original suffix. This cannot establish the cause or a safe resume offset. |
| `unknown` | No recognized exact state. Without the full copy, hashes alone cannot locate an interruption. |

Exit 0 means only that the named check passed. Exit 2 covers invalid,
incomplete or conflicting evidence. Exit 3 flags a possible interruption
or unknown state. Seek independent recovery review for any uncertain outcome.
No mode repairs a partition, switches slots or decrements a retry counter.

Run `python3.12 -I -B -W error scripts/check-sheng-ota-bootstrap.py` for
synthetic tests. These exercise both slots, backup corruption, mismatched
receipts, interrupted prefixes and a sparse 192 MiB stream. The tests
substitute the EFI and FAT readers. They never inspect a real installation.
