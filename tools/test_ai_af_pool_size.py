#!/usr/bin/env python3
"""Focused Unicorn check of non-tracker AI face-pool size updates.

Covers the regression where a non-empty stock face pool kept an old seed size
while the AI face grew to the next size class.  The same-class stock candidate
must be preserved; a different-class candidate must be replaced.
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

LOG_EMIT = 0x00895A58
STOP = 0x06FFF000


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
    required = ("gfx_ai_af_xt4_inject_pool", "g_ai_valid", "g_ai_req",
                "g_ai_h", "g_ai_cx", "g_ai_cy", "g_ro_seq")
    for name in required:
        if name not in syms:
            raise SystemExit(f"missing symbol {name}")
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x07000000, UC_PROT_ALL)
    for addr, _size, data in segs:
        uc.mem_write(addr, data)
    events = []
    def hook(uc: Uc, address: int, _size: int, _ud: object) -> None:
        if address == LOG_EMIT:
            sp = uc.reg_read(UC_ARM_REG_SP)
            events.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3),
                           struct.unpack("<I", uc.mem_read(sp, 4))[0]))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    uc.hook_add(UC_HOOK_CODE, hook)
    def set_ai_valid(v: int) -> None:
        uc.mem_write(syms["g_ai_valid"], bytes((v,)))
    set_ai_valid(1)
    uc.mem_write(syms["g_ai_req"], struct.pack("<I", 42))
    uc.mem_write(syms["g_ai_h"], struct.pack("<H", 60))   # k=3, 64 px
    uc.mem_write(syms["g_ai_cx"], struct.pack("<h", 100))
    uc.mem_write(syms["g_ai_cy"], struct.pack("<h", 80))
    uc.mem_write(syms["g_ro_seq"], struct.pack("<I", 1))
    pool, work = 0x06010000, 0x06011000
    uc.mem_write(work + 32, struct.pack("<I", 240))
    def call() -> int:
        uc.reg_write(UC_ARM_REG_R0, pool)
        uc.reg_write(UC_ARM_REG_R1, work)
        uc.reg_write(UC_ARM_REG_R2, 42)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, STOP)
        uc.emu_start(syms["gfx_ai_af_xt4_inject_pool"], STOP, timeout=20_000_000)
        return uc.reg_read(UC_ARM_REG_R0)
    # Same class (k=3): preserve the non-empty stock candidate.
    same = bytearray(64)
    same[0] = 1
    struct.pack_into("<I", same, 4, 3)
    same[8:] = bytes(range(8, 64))
    uc.mem_write(pool, bytes(same))
    if call() != 0 or bytes(uc.mem_read(pool, 64)) != bytes(same):
        raise SystemExit("same-class non-empty stock pool was overwritten")
    # Old smaller class (k=2): replace so the face box grows to 64 px.
    stale = bytearray(64)
    stale[0] = 1
    # Only the low byte at offset 4 is the stock scale; leave non-zero upper
    # bytes to prove the comparison ignores stock bookkeeping.
    struct.pack_into("<I", stale, 4, 0x12345602)
    stale[8:] = bytes(range(8, 64))
    set_ai_valid(1)
    uc.mem_write(pool, bytes(stale))
    if call() != 1:
        raise SystemExit("different-class non-empty stock pool was not replaced")
    expected = (1, 3, 240, 68 * 128, 48 * 128)
    got = struct.unpack("<IIIII", uc.mem_read(pool, 20))
    if got != expected:
        raise SystemExit(f"bad replacement values {got}")
    if len(events) != 1 or events[0] != (0xE2, 1, 42, (3 << 16) | 64,
                                         (68 << 16) | 48):
        raise SystemExit(f"unexpected replacement E2 {events}")
    # Empty pool still injects the current AI target.
    set_ai_valid(1)
    uc.mem_write(pool, b"\0" * 64)
    if call() != 1 or struct.unpack("<IIIII", uc.mem_read(pool, 20)) != expected:
        raise SystemExit("empty pool was not filled")
    print("non-tracker face-pool size update test OK "
          "(same-class preserve, different-class replace, empty fill)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
