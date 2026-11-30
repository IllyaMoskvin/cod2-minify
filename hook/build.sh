#!/usr/bin/env bash
# Builds cod2minify.asi with a 32-bit MinGW-w64 toolchain.
# Downloads the decoder sources on first run, at pinned versions:
# zstd (BSD), the LZMA decoder from 7-Zip (public domain) and dr_flac (public domain).
set -euo pipefail
cd "$(dirname "$0")"

ZSTD_VERSION=1.5.6
SEVENZIP_VERSION=24.09
DR_LIBS_COMMIT=dfe8377631000664666519fdb83da193fd8037f4
CC=${CC:-i686-w64-mingw32-gcc}
ZSTD=third_party/zstd-$ZSTD_VERSION
LZMA=third_party/lzma-$SEVENZIP_VERSION
DR_LIBS=third_party/dr_libs-$DR_LIBS_COMMIT

if [ ! -d "$ZSTD" ]; then
  mkdir -p third_party
  curl -sSfL "https://github.com/facebook/zstd/releases/download/v$ZSTD_VERSION/zstd-$ZSTD_VERSION.tar.gz" |
    tar xz -C third_party "zstd-$ZSTD_VERSION/lib" "zstd-$ZSTD_VERSION/LICENSE"
fi
if [ ! -d "$LZMA" ]; then
  mkdir -p "$LZMA.tmp"
  for f in LzmaDec.c LzmaDec.h 7zTypes.h Compiler.h Precomp.h; do
    curl -sSfL -o "$LZMA.tmp/$f" "https://raw.githubusercontent.com/ip7z/7zip/$SEVENZIP_VERSION/C/$f"
  done
  mv "$LZMA.tmp" "$LZMA"
fi
if [ ! -d "$DR_LIBS" ]; then
  mkdir -p "$DR_LIBS.tmp"
  curl -sSfL -o "$DR_LIBS.tmp/dr_flac.h" "https://raw.githubusercontent.com/mackron/dr_libs/$DR_LIBS_COMMIT/dr_flac.h"
  mv "$DR_LIBS.tmp" "$DR_LIBS"
fi

FLAGS=(-O2 -static -s -DZSTD_DISABLE_ASM -DZSTD_LEGACY_SUPPORT=0 -DXXH_NAMESPACE=ZSTD_
  -I"$ZSTD/lib" -I"$ZSTD/lib/common" -I"$LZMA" -I"$DR_LIBS")
DECODERS=("$LZMA/LzmaDec.c"
  "$ZSTD"/lib/common/{debug,entropy_common,error_private,fse_decompress,xxhash,zstd_common}.c
  "$ZSTD"/lib/decompress/{huf_decompress,zstd_ddict,zstd_decompress,zstd_decompress_block}.c)

mkdir -p build
"$CC" "${FLAGS[@]}" -shared -o build/cod2minify.asi src/hook.c src/crispy.c "${DECODERS[@]}"
# Runs the same decoders over built archives, outside the game.
"$CC" "${FLAGS[@]}" -o build/decode-check.exe src/decode_check.c "${DECODERS[@]}"
echo "built build/cod2minify.asi and build/decode-check.exe"
