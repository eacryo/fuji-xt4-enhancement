#!/usr/bin/env python3
"""Emulator regression for the X-T4 experimental on-camera LUT menu.

The firmware extends the IMAGE QUALITY menu with three rows and installs
function-entry hooks on the stock menu engine.  This test boots the image in
FujiMod's application-start emulator, drives UP/DOWN/OK to each row, changes
the selected value, and checks the controller-BSS menu state and hook counters.
It does not operate a camera and does not replace visual inspection of the
saved screenshots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    symbols = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path,
                    default=Path("/tmp/xt4-hs-build-menu/hotswap.elf"))
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"))
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-lut-menu-test"))
    ap.add_argument("--seconds", type=int, default=14)
    ap.add_argument("--wall-seconds", type=int, default=420)
    args = ap.parse_args(argv)

    symbols = load_symbols(args.hotswap_elf)
    dbg_addr = symbols["g_lut_menu_dbg"]
    mode_addr = symbols["g_lut_menu_mode"]
    folder_addr = symbols["g_lut_menu_folder"]
    file_addr = symbols["g_lut_menu_file"]
    if not (mode_addr + 4 == folder_addr and folder_addr + 4 == file_addr):
        raise SystemExit("menu state symbols are not contiguous")
    dump = f"0x{dbg_addr:x}:0x40;0x{mode_addr:x}:0x0C"
    args.work.mkdir(parents=True, exist_ok=True)
    work = args.work / f"run-{int(time.time() * 1000)}"
    work.mkdir(parents=True)

    emo = args.emo
    handoff = emo / "official-setup-dump-out/dump-10aec.bin"
    base_plan = json.loads((emo / "p0-safe-plan.json").read_text("utf-8"))
    plan = {
        "configuration_id": "xt4-212",
        "flash": str(emo / "official-setup-nor.bin"),
        "images": [
            {"address": 0, "file": str(args.ffboot.resolve()),
             "sha256": hashlib.sha256(args.ffboot.read_bytes()).hexdigest()},
            {"address": 0x10AEC, "file": str(handoff),
             "sha256": hashlib.sha256(handoff.read_bytes()).hexdigest()},
        ],
        "board": base_plan["board"],
    }
    plan_path = work / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1) + "\n", "utf-8")

    # A representative card: LT1/BW.CUB and a config.  The menu file list is
    # still a static prototype list; this only supplies the boot LUT fixture.
    card_dir = work / "card"
    (card_dir / "LT1").mkdir(parents=True)
    bw = card_dir / "LT1/BW.CUB"
    bw.write_bytes((ROOT / "luts/BW.CUB").read_bytes())
    cfg = work / "LUT.CFG"
    cfg.write_text("LT1\\BW.CUB\n", "utf-8")
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": {"present": True, "files": {
            "LUT.CFG": {"source": str(cfg)},
            "LT1/LUT.CUB": {"source": str(bw)},
        }},
        "engine": "unicorn",
    }
    camera_path = work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n", "utf-8")

    def actions_for(downs: int) -> list[dict]:
        actions = [{"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}}]
        at = 8000
        for _ in range(downs):
            actions.append({"at_ms": at, "press": {"control": "DOWN", "hold_ms": 100}})
            at += 600
        # The following timings match the emulator runs used to capture the
        # three menu screenshots: open selected list, move to option 1, commit.
        actions += [
            {"at_ms": 11500, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 12500, "press": {"control": "DOWN", "hold_ms": 100}},
            {"at_ms": 13500, "press": {"control": "EXE_M", "hold_ms": 100}},
        ]
        return actions

    # Starting cursor is IMAGE SIZE.  Four/five/six DOWNs reach the three rows.
    cases = [("mode", 4, 1), ("folder", 5, 2), ("file", 6, 3)]
    failures = []
    for name, downs, state_index in cases:
        out = work / f"out-{name}"
        actions_path = work / f"actions-{name}.json"
        actions_path.write_text(json.dumps(actions_for(downs), indent=1) + "\n", "utf-8")
        cmd = [
            str(args.emulator), "boot", "--camera", str(camera_path),
            "--seconds", str(args.seconds), "--wall-seconds", str(args.wall_seconds),
            "--output", str(out), "--actions", str(actions_path), "--dump", dump,
        ]
        print(f"+ {name}: " + " ".join(cmd), flush=True)
        log = work / f"run-{name}.log"
        with log.open("w", encoding="utf-8") as fh:
            proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
        if proc.returncode != 0:
            failures.append(f"{name}: emulator exit {proc.returncode} (see {log})")
            continue
        state_dump = out / f"dump-{mode_addr:x}.bin"
        dbg_dump = out / f"dump-{dbg_addr:x}.bin"
        if not state_dump.exists() or not dbg_dump.exists():
            failures.append(f"{name}: missing state dump")
            continue
        state = struct.unpack("<3I", state_dump.read_bytes()[:12])
        dbg = struct.unpack("<16I", dbg_dump.read_bytes()[:64])
        expected = [0, 0, 0]
        expected[state_index - 1 if state_index < 3 else 2] = 1
        print(f"  state={state} dbg={dbg}", flush=True)
        if state[0] != (1 if state_index == 1 else 0) or \
           state[1] != (1 if state_index == 2 else 0) or \
           state[2] != (1 if state_index == 3 else 0):
            failures.append(f"{name}: expected selected value 1, state={state}")
        if dbg[0] != 1 or dbg[9] != 9:
            failures.append(f"{name}: menu init did not complete ({dbg[0]}/{dbg[9]})")
        if dbg[2] == 0 or dbg[4] == 0 or dbg[6] == 0 or dbg[8] == 0:
            failures.append(f"{name}: menu hooks did not see the custom rows ({dbg[2:9]})")
        screenshots = sorted(out.glob("bank1-*.png"))
        print(f"  screenshots={len(screenshots)}", flush=True)
        if not screenshots:
            failures.append(f"{name}: emulator produced no screenshots")

    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("LUT menu emulator test OK (mode/folder/file)")
    print(f"evidence dir: {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
