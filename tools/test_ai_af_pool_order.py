#!/usr/bin/env python3
"""Check that face-only builds seed the pool before stock pool_read().

Regression: the non-tracker eye_result wrapper used to call stock pool_read()
first and overwrite the pool afterwards, so the published box kept the stock
size while E2 already reported the new AI size class.  The wrapper must call
gfx_ai_af_xt4_inject_pool() first; when it injects, the pool passed into
stock pool_read() must already contain the AI candidate.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

POOL_READ = 0x024CC948
LOG_EMIT = 0x00895A58
STOP = 0x06FFF000
POOL = 0x06010000
WORK = 0x06011000


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--elf", type=Path, required=True)
    args = ap.parse_args()
    raw = args.elf.read_bytes()
    with args.elf.open("rb") as f:
        elf = ELFFile(f)
        syms = {s.name: int(s["st_value"])
                for s in elf.get_section_by_name(".symtab").iter_symbols()
                if s.name}
        segs = [(int(s["p_vaddr"]), int(s["p_filesz"]),
                 raw[int(s["p_offset"]):int(s["p_offset"]) + int(s["p_filesz"])])
                for s in elf.iter_segments()
                if s["p_type"] == "PT_LOAD" and int(s["p_filesz"])]
    for name in ("gfx_af3_native_eye_result", "gfx_af3_runtime",
                 "gfx_ai_af_xt4_inject_pool", "g_ai_valid", "g_ai_req",
                 "g_ai_h", "g_ai_cx", "g_ai_cy", "g_ro_seq"):
        if name not in syms:
            raise SystemExit(f"missing symbol {name}")

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x07000000, UC_PROT_ALL)
    for addr, _size, data in segs:
        uc.mem_write(addr, data)
    # Stub stock pool_read: record what it sees, then return immediately.
    uc.mem_write(POOL_READ, struct.pack("<I", 0xE12FFF1E))  # bx lr

    order: list[str] = []
    seen_pool: dict[str, tuple[int, int, int, int, int]] = {}
    events: list[tuple[int, int, int, int, int]] = []
    # ARM ELF marks Thumb entry points with bit 0; Unicorn reports the
    # actual instruction address without it.
    inject = syms["gfx_ai_af_xt4_inject_pool"] & ~1

    def hook(uc: Uc, address: int, size: int, _ud) -> None:
        if address == inject:
            order.append("inject")
        elif address == POOL_READ:
            order.append("pool_read")
            seen_pool["state"] = (
                struct.unpack("<I", uc.mem_read(POOL, 4))[0],
                uc.mem_read(POOL + 4, 1)[0],
                struct.unpack("<I", uc.mem_read(POOL + 8, 4))[0],
                struct.unpack("<I", uc.mem_read(POOL + 12, 4))[0],
                struct.unpack("<I", uc.mem_read(POOL + 16, 4))[0],
            )
        elif address == LOG_EMIT:
            sp = uc.reg_read(UC_ARM_REG_SP)
            fifth = struct.unpack("<I", uc.mem_read(sp, 4))[0]
            events.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3),
                           fifth))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)

    # AI state: face h=60 (-> k=3, 64 px), center (100,80), request 42.
    uc.mem_write(POOL, b"\x00" * 0x1b8)
    uc.mem_write(WORK + 32, struct.pack("<I", 240))  # work[8] = quality
    uc.mem_write(syms["g_ai_valid"], b"\x01")
    uc.mem_write(syms["g_ai_req"], struct.pack("<I", 42))
    uc.mem_write(syms["g_ai_h"], struct.pack("<H", 60))
    uc.mem_write(syms["g_ai_cx"], struct.pack("<h", 100))
    uc.mem_write(syms["g_ai_cy"], struct.pack("<h", 80))
    uc.mem_write(syms["g_ro_seq"], struct.pack("<I", 1))
    uc.mem_write(syms["gfx_af3_runtime"] + 0x124, struct.pack("<I", 42))

    uc.reg_write(UC_ARM_REG_R0, POOL)
    uc.reg_write(UC_ARM_REG_R1, WORK)
    uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
    uc.reg_write(UC_ARM_REG_LR, STOP)
    uc.emu_start(syms["gfx_af3_native_eye_result"], STOP, timeout=30_000_000)

    if order != ["inject", "pool_read"]:
        raise SystemExit(f"wrong call order: {order}")
    observed = seen_pool.get("state")
    # Pool stores the top-left corner: center (100,80) minus k=3 size 64/2.
    expected = (1, 3, 240, (100 - 32) * 128, (80 - 32) * 128)
    if observed != expected:
        raise SystemExit(f"pool_read saw {observed}, expected AI candidate {expected}")
    if len(events) != 1 or events[0][0] != 0xE2:
        raise SystemExit(f"expected one E2 event before pool_read, got {events}")
    if events[0][2] != 42 or events[0][3] != ((3 << 16) | 64):
        raise SystemExit(f"bad E2 event {events[0]}")
    print("face-only pool order test OK: inject -> pool_read (pool already AI seed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
