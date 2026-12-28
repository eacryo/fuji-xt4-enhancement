#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
sh "$ROOT/build_arm.sh"
# Use the project venv if present; otherwise require capstone/unicorn in python3.
PY=${PY:-/tmp/xt4-venv/bin/python}
[ -x "$PY" ] || PY=python3
"$PY" "$ROOT/tools/verify_elf.py"
"$PY" "$ROOT/tools/emulate_geometry.py"
"$PY" "$ROOT/tools/verify_xt4_hooks.py"
