#!/usr/bin/env python3
"""Unicorn test for the XP4 ffinit LZ4 boot stage and container wrapper."""
from __future__ import annotations

import argparse
import struct
import zlib
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_SP,
)

FFINIT_BASE = 0xFFF10000
FFINIT_SIZE = 0xA868
STAGE_OFFSET = 0x3438
STAGE_RUNTIME = FFINIT_BASE + STAGE_OFFSET
DECOMP_RUNTIME = FFINIT_BASE + 0x3500
ENTRY_POINTER_OFFSET = 0x337C
BL_OFFSET = 0x3388
SIZE_BRANCH_OFFSET = 0x421C
CONFIG_OFFSET = 0x4780
SCRATCH = 0x05000000
STACK = 0x7001E000
SENTINEL = 0x7001F000
WORKSPACE = 0x04340000


def test_ffinit_load_acceptance(ffinit: bytes, payload_len: int) -> None:
    """Run ffinit_load with fake FileX mount/open/read and a 70.5 MB file."""
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0x00000000, 0x07000000, UC_PROT_ALL)
    uc.mem_map(FFINIT_BASE, 0x10000, UC_PROT_ALL)
    uc.mem_map(0x70000000, 0x20000, UC_PROT_ALL)
    stubs = (0x70010000, 0x70010004, 0x70010008, 0x7001000C)
    for stub in stubs:
        uc.mem_write(stub, struct.pack("<I", 0xE12FFF1E))  # bx lr
    patched = bytearray(ffinit)
    config = list(struct.unpack_from("<9I", patched, CONFIG_OFFSET))
    config[4:8] = stubs[:4]
    struct.pack_into("<9I", patched, CONFIG_OFFSET, *config)
    uc.mem_write(FFINIT_BASE, bytes(patched))
    # The simulated on-card file keeps the 70.5 MB length; the open metadata
    # reports that length even though ffinit requests the compact payload.
    uc.mem_write(WORKSPACE + 0x250, struct.pack("<Q", 0x0433D000))
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    calls = {"mount": 0, "open": 0, "read": 0, "read_args": None}

    def hook(uc: Uc, address: int, size: int, user_data) -> None:
        if address == stubs[0]:
            calls["mount"] += 1
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif address == stubs[1]:
            calls["open"] += 1
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif address == stubs[2]:
            calls["read"] += 1
            r1 = uc.reg_read(UC_ARM_REG_R1)
            r2 = uc.reg_read(UC_ARM_REG_R2)
            calls["read_args"] = (r1, r2)
            uc.mem_write(WORKSPACE + 0x290, struct.pack("<I", r2))
            uc.reg_write(UC_ARM_REG_R0, 0)

    uc.hook_add(UC_HOOK_CODE, hook)
    stop = FFINIT_BASE + 0x4274
    uc.emu_start(FFINIT_BASE + 0x4198, stop, count=100000)
    if uc.reg_read(UC_ARM_REG_PC) != stop:
        raise SystemExit("ffinit_load did not reach the read-return point")
    if calls != {"mount": 1, "open": 1, "read": 1,
                 "read_args": (SCRATCH, payload_len)}:
        raise SystemExit(f"unexpected ffinit_load call trace: {calls}")
    print("ffinit_load accepts 70.5 MB card file but requests 16.14 MB payload OK")


def run_stage(ffinit: bytes, container: bytes) -> tuple[bytes, int]:
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0x00000000, 0x07000000, UC_PROT_ALL)
    uc.mem_map(FFINIT_BASE, 0x10000, UC_PROT_ALL)
    uc.mem_map(0x70000000, 0x20000, UC_PROT_ALL)
    uc.mem_write(FFINIT_BASE, ffinit)
    uc.mem_write(SCRATCH, container)
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    uc.emu_start(DECOMP_RUNTIME, SENTINEL, count=2_000_000_000)
    pc = uc.reg_read(UC_ARM_REG_PC)
    image = bytes(uc.mem_read(0, 0x0433D000))
    return image, pc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-ffboot", type=Path, required=True)
    parser.add_argument("--ffinit", type=Path, required=True)
    parser.add_argument("--boot-ffboot", type=Path, required=True)
    args = parser.parse_args()

    raw = args.raw_ffboot.read_bytes()
    ffinit = args.ffinit.read_bytes()
    on_card = args.boot_ffboot.read_bytes()
    if len(ffinit) != FFINIT_SIZE:
        raise SystemExit("unexpected ffinit length")
    if len(on_card) != len(raw):
        raise SystemExit("on-card ffboot length changed")
    payload_addr, payload_len, payload_crc, workspace = struct.unpack_from(
        "<4I", ffinit, CONFIG_OFFSET
    )
    if payload_addr != SCRATCH:
        raise SystemExit(f"unexpected payload address {payload_addr:#x}")
    if workspace != 0x04340000:
        raise SystemExit(f"unexpected workspace {workspace:#x}")
    if struct.unpack_from("<I", ffinit, SIZE_BRANCH_OFFSET)[0] != 0xEA000001:
        raise SystemExit("file-size equality check was not bypassed")
    if struct.unpack_from("<H", ffinit, BL_OFFSET + 2)[0] != 0xEB00:
        raise SystemExit("stage BL patch is missing")
    delta = struct.unpack_from("<I", ffinit, BL_OFFSET)[0] & 0xFFFFFF
    if delta & 0x800000:
        delta -= 0x1000000
    target = FFINIT_BASE + BL_OFFSET + 8 + (delta << 2)
    if target != DECOMP_RUNTIME:
        raise SystemExit(f"stage BL points at {target:#x}")
    if struct.unpack_from("<I", ffinit, ENTRY_POINTER_OFFSET)[0] != STAGE_RUNTIME:
        raise SystemExit("fast-read entry hook does not point at timing entry")
    decomp_offset = STAGE_OFFSET + (DECOMP_RUNTIME - STAGE_RUNTIME)
    if struct.unpack_from("<I", ffinit, decomp_offset)[0] != 0xE92D4FF0:
        raise SystemExit("decompressor entry prologue mismatch")
    stage_path = args.ffinit.parent / "xt4_boot_stage.bin"
    if stage_path.exists():
        stage_data = stage_path.read_bytes()
        stage_size = len(stage_data)
        if stage_size == 0 or stage_size > 0x3F00 - STAGE_OFFSET:
            raise SystemExit("unexpected compiled stage size")
        if ffinit[STAGE_OFFSET:STAGE_OFFSET + stage_size] != stage_data:
            raise SystemExit("ffinit does not contain the compiled stage")
        if any(ffinit[STAGE_OFFSET + stage_size:0x3F00]):
            raise SystemExit("unexpected nonzero bytes after stage")
    container = on_card[:payload_len]
    if zlib.crc32(container) & 0xFFFFFFFF != payload_crc:
        raise SystemExit("configured payload CRC mismatch")
    if container[:4] != b"XT4Z":
        raise SystemExit("container magic mismatch")
    test_ffinit_load_acceptance(ffinit, payload_len)

    # The separate timing entry must preserve registers, write its record at
    # 0x044D0000 and continue at the original ffinit_load address.
    timing_uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    timing_uc.mem_map(FFINIT_BASE, 0x10000, UC_PROT_ALL)
    timing_uc.mem_map(0x045F0000, 0x1000, UC_PROT_ALL)
    timing_uc.mem_map(0x70000000, 0x20000, UC_PROT_ALL)
    timing_uc.mem_write(FFINIT_BASE, ffinit)
    timing_uc.reg_write(UC_ARM_REG_SP, STACK)
    timing_uc.reg_write(UC_ARM_REG_R0, 0x11111111)
    timing_uc.emu_start(STAGE_RUNTIME, FFINIT_BASE + 0x4198, count=10000)
    timing = timing_uc.mem_read(0x045F0000, 36)
    if struct.unpack_from("<I", timing, 0)[0] != 0x42544D31:
        raise SystemExit("timing entry did not publish its record")
    if timing_uc.reg_read(UC_ARM_REG_R0) != 0x11111111:
        raise SystemExit("timing entry did not preserve r0")
    print("fast-read timing entry handoff OK")

    image, pc = run_stage(ffinit, container)
    if pc != SENTINEL:
        raise SystemExit(f"stage halted/failed at {pc:#x}")
    if image != raw:
        raise SystemExit("stage reconstructed image differs from raw ffboot")
    print(f"ffinit LZ4 stage OK: {payload_len:,} compressed bytes -> {len(raw):,} raw bytes")

    # A corrupt header must fail closed in the WFI halt path, not return.
    bad = bytearray(container)
    bad[0] ^= 0xFF
    _, pc = run_stage(ffinit, bytes(bad))
    if pc == SENTINEL:
        raise SystemExit("corrupt container unexpectedly returned success")
    print(f"corrupt header fails closed (PC {pc:#x}) OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
