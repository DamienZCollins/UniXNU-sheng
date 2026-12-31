#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: bash build.sh OUTPUT [GGML_PREFIX]" >&2
    exit 64
fi
src="$(cd "$(dirname "$0")" && pwd)"
args=(-arch arm64 -std=c++17 -mmacosx-version-min=13.0 -fobjc-arc -Wall -Wextra -O2
      -framework Foundation -framework IOKit -framework Metal -framework MetalPerformanceShaders
      -framework MetalPerformanceShadersGraph "$src/probe.mm")
if [[ $# == 2 ]]; then
    prefix="$(cd "$2" && pwd)"
    for file in include/ggml-metal.h lib/libggml-metal.dylib lib/libggml-base.dylib; do
        [[ -f "$prefix/$file" ]] || { echo "Missing $file in the ggml prefix" >&2; exit 1; }
    done
    args+=(-DSHENG_WITH_GGML=1 -I"$prefix/include" "$src/ggml.cpp"
           -L"$prefix/lib" -lggml-metal -lggml-base -Xlinker -rpath -Xlinker "$prefix/lib")
fi
xcrun --sdk macosx clang++ "${args[@]}" -o "$1"
