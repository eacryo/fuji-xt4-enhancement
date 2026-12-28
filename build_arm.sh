#!/bin/sh
# Offline ARMv7 build of the X-T4 adapted module. No camera or image writing.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
OUT=${OUT:-"$ROOT/build"}
CLANG=${CLANG:-}
if [ -z "$CLANG" ]; then
  if [ -x /opt/homebrew/opt/llvm/bin/clang ]; then
    CLANG=/opt/homebrew/opt/llvm/bin/clang
  else
    CLANG=clang
  fi
fi
export PATH="/opt/homebrew/opt/llvm/bin:$PATH"

mkdir -p "$OUT"
COMMON="--target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft -ffreestanding -fno-builtin -fno-stack-protector -I$ROOT/firmware -I$ROOT/strategies"
DEFINES=""
# Keep this list in sync with configs/xt4-2.12-runtime.json.
# (A tiny Python helper would add a dependency; this build has one flag today.)
DEFINES="$DEFINES -DGFX_AF3_REARM"

# Runtime core. -Os as in the GFX100S build.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -Os -c "$ROOT/firmware/native_xp4_af3_runtime.c" -o "$OUT/af3-runtime.o"

# AF3 scheduler / transform / geometry. -O2 as in the GFX100S build.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -O2 -nostdlib -fuse-ld=lld \
  -Wl,-T,"$ROOT/configs/xt4-2.12.ld" -Wl,-e,gfx_af3_native_init \
  "$ROOT/strategies/native_xp4_af3.c" \
  "$ROOT/strategies/native_xp4_170.c" \
  "$ROOT/strategies/native_xp4_af3_live.c" \
  "$ROOT/firmware/native_xp4_af3_geometry.c" \
  "$OUT/af3-runtime.o" -o "$OUT/af3.elf"

# Eye modules, linked at their candidate X-T4 placements. The eye_missing_retry
# hook stub at 0x898400 is installed by tools/build_xt4_image.py.
for src in native_eye_flow native_eye_window36; do
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES -O2 -c "$ROOT/firmware/$src.c" -o "$OUT/$src.o"
done
LINK_COMMON="--target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft -nostdlib -fuse-ld=lld"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-eye-window36.ld" \
  -Wl,-e,gfx_native_eye_missing_retry \
  "$OUT/native_eye_window36.o" -o "$OUT/eye_window36.elf"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-eye-flow.ld" \
  -Wl,-e,gfx_eye_resample \
  "$OUT/native_eye_flow.o" -o "$OUT/eye_flow.elf"

# Optional SD diagnostic logger. It is compiled separately until its RAM placement
# and the logging init hook are finalized.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -DGFX_SD_DIAGNOSTIC -Os -c \
  "$ROOT/firmware/native_sd_diagnostic.c" -o "$OUT/native_sd_diagnostic.o"

echo "build OK -> $OUT/af3.elf"
