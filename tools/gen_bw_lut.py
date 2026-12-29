#!/usr/bin/env python3
"""Generate a neutral black-and-white 3D LUT (.cube/.CUB) for testing.

Every input colour (R, G, B) maps to grey Y using the requested luma
coefficients; R=G=B=Y.  The output is a normal text 3D LUT that the X-T4
Phase 1 SD-card loader accepts (LUT_3D_SIZE 16..65, unit domain) and that any
other .cube reader can also use.

Examples:
  tools/gen_bw_lut.py                       # luts/BW.CUB, 33^3, Rec.709 luma
  tools/gen_bw_lut.py --size 17 --out /tmp/BW.CUB
  tools/gen_bw_lut.py --coeff rec601 --size 33
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COEFFS = {
    "rec709": (0.2126, 0.7152, 0.0722),
    "rec601": (0.299, 0.587, 0.114),
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--size", type=int, default=33, help="cube edge (16..65)")
    ap.add_argument("--coeff", choices=sorted(COEFFS), default="rec709")
    ap.add_argument("--out", type=Path, default=ROOT / "luts" / "BW.CUB")
    args = ap.parse_args()
    if not 16 <= args.size <= 65:
        ap.error("--size must be between 16 and 65")
    cr, cg, cb = COEFFS[args.coeff]
    n = args.size
    lines = [
        f'TITLE "XT4 BW TEST {args.coeff.upper()}"',
        f"LUT_3D_SIZE {n}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    for b in range(n):
        bv = b / (n - 1)
        for g in range(n):
            gv = g / (n - 1)
            for r in range(n):
                rv = r / (n - 1)
                y = cr * rv + cg * gv + cb * bv
                if y < 0.0:
                    y = 0.0
                elif y > 1.0:
                    y = 1.0
                lines.append(f"{y:.6f} {y:.6f} {y:.6f}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {args.out} ({n}^3, {args.out.stat().st_size} bytes, {args.coeff})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
