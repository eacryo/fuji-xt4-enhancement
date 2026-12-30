#!/usr/bin/env python3
"""Analyze XT4D keyless diagnostic snapshots and locate a staging gap.

Inputs are the text files written by tools/hotswap_server.py:
  magic=0x44345458 version=1 count=N
  <N hex words>

Recognised snapshots:
  count=4608  full active resource table at 0x037311D8 (512 x 9 words)
  count=37    L1 entries 0x50..0x74 from TTBR0 base 0x0011C000
  count=1280  the five L2 tables used by the candidate range (pending)
"""
from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_reload_blob  # noqa: E402

IMAGE_END = 0x0433D000
CONTROLLER_END = 0x04530000
CANDIDATE = (0x05000000, 0x05000000 + 36 * 1024 * 1024)  # 36 MiB
L2_TABLES = [
    (0x05300000, 0x0009F400),
    (0x05800000, 0x0009EC00),
    (0x05D00000, 0x0009E000),
    (0x06700000, 0x0009E400),
    (0x07000000, 0x0009E800),
]


def read_diag(path: Path) -> tuple[int, list[int]]:
    lines = path.read_text().splitlines()
    if len(lines) < 2 or not lines[0].startswith("magic="):
        raise ValueError(f"{path}: not a DIAG text file")
    header = dict(item.split("=", 1) for item in lines[0].split())
    magic = int(header["magic"], 0)
    count = int(header["count"], 0)
    values = [int(v, 16) for v in lines[1].split()]
    if magic != 0x44345458 or len(values) != count:
        raise ValueError(f"{path}: bad magic/count")
    return count, values


def pick(diag_dir: Path, count: int) -> Path | None:
    for path in sorted(diag_dir.glob("DIAG-*.txt"), reverse=True):
        try:
            if read_diag(path)[0] == count:
                return path
        except ValueError:
            continue
    return None


def analyze_resources(values: list[int]) -> list[tuple[int, int, int, int]]:
    entries = [values[i * 9:(i + 1) * 9] for i in range(512)]
    ranges = []
    for i, e in enumerate(entries):
        if any(e) and e[4] != 0:
            ranges.append((e[3], e[3] + e[4], i, e[1]))
    return sorted(ranges)


def analyze_l1(values: list[int]) -> list[tuple[int, int, str]]:
    out = []
    for i, entry in enumerate(values):
        section = 0x05000000 + i * 0x100000
        if (entry & 3) == 2:
            out.append((section, entry, "section"))
        elif (entry & 3) == 1:
            out.append((section, entry & 0xFFFFFC00, "l2"))
        else:
            out.append((section, entry, "invalid"))
    return out


def analyze_l2(values: list[int]) -> None:
    if len(values) != 1280:
        raise ValueError("L2 snapshot must have 1280 words")
    for table_index, (section, table_base) in enumerate(L2_TABLES):
        entries = values[table_index * 256:(table_index + 1) * 256]
        kinds = collections.Counter(e & 3 for e in entries)
        attrs = collections.Counter(e & 0xFFF for e in entries)
        bad = [i for i, e in enumerate(entries) if (e & 3) != 2]
        print(f"L2 {table_base:#010x} for {section:#010x}: "
              f"low-bits={dict(kinds)} attr={dict(attrs)} bad={len(bad)}")
        if bad:
            print(f"  first non-page entries: {bad[:8]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diag-dir", type=Path,
                        default=Path("artifacts/xt4-wifi-logs"))
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--l1", type=Path)
    parser.add_argument("--l2", type=Path)
    parser.add_argument("--blob", type=Path,
                        help="XT4R staging blob to check against the candidate")
    args = parser.parse_args()
    diag_dir = args.diag_dir
    res_path = args.resources or pick(diag_dir, 4608)
    l1_path = args.l1 or pick(diag_dir, 37)
    l2_path = args.l2 or pick(diag_dir, 1280)

    if res_path:
        _, values = read_diag(res_path)
        ranges = analyze_resources(values)
        print(f"resource snapshot: {res_path} ({len(ranges)} active)")
        for start, end, entry, ident in ranges:
            print(f"  entry {entry:3d} id={ident:#010x} {start:#010x}..{end:#010x} "
                  f"({end - start:#x})")
        occupied = sorted((a, b) for a, b, _, _ in ranges)
        for start, end in occupied:
            if start < CANDIDATE[1] and CANDIDATE[0] < end:
                print(f"WARNING candidate overlaps active range {start:#x}..{end:#x}")
        gap_start, gap_end = CONTROLLER_END, 0x09E54000
        inside = [(a, b) for a, b in occupied
                  if a < gap_end and gap_start < b]
        print(f"candidate {CANDIDATE[0]:#x}..{CANDIDATE[1]:#x} "
              f"({CANDIDATE[1] - CANDIDATE[0]:#x} bytes) "
              f"active_overlaps={len(inside)}")
        if not inside:
            print("candidate lies in the resource-table free gap "
                  f"{gap_start:#x}..{gap_end:#x}")
    else:
        print("resource snapshot: not found")

    if l1_path:
        _, values = read_diag(l1_path)
        print(f"L1 snapshot: {l1_path}")
        for vmaddr, value, kind in analyze_l1(values):
            print(f"  {vmaddr:#010x}: {value:#010x} {kind}")
    else:
        print("L1 snapshot: not found")

    if l2_path:
        print(f"L2 snapshot: {l2_path}")
        analyze_l2(read_diag(l2_path)[1])
    else:
        print("L2 snapshot: not found (pending; no hardware data yet)")

    if args.blob:
        blob = args.blob.read_bytes()
        build_reload_blob.unpack(blob)  # validates magic, footprint and CRCs
        capacity = CANDIDATE[1] - CANDIDATE[0]
        print(f"XT4R blob: {args.blob} ({len(blob)} bytes)")
        print(f"candidate capacity: {capacity:#x} ({capacity} bytes); "
              f"headroom: {capacity - len(blob):#x} bytes")
        if len(blob) > capacity:
            print("ERROR: XT4R blob does not fit candidate staging region")
            return 1
        print("PASS blob fits candidate capacity (memory safety still unproven)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
