#!/usr/bin/env python3
"""Emulator regression for the X-T4 extra FILM SIMULATION slots and LUT loader.

The fixed hotswap controller replaces the IMAGE QUALITY film row with a
private extension table: the twelve stock rows stay in place and three extra
rows append CUSTOM 3D LUT, REALA ACE and NOSTALGIC Neg.  The custom row
drives the existing LUT loader and scans real ``.CUB`` files in LT1..LT64.
This test boots the image in FujiMod's application-start emulator and checks:

* film_custom: the extra custom film row selects LT1's first sorted LUT and
  both still and monitor lookup views match our table;
* film_ra/film_nn: the donor REALA ACE and NOSTALGIC Neg. identities are
  reached from their own appended rows, without enabling the custom LUT;
* stock_sepia: selecting the original SEPIA slot leaves the extension state
  at stock and does not publish the custom LUT table.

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
NON_AI_SHARED_BYTES = SHARED_BYTES
AI_SHARED_BYTES = 96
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
    state = {
        "magic": fields[0], "mode": fields[1], "folder": fields[2],
        "file": fields[3], "file_count": fields[4], "generation": fields[5],
        "scan_pending": fields[6],
        "folder_name": raw[32:40].split(b"\0", 1)[0].decode("ascii", "replace"),
        "file_name": raw[40:88].split(b"\0", 1)[0].decode("ascii", "replace"),
        "scan_request": 0, "menu_lock": 0,
    }
    if len(raw) >= AI_SHARED_BYTES:
        state["scan_request"], state["menu_lock"] = struct.unpack_from("<II", raw, 88)
    return state


def film_select_actions(row: int, movie: bool = False) -> list[dict]:
    """Open IMAGE QUALITY, enter FILM SIMULATION and pick one submenu row."""
    if movie:
        # GPIO 9.6 low selects MOVIE at boot.  In the movie menu LEFT selects
        # the category bar, DOWN reaches I.Q., RIGHT opens movie IMAGE QUALITY
        # and the FILM SIMULATION row is the first entry.
        actions = [
            {"at_ms": 0, "gpio": {"port": 9, "pin": 6, "high": False}},
            {"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 7700, "press": {"control": "LEFT", "hold_ms": 100}},
            {"at_ms": 8200, "press": {"control": "DOWN", "hold_ms": 100}},
            {"at_ms": 8800, "press": {"control": "RIGHT", "hold_ms": 100}},
            {"at_ms": 9500, "press": {"control": "EXE_M", "hold_ms": 100}},
        ]
        actions += [{"at_ms": 10200 + 300 * i,
                     "press": {"control": "DOWN", "hold_ms": 100}}
                    for i in range(row)]
        commit = 10200 + 300 * row
    else:
        actions = [{"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}}]
        actions += [{"at_ms": 8000 + 600 * i,
                     "press": {"control": "DOWN", "hold_ms": 100}} for i in range(3)]
        actions += [{"at_ms": 10500, "press": {"control": "EXE_M", "hold_ms": 100}}]
        actions += [{"at_ms": 11500 + 300 * i,
                     "press": {"control": "DOWN", "hold_ms": 100}} for i in range(row)]
        commit = 12000 + 300 * row
    actions += [
        {"at_ms": commit, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": commit + 1000, "press": {"control": "DISP_B", "hold_ms": 100}},
        {"at_ms": commit + 2000, "press": {"control": "S1", "hold_ms": 800}},
        {"at_ms": commit + 4000, "press": {"control": "S2", "hold_ms": 150}},
    ]
    return actions


def stock_mono_actions() -> list[dict]:
    """Pick the plain MONOCHROME child (stock item value 8) from its submenu."""
    actions = [{"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}}]
    actions += [{"at_ms": 8000 + 600 * i,
                 "press": {"control": "DOWN", "hold_ms": 100}} for i in range(3)]
    actions += [{"at_ms": 10500, "press": {"control": "EXE_M", "hold_ms": 100}}]
    actions += [{"at_ms": 11500 + 300 * i,
                 "press": {"control": "DOWN", "hold_ms": 100}} for i in range(10)]
    actions += [
        {"at_ms": 15000, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 16000, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": 17000, "press": {"control": "DISP_B", "hold_ms": 100}},
        {"at_ms": 18000, "press": {"control": "S1", "hold_ms": 800}},
        {"at_ms": 20000, "press": {"control": "S2", "hold_ms": 150}},
    ]
    return actions


def lut_mode_actions(mode_option: int, movie: bool = False) -> list[dict]:
    """Select IQ -> CUSTOM 3D LUT mode (0 OFF, 1 DISPLAY ONLY, 2 STILLS+DISPLAY)."""
    if movie:
        actions = [
            {"at_ms": 0, "gpio": {"port": 9, "pin": 6, "high": False}},
            {"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}},
            {"at_ms": 7700, "press": {"control": "LEFT", "hold_ms": 100}},
            {"at_ms": 8200, "press": {"control": "DOWN", "hold_ms": 100}},
            {"at_ms": 8800, "press": {"control": "RIGHT", "hold_ms": 100}},
        ]
        actions += [{"at_ms": 9300 + 450 * i,
                     "press": {"control": "DOWN", "hold_ms": 100}} for i in range(3)]
        enter = 11400
        choose = 12000
    else:
        actions = [{"at_ms": 7000, "press": {"control": "EXE_M", "hold_ms": 100}}]
        actions += [{"at_ms": 8000 + 500 * i,
                     "press": {"control": "DOWN", "hold_ms": 100}} for i in range(4)]
        enter = 10300
        choose = 10900
    # The still side boots with the new default STILLS + DISPLAY (2); the
    # movie side keeps its independent OFF (0) default.  Count DOWN presses
    # from the current value so the same helper still reaches the requested
    # mode after the default-on change.
    current_mode = 0 if movie else 2
    steps = (mode_option - current_mode) % 3
    actions.append({"at_ms": enter, "press": {"control": "EXE_M", "hold_ms": 100}})
    actions += [{"at_ms": choose + 400 * i,
                 "press": {"control": "DOWN", "hold_ms": 100}}
                for i in range(steps)]
    commit = choose + 400 * steps + 400
    actions += [
        {"at_ms": commit, "press": {"control": "EXE_M", "hold_ms": 100}},
        {"at_ms": commit + 1200, "press": {"control": "DISP_B", "hold_ms": 100}},
        {"at_ms": commit + 2200, "press": {"control": "S1", "hold_ms": 800}},
        {"at_ms": commit + 4200, "press": {"control": "S2", "hold_ms": 150}},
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
    ap.add_argument("--only", default="", help="run one named case")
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
    ai_lut = "gfx_lut_lazy_load_marker" in lut
    shared_bytes = AI_SHARED_BYTES if ai_lut else NON_AI_SHARED_BYTES
    ext_addr = hot["g_film_extension"]
    ext_movie_addr = hot["g_film_extension_movie"]
    film_entries_addr = hot["g_film_entries"]
    film_props_addr = hot["g_film_props"]
    film_table_addr = 0x01515920
    ext_dump_size = 0x3000
    verify_elf_matches(args.ffboot, args.hotswap_elf, "hotswap")
    verify_elf_matches(args.ffboot, args.lut_elf, "lut")
    image = args.ffboot.read_bytes()
    stock_base = (
        struct.unpack_from("<I", image, 0x01515934)[0] != hot["g_film_entries"]
    )
    table_pointer_patches = {
        0x01516FB4: "g_iq_entries", 0x01516FB8: "g_iq_props",
        0x014F3C84: "g_iq_movie_entries", 0x014F3C88: "g_iq_movie_props",
        0x01515934: "g_film_entries", 0x01515938: "g_film_props",
        0x01515954: "g_film_entries", 0x01515958: "g_film_props",
        0x014EC2AC: "g_film_fn_entries", 0x014EC2B0: "g_film_fn_props",
        0x015158F4: "g_film_movie_entries", 0x015158F8: "g_film_movie_props",
        0x01515914: "g_film_movie_entries", 0x01515918: "g_film_movie_props",
        0x014EC1A4: "g_film_movie_fn_entries", 0x014EC1A8: "g_film_movie_fn_props",
        0x014EC1C4: "g_film_movie_fn_entries", 0x014EC1C8: "g_film_movie_fn_props",
        0x015045E4: "g_film_flat_entries", 0x015045E8: "g_film_flat_still_props",
        0x015045C4: "g_film_flat_entries", 0x015045C8: "g_film_flat_movie_props",
        0x015144B4: "g_film_flat_entries", 0x015144B8: "g_film_bkt_props",
        0x015148FC: "g_film_flat_entries", 0x01514900: "g_film_bkt_props",
        0x01514D44: "g_film_flat_entries", 0x01514D48: "g_film_bkt_props",
        0x014FD244: "g_raw_entries", 0x014FD248: "g_raw_props",
    }
    dbg_addr = hot["g_lut_menu_dbg"]
    lut_dbg_addr = lut["g_lut_dbg"]
    ready_addr = lut["g_lut_ready"]
    started_addr = lut["g_lut_started"]
    table_addr = lut["g_lut_table"]
    guard_start = min(lut_dbg_addr, ready_addr, started_addr)
    dump_spec = ";".join([
        f"0x{SHARED_ADDR:x}:0x{shared_bytes:x}",
        f"0x{dbg_addr:x}:0x40",
        f"0x{guard_start:x}:0x50",
        f"0x{ext_addr:x}:0x{ext_dump_size:x}",
        f"0x{ext_movie_addr:x}:0x4",
        f"0x{film_table_addr:x}:0x20",
        f"0x{film_entries_addr:x}:0x80",
        f"0x{film_props_addr:x}:0x300",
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
        ("idle_boot", [], 20),
        ("default_lut_capture",
         [{"at_ms": 8000, "press": {"control": "S1", "hold_ms": 800}},
          {"at_ms": 10000, "press": {"control": "S2", "hold_ms": 150}}], 20),
        ("film_custom", film_select_actions(14), 28),
        ("film_ra", film_select_actions(12), 28),
        ("film_nn", film_select_actions(13), 28),
        ("movie_ra", film_select_actions(12, movie=True), 24),
        ("display_only", lut_mode_actions(1), 28),
        ("movie_display_only", lut_mode_actions(1, movie=True), 28),
        ("mode_to_custom", lut_mode_actions(2), 28),
        ("stock_sepia", film_select_actions(11), 28),
        ("stock_mono", stock_mono_actions(), 28),
    ]
    if not ai_lut:
        cases = [case for case in cases if case[0] != "idle_boot"]
    if stock_base:
        cases = [case for case in cases
                 if case[0] in ("idle_boot", "default_lut_capture",
                                "mode_to_custom", "stock_sepia")]
    if args.only:
        cases = [c for c in cases if c[0] == args.only]
        if not cases:
            raise SystemExit(f"unknown case {args.only!r}")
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

        shared_raw = read_dump(SHARED_ADDR, shared_bytes)
        dbg_raw = read_dump(dbg_addr, 0x40)
        guard_raw = read_dump(guard_start, 0x50)
        ext_raw = read_dump(ext_addr, ext_dump_size)
        ext_movie_raw = read_dump(ext_movie_addr, 4)
        film_entries_raw = read_dump(film_entries_addr, 0x80)
        film_table_raw = read_dump(film_table_addr, 0x20)
        table = read_dump(table_addr, TABLE_BYTES)
        dest = read_dump(DEST_ADDR, 2 * VIEW_BYTES)
        if not (shared_raw and dbg_raw and guard_raw and ext_raw and ext_movie_raw
                and film_entries_raw
                and film_table_raw and table and dest):
            continue
        state = parse_shared(shared_raw)
        dbg = struct.unpack("<16I", dbg_raw)
        guard = [word(guard_raw, addr, guard_start)
                 for addr in (ready_addr, started_addr, lut_dbg_addr)]
        ext = word(ext_raw, ext_addr, ext_addr)
        ext_movie = struct.unpack("<I", ext_movie_raw)[0]
        bkt_addr = hot["g_film_extension_bkt"]
        bkt_exts = [word(ext_raw, bkt_addr + 4 * i, ext_addr)
                    for i in range(6)]
        raw_ext = word(ext_raw, hot["g_film_extension_raw"], ext_addr)
        lut_dbg = dict(zip(LUT_DBG, [word(guard_raw, lut_dbg_addr + i * 4, guard_start)
                                     for i in range(16)]))
        views = [i for i in range(2)
                 if dest[i * VIEW_BYTES:(i + 1) * VIEW_BYTES] == table]
        film_entries = [struct.unpack_from("<II", film_entries_raw, i * 8)
                        for i in range(16)]
        print(f"  shared={state}", flush=True)
        print(f"  guard ready={guard[0]} started={guard[1]} lut_dbg={lut_dbg}", flush=True)
        print(f"  menu_dbg={dbg}", flush=True)
        print(f"  film_extension={ext}", flush=True)
        print(f"  film_extension_movie={ext_movie}", flush=True)
        print(f"  film_extension_bkt={bkt_exts}", flush=True)
        print(f"  film_extension_raw={raw_ext}", flush=True)
        print(f"  views matching our table={views}", flush=True)
        screenshots = sorted(out.glob("bank1-*.png"))
        if not screenshots:
            failures.append(f"{name}: emulator produced no screenshots")

        if name in ("idle_boot", "default_lut_capture"):
            # No menu/shortcut interaction: the new STILLS + DISPLAY default
            # must auto-scan LT1 and actually route the first LUT into both
            # live-view and still capture views.
            if state["magic"] != 0x314D554C:
                failures.append(f"{name}: bad shared magic {state['magic']:#x}")
            if (state["scan_pending"] or state["scan_request"] or
                    state["menu_lock"]):
                failures.append(f"{name}: idle shared state not clear: {state}")
            if (state["mode"], state["folder"], state["file"],
                    state["file_count"], state["file_name"]) != (
                        2, 0, 0, 2, "BW.CUB"):
                failures.append(f"{name}: default LUT selection wrong: {state}")
            if dbg[10] < 1:
                failures.append(f"{name}: default scan task did not run")
            if lut_dbg["ATTEMPTS"] == 0 or lut_dbg["BYTES"] == 0 or \
                    lut_dbg["READY"] != 1 or lut_dbg["HITS_CUSTOM"] == 0 or \
                    guard[0] != 1:
                failures.append(
                    f"{name}: default LUT not loaded/routed "
                    f"(ATTEMPTS={lut_dbg['ATTEMPTS']}, BYTES={lut_dbg['BYTES']}, "
                    f"READY={lut_dbg['READY']}, HITS_CUSTOM={lut_dbg['HITS_CUSTOM']}, "
                    f"guard_ready={guard[0]})")
            if ext != 1:
                failures.append(f"{name}: default still film extension {ext}, expected CUSTOM")
            if ext_movie != 0:
                failures.append(f"{name}: movie extension changed to {ext_movie}")
            want_views = [0, 1] if name == "default_lut_capture" else [1]
            if views != want_views:
                failures.append(
                    f"{name}: default LUT routed views {views}, expected {want_views}")
            failures += [f"{name}: {e}" for e in check_bw_table(table)]
            continue

        if state["magic"] != 0x314D554C:
            failures.append(f"{name}: bad shared magic {state['magic']:#x}")
        if name in ("film_custom", "mode_to_custom") and not stock_base:
            for site, symbol in table_pointer_patches.items():
                got = struct.unpack_from("<I", image, site)[0]
                if got != hot[symbol]:
                    failures.append(
                        f"film table pointer {site:#x} -> {got:#x}, expected "
                        f"{symbol}={hot[symbol]:#x}")
            arrays = [
                ("still", "g_film_entries", "g_film_props", 12,
                 0x015150C0, 0x01515128),
                ("movie", "g_film_movie_entries", "g_film_movie_props", 12,
                 0x01515608, 0x01515670),
                ("Fn", "g_film_fn_entries", "g_film_fn_props", 12,
                 0x014EB970, 0x014EB9D8),
                ("movie Fn/optimized", "g_film_movie_fn_entries",
                 "g_film_movie_fn_props", 12, 0x014EBEB8, 0x014EBF20),
                ("Q flat", "g_film_flat_entries", None, 18,
                 0x01503D60, 0),
            ]
            for label, entries_symbol, props_symbol, rows, stock_e, stock_p in arrays:
                base = hot[entries_symbol] - ext_addr
                got_items = [struct.unpack_from("<I", ext_raw, base + i * 8)[0]
                             for i in range(rows + 4)]
                stock_items = [struct.unpack_from("<I", image, stock_e + i * 8)[0]
                               for i in range(rows)]
                want_items = stock_items + [0x1E4, 0x1E5, 0x1E3, 0x7FFFFFFE]
                if got_items != want_items:
                    failures.append(
                        f"{name}: {label} entries {[hex(x) for x in got_items]}, "
                        f"expected {[hex(x) for x in want_items]}")
                got_sub = [struct.unpack_from("<I", ext_raw, base + i * 8 + 4)[0]
                           for i in range(rows)]
                stock_sub = [struct.unpack_from("<I", image, stock_e + i * 8 + 4)[0]
                             for i in range(rows)]
                if got_sub != stock_sub:
                    failures.append(f"{name}: {label} changed stock subtable pointers")
                prop_bases = [("still", "g_film_props", 0x01515128),
                              ("movie", "g_film_movie_props", 0x01515670),
                              ("Fn", "g_film_fn_props", 0x014EB9D8),
                              ("movie Fn/optimized", "g_film_movie_fn_props",
                               0x014EBF20),
                              ("Q still", "g_film_flat_still_props", 0x01503DF8),
                              ("Q movie", "g_film_flat_movie_props", 0x01504220)]
                if label == "Q flat":
                    prop_entries = [p for p in prop_bases if p[0].startswith("Q ")]
                else:
                    prop_entries = [p for p in prop_bases if p[0] == label]
                for display, sym, src_addr in prop_entries:
                    poff = hot[sym] - ext_addr
                    if ext_raw[poff:poff + rows * 48] != image[
                            src_addr:src_addr + rows * 48]:
                        failures.append(
                            f"{name}: {display} changed stock property rows")
                    flat_icons = (0xE92, 0xE93, 0xE91)
                    layered_icons = (0xE8F, 0xE90, 0xE8E)
                    layered_outlines = (0xE94, 0xE95, 0xE96)
                    for idx, option in enumerate(
                            ("k_film_ra", "k_film_nn", "k_film_custom")):
                        w = struct.unpack_from(
                            "<12I", ext_raw, poff + (rows + idx) * 48)
                        if display.startswith("Q "):
                            style = 0x833 if display == "Q still" else 0xAE8
                            if (w[0] != style or w[1] != hot[option]
                                    or w[2] != hot[option]
                                    or w[4] != (0xFF000000 | flat_icons[idx])
                                    or w[6] != 0):
                                failures.append(
                                    f"{name}: {display} extra {option} props are "
                                    f"{[hex(x) for x in w[:5]]}")
                        else:
                            style = 0x2B8 if display in ("still", "Fn") else 0xAE7
                            if (w[0] != style or w[1] != hot[option]
                                    or w[2] != hot[option]
                                    or w[4] != (0xFF000000 | layered_icons[idx])
                                    or w[6] != (0xFF000000 | layered_outlines[idx])):
                                failures.append(
                                    f"{name}: {display} extra {option} props are {w[:5]}")
                    sentinel = struct.unpack_from(
                        "<12I", ext_raw, poff + (rows + 3) * 48)
                    if sentinel != (0xFFFFFFFF,) * 12:
                        failures.append(f"{name}: {display} sentinel props changed")
            bkt_off = hot["g_film_bkt_props"] - ext_addr
            bkt_stock = 0x01514110
            if ext_raw[bkt_off:bkt_off + 18 * 48] != image[
                    bkt_stock:bkt_stock + 18 * 48]:
                failures.append(f"{name}: BKT properties changed stock rows")
            for idx, option in enumerate(
                    ("k_film_ra", "k_film_nn", "k_film_custom")):
                w = struct.unpack_from(
                    "<12I", ext_raw, bkt_off + (18 + idx) * 48)
                if (w[0] != 0 or w[1] != hot[option] or w[2] != hot[option]
                        or w[4] != 0 or w[6] != 0):
                    failures.append(
                        f"{name}: BKT extra {option} props are {w[:5]}")
            bkt_sentinel = struct.unpack_from(
                "<12I", ext_raw, bkt_off + 21 * 48)
            if bkt_sentinel != (0xFFFFFFFF,) * 12:
                failures.append(f"{name}: BKT sentinel props changed")
            raw_e_off = hot["g_raw_entries"] - ext_addr
            raw_items = [struct.unpack_from("<I", ext_raw, raw_e_off + i * 8)[0]
                         for i in range(22)]
            if raw_items != [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 10, 12, 13,
                             15, 14, 16, 17, 0x1E4, 0x1E5, 0x1E3, 0x7FFFFFFE]:
                failures.append(
                    f"{name}: RAW entries {[hex(x) for x in raw_items]}")
            raw_p_off = hot["g_raw_props"] - ext_addr
            raw_stock = 0x014FCEA0
            if ext_raw[raw_p_off:raw_p_off + 18 * 48] != image[
                    raw_stock:raw_stock + 18 * 48]:
                failures.append(f"{name}: RAW properties changed stock rows")
            for idx, (label_id, icon_id) in enumerate(
                    ((0xA2, 0xA3), (0xA4, 0xA5), (0xA6, 0xA7))):
                w = struct.unpack_from(
                    "<12I", ext_raw, raw_p_off + (18 + idx) * 48)
                if w[0] != 0 or w[1] != label_id or w[2] != 0 or w[3] != icon_id:
                    failures.append(
                        f"{name}: RAW extra {idx} props are {w[:4]}")
            raw_sentinel = struct.unpack_from(
                "<12I", ext_raw, raw_p_off + 21 * 48)
            if raw_sentinel != (0xFFFFFFFF,) * 12:
                failures.append(f"{name}: RAW sentinel props changed")
            for label, sym, src_addr, real_rows, mode_sym, folder_sym, file_sym in (
                ("static IQ", "g_iq_entries", 0x01516A60, 23,
                 "g_lut_mode_table", "g_folder_table", "g_file_table"),
                ("movie IQ", "g_iq_movie_entries", 0x014F39D0, 11,
                 "g_movie_mode_table", "g_movie_folder_table", "g_movie_file_table"),
            ):
                off = hot[sym] - ext_addr
                got = [struct.unpack_from("<II", ext_raw, off + i * 8)
                       for i in range(real_rows + 4)]
                stock = [struct.unpack_from("<II", image, src_addr + i * 8)
                         for i in range(real_rows + 1)]
                want = stock[:4] + [
                    (0x1E0, hot[mode_sym]),
                    (0x1E1, hot[folder_sym]),
                    (0x1E2, hot[file_sym]),
                ] + stock[4:]
                if got != want:
                    failures.append(
                        f"{name}: {label} inserted rows/stock order mismatch: {got}")
        if dbg[0] != 1 or dbg[9] != 9:
            failures.append(f"{name}: menu init did not complete ({dbg[0]}/{dbg[9]})")
        expected_entries = [
            (0x0, 0), (0x3, 0), (0x1, 0), (0xE, 0), (0xD, 0), (0xC, 0),
            (0xF, 0), (0x10, 0), (0x11, 0), (0x12, 0), (0x7, 0), (0x5, 0),
            (0x1E4, 0), (0x1E5, 0), (0x1E3, 0), (0x7FFFFFFE, 0),
        ]
        if [entry[0] for entry in film_entries] != [entry[0] for entry in expected_entries]:
            failures.append(
                f"{name}: FILM SIMULATION extension changed stock slots: {film_entries}")
        if film_table_raw[4] | (film_table_raw[5] << 8) != 0x42E:
            failures.append(f"{name}: film table group is not 0x42E")
        if name == "movie_ra":
            # The movie path reaches our get/commit wrappers (dbg[12]/dbg[13])
            # but the still-menu pred/gate helpers are not on this route.
            hooks_ok = bool(dbg[8]) if ai_lut else bool(dbg[7] and dbg[13])
            if not hooks_ok:
                failures.append(f"{name}: movie menu commit hooks did not run ({dbg[:14]})")
        elif name == "movie_display_only":
            hooks_ok = bool(dbg[8]) if ai_lut else bool(dbg[7] and dbg[8])
            if not hooks_ok:
                failures.append(f"{name}: movie IQ mode hooks did not run ({dbg[:14]})")
        else:
            hooks_ok = (
                dbg[2] and dbg[4] and dbg[6] and dbg[8] if ai_lut else
                dbg[2] and dbg[4] and (dbg[6] or dbg[12]) and
                (dbg[8] or dbg[13]))
            if not hooks_ok:
                failures.append(f"{name}: custom menu hooks did not run ({dbg[2:9]})")
        if name != "movie_ra" and ext_movie != 0:
            failures.append(f"{name}: movie state unexpectedly {ext_movie}")
        if any(bkt_exts):
            failures.append(f"{name}: BKT state unexpectedly {bkt_exts}")
        if raw_ext != 0:
            failures.append(f"{name}: RAW state unexpectedly {raw_ext}")
        if dbg[10] < 1:
            failures.append(f"{name}: directory scan task did not run")
        if state["scan_pending"] != 0:
            failures.append(f"{name}: scan still pending")
        if ai_lut and (state["scan_request"] != 0 or state["menu_lock"] != 0):
            failures.append(
                f"{name}: AI shared request/lock not cleared: "
                f"scan_request={state['scan_request']} "
                f"menu_lock={state['menu_lock']}")
        if state["folder_name"] != "LT1":
            failures.append(f"{name}: default folder name {state['folder_name']!r}")
        if lut_dbg["HITS_CLOSE_FAIL"] != 0:
            failures.append(f"{name}: unexpected close failure")

        if name in ("film_custom", "mode_to_custom"):
            if guard[0] != 1 or lut_dbg["READY"] != 1:
                failures.append(f"{name}: LUT not ready ({guard[0]}/{lut_dbg['READY']})")
            if lut_dbg["TASK_CREATED"] != 1 or guard[1] != 1:
                failures.append(f"{name}: LUT task not created")
            if lut_dbg["HITS_CUSTOM"] == 0:
                failures.append(f"{name}: custom LUT table was never requested")
            if (state["mode"], state["folder"], state["file"], state["file_count"],
                state["file_name"]) != (2, 0, 0, 2, "BW.CUB"):
                failures.append(f"{name}: wrong selection {state}")
            if ext != 1:
                failures.append(f"{name}: film extension {ext}, expected 1 (CUSTOM)")
            if dbg[11] != 2:
                failures.append(f"{name}: scanner kept {dbg[11]} LT1 files, expected 2")
            if views != [0, 1]:
                failures.append(f"{name}: CUSTOM should fill both views, got {views}")
            if name == "film_custom":
                hooks_ok = (
                    dbg[12] != 0 and dbg[8] != 0 if ai_lut else
                    dbg[12] != 0 and dbg[13] != 0)
                if not hooks_ok:
                    failures.append(f"{name}: extended film menu hooks not called")
            if name == "mode_to_custom" and dbg[6] == 0:
                failures.append(f"{name}: IQ mode hook not called")
            failures += [f"{name}: {e}" for e in check_bw_table(table)]
        elif name in ("display_only", "movie_display_only"):
            if ext != 0 or ext_movie != 0:
                failures.append(
                    f"{name}: display-only changed capture extension {ext}/{ext_movie}")
            if state["mode"] != 1:
                failures.append(f"{name}: shared mode {state['mode']}, expected 1")
            if guard[0] != 1 or lut_dbg["READY"] != 1:
                failures.append(f"{name}: LUT not ready ({guard[0]}/{lut_dbg['READY']})")
            if views != [1]:
                failures.append(f"{name}: expected only monitor view to use custom table, got {views}")
            if (state["folder"], state["file"], state["file_name"]) != (0, 0, "BW.CUB"):
                failures.append(f"{name}: wrong LUT selection {state}")
        elif name in ("film_ra", "film_nn"):
            if guard[0] != 0:
                failures.append(f"{name}: custom LUT unexpectedly ready")
            want_ext = 2 if name == "film_ra" else 3
            if ext != want_ext:
                failures.append(f"{name}: film extension {ext}, expected {want_ext}")
            if ext_movie != 0:
                failures.append(f"{name}: movie state unexpectedly {ext_movie}")
            if state["mode"] != 0:
                failures.append(f"{name}: custom LUT mode {state['mode']}, expected OFF")
            lut_addr = 0x01088300 if name == "film_ra" else 0x01080300
            expected = args.ffboot.read_bytes()[lut_addr:lut_addr + TABLE_BYTES]
            if (state["mode"], state["folder"], state["file"], state["file_count"],
                state["file_name"]) != (0, 0, 0, 2, "BW.CUB"):
                failures.append(f"{name}: wrong selection {state}")
            if expected:
                matching = [i for i in range(2)
                            if dest[i * VIEW_BYTES:(i + 1) * VIEW_BYTES] == expected]
                if matching != [0, 1]:
                    failures.append(
                        f"{name}: expected both views to match stock LUT, got {matching}")
            else:
                failures.append(f"{name}: missing source LUT at {lut_addr:#x}")
        elif name == "movie_ra":
            if ext != 0 or ext_movie != 2:
                failures.append(
                    f"{name}: still/movie extension {ext}/{ext_movie}, expected 0/2")
            if state["mode"] != 0:
                failures.append(f"{name}: custom LUT mode {state['mode']}, expected OFF")
            lut_addr = 0x01088300
            expected = args.ffboot.read_bytes()[lut_addr:lut_addr + TABLE_BYTES]
            if (state["mode"], state["folder"], state["file"], state["file_count"],
                state["file_name"]) != (0, 0, 0, 2, "BW.CUB"):
                failures.append(f"{name}: wrong selection {state}")
            if expected:
                matching = [i for i in range(2)
                            if dest[i * VIEW_BYTES:(i + 1) * VIEW_BYTES] == expected]
                if matching != [0, 1]:
                    failures.append(
                        f"{name}: expected both views to match stock LUT, got {matching}")
            else:
                failures.append(f"{name}: missing source LUT at {lut_addr:#x}")
        elif name in ("stock_sepia", "stock_mono"):
            if ext != 0:
                failures.append(f"{name}: film extension {ext}, expected stock")
            if state["mode"] != 0:
                failures.append(f"{name}: custom LUT mode {state['mode']}, expected OFF")
            # The default STILLS + DISPLAY LUT may have been loaded at boot and
            # counted in cumulative HITS_CUSTOM before the operator selected
            # this stock film.  After selecting it, mode must be OFF and the
            # custom table must not be routed; the stock-view equality below is
            # the authoritative check.
            if ai_lut and lut_dbg["READY"] != 0:
                failures.append(
                    f"{name}: AI OFF mode still has LUT ready="
                    f"{lut_dbg['READY']} after selecting stock film")
            # The stock black-and-white/SEPIA path must not silently use the
            # donor NN/RA LUT data now that those simulations have their own
            # extra menu entries.
            for label, lut_addr in (("REALA ACE", 0x01088300),
                                    ("NOSTALGIC Neg.", 0x01080300)):
                expected = args.ffboot.read_bytes()[lut_addr:lut_addr + TABLE_BYTES]
                if expected and any(
                        dest[i * VIEW_BYTES:(i + 1) * VIEW_BYTES] == expected
                        for i in range(2)):
                    failures.append(f"{name}: stock path unexpectedly used {label} LUT")

    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("extra FILM SIMULATION slots emulator test OK "
          "(CUSTOM LUT, REALA ACE, NOSTALGIC Neg., stock SEPIA)")
    print(f"evidence dir: {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
