#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${OUT:-"$ROOT/build"}
export OUT
sh "$ROOT/build_arm.sh"
# Use an explicit PY, else the project venv if present, else python3 from PATH.
if [ -z "${PY:-}" ]; then
  if [ -x /tmp/xt4-venv/bin/python ]; then
    PY=/tmp/xt4-venv/bin/python
  else
    PY=python3
  fi
fi
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/af3.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/af3-log.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_flow.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/eye_window36.elf"
"$PY" "$ROOT/tools/verify_elf.py" "$OUT/logger.elf"
"$PY" "$ROOT/tools/emulate_geometry.py" "$OUT/af3.elf"
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$OUT/af3.elf" --eye-flow-elf "$OUT/eye_flow.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf"
"$PY" "$ROOT/tools/verify_xt4_hooks.py" \
  --elf "$OUT/af3-log.elf" --eye-flow-elf "$OUT/eye_flow.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" --logger-elf "$OUT/logger.elf"
"$PY" "$ROOT/tools/verify_sd_logger.py" --elf "$OUT/logger.elf"
