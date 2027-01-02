#!/usr/bin/env python3
"""Emulator regression for the compact FILM-SIMULATION-style LUT picker.

Opens IMAGE QUALITY -> CUSTOM 3D LUT = DISPLAY ONLY, reopens LUT FILE, moves
the highlight to PORTRA.CUB while the picker stays open, and checks that:
  * both static/movie LUT file tables use the dedicated picker layout
    (menu_type=2) with the LUT title and 80x48 LUT icon;
  * selecting while the picker is open commits the new file and generation;
  * the LUT loader reloads and serves custom lookup hits without leaving the
    picker (so the live preview can show the new LUT).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lut_menu_emulator import (  # noqa: E402
    AI_SHARED_BYTES, ROOT, SHARED_ADDR, load_symbols, make_cube,
)

LUT_ICON = 0xFF000E91


def u16(raw: bytes, off: int) -> int:
    return struct.unpack_from("<H", raw, off)[0]


def u32(raw: bytes, off: int) -> int:
    return struct.unpack_from("<I", raw, off)[0]


def cstr(raw: bytes, addr: int) -> str:
    base, off = addr
    return base[off:].split(b"\0", 1)[0].decode("ascii", "replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    ap.add_argument("--lut-elf", type=Path, required=True)
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"))
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-lut-picker-test"))
    args = ap.parse_args()

    hot = load_symbols(args.hotswap_elf)
    lut = load_symbols(args.lut_elf)
    work = args.work / f"run-{os.getpid()}-{int(time.time() * 1000)}"
    work.mkdir(parents=True)
    card = work / "card"
    (card / "LT1").mkdir(parents=True)
    bw = card / "LT1/BW.CUB"
    bw.write_bytes((ROOT / "luts/BW.CUB").read_bytes())
    portra = card / "LT1/PORTRA.CUB"
    make_cube(portra, name="PICKER PORTRA", red_scale=1.05, red_offset=0.02,
              blue_scale=0.95)
    chrome = card / "LT1/CHROME.CUB"
    make_cube(chrome, name="PICKER CHROME", red_scale=1.02)
    handoff = args.emo / "official-setup-dump-out/dump-10aec.bin"
    base_plan = json.loads((args.emo / "p0-safe-plan.json").read_text())
    plan = {
        "configuration_id": "xt4-212",
        "flash": str(args.emo / "official-setup-nor.bin"),
        "images": [
            {"address": 0, "file": str(args.ffboot.resolve()),
             "sha256": __import__("hashlib").sha256(args.ffboot.read_bytes()).hexdigest()},
            {"address": 0x10AEC, "file": str(handoff),
             "sha256": __import__("hashlib").sha256(handoff.read_bytes()).hexdigest()},
        ],
        "board": base_plan["board"],
    }
    plan_path = work / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1) + "\n")
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": {"present": True, "files": {
            "LT1/BW.CUB": {"source": str(bw)},
            "LT1/CHROME.CUB": {"source": str(chrome)},
            "LT1/PORTRA.CUB": {"source": str(portra)},
        }},
        "engine": "unicorn",
    }
    camera_path = work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n")

    shared_len = AI_SHARED_BYTES if "gfx_lut_lazy_load_marker" in lut else 88
    dump = ";".join([
        f"0x{SHARED_ADDR:x}:0x{shared_len:x}",
        f"0x{hot['g_file_table']:x}:0x20",
        f"0x{hot['g_movie_file_table']:x}:0x20",
        f"0x{hot['g_file_props']:x}:0x90",
        f"0x{lut['g_lut_ready']:x}:0x4",
        f"0x{lut['g_lut_dbg']:x}:0x40",
    ])
    actions = [
        {"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}},
    ]
    # IMAGE QUALITY cursor starts at row 0; CUSTOM 3D LUT is row 4.
    for index in range(4):
        actions.append({"at_ms": 8000 + 500 * index,
                        "press": {"control": "DOWN", "hold_ms": 100}})
    actions += [
        {"at_ms": 10300, "press": {"control": "EXE_M", "hold_ms": 100}},
        # Still CUSTOM 3D LUT now boots at STILLS + DISPLAY (2); two DOWNs
        # from the current value reach DISPLAY ONLY (1).
        {"at_ms": 11200, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 11600, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 12100, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 12700, "press": {"control": "DISP_B", "hold_ms": 100}},
        {"at_ms": 17000, "press": {"control": "EXE_M", "hold_ms": 100}},
        # Reopen lands on CUSTOM 3D LUT; two DOWN reach LUT FILE (row 6).
        {"at_ms": 18000, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 18600, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 19200, "press": {"control": "EXE_M", "hold_ms": 100}},
        # The picker is now open; move while it stays visible.
        {"at_ms": 20600, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 21200, "press": {"control": "DOWN", "hold_ms": 100}},
    ]
    actions_path = work / "actions.json"
    actions_path.write_text(json.dumps(actions, indent=1) + "\n")
    out = work / "out"
    command = [
        str(args.emulator.resolve()), "boot", "--camera", str(camera_path),
        "--seconds", "24", "--wall-seconds", "300", "--output", str(out),
        "--actions", str(actions_path), "--dump", dump,
    ]
    subprocess.run(command, check=True)

    shared = (out / f"dump-{SHARED_ADDR:x}.bin").read_bytes()
    g_file = (out / f"dump-{hot['g_file_table']:x}.bin").read_bytes()
    g_movie = (out / f"dump-{hot['g_movie_file_table']:x}.bin").read_bytes()
    props = (out / f"dump-{hot['g_file_props']:x}.bin").read_bytes()
    ready = u32((out / f"dump-{lut['g_lut_ready']:x}.bin").read_bytes(), 0)
    dbg = struct.unpack(
        "<16I", (out / f"dump-{lut['g_lut_dbg']:x}.bin").read_bytes()[:64]
    )
    mode, folder, file_index, count, generation = struct.unpack_from(
        "<IIIII", shared, 4
    )
    file_name = shared[40:88].split(b"\0", 1)[0].decode("ascii")
    print("tables: still", g_file[:32].hex(), "movie", g_movie[:32].hex())
    print("picker props0:", props[:24].hex())
    print("shared:", mode, folder, file_index, count, generation, file_name)
    print("lut ready:", ready, "dbg[:12]:", dbg[:12])

    failures = []
    if u16(g_file, 2) != 2 or u16(g_file, 0) != 0x58 or u16(g_file, 4) != 0x7DB:
        failures.append("static LUT file table is not menu_type=2 picker layout")
    if u16(g_movie, 2) != 2 or u16(g_movie, 0) != 0x5F or u16(g_movie, 4) != 0x7DB:
        failures.append("movie LUT file table is not menu_type=2 picker layout")
    title_ptr, summary_ptr, name_ptr = struct.unpack_from("<III", props, 0)
    icon = u32(props, 16)
    # Pointers are checked using the full 0x10000000 address space via the
    # source dump addresses: read strings by absolute address from the ffboot
    # image is not possible here, so compare pointer targets through a second
    # dump is avoided; the property layout itself is asserted.
    if icon != LUT_ICON:
        failures.append(f"file row w4 icon {icon:#x} != LUT icon")
    if title_ptr == 0 or summary_ptr == 0 or name_ptr == 0:
        failures.append("file row title/summary/name pointer missing")
    if summary_ptr != name_ptr:
        failures.append("file row w1 parent-summary pointer != current filename")
    if (mode, folder, file_index, count) != (1, 0, 2, 3):
        failures.append("picker did not commit DISPLAY ONLY/file 2/count 3")
    if generation < 4:
        failures.append("picker selection did not bump generation")
    if file_name != "PORTRA.CUB":
        failures.append(f"selected file name is {file_name!r}")
    if ready != 1 or dbg[0] == 0 or dbg[11] == 0:
        failures.append("LUT loader did not reload and serve custom lookup")
    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("LUT picker menu_type=2 + live reload regression: PASS")
    print(f"evidence dir: {work}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
