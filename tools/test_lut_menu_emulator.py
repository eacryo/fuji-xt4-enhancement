#!/usr/bin/env python3
"""Emulator regression for the X-T4 on-camera LUT menu and live reload.

The fixed hotswap controller extends IMAGE QUALITY with CUSTOM 3D LUT, LUT
FOLDER and LUT FILE.  It scans real ``.CUB`` entries in ``LT1``..``LT64`` on
the virtual SD card and publishes the selection in a shared block; the LUT
module watches that block and reloads without a reboot.  This test boots the
image in FujiMod's application-start emulator and checks three cases:

* stills:  LT1 is really scanned (two CUB files, junk and folder entries are
           skipped), STILLS + DISPLAY loads the first sorted file and both
           stock lookup destination views match our table;
* display: DISPLAY ONLY loads the table, the monitor view matches it and the
           still view stays at the OFF-mode baseline instead of the custom LUT;
* folder/file: switching to LT2 rescans the folder, selecting its second file
           reloads that file, and the final table belongs to the chosen file.

It does not operate a camera.  Pass --hotswap-elf and --lut-elf from the same
build as --ffboot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED_ADDR = 0x0450FF00
SHARED_BYTES = 88
DEST_ADDR = 0x0277539C
VIEW_BYTES = 0x8000
LUT_NAME_BYTES = 48
TABLE_BYTES = 0x8000
LUT_DBG = [
    "ATTEMPTS", "DRIVE_OK", "OPEN_OK", "READ_OK", "BYTES", "PARSE_RC",
    "HITS_ENABLE", "HITS_PARAM", "HITS_HELPER", "HITS_COUNT", "HITS_PTR",
    "HITS_CUSTOM", "HITS_CLOSE_FAIL", "TASK_CREATED", "TABLE_PTR", "READY",
]


def load_symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or "/opt/homebrew/opt/llvm/bin/llvm-nm"
    if not Path(nm).exists():
        nm = "nm"
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    symbols = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def verify_elf_matches(ffboot: Path, elf: Path, label: str) -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    from patch_ffboot import parse_segments  # noqa: E402
    boot = ffboot.read_bytes()
    for seg in parse_segments(elf.read_bytes()):
        if not seg["filesz"]:
            continue
        addr = seg["address"]
        if boot[addr:addr + seg["filesz"]] != seg["payload"]:
            raise SystemExit(
                f"{label} {elf} does not match {ffboot} at {addr:#x}; "
                "use ELFs from the same build as --ffboot"
            )


def make_cube(path: Path, *, name: str, n: int = 16,
              red_scale: float = 1.0, red_offset: float = 0.0,
              blue_scale: float = 1.0) -> None:
    lines = [f'TITLE "{name}"', f"LUT_3D_SIZE {n}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0", ""]
    for b in range(n):
        for g in range(n):
            for r in range(n):
                rr, gg, bb = r / (n - 1), g / (n - 1), b / (n - 1)
                ro = min(1.0, max(0.0, rr * red_scale + red_offset))
                bo = min(1.0, max(0.0, bb * blue_scale))
                lines.append(f"{ro:.6f} {gg:.6f} {bo:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_generated_table(raw: bytes, *, red_scale: float, red_offset: float,
                          blue_scale: float, label: str) -> list[str]:
    bad = 0
    for i in range(4096):
        r, g, b = (i & 15) / 15, ((i >> 4) & 15) / 15, ((i >> 8) & 15) / 15
        exp = (
            round(min(1.0, max(0.0, r * red_scale + red_offset)) * 4095),
            round(g * 4095),
            round(min(1.0, max(0.0, b * blue_scale)) * 4095),
            0,
        )
        got = struct.unpack_from("<4H", raw, i * 8)
        if any(abs(got[j] - exp[j]) > 2 for j in range(3)):
            bad += 1
    if bad:
        return [f"{label}: {bad} generated-table nodes differ from expected"]
    return []


def check_bw_table(raw: bytes) -> list[str]:
    nodes = [struct.unpack_from("<4H", raw, i * 8) for i in range(4096)]
    errors = []
    if any(n[0] != n[1] or n[1] != n[2] for n in nodes):
        errors.append("BW table has a non-neutral node")
    if nodes[0][0] != 0 or nodes[4095][0] != 4095:
        errors.append(f"BW endpoints {nodes[0][0]},{nodes[4095][0]} expected 0,4095")
    if abs(nodes[15][0] - round(0.2126 * 4095)) > 2:
        errors.append(f"BW red node {nodes[15][:3]} expected ~{round(0.2126 * 4095)}")
    return errors


def word(raw: bytes, addr: int, base: int = 0) -> int:
    return struct.unpack_from("<I", raw, addr - base)[0]


def parse_shared(raw: bytes) -> dict:
    fields = struct.unpack_from("<8I", raw, 0)
    return {
        "magic": fields[0], "mode": fields[1], "folder": fields[2],
        "file": fields[3], "file_count": fields[4], "generation": fields[5],
        "scan_pending": fields[6],
        "folder_name": raw[32:40].split(b"\0", 1)[0].decode("ascii", "replace"),
        "file_name": raw[40:88].split(b"\0", 1)[0].decode("ascii", "replace"),
    }


def menu_actions(downs_for_mode: int, *, shutter: bool) -> list[dict]:
    actions = [{"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}}]
    actions += [{"at_ms": 8000 + 600 * i,
                 "press": {"control": "DOWN", "hold_ms": 100}} for i in range(4)]
    actions += [{"at_ms": 11500, "press": {"control": "EXE_M", "hold_ms": 100}}]
    for i in range(downs_for_mode):
        actions.append({"at_ms": 12500 + 400 * i,
                        "press": {"control": "DOWN", "hold_ms": 100}})
    actions += [
        {"at_ms": 13500, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 14500, "press": {"control": "DISP_B", "hold_ms": 100}},
    ]
    if shutter:
        actions += [
            {"at_ms": 16000, "press": {"control": "S1", "hold_ms": 800}},
            {"at_ms": 18000, "press": {"control": "S2", "hold_ms": 150}},
        ]
    return actions


def folder_file_actions() -> list[dict]:
    actions = menu_actions(2, shutter=False)
    # After the mode commit the cursor is back on CUSTOM 3D LUT (row 5).
    actions += [
        {"at_ms": 14500, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 15500, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 16500, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 17500, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 19500, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 20500, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 21500, "press": {"control": "DOWN", "hold_ms": 100}},
        {"at_ms": 22500, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 24500, "press": {"control": "DISP_B", "hold_ms": 100}},
    ]
    return actions


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    ap.add_argument("--lut-elf", type=Path, required=True)
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"))
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-lut-menu-test"))
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--wall-seconds", type=int, default=500)
    args = ap.parse_args(argv)

    args.ffboot = args.ffboot.resolve()
    args.hotswap_elf = args.hotswap_elf.resolve()
    args.lut_elf = args.lut_elf.resolve()
    args.emulator = args.emulator.resolve()
    args.emo = args.emo.resolve()
    args.work.mkdir(parents=True, exist_ok=True)
    work = args.work / f"run-{os.getpid()}-{int(time.time() * 1000)}"
    work.mkdir(parents=True)
    print(f"work dir: {work}", flush=True)

    hot = load_symbols(args.hotswap_elf)
    lut = load_symbols(args.lut_elf)
    verify_elf_matches(args.ffboot, args.hotswap_elf, "hotswap")
    verify_elf_matches(args.ffboot, args.lut_elf, "lut")
    dbg_addr = hot["g_lut_menu_dbg"]
    lut_dbg_addr = lut["g_lut_dbg"]
    ready_addr = lut["g_lut_ready"]
    started_addr = lut["g_lut_started"]
    table_addr = lut["g_lut_table"]
    guard_start = min(lut_dbg_addr, ready_addr, started_addr)
    dump_spec = ";".join([
        f"0x{SHARED_ADDR:x}:0x{SHARED_BYTES:x}",
        f"0x{dbg_addr:x}:0x40",
        f"0x{guard_start:x}:0x50",
        f"0x{table_addr:x}:0x{TABLE_BYTES:x}",
        f"0x{DEST_ADDR:x}:0x{2 * VIEW_BYTES:x}",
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

    # A realistic LT1/LT2 card.  README.TXT and the HIDE.CUB directory must not
    # appear in the list even though they live beside the LUTs.  We do not put
    # an AppleDouble ._*.CUB file into the virtual FAT card: the emulator
    # exposes its 8.3 alias (_BW~1.CUB), which looks like a normal LUT; on the
    # real exFAT camera the long ._ name is skipped by the scan task.
    # PORTRA.CUB is a generated 16^3 warm pattern
    # distinct from BW.CUB, so reloads can be identified from table content.
    card_dir = work / "card"
    (card_dir / "LT1").mkdir(parents=True)
    (card_dir / "LT2").mkdir(parents=True)
    bw = card_dir / "LT1/BW.CUB"
    bw.write_bytes((ROOT / "luts/BW.CUB").read_bytes())
    warm16 = card_dir / "LT1/PORTRA.CUB"
    make_cube(warm16, name="XT4 MENU WARM", red_scale=1.05, red_offset=0.02, blue_scale=0.95)
    cinema = card_dir / "LT2/CINE1.CUB"
    make_cube(cinema, name="XT4 MENU IDENTITY")
    lt2_warm = card_dir / "LT2/PORTRA.CUB"
    make_cube(lt2_warm, name="XT4 LT2 WARM", red_scale=0.90, red_offset=0.05, blue_scale=0.80)
    junk = card_dir / "LT1/README.TXT"
    junk.write_text("not a LUT\n", encoding="utf-8")
    hidden_dir = card_dir / "LT1/HIDE.CUB"
    hidden_dir.mkdir()
    (hidden_dir / "IGNORED.CUB").write_bytes(b"directory entry must be skipped\n")

    base_files = {
        "LT1/BW.CUB": {"source": str(bw)},
        "LT1/PORTRA.CUB": {"source": str(warm16)},
        "LT2/CINE1.CUB": {"source": str(cinema)},
        "LT2/PORTRA.CUB": {"source": str(lt2_warm)},
        "LT1/README.TXT": {"source": str(junk)},
        "LT1/HIDE.CUB/IGNORED.CUB": {"source": str(hidden_dir / "IGNORED.CUB")},
    }
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": {"present": True, "files": base_files},
        "engine": "unicorn",
    }
    camera_path = work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n", encoding="utf-8")

    cases = [
        ("stills", menu_actions(2, shutter=True), 28),
        ("display", menu_actions(1, shutter=True), 28),
        ("folder_file", folder_file_actions(), 30),
    ]
    failures: list[str] = []
    for name, actions, seconds in cases:
        out = work / f"out-{name}"
        actions_path = work / f"actions-{name}.json"
        actions_path.write_text(json.dumps(actions, indent=1) + "\n", encoding="utf-8")
        cmd = [
            str(args.emulator), "boot", "--camera", str(camera_path),
            "--seconds", str(seconds), "--wall-seconds", str(args.wall_seconds),
            "--output", str(out), "--actions", str(actions_path), "--dump", dump_spec,
        ]
        print(f"+ {name}: " + " ".join(cmd), flush=True)
        log = work / f"run-{name}.log"
        with log.open("w", encoding="utf-8") as fh:
            proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
        if proc.returncode != 0:
            failures.append(f"{name}: emulator exit {proc.returncode} (see {log})")
            continue

        def read_dump(addr: int, size: int) -> bytes:
            path = out / f"dump-{addr:x}.bin"
            if not path.exists():
                failures.append(f"{name}: missing dump {path.name}")
                return b""
            raw = path.read_bytes()
            if len(raw) < size:
                failures.append(f"{name}: short dump {path.name} ({len(raw)} < {size})")
                return b""
            return raw[:size]

        shared_raw = read_dump(SHARED_ADDR, SHARED_BYTES)
        dbg_raw = read_dump(dbg_addr, 0x40)
        guard_raw = read_dump(guard_start, 0x50)
        table = read_dump(table_addr, TABLE_BYTES)
        dest = read_dump(DEST_ADDR, 2 * VIEW_BYTES)
        if not (shared_raw and dbg_raw and guard_raw and table and dest):
            continue
        state = parse_shared(shared_raw)
        dbg = struct.unpack("<16I", dbg_raw)
        guard = [word(guard_raw, addr, guard_start)
                 for addr in (ready_addr, started_addr, lut_dbg_addr)]
        lut_dbg = dict(zip(LUT_DBG, [word(guard_raw, lut_dbg_addr + i * 4, guard_start)
                                     for i in range(16)]))
        views = [i for i in range(2)
                 if dest[i * VIEW_BYTES:(i + 1) * VIEW_BYTES] == table]
        print(f"  shared={state}", flush=True)
        print(f"  guard ready={guard[0]} started={guard[1]} lut_dbg={lut_dbg}", flush=True)
        print(f"  menu_dbg={dbg}", flush=True)
        print(f"  views matching our table={views}", flush=True)
        screenshots = sorted(out.glob("bank1-*.png"))
        if not screenshots:
            failures.append(f"{name}: emulator produced no screenshots")

        if state["magic"] != 0x314D554C:
            failures.append(f"{name}: bad shared magic {state['magic']:#x}")
        if guard[0] != 1 or lut_dbg["READY"] != 1:
            failures.append(f"{name}: LUT not ready ({guard[0]}/{lut_dbg['READY']})")
        if lut_dbg["TASK_CREATED"] != 1 or guard[1] != 1:
            failures.append(f"{name}: LUT task not created")
        if dbg[0] != 1 or dbg[9] != 9:
            failures.append(f"{name}: menu init did not complete ({dbg[0]}/{dbg[9]})")
        if not (dbg[2] and dbg[4] and dbg[6] and dbg[8]):
            failures.append(f"{name}: custom menu hooks did not run ({dbg[2:9]})")
        if dbg[10] < 1:
            failures.append(f"{name}: directory scan task did not run")
        if state["scan_pending"] != 0:
            failures.append(f"{name}: scan still pending")
        if state["folder_name"] != "LT1" and name != "folder_file":
            failures.append(f"{name}: default folder name {state['folder_name']!r}")
        if lut_dbg["HITS_CUSTOM"] == 0:
            failures.append(f"{name}: custom LUT table was never requested")
        if lut_dbg["HITS_CLOSE_FAIL"] != 0:
            failures.append(f"{name}: unexpected close failure")

        if name == "stills":
            if (state["mode"], state["folder"], state["file"], state["file_count"],
                state["file_name"]) != (2, 0, 0, 2, "BW.CUB"):
                failures.append(f"stills: wrong selection {state}")
            if dbg[11] != 2:
                failures.append(f"stills: scanner kept {dbg[11]} LT1 files, expected 2")
            if views != [0, 1]:
                failures.append(f"stills: STILLS+DISPLAY should fill both views, got {views}")
            failures += [f"stills: {e}" for e in check_bw_table(table)]
        elif name == "display":
            if (state["mode"], state["folder"], state["file"], state["file_count"],
                state["file_name"]) != (1, 0, 0, 2, "BW.CUB"):
                failures.append(f"display: wrong selection {state}")
            if views != [1]:
                failures.append(f"display: DISPLAY ONLY should fill only view 1, got {views}")
            if any(dest[:VIEW_BYTES]):
                failures.append("display: still view 0 is no longer the OFF-mode zero baseline")
            failures += [f"display: {e}" for e in check_bw_table(table)]
        elif name == "folder_file":
            if (state["mode"], state["folder"], state["file_count"],
                state["file_name"]) != (2, 1, 2, "PORTRA.CUB"):
                failures.append(f"folder_file: wrong selection {state}")
            if state["folder_name"] != "LT2":
                failures.append(f"folder_file: folder name {state['folder_name']!r}")
            if dbg[10] < 2 or dbg[11] != 2:
                failures.append(f"folder_file: rescans={dbg[10]} last_count={dbg[11]}")
            failures += [f"folder_file: {e}" for e in check_generated_table(
                table, red_scale=0.90, red_offset=0.05, blue_scale=0.80,
                label="LT2/PORTRA.CUB")]

    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("LUT menu+loader emulator test OK (real scan, reload, OFF/DISPLAY/STILLS routing)")
    print(f"evidence dir: {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
