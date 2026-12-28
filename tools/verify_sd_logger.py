#!/usr/bin/env python3
"""Unicorn smoke test for the standalone SD logger's RAM event path.

Loads build/logger.elf, marks the logger active, pre-sets wake_pending so no
task-notify call is required, emits one event, and checks the ring record.
This deliberately does not exercise task creation or SD-card file I/O.
"""
from __future__ import annotations

import struct
import shutil
import subprocess
import sys
import argparse
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from patch_ffboot import load_segments  # noqa: E402


def fail(message: str) -> None:
    raise SystemExit(f"verify_sd_logger: FAIL: {message}")


def symbols(path: Path) -> dict[str, int]:
    result = {}
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    if not Path(nm).exists():
        fail("llvm-nm is required for the logger ring test")
    out = subprocess.check_output([nm, "-n", str(path)], text=True)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            try:
                result[parts[2]] = int(parts[0], 16)
            except ValueError:
                pass
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, default=ROOT / "build" / "logger.elf")
    args = parser.parse_args(argv)
    elf = args.elf
    sym = symbols(elf)
    required = (
        "gfx_sd_log_emit", "gfx_sdlog_active", "gfx_sdlog_next",
        "gfx_sdlog_ring", "gfx_sdlog_wake_pending",
        "gfx_sdlog_emitting", "gfx_sdlog_emit_dropped",
    )
    for name in required:
        if name not in sym:
            fail(f"missing symbol {name}")
    emit = sym["gfx_sd_log_emit"]
    active = sym["gfx_sdlog_active"]
    nxt = sym["gfx_sdlog_next"]
    ring = sym["gfx_sdlog_ring"]
    wake = sym["gfx_sdlog_wake_pending"]
    emitting = sym["gfx_sdlog_emitting"]
    dropped = sym["gfx_sdlog_emit_dropped"]
    stop = 0x0089FF00
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0x00890000, 0x10000)
    uc.mem_map(0x044D0000, 0x10000)
    uc.mem_map(0x00100000, 0x10000)
    # The X-T4 logger reads the stock 100 Hz tick getter rather than the CP15
    # generic counter. Map a tiny stand-in for it and advance it on every read.
    from unicorn import UC_HOOK_CODE
    uc.mem_map(0x0127E000, 0x1000)
    uc.mem_write(0x0127EC30, struct.pack("<I", 0xE12FFF1E))
    tick = {"value": 100}
    def tick_hook(uc, address, size, user):
        if address == 0x0127EC30:
            ptr = uc.reg_read(UC_ARM_REG_R0)
            if ptr:
                uc.mem_write(ptr, struct.pack("<I", tick["value"]))
            tick["value"] += 1
    uc.hook_add(UC_HOOK_CODE, tick_hook, begin=0x0127EC30, end=0x0127EC30)
    for seg in load_segments(elf):
        if seg["filesz"] == 0:
            continue
        a, n = seg["address"], seg["filesz"]
        if a < 0x00890000 or a + n > 0x008A0000:
            if a < 0x044D0000 or a + n > 0x044E0000:
                fail(f"segment {a:#x}+{n:#x} outside test mappings")
        uc.mem_write(a, seg["payload"])
    uc.mem_write(active, struct.pack("<I", 1))
    uc.mem_write(wake, struct.pack("<I", 1))
    uc.mem_write(nxt, struct.pack("<I", 0))
    def call_emit(event: int) -> None:
        sp = 0x0010F000
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.mem_write(sp, struct.pack("<I", 0x44444444))
        uc.reg_write(UC_ARM_REG_R0, event)
        uc.reg_write(UC_ARM_REG_R1, 1)
        uc.reg_write(UC_ARM_REG_R2, 2)
        uc.reg_write(UC_ARM_REG_R3, 3)
        uc.reg_write(UC_ARM_REG_LR, stop)
        try:
            uc.emu_start(emit, stop)
        except Exception as exc:
            fail(f"unicorn error: {exc}")

    call_emit(0x1234)
    if uc.reg_read(UC_ARM_REG_PC) != stop:
        fail("emit did not return to the stop address")
    if struct.unpack("<I", uc.mem_read(nxt, 4))[0] != 1:
        fail("event ring next counter did not advance")
    if struct.unpack("<I", uc.mem_read(wake, 4))[0] != 1:
        fail("wake_pending was not preserved")
    record = struct.unpack("<8I", uc.mem_read(ring, 32))
    sequence, event, time_lo, time_hi, a, b, c, d = record
    if (sequence, event, a, b, c, d) != (1, 0x1234, 1, 2, 3, 0x44444444):
        fail(f"unexpected ring record {record!r}")
    if (time_hi, time_lo) != (0, 100):
        fail(f"RTOS tick timestamp was not recorded: {record!r}")
    if struct.unpack("<I", uc.mem_read(emitting, 4))[0] != 0:
        fail("emitting latch was not released")
    # Simulate a preempted producer: a second producer must drop rather than wrap.
    uc.mem_write(emitting, struct.pack("<I", 1))
    call_emit(0x5678)
    if struct.unpack("<I", uc.mem_read(nxt, 4))[0] != 1:
        fail("busy emit changed next")
    if struct.unpack("<I", uc.mem_read(dropped, 4))[0] != 1:
        fail("busy emit drop was not counted")
    if struct.unpack("<8I", uc.mem_read(ring, 32)) != record:
        fail("busy emit modified the ring record")
    print("verify_sd_logger: RAM event ring + busy-drop smoke test PASS")
    print("verify_sd_logger: task creation and SD file I/O NOT RUN (needs runtime validation)")
    print("verify_sd_logger: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
