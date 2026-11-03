#!/usr/bin/env bash
# Builds simplify.exe, which cod2minify uses to simplify models, with a MinGW-w64 toolchain.
# Downloads meshoptimizer (MIT) at a pinned release on first run.
set -euo pipefail
cd "$(dirname "$0")"

MESHOPT_VERSION=1.3
CXX=${CXX:-i686-w64-mingw32-g++}
MESHOPT=third_party/meshoptimizer-$MESHOPT_VERSION

if [ ! -d "$MESHOPT" ]; then
  mkdir -p "$MESHOPT.tmp"
  for f in meshoptimizer.h simplifier.cpp allocator.cpp; do
    curl -sSfL -o "$MESHOPT.tmp/$f" "https://raw.githubusercontent.com/zeux/meshoptimizer/v$MESHOPT_VERSION/src/$f"
  done
  curl -sSfL -o "$MESHOPT.tmp/LICENSE.md" "https://raw.githubusercontent.com/zeux/meshoptimizer/v$MESHOPT_VERSION/LICENSE.md"
  mv "$MESHOPT.tmp" "$MESHOPT"
fi

mkdir -p build
"$CXX" -O2 -static -s -I"$MESHOPT" -o build/simplify.exe src/simplify.cpp "$MESHOPT"/simplifier.cpp "$MESHOPT"/allocator.cpp
echo "built build/simplify.exe"
