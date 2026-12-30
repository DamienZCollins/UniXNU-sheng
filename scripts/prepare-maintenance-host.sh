#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Tool selection for a disposable GitHub-hosted macOS job. Run from the workspace root.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_OS:-}" == macOS && -n "${RUNNER_TEMP:-}" ]] ||
  { echo 'Only run on a macOS Actions host' >&2; exit 1; }
[[ "$PWD" == "$GITHUB_WORKSPACE" && -f device/board.toml && -d NativeMetal ]]
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_UPGRADE=1 HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1
root="$(mktemp -d "$RUNNER_TEMP/sheng-build.XXXXXX")"
bin="$root/host/bin"
mkdir -p "$bin" "$root/efi"
export PATH="$bin:$HOME/.cargo/bin:$PATH"
fetch() {
  local src="$1" digest="$2" dest="$3"
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --retry 3 --connect-timeout 25 --max-time 240 "$src" -o "$dest"
  echo "$digest  $dest" | shasum -a 256 -c -
}
if [[ "$(uname -m)" == x86_64 ]]; then
  # Intel runners ship LLVM 20, Rust, cmake, pkgconf, ninja, OpenSSL and zstd.
  # Installing current unversioned LLVM would rebuild the host toolchain.
  brew install --force-bottle dtc bison unifdef
  llvm="$(brew --prefix llvm@20)"
  # Installing Homebrew lld@20 on Intel tries to rebuild CMake from source.
  # The standalone Rust 1.90 distribution includes the matching LLD 20.1.8.
  # Only use its linker. NativeMetal still selects its own rustc channel.
  fetch https://static.rust-lang.org/dist/2025-09-18/rustc-1.90.0-x86_64-apple-darwin.tar.xz \
    594687a61b671445ea9fff0e6b6c6eef81cba30b005d22710217b4da8d2d2ecc "$root/rustc.tar.xz"
  lld="$root/lld20"
  mkdir -p "$lld/bin"
  tar -xOf "$root/rustc.tar.xz" \
    rustc-1.90.0-x86_64-apple-darwin/rustc/lib/rustlib/x86_64-apple-darwin/bin/rust-lld > "$lld/rust-lld"
  chmod +x "$lld/rust-lld"
  for name in lld-link ld.lld ld64.lld; do
    case "$name" in
      lld-link) flavor=link ;;
      ld.lld) flavor=gnu ;;
      ld64.lld) flavor=darwin ;;
    esac
    printf '#!/bin/sh\nexec "%s" -flavor %s "$@"\n' "$lld/rust-lld" "$flavor" > "$lld/bin/$name"
    chmod +x "$lld/bin/$name"
  done
  [[ -x "$llvm/bin/clang" && -x "$llvm/bin/llvm-objcopy" ]]
  # Pinned core GPU and board Wi-Fi recipes query this unversioned path.
  default_llvm="$(brew --prefix llvm)"
  if [[ ! -e "$default_llvm" && ! -L "$default_llvm" ]]; then
    ln -s "$llvm" "$default_llvm"
  fi
  [[ -x "$default_llvm/bin/llvm-nm" && -x "$default_llvm/bin/llvm-objcopy" ]]
  fetch https://ftp.gnu.org/gnu/mtools/mtools-4.0.51.tar.gz \
    368d0b601724513f14feed232c4deba0cf24167fdab58dd5eb3f5938e42fb817 "$root/mtools.tgz"
  tar -xzf "$root/mtools.tgz" -C "$root"
  (cd "$root/mtools-4.0.51" && ./configure --prefix="$root/host" --disable-floppyd \
    && make -j4 && make install) >"$root/mtools.log" 2>&1 || { tail -40 "$root/mtools.log"; exit 1; }
  fetch https://github.com/blacktop/ipsw/releases/download/v3.1.764/ipsw_3.1.764_macOS_universal.tar.gz \
    db5d91076ad225b86937f20c4a8b3456080c6229757879d307a3a13a12e0fd49 "$root/ipsw.tgz"
  tar -xzf "$root/ipsw.tgz" -C "$bin" ipsw
  fetch https://github.com/KhronosGroup/glslang/releases/download/16.7.0/glslang-16.7.0-macos-universal-release.tar.gz \
    acda3719606175cb4617ef6b510ddf5048d46b9106c7c4482c377b176cb43972 "$root/glslang.tgz"
  tar -xzf "$root/glslang.tgz" -C "$root/host" bin/glslang bin/glslangValidator
else
  brew install dtc llvm lld cmake mtools ninja bison pkgconf rustup blacktop/tap/ipsw unifdef zstd openssl@3 glslang
  llvm="$(brew --prefix llvm)"
  lld="$(brew --prefix lld)"
fi
export PATH="$(brew --prefix bison)/bin:$PATH"
channel=stable
if [[ -f NativeMetal/rust-toolchain.toml ]]; then
  channel="$(python3 -c 'import tomllib;print(tomllib.load(open("NativeMetal/rust-toolchain.toml","rb"))["toolchain"]["channel"])')"
fi
rustup toolchain install "$channel" --profile minimal --component rust-src
rustup default "$channel"
for name in clang llvm-lib llvm-rc llvm-nm llvm-objcopy; do
  test -x "$llvm/bin/$name" || { echo "LLVM missing $name"; exit 1; }
  ln -s "$llvm/bin/$name" "$root/efi/$name"
done
for name in llvm-nm llvm-objcopy llvm-as llvm-objdump; do
  ln -s "$llvm/bin/$name" "$bin/$name"
done
# Use the compiler's matching linkers for both COFF and ELF targets.
for name in lld-link ld.lld ld64.lld; do
  [[ -x "$lld/bin/$name" ]] || { echo "LLD missing $name"; exit 1; }
  ln -s "$lld/bin/$name" "$bin/$name"
done
ln -s "$lld/bin/lld-link" "$root/efi/lld-link"
# Run the companion's real tool version check before fetching kernel sources.
python3 - "$root/efi" <<'PY'
import runpy, sys
tools = runpy.run_path('UniXNU/scripts/unixnu/util.py')
tools['validate_clang_bin'](sys.argv[1])
PY
"$root/efi/clang" --version | sed -n '1p'
"$root/efi/lld-link" --version
printf '%s\n' 'int efi_main(void) { return 0; }' |
  "$root/efi/clang" --target=aarch64-pc-windows-msvc -ffreestanding -x c -c -o "$root/test.obj" -
"$root/efi/lld-link" /machine:arm64 /subsystem:efi_application /nodefaultlib /entry:efi_main \
  "/out:$root/test.efi" "$root/test.obj"
"$llvm/bin/llvm-objdump" --file-headers "$root/test.efi" | tee "$root/efi-id"
grep -Eiq 'aarch64|arm64' "$root/efi-id"
for tool in clang xcodebuild make git ninja cmake dtc fdtget fdtput aea compression_tool \
            mformat mcopy ipsw unifdef zstd glslangValidator llvm-nm llvm-objcopy; do
  command -v "$tool" >/dev/null || { echo "Missing $tool"; exit 1; }
done
glslangValidator --version | sed -n '1,2p'
ipsw version
df -h .
{
  echo "$HOME/.cargo/bin"
  echo "$(brew --prefix bison)/bin"
  echo "$bin"
} >> "$GITHUB_PATH"
{
  echo "CLANG_BIN=$root/efi/"
  echo "NATIVE_METAL_DIR=$PWD/NativeMetal"
  echo "UNIXNU_NATIVEMETAL_DIR=$PWD/NativeMetal"
} >> "$GITHUB_ENV"
