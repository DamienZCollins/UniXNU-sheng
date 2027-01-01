# Sheng OTA helper

The optional helper forwards a single request to `kern.unixnu_ota_control`.
It installs no service and takes no device path. Desktop updates and encrypted
downloads do not require it. Use it only with the reviewed OTA kernel and an
independent recovery plan. Native builds and device operation remain unverified.

## Build on a trusted Mac

After explicit approval, review [control.c](control.c) and
[build-helper.sh](build-helper.sh) in the trusted checkout. Use a regular
user's interactive, native arm64 macOS terminal with the full Apple-signed Xcode
at `/Applications/Xcode.app`. From the repository root, choose a new directory
outside every checkout under an owner-controlled parent.

```bash
/bin/bash -p tools/sheng-ota/build-helper.sh --build "$HOME/ShengHelperBuild"
```

The script builds only `org.unixnu.sheng-ota`, checks its arm64 architecture and
ad hoc signature, and prints its SHA-256. Retain that digest independently.
The local signature checks integrity and the identifier. Publisher trust
comes from the reviewed source and the separately verified digest.

## Deploy once after separate administrator approval

Transfer the verified file privately to the tablet. The following example
assumes the same path under the signed-in user's home, a trusted existing
`/Library/PrivilegedHelperTools` and no previous installation. Replace the
digest placeholder with the independently retained lowercase SHA-256. Run
in Bash only when authorized. Stop if a directory is missing, linked,
unexpectedly writable or not owned by root, or if either destination exists.
Keep existing files for separate review. The staging name lets the operator
verify the root-owned copy before publishing the path the client invokes.

```bash
(
  set -eu
  src="$HOME/ShengHelperBuild/org.unixnu.sheng-ota"
  readonly dst=/Library/PrivilegedHelperTools/org.unixnu.sheng-ota
  readonly pending=/Library/PrivilegedHelperTools/.org.unixnu.sheng-ota.pending
  expected='REPLACE_WITH_INDEPENDENT_SHA256'
  [[ "$expected" =~ ^[0-9a-f]{64}$ && -f "$src" && ! -L "$src" ]]
  for dir in /Library /Library/PrivilegedHelperTools; do
    [[ -d "$dir" && ! -L "$dir" && $(/usr/bin/stat -f '%u' "$dir") == 0 ]]
    mode=$(/usr/bin/stat -f '%Lp' "$dir")
    (( (8#$mode & 0022) == 0 ))
  done
  /usr/bin/codesign --verify --strict --all-architectures -R='identifier "org.unixnu.sheng-ota"' "$src"
  [[ $(/usr/bin/shasum -a 256 "$src") == "$expected  $src" ]]
  [[ ! -e "$dst" && ! -L "$dst" ]]
  [[ ! -e "$pending" && ! -L "$pending" ]]
  /usr/bin/sudo /usr/bin/install -o root -g wheel -m 0755 "$src" "$pending"
  verify_installed_helper() {
    [[ -f "$1" && ! -L "$1" && $(/usr/bin/stat -f '%Su:%Sg:%Lp:%l' "$1") == root:wheel:755:1 ]]
    [[ $(/usr/bin/shasum -a 256 "$1") == "$expected  $1" ]]
    /usr/bin/codesign --verify --strict --all-architectures -R='identifier "org.unixnu.sheng-ota"' "$1"
  }
  verify_installed_helper "$pending"
  /usr/bin/sudo /bin/ln "$pending" "$dst"
  [[ -f "$dst" && ! -L "$dst" && "$dst" -ef "$pending" ]]
  /usr/bin/sudo /bin/rm "$pending"
  verify_installed_helper "$dst"
)
```

If any check or macOS policy blocks deployment, stop. Leave Gatekeeper,
quarantine attributes and sudo policy intact. Never set a setuid bit.
The installed helper must be a single regular file owned by `root:wheel`
with mode `0755`. No build or update command installs it automatically.

## Operation

Use the kernel menu or the trusted client's `inspect` action. The menu requests
`sudo -v` in the terminal. For a manual client call, obtain that authorization
separately in the same terminal. The client uses `sudo -n` and sends only the
binary request through stdin. Never send a password or key through this pipe.

Status reads at most 192 bytes. Changes require a 320-byte header and EOF.
Only staging also carries a 4 KiB-aligned payload of at most 192 MiB.
The helper disables its core dumps and limits the full pipe read to 30 seconds.
The client waits up to 240 seconds per helper command. A timeout or missing
readback leaves the outcome uncertain. Preserve the session, inspect the
journal and reconcile before considering further action. Do not repeat the
write, reboot or interrupt power on an uncertain result.
