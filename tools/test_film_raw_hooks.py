#!/usr/bin/env python3
"""Instruction-level tests for the in-camera RAW film hook plumbing.

Exercises the installed RAW commit wrapper at 0x020375D4 and the menu
get/pred hooks with group 0x677 in Unicorn.  The wrapper commits legal PROVIA
base parameters through the original function while recording the requested
extension in g_film_extension_raw.  This proves selector plumbing only; it
does not exercise the RAW rendering/LUT route or a real camera conversion.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R11,
    UC_ARM_REG_SP,
)

STACK = 0x70010000
SENTINEL = 0x7001F000
SHARED = 0x0450FF00
RAW_STATE = 0x01B9DFB4
RAW_COMMIT = 0x020375D4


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
        for reg, value in zip(
            (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3),
            values,
        ):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, STACK + 0xF000)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.reg_write(UC_ARM_REG_R11, 0)
        uc.emu_start(function, SENTINEL, count=200000)
        return uc.reg_read(UC_ARM_REG_R0)

    ext_addr = symbols["g_film_extension_raw"]
    get = symbols["gfx_lut_menu_get_hook"]
    pred = symbols["gfx_lut_menu_pred_hook"]
    branch = symbols["gfx_film_virtual_branch_entry"]
    wrapper = symbols["gfx_film_raw_engine_wrap"]
    depth_addr = symbols["g_raw_engine_depth"]
    active_ext_addr = symbols["g_film_active_extension"]
    scratch = SHARED + 0x40

    def raw_extension() -> int:
        return struct.unpack("<I", uc.mem_read(ext_addr, 4))[0]

    def raw_state(field: int) -> int:
        return uc.mem_read(RAW_STATE + field, 1)[0]

    def set_mono_state() -> None:
        uc.mem_write(RAW_STATE + 0x20, bytes([10]))
        uc.mem_write(RAW_STATE + 0x09, bytes([9]))

    uc.mem_write(SHARED, struct.pack("<8I", 0x314D554C, 2, 0, 0, 0, 1, 0, 0))
    for item, want in ((0x1E3, 1), (0x1E4, 2), (0x1E5, 3)):
        set_mono_state()
        call(RAW_COMMIT, 0x677, item)
        assert raw_extension() == want, (item, raw_extension())
        assert raw_state(0x20) == 0 and raw_state(0x09) == 0
        assert struct.unpack_from("<I", uc.mem_read(SHARED + 4, 4))[0] == 2
        uc.mem_write(scratch, struct.pack("<I", 0xFFFFFFFF))
        assert call(get, 0x677, scratch) == 1
        assert struct.unpack("<I", uc.mem_read(scratch, 4))[0] == item
        print(f"RAW synthetic item {item:#x}: extension={want}, base state cleared, "
              f"get returns {item:#x} OK")

    set_mono_state()
    call(RAW_COMMIT, 0x677, 13)
    assert raw_extension() == 0
    assert raw_state(0x20) == 10 and raw_state(0x09) == 0
    print("RAW stock MONO item 13: extension cleared, stock mono state restored OK")

    uc.mem_write(scratch, struct.pack("<I", 0xFFFFFFFF))
    assert call(pred, 0x677, 0x1E4, scratch) == 1
    assert struct.unpack("<I", uc.mem_read(scratch, 4))[0] == 0
    print("RAW pred synthetic item: accepted OK")

    # Exercise the RAW branch of the class producer directly.  The original
    # helper tail at 0x02098bb0 expects the caller's r11 frame chain.
    ctx = STACK + 0x10000
    frame = STACK + 0xE800
    uc.mem_write(ctx, b"\x00" * 0x100)
    uc.mem_write(frame, struct.pack("<I", 0))
    uc.mem_write(SHARED + 4, struct.pack("<I", 2))
    for raw_ext, class_value, marker in ((1, 5, 0), (2, 10, 2), (3, 10, 1)):
        uc.mem_write(ext_addr, struct.pack("<I", raw_ext))
        uc.mem_write(depth_addr, struct.pack("<I", 1))
        uc.reg_write(UC_ARM_REG_R0, ctx + 0x5A)
        uc.reg_write(UC_ARM_REG_R1, 0)
        uc.reg_write(UC_ARM_REG_R2, 0)
        uc.reg_write(UC_ARM_REG_R3, 1)
        uc.reg_write(UC_ARM_REG_SP, STACK + 0xF000)
        uc.reg_write(UC_ARM_REG_R11, frame)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(branch, SENTINEL, count=10000)
        got_class = uc.mem_read(ctx + 0x5A, 1)[0]
        got_marker = uc.mem_read(ctx + 0x75, 1)[0]
        assert (got_class, got_marker) == (class_value, marker), (
            raw_ext, got_class, got_marker)
        assert struct.unpack("<I", uc.mem_read(active_ext_addr, 4))[0] == raw_ext
        assert struct.unpack("<I", uc.mem_read(SHARED + 4, 4))[0] == 2
        print(f"RAW class branch ext={raw_ext}: class={class_value}, "
              f"marker={marker}, active extension recorded, shared mode untouched OK")
    uc.mem_write(depth_addr, struct.pack("<I", 0))

    # Execute the RAW engine wrapper through its real six-stack-argument ABI
    # path.  Replace the stock engine with a one-instruction return stub and
    # capture the register/stack state it receives.
    seen: dict[str, object] = {}
    original_engine = 0x021A27C8
    uc.mem_write(original_engine, struct.pack("<I", 0xE12FFF1E))

    def engine_hook(uc_handle, address, size, user_data):
        if address != original_engine:
            return
        seen["regs"] = [
            uc_handle.reg_read(UC_ARM_REG_R0),
            uc_handle.reg_read(UC_ARM_REG_R1),
            uc_handle.reg_read(UC_ARM_REG_R2),
            uc_handle.reg_read(UC_ARM_REG_R3),
        ]
        seen["sp"] = uc_handle.reg_read(UC_ARM_REG_SP)
        seen["args"] = list(struct.unpack(
            "<6I", uc_handle.mem_read(seen["sp"], 24)))
        seen["depth"] = struct.unpack(
            "<I", uc_handle.mem_read(depth_addr, 4))[0]

    uc.hook_add(UC_HOOK_CODE, engine_hook, begin=original_engine,
                end=original_engine)
    original_sp = STACK + 0xF000
    incoming_args = [0x11111111, 0x22222222, 0x33333333,
                     0x44444444, 0x55555555, 0x66666666]
    uc.mem_write(original_sp, struct.pack("<6I", *incoming_args))
    for reg, value in (
        (UC_ARM_REG_R0, 0xA0), (UC_ARM_REG_R1, 0xA1),
        (UC_ARM_REG_R2, 0xA2), (UC_ARM_REG_R3, 0xA3),
        (UC_ARM_REG_R4, 0x4444), (UC_ARM_REG_R5, 0x5555),
        (UC_ARM_REG_R6, 0x6666), (UC_ARM_REG_R11, 0x7777),
        (UC_ARM_REG_SP, original_sp), (UC_ARM_REG_LR, SENTINEL),
    ):
        uc.reg_write(reg, value)
    uc.emu_start(wrapper, SENTINEL, count=10000)
    assert seen.get("regs") == [0xA0, 0xA1, 0xA2, 0xA3]
    assert seen.get("args") == incoming_args
    assert seen.get("sp") == original_sp - 40
    assert seen.get("depth") == 1
    assert uc.reg_read(UC_ARM_REG_R0) == 0xA0
    assert uc.reg_read(UC_ARM_REG_R4) == 0x4444
    assert uc.reg_read(UC_ARM_REG_R5) == 0x5555
    assert uc.reg_read(UC_ARM_REG_R6) == 0x6666
    assert uc.reg_read(UC_ARM_REG_R11) == 0x7777
    assert uc.reg_read(UC_ARM_REG_SP) == original_sp
    assert struct.unpack("<I", uc.mem_read(depth_addr, 4))[0] == 0
    print("RAW engine wrapper ABI: six stack args, r4-r6/r11, SP, LR, "
          "return value and depth restored OK")
    print("RAW hook instruction tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
