#!/usr/bin/env python3
"""Instruction-level test for the X-T4 AI AF mode menu integration.

Loads the hot-swap controller/menu code and the linked AI text from a built
ffboot, runs gfx_lut_menu_init(), then exercises the menu hooks directly:
  * the AI AF MODE row is inserted into both still and movie IMAGE QUALITY;
  * the child table exposes HUMAN / CAT & DOG / OFF;
  * get/commit dispatch uses the fixed AI mode state in both directions;
  * repeated commits avoid duplicate F3 log events;
  * the AI child group passes the stock predicate/gate checks.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

AI_MENU_BLOCK = 0x045DF000
AI_ROW = 0x1E6
AI_STILL_GRP = 0x7DE
AI_MOVIE_GRP = 0x7DF
STILL_ROOT, STILL_PARENT, STILL_TID = 0x58, 0x01516FA0, 0x4E5
MOVIE_ROOT, MOVIE_PARENT, MOVIE_TID = 0x5F, 0x014F3C70, 0x4E6
IQ_GRP = 9
STACK = 0x70010000
SENTINEL = 0x7001F000
LOG_EMIT = 0x00895A58


def load_symbols(path: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    if not Path(nm).exists():
        nm = "nm"
    out = subprocess.check_output([nm, "-n", str(path)], text=True)
    return {
        parts[2]: int(parts[0], 16)
        for line in out.splitlines()
        if len(parts := line.split()) == 3
        and all(c in "0123456789abcdefABCDEF" for c in parts[0])
    }


def read_cstr(uc: Uc, addr: int, limit: int = 64) -> str:
    raw = bytes(uc.mem_read(addr, limit))
    return raw.split(b"\0", 1)[0].decode("ascii")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    ap.add_argument("--af-elf", type=Path, required=True)
    args = ap.parse_args()

    boot = args.ffboot.read_bytes()
    hot = load_symbols(args.hotswap_elf)
    with args.af_elf.open("rb") as f:
        e = ELFFile(f)
        af = {s.name: int(s["st_value"])
              for s in e.get_section_by_name(".symtab").iter_symbols()
              if s.name}
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0, 0x044E9000, UC_PROT_ALL)
    uc.mem_write(0, boot)
    uc.mem_map(0x0450F000, 0x2000, UC_PROT_ALL)
    uc.mem_map(AI_MENU_BLOCK, 0x1000, UC_PROT_ALL)
    ai_start = af["__ai_bss_start"]
    ai_end = (af["__ai_bss_end"] + 0xFFF) & ~0xFFF
    uc.mem_map(ai_start, ai_end - ai_start, UC_PROT_ALL)
    uc.mem_map(STACK, 0x20000, UC_PROT_ALL)
    uc.mem_write(STACK, b"\0" * 0x20000)

    events: list[tuple[int, int, int, int, int]] = []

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

    uc.hook_add(UC_HOOK_CODE, hook, begin=LOG_EMIT, end=LOG_EMIT)

    def call(function: int, *values: int) -> int:
        for reg, value in zip(
                (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3),
                values):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, STACK + 0xF000)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(function & ~1, SENTINEL, count=2_000_000)
        return uc.reg_read(UC_ARM_REG_R0)

    def u32(addr: int) -> int:
        return struct.unpack("<I", uc.mem_read(addr, 4))[0]

    def table_at(addr: int):
        root, mtype, dgrp, pad, iper, flags, parent, entries, props, tid = \
            struct.unpack("<HHHHIIIIII", uc.mem_read(addr, 32))
        return {
            "root": root, "menu_type": mtype, "disp_grp": dgrp, "pad": pad,
            "items_per_page": iper, "flags": flags, "parent": parent,
            "entries": entries, "props": props, "tid": tid,
        }

    # Build all stock/private menu tables, including the AI installer call.
    call(hot["gfx_lut_menu_init"])

    still_block = table_at(AI_MENU_BLOCK)
    movie_block = table_at(AI_MENU_BLOCK + 32)
    for name, block, root, parent, group, tid in (
            ("still", still_block, STILL_ROOT, STILL_PARENT, AI_STILL_GRP, STILL_TID),
            ("movie", movie_block, MOVIE_ROOT, MOVIE_PARENT, AI_MOVIE_GRP, MOVIE_TID)):
        if (block["root"], block["menu_type"], block["disp_grp"], block["pad"],
                block["items_per_page"], block["flags"], block["parent"],
                block["tid"]) != (root, 0, group, 0, 8, 0, parent, tid):
            raise SystemExit(f"{name} AI menu table header mismatch: {block}")
        if block["entries"] != AI_MENU_BLOCK + 64 or block["props"] != AI_MENU_BLOCK + 96:
            raise SystemExit(f"{name} AI menu table arrays are not the shared block")
    entries = [struct.unpack("<II", uc.mem_read(AI_MENU_BLOCK + 64 + i * 8, 8))
               for i in range(4)]
    if entries != [(0, 0), (1, 0), (2, 0), (0x7FFFFFFE, 0)]:
        raise SystemExit(f"AI child entries wrong: {entries}")
    labels = []
    for i, want in enumerate(("HUMAN", "CAT & DOG", "OFF")):
        p1 = u32(AI_MENU_BLOCK + 96 + i * 48 + 4)
        p2 = u32(AI_MENU_BLOCK + 96 + i * 48 + 8)
        if p1 != p2:
            raise SystemExit(f"AI child option {i} text pointers disagree")
        got = read_cstr(uc, p1)
        labels.append(got)
        if got != want:
            raise SystemExit(f"AI child option {i} label {got!r} != {want!r}")
    print(f"AI menu child labels={labels} OK")

    for label, sym, real_rows, table_index in (
            ("still", "g_iq_entries", 23, 0),
            ("movie", "g_iq_movie_entries", 11, 1)):
        entries_addr = hot[sym]
        props_addr = hot["g_iq_props" if label == "still" else "g_iq_movie_props"]
        item = u32(entries_addr + 7 * 8)
        sub = u32(entries_addr + 7 * 8 + 4)
        if item != AI_ROW or sub != AI_MENU_BLOCK + table_index * 32:
            raise SystemExit(f"{label} IQ AI row mismatch item={item:#x} sub={sub:#x}")
        sentinel_index = 27 if label == "still" else 15
        if u32(entries_addr + sentinel_index * 8) != 0x7FFFFFFE:
            raise SystemExit(f"{label} IQ sentinel moved incorrectly")
        label_ptr = u32(props_addr + 7 * 48 + 4)
        if read_cstr(uc, label_ptr) != "AI AF MODE":
            raise SystemExit(f"{label} AI parent label mismatch: {read_cstr(uc, label_ptr)!r}")
        if u32(entries_addr + 4 * 8) != 0x1E0 or u32(entries_addr + 6 * 8) != 0x1E2:
            raise SystemExit(f"{label} LUT rows no longer precede AI row")
    print("still/movie IQ AI AF MODE row inserted after LUT rows OK")

    # Predicate/gate for the AI child groups behave like every other private
    # three-option group, and the parent row is accepted in IQ group 9.
    scratch = STACK + 0x1000
    for group in (AI_STILL_GRP, AI_MOVIE_GRP):
        for item in range(3):
            uc.mem_write(scratch, b"\xff" * 4)
            if call(hot["gfx_lut_menu_pred_hook"], group, item, scratch) != 1 \
                    or u32(scratch) != 0:
                raise SystemExit(f"AI pred rejected valid group {group:#x} item {item}")
            uc.mem_write(scratch, b"\xff" * 4)
            if call(hot["gfx_lut_menu_gate_hook"], 1, group, item, scratch) != 1 \
                    or u32(scratch) != 1:
                raise SystemExit(f"AI gate rejected valid group {group:#x} item {item}")
    for item in (0x1E0, 0x1E2, 0x1E6):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_pred_hook"], IQ_GRP, item, scratch) != 1 \
                or u32(scratch) != 0:
            raise SystemExit(f"IQ parent row {item:#x} predicate rejected")
    print("AI child predicate/gate and IQ parent-row hooks OK")

    # Real fixed AI menu get/commit paths.  Start from an explicit HUMAN.
    mode_addr = af["g_ai_af_mode"]
    uc.mem_write(mode_addr, bytes((2,)))
    for group in (AI_STILL_GRP, AI_MOVIE_GRP):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_get_hook"], group, scratch) != 1 \
                or u32(scratch) != 2:
            raise SystemExit(f"AI get did not return OFF for group {group:#x}")
    mark = len(events)
    if call(hot["gfx_lut_menu_commit_hook"], AI_STILL_GRP, 0) != 1:
        raise SystemExit("AI commit HUMAN was not consumed")
    if uc.mem_read(mode_addr, 1)[0] != 0:
        raise SystemExit("AI commit HUMAN did not reach the AI mode state")
    if len(events) != mark + 1 or events[-1][:3] != (0xF3, 0, 2):
        raise SystemExit(f"AI commit HUMAN F3 log wrong: {events[mark:]}")
    # Same selection is a no-op and must not spam SD logs.
    mark = len(events)
    if call(hot["gfx_lut_menu_commit_hook"], AI_STILL_GRP, 0) != 1 \
            or len(events) != mark:
        raise SystemExit("same AI menu selection logged again")
    if call(hot["gfx_lut_menu_commit_hook"], AI_MOVIE_GRP, 1) != 1 \
            or uc.mem_read(mode_addr, 1)[0] != 1:
        raise SystemExit("AI commit CAT & DOG failed")
    if call(hot["gfx_lut_menu_commit_hook"], AI_STILL_GRP, 2) != 1 \
            or uc.mem_read(mode_addr, 1)[0] != 2:
        raise SystemExit("AI commit OFF failed")
    uc.mem_write(scratch, b"\xff" * 4)
    if call(hot["gfx_lut_menu_get_hook"], AI_STILL_GRP, scratch) != 1 \
            or u32(scratch) != 2:
        raise SystemExit("AI get did not reflect OFF after commit")
    print(f"AI menu get/set + F3 log path OK; events={events[-3:]}")
    print("AI AF menu hook tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
