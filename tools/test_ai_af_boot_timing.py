#!/usr/bin/env python3
"""Offline check of the q27 PMU boot-timing FC/FE events.

Uses an empty-frame call so the adapter emits timing events and returns
without touching the stock AF/eye state.  The RTOS tick reader is stubbed;
the PMU reads execute as ordinary CP15 instructions in Unicorn.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import (
    UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

LOG_EMIT = 0x00895A58
RTOS_TICK = 0x0127EC30
TIMING = 0x0455B000
MARKER = 0x504D5531


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, required=True)
    args = parser.parse_args()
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

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x07000000, UC_PROT_ALL)
    for addr, _size, data in segs:
        uc.mem_write(addr, data)

    events: list[tuple[int, int, int, int, int]] = []
    tick = [69]
    stop = 0x06FFF000

    def hook(uc: Uc, address: int, _size: int, _ud: object) -> None:
        if address == LOG_EMIT:
            sp = uc.reg_read(UC_ARM_REG_SP)
            fifth = struct.unpack("<I", uc.mem_read(sp, 4))[0]
            events.append((uc.reg_read(UC_ARM_REG_R0),
                           uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2),
                           uc.reg_read(UC_ARM_REG_R3), fifth))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == RTOS_TICK:
            uc.mem_write(uc.reg_read(UC_ARM_REG_R0),
                         struct.pack("<I", tick[0]))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.mem_write(LOG_EMIT, struct.pack("<I", 0xE12FFF1E))
    uc.mem_write(RTOS_TICK, struct.pack("<I", 0xE12FFF1E))
    uc.mem_write(TIMING, struct.pack(
        "<11I", 0x42544D31, MARKER, 1000, 2000, 3000, 4, 15, 15,
        15, 0x80000000, 7))

    frame = syms["gfx_ai_af_readonly_frame"]
    for _ in range(3):
        uc.reg_write(UC_ARM_REG_R0, 0)  # empty frame -> early return
        uc.reg_write(UC_ARM_REG_R1, 0)
        uc.reg_write(UC_ARM_REG_R2, 0)
        uc.reg_write(UC_ARM_REG_R3, 0)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(frame, stop, timeout=20_000_000)
        if uc.reg_read(UC_ARM_REG_PC) != stop:
            raise SystemExit("frame did not return to sentinel")
        tick[0] += 61

    if len(events) != 4:
        raise SystemExit(f"expected FA+FB+FC+FE events, got {events}")
    diag, tickdiag, fc, fe = events
    if diag[:4] != (0xFA, 15, 15, 15):
        raise SystemExit(f"unexpected FA diagnostic {diag}")
    if tickdiag[:3] != (0xFB, 7, 69):
        raise SystemExit(f"unexpected FB tick diagnostic {tickdiag}")
    if fc[:4] != (0xFC, MARKER, 1000, 1000):
        raise SystemExit(f"unexpected FC payload {fc}")
    if fe[0] != 0xFE or fe[2] != 61:
        raise SystemExit(f"unexpected FE calibration {fe}")
    print(f"FA={diag}")
    print(f"FB={tickdiag}")
    print(f"FC={fc}")
    print(f"FE={fe}")
    print("q27 PMU boot timing FC/FE event flow OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
