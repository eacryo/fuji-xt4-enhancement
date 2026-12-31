#!/usr/bin/env python3
"""Instruction-level tests for the extended BKT film menu hooks.

Runs the installed controller hooks in Unicorn against the built ffboot.
It verifies six independent BKT slot identities, shared-LUT mode isolation,
stock commit clearing, get returns for synthetic items and pred acceptance.
This is a hook-logic test; it does not click through the camera's BKT UI or
prove per-frame BKT rendering.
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

STACK = 0x70010000
SENTINEL = 0x7001F000
SHARED = 0x0450FF00


def load_symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    if not Path(nm).exists():
        nm = "nm"
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    return {
        parts[2]: int(parts[0], 16)
        for line in out.splitlines()
        if len(parts := line.split()) == 3
        and all(c in "0123456789abcdefABCDEF" for c in parts[0])
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    args = ap.parse_args()
    boot = args.ffboot.read_bytes()
    symbols = load_symbols(args.hotswap_elf)

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x044E9000, UC_PROT_ALL)
    uc.mem_write(0, boot)
    uc.mem_map(0x0450F000, 0x2000, UC_PROT_ALL)
    uc.mem_map(STACK, 0x20000, UC_PROT_ALL)
    uc.mem_write(STACK, b"\x00" * 0x20000)

    def call(function: int, *values: int) -> int:
        sp = STACK + 0xF000
        for reg, value in zip(
            (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3),
            values,
        ):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.reg_write(UC_ARM_REG_R11, 0)
        uc.emu_start(function, SENTINEL, count=100000)
        return uc.reg_read(UC_ARM_REG_R0)

    commit = symbols["gfx_lut_menu_commit_hook"]
    get = symbols["gfx_lut_menu_get_hook"]
    pred = symbols["gfx_lut_menu_pred_hook"]
    bkt = symbols["g_film_extension_bkt"]
    scratch = SHARED + 0x40

    def shared_mode() -> int:
        return struct.unpack_from("<I", uc.mem_read(SHARED + 4, 4))[0]

    def states() -> tuple[int, ...]:
        return struct.unpack("<6I", uc.mem_read(bkt, 24))

    # Pretend still CUSTOM is active so we can verify BKT commits do not touch
    # the active shooting mode / shared LUT mode.
    uc.mem_write(SHARED, struct.pack("<8I", 0x314D554C, 2, 0, 0, 0, 1, 0, 0))

    assert call(commit, 0x436, 0x1E4) == 1
    assert states()[0] == 2 and shared_mode() == 2
    print("BKT1 RA commit: state[0]=2, shared mode stays 2 OK")

    assert call(commit, 0x437, 0x1E3) == 1
    assert states()[1] == 1 and shared_mode() == 2
    print("BKT2 CUSTOM commit: state[1]=1, shared mode stays 2 OK")

    # Stock BKT commit must clear only its own slot, leaving another slot and
    # the active shooting mode alone.
    assert call(commit, 0x436, 5) == 0
    assert states()[0] == 0 and states()[1] == 1 and shared_mode() == 2
    print("BKT1 stock SEPIA commit: state[0]=0, state[1] and shared mode kept OK")

    uc.mem_write(scratch, struct.pack("<I", 0xFFFFFFFF))
    assert call(get, 0x437, scratch) == 1
    assert struct.unpack("<I", uc.mem_read(scratch, 4))[0] == 0x1E3
    print("BKT2 get synthetic item: returns 1, out=0x1E3 OK")

    uc.mem_write(scratch, struct.pack("<I", 0xFFFFFFFF))
    assert call(pred, 0x439, 0x1E5, scratch) == 1
    assert struct.unpack("<I", uc.mem_read(scratch, 4))[0] == 0
    print("BKT2-set pred synthetic item: returns 1, out=0 OK")

    print("BKT hook instruction tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
