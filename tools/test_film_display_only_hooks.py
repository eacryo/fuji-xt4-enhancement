#!/usr/bin/env python3
"""Instruction-level synchronization tests for the IQ LUT mode row.

Verifies DISPLAY ONLY does not change capture film identity, STOCK film changes
preserve an active DISPLAY ONLY monitor mode, and selecting STILLS+DISPLAY in
IQ sets the film-simulation extension to CUSTOM for the active still/movie side.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_R3, UC_ARM_REG_R11, UC_ARM_REG_SP, UC_ARM_REG_PC,
)

STACK = 0x70010000
SENTINEL = 0x7001F000
SHARED = 0x0450FF00
FILM_STILL = 0x42E
MODE_GRP = 0x7DC
MODE_MOVIE_GRP = 0x7DD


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
    s = load_symbols(args.hotswap_elf)
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x044E9000, UC_PROT_ALL)
    uc.mem_write(0, boot)
    uc.mem_map(0x0450F000, 0x2000, UC_PROT_ALL)
    uc.mem_map(STACK, 0x20000, UC_PROT_ALL)
    uc.mem_write(STACK, b"\x00" * 0x20000)

    def call(function: int, *values: int) -> int:
        for reg, value in zip(
            (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), values
        ):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, STACK + 0xF000)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.reg_write(UC_ARM_REG_R11, 0)
        uc.emu_start(function, SENTINEL, count=100000)
        return uc.reg_read(UC_ARM_REG_R0)

    commit = s["gfx_lut_menu_commit_hook"]
    get = s["gfx_lut_menu_get_hook"]
    gate = s["gfx_lut_menu_gate_hook"]
    ext = s["g_film_extension"]
    ext_movie = s["g_film_extension_movie"]
    mode_still = s["g_film_mode_still"]
    mode_movie = s["g_film_mode_movie"]
    active_movie = s["g_film_active_movie"]
    force_refresh = s["g_film_force_refresh"]
    notify = s["gfx_film_change_notify_entry"]
    scratch = SHARED + 0x40

    def u32(addr: int) -> int:
        return struct.unpack("<I", uc.mem_read(addr, 4))[0]

    def shared_mode() -> int:
        return u32(SHARED + 4)

    uc.mem_write(SHARED, struct.pack("<8I", 0x314D554C, 0, 0, 0, 0, 1, 0, 0))
    uc.mem_write(active_movie, struct.pack("<I", 0))

    # STILLS+DISPLAY through the IQ mode row must synchronize the film list.
    assert call(commit, MODE_GRP, 2) == 1
    assert u32(ext) == 1 and u32(mode_still) == 2 and shared_mode() == 2
    print("IQ mode STILLS+DISPLAY -> still film extension CUSTOM, mode 2 OK")

    # DISPLAY ONLY must clear CUSTOM capture but leave the stock film backing in
    # place and route the custom table only to the monitor.
    assert call(commit, MODE_GRP, 1) == 1
    assert u32(ext) == 0 and u32(mode_still) == 1 and shared_mode() == 1
    print("IQ mode DISPLAY ONLY -> capture extension STOCK, monitor mode 1 OK")

    # Selecting another stock film must not disable the monitor overlay.
    assert call(commit, FILM_STILL, 5) == 0
    assert u32(ext) == 0 and u32(mode_still) == 1 and shared_mode() == 1
    print("stock SEPIA selection preserves DISPLAY ONLY monitor mode OK")

    # OFF clears both capture CUSTOM and monitor-only.
    assert call(commit, MODE_GRP, 2) == 1
    assert call(commit, MODE_GRP, 0) == 1
    assert u32(ext) == 0 and u32(mode_still) == 0 and shared_mode() == 0
    print("IQ mode OFF -> capture STOCK, mode 0 OK")

    # Movie side is independent: CUSTOM on movie does not change still state.
    assert call(commit, MODE_MOVIE_GRP, 2) == 1
    assert u32(ext_movie) == 1 and u32(ext) == 0
    assert u32(mode_movie) == 2 and u32(mode_still) == 0
    assert call(commit, MODE_MOVIE_GRP, 1) == 1
    assert u32(ext_movie) == 0 and u32(mode_movie) == 1
    # A still stock-film commit must inherit the still-side stored mode (0),
    # not the currently shared movie DISPLAY ONLY mode (1).
    assert call(commit, FILM_STILL, 5) == 0
    assert u32(mode_still) == 0 and u32(mode_movie) == 1
    assert shared_mode() == 0
    print("movie-side IQ mode and cross-side stock commit stay independent OK")

    uc.mem_write(scratch, b"\xff" * 4)
    assert call(get, MODE_GRP, scratch) == 1 and u32(scratch) == 0
    uc.mem_write(scratch, b"\xff" * 4)
    assert call(get, MODE_MOVIE_GRP, scratch) == 1 and u32(scratch) == 1
    print("IQ mode row get returns per-side current mode OK")

    # RA/NN capture identity must be cleared when DISPLAY ONLY is selected,
    # so donor marker code cannot override the monitor-only custom LUT id.
    assert call(commit, FILM_STILL, 0x1E4) == 2
    assert u32(ext) == 2 and u32(mode_still) == 0 and shared_mode() == 0
    assert call(commit, MODE_GRP, 1) == 1
    assert u32(ext) == 0 and u32(mode_still) == 1 and shared_mode() == 1
    print("DISPLAY ONLY clears RA/NN capture extension before monitor LUT OK")

    # After the synthetic PROVIA commit, the stock still/movie menu handler
    # calls gate(mode=3) and then rec_setparam.  Synthetic rows must pass that
    # gate just like legal stock film rows; BKT and RAW stay passive.
    for mode in (2, 3):
        for group in (FILM_STILL, 0x431):
            for item in (0x1E3, 0x1E4, 0x1E5):
                uc.mem_write(scratch, b"\xff" * 4)
                assert call(gate, mode, group, item, scratch) == 1
                assert u32(scratch) == 1
    for group in (0x436, 0x677):
        for mode in (2, 3):
            uc.mem_write(scratch, b"\xff" * 4)
            assert call(gate, mode, group, 0x1E3, scratch) == 1
            assert u32(scratch) == 0
    print("synthetic still/movie rows pass stock mode 2/3 rec_setparam gate OK")

    # Extension changes arm one-shot refresh; identical re-commit does not.
    uc.mem_write(force_refresh, struct.pack("<I", 0))
    assert call(commit, FILM_STILL, 0x1E4) == 2
    assert u32(force_refresh) == 1
    uc.mem_write(force_refresh, struct.pack("<I", 0))
    assert call(commit, FILM_STILL, 0x1E4) == 2
    assert u32(force_refresh) == 0
    assert call(commit, FILM_STILL, 0x1E5) == 2
    assert u32(force_refresh) == 1
    assert call(commit, FILM_STILL, 0) == 0
    assert u32(force_refresh) == 1 and u32(ext) == 0
    print("extension identity change arms one-shot refresh marker OK")

    # The BL replacement must tail-jump to the stock comparison normally,
    # or consume the marker with r1!=0 and enter after the equality check.
    fake_ctx = 0x04000000
    uc.mem_write(fake_ctx + 0x88, b"\x22\x00\x00\x00")

    def notify_run(r1_value: int, until: int) -> int:
        uc.reg_write(UC_ARM_REG_R0, fake_ctx)
        uc.reg_write(UC_ARM_REG_R1, r1_value)
        uc.reg_write(UC_ARM_REG_R2, 0xAAAAAAAA)
        uc.reg_write(UC_ARM_REG_R3, 0xBBBBBBBB)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.reg_write(UC_ARM_REG_SP, STACK + 0xF000)
        uc.emu_start(notify, until, count=100000)
        return uc.reg_read(UC_ARM_REG_PC)

    uc.mem_write(force_refresh, struct.pack("<I", 1))
    assert notify_run(1, 0x02289820) == 0x02289820
    assert u32(force_refresh) == 0
    assert uc.reg_read(UC_ARM_REG_R2) == 0x22
    assert uc.reg_read(UC_ARM_REG_R0) == fake_ctx
    uc.mem_write(force_refresh, struct.pack("<I", 1))
    assert notify_run(0, 0x02289808) == 0x02289808
    assert u32(force_refresh) == 1
    assert notify_run(1, 0x02289820) == 0x02289820
    assert u32(force_refresh) == 0
    assert notify_run(1, 0x02289808) == 0x02289808
    print("pending marker bypasses stock film equality guard once, preserves r1=0 OK")
    print("Display Only hook synchronization tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
