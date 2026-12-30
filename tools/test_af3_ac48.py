#!/usr/bin/env python3
"""Offline Unicorn regression for the X-T4 A/C-48 classifier threshold patch.

The X-T4 2.12 detector initializer uses P/A/B/C classifier descriptors at
0x026a3b14/0x026a3a00/0x026a3aa0/0x026a3a40.  With GFX_AF3_AC48 the AF init
patches only the A and C threshold arrays (10 arrays total), leaving P/B data
untouched.  This test executes gfx_af3_native_init() in Unicorn, stubs the
displaced stock init, and checks the exact array transformation, idempotence,
and the unknown-model refusal path.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_SP

PAGE = 0x1000
STACK_BASE = 0x30000000
STACK_SIZE = 0x20000
STACK_TOP = STACK_BASE + STACK_SIZE - 0x100
SENTINEL = STACK_BASE + STACK_SIZE - 0x40
STOCK_INIT = 0x024CB33C

A_ADDR = 0x026A3A00
C_ADDR = 0x026A3A40
A_SIZES = (1056, 376, 1112, 387)
A_PTRS = (0xB63020, 0xB64110, 0xB63860, 0xB64400)
C_SIZES = (690, 379, 700, 373, 692, 388)
C_PTRS = (0xBCF6D0, 0xBD01C0, 0xBCFC40, 0xBD04C0, 0xBD0AC0, 0xBD07B0)
FIRST_SIGNED = (-77, -116, -94, -111, -86, -107, -91, -114, -112, -112)


def page_down(v: int) -> int:
    return v & ~(PAGE - 1)


def page_up(v: int) -> int:
    return (v + PAGE - 1) & ~(PAGE - 1)


def signed12(value: int) -> int:
    return value - 4096 if value >= 2048 else value


def encode12(value: int) -> int:
    return value + 4096 if value < 0 else value


def expected_after(value: int) -> int:
    return max(-2048, value - 48) if value > -2048 else -2048


class Firmware:
    def __init__(self, path: Path) -> None:
        with path.open("rb") as stream:
            elf = ELFFile(stream)
            self.segments = []
            for segment in elf.iter_segments():
                if segment["p_type"] != "PT_LOAD":
                    continue
                vaddr = int(segment["p_vaddr"])
                memsz = int(segment["p_memsz"])
                filesz = int(segment["p_filesz"])
                data = bytes(segment.data()[:filesz]) if filesz else b""
                if memsz:
                    self.segments.append((vaddr, memsz, data))
            symtab = elf.get_section_by_name(".symtab")
            if symtab is None:
                raise SystemExit(f"{path}: no .symtab (need an unstripped af3.elf)")
            symbols = {s.name: int(s["st_value"]) for s in symtab.iter_symbols() if s.name}
        if "gfx_af3_native_init" not in symbols:
            raise SystemExit(f"{path}: missing gfx_af3_native_init")
        self.init = symbols["gfx_af3_native_init"]

    def map_into(self, uc: Uc) -> None:
        mapped: set[int] = set()

        def ensure(start: int, size: int) -> None:
            for page in range(page_down(start), page_up(start + size), PAGE):
                if page not in mapped:
                    uc.mem_map(page, PAGE, UC_PROT_ALL)
                    mapped.add(page)

        for vaddr, memsz, data in self.segments:
            ensure(vaddr, memsz)
            if data:
                uc.mem_write(vaddr, data)
        ensure(STACK_BASE, STACK_SIZE)
        ensure(STOCK_INIT, PAGE)
        ensure(page_down(A_ADDR), PAGE)
        ensure(0xB63000, 0x2000)
        ensure(0xBCF000, 0x3000)
        ensure(0xB40000, PAGE)
        # The displaced stock init is replaced by a return stub.
        uc.mem_write(STOCK_INIT, struct.pack("<2I", 0xE3A00000, 0xE12FFF1E))


def make_thresholds(unknown: bool) -> tuple[dict[int, bytes], dict[int, bytes]]:
    before: dict[int, bytes] = {}
    expected: dict[int, bytes] = {}
    index = 0
    for sizes, ptrs in ((A_SIZES, A_PTRS), (C_SIZES, C_PTRS)):
        for size, ptr in zip(sizes, ptrs):
            vals = []
            for i in range(size):
                if i == 0:
                    value = FIRST_SIGNED[index]
                else:
                    # Deterministic mix covering negative, zero and positive
                    # signed-12 values and the -2048 clamp boundary.
                    value = ((i * 73 + 19) % 4096) - 2048
                if i == 0 and unknown:
                    value = 0
                vals.append(encode12(value))
            raw = struct.pack(f"<{size}H", *vals)
            before[ptr] = raw
            out = []
            for value in vals:
                v = signed12(value)
                if unknown:
                    out.append(encode12(v))
                else:
                    out.append(encode12(expected_after(v)))
            expected[ptr] = struct.pack(f"<{size}H", *out)
            index += 1
    return before, expected


def write_descriptors(uc: Uc) -> None:
    for addr, groups, ptrs in ((A_ADDR, 4, A_PTRS), (C_ADDR, 6, C_PTRS)):
        head = bytearray(groups * 4 + 3 * groups * 4)
        struct.pack_into("<" + "H" * groups, head, 0, *(
            A_SIZES if addr == A_ADDR else C_SIZES))
        # threshold pointer group (group 2) starts at address + groups*12
        struct.pack_into("<" + "I" * groups, head, groups * 12, *ptrs)
        uc.mem_write(addr, bytes(head))


def run_case(fw: Firmware, name: str, *, unknown: bool = False) -> None:
    before, expected = make_thresholds(unknown)
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    fw.map_into(uc)
    write_descriptors(uc)
    for ptr, raw in before.items():
        uc.mem_write(ptr, raw)
    # A harmless marker in a P/B-like region that must never be touched.
    uc.mem_write(0xB40000, b"P-B-untouched\x00")
    uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    executed = [0]

    def count(uc: Uc, address: int, size: int, user_data) -> None:
        executed[0] += 1

    uc.hook_add(UC_HOOK_CODE, count)
    uc.emu_start(fw.init, SENTINEL, count=10_000_000)
    if executed[0] >= 10_000_000:
        raise AssertionError(f"{name}: emulation did not reach the return sentinel")
    for ptr, want in expected.items():
        got = bytes(uc.mem_read(ptr, len(want)))
        if got != want:
            for i, (a, b) in enumerate(zip(got, want)):
                if a != b:
                    raise AssertionError(
                        f"{name}: threshold {ptr:#x}+{i} got {a:#x} expected {b:#x}")
            raise AssertionError(f"{name}: threshold mismatch at {ptr:#x}")
    if bytes(uc.mem_read(0xB40000, 14)) != b"P-B-untouched\x00":
        raise AssertionError(f"{name}: P/B-like marker was modified")

    if not unknown:
        # A second init must see the patched sentinel and be a no-op.
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(fw.init, SENTINEL, count=10_000_000)
        for ptr, want in expected.items():
            if bytes(uc.mem_read(ptr, len(want))) != want:
                raise AssertionError(f"{name}: second init changed thresholds")
    print(f"PASS {name}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--af3-elf", type=Path, default=Path("/tmp/xt4-ac48-build/af3.elf"))
    args = ap.parse_args()
    fw = Firmware(args.af3_elf)
    run_case(fw, "ac48-original-applies-once")
    run_case(fw, "ac48-unknown-model-is-refused", unknown=True)
    print("AF3 A/C-48 runtime threshold regression: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
