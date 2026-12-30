#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${OUT:-"$ROOT/build"}
export OUT
# Explicitly select the default mode so an exported experimental switch cannot
# silently change what this check believes it is verifying.
GFX_AF3_FULL=0 GFX_AF3_EXPERIMENTAL_FOURTH=0 OUT="$OUT" sh "$ROOT/build_arm.sh"
# Use an explicit PY, else the project venv if present, else python3 from PATH.
if [ -z "${PY:-}" ]; then
  if [ -x /tmp/xt4-venv/bin/python ]; then
    PY=/tmp/xt4-venv/bin/python
  else
    PY=python3
  fi
fi
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 4 "$OUT/af3.elf"
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 4 "$OUT/af3-log.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_flow.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_flow_model.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_flow_model_log.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_window36.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/logger.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/lut.elf"
"$PY" "$ROOT/tools/emulate_geometry.py" "$OUT/af3.elf"
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$OUT/af3.elf" --eye-flow-elf "$OUT/eye_flow.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" --lut-elf "$OUT/lut.elf" --expect-af3-flags 4
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$OUT/af3.elf" --eye-flow-elf "$OUT/eye_flow_model.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" --lut-elf "$OUT/lut.elf" --expect-af3-flags 4
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$OUT/af3-log.elf" --eye-flow-elf "$OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" --lut-elf "$OUT/lut.elf" \
  --logger-elf "$OUT/logger.elf" --expect-af3-flags 4
"$PY" "$ROOT/tools/verify_sd_logger.py" --elf "$OUT/logger.elf"
"$PY" "$ROOT/tools/verify_abi_negative.py" \
  --build-dir "$OUT" --expect-af3-flags 4

# Regression for the legacy GFX100S object build entry: it copies the eye source
# to artifacts/arm, which must still resolve firmware/module_meta.h.
CLANG_BIN=${CLANG:-}
if [ -z "$CLANG_BIN" ]; then
  if [ -x /opt/homebrew/opt/llvm/bin/clang ]; then
    CLANG_BIN=/opt/homebrew/opt/llvm/bin/clang
  else
    CLANG_BIN=clang
  fi
fi
"$PY" "$ROOT/tools/build_native.py" --clang "$CLANG_BIN" --target arm >/dev/null

# Also exercise the default SAFE FULL feature set (empty rescue, no active
# fourth window and no GFX100S high-address macros).
FULL_OUT=${FULL_OUT:-"$OUT/full"}
GFX_AF3_FULL=1 GFX_AF3_EXPERIMENTAL_FOURTH=0 OUT="$FULL_OUT" sh "$ROOT/build_arm.sh"
for elf in af3.elf af3-log.elf eye_flow_model.elf eye_flow_model_log.elf lut.elf; do
  "$PY" "$ROOT/tools/verify_elf.py" "$FULL_OUT/$elf"
done
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 5 "$FULL_OUT/af3.elf"
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 5 "$FULL_OUT/af3-log.elf"
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$FULL_OUT/af3.elf" --eye-flow-elf "$FULL_OUT/eye_flow_model.elf" \
  --eye-window36-elf "$FULL_OUT/eye_window36.elf" --lut-elf "$FULL_OUT/lut.elf" --expect-af3-flags 5
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$FULL_OUT/af3-log.elf" --eye-flow-elf "$FULL_OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$FULL_OUT/eye_window36.elf" --lut-elf "$FULL_OUT/lut.elf" \
  --logger-elf "$FULL_OUT/logger.elf" --expect-af3-flags 5
"$PY" "$ROOT/tools/verify_abi_negative.py" \
  --build-dir "$FULL_OUT" --expect-af3-flags 5

# Real experimental-fourth regression: build it, require explicit opt-in in
# every verifier, and allow it only when --allow-experimental-fourth is passed.
FOURTH_OUT=${FOURTH_OUT:-"$OUT/fourth"}
GFX_AF3_FULL=1 GFX_AF3_EXPERIMENTAL_FOURTH=1 OUT="$FOURTH_OUT" sh "$ROOT/build_arm.sh"
if "$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 7 "$FOURTH_OUT/af3.elf" >/dev/null 2>&1; then
  echo "verify_elf failed to reject experimental fourth without opt-in" >&2
  exit 1
fi
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 7 \
  --allow-experimental-fourth "$FOURTH_OUT/af3.elf"
if "$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$FOURTH_OUT/af3-log.elf" --eye-flow-elf "$FOURTH_OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$FOURTH_OUT/eye_window36.elf" --lut-elf "$FOURTH_OUT/lut.elf" \
  --logger-elf "$FOURTH_OUT/logger.elf" --expect-af3-flags 7 >/dev/null 2>&1; then
  echo "verify_xt4_hooks failed to reject experimental fourth without opt-in" >&2
  exit 1
fi
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$FOURTH_OUT/af3-log.elf" --eye-flow-elf "$FOURTH_OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$FOURTH_OUT/eye_window36.elf" --lut-elf "$FOURTH_OUT/lut.elf" \
  --logger-elf "$FOURTH_OUT/logger.elf" --expect-af3-flags 7 --allow-experimental-fourth
if "$PY" "$ROOT/tools/verify_abi_negative.py" \
  --build-dir "$FOURTH_OUT" --expect-af3-flags 7 >/dev/null 2>&1; then
  echo "verify_abi_negative failed to reject experimental fourth without opt-in" >&2
  exit 1
fi
"$PY" "$ROOT/tools/verify_abi_negative.py" \
  --build-dir "$FOURTH_OUT" --expect-af3-flags 7 --allow-experimental-fourth

# Optional A/C classifier threshold-48 runtime patch: build it explicitly and
# verify the source-level memory transform in Unicorn.
AC48_OUT=${AC48_OUT:-"$OUT/ac48"}
GFX_AF3_FULL=1 GFX_AF3_EXPERIMENTAL_FOURTH=0 GFX_AF3_AC48=1 \
  OUT="$AC48_OUT" sh "$ROOT/build_arm.sh"
"$PY" "$ROOT/tools/verify_elf.py" --expect-af3-flags 5 "$AC48_OUT/af3.elf"
"$PY" "$ROOT/tools/test_af3_ac48.py" --af3-elf "$AC48_OUT/af3.elf"
