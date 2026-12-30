#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
set -euo pipefail
cd "$(dirname "$0")"
out="$(mktemp -d "${TMPDIR:-/tmp}/sheng-desk.XXXXXX")"
dest="${1:?Specify an absolute output folder}"
[[ "$dest" = /* ]]
mkdir -p "$dest"
app="$out/Sheng Desk.app"
mkdir -p "$app/Contents/MacOS"
cp Info.plist "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"
exe="$app/Contents/MacOS/ShengDesk"
# Universal so the exact signed app can run its parser test on an Intel or Apple Silicon host.
xcrun --sdk macosx clang -arch x86_64 -arch arm64 -mmacosx-version-min=13.0 -fobjc-arc \
    -O2 -Wall -Wextra -Wno-unused-parameter -Wno-deprecated-declarations \
    -framework AppKit -framework Foundation -framework IOKit -framework Carbon main.m -o "$exe"
xcrun lipo "$exe" -verify_arch arm64 x86_64
codesign --force --sign - --timestamp=none "$app"
codesign --verify --strict "$app"
"$exe" --self-test
ditto -c -k --keepParent "$app" "$dest/Sheng-Desk.zip"
shasum -a 256 "$dest/Sheng-Desk.zip"
