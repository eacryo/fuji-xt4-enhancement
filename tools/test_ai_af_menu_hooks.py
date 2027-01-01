#!/usr/bin/env python3
"""Instruction-level test for the X-T4 AI AF mode menu integration.

Loads the hot-swap controller/menu code and the linked AI text from a built
ffboot, runs gfx_lut_menu_init(), then exercises the menu hooks directly:
  * AF/MF SETTING gets the AI AF MODE row as its first entry;
  * the stock AF/MF rows are shifted intact behind it;
  * the child table exposes HUMAN / CAT & DOG / OFF;
  * still/movie IMAGE QUALITY keeps only its original LUT extension rows;
  * get/commit dispatch uses the fixed AI mode state;
  * repeated commits avoid duplicate F3 log events.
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
AFMF_ENTRIES = 0x045DF100
AFMF_PROPS = 0x045DF1A0
AI_ROW = 0x1E6
AI_MODE_GRP = 0x7DE
AI_TID = 0x4E5
AFMF_ROOT, AFMF_PARENT = 0x59, 0x01512D08
AFMF_STOCK_ENTRIES, AFMF_STOCK_PROPS = 0x015128E0, 0x01512978
AFMF_STOCK_ROWS, AFMF_ENTRY_COUNT = 18, 20
AFMF_TABLE_ENTRIES_SITE = 0x01512D1C
AFMF_TABLE_PROPS_SITE = 0x01512D20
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
    uc.mem_map(AI_MENU_BLOCK, 0x2000, UC_PROT_ALL)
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

    # The image builder must have redirected AF/MF SETTING to the fixed AI
    # arrays.  The AI installer builds the actual rows at gfx_lut_menu_init().
    if u32(AFMF_TABLE_ENTRIES_SITE) != af["g_afmf_entries"]:
        raise SystemExit("AF/MF entries pointer was not patched to g_afmf_entries")
    if u32(AFMF_TABLE_PROPS_SITE) != af["g_afmf_props"]:
        raise SystemExit("AF/MF props pointer was not patched to g_afmf_props")

    call(hot["gfx_lut_menu_init"])

    block = table_at(AI_MENU_BLOCK)
    if (block["root"], block["menu_type"], block["disp_grp"], block["pad"],
            block["items_per_page"], block["flags"], block["parent"],
            block["tid"]) != (AFMF_ROOT, 0, AI_MODE_GRP, 0, 8, 0,
                              AFMF_PARENT, AI_TID):
        raise SystemExit(f"AI child table header mismatch: {block}")
    if block["entries"] != AI_MENU_BLOCK + 32 or block["props"] != AI_MENU_BLOCK + 64:
        raise SystemExit(f"AI child table arrays are not the shared block: {block}")
    child_entries = [struct.unpack("<II", uc.mem_read(AI_MENU_BLOCK + 32 + i * 8, 8))
                     for i in range(4)]
    if child_entries != [(0, 0), (1, 0), (2, 0), (0x7FFFFFFE, 0)]:
        raise SystemExit(f"AI child entries wrong: {child_entries}")
    labels = []
    for i, want in enumerate(("HUMAN", "CAT & DOG", "OFF")):
        p1 = u32(AI_MENU_BLOCK + 64 + i * 48 + 4)
        p2 = u32(AI_MENU_BLOCK + 64 + i * 48 + 8)
        if p1 != p2:
            raise SystemExit(f"AI child option {i} text pointers disagree")
        got = read_cstr(uc, p1)
        labels.append(got)
        if got != want:
            raise SystemExit(f"AI child option {i} label {got!r} != {want!r}")
    print(f"AI menu child labels={labels} OK")

    # AF/MF SETTING gets the AI row at index zero, followed by all 18 stock
    # rows and the sentinel, with the stock properties copied byte-for-byte.
    entries_addr = af["g_afmf_entries"]
    props_addr = af["g_afmf_props"]
    if (entries_addr, props_addr) != (AFMF_ENTRIES, AFMF_PROPS):
        raise SystemExit(f"fixed AF/MF array addresses changed: {entries_addr:#x}/{props_addr:#x}")
    first_item, first_sub = struct.unpack("<II", uc.mem_read(entries_addr, 8))
    if first_item != AI_ROW or first_sub != AI_MENU_BLOCK:
        raise SystemExit(f"AF/MF first row mismatch: item={first_item:#x} sub={first_sub:#x}")
    label_ptr = u32(props_addr + 4)
    if read_cstr(uc, label_ptr) != "AI AF MODE" or u32(props_addr) != 0x355:
        raise SystemExit(f"AF/MF first label mismatch: {read_cstr(uc, label_ptr)!r}")
    for i in range(AFMF_STOCK_ROWS):
        got_e = struct.unpack("<II", uc.mem_read(entries_addr + (i + 1) * 8, 8))
        want_e = struct.unpack_from("<II", boot, AFMF_STOCK_ENTRIES + i * 8)
        if got_e != want_e:
            raise SystemExit(f"AF/MF stock entry {i} changed after shift: {got_e} != {want_e}")
        got_p = uc.mem_read(props_addr + (i + 1) * 48, 48)
        want_p = boot[AFMF_STOCK_PROPS + i * 48:AFMF_STOCK_PROPS + (i + 1) * 48]
        if bytes(got_p) != want_p:
            raise SystemExit(f"AF/MF stock props {i} changed after shift")
    sentinel = struct.unpack("<II", uc.mem_read(
        entries_addr + (AFMF_ENTRY_COUNT - 1) * 8, 8))
    if sentinel != (0x7FFFFFFE, 0):
        raise SystemExit(f"AF/MF sentinel wrong: {sentinel}")
    sentinel_props = uc.mem_read(props_addr + (AFMF_ENTRY_COUNT - 1) * 48, 48)
    if any(word != 0xFFFFFFFF for word in struct.unpack("<12I", sentinel_props)):
        raise SystemExit("AF/MF sentinel properties wrong")
    print("AF/MF AI AF MODE first row + intact shifted stock rows OK")

    # IMAGE QUALITY must not contain the AI row anymore; only its LUT rows stay.
    for label, sym, real_rows, mode_rows in (
            ("still", "g_iq_entries", 23, 3), ("movie", "g_iq_movie_entries", 11, 3)):
        base = hot[sym]
        items = [u32(base + i * 8) for i in range(real_rows + mode_rows + 1)]
        if AI_ROW in items:
            raise SystemExit(f"{label} IQ still contains AI row")
        if items[-1] != 0x7FFFFFFE:
            raise SystemExit(f"{label} IQ sentinel changed: {items[-3:]}")
        if items[4:7] != [0x1E0, 0x1E1, 0x1E2]:
            raise SystemExit(f"{label} IQ LUT rows changed: {items[4:7]}")
    print("still/movie IQ no longer contain AI row OK")

    # Predicate/gate for the AI child group and AF/MF parent row.
    scratch = STACK + 0x1000
    for item in range(3):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_pred_hook"], AI_MODE_GRP, item, scratch) != 1 \
                or u32(scratch) != 0:
            raise SystemExit(f"AI pred rejected valid item {item}")
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_gate_hook"], 1, AI_MODE_GRP, item, scratch) != 1 \
                or u32(scratch) != 1:
            raise SystemExit(f"AI gate rejected valid item {item}")
    for item in (0x1E0, 0x1E2, AI_ROW):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_pred_hook"], IQ_GRP, item, scratch) != 1 \
                or u32(scratch) != 0:
            raise SystemExit(f"group-9 parent row {item:#x} predicate rejected")
    print("AI child predicate/gate and AF/MF parent-row hooks OK")

    # Real fixed AI menu get/commit paths.  Start from an explicit OFF.
    mode_addr = af["g_ai_af_mode"]
    uc.mem_write(mode_addr, bytes((2,)))
    uc.mem_write(scratch, b"\xff" * 4)
    if call(hot["gfx_lut_menu_get_hook"], AI_MODE_GRP, scratch) != 1 \
            or u32(scratch) != 2:
        raise SystemExit("AI get did not return OFF")
    mark = len(events)
    if call(hot["gfx_lut_menu_commit_hook"], AI_MODE_GRP, 0) != 1:
        raise SystemExit("AI commit HUMAN was not consumed")
    if uc.mem_read(mode_addr, 1)[0] != 0:
        raise SystemExit("AI commit HUMAN did not reach the AI mode state")
    if len(events) != mark + 1 or events[-1][:3] != (0xF3, 0, 2):
        raise SystemExit(f"AI commit HUMAN F3 log wrong: {events[mark:]}")
    mark = len(events)
    if call(hot["gfx_lut_menu_commit_hook"], AI_MODE_GRP, 0) != 1 \
            or len(events) != mark:
        raise SystemExit("same AI menu selection logged again")
    if call(hot["gfx_lut_menu_commit_hook"], AI_MODE_GRP, 1) != 1 \
            or uc.mem_read(mode_addr, 1)[0] != 1:
        raise SystemExit("AI commit CAT & DOG failed")
    if call(hot["gfx_lut_menu_commit_hook"], AI_MODE_GRP, 2) != 1 \
            or uc.mem_read(mode_addr, 1)[0] != 2:
        raise SystemExit("AI commit OFF failed")
    uc.mem_write(scratch, b"\xff" * 4)
    if call(hot["gfx_lut_menu_get_hook"], AI_MODE_GRP, scratch) != 1 \
            or u32(scratch) != 2:
        raise SystemExit("AI get did not reflect OFF after commit")
    print(f"AI menu get/set + F3 log path OK; events={events[-3:]}")
    print("AI AF menu hook tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
