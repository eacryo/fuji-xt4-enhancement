#!/usr/bin/env python3
"""Instruction-level check of the X-T4 MakerNote FilmMode/Saturation hooks.

Uses Unicorn to execute the two installed entry hooks against the built ffboot
image.  It checks the non-stock return values and verifies that extension=0
produces exactly the same result as the original firmware encoder.  This is a
hook logic test only; it does not create a RAF or prove Lightroom/Capture One
recognition.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R11,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parents[1]
STACK = 0x70010000
SENTINEL = 0x7001F000
CONTEXT = 0x70020000


def load_symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    if not Path(nm).exists():
        nm = "nm"
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    symbols = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    args = ap.parse_args()
    boot = args.ffboot.read_bytes()
    symbols = load_symbols(args.hotswap_elf)
    filmmode = symbols["gfx_film_metadata_filmmode_entry"]
    saturation = symbols["gfx_film_metadata_saturation_entry"]
    active_extension = symbols["g_film_active_extension"]

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    # The built ffboot already contains the hotswap text segments.  Map through
    # the controller BSS (0x044E8188) and add a private stack/context.
    uc.mem_map(0, 0x044E9000, UC_PROT_ALL)
    uc.mem_write(0, boot)
    uc.mem_map(STACK, 0x20000, UC_PROT_ALL)
    uc.mem_write(STACK, b"\x00" * 0x20000)

    def run(function: int, mode: int, side: str = "still") -> tuple[int, int, int]:
        # The class producer records the selected extension (still/movie/raw)
        # in g_film_active_extension; metadata encoders follow that snapshot.
        uc.mem_write(active_extension, struct.pack("<I", mode))
        sp = STACK + 0xF000
        for reg, value in (
            (UC_ARM_REG_SP, sp),
            (UC_ARM_REG_LR, SENTINEL),
            (UC_ARM_REG_R11, 0),
            (UC_ARM_REG_R0, CONTEXT),
            (UC_ARM_REG_R1, 0x11111111),
            (UC_ARM_REG_R2, 0x22222222),
            (UC_ARM_REG_R3, 0x33333333),
        ):
            uc.reg_write(reg, value)
        uc.emu_start(function, SENTINEL, count=10000)
        return (
            uc.reg_read(UC_ARM_REG_R0),
            uc.reg_read(UC_ARM_REG_LR),
            uc.reg_read(UC_ARM_REG_SP),
        )

    cases = (
        ("FilmMode", filmmode, 0x0221D1B0,
         {1: 0x0000, 2: 0x0B00, 3: 0x0A00}),
        ("Saturation", saturation, 0x0221CAB4,
         {1: 0x8000, 2: 0x8000, 3: 0x8000}),
    )
    for label, hook, original, expected in cases:
        for side in ("still", "movie", "raw"):
            stock_original = run(original, 0, side)
            stock_hook = run(hook, 0, side)
            if stock_original != stock_hook:
                raise SystemExit(
                    f"{label} {side}: extension=0 differs from original: "
                    f"{stock_original} != {stock_hook}")
            for mode, value in expected.items():
                got = run(hook, mode, side)
                if got[0] != value or got[1] != SENTINEL:
                    raise SystemExit(
                        f"{label} {side}: extension={mode} returned {got}, "
                        f"expected r0={value:#x}")
                print(f"{label} {side} extension={mode}: r0={got[0]:#06x} OK")
            print(f"{label} {side} extension=0 replay: r0={stock_hook[0]:#06x} OK")
    print("MakerNote hook instruction tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
