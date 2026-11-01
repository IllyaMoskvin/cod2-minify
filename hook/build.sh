#!/usr/bin/env bash
# Builds cod2minify.asi with a 32-bit MinGW-w64 toolchain.
# Downloads the zstd source on first run (BSD license; only its decoder is used).
set -euo pipefail
cd "$(dirname "$0")"

ZSTD_VERSION=1.5.6
CC=${CC:-i686-w64-mingw32-gcc}
ZSTD=third_party/zstd-$ZSTD_VERSION

if [ ! -d "$ZSTD" ]; then
  mkdir -p third_party
  curl -sSL "https://github.com/facebook/zstd/releases/download/v$ZSTD_VERSION/zstd-$ZSTD_VERSION.tar.gz" |
    tar xz -C third_party "zstd-$ZSTD_VERSION/lib" "zstd-$ZSTD_VERSION/LICENSE"
fi

mkdir -p build
"$CC" -O2 -shared -static -s -o build/cod2minify.asi \
  -DZSTD_DISABLE_ASM -DZSTD_LEGACY_SUPPORT=0 -DXXH_NAMESPACE=ZSTD_ \
  -I"$ZSTD/lib" -I"$ZSTD/lib/common" \
  src/hook.c \
  "$ZSTD"/lib/common/{debug,entropy_common,error_private,fse_decompress,xxhash,zstd_common}.c \
  "$ZSTD"/lib/decompress/{huf_decompress,zstd_ddict,zstd_decompress,zstd_decompress_block}.c
echo "built build/cod2minify.asi"
