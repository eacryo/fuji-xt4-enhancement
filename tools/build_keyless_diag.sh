#!/bin/sh
# Build the read-only Slot B diagnostics payload at 0x0452F000.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${OUT:-/tmp/xt4-keyless}
CLANG=${CLANG:-/opt/homebrew/opt/llvm/bin/clang}
OBJCOPY=${OBJCOPY:-/opt/homebrew/opt/llvm/bin/llvm-objcopy}
mkdir -p "$OUT"
"$CLANG" --target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft \
  -ffreestanding -fno-builtin -fno-stack-protector -Os -nostdlib -fuse-ld=lld \
  -Wl,-Ttext=0x0452F000 -Wl,-e,keyless_diag_payload \
  "$ROOT/firmware/experiments/keyless_diag.c" \
  -o "$OUT/keyless_diag.elf"
"$OBJCOPY" -O binary --only-section=.text "$OUT/keyless_diag.elf" "$OUT/keyless_diag.bin"
printf 'built %s/keyless_diag.bin\n' "$OUT"
