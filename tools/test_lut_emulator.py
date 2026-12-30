#!/usr/bin/env python3
"""Offline emulator test for the X-T4 Phase 2a SD-card LUT loader.

Builds an application-plan camera JSON from an existing official X-T4 NOR
state and loader handoff dump, puts ``LUT.CFG`` and ``LT1/LUT.CUB`` on the
virtual SD card 1, runs FujiMod's application-start emulator and checks the
LUT module's state words and resampled table.  Without LUT.CFG the loader
must stay disabled so stock film simulations keep their own LUTs.

The module writes its diagnostics into the in-image guard area at
0x00897F80 (16 u32 words, see firmware/native_lut.c DBG_* order). The LUT
table lives at 0x04500000. The default values assume the linker script
configs/xt4-2.12-lut.ld and the 17^3 "warm" test pattern below.

This test proves the stock X-T4 file API / ThreadX task / LUT routing hooks
execute in the model, not on camera hardware.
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
import shutil  # noqa: E402

def load_local_symbols(elf: Path) -> dict[str, int]:
    """All defined symbols (including local data such as g_lut_dbg)."""
    nm = shutil.which("llvm-nm") or ("/opt/homebrew/opt/llvm/bin/llvm-nm"
                                     if Path("/opt/homebrew/opt/llvm/bin/llvm-nm").exists() else "nm")
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    symbols: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            symbols[parts[2]] = int(parts[0], 16)
    return symbols
GUARD_ADDR = 0x00897F80
GUARD_WORDS = 16
TABLE_ADDR = 0x04500000
DBG = [
    "ATTEMPTS", "DRIVE_OK", "OPEN_OK", "READ_OK", "BYTES", "PARSE_RC",
    "HITS_ENABLE", "HITS_PARAM", "HITS_HELPER", "HITS_COUNT", "HITS_PTR",
    "HITS_CUSTOM", "HITS_CLOSE_FAIL", "TASK_CREATED", "TABLE_PTR", "READY",
]


def make_warm_lut(path: Path, n: int = 17) -> None:
    lines = ['TITLE "XT4 WARM TEST"', f"LUT_3D_SIZE {n}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0", ""]
    for b in range(n):
        for g in range(n):
            for r in range(n):
                rr, gg, bb = r / (n - 1), g / (n - 1), b / (n - 1)
                ro = min(1.0, max(0.0, rr * 1.05 + 0.02))
                bo = max(0.0, bb * 0.95)
                lines.append(f"{ro:.6f} {gg:.6f} {bo:.6f}")
    path.write_text("\n".join(lines) + "\n")


def make_sci_identity_lut(path: Path, n: int = 16) -> None:
    """Identity 16^3 LUT written with scientific notation (e.g. 5.000000e-01)."""
    lines = ['TITLE "XT4 SCI IDENTITY"', f"LUT_3D_SIZE {n}",
             "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0", ""]
    for b in range(n):
        for g in range(n):
            for r in range(n):
                lines.append(f"{r / (n - 1):.6e} {g / (n - 1):.6e} {b / (n - 1):.6e}")
    path.write_text("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path,
                    default=ROOT / "artifacts" / "xt4-2.12-lut-phase1-experimental" / "ffboot.bin")
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"),
                    help="directory holding official-setup-nor.bin, official-setup-dump-out/dump-10aec.bin and p0-safe-plan.json")
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-lut-emu"))
    ap.add_argument("--lut-elf", type=Path, default=ROOT / "build" / "lut.elf",
                    help="LUT module ELF whose symbol addresses describe the guard/table layout")
    ap.add_argument("--seconds", type=int, default=14)
    ap.add_argument("--wall-seconds", type=int, default=420)
    ap.add_argument("--actions", type=Path, default=None,
                    help="optional emulator actions JSON; default presses EXE_M after the LUT is ready")
    ap.add_argument("--no-lut", action="store_true", help="run without LUT.CUB to check failure counters")
    ap.add_argument("--legacy-root", action="store_true",
                    help="put only the old root LUT.CUB (no LUT.CFG); must stay disabled")
    ap.add_argument("--disabled", action="store_true",
                    help="put LUT.CFG = OFF plus LT1/LUT.CUB; must stay disabled")
    ap.add_argument("--bad-config", action="store_true",
                    help="LUT.CFG names LT65/LUT.CUB; must be refused without publishing")
    ap.add_argument("--bad-lut", action="store_true", help="put a LUT_3D_SIZE 10 file instead (must be refused)")
    ap.add_argument("--bad-syntax", action="store_true", help="put LUT_3D_SIZE 16abc (must be refused as syntax)")
    ap.add_argument("--sci-lut", action="store_true",
                    help="put a 16^3 identity LUT written in scientific notation (must load and stay identity)")
    ap.add_argument("--lut-file", type=Path, default=None,
                    help="use this .cube/.CUB file instead of the generated warm pattern")
    ap.add_argument("--bw", action="store_true",
                    help="with --lut-file pointing at the black-and-white LUT: assert R==G==B in the table")
    args = ap.parse_args(argv)

    args.ffboot = args.ffboot.resolve()
    args.emulator = args.emulator.resolve()
    args.work = args.work.resolve()
    args.lut_elf = args.lut_elf.resolve()
    lut_symbols = load_local_symbols(args.lut_elf)
    dbg_addr = lut_symbols["g_lut_dbg"]
    ready_addr = lut_symbols["g_lut_ready"]
    started_addr = lut_symbols["g_lut_started"]
    table_addr = lut_symbols["g_lut_table"]
    guard_start = min(dbg_addr, ready_addr, started_addr, GUARD_ADDR)
    # The symbol ELF must be the module actually placed in this ffboot.
    sys.path.insert(0, str(ROOT / "tools"))
    from patch_ffboot import parse_segments  # noqa: E402
    elf_bytes = args.lut_elf.read_bytes()
    boot_bytes = args.ffboot.read_bytes()
    for seg in parse_segments(elf_bytes):
        if seg["filesz"]:
            a = seg["address"]
            if boot_bytes[a:a + seg["filesz"]] != seg["payload"]:
                raise SystemExit(
                    f"LUT ELF {args.lut_elf} does not match ffboot at {a:#x}; "
                    "pass the --lut-elf from the same build as --ffboot"
                )
    args.work.mkdir(parents=True, exist_ok=True)
    # Never delete a user-supplied directory: every run gets its own child.
    args.work = args.work / f"run-{os.getpid()}-{int(time.time() * 1000)}"
    args.work.mkdir(parents=True, exist_ok=False)
    print(f"work dir: {args.work}")
    card_dir = args.work / "card"
    lt1 = card_dir / "LT1"
    lt1.mkdir(parents=True)
    lut = lt1 / "LUT.CUB"
    if args.bad_lut:
        lut.write_text('TITLE "BAD"\nLUT_3D_SIZE 10\n' + "0 0 0\n" * 1000, "utf-8")
    elif args.bad_syntax:
        lut.write_text('TITLE "BAD"\nLUT_3D_SIZE 16abc\n0 0 0\n', "utf-8")
    elif not args.no_lut:
        if args.lut_file is not None:
            lut.write_bytes(args.lut_file.resolve().read_bytes())
        elif args.sci_lut:
            make_sci_identity_lut(lut)
        else:
            make_warm_lut(lut)
    cfg = args.work / "LUT.CFG"
    if args.disabled:
        cfg.write_text("OFF\n", "utf-8")
    elif args.bad_config:
        cfg.write_text("LT65\\LUT.CUB\n", "utf-8")
    elif not args.no_lut and not args.legacy_root:
        cfg.write_text("LT1\\LUT.CUB\n", "utf-8")

    emo = args.emo
    handoff = emo / "official-setup-dump-out/dump-10aec.bin"
    base_plan = json.loads((emo / "p0-safe-plan.json").read_text("utf-8"))
    plan = {
        "configuration_id": "xt4-212",
        "flash": str(emo / "official-setup-nor.bin"),
        "images": [
            {"address": 0, "file": str(args.ffboot),
             "sha256": hashlib.sha256(args.ffboot.read_bytes()).hexdigest()},
            {"address": 0x10AEC, "file": str(handoff),
             "sha256": hashlib.sha256(handoff.read_bytes()).hexdigest()},
        ],
        "board": base_plan["board"],
    }
    plan_path = args.work / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1) + "\n", "utf-8")
    card = {"present": True, "files": {}}
    if not args.no_lut and not args.legacy_root:
        card["files"]["LUT.CFG"] = {"source": str(cfg)}
    if not args.no_lut:
        key = "LUT.CUB" if args.legacy_root else "LT1/LUT.CUB"
        card["files"][key] = {"source": str(lut)}
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": card,
        "engine": "unicorn",
    }
    camera_path = args.work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n", "utf-8")

    out = args.work / "out"
    log = args.work / "run.log"
    cmd = [
        str(args.emulator), "boot", "--camera", str(camera_path),
        "--seconds", str(args.seconds), "--wall-seconds", str(args.wall_seconds),
        "--output", str(out),
        "--dump", ("0x%08X:0xC140;0x%08X:0x80;0x0277539C:0x10000"
                   % (table_addr, guard_start)),
    ]
    if args.actions is not None:
        actions = args.actions
    elif (args.no_lut or args.legacy_root or args.disabled or args.bad_config
          or args.bad_lut):
        actions = None
    else:
        # The stock descriptor is built during boot before the asynchronous
        # LUT task finishes; a menu open/close after that forces a rebuild and
        # makes stock's LUT lookup request our table.
        actions = args.work / "actions.json"
        actions.write_text(json.dumps([
            {"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 8000, "press": {"control": "DOWN", "hold_ms": 100}},
            {"at_ms": 9000, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 10500, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 12000, "press": {"control": "EXE_M", "hold_ms": 100}},
        ]) + "\n", "utf-8")
    if actions is not None:
        cmd += ["--actions", str(actions)]
    print("+ " + " ".join(cmd), flush=True)
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        print(f"emulator exited {proc.returncode}; see {log}", file=sys.stderr)
        return proc.returncode

    guard_dump = out / f"dump-{guard_start:x}.bin"
    if not guard_dump.exists():
        print(f"missing guard dump {guard_dump.name}, files: {sorted(p.name for p in out.iterdir())}", file=sys.stderr)
        return 1
    raw = guard_dump.read_bytes()
    def guard_word(addr: int) -> int:
        off = addr - guard_start
        if off < 0 or off + 4 > len(raw):
            raise SystemExit(f"guard symbol {addr:#x} outside dump {guard_start:#x}+{len(raw):#x}")
        return struct.unpack_from("<I", raw, off)[0]
    words = [guard_word(dbg_addr + i * 4) for i in range(GUARD_WORDS)]
    dbg = dict(zip(DBG, words))
    ready = guard_word(ready_addr)
    started = guard_word(started_addr)
    print(f"  symbols: dbg={dbg_addr:#x} ready={ready_addr:#x} started={started_addr:#x} table={table_addr:#x}")
    print("  state:", {k: (hex(v) if k in ("TABLE_PTR",) else v) for k, v in dbg.items()})
    print(f"  g_lut_ready={ready} g_lut_started={started}")

    errors = []
    if dbg["TASK_CREATED"] != 1:
        errors.append(f"TASK_CREATED={dbg['TASK_CREATED']}")
    if started != 1:
        errors.append(f"g_lut_started={started}")
    if args.no_lut:
        if ready != 0:
            errors.append("g_lut_ready must stay 0 without LUT.CFG")
        if dbg["READY"] != 0:
            errors.append("dbg READY must stay 0 without LUT.CFG")
        if dbg["PARSE_RC"] != 0xFFFFFFD7:  # -41: configuration disabled/missing
            errors.append(f"no-config PARSE_RC={dbg['PARSE_RC']:#x} expected 0xffffffd7")
        if dbg["HITS_CLOSE_FAIL"] != 0:
            errors.append(f"unexpected close failure {dbg['HITS_CLOSE_FAIL']}")
    elif args.legacy_root or args.disabled or args.bad_config:
        if ready != 0 or dbg["READY"] != 0:
            errors.append("disabled/bad configuration must not publish a LUT")
        expected = 0xFFFFFFFF if args.bad_config else 0xFFFFFFD7
        if dbg["PARSE_RC"] != expected:
            errors.append(f"config-disabled PARSE_RC={dbg['PARSE_RC']:#x} expected {expected:#x}")
        if dbg["HITS_CUSTOM"] != 0:
            errors.append("custom LUT was requested despite disabled config")
        if dbg["HITS_CLOSE_FAIL"] != 0:
            errors.append(f"unexpected close failure {dbg['HITS_CLOSE_FAIL']}")
    elif args.bad_lut:
        if ready != 0 or dbg["READY"] != 0:
            errors.append("bad LUT must not be published")
        if dbg["PARSE_RC"] != 0xFFFFFFFE:  # -2: unsupported dimension
            errors.append(f"bad-LUT PARSE_RC={dbg['PARSE_RC']:#x} expected 0xfffffffe")
        if dbg["OPEN_OK"] != 1 or dbg["READ_OK"] < 1 or dbg["ATTEMPTS"] != 1:
            errors.append(f"bad-size LUT should be read once and not retried: {dbg['OPEN_OK']}/{dbg['READ_OK']}/{dbg['ATTEMPTS']}")
        if dbg["BYTES"] != 6027 or dbg["HITS_CLOSE_FAIL"] != 0:
            errors.append(f"bad-size BYTES={dbg['BYTES']} close_fail={dbg['HITS_CLOSE_FAIL']}")
    elif args.bad_syntax:
        if ready != 0 or dbg["READY"] != 0:
            errors.append("syntax-bad LUT must not be published")
        if dbg["PARSE_RC"] != 0xFFFFFFFD:  # -3: syntax error
            errors.append(f"bad-syntax PARSE_RC={dbg['PARSE_RC']:#x} expected 0xfffffffd")
        if dbg["OPEN_OK"] != 1 or dbg["READ_OK"] < 1 or dbg["ATTEMPTS"] != 1:
            errors.append(f"bad-syntax LUT should be read once and not retried: {dbg['OPEN_OK']}/{dbg['READ_OK']}/{dbg['ATTEMPTS']}")
        if dbg["BYTES"] != 36 or dbg["HITS_CLOSE_FAIL"] != 0:
            errors.append(f"bad-syntax BYTES={dbg['BYTES']} close_fail={dbg['HITS_CLOSE_FAIL']}")
    else:
        if dbg["DRIVE_OK"] != 4:
            errors.append(f"DRIVE_OK (mount status)={dbg['DRIVE_OK']} expected 4")
        if dbg["OPEN_OK"] == 0 or dbg["READ_OK"] == 0:
            errors.append(f"open/read counters OPEN_OK={dbg['OPEN_OK']} READ_OK={dbg['READ_OK']}")
        size = lut.stat().st_size
        if dbg["PARSE_RC"] != 0:
            errors.append(f"PARSE_RC={dbg['PARSE_RC']}")
        if dbg["BYTES"] != size:
            errors.append(f"BYTES={dbg['BYTES']} expected {size}")
        if ready != 1 or dbg["READY"] != 1:
            errors.append(f"g_lut_ready={ready} READY={dbg['READY']}")
        if dbg["TABLE_PTR"] != table_addr:
            errors.append(f"TABLE_PTR={dbg['TABLE_PTR']:#x} expected {table_addr:#x}")
        if dbg["HITS_ENABLE"] == 0:
            errors.append("LUT enable hook never ran")
        if dbg["HITS_COUNT"] == 0 or dbg["HITS_PTR"] == 0:
            errors.append("LUT lookup hooks never ran (need enable=1 path)")
        if dbg["HITS_CUSTOM"] == 0:
            errors.append("custom LUT table was never requested")
        if dbg["HITS_PARAM"] == 0 or dbg["HITS_COUNT"] == 0 or dbg["HITS_PTR"] == 0:
            errors.append("one of the param/count/ptr hooks never ran")
        if dbg["HITS_CLOSE_FAIL"] != 0:
            errors.append(f"unexpected close failure {dbg['HITS_CLOSE_FAIL']}")
        table_dump = out / f"dump-{table_addr:x}.bin"
        if not table_dump.exists():
            table_dump = None
        if table_dump is None:
            errors.append("missing table dump")
        else:
            raw_table = table_dump.read_bytes()
            if args.sci_lut:
                bad_nodes = 0
                for i in range(4096):
                    r = (i & 15) * 273
                    g = ((i >> 4) & 15) * 273
                    b = ((i >> 8) & 15) * 273
                    if struct.unpack_from("<4H", raw_table, i * 8) != (r, g, b, 0):
                        bad_nodes += 1
                if bad_nodes:
                    errors.append(f"scientific-notation identity table has {bad_nodes} wrong nodes")
            elif args.bw:
                # 16^3 12-bit table: every node must be neutral (R==G==B) and not all zero.
                nodes = [struct.unpack_from("<4H", raw_table, i * 8) for i in range(4096)]
                if any(n[0] != n[1] or n[1] != n[2] for n in nodes):
                    errors.append("black-and-white table has a non-neutral node")
                print(f"  BW distinct grey values: {len(set(n[0] for n in nodes))}")
                if nodes[0][0] != 0 or nodes[4095][0] != 4095:
                    errors.append(f"BW table endpoints {nodes[0][0]},{nodes[4095][0]} expected 0,4095")
                # node r=15,g=0,b=0: luma of pure red = 0.2126 -> 871
                node_red = nodes[15]
                if abs(node_red[0] - round(0.2126 * 4095)) > 2:
                    errors.append(f"BW table red node {node_red[:3]} expected ~{round(0.2126 * 4095)}")
            else:
                table = struct.unpack("<8H", raw_table[:16])
                # target node r=0,g=0,b=0: 1.05*0+0.02 -> 82 (12-bit)
                expected0 = round(0.02 * 4095)
                if table[0] != expected0 or table[1] != 0 or table[2] != 0:
                    errors.append(f"table node 0 {table[:3]} expected ({expected0},0,0)")
                # target node r=8,g=0,b=0 (u16 offset 8*4): 1.05*(8/15)+0.02 -> 2375
                node8 = struct.unpack("<4H", raw_table[8 * 8:8 * 8 + 8])
                expected8 = round((8 / 15 * 1.05 + 0.02) * 4095)
                if node8[0] != expected8 or node8[1] != 0 or node8[2] != 0:
                    errors.append(f"table node 8 {node8[:3]} expected ({expected8},0,0)")

    if (not args.no_lut and not args.legacy_root and not args.disabled
            and not args.bad_config and not args.bad_lut and not args.bad_syntax):
        dest = None
        for cand in (out / "dump-277539c.bin", out / "dump-0277539c.bin"):
            if cand.exists():
                dest = cand
                break
        if dest is None:
            errors.append("missing stock LUT destination dump 0x0277539C")
        else:
            target = dest.read_bytes()
            tbl = (out / f"dump-{table_addr:x}.bin").read_bytes()[:0x8000]
            hit = [i for i in range(2) if target[i * 0x8000:(i + 1) * 0x8000] == tbl]
            print(f"  stock LUT destination copy matches our table in view(s): {hit}")
            if hit != [1]:
                errors.append(f"expected the monitor/apply destination view 1 to match, got {hit}")
    if errors:
        print("FAIL: " + "; ".join(errors))
        return 1
    print("LUT emulator test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
