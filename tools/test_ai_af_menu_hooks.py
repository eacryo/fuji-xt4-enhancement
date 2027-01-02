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
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R5, UC_ARM_REG_R11,
    UC_ARM_REG_SP,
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
SHORTCUT_BASE = 0x045D0000
FN_ENTRIES, FN_PROPS = 0x045D0000, 0x045D0240
QUICK_ENTRIES, QUICK_PROPS = 0x045D1000, 0x045D1120
VIDEO_QUICK_ENTRIES, VIDEO_QUICK_PROPS = 0x045D4400, 0x045D4500
VIDEO_QUICK_STOCK_ENTRIES, VIDEO_QUICK_STOCK_PROPS = 0x0152B888, 0x0152B960
VIDEO_QUICK_STOCK_ROWS, VIDEO_QUICK_ENTRY_COUNT = 26, 29
PHOTO_QUICK_TABLE_FIRST, VIDEO_QUICK_TABLE_FIRST, QUICK_TABLE_COUNT = \
    0x0152D2B0, 0x0152BE70, 25
XT4_LUT_QMENU_ENTRIES = 0x045D4000
SHORTCUT_STATE = 0x045D1800
FN_STOCK_ENTRIES, FN_STOCK_PROPS = 0x0154C620, 0x0154C840
QUICK_STOCK_ENTRIES, QUICK_STOCK_PROPS = 0x0152CBB0, 0x0152CCB0
FN_STOCK_ROWS, FN_ENTRY_COUNT = 67, 70
QUICK_STOCK_ROWS, QUICK_ENTRY_COUNT = 31, 34
QUICK_NONE_ROW, VIDEO_QUICK_NONE_ROW = 30, 25
FN_TABLE_ENTRIES_SITE, FN_TABLE_PROPS_SITE = 0x0154D514, 0x0154D518
QUICK_TABLE_ENTRIES_SITE, QUICK_TABLE_PROPS_SITE = 0x0152D2C4, 0x0152D2C8
QREG_ENTRIES, QREG_PROPS = 0x045D2000, 0x045D2200
QREG_STOCK_ENTRIES, QREG_STOCK_PROPS = 0x01500DB8, 0x01500F88
QREG_STOCK_SENTINEL_PROPS = 0x01501A38
QREG_STOCK_ROWS, QREG_ENTRY_COUNT = 57, 60
QREG_ENTRIES_SITE, QREG_PROPS_SITE = 0x01501A7C, 0x01501A80
QREG_TABLE = 0x01501A68
AI_QMENU_BLOCK = 0x045D2E00
AI_QGRID, LUT_QGRID = 0x84, 0x117
LUT_QMENU_TABLE = 0x045D3000
XT4_LUT_QMENU_PROPS = 0x045D3300
AI_Q_TITLE_MSG = 0x83B
LUT_Q_TITLE_MSG = 0x833
LUT_Q_ICON = 0xFF000E91
SHORTCUT_AI_ID, SHORTCUT_LUT_ID = 0x69, 0x6A
QCAND_AI_ID, QCAND_LUT_ID = 0x02, 0x23
LUT_SHARED = 0x0450FF00
FILE_GRP = 0x7DB
IQ_GRP = 9
STACK = 0x70010000
SENTINEL = 0x7001F000
LOG_EMIT = 0x00895A58
FN_MAPPER = 0x0112442C
FN_MAP_HELPER = 0x011242F0
FN_GETTER = 0x010210B8
FN_SETTER = 0x01021098
FN_COMMIT_BRANCH = 0x02059FD8
FN_READBACK_BRANCH = 0x02063DA8
FN_READBACK_DONE = 0x02063DD0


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
    uc.mem_map(SHORTCUT_BASE, 0xF000, UC_PROT_ALL)
    uc.mem_map(AI_MENU_BLOCK, 0x2000, UC_PROT_ALL)
    ai_start = af["__ai_bss_start"]
    ai_end = (af["__ai_bss_end"] + 0xFFF) & ~0xFFF
    uc.mem_map(ai_start, ai_end - ai_start, UC_PROT_ALL)
    uc.mem_map(STACK, 0x20000, UC_PROT_ALL)
    uc.mem_write(STACK, b"\0" * 0x20000)
    scratch = STACK + 0x1000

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
        if uc.reg_read(UC_ARM_REG_PC) != SENTINEL:
            raise SystemExit(
                f"call at {function:#x} did not return to sentinel (PC="
                f"{uc.reg_read(UC_ARM_REG_PC):#x})")
        return uc.reg_read(UC_ARM_REG_R0)

    # Real Fn assignment integration: intercept only the low-level button
    # storage getter/setter and the intermediate key-map helper.  The stock Fn
    # commit/readback branches, conversion, mapper and dispatcher still run.
    fn_io = {"active": False, "stored": 0, "captured": None, "readback": None}
    fake_setting = STACK + 0x1E000
    def fn_io_hook(uc: Uc, address: int, _size: int, _ud: object) -> None:
        if not fn_io["active"]:
            return
        if address == FN_MAP_HELPER:
            uc.reg_write(UC_ARM_REG_R0, fake_setting)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == FN_GETTER:
            uc.reg_write(UC_ARM_REG_R0, fn_io["stored"])
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == FN_SETTER:
            fn_io["captured"] = uc.reg_read(UC_ARM_REG_R1)
            uc.reg_write(UC_ARM_REG_PC, SENTINEL)
        elif address == FN_READBACK_DONE:
            fn_io["readback"] = uc.reg_read(UC_ARM_REG_R0)
            uc.reg_write(UC_ARM_REG_PC, SENTINEL)

    uc.hook_add(UC_HOOK_CODE, fn_io_hook, begin=FN_SETTER, end=FN_GETTER + 4)
    uc.hook_add(UC_HOOK_CODE, fn_io_hook, begin=FN_MAP_HELPER, end=FN_MAP_HELPER + 2)
    uc.hook_add(UC_HOOK_CODE, fn_io_hook, begin=FN_READBACK_DONE, end=FN_READBACK_DONE + 2)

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

    # AI builds defer the first LUT folder scan and LUT file read until the menu
    # or its shortcut is used; non-AI builds keep the original eager scan.
    if u32(LUT_SHARED + 24) != 0:
        raise SystemExit("AI build did not defer the boot-time LUT folder scan")
    if u32(LUT_SHARED + 88) != 0 or u32(LUT_SHARED + 92) != 0:
        raise SystemExit(
            "AI menu init did not leave scan_request/menu_lock cleared")

    for site, symbol, name in (
            (FN_TABLE_ENTRIES_SITE, "g_fnchoice_entries", "Fn entries"),
            (FN_TABLE_PROPS_SITE, "g_fnchoice_props", "Fn props"),
            (QUICK_TABLE_ENTRIES_SITE, "g_quick_entries", "quick entries"),
            (QUICK_TABLE_PROPS_SITE, "g_quick_props", "quick props")):
        if u32(site) != af[symbol]:
            raise SystemExit(f"{name} pointer was not redirected to {symbol}")

    # All 25 still and 25 video Q edit-table headers must be redirected.
    for base, esym, psym, label in (
            (PHOTO_QUICK_TABLE_FIRST, "g_quick_entries", "g_quick_props", "still Q"),
            (VIDEO_QUICK_TABLE_FIRST, "g_vquick_entries", "g_vquick_props", "video Q")):
        for i in range(QUICK_TABLE_COUNT):
            table = base + i * 0x20
            if u32(table + 0x14) != af[esym] or u32(table + 0x18) != af[psym]:
                raise SystemExit(
                    f"{label} table {i} at {table:#x} not redirected to {esym}/{psym}")

    # Fn shortcut list: 67 stock rows, two appended shortcuts, then sentinel.
    fn_e_addr, fn_p_addr = af["g_fnchoice_entries"], af["g_fnchoice_props"]
    if (fn_e_addr, fn_p_addr) != (FN_ENTRIES, FN_PROPS):
        raise SystemExit("Fn shortcut list fixed addresses changed")
    for i in range(FN_STOCK_ROWS):
        if uc.mem_read(fn_e_addr + i * 8, 8) != \
                boot[FN_STOCK_ENTRIES + i * 8:FN_STOCK_ENTRIES + (i + 1) * 8]:
            raise SystemExit(f"Fn stock entry {i} changed")
        if uc.mem_read(fn_p_addr + i * 48, 48) != \
                boot[FN_STOCK_PROPS + i * 48:FN_STOCK_PROPS + (i + 1) * 48]:
            raise SystemExit(f"Fn stock props {i} changed")
    for i, (item, label) in enumerate(((SHORTCUT_AI_ID, "AI AF MODE"),
                                       (SHORTCUT_LUT_ID, "LUT SELECT"))):
        row = FN_STOCK_ROWS + i
        ev, sub = struct.unpack("<II", uc.mem_read(fn_e_addr + row * 8, 8))
        if ev != item or sub != 0:
            raise SystemExit(f"Fn shortcut row {i} wrong: {ev:#x}/{sub:#x}")
        if read_cstr(uc, u32(fn_p_addr + row * 48 + 8)) != label:
            raise SystemExit(f"Fn shortcut row {i} label wrong")
    if u32(fn_e_addr + (FN_ENTRY_COUNT - 1) * 8) != 0x7FFFFFFE:
        raise SystemExit("Fn shortcut sentinel missing")

    # Quick-menu edit list: shortcuts go before the stock "None" row.
    quick_e_addr, quick_p_addr = af["g_quick_entries"], af["g_quick_props"]
    if (quick_e_addr, quick_p_addr) != (QUICK_ENTRIES, QUICK_PROPS):
        raise SystemExit("quick shortcut list fixed addresses changed")
    for i in range(QUICK_NONE_ROW):
        if uc.mem_read(quick_e_addr + i * 8, 8) != \
                boot[QUICK_STOCK_ENTRIES + i * 8:QUICK_STOCK_ENTRIES + (i + 1) * 8]:
            raise SystemExit(f"quick stock entry {i} changed")
        if uc.mem_read(quick_p_addr + i * 48, 48) != \
                boot[QUICK_STOCK_PROPS + i * 48:QUICK_STOCK_PROPS + (i + 1) * 48]:
            raise SystemExit(f"quick stock props {i} changed")
    for i, (item, label, icon) in enumerate((
            (QCAND_AI_ID, "AI AF MODE", 0xFF000B18),
            (QCAND_LUT_ID, "LUT SELECT", 0xFF000B09))):
        row = QUICK_NONE_ROW + i
        ev, sub = struct.unpack("<II", uc.mem_read(quick_e_addr + row * 8, 8))
        if ev != item or sub != 0:
            raise SystemExit(f"quick shortcut row {i} wrong: {ev:#x}/{sub:#x}")
        if read_cstr(uc, u32(quick_p_addr + row * 48 + 8)) != label:
            raise SystemExit(f"quick shortcut row {i} label wrong")
        if u32(quick_p_addr + row * 48 + 16) != icon:
            raise SystemExit(f"quick shortcut row {i} icon wrong")
    none_row = QUICK_NONE_ROW + 2
    if uc.mem_read(quick_e_addr + none_row * 8, 8) != \
            boot[QUICK_STOCK_ENTRIES + QUICK_NONE_ROW * 8:
                 QUICK_STOCK_ENTRIES + (QUICK_NONE_ROW + 1) * 8]:
        raise SystemExit("quick None row was not moved after the shortcuts")
    if uc.mem_read(quick_p_addr + none_row * 48, 48) != \
            boot[QUICK_STOCK_PROPS + QUICK_NONE_ROW * 48:
                 QUICK_STOCK_PROPS + (QUICK_NONE_ROW + 1) * 48]:
        raise SystemExit("quick None properties were not moved after shortcuts")
    if u32(quick_e_addr + (QUICK_ENTRY_COUNT - 1) * 8) != 0x7FFFFFFE:
        raise SystemExit("quick shortcut sentinel missing")

    # Video quick-menu edit list: independent 26-row stock list.
    vquick_e_addr, vquick_p_addr = (
        af["g_vquick_entries"], af["g_vquick_props"])
    if (vquick_e_addr, vquick_p_addr) != (
            VIDEO_QUICK_ENTRIES, VIDEO_QUICK_PROPS):
        raise SystemExit("video quick shortcut list fixed addresses changed")
    for i in range(VIDEO_QUICK_NONE_ROW):
        if uc.mem_read(vquick_e_addr + i * 8, 8) != \
                boot[VIDEO_QUICK_STOCK_ENTRIES + i * 8:
                     VIDEO_QUICK_STOCK_ENTRIES + (i + 1) * 8]:
            raise SystemExit(f"video quick stock entry {i} changed")
        if uc.mem_read(vquick_p_addr + i * 48, 48) != \
                boot[VIDEO_QUICK_STOCK_PROPS + i * 48:
                     VIDEO_QUICK_STOCK_PROPS + (i + 1) * 48]:
            raise SystemExit(f"video quick stock props {i} changed")
    for i, (item, label, icon) in enumerate((
            (QCAND_AI_ID, "AI AF MODE", 0xFF000B18),
            (QCAND_LUT_ID, "LUT SELECT", 0xFF000B09))):
        row = VIDEO_QUICK_NONE_ROW + i
        ev, sub = struct.unpack(
            "<II", uc.mem_read(vquick_e_addr + row * 8, 8))
        if ev != item or sub != 0:
            raise SystemExit(
                f"video quick shortcut row {i} wrong: {ev:#x}/{sub:#x}")
        if read_cstr(uc, u32(vquick_p_addr + row * 48 + 8)) != label:
            raise SystemExit(f"video quick shortcut row {i} label wrong")
        if u32(vquick_p_addr + row * 48 + 16) != icon:
            raise SystemExit(f"video quick shortcut row {i} icon wrong")
    vnone = VIDEO_QUICK_NONE_ROW + 2
    if uc.mem_read(vquick_e_addr + vnone * 8, 8) != \
            boot[VIDEO_QUICK_STOCK_ENTRIES + VIDEO_QUICK_NONE_ROW * 8:
                 VIDEO_QUICK_STOCK_ENTRIES + (VIDEO_QUICK_NONE_ROW + 1) * 8]:
        raise SystemExit("video quick None row was not moved after shortcuts")
    if uc.mem_read(vquick_p_addr + vnone * 48, 48) != \
            boot[VIDEO_QUICK_STOCK_PROPS + VIDEO_QUICK_NONE_ROW * 48:
                 VIDEO_QUICK_STOCK_PROPS + (VIDEO_QUICK_NONE_ROW + 1) * 48]:
        raise SystemExit("video quick None properties were not moved")
    if u32(vquick_e_addr + (VIDEO_QUICK_ENTRY_COUNT - 1) * 8) != 0x7FFFFFFE:
        raise SystemExit("video quick shortcut sentinel missing")
    if u32(SHORTCUT_STATE) != hot["gfx_lut_menu_commit_hook"]:
        raise SystemExit("LUT file-cycle callback was not registered")
    print("Fn/Q shortcut lists extended and table pointers redirected OK")

    # Q function registry (table 4): keep the stock table shape and repurpose
    # two grid IDs unused by the stock Q candidate lists (0x37/0x36).
    if u32(QREG_ENTRIES_SITE) != QREG_ENTRIES:
        raise SystemExit("Q function registry entries pointer was not patched")
    if u32(QREG_PROPS_SITE) != QREG_PROPS:
        raise SystemExit("Q function registry props pointer was not patched")
    for i in range(QREG_STOCK_ROWS):
        if uc.mem_read(QREG_ENTRIES + i * 8, 8) != \
                boot[QREG_STOCK_ENTRIES + i * 8:
                     QREG_STOCK_ENTRIES + (i + 1) * 8]:
            raise SystemExit(f"Q registry stock entry {i} changed")
        if uc.mem_read(QREG_PROPS + i * 48, 48) != \
                boot[QREG_STOCK_PROPS + i * 48:QREG_STOCK_PROPS + (i + 1) * 48]:
            raise SystemExit(f"Q registry stock props {i} changed")
    for i, (grid, sub) in enumerate((
            (AI_QGRID, AI_QMENU_BLOCK), (LUT_QGRID, LUT_QMENU_TABLE))):
        row = QREG_STOCK_ROWS + i
        ev, st = struct.unpack("<II", uc.mem_read(QREG_ENTRIES + row * 8, 8))
        if ev != grid or st != sub:
            raise SystemExit(
                f"Q registry custom row {i} wrong: {ev:#x}/{st:#x}, "
                f"want {grid:#x}/{sub:#x}")
        if any(uc.mem_read(QREG_PROPS + row * 48, 48)):
            raise SystemExit(f"Q registry custom props {i} not zero")
    tail = QREG_ENTRY_COUNT - 1
    if struct.unpack("<II", uc.mem_read(QREG_ENTRIES + tail * 8, 8)) != \
            (0x7FFFFFFE, 0):
        raise SystemExit("Q registry sentinel entry wrong")
    if bytes(uc.mem_read(QREG_PROPS + tail * 48, 48)) != b"\xff" * 48:
        raise SystemExit("Q registry sentinel props wrong")
    # The untouched stock Q-grid table maps config 0x10/0x1F to our grid IDs.
    for cfg, grid in ((0x10, AI_QGRID), (0x1F, LUT_QGRID)):
        stock = boot[0x014C8990 + grid * 16:0x014C8990 + grid * 16 + 16]
        if struct.unpack_from("<I", stock, 0)[0] != cfg:
            raise SystemExit(
                f"stock grid row {grid:#x} does not map back to config {cfg:#x}")

    # Dedicated AI Q subtable: stock Q subtable header conventions, three
    # options matching g_ai_af_mode 0/1/2, and valid Q display resources.
    qb = table_at(AI_QMENU_BLOCK)
    if (qb["root"], qb["menu_type"], qb["disp_grp"], qb["pad"],
            qb["items_per_page"], qb["flags"], qb["parent"], qb["tid"]) != \
            (3, 1, AI_MODE_GRP, 0, 5, 0, QREG_TABLE, AI_TID):
        raise SystemExit(f"AI Q subtable header mismatch: {qb}")
    if qb["entries"] != AI_QMENU_BLOCK + 32 or qb["props"] != AI_QMENU_BLOCK + 64:
        raise SystemExit(f"AI Q subtable arrays are not inline: {qb}")
    q_entries = [struct.unpack("<II", uc.mem_read(AI_QMENU_BLOCK + 32 + i * 8, 8))
                 for i in range(4)]
    if q_entries != [(0, 0), (1, 0), (2, 0), (0x7FFFFFFE, 0)]:
        raise SystemExit(f"AI Q subtable entries wrong: {q_entries}")
    for i, (want, icon) in enumerate((
            ("HUMAN", 0xFF000894), ("CAT & DOG", 0xFF000895),
            ("OFF", 0xFF000896))):
        p = AI_QMENU_BLOCK + 64 + i * 48
        w0 = u32(p)
        w1, w2 = u32(p + 4), u32(p + 8)
        w4 = u32(p + 16)
        if read_cstr(uc, w0) != "AI AF MODE" or w4 != icon:
            raise SystemExit(f"AI Q props {i} title/icon wrong: {w0:#x}/{w4:#x}")
        if w1 != w2 or read_cstr(uc, w2) != want:
            raise SystemExit(f"AI Q props {i} label wrong")
    if bytes(uc.mem_read(AI_QMENU_BLOCK + 64 + 3 * 48, 48)) != b"\xff" * 48:
        raise SystemExit("AI Q subtable sentinel props wrong")

    # Q proxy table for the live LUT file list.  It must have Q subtable
    # conventions and inherit the live file table entries/properties.
    lqt = table_at(LUT_QMENU_TABLE)
    if (lqt["root"], lqt["menu_type"], lqt["disp_grp"], lqt["pad"],
            lqt["items_per_page"], lqt["flags"], lqt["parent"], lqt["tid"]) != \
            (3, 1, FILE_GRP, 0, 5, 0, QREG_TABLE, 0x4E6):
        raise SystemExit(f"LUT Q subtable header mismatch: {lqt}")
    if "g_ai_lut_info" in hot and "g_file_table" in hot:
        info_commit, info_ft = struct.unpack("<II", uc.mem_read(hot["g_ai_lut_info"], 8))
        if info_commit != hot["gfx_lut_menu_commit_hook"] or \
                info_ft != hot["g_file_table"]:
            raise SystemExit("LUT AI info block does not point at stock callback/file table")
        ft = table_at(info_ft)
        if lqt["entries"] != XT4_LUT_QMENU_ENTRIES or \
                lqt["props"] != XT4_LUT_QMENU_PROPS:
            raise SystemExit("LUT Q proxy entries/props fixed arrays changed")
        if "g_file_props" in hot and "g_file_labels" in hot:
            fps = hot["g_file_props"]
            labels = hot["g_file_labels"]
            uc.mem_write(labels, b"A.CUB".ljust(48, b"\0"))
            uc.mem_write(labels + 48, b"B.CUB".ljust(48, b"\0"))
            for i in range(2):
                ptr = labels + i * 48
                uc.mem_write(fps + i * 48 + 4, struct.pack("<II", ptr, ptr))
            uc.mem_write(LUT_SHARED, struct.pack("<8I",
                                                0x314D554C, 1, 0, 0, 2, 7, 0, 0))
            # The proxy table keeps a fixed 64-row shape before and after the
            # first scan; the live file count is enforced by pred/gate.
            for i in range(64):
                if struct.unpack("<II", uc.mem_read(
                        XT4_LUT_QMENU_ENTRIES + i * 8, 8)) != (i, 0):
                    raise SystemExit(f"LUT Q fixed entry {i} wrong")
            if struct.unpack("<II", uc.mem_read(
                    XT4_LUT_QMENU_ENTRIES + 64 * 8, 8)) != (0x7FFFFFFE, 0):
                raise SystemExit("LUT Q fixed entries sentinel row wrong")
            # The predicate path refreshes labels before the item pred/gate.
            if call(hot["gfx_lut_menu_pred_hook"], FILE_GRP, 0, scratch) != 1 \
                    or u32(scratch) != 0:
                raise SystemExit("AI pred did not trigger LUT Q proxy sync")
            if call(hot["gfx_lut_menu_get_hook"], FILE_GRP, scratch) != 1:
                raise SystemExit("AI get hook swallowed stock LUT group 0x7DB")
            for i, want_name, want_ptr in (
                    (0, "A.CUB", labels), (1, "B.CUB", labels + 48)):
                row = XT4_LUT_QMENU_PROPS + i * 48
                if read_cstr(uc, u32(row)) != "LUT SELECT" or \
                        u32(row + 16) != LUT_Q_ICON:
                    raise SystemExit(
                        f"LUT Q props row {i} title/icon not synced: "
                        f"{u32(row):#x}/{u32(row + 16):#x}")
                if u32(row + 4) != want_ptr or u32(row + 8) != want_ptr or \
                        read_cstr(uc, u32(row + 8)) != want_name:
                    raise SystemExit(f"LUT Q props row {i} label not synced")
            if bytes(uc.mem_read(
                    XT4_LUT_QMENU_PROPS + 64 * 48, 48)) != b"\xff" * 48:
                raise SystemExit("LUT Q props fixed sentinel row wrong")
            # Shrinking the list keeps the fixed entry count, clears stale
            # labels back to a safe fallback, and enforces count via pred.
            uc.mem_write(LUT_SHARED + 16, struct.pack("<II", 1, 8))
            if call(hot["gfx_lut_menu_get_hook"], FILE_GRP, scratch) != 1:
                raise SystemExit("AI get hook swallowed stock LUT group 0x7DB (shrink)")
            if read_cstr(uc, u32(XT4_LUT_QMENU_PROPS + 48)) != "LUT SELECT":
                raise SystemExit("LUT Q disabled-row label was not reset")
            if struct.unpack("<II", uc.mem_read(
                    XT4_LUT_QMENU_ENTRIES + 1 * 8, 8)) != (1, 0) or \
                    struct.unpack("<II", uc.mem_read(
                        XT4_LUT_QMENU_ENTRIES + 64 * 8, 8)) != (0x7FFFFFFE, 0):
                raise SystemExit("LUT Q fixed entries changed after shrink")
            if call(hot["gfx_lut_menu_pred_hook"], FILE_GRP, 1, scratch) != 1 \
                    or u32(scratch) != 3:
                raise SystemExit("LUT Q pred accepted disabled row after shrink")
            uc.mem_write(LUT_SHARED, struct.pack("<8I",
                                                0x314D554C, 1, 0, 0, 0, 0, 0, 0))
    print("Q registry, AI Q subtable, LUT Q proxy OK")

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

    # Parent Q-grid predicates for the two custom grid IDs must be editable
    # regardless of the unrelated stock 0x3CF/0x3D6 state, while all other
    # stock grid IDs continue through the original predicate.
    for grid in (AI_QGRID, LUT_QGRID):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_pred_hook"], IQ_GRP, grid, scratch) != 1 \
                or u32(scratch) != 0:
            raise SystemExit(f"custom Q grid predicate rejected {grid:#x}")
    for grid in (0x43, 0x22, 0x37, 0x36):
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_pred_hook"], IQ_GRP, grid, scratch) != 0:
            raise SystemExit(f"stock Q grid predicate intercepted {grid:#x}")
    print("custom Q grid parent predicates handled; stock grid untouched")

    # Predicate/gate for the AI child group and AF/MF parent row.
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
    for group in (0x416, 0x42D):
        for item in (0x69, 0x6A):
            for mode in (1, 2, 3):
                uc.mem_write(scratch, b"\xff" * 4)
                if call(hot["gfx_lut_menu_gate_hook"], mode, group, item,
                        scratch) != 1 or u32(scratch) != 1:
                    raise SystemExit(
                        f"Fn gate rejected candidate group={group:#x} "
                        f"item={item:#x} mode={mode}")
        uc.mem_write(scratch, b"\xff" * 4)
        if call(hot["gfx_lut_menu_gate_hook"], 1, group, 0x20, scratch) != 0:
            raise SystemExit(f"Fn gate intercepted stock candidate group={group:#x}")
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

    # Opening the folder/file menu arms the deferred scan exactly through the
    # controller hook; no boot-time scan is needed.
    uc.mem_write(LUT_SHARED + 88, b"\0" * 4)
    if u32(LUT_SHARED + 88) != 0:
        raise SystemExit("scan_request did not start cleared")
    uc.mem_write(scratch, b"\xff" * 4)
    if call(hot["gfx_lut_menu_get_hook"], 0x7DA, scratch) != 1 or u32(scratch) != 0:
        raise SystemExit("LUT folder get hook failed")
    if u32(LUT_SHARED + 88) != 1 or u32(LUT_SHARED + 24) != 0:
        raise SystemExit("LUT menu access did not arm the deferred scan")

    # The dispatcher passes a BUTTON NUMBER to 0x0112442C; the original
    # mapper converts it into the actual bound setting ID.  Stub the mapper
    # and feed a button number, so this catches a resolver that compares the
    # button number instead of the mapped setting ID.
    button_no = 0x0D
    def stub_mapper(value: int) -> None:
        uc.mem_write(0x0112442C,
                     struct.pack("<II", 0xE3A00000 | (value & 0xFF),
                                 0xE12FFF1E))
        # Self-modifying test stub: Unicorn caches translated blocks.
        if hasattr(uc, "ctl_flush_tb"):
            uc.ctl_flush_tb()
        elif hasattr(uc, "ctl_remove_cache"):
            uc.ctl_remove_cache(0x0112442C, 0x01124438)

    # Return index 0x42 must be the stock epilogue slot (mov r4,#0; return).
    if u32(0x1FD7988 + 0x42 * 4) != 0x1FD9F38:
        raise SystemExit("assumed Fn/Q safe epilogue index 0x42 changed")
    resolve = af["gfx_ai_af_fn_resolve"]

    # Exercise the real stock Fn assignment gate, commit and readback
    # branches, the real button mapper and the real dispatcher; only the
    # low-level setting storage and button-map helper are stubbed.
    fn_io["active"] = True
    gate_entry = hot.get("gfx_lut_menu_gate_entry")
    if gate_entry is None:
        raise SystemExit("missing gfx_lut_menu_gate_entry")
    for mode in (1, 2, 3):
        for item in (0x69, 0x6A):
            if call(gate_entry, mode, 0x416, item, 0) != 1:
                raise SystemExit(
                    f"real Fn gate entry rejected item={item:#x} mode={mode}")
    for item in (0x69, 0x6A, 0x20):
        expected = call(0x01022F7C, 0x416, item, 0, 1)
        fn_io["captured"] = None
        fn_io["stored"] = expected
        uc.reg_write(UC_ARM_REG_R5, item)
        call(FN_COMMIT_BRANCH, 0, 0, 0, 0)
        if fn_io["captured"] != expected:
            raise SystemExit(
                f"real Fn commit item={item:#x} stored "
                f"{fn_io['captured']} expected {expected:#x}")
        if call(FN_MAPPER, button_no) != (expected & 0xFF):
            raise SystemExit(
                f"real Fn mapper did not return stored binding {expected:#x}")
        uc.reg_write(UC_ARM_REG_R11, STACK + 0xE000)
        fn_io["readback"] = None
        call(FN_READBACK_BRANCH, 0, 0, 0, 0)
        if fn_io["readback"] != item:
            raise SystemExit(
                f"real Fn readback returned {fn_io['readback']}, "
                f"expected {item:#x}")
    uc.mem_write(0x1B7A24B, bytes((button_no,)))
    fn_io["stored"] = SHORTCUT_AI_ID
    uc.mem_write(af["g_ai_af_mode"], b"\x00")
    mark = len(events)
    if call(0x1FD795C, 0) != 0:
        raise SystemExit("real Fn dispatcher did not return through epilogue")
    if uc.mem_read(af["g_ai_af_mode"], 1)[0] != 1 or \
            not any(ev[0] == 0xF3 for ev in events[mark:]):
        raise SystemExit("real Fn dispatcher did not execute AI shortcut")
    fn_io["active"] = False
    print("real Fn gate/commit/readback/mapper/dispatcher chain OK")

    stub_mapper(0x20)
    if call(resolve, button_no) != 0x20:
        raise SystemExit("Fn shortcut resolver broke stock setting ID mapping")
    mode_addr = af["g_ai_af_mode"]
    uc.mem_write(mode_addr, b"\x00")
    stub_mapper(SHORTCUT_AI_ID)
    mark = len(events)
    ai_ret = call(resolve, button_no)
    if ai_ret != 0x42:
        raise SystemExit(
            f"AI shortcut returned {ai_ret:#x}, expected safe epilogue 0x42")
    if uc.mem_read(mode_addr, 1)[0] != 1 or \
            not any(ev[0] == 0xF3 for ev in events[mark:]):
        raise SystemExit("AI shortcut did not toggle mode/log F3")

    # Drive the real stock Fn/Q dispatcher: button byte in [0x1B79D80+0x4cb],
    # mapper returns 0x69, resolver executes the shortcut and returns 0x42,
    # dispatcher falls into its stock epilogue and returns 0.
    uc.mem_write(0x1B7A24B, bytes((button_no,)))
    stub_mapper(SHORTCUT_AI_ID)
    uc.mem_write(mode_addr, b"\x00")
    mark = len(events)
    if call(0x1FD795C, 0) != 0:
        raise SystemExit("stock Fn/Q dispatcher did not return through epilogue")
    if uc.mem_read(mode_addr, 1)[0] != 1 or \
            not any(ev[0] == 0xF3 for ev in events[mark:]):
        raise SystemExit("stock Fn/Q dispatcher did not execute AI shortcut")

    # LUT shortcut with an unscanned list must request a scan and leave the
    # selection alone.
    stub_mapper(SHORTCUT_LUT_ID)
    uc.mem_write(LUT_SHARED, struct.pack("<8I",
                                        0x314D554C, 1, 0, 0, 0, 1, 0, 0))
    uc.mem_write(LUT_SHARED + 88, b"\0" * 4)
    mark = len(events)
    if call(resolve, button_no) != 0x42:
        raise SystemExit("LUT shortcut did not return the safe epilogue index")
    if u32(LUT_SHARED + 88) != 1 or u32(LUT_SHARED + 16) != 0 or \
            u32(LUT_SHARED + 24) != 0:
        raise SystemExit("LUT shortcut did not request a deferred scan")
    if not events[mark:] or events[-1][:5] != (0xF6, 0, 0, 1, 1):
        raise SystemExit(f"LUT shortcut scan log wrong: {events[mark:]}")

    # With two scanned files, the shortcut cycles file 0 -> file 1 through the
    # controller commit callback and updates the shared selected name.
    labels_addr = hot["g_file_labels"]
    uc.mem_write(labels_addr, b"A.CUB".ljust(48, b"\0"))
    uc.mem_write(labels_addr + 48, b"B.CUB".ljust(48, b"\0"))
    uc.mem_write(LUT_SHARED, struct.pack("<8I",
                                        0x314D554C, 1, 0, 0, 2, 1, 0, 0))
    uc.mem_write(LUT_SHARED + 88, b"\0" * 4)
    uc.mem_write(LUT_SHARED + 40, b"A.CUB".ljust(48, b"\0"))
    mark = len(events)
    if call(resolve, button_no) != 0x42:
        raise SystemExit("LUT shortcut cycle failed")
    if u32(LUT_SHARED + 12) != 1 or u32(LUT_SHARED + 20) <= 1 or \
            read_cstr(uc, LUT_SHARED + 40) != "B.CUB":
        raise SystemExit("LUT shortcut did not cycle to B.CUB")
    if not events[mark:] or events[-1][:5] != (0xF6, 1, 2, 1, 0):
        raise SystemExit(f"LUT shortcut cycle log wrong: {events[mark:]}")

    # While a scan is in progress the shortcut must not touch the old label
    # list or cycle its index.
    uc.mem_write(LUT_SHARED, struct.pack("<8I",
                                        0x314D554C, 1, 0, 1, 2, 3, 1, 0))
    uc.mem_write(LUT_SHARED + 88, b"\0" * 4)
    mark = len(events)
    if call(resolve, button_no) != 0x42:
        raise SystemExit("LUT shortcut scan-in-progress path failed")
    if u32(LUT_SHARED + 12) != 1 or u32(LUT_SHARED + 24) != 1:
        raise SystemExit("LUT shortcut modified selection during scan")
    if not events[mark:] or events[-1][:5] != (0xF6, 1, 2, 1, 1):
        raise SystemExit(f"LUT shortcut scan-in-progress log wrong: {events[mark:]}")
    print("Fn/Q shortcut resolver + LUT selection cycle OK")

    # Q native conversion hook at 0x01022F84 (inside the stock wrapper at
    # 0x01022F7C).  The wrapper's stack frame must stay intact and the
    # resolver must only touch the custom rows.
    def stub_convert(value: int = 0x77) -> None:
        uc.mem_write(0x01121F5C,
                     struct.pack("<II", 0xE3A00000 | (value & 0xFF),
                                 0xE12FFF1E))
        # Self-modifying test stub: Unicorn caches translated blocks.
        if hasattr(uc, "ctl_flush_tb"):
            uc.ctl_flush_tb()
        elif hasattr(uc, "ctl_remove_cache"):
            uc.ctl_remove_cache(0x01121F5C, 0x01121F68)

    convert_wrapper = 0x01022F7C
    error_flag = 0x01786AAC
    stub_convert()
    # Forward and reverse rows across the candidate-table groups (0x30A and
    # layout groups 0x30B/0x31A) and the grid-table group (9).
    for args, want, name in (
            ((0x30A, 0x02, 0, 1), 0x10, "candidate AI -> config"),
            ((0x30A, 0x23, 0, 1), 0x1F, "candidate LUT -> config"),
            ((0x30A, 0x10, 1, 0), 0x02, "config -> candidate AI"),
            ((0x30A, 0x1F, 1, 0), 0x23, "config -> candidate LUT"),
            ((0x30B, 0x02, 0, 1), 0x10, "layout candidate AI -> config"),
            ((0x31A, 0x1F, 1, 0), 0x23, "layout config -> candidate LUT"),
            ((0x332, 0x02, 0, 1), 0x10, "video candidate AI -> config"),
            ((0x332, 0x23, 0, 1), 0x1F, "video candidate LUT -> config"),
            ((0x332, 0x10, 1, 0), 0x02, "video config -> candidate AI"),
            ((0x332, 0x1F, 1, 0), 0x23, "video config -> candidate LUT"),
            ((0x416, 0x69, 0, 1), 0x69, "Fn candidate AI -> binding"),
            ((0x416, 0x6A, 0, 1), 0x6A, "Fn candidate LUT -> binding"),
            ((0x416, 0x69, 1, 0), 0x69, "Fn binding AI -> candidate"),
            ((0x416, 0x6A, 1, 0), 0x6A, "Fn binding LUT -> candidate"),
            ((0x42D, 0x69, 0, 1), 0x69, "Fn edge group AI -> binding"),
            ((0x42D, 0x6A, 1, 0), 0x6A, "Fn edge group LUT -> candidate")):
        uc.mem_write(error_flag, b"\x01")
        got = call(convert_wrapper, *args)
        if got != want:
            raise SystemExit(
                f"Q convert {name} returned {got:#x}, want {want:#x}")
        if uc.mem_read(error_flag, 1)[0] != 0:
            raise SystemExit(f"Q convert {name} did not clear the error flag")
    # Unsupported directions and stock inputs must reach the original
    # converter with all four argument registers intact.
    for args, r2_out, r3_out, name in (
            ((0x30A, 0x02, 0, 2), 0, 2, "candidate column 2"),
            ((0x30A, 0x20, 0, 1), 0, 1, "stock candidate"),
            ((9, 0x10, 1, 0), 1, 0, "stock grid AI config stays stock"),
            ((9, 0x1F, 1, 0), 1, 0, "stock grid LUT config stays stock"),
            ((0x416, 0x20, 0, 1), 0, 1, "Fn stock candidate"),
            ((0x416, 0x69, 0, 2), 0, 2, "Fn unsupported direction"),
            ((0x416, 0x6A, 2, 0), 2, 0, "Fn unsupported column"),
            ((0x123, 0x456, 2, 3), 2, 3, "unrelated group")):
        got = call(convert_wrapper, *args)
        if got != 0x77:
            raise SystemExit(
                f"Q convert fallback {name} returned {got:#x}, want 0x77")
        if uc.reg_read(UC_ARM_REG_R2) != r2_out or \
                uc.reg_read(UC_ARM_REG_R3) != r3_out:
            raise SystemExit(f"Q convert fallback {name} clobbered r2/r3")
    print("Q conversion hook forward/reverse/fallback OK")

    print("AI AF menu hook tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
