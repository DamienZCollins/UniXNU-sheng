# Distributing the sheng OTA client

The client is a source directory for the sheng 8 GB macOS 27.3 (26C5035r)
desktop. It has two manual entry points. `Sheng Update.command` manages
desktop tools and can download an encrypted candidate. `Sheng Kernel.command`
is for a separately provisioned installation with its approved system helper.
Neither launcher runs at login.

## Export a reviewed revision

Use Python 3.12 and Git in a clean checkout. Confirm the full 40-character
commit through a trusted channel first. Choose a new absolute directory whose
parent already exists outside any checkout. Use a filesystem that preserves
Unix executable permissions.

```sh
python3.12 -I -B scripts/export-sheng-ota.py export /absolute/path/ShengClient \
  --commit "$REVIEWED_COMMIT"
```

This explicit command checks HEAD, the index, the worktree and submodules.
Each selected file must be a regular UTF-8 text file matching the Git blob
at the reviewed commit. Links, binary inputs, recognized private key material
and tracked content changes stop the export. The exporter copies only its
fixed list. It does not run the client, build anything, sign a release,
create an archive or upload files.

The new directory contains 30 files and `sheng-ota-client.json`. The manifest
records the commit, target, relative paths, sizes, modes and SHA-256 digests.
Record the SHA-256 of the manifest printed after readback. If the command is
interrupted, keep the partial directory separate and use a new destination.

| Included source | Runtime use |
| --- | --- |
| `tools/sheng-ota/` | Two launchers, twelve client modules, two dependency lists and the Chinese desktop guide |
| `tools/sheng-recovery/recovery.py` | Inspect a candidate against the selected maintenance profile |
| `tools/sheng-slots/` | Parse first-activation evidence with `slots.py`, `sheng_gpt.py` and its required read-only import `linux_capture.py` |
| `scripts/` | Maintenance boot and slot readers, installed-file verifier and kernel parser requirements |
| `board.toml`, `package/WifiFirmware.h`, two public firmware manifests | Verify board geometry, expected firmware locations and digests |
| `LICENSE` | Repository license |

Keep the directory structure intact. The maintenance readers are shared
source files. Their standalone build, recovery and acquisition workflows
are outside the client entry points. The export excludes raw firmware,
user evidence, enrollment state, keys, the privileged helper, the publisher,
the provisioning tools and Linux slot writers.

## Verify the untouched delivery

Obtain the reviewed commit and the manifest SHA-256 independently of the
directory being checked. Use a trusted copy of `scripts/export-sheng-ota.py`
from the same revision. The verifier uses Python's standard library and
does not import or execute delivered code. It does not need Git.

```sh
python3.12 -I -B /trusted/scripts/export-sheng-ota.py verify /absolute/path/ShengClient \
  --commit "$REVIEWED_COMMIT" --manifest-sha256 "$TRUSTED_MANIFEST_SHA256"
```

Verify on the destination Mac **before** opening the directory in Finder,
creating `.venv`, installing packages or running a launcher. The verifier
rejects extra entries, including `.DS_Store`, virtual environments and
bytecode caches. A Windows check cannot establish Unix mode bits. Preserve
permissions during transfer and repeat verification on macOS. If verification
fails, obtain a clean copy and check the independent reference values.

The manifest detects changes relative to a trusted fingerprint. A fingerprint
received solely with the same untrusted files cannot establish who supplied
them. This check is independent of the Ed25519 public key used for subsequent
OTA releases.

## Prepare a working copy

Keep the verified delivery unchanged for future checks. Copy the entire
directory with permissions preserved into a new owner-controlled location.
Verify the copy before installing anything. From its `tools/sheng-ota`
directory, use native arm64 Python 3.12 and trusted dependency wheels.

```sh
python3.12 -m venv .venv
.venv/bin/python3 -I -B -m pip install --only-binary=:all: -r requirements.txt
```

For kernel operations use `-r requirements-kernel.txt` instead. It includes
the desktop dependencies and `../../scripts/maintenance-requirements.txt`.
If a compatible wheel is unavailable, obtain a reviewed wheel for this
platform before proceeding. The virtual environment belongs only in the
working copy. Recheck the untouched original for later distribution audits.

Follow [the desktop guide](desktop.zh-CN.md) for enrollment and rollback.
The desktop client requires no administrator privileges. Kernel activation
and control require a compatible fixed bootstrap, independent evidence and
the separately installed helper. Staging also requires a trusted local age
executable and an owner-protected recipient identity outside the client.
Never send those materials with the source directory.
