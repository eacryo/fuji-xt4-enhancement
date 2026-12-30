#!/usr/bin/env python3
"""Unicorn regression for the experimental XT4R staging receiver payload."""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_SP,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_reload_blob  # noqa: E402

PAGE = 0x1000
STACK = 0x30000000
SENTINEL = STACK + 0xF00
STAGE = 0x05000000
WLAN = 0x0394AD84
GS = 0x044E0000
SOCKET = 0x041B5DDC
SET_BLOCKING = 0x041B2F8C
CONNECT = 0x041B3214
GET_ERR = 0x041B34E0
CLOSE = 0x041B3070
WAIT = 0x0089E79C
SEND_ALL = 0x0089DD28
RECV_ALL = 0x0089DDD4


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--elf", type=Path,
                    default=Path("/tmp/xt4-keyless/keyless_stage_recv.elf"))
    args = ap.parse_args()
    with args.elf.open("rb") as stream:
        elf = ELFFile(stream)
        text = elf.get_section_by_name(".text")
        code, base = text.data(), int(text["sh_addr"])
    if base != 0x0452F000 or len(code) > 0x1000:
        raise SystemExit("unexpected payload layout")

    blob = build_reload_blob.pack(b"XT4R staging receiver test\n" * 100)
    assert len(blob) > 64
    header = struct.pack("<IIII", 0x54345458, len(blob), 0, 1)

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mapped: set[int] = set()

    def ensure(addr: int, size: int) -> None:
        for page in range(addr & ~(PAGE - 1), (addr + size + PAGE - 1) & ~(PAGE - 1), PAGE):
            if page not in mapped:
                uc.mem_map(page, PAGE, UC_PROT_ALL)
                mapped.add(page)

    ensure(base, len(code))
    uc.mem_write(base, code)
    ensure(STACK, 0x2000)
    ensure(STAGE, 0x3000)
    ensure(WLAN, 4)
    uc.mem_write(WLAN, struct.pack("<I", 1))
    ensure(GS, 0x100)
    uc.mem_write(GS + 29 * 4, struct.pack("<I", 0x6500A8C0))
    uc.mem_write(GS + 30 * 4, struct.pack("<I", 18765))
    for addr in (SOCKET, SET_BLOCKING, CONNECT, GET_ERR, CLOSE, WAIT, SEND_ALL, RECV_ALL):
        ensure(addr, 4)
        uc.mem_write(addr, struct.pack("<I", 0xE12FFF1E))

    incoming = [header, blob]
    sends: list[bytes] = []

    def hook(uc: Uc, address: int, size: int, _: object) -> None:
        if address == SEND_ALL:
            fd = uc.reg_read(UC_ARM_REG_R0)
            buf = uc.reg_read(UC_ARM_REG_R1)
            length = uc.reg_read(UC_ARM_REG_R2)
            if fd != 0x55:
                raise AssertionError("bad fd")
            sends.append(bytes(uc.mem_read(buf, length)))
            uc.reg_write(UC_ARM_REG_R0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == RECV_ALL:
            fd = uc.reg_read(UC_ARM_REG_R0)
            buf = uc.reg_read(UC_ARM_REG_R1)
            length = uc.reg_read(UC_ARM_REG_R2)
            if fd != 0x55 or not incoming:
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
                return
            chunk = incoming.pop(0)
            if len(chunk) != length:
                raise AssertionError(f"recv length {length}, chunk {len(chunk)}")
            uc.mem_write(buf, chunk)
            uc.reg_write(UC_ARM_REG_R0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address in (SOCKET, SET_BLOCKING, CONNECT, GET_ERR, CLOSE, WAIT):
            if address == SOCKET:
                uc.reg_write(UC_ARM_REG_R0, 0x55)
            elif address in (CONNECT, WAIT):
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.reg_write(UC_ARM_REG_SP, STACK + 0x1000)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    uc.emu_start(base, SENTINEL, count=2_000_000)
    result = uc.reg_read(UC_ARM_REG_R0)
    if result != 0xB00700EE:
        raise AssertionError(f"receiver returned {result:#x}")
    if not sends or struct.unpack("<IIII", sends[0]) != (0x50345458, 0, 0, 1):
        raise AssertionError("bad XT4P request")
    if bytes(uc.mem_read(STAGE, len(blob))) != blob:
        raise AssertionError("staged blob differs")
    print("PASS stage receiver: XT4P request, full blob receive, CRC and marker")
    return 0


if __name__ == "__main__":
    sys.exit(main())
