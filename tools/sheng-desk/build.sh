#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
set -euo pipefail
cd "$(dirname "$0")"
dest="${1:?Specify an absolute output folder}"
[[ "$dest" = /* ]]
mkdir -p "$dest"
out="$(mktemp -d "$dest/.desk.XXXXXX")"
trap 'rm -rf "$out"' EXIT
app="$out/Sheng Desk.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Helpers"
bash ../sheng-power/build.sh "$app/Contents/Helpers" --embed
display="$app/Contents/Helpers/sheng-rotated"
xcrun --sdk macosx clang -std=c11 -arch arm64 -arch x86_64 -O2 -Wall -Wextra -Werror \
    -mmacosx-version-min=13.0 -D_DARWIN_C_SOURCE -DSHENG_DESK_CHILD=1 -I../../package \
    ../sheng-rotation/sheng-rotated.c -framework CoreGraphics -framework CoreFoundation \
    -framework IOKit -o "$display"
xcrun lipo "$display" -verify_arch arm64 x86_64
codesign --force --sign - --identifier io.github.DamienZCollins.ShengDesk.display --timestamp=none "$display"
codesign --verify --strict "$display"
cp Info.plist "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"
exe="$app/Contents/MacOS/ShengDesk"
# Universal so the exact signed app can run its parser test on an Intel or Apple Silicon host.
xcrun --sdk macosx clang -arch x86_64 -arch arm64 -mmacosx-version-min=13.0 -fobjc-arc \
    -O2 -Wall -Wextra -Wno-unused-parameter -Wno-deprecated-declarations \
    -framework AppKit -framework Foundation -framework IOKit -framework Carbon \
    -framework ApplicationServices -framework CoreGraphics main.m ShengDisplay.m ../sheng-osk/ShengKeyboard.m -o "$exe"
xcrun lipo "$exe" -verify_arch arm64 x86_64
codesign --force --sign - --timestamp=none "$app"
codesign --verify --deep --strict "$app"
"$exe" --self-test
ditto -c -k --keepParent "$app" "$out/Sheng-Desk.zip"
mv "$out/Sheng-Desk.zip" "$dest/Sheng-Desk.zip"
shasum -a 256 "$dest/Sheng-Desk.zip"
