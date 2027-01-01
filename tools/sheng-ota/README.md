# sheng OTA maintainer guide

Use the [overview](../../ota/README.md) to choose a desktop update or the experimental kernel path. The client has no default key, feed or enabled background agent. Neither a GitHub Actions artifact nor a Git commit alone authorizes an update. Do not distribute the old installation seed or a decrypted boot package.

## 1. Check the source and tools

Run from a clean, trusted board checkout with Python 3.12. Use an external virtual environment for the publisher and the clean release build. The client may use a local virtual environment after the [distribution check](distribution.md).

```sh
python3.12 -m venv "$PRIVATE/ota-venv"
PY="$PRIVATE/ota-venv/bin/python3"
"$PY" -I -B -m pip install --only-binary=:all: -r tools/sheng-ota/requirements-kernel.txt
```

Set `PRIVATE` to an existing owner-controlled directory outside all checkouts. Verify the Python distribution and wheel sources separately. Use a native Mac and trusted Xcode for a future firmware build and [helper](helper.md). Publishing apps also requires the system `codesign` tool. A desktop client alone needs only [requirements.txt](requirements.txt).

## 2. Establish the release owner offline

Use distinct identities for these tasks.

| Secret | Purpose | Location |
| --- | --- | --- |
| Offline Ed25519 signing key | Signs catalogues and kernel tickets | Encrypted PKCS8 file on the publisher's computer |
| age output identity | Decrypts the owner's existing maintenance archive | Private local file on the owner's computer or tablet |
| Temporary CI transfer identity | Receives only the encrypted installation input on the stable runner | Removed after the runner verifies the input |

The following are **manual** options. Use `create` only for a new publication identity. The local interactive prompt requires a long passphrase and confirmation. Store the signing key and passphrase separately with independent backups. The signing tool will not overwrite an existing directory or key. On Windows use a directory whose ACL is restricted to the owner.

```sh
OTA=tools/sheng-ota
"$PY" -I -B "$OTA/owner.py" create --new-directory "$PRIVATE/publisher"
PUB="$PRIVATE/publisher/owner.pub"
SIGNER="$PRIVATE/publisher/owner-signing.pem"
"$PY" -I -B "$OTA/owner.py" fingerprint --public-key "$PUB"
```

For an existing encrypted Ed25519 key, use `owner.py export-public --signing-key "$SIGNER" --out "$PUB"` to recover a **new** raw public file. No private key or passphrase is printed. Independently verify the 64-character SHA-256 as `PIN`. Distribute the raw 32-byte public key and verify its fingerprint through a separate trusted channel. Do not replace a lost or unexpected key by deleting the client's enrollment.

## 3. Select the correct artifacts

Desktop releases use exactly `Sheng-Desk.zip`, `Sheng-Power.zip` and `Sheng-Tools.zip` from one reviewed commit. Check their GitHub artifact digests. The packager validates the tool inventory and source stamp. The publisher and client both check code identities, the nested helper, embedded Power and the outer bundle on macOS. Existing ad hoc signatures do not identify the publisher or guarantee Gatekeeper approval.

A kernel candidate requires the **explicit OTA profile** on both the installed bootstrap and the candidate. The stable workflow does not select it. Choose one nonnegative `FLOOR` below 2^53 − 1 for the entire bootstrap generation. Use the same `PUB`, `PIN`, floor and original Data for both builds. A candidate must identify a new source revision. See [source cache preparation](../../ota/SOURCES.md) and the [board build prerequisites](../../FORK.md). Keep paths free of whitespace, commas, colons and braces.

The following command is for a **separately authorized future build** on a trusted Mac with the pinned sibling repositories and their submodules.

```sh
bash scripts/build-maintenance.sh "$ORIGINAL_DATA" "$NEW_OUTPUT" \
  --ota-owner "$PUB" "$PIN" "$FLOOR" "$SOURCES"
```

This path uses a new owner-only work directory, a private UEFI clone and source overlays. The shared board dependency caches and `unixnu.lock` still follow the ordinary package process. Preserve confidential work directories separately. Before use, verify the FD contains the expected driver and boot manager, check the kernel and helper, and complete [initial deployment](../../ota/BOOTSTRAP.md). A first bootstrap and a candidate have different roles. Boot selection consumes only the packed FAT from later packages, so an update cannot replace the embedded bootloader or its trust settings.

For a verified candidate, use the owner's **age public recipient** in `RECIPIENT`. Save only the ciphertext outside private storage. Record the independent SHA-256 of the original image as `IMAGE_SHA`. The example assumes the trusted age executable in `AGE` and an unused output path in `ENCRYPTED`.

```bash
set -euo pipefail
umask 077
COPYFILE_DISABLE=1 tar -C "$NEW_OUTPUT" -cf - boot-8gb.img boot-8gb.img.sha256 boot-8gb.json |
  "$AGE" -r "$RECIPIENT" -o "$ENCRYPTED"
```

## 4. Sign an immutable release

Set `REVISION` to the approved full 40-character lowercase commit. Allocate a fresh increasing `SEQUENCE` for **every** catalogue across the channel, including desktop-only releases. Keep a release log outside the checkout. Never reuse a sequence or publish different contents at the same number. Choose an unused absolute `OUT` outside the repository. The catalogue expires after 7 days by default, with a maximum of 31. Reissuing an expired catalogue requires a new sequence.

```bash
publish=("$PY" -I -B tools/sheng-ota/publisher.py
  --signing-key "$SIGNER" --fingerprint "$PIN"
  --revision "$REVISION" --sequence "$SEQUENCE" --days 7 --out "$OUT")
"${publish[@]}" --apps "$DESKTOP_ZIPS"
```

For a kernel-only release, use the following **instead** with the matching trusted image digest and an absolute path to the owner's native age identity. Read `TRANSPORT_SHA` from `features.ota_transport_sha256` in the independently verified **installed bootstrap** manifest. Add `--apps "$DESKTOP_ZIPS"` to the same command for a combined release with a single source commit. Keep more than 963 MiB free in the output parent for private verification, plus space for the finished release.

```bash
"${publish[@]}" --kernel "$ENCRYPTED" --image-sha256 "$IMAGE_SHA" \
  --transport-sha256 "$TRANSPORT_SHA" --age "$AGE" --identity "$AGE_IDENTITY"
```

The transport digest covers the fixed ARM64 shim, complete FD and DTB. Only the eight-byte ARM image size field varies with the embedded payload and is excluded. A compiler or build-path change may produce a different FD. Recheck the inputs and the actual firmware. If they differ, stop. Use an independently reviewed new bootstrap before publishing for a different fixed layer. A source build with the ordinary trial catalogue cannot be converted to an OTA bootstrap by repacking the menu.

The tool verifies the archive and writes a fresh directory. It does not upload anything. Distribute only the named ZIPs or age file and the signed `release.json`. For anonymous HTTPS, place them in one public directory on an approved host, make assets available first and publish the catalogue last. Use an atomic directory switch where available. Confirm all redirect hosts before enrollment. An interrupted publication or a mismatched asset fails verification. For offline delivery, preserve the names and bytes. Keep all licenses and notices with the distribution as described in [SOURCES.md](../../ota/SOURCES.md).

## 5. Operate the client

Follow the [desktop guide](desktop.zh-CN.md) for enrollment, checking, application switching, rollback and downloading. The kernel helper requires separate deployment and operator approval. Keep `~/.sheng-ota/`, the boot receipts and all original backups. Recovery checks do not need an unexpired catalogue for an existing trial. An expired catalogue cannot start a new installation.

| Command in the kernel menu | Effect |
| --- | --- |
| `inspect` | Read the boot mode, running revision, journal and match flag |
| `reconcile` | Recheck signed receipts after a client interruption or firmware fallback, without changing the journal |
| `stage` | Decrypt, verify and stage an eligible newer payload after the private fixed-boot binding |
| `confirm` | Accept the exact running trial after operator checks and installed-file verification |
| `rollback` | Cancel the specified trial or select the last verified fallback for a later start |

If a transaction is uncertain, preserve the session, power and private receipts. Inspect before any restart, retry or repair. A system already running a newly confirmed trial needs a normal subsequent boot to match the new journal generation before another installation. A missing binding or unrecognized journal requires independent recovery review. Never clear a journal or edit the records by hand.
