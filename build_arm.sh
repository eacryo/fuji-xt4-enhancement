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
FULL=0
if [ "${GFX_AF3_FULL:-0}" = 1 ]; then
  FULL=1
  # Use the hardware-validated v1 FULL feature set. The v2 X-T4-local fourth
  # window state made try_fourth active and froze a real camera at the first
  # local->main transition, so these v1 high-address defines are retained.
  DEFINES="$DEFINES -DGFX_AF3_FOURTH -DGFX_AF3_EMPTY_RESCUE"
  DEFINES="$DEFINES -DGFX_EYE_RING=76574812u -DGFX_EYE_CURSOR=76574808u"
  DEFINES="$DEFINES -DGFX_EYE_BEGIN=76609860u -DGFX_EYE_END=76609864u"
  DEFINES="$DEFINES -DGFX_AF3_REQUEST_ID=76609848u"
fi
if [ "${GFX_AF3_TONE_TEST:-0}" = 1 ]; then
  DEFINES="$DEFINES -DGFX_AF3_TEST_TONE_0_10"
fi

# Runtime core. -Os as in the GFX100S build.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -Os -c "$ROOT/firmware/native_xp4_af3_runtime.c" -o "$OUT/af3-runtime.o"
if [ "$FULL" = 1 ]; then
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES -Os -c "$ROOT/firmware/native_xp4_empty_rescue.c" \
    -o "$OUT/empty-rescue.o"
fi

# AF3 scheduler / transform / geometry. -O2 as in the GFX100S build.
# shellcheck disable=SC2086
AF_LD="$ROOT/configs/xt4-2.12.ld"
if [ "$FULL" = 1 ]; then AF_LD="$ROOT/configs/xt4-2.12-full.ld"; fi
AF_EXTRA=""
if [ "$FULL" = 1 ]; then AF_EXTRA="$OUT/empty-rescue.o"; fi
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -O2 -nostdlib -fuse-ld=lld \
  -Wl,-T,"$AF_LD" -Wl,-e,gfx_af3_native_init \
  "$ROOT/strategies/native_xp4_af3.c" \
  "$ROOT/strategies/native_xp4_170.c" \
  "$ROOT/strategies/native_xp4_af3_live.c" \
  "$ROOT/firmware/native_xp4_af3_geometry.c" \
  "$OUT/af3-runtime.o" $AF_EXTRA -o "$OUT/af3.elf"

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

# Optional SD diagnostic logger, linked at its candidate placement. The default
# af3.elf stays logging-free; af3-log.elf calls this logger at init and routes
# trace() events through gfx_sd_log_emit.
# shellcheck disable=SC2086
# X-T4's system tick is read through the stock 100 Hz tick getter at 0x0127EC30;
# 0x0127ED08 multiplies a tick delta by 10 to produce milliseconds.
"$CLANG" $COMMON $DEFINES -DGFX_SD_LOG_RTOS_CLOCK -DGFX_SD_DIAGNOSTIC -Os -c \
  "$ROOT/firmware/native_sd_diagnostic.c" -o "$OUT/native_sd_diagnostic.o"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-logger.ld" \
  -Wl,-e,gfx_sd_log_init \
  "$OUT/native_sd_diagnostic.o" -o "$OUT/logger.elf"
LOGGER_EMIT=$(llvm-nm -n "$OUT/logger.elf" | awk '$2=="T" && $3=="gfx_sd_log_emit"{print "0x"$1}')
LOGGER_INIT=$(llvm-nm -n "$OUT/logger.elf" | awk '$2=="T" && $3=="gfx_sd_log_init"{print "0x"$1}')
if [ -z "$LOGGER_EMIT" ] || [ -z "$LOGGER_INIT" ]; then
  echo "logger symbol lookup failed" >&2
  exit 1
fi
# X-T4 AF BSS base is 0x004340000 (configs/xt4-2.12.ld); it is only logged as
# a field here. GFX_AF3_REQUEST_ID is intentionally left undefined: the X-T4
# equivalent address has not been mapped, so trace_request_id() logs 0.
LOG_DEFINES="$DEFINES -DGFX_AF3_SD_LOG=1 -DGFX_AF3_LOG_EMIT=$LOGGER_EMIT -DGFX_AF3_LOG_INIT=$LOGGER_INIT -DGFX_AF3_DATA_ADDRESS=0x04340000u"
# shellcheck disable=SC2086
"$CLANG" $COMMON $LOG_DEFINES -Os -c \
  "$ROOT/firmware/native_xp4_af3_runtime.c" -o "$OUT/af3-runtime-log.o"
# shellcheck disable=SC2086
"$CLANG" $COMMON $LOG_DEFINES -O2 -nostdlib -fuse-ld=lld \
  -Wl,-T,"$AF_LD" -Wl,-e,gfx_af3_native_init \
  "$ROOT/strategies/native_xp4_af3.c" \
  "$ROOT/strategies/native_xp4_170.c" \
  "$ROOT/strategies/native_xp4_af3_live.c" \
  "$ROOT/firmware/native_xp4_af3_geometry.c" \
  "$OUT/af3-runtime-log.o" $AF_EXTRA -o "$OUT/af3-log.elf"

echo "build OK -> $OUT/af3.elf, $OUT/af3-log.elf (SD logging variant)"
