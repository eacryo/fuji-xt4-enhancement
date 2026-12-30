#!/usr/bin/env python3
"""Unicorn regression for the experimental XT4W remote LUT writer payload."""
from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_SP,
)

PAGE = 0x1000
STACK = 0x30000000
SENTINEL = STACK + 0xF00
WLAN = 0x0394AD84
GS = 0x044E0000
CARD_LOCK = 0x00897F78
SOCKET = 0x041B5DDC
SET_BLOCKING = 0x041B2F8C
CONNECT = 0x041B3214
GET_ERR = 0x041B34E0
CLOSE = 0x041B3070
WAIT = 0x0089E79C
SEND_ALL = 0x0089DD28
RECV_ALL = 0x0089DDD4
SYNC_OPEN = 0x0127A55C
SYNC_CLOSE = 0x0127A658
SYNC_WRITE = 0x0127A728
SYNC_SEEK = 0x0127A78C
SLEEP_MS = 0x0004DDEC
HANDLE = 0x200


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--elf", type=Path,
                    default=Path("/tmp/xt4-keyless/keyless_lut_write.elf"))
    args = ap.parse_args()
    with args.elf.open("rb") as stream:
        elf = ELFFile(stream)
        text = elf.get_section_by_name(".text")
        code, base = text.data(), int(text["sh_addr"])
    if base != 0x0452F000 or len(code) > 0x2000:
        raise SystemExit("unexpected payload layout")

    lut = bytes(range(256)) * 16  # 4096-byte synthetic LUT
    header = struct.pack("<IIII", 0x57345458, len(lut),
                         zlib.crc32(lut) & 0xFFFFFFFF, 1)
    incoming = [header] + [lut[i:i + 512] for i in range(0, len(lut), 512)]

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mapped: set[int] = set()

    def ensure(addr: int, size: int) -> None:
        for page in range(addr & ~(PAGE - 1),
                          (addr + size + PAGE - 1) & ~(PAGE - 1), PAGE):
            if page not in mapped:
                uc.mem_map(page, PAGE, UC_PROT_ALL)
                mapped.add(page)

    ensure(base, len(code))
    uc.mem_write(base, code)
    ensure(STACK, 0x2000)
    ensure(WLAN, 4)
    uc.mem_write(WLAN, struct.pack("<I", 1))
    ensure(GS, 0x100)
    uc.mem_write(GS + 29 * 4, struct.pack("<I", 0x6500A8C0))
    uc.mem_write(GS + 30 * 4, struct.pack("<I", 18765))
    ensure(CARD_LOCK, 4)
    uc.mem_write(CARD_LOCK, struct.pack("<I", 0))
    ensure(0x0127A000, 0x1000)
    for addr in (SOCKET, SET_BLOCKING, CONNECT, GET_ERR, CLOSE, WAIT,
                 SEND_ALL, RECV_ALL, SYNC_OPEN, SYNC_CLOSE, SYNC_WRITE,
                 SYNC_SEEK, SLEEP_MS):
        ensure(addr, 4)
        uc.mem_write(addr, struct.pack("<I", 0xE12FFF1E))

    sends: list[bytes] = []
    written = bytearray()
    opens: list[tuple[str, int]] = []

    def hook(uc: Uc, address: int, size: int, _: object) -> None:
        if address == SEND_ALL:
            fd = uc.reg_read(UC_ARM_REG_R0)
            buf = uc.reg_read(UC_ARM_REG_R1)
            length = uc.reg_read(UC_ARM_REG_R2)
            if fd != 0x55:
                raise AssertionError("bad fd")
            sends.append(bytes(uc.mem_read(buf, length)))
            uc.reg_write(UC_ARM_REG_R0, 1)
        elif address == RECV_ALL:
            fd = uc.reg_read(UC_ARM_REG_R0)
            buf = uc.reg_read(UC_ARM_REG_R1)
            length = uc.reg_read(UC_ARM_REG_R2)
            if fd != 0x55 or not incoming:
                uc.reg_write(UC_ARM_REG_R0, 0)
            else:
                chunk = incoming.pop(0)
                if len(chunk) != length:
                    raise AssertionError(f"recv length {length}, chunk {len(chunk)}")
                uc.mem_write(buf, chunk)
                uc.reg_write(UC_ARM_REG_R0, 1)
        elif address == SYNC_OPEN:
            ptr = uc.reg_read(UC_ARM_REG_R0)
            mode = uc.reg_read(UC_ARM_REG_R1)
            raw = bytes(uc.mem_read(ptr, 16))
            path = raw.split(b"\0", 1)[0].decode()
            opens.append((path, mode))
            uc.reg_write(UC_ARM_REG_R0, HANDLE if path == r"A:\LUT.CUB" and mode == 1 else 0)
        elif address == SYNC_SEEK:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif address == SYNC_WRITE:
            count = uc.reg_read(UC_ARM_REG_R1)
            ptr = uc.reg_read(UC_ARM_REG_R2)
            written.extend(bytes(uc.mem_read(ptr, count)))
            uc.reg_write(UC_ARM_REG_R0, count)
        elif address == SYNC_CLOSE:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif address in (SOCKET, SET_BLOCKING, CONNECT, GET_ERR, CLOSE, WAIT,
                         SLEEP_MS):
            uc.reg_write(UC_ARM_REG_R0, 0x55 if address == SOCKET else 0)
        else:
            return
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    uc.reg_write(UC_ARM_REG_SP, STACK + 0x1000)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    uc.emu_start(base, SENTINEL, count=5_000_000)
    result = uc.reg_read(UC_ARM_REG_R0)
    if result != 0xB00700F0:
        raise AssertionError(f"writer returned {result:#x}")
    if not sends or struct.unpack("<IIII", sends[0]) != (0x57345458, 0, 0, 1):
        raise AssertionError("bad XT4W request")
    if len(sends) != 2 or struct.unpack("<I", sends[-1])[0] != 0:
        raise AssertionError(f"unexpected status sends: {sends[1:]}")
    if bytes(written) != lut:
        raise AssertionError("written LUT differs")
    if opens != [(r"A:\LUT.CUB", 1)]:
        raise AssertionError(f"unexpected open calls: {opens}")
    if struct.unpack("<I", uc.mem_read(CARD_LOCK, 4))[0] != 0:
        raise AssertionError("card lock not released")
    print("PASS LUT writer: XT4W request, full LUT receive, FileX write, CRC and marker")
    return 0


if __name__ == "__main__":
    sys.exit(main())
