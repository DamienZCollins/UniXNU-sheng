#!/bin/bash -p
# SPDX-License-Identifier: BSD-2-Clause-Patent
# An operator builds only the standalone user-space helper. There is no
# install step, privileged execution, network access or device interaction.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C
unset CDPATH

refuse_helper_build() {
    printf '%s\n' "$1" >&2
    exit 2
}

[[ $# == 2 && $1 == --build && $2 == /* ]] ||
    refuse_helper_build 'Usage: /bin/bash -p build-helper.sh --build /absolute/new-folder'
[[ -t 0 && -t 1 && -t 2 && $UID != 0 && $UID == "$EUID" ]] ||
    refuse_helper_build 'Run manually in a normal user terminal.'
[[ $(/usr/bin/uname -s) == Darwin && $(/usr/bin/uname -m) == arm64 &&
   $(/usr/sbin/sysctl -n sysctl.proc_translated) == 0 ]] ||
    refuse_helper_build 'Use a native Apple silicon macOS terminal.'

readonly identifier=org.unixnu.sheng-ota
readonly xcode=/Applications/Xcode.app
readonly developer="$xcode/Contents/Developer"
readonly toolchain="$developer/Toolchains/XcodeDefault.xctoolchain/usr/bin"
source_dir=$(cd -P "$(/usr/bin/dirname "$0")" && pwd -P)
repository=$(cd -P "$source_dir/../.." && pwd -P)
readonly source_dir repository
readonly source_file="$source_dir/control.c"
[[ -n "$repository" && "$source_dir" == "$repository/tools/sheng-ota" &&
   -f "$source_file" && ! -L "$source_file" && ! -L "$0" ]] ||
    refuse_helper_build 'Use the reviewed helper source in the checkout.'

# Check the physical parent and all ancestors, including case-insensitive
# aliases and worktrees whose .git marker is a file.
readonly destination="$2"
parent=$(cd -P "$(/usr/bin/dirname "$destination")" && pwd -P)
name=$(/usr/bin/basename "$destination")
[[ -n "$name" && "$name" != . && "$name" != .. && "$destination" == "$parent/$name" &&
   "$destination" != *[[:cntrl:]]* && -O "$parent" && ! -e "$destination" && ! -L "$destination" ]] ||
    refuse_helper_build 'Choose a new absolute directory under a physical parent you own.'
mode=$(/usr/bin/stat -f '%Lp' "$parent")
[[ "$mode" =~ ^[0-7]{3,4}$ ]] && (( (8#$mode & 0022) == 0 )) ||
    refuse_helper_build 'The output parent must reject group and public writes.'
ancestor="$parent"
while [[ -n "$ancestor" && "$ancestor" != / ]]; do
    [[ ! "$ancestor" -ef "$repository" && ! -e "$ancestor/.git" && ! -L "$ancestor/.git" ]] ||
        refuse_helper_build 'Keep build output outside every checkout.'
    ancestor=$(/usr/bin/dirname "$ancestor")
done

apple_tool() {
    /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=C DEVELOPER_DIR="$developer" "$@"
}
[[ ! -L "$xcode" && -d "$developer" && "$(cd -P "$developer" && pwd -P)" == "$developer" ]] ||
    refuse_helper_build 'Install the trusted Xcode application at /Applications/Xcode.app.'
apple_tool /usr/bin/codesign --verify --strict -R='anchor apple and identifier "com.apple.dt.Xcode"' "$xcode"
compiler=$(apple_tool /usr/bin/xcrun --sdk macosx --find clang)
lipo=$(apple_tool /usr/bin/xcrun --sdk macosx --find lipo)
sdk=$(apple_tool /usr/bin/xcrun --sdk macosx --show-sdk-path)
[[ "$compiler" == "$toolchain/clang" && "$lipo" == "$toolchain/lipo" &&
   "$(cd -P "$toolchain" && pwd -P)" == "$toolchain" && -x "$compiler" && -x "$lipo" && -d "$sdk" &&
   "$(cd -P "$sdk" && pwd -P)" == "$developer/Platforms/MacOSX.platform/Developer/SDKs/"MacOSX*.sdk ]] ||
    refuse_helper_build 'Unexpected compiler, architecture tool or macOS SDK.'

/bin/mkdir -m 0700 "$destination"
cd -P "$destination"
[[ "$PWD" -ef "$destination" && -O . && ! -L "$destination" ]] ||
    refuse_helper_build 'Output directory changed.'
readonly partial=.helper-incomplete
trap '/bin/rm -f .helper-incomplete' EXIT
apple_tool "$compiler" -isysroot "$sdk" -arch arm64 -std=c11 -D_DARWIN_C_SOURCE \
    -D__STDC_WANT_LIB_EXT1__=1 -mmacosx-version-min=13.0 -O2 -Wall -Wextra -Werror \
    -Wformat=2 -fstack-protector-strong "$source_file" -o "$partial"
[[ -f "$partial" && ! -L "$partial" && "$(apple_tool "$lipo" -archs "$partial")" == arm64 ]] ||
    refuse_helper_build 'Unexpected helper architecture.'
/bin/chmod 0755 "$partial"
apple_tool /usr/bin/codesign --force --sign - --timestamp=none --identifier "$identifier" "$partial"
apple_tool /usr/bin/codesign --verify --strict --all-architectures -R="identifier \"$identifier\"" "$partial"
[[ $(/usr/bin/stat -f '%Lp:%l' "$partial") == 755:1 && ! -e "$identifier" && ! -L "$identifier" ]] ||
    refuse_helper_build 'Unexpected output file.'
/bin/ln "$partial" "$identifier"
/bin/rm "$partial"
trap - EXIT
apple_tool /usr/bin/shasum -a 256 "$identifier"
