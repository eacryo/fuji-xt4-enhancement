#!/usr/bin/env python3
"""Execute the read-only Slot B keyless diagnostic payload in Unicorn."""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

PAGE = 0x1000
STACK = 0x30000000
SENTINEL = STACK + 0xF00
LOG_EMIT = 0x00895A58
LOG_FLUSH = 0x00895B98


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path,
                        default=Path("/tmp/xt4-keyless/keyless_diag.elf"))
    args = parser.parse_args()
    with args.elf.open("rb") as stream:
        elf = ELFFile(stream)
        text = elf.get_section_by_name(".text")
        data = text.data()
        base = int(text["sh_addr"])
    if base != 0x0452F000 or len(data) > 0x1000:
        raise SystemExit("unexpected payload layout")

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mapped: set[int] = set()

    def map_page(page: int) -> None:
        page &= ~(PAGE - 1)
        if page not in mapped:
            uc.mem_map(page, PAGE, UC_PROT_ALL)
            mapped.add(page)

    map_page(base)
    uc.mem_write(base, data)
    for page in range(STACK, STACK + 0x2000, PAGE):
        map_page(page)
    map_page(0x00895000)
    uc.mem_write(0x00895000, struct.pack("<I", 0xE12FFF1E) * 0x400)

    def put(addr: int, value: int) -> None:
        map_page(addr)
        uc.mem_write(addr, struct.pack("<I", value))

    # Distinct sentinel values make every read observable.
    put(0x00082C1C, 0x00000002)
    put(0x00082C20, 0x11111111)
    put(0x00082C24, 0x22222222)
    put(0x00082C28, 0x33333333)
    for i, val in enumerate((0xA1, 0xB2, 0xC3, 0xD4)):
        put(0x019828C0 + i * 4, val)
    for off, val in ((0x00, 0x101), (0x14, 0x102), (0x28, 0x103), (0x3C, 0x104)):
        put(0x017893B0 + off, val)
    put(0x02D1620C, 0xFFF10000)
    put(0x02D16210, 0xFFF17000)
    put(0x0005B088, 2)
    put(0x01A230A4, 0x55AA55AA)
    put(0x0011CFFC, 0x000A0C01)
    put(0x0011C114, 0x04516C16)

    events: list[tuple[int, int, int, int, int]] = []
    flushed = [False]

    def hook(uc: Uc, address: int, size: int, _: object) -> None:
        if address == LOG_EMIT:
            events.append((uc.reg_read(UC_ARM_REG_R0),
                           uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2),
                           uc.reg_read(UC_ARM_REG_R3),
                           struct.unpack("<I", uc.mem_read(uc.reg_read(UC_ARM_REG_SP), 4))[0]))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == LOG_FLUSH:
            flushed[0] = True
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.reg_write(UC_ARM_REG_SP, STACK + 0x1000)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    # The payload is position-specific and entered directly at its ELF entry.
    uc.emu_start(base, SENTINEL, count=2_000_000)
    result = uc.reg_read(UC_ARM_REG_R0)
    if result != 0xB00700DD:
        raise AssertionError(f"payload returned {result:#x}")
    expected = [
        (0xBC, 0x00000002, 0x11111111, 0x22222222, 0x33333333),
        (0xBD, 0xA1, 0xB2, 0xC3, 0xD4),
        (0xBE, 0x101, 0x102, 0x103, 0x104),
        (0xBF, 0xFFF10000, 0xFFF17000, 2, 0x55AA55AA),
    ]
    if events[:4] != expected or len(events) != 5:
        raise AssertionError(f"unexpected log events: {events}")
    if events[4][0] != 0xC0:
        raise AssertionError(f"missing C0 event: {events[4]}")
    if not flushed[0]:
        raise AssertionError("logger flush was not called")
    print("PASS keyless Diag payload: BC/BD/BE/BF/C0 reads, flush, marker")
    return 0


if __name__ == "__main__":
    sys.exit(main())
