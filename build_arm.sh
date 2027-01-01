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
if [ -n "${HS_BUILD_MARKER:-}" ]; then
  DEFINES="$DEFINES -DHS_BUILD_MARKER=$HS_BUILD_MARKER"
fi
FULL=0
FOURTH_EXPERIMENTAL=0
HOTSWAP=0
if [ "${GFX_AF3_FULL:-0}" = 1 ]; then
  FULL=1
fi
if [ "${GFX_AF3_EXPERIMENTAL_FOURTH:-0}" = 1 ]; then
  FULL=1
  FOURTH_EXPERIMENTAL=1
fi
if [ "${GFX_HOTSWAP:-0}" = 1 ]; then
  HOTSWAP=1
  if [ "$FULL" != 1 ]; then
    echo "GFX_HOTSWAP=1 requires GFX_AF3_FULL=1 (the hot-swap dispatch table needs the safe FULL symbols)." >&2
    exit 1
  fi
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
if [ "${GFX_AF3_AC48:-0}" = 1 ]; then
  # Relax only the A/C classifier thresholds by 48 at runtime (X-T4 2.12
  # model tables).  P/B remain unchanged; state 2 in log event 0xAE means
  # the model did not match and no threshold was written.
  DEFINES="$DEFINES -DGFX_AF3_AC48"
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
LOGGER_FLUSH=$(llvm-nm -n "$OUT/logger.elf" | awk '$2=="T" && $3=="gfx_sd_log_request_flush"{print "0x"$1}')
LOGGER_ACTIVE=$(llvm-nm -n "$OUT/logger.elf" | awk '$3=="gfx_sdlog_active"{print "0x"$1}')
LOGGER_PATH=$(llvm-nm -n "$OUT/logger.elf" | awk '$3=="gfx_sdlog_path"{print "0x"$1}')
LOGGER_INDEX=$(llvm-nm -n "$OUT/logger.elf" | awk '$3=="gfx_sdlog_file_index"{print "0x"$1}')
if [ -z "$LOGGER_EMIT" ] || [ -z "$LOGGER_INIT" ]; then
  echo "logger symbol lookup failed" >&2
  exit 1
fi
if [ -z "$LOGGER_FLUSH" ]; then
  echo "logger flush symbol lookup failed" >&2
  exit 1
fi
if [ -z "$LOGGER_ACTIVE" ] || [ -z "$LOGGER_PATH" ] || [ -z "$LOGGER_INDEX" ]; then
  echo "logger log-read API symbol lookup failed" >&2
  exit 1
fi

# Phase 1 SD-card LUT loader (no menu changes; fixed path A:\LUT.CUB).
# Kept as its own module so it can be built and placed independently of AF.
LUT_EXTRA=""
if [ "${GFX_AI_AF_MENU:-0}" = 1 ]; then
  # Remove the boot-time LUT scan/preload from the AI-menu startup path.  The
  # controller scans on first LUT menu access; the loader task only reads a file
  # after a non-OFF routing mode is enabled.
  LUT_EXTRA="-DGFX_LUT_LAZY_LOAD=1"
fi
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES $LUT_EXTRA -Oz -c "$ROOT/firmware/native_lut.c" \
  -o "$OUT/native_lut.o"
"$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-lut.ld" \
  -Wl,-e,gfx_lut_get_count "$OUT/native_lut.o" -o "$OUT/lut.elf"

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

# Optional SD diagnostic logger variant of the AF module. The default af3.elf
# stays logging-free; af3-log.elf calls this logger at init and routes trace()
# events through gfx_sd_log_emit.
# X-T4 AF BSS base is 0x004340000 (configs/xt4-2.12.ld); it is only logged as
# a field here. GFX_AF3_REQUEST_ID is intentionally left undefined in safe
# builds: the X-T4 equivalent address has not been mapped, so
# trace_request_id() logs 0.
LOG_DEFINES="$DEFINES -DGFX_AF3_SD_LOG=1 -DGFX_AF3_LOG_EMIT=$LOGGER_EMIT -DGFX_AF3_LOG_INIT=$LOGGER_INIT -DGFX_AF3_DATA_ADDRESS=0x04340000u"
AI_PERIOD=${GFX_AI_AF_PERIOD:-32}
case "$AI_PERIOD" in
  ''|*[!0-9]*)
    echo "GFX_AI_AF_PERIOD must be a positive integer" >&2
    exit 1
    ;;
esac
if [ "$AI_PERIOD" -lt 1 ]; then
  echo "GFX_AI_AF_PERIOD must be at least 1" >&2
  exit 1
fi
LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_PERIOD=$AI_PERIOD"
AI_TRACE_DIV=${GFX_AI_AF_TRACE_DIV:-1}
case "$AI_TRACE_DIV" in
  ''|*[!0-9]*)
    echo "GFX_AI_AF_TRACE_DIV must be a positive power of two" >&2
    exit 1
    ;;
esac
if [ "$AI_TRACE_DIV" -lt 1 ] || [ $((AI_TRACE_DIV & (AI_TRACE_DIV - 1))) -ne 0 ]; then
  echo "GFX_AI_AF_TRACE_DIV must be a positive power of two" >&2
  exit 1
fi
LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_TRACE_DIV=$AI_TRACE_DIV"
AI_READONLY=0
if [ "$HOTSWAP" = 1 ]; then
  HOTSWAP_ABI_KEY=abi_version
  if [ "${GFX_AI_READONLY:-0}" = 1 ]; then
    if [ "${GFX_AI_AF_MENU:-0}" = 1 ]; then
      HOTSWAP_ABI_KEY=ai_build_abi_version
    else
      HOTSWAP_ABI_KEY=ai_no_menu_abi_version
    fi
  fi
  HOTSWAP_ABI=$("$PY" -c "import json,sys;print(json.load(open(sys.argv[1]))[sys.argv[2]])" \
    "$ROOT/configs/xt4-2.12-hotswap.json" "$HOTSWAP_ABI_KEY")
  LOG_DEFINES="$LOG_DEFINES -DGFX_HOTSWAP_ENABLE=1 -DGFX_HOTSWAP_ABI_VERSION=$HOTSWAP_ABI"
fi
if [ "${GFX_AI_READONLY:-0}" = 1 ]; then
  if [ "$HOTSWAP" != 1 ] || [ "$FULL" != 1 ]; then
    echo "GFX_AI_READONLY=1 requires GFX_HOTSWAP=1 and GFX_AF3_FULL=1" >&2
    exit 1
  fi
  AI_READONLY=1
  LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_READONLY=1"
fi
if [ "${GFX_AI_AF_INJECT_POOL:-0}" = 1 ]; then
  if [ "$AI_READONLY" != 1 ]; then
    echo "GFX_AI_AF_INJECT_POOL=1 requires GFX_AI_READONLY=1" >&2
    exit 1
  fi
  LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_INJECT_POOL=1"
fi
if [ "${GFX_AI_AF_EYE_DIAG:-0}" = 1 ]; then
  if [ "$AI_READONLY" != 1 ]; then
    echo "GFX_AI_AF_EYE_DIAG=1 requires GFX_AI_READONLY=1" >&2
    exit 1
  fi
fi
if [ "${GFX_AI_AF_INJECT_EYE:-0}" = 1 ]; then
  if [ "$AI_READONLY" != 1 ]; then
    echo "GFX_AI_AF_INJECT_EYE=1 requires GFX_AI_READONLY=1" >&2
    exit 1
  fi
  LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_INJECT_EYE=1"
fi
if [ "${GFX_AI_AF_TRACKER:-0}" = 1 ]; then
  if [ "$AI_READONLY" != 1 ]; then
    echo "GFX_AI_AF_TRACKER=1 requires GFX_AI_READONLY=1" >&2
    exit 1
  fi
  LOG_DEFINES="$LOG_DEFINES -DGFX_AI_AF_TRACKER=1"
fi
if [ "${GFX_AI_AF_MENU:-0}" = 1 ] && [ "$AI_READONLY" != 1 ]; then
  echo "GFX_AI_AF_MENU=1 requires GFX_AI_READONLY=1" >&2
  exit 1
fi
AI_MENU_DEFINES=""
if [ "${GFX_AI_AF_MENU:-0}" = 1 ]; then
  AI_MENU_DEFINES="-DGFX_AI_AF_MENU=1"
fi
HOTSWAP_AI_DEFINES=""
if [ "$AI_READONLY" = 1 ]; then
  HOTSWAP_AI_DEFINES="-DGFX_AI_AF_READONLY=1"
fi
if [ "${GFX_AI_AF_MENU:-0}" = 1 ]; then
  HOTSWAP_AI_DEFINES="$HOTSWAP_AI_DEFINES -DGFX_AI_AF_MENU=1"
fi

# Experimental read-only AI AF layer.  This is strictly opt-in via
# GFX_AI_READONLY=1; only the logging AF image includes it, while the normal
# af3.elf and all default builds remain free of the AI code and workspaces.
AI_AF_DIR="$ROOT/firmware/ai_af"
AI_AF_OBJS=""
if [ "$AI_READONLY" = 1 ]; then
  AI_AF_OBJS="$OUT/ai_smlad.o $OUT/ai_nn.o $OUT/ai_models.o $OUT/ai_tracker_v4.o $OUT/ai_af_xt4_readonly.o $OUT/ai_fn_bridge.o"
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $LOG_DEFINES $AI_MENU_DEFINES -O2 -marm -c "$AI_AF_DIR/ai_smlad.S" -o "$OUT/ai_smlad.o"
  for src in ai_nn ai_models ai_tracker_v4 ai_af_xt4_readonly; do
    # shellcheck disable=SC2086
    "$CLANG" $COMMON $LOG_DEFINES $AI_MENU_DEFINES -O2 -mthumb -c "$AI_AF_DIR/$src.c" -o "$OUT/$src.o"
  done
  "$CLANG" $COMMON $LOG_DEFINES $AI_MENU_DEFINES -O2 -marm -c "$AI_AF_DIR/ai_fn_bridge.S" -o "$OUT/ai_fn_bridge.o"
fi
RUNTIME_OPT=-Os
if [ "$AI_READONLY" = 1 ]; then
  RUNTIME_OPT=-Oz
fi
# shellcheck disable=SC2086
"$CLANG" $COMMON $LOG_DEFINES $RUNTIME_OPT -c \
  "$ROOT/firmware/native_xp4_af3_runtime.c" -o "$OUT/af3-runtime-log.o"
# shellcheck disable=SC2086
"$CLANG" $COMMON $LOG_DEFINES -O2 -nostdlib -fuse-ld=lld \
  -Wl,-T,"$AF_LD" -Wl,-e,gfx_af3_native_init \
  "$ROOT/strategies/native_xp4_af3.c" \
  "$ROOT/strategies/native_xp4_170.c" \
  "$ROOT/strategies/native_xp4_af3_live.c" \
  "$ROOT/firmware/native_xp4_af3_geometry.c" \
  "$OUT/af3-runtime-log.o" $AI_AF_OBJS $AF_EXTRA -o "$OUT/af3-log.elf"

# Eye module build happens after af3-log so an optional eye-output
# injector address is derived from the exact linked AI ELF, never hard-coded.
EYE_EXTRA=""
if [ "${GFX_AI_AF_EYE_DIAG:-0}" = 1 ]; then
  EYE_EXTRA="-DGFX_AI_AF_EYE_DIAG=1 -DGFX_AI_AF_LOG_EMIT=$LOGGER_EMIT"
fi
NATIVE_EYE_DEFINES="$DEFINES"
AI_FIXED_DEFINES=""
if [ "$AI_READONLY" = 1 ]; then
  AI_FIXED_FRAME=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_readonly_frame" && $4=="FUNC"{print "0x"$2; exit}')
  AI_FIXED_INIT=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_readonly_init" && $4=="FUNC"{print "0x"$2; exit}')
  AI_FIXED_INJECT=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_xt4_inject_pool" && $4=="FUNC"{print "0x"$2; exit}')
  for sym in AI_FIXED_FRAME AI_FIXED_INIT AI_FIXED_INJECT; do
    eval val=\$$sym
    if [ -z "$val" ]; then
      echo "fixed AI symbol lookup failed: $sym" >&2
      exit 1
    fi
  done
  AI_FIXED_DEFINES="-DGFX_AI_AF_FIXED_CALLS=1 -DGFX_AI_AF_FIXED_FRAME=$AI_FIXED_FRAME -DGFX_AI_AF_FIXED_INIT=$AI_FIXED_INIT -DGFX_AI_AF_FIXED_INJECT=$AI_FIXED_INJECT"
fi
LUT_MENU_AI_DEFINES=""
if [ "${GFX_AI_AF_MENU:-0}" = 1 ]; then
  AI_MENU_SET=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_set_mode" && $4=="FUNC"{print "0x"$2; exit}')
  AI_MENU_INSTALL=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_menu_install" && $4=="FUNC"{print "0x"$2; exit}')
  AI_MENU_GET_HOOK=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_menu_get_hook" && $4=="FUNC"{print "0x"$2; exit}')
  for sym in AI_MENU_SET AI_MENU_INSTALL AI_MENU_GET_HOOK; do
    eval val=\$$sym
    if [ -z "$val" ]; then
      echo "fixed AI menu symbol lookup failed: $sym" >&2
      exit 1
    fi
    if [ $((val & 1)) -ne 1 ]; then
      echo "AI menu function address lacks Thumb interworking bit: $sym=$val" >&2
      exit 1
    fi
  done
  LUT_MENU_AI_DEFINES="-DGFX_AI_AF_MENU=1 -DGFX_AI_AF_FIXED_SET_MODE=$AI_MENU_SET -DGFX_AI_AF_FIXED_MENU_INSTALL=$AI_MENU_INSTALL -DGFX_AI_AF_FIXED_MENU_GET_HOOK=$AI_MENU_GET_HOOK"
fi
if [ "${GFX_AI_AF_INJECT_EYE:-0}" = 1 ]; then
  # llvm-nm prints Thumb function addresses without the low interworking bit.
  # Keep the ELF symbol value verbatim: the ARM eye module calls this function
  # with blx, which must see bit 0 set to enter Thumb state.
  AI_EYE_HOOK=$(llvm-readelf -s "$OUT/af3-log.elf" | \
    awk '$8=="gfx_ai_af_xt4_apply_eye" && $4=="FUNC"{print "0x"$2; exit}')
  if [ -z "$AI_EYE_HOOK" ]; then
    echo "AI eye hook symbol lookup failed" >&2
    exit 1
  fi
  if [ $((AI_EYE_HOOK & 1)) -ne 1 ]; then
    echo "AI eye hook address lacks the Thumb interworking bit: $AI_EYE_HOOK" >&2
    exit 1
  fi
  NATIVE_EYE_DEFINES="$DEFINES -DGFX_AI_AF_EYE_HOOK=$AI_EYE_HOOK"
fi
# shellcheck disable=SC2086
"$CLANG" $COMMON $DEFINES -O2 -c "$ROOT/firmware/native_eye_flow.c" \
  -o "$OUT/native_eye_flow.o"
# shellcheck disable=SC2086
"$CLANG" $COMMON $NATIVE_EYE_DEFINES $EYE_EXTRA -O2 -c \
  "$ROOT/firmware/native_eye_window36.c" -o "$OUT/native_eye_window36.o"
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
if [ "$HOTSWAP" = 1 ]; then
  "$PY" "$ROOT/tools/build_eye_model.py" --clang "$CLANG" --logger-elf "$OUT/logger.elf" \
    --emit-source "$OUT/eye_flow_model_log.c" \
    --output "$OUT/eye_flow_model_log.elf"
else
  "$PY" "$ROOT/tools/build_eye_model.py" --clang "$CLANG" --logger-elf "$OUT/logger.elf" \
    --output "$OUT/eye_flow_model_log.elf"
fi

if [ "$HOTSWAP" = 1 ]; then
  # Fixed SD-triggered A/B hot-swap controller (never part of a swap slot).
  HOTSWAP_OPT=-Os
  if [ "$AI_READONLY" = 1 ]; then
    # The AI compatibility declaration and ABI 3 validation grow the
    # controller slightly; keep the fixed code slot with the smaller layout.
    HOTSWAP_OPT=-Oz
  fi
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES $HOTSWAP_AI_DEFINES \
    -DGFX_HOTSWAP_ABI_VERSION="$HOTSWAP_ABI" \
    -DGFX_HOTSWAP_LOG_EMIT="$LOGGER_EMIT" -DGFX_HOTSWAP_LOG_FLUSH="$LOGGER_FLUSH" \
    -DGFX_HOTSWAP_LOG_ACTIVE_ADDR="$LOGGER_ACTIVE" \
    -DGFX_HOTSWAP_LOG_PATH_ADDR="$LOGGER_PATH" \
    -DGFX_HOTSWAP_LOG_INDEX_ADDR="$LOGGER_INDEX" \
    "$HOTSWAP_OPT" -c "$ROOT/firmware/native_hotswap.c" -o "$OUT/native_hotswap.o"
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES $LUT_MENU_AI_DEFINES -Os -c \
    "$ROOT/firmware/native_lut_menu.c" \
    -o "$OUT/native_lut_menu.o"
  "$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-hotswap.ld" \
    -Wl,-e,gfx_hotswap_init "$OUT/native_hotswap.o" "$OUT/native_lut_menu.o" \
    -o "$OUT/hotswap.elf"

  # Slot B: the same AF log sources plus the eye ranker and retry helper,
  # linked at the independent 0x04510000 relocation.  Shared AF BSS stays at
  # 0x04340000, so the packer can compare both ELFs' .bss ranges.
  HOT_OBJ="$OUT/hotswap_objs"
  mkdir -p "$HOT_OBJ"
  for src in native_xp4_af3.c native_xp4_170.c native_xp4_af3_live.c; do
    # shellcheck disable=SC2086
    "$CLANG" $COMMON $LOG_DEFINES -O2 -c "$ROOT/strategies/$src" \
      -o "$HOT_OBJ/${src%.c}.o"
  done
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $LOG_DEFINES -O2 -c "$ROOT/firmware/native_xp4_af3_geometry.c" \
    -o "$HOT_OBJ/native_xp4_af3_geometry.o"
  # Slot B calls the fixed cold-boot AI code by absolute address, so AI stays
  # active across A/B swaps without linking the AI payload into the 128 KiB slot.
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $LOG_DEFINES $AI_FIXED_DEFINES $RUNTIME_OPT -c \
    "$ROOT/firmware/native_xp4_af3_runtime.c" \
    -o "$HOT_OBJ/native_xp4_af3_runtime_log.o"
  # shellcheck disable=SC2086
  "$CLANG" $COMMON $DEFINES -Os \
    -DGFX_EYE_LOG_INIT=$LOGGER_INIT -DGFX_EYE_LOG_EMIT=$LOGGER_EMIT \
    -c "$OUT/eye_flow_model_log.c" -o "$HOT_OBJ/eye_flow_model_log.o"
  # shellcheck disable=SC2086
  "$CLANG" $COMMON -c "$ROOT/firmware/hotswap_probe.S" \
    -o "$HOT_OBJ/hotswap_probe.o"
  SLOT_B_WINDOW36="$OUT/native_eye_window36.o"
  "$CLANG" $LINK_COMMON -Wl,-T,"$ROOT/configs/xt4-2.12-slotb.ld" \
    -Wl,-e,gfx_af3_native_init \
    "$HOT_OBJ/native_xp4_af3.o" "$HOT_OBJ/native_xp4_170.o" \
    "$HOT_OBJ/native_xp4_af3_live.o" "$HOT_OBJ/native_xp4_af3_geometry.o" \
    "$OUT/empty-rescue.o" "$SLOT_B_WINDOW36" \
    "$HOT_OBJ/eye_flow_model_log.o" "$HOT_OBJ/hotswap_probe.o" \
    "$HOT_OBJ/native_xp4_af3_runtime_log.o" \
    -o "$OUT/slot_b.elf"

  "$PY" "$ROOT/tools/build_hotswap.py" \
    --af-elf "$OUT/af3-log.elf" \
    --eye-flow-elf "$OUT/eye_flow_model_log.elf" \
    --eye-window36-elf "$OUT/eye_window36.elf" \
    --slot-b-elf "$OUT/slot_b.elf" \
    --abi-version "$HOTSWAP_ABI" \
    --output "$OUT/HOTSWAP.BIN"
fi

echo "build OK -> $OUT/af3.elf, $OUT/af3-log.elf, $OUT/eye_flow_model.elf, $OUT/eye_flow_model_log.elf, $OUT/lut.elf (SD logging/LUT variants)"
if [ "$HOTSWAP" = 1 ]; then
  echo "hot-swap OK -> $OUT/hotswap.elf, $OUT/slot_b.elf, $OUT/HOTSWAP.BIN"
fi
