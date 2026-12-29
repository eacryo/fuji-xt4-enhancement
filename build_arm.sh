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

if [ -z "${PY:-}" ]; then
  if [ -x /tmp/xt4-venv/bin/python ]; then
    PY=/tmp/xt4-venv/bin/python
  else
    PY=python3
  fi
fi

mkdir -p "$OUT"
COMMON="--target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft -ffreestanding -fno-builtin -fno-stack-protector -I$ROOT/firmware -I$ROOT/strategies"
DEFINES=""
# Keep this list in sync with configs/xt4-2.12-runtime.json.
DEFINES="$DEFINES -DGFX_AF3_TARGET_XT4 -DGFX_AF3_REARM"
FULL=0
FOURTH_EXPERIMENTAL=0
if [ "${GFX_AF3_FULL:-0}" = 1 ]; then
  FULL=1
fi
if [ "${GFX_AF3_EXPERIMENTAL_FOURTH:-0}" = 1 ]; then
  FULL=1
  FOURTH_EXPERIMENTAL=1
fi
if [ "$FULL" = 1 ]; then
  # Safe FULL: stock eye result plus the independent empty-candidate rescue.
  # It deliberately contains no active fourth-window search and no GFX100S
  # high-address macros. The old v1 "inactive fourth window" depended on
  # unmapped RAM values and is no longer part of a safe build.
  DEFINES="$DEFINES -DGFX_AF3_EMPTY_RESCUE"
fi
if [ "$FOURTH_EXPERIMENTAL" = 1 ]; then
  echo "WARNING: GFX_AF3_EXPERIMENTAL_FOURTH=1 enables unvalidated GFX100S high-address fourth-window search." >&2
  DEFINES="$DEFINES -DGFX_AF3_FOURTH"
  DEFINES="$DEFINES -DGFX_EYE_RING=76574812u -DGFX_EYE_CURSOR=76574808u"
  DEFINES="$DEFINES -DGFX_EYE_BEGIN=76609860u -DGFX_EYE_END=76609864u"
  DEFINES="$DEFINES -DGFX_AF3_REQUEST_ID=76609848u"
fi
if [ "${GFX_AF3_TONE_TEST:-0}" = 1 ]; then
  DEFINES="$DEFINES -DGFX_AF3_TEST_TONE_0_10"
fi

# X-T4's system tick is read through the stock 100 Hz tick getter at 0x0127EC30;
# 0x0127ED08 multiplies a tick delta by 10 to produce milliseconds.
# Build the logger first so the eye-model logging variant derives its emit
# address from the exact logger linked into this build.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -DGFX_SD_LOG_RTOS_CLOCK -DGFX_SD_DIAGNOSTIC -Os -c \
  "$ROOT/firmware/native_sd_diagnostic.c" -o "$OUT/native_sd_diagnostic.o"
LINK_COMMON="--target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft -nostdlib -fuse-ld=lld"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-logger.ld" \
  -Wl,-e,gfx_sd_log_init \
  "$OUT/native_sd_diagnostic.o" -o "$OUT/logger.elf"
LOGGER_EMIT=$(llvm-nm -n "$OUT/logger.elf" | awk '$2=="T" && $3=="gfx_sd_log_emit"{print "0x"$1}')
LOGGER_INIT=$(llvm-nm -n "$OUT/logger.elf" | awk '$2=="T" && $3=="gfx_sd_log_init"{print "0x"$1}')
if [ -z "$LOGGER_EMIT" ] || [ -z "$LOGGER_INIT" ]; then
  echo "logger symbol lookup failed" >&2
  exit 1
fi

# Runtime core. -Os as in the GFX100S build.
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -Os -c "$ROOT/firmware/native_xp4_af3_runtime.c" -o "$OUT/af3-runtime.o"
AF_LD="$ROOT/configs/xt4-2.12.ld"
AF_EXTRA=""
if [ "$FULL" = 1 ]; then
  AF_LD="$ROOT/configs/xt4-2.12-full.ld"
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES -Os -c "$ROOT/firmware/native_xp4_empty_rescue.c" \
    -o "$OUT/empty-rescue.o"
  AF_EXTRA="$OUT/empty-rescue.o"
fi

# AF3 scheduler / transform / geometry. -O2 as in the GFX100S build.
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
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-eye-window36.ld" \
  -Wl,-e,gfx_native_eye_missing_retry \
  "$OUT/native_eye_window36.o" -o "$OUT/eye_window36.elf"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-eye-flow.ld" \
  -Wl,-e,gfx_eye_resample \
  "$OUT/native_eye_flow.o" -o "$OUT/eye_flow.elf"

# Reproducible GFX100S eye ranker (accept/margin from
# configs/xt4-2.12-eye-model.json). The logging variant derives its emit/init
# addresses from the logger built above; no hand-edited address can drift.
"$PY" "$ROOT/tools/build_eye_model.py" --clang "$CLANG" \
  --output "$OUT/eye_flow_model.elf"
"$PY" "$ROOT/tools/build_eye_model.py" --clang "$CLANG" --logger-elf "$OUT/logger.elf" \
  --output "$OUT/eye_flow_model_log.elf"

# Optional SD diagnostic logger variant of the AF module. The default af3.elf
# stays logging-free; af3-log.elf calls this logger at init and routes trace()
# events through gfx_sd_log_emit.
# X-T4 AF BSS base is 0x004340000 (configs/xt4-2.12.ld); it is only logged as
# a field here. GFX_AF3_REQUEST_ID is intentionally left undefined in safe
# builds: the X-T4 equivalent address has not been mapped, so
# trace_request_id() logs 0.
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

echo "build OK -> $OUT/af3.elf, $OUT/af3-log.elf, $OUT/eye_flow_model.elf, $OUT/eye_flow_model_log.elf (SD logging variant)"
