#!/usr/bin/env python3
"""FujiMod application-start regression for the AI AF MODE menu row.

Navigates AF/MF SETTING -> first row AI AF MODE -> OFF and checks that the
stock menu engine reaches the new child table and commits item 2 into the
fixed AI mode state.  Also dumps the AF/MF extension built in the reserved AI
BSS-range block.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from test_lut_menu_emulator import (  # noqa: E402
    load_symbols, make_cube, verify_elf_matches,
)

AI_MENU_BLOCK = 0x045DF000
AFMF_ENTRIES = 0x045DF100
AI_MODE_GRP = 0x7DE
SHARED_ADDR = 0x0450FF00


def ai_off_actions() -> list[dict]:
    """AF/MF SETTING first row -> AI AF MODE -> item 2 (OFF)."""
    actions = [
        {"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 7700, "press": {"control": "LEFT", "hold_ms": 100}},
        {"at_ms": 8200, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 8800, "press": {"control": "RIGHT", "hold_ms": 100}},
        # RIGHT enters AF/MF SETTING with its first row (AI AF MODE) selected;
        # EXE_M opens that row's value list directly.
        {"at_ms": 10000, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 11500, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 12100, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 13000, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 14500, "press": {"control": "DISP_B", "hold_ms": 100}},
        {"at_ms": 15500, "press": {"control": "S1", "hold_ms": 800}},
        {"at_ms": 17500, "press": {"control": "S2", "hold_ms": 150}},
    ]
    return actions


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    ap.add_argument("--lut-elf", type=Path, required=True)
    ap.add_argument("--af-elf", type=Path, required=True)
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"))
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-ai-menu-emu"))
    ap.add_argument("--seconds", type=int, default=24)
    ap.add_argument("--wall-seconds", type=int, default=400)
    args = ap.parse_args()

    args.ffboot = args.ffboot.resolve()
    args.hotswap_elf = args.hotswap_elf.resolve()
    args.lut_elf = args.lut_elf.resolve()
    args.af_elf = args.af_elf.resolve()
    args.work.mkdir(parents=True, exist_ok=True)
    work = args.work / f"run-{os.getpid()}-{int(time.time() * 1000)}"
    work.mkdir(parents=True)
    print(f"work dir: {work}", flush=True)
    verify_elf_matches(args.ffboot, args.hotswap_elf, "hotswap")
    verify_elf_matches(args.ffboot, args.lut_elf, "lut")

    hot = load_symbols(args.hotswap_elf)
    af = load_symbols(args.af_elf)
    mode_addr = af["g_ai_af_mode"]
    dbg_addr = hot["g_lut_menu_dbg"]
    dump_spec = ";".join([
        f"0x{mode_addr:x}:0x10",
        f"0x{dbg_addr:x}:0x40",
        f"0x{SHARED_ADDR:x}:0x58",
        f"0x{AI_MENU_BLOCK:x}:0x600",
    ])

    handoff = args.emo / "official-setup-dump-out/dump-10aec.bin"
    base_plan = json.loads((args.emo / "p0-safe-plan.json").read_text("utf-8"))
    plan = {
        "configuration_id": "xt4-212",
        "flash": str(args.emo / "official-setup-nor.bin"),
        "images": [
            {"address": 0, "file": str(args.ffboot),
             "sha256": hashlib.sha256(args.ffboot.read_bytes()).hexdigest()},
            {"address": 0x10AEC, "file": str(handoff),
             "sha256": hashlib.sha256(handoff.read_bytes()).hexdigest()},
        ],
        "board": base_plan["board"],
    }
    plan_path = work / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")

    card_dir = work / "card"
    (card_dir / "LT1").mkdir(parents=True)
    bw = card_dir / "LT1/BW.CUB"
    bw.write_bytes((ROOT / "luts/BW.CUB").read_bytes())
    warm = card_dir / "LT1/PORTRA.CUB"
    make_cube(warm, name="XT4 AI MENU WARM", red_scale=1.05, red_offset=0.02,
              blue_scale=0.95)
    files = {
        "LT1/BW.CUB": {"source": str(bw)},
        "LT1/PORTRA.CUB": {"source": str(warm)},
    }
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": {"present": True, "files": files},
        "engine": "unicorn",
    }
    camera_path = work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n", encoding="utf-8")
    actions_path = work / "actions-ai-off.json"
    actions_path.write_text(json.dumps(ai_off_actions(), indent=1) + "\n",
                            encoding="utf-8")
    out = work / "out-ai-off"
    cmd = [
        str(args.emulator.resolve()), "boot", "--camera", str(camera_path),
        "--seconds", str(args.seconds),
        "--wall-seconds", str(args.wall_seconds),
        "--output", str(out), "--actions", str(actions_path),
        "--dump", dump_spec,
    ]
    print("+ ai_off: " + " ".join(cmd), flush=True)
    log = work / "run-ai-off.log"
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        print((log.read_text("utf-8", "replace"))[-3000:])
        raise SystemExit(f"emulator exit {proc.returncode}")

    def dump(addr: int, size: int) -> bytes:
        path = out / f"dump-{addr:x}.bin"
        if not path.exists():
            raise SystemExit(f"missing dump {path.name} in {out}")
        raw = path.read_bytes()
        if len(raw) < size:
            raise SystemExit(f"short dump {path.name}: {len(raw)} < {size}")
        return raw[:size]

    mode = dump(mode_addr, 1)[0]
    dbg = struct.unpack("<16I", dump(dbg_addr, 0x40))
    block = dump(AI_MENU_BLOCK, 0x600)
    table0 = struct.unpack_from("<HHHHIIIIII", block, 0)
    entries = [struct.unpack_from("<II", block, 32 + i * 8) for i in range(4)]
    afmf_first = struct.unpack_from("<II", block, AFMF_ENTRIES - AI_MENU_BLOCK)
    print(f"AI mode={mode} menu_dbg={dbg}", flush=True)
    print(f"AI table={table0} entries={entries} afmf_first={afmf_first}", flush=True)
    failures = []
    if mode != 2:
        failures.append(f"AI mode={mode}, expected 2 (OFF)")
    if not (dbg[7] and dbg[8]):
        failures.append(f"AI menu commit hooks did not run: {dbg[:14]}")
    if (table0[0], table0[2], table0[6], table0[9]) != (0x59, AI_MODE_GRP, 0x01512D08, 0x4E5):
        failures.append(f"AI child table header wrong: {table0}")
    expected_entries = [(0, 0), (1, 0), (2, 0), (0x7FFFFFFE, 0)]
    if entries != expected_entries:
        failures.append(f"AI child entries wrong: {entries}")
    if afmf_first != (0x1E6, AI_MENU_BLOCK):
        failures.append(f"AF/MF first row is not AI AF MODE: {afmf_first}")
    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print(f"out dir: {out}")
    print("AF/MF first-row AI AF MODE emulator test OK (AI AF MODE -> OFF)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
