#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
set -euo pipefail
cd "$(dirname "$0")"
dest="${1:-$PWD/dist}"
[[ $# -le 2 && ( -z "${2:-}" || "${2:-}" == --embed ) ]]
mkdir -p "$dest"
dest="$(cd "$dest" && pwd)"
sandbox="$(mktemp -d "$dest/.assemble.XXXXXX")"
trap 'rm -rf "$sandbox"' EXIT
app="$sandbox/Sheng Power.app"
mkdir -p "$app/Contents/MacOS"
cp Info.plist "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"
exe="$app/Contents/MacOS/ShengPower"
xcrun --sdk macosx clang -arch x86_64 -arch arm64 -mmacosx-version-min=13.0 \
    -fobjc-arc -O2 -Wall -Wextra -Wno-deprecated-declarations \
    -framework AppKit -framework Foundation main.m -o "$exe"
xcrun lipo "$exe" -verify_arch arm64 x86_64
codesign --force --sign - --timestamp=none "$app"
codesign --verify --strict "$app"
"$exe" --self-test
if [[ "${2:-}" == --embed ]]; then
    [[ ! -e "$dest/Sheng Power.app" ]]
    mv "$app" "$dest/Sheng Power.app"
    exit 0
fi
ditto -c -k --keepParent "$app" "$sandbox/Sheng-Power.zip"
mv "$sandbox/Sheng-Power.zip" "$dest/Sheng-Power.zip"
shasum -a 256 "$dest/Sheng-Power.zip"
