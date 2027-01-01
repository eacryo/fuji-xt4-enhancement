#!/usr/bin/env python3
"""Decode AI E0/E1 events from an X-T4 AF*.LOG text trace."""
from __future__ import annotations

import argparse
import collections
import re
from pathlib import Path

LINE_RE = re.compile(r"(?:[0-9A-F]{8},){7}[0-9A-F]{8}")


def s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("log", type=Path)
    args = ap.parse_args()
    lines = args.log.read_text("latin1").splitlines()
    header = lines[0] if lines else ""
    print(header)
    fields = header.removeprefix("#AFLOG,").split(",") if header.startswith("#AFLOG,") else []
    freq = int(fields[3], 16) if len(fields) == 4 else 0

    rows = [[int(x, 16) for x in ln.split(",")]
            for ln in lines if LINE_RE.fullmatch(ln)]
    e0, e1, e2, e8, e9 = [], [], [], [], []
    ea, eb, ec, ed, ee = [], [], [], [], []
    for r in rows:
        seq, event, tick, time_hi = r[0], r[1], r[2], r[3]
        if event == 0xE0:
            e0.append((seq, tick, r[4], r[5], s16(r[6] >> 16),
                       s16(r[6] & 0xFFFF), r[7] >> 16, r[7] & 0xFFFF))
        elif event == 0xE1:
            e1.append((seq, tick, r[4], r[5] >> 16, r[5] & 0xFFFF,
                       s16(r[6] >> 16), s16(r[6] & 0xFFFF),
                       s16(r[7] >> 16), s16(r[7] & 0xFFFF)))
        elif event == 0xE2:
            e2.append((seq, tick, r[4], r[5], r[6] >> 16, r[6] & 0xFFFF,
                       r[7] >> 16, r[7] & 0xFFFF))
        elif event == 0xE8:
            e8.append((seq, tick, r[4], r[5] >> 16, r[5] & 0xFFFF,
                       r[6] >> 16, r[6] & 0xFFFF,
                       r[7] >> 16, r[7] & 0xFFFF))
        elif event == 0xE9:
            e9.append((seq, tick, r[4], r[5] >> 16, r[5] & 0xFFFF,
                       r[6] >> 16, r[6] & 0xFFFF,
                       r[7] >> 16, r[7] & 0xFFFF))
        elif event == 0xEA:
            ea.append((seq, tick, r[4], r[5] >> 24, (r[5] >> 16) & 0xFF,
                       (r[5] >> 8) & 0xFF, r[5] & 0xFF,
                       s16(r[6] >> 16), s16(r[6] & 0xFFFF), r[7]))
        elif event == 0xEB:
            eb.append((seq, tick, r[4], r[5], r[6], r[7]))
        elif event == 0xEC:
            ec.append((seq, tick, r[4], s16(r[5] >> 16), s16(r[5] & 0xFFFF),
                       s16(r[6] >> 16), s16(r[6] & 0xFFFF),
                       r[7] >> 16, r[7] & 0xFFFF))
        elif event == 0xED:
            ed.append((seq, tick, r[4], s16(r[5] >> 16), s16(r[5] & 0xFFFF)))
        elif event == 0xEE:
            ee.append((seq, tick, r[4], r[5], s16(r[6] >> 16), s16(r[6] & 0xFFFF),
                       r[7] >> 16, r[7] & 0xFFFF))

    print(f"rows={len(rows)} E0={len(e0)} E1={len(e1)} E2={len(e2)} "
          f"E8={len(e8)} E9={len(e9)} EA={len(ea)} EB={len(eb)} "
          f"EC={len(ec)} ED={len(ed)} EE={len(ee)} "
          f"counts={dict(sorted(collections.Counter(x[3] for x in e0).items()))}")
    if e0:
        ticks = e0[-1][1] - e0[0][1]
        secs = f" ({ticks / freq:.2f}s at {freq}Hz)" if freq else ""
        print(f"E0 raw-tick span={e0[0][1]}..{e0[-1][1]} delta={ticks}{secs}")
        print("E0 raw-tick deltas:",
              dict(sorted(collections.Counter(b[1] - a[1]
                           for a, b in zip(e0, e0[1:])).items())))
    if e1:
        by_seq = {x[2]: x for x in e0}
        eye_delta = collections.Counter(x[1] - by_seq[x[2]][1]
                                        for x in e1 if x[2] in by_seq)
        print("E0->E1 raw-tick deltas:", dict(sorted(eye_delta.items())))
        bounds = all(0 <= v < lim for x in e1 for v, lim in (
            (x[5], 640), (x[6], 480), (x[7], 640), (x[8], 480)))
        print(f"E1 eye coordinates in frame: {bounds}")
    if e2:
        print(f"E2 injected request ids={[x[3] for x in e2]}")
    for seq, tick, ai_seq, count, cx, cy, h, fq in e0:
        print(f"E0 slot={seq} tick={tick} seq={ai_seq} count={count} "
              f"cx={cx} cy={cy} h={h} face_q={fq}")
    for seq, tick, ai_seq, hq, fq, e0x, e0y, e1x, e1y in e1:
        print(f"E1 slot={seq} tick={tick} seq={ai_seq} head_q={hq} face_q={fq} "
              f"e0=({e0x},{e0y}) e1=({e1x},{e1y})")
    for seq, tick, ai_seq, req, scale, size, x, y in e2:
        print(f"E2 slot={seq} tick={tick} seq={ai_seq} request={req} "
              f"scale={scale} size={size} x={x} y={y}")
    for seq, tick, req, e0x, e0y, e1x, e1y, fq, hq in e8:
        print(f"E8 slot={seq} tick={tick} request={req} "
              f"e0=({e0x},{e0y}) e1=({e1x},{e1y}) face_q={fq} head_q={hq}")
    for seq, tick, req, dcx, dcy, acx, acy, fq, hq in e9:
        print(f"E9 slot={seq} tick={tick} request={req} "
              f"desc=({dcx},{dcy}) ai=({acx},{acy}) face_q={fq} head_q={hq}")
    for seq, tick, req, eye_mode, flags, fq, hq, cx, cy, h in ea:
        print(f"EA slot={seq} tick={tick} request={req} eye_mode={eye_mode} "
              f"flags={flags:#x} face_q={fq} head_q={hq} center=({cx},{cy}) h={h}")
    for seq, tick, req, enabled, eye_mode, suspended in eb:
        print(f"EB slot={seq} tick={tick} request={req} enabled={enabled} "
              f"eye_mode={eye_mode} suspended={suspended}")
    for seq, tick, req, dcx, dcy, acx, acy, dw, dh in ec:
        print(f"EC slot={seq} tick={tick} request={req} desc=({dcx},{dcy}) "
              f"ai=({acx},{acy}) desc_size=({dw},{dh})")
    for seq, tick, req, ax, ay in ed:
        print(f"ED slot={seq} tick={tick} request={req} anchor=({ax},{ay})")
    for seq, tick, req, count, x, y, w, h in ee:
        print(f"EE slot={seq} tick={tick} request={req} count={count} "
              f"box=({x},{y},{w},{h})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
