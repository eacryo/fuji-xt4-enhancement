#!/usr/bin/env python3
"""Generate a set of visibly different 16^3 .CUB 3D LUTs for X-T4 testing.

All outputs use the unit input domain and the standard .cube ordering (red is
the fastest-varying coordinate).  They are intentionally strong and easy to
tell apart in the EVF/LCD and in saved JPEGs.  Output to a staging directory;
copy the files into a card folder named LTn (for example LT2) yourself.
"""
from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def clamp(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def smooth(v: float) -> float:
    v = clamp(v)
    return v * v * (3.0 - 2.0 * v)


def luma(r: float, g: float, b: float) -> float:
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def mix(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def saturate(rgb: tuple[float, float, float], amount: float) -> tuple[float, float, float]:
    r, g, b = rgb
    y = luma(r, g, b)
    return (clamp(y + (r - y) * amount),
            clamp(y + (g - y) * amount),
            clamp(y + (b - y) * amount))


def contrast(rgb: tuple[float, float, float], amount: float) -> tuple[float, float, float]:
    return tuple(clamp(mix(v, smooth(v), amount)) for v in rgb)  # type: ignore[return-value]


def look(name: str, r: float, g: float, b: float) -> tuple[float, float, float]:
    rgb = (r, g, b)
    y = luma(r, g, b)

    if name == "WARM":
        r, g, b = saturate(rgb, 1.08)
        rgb = contrast((r, g, b), 0.18)
        r, g, b = rgb
        return clamp(r * 1.07 + 0.012), clamp(g * 1.015 + 0.006), clamp(b * 0.91)
    if name == "COOL":
        r, g, b = saturate(rgb, 1.05)
        rgb = contrast((r, g, b), 0.12)
        r, g, b = rgb
        return clamp(r * 0.92), clamp(g * 1.01 + 0.005), clamp(b * 1.10 + 0.015)
    if name == "VIVID":
        rgb = contrast(rgb, 0.38)
        return saturate(rgb, 1.42)
    if name == "HIGH":
        rgb = contrast(rgb, 0.85)
        return saturate(rgb, 1.12)
    if name == "FLAT":
        rgb = saturate(rgb, 0.68)
        return tuple(clamp(0.055 + 0.90 * v) for v in rgb)  # type: ignore[return-value]
    if name == "FADE":
        rgb = contrast(saturate(rgb, 0.72), 0.05)
        return clamp(0.075 + 0.94 * rgb[0] + 0.018), clamp(0.072 + 0.94 * rgb[1]), clamp(0.070 + 0.94 * rgb[2] + 0.012)
    if name == "GOLD":
        rgb = contrast(saturate(rgb, 1.12), 0.24)
        return clamp(rgb[0] * 1.12 + 0.025), clamp(rgb[1] * 1.015 + 0.012), clamp(rgb[2] * 0.82)
    if name == "CROSS":
        rgb = contrast(saturate(rgb, 1.16), 0.55)
        r, g, b = rgb
        shadow = (1.0 - y) ** 2
        high = y ** 2
        return (clamp(r + 0.09 * high - 0.05 * shadow),
                clamp(g + 0.04 * high + 0.04 * shadow),
                clamp(b + 0.10 * shadow - 0.06 * high))
    if name == "TEAL":
        rgb = contrast(saturate(rgb, 1.10), 0.38)
        r, g, b = rgb
        shadow = (1.0 - y) ** 2
        high = y ** 2
        return (clamp(r - 0.065 * shadow + 0.11 * high),
                clamp(g + 0.035 * shadow + 0.025 * high),
                clamp(b + 0.085 * shadow - 0.075 * high))
    if name == "INVERT":
        return 1.0 - r, 1.0 - g, 1.0 - b
    if name == "NIGHT":
        yy = clamp(y ** 0.88)
        return clamp(0.04 * yy), clamp(0.05 + 1.02 * yy), clamp(0.06 * yy)
    if name == "SWAPRB":
        return b, g, r
    if name == "BWHIGH":
        yy = smooth(y)
        return yy, yy, yy
    raise KeyError(name)


LOOKS = (
    ("WARM", "暖色人像：略增饱和度，红黄偏暖，蓝通道压低"),
    ("COOL", "冷色：红通道略降，蓝/青通道抬高"),
    ("VIVID", "高饱和 + 中对比，颜色最跳"),
    ("HIGH", "高对比黑白之外的强反差：阴影更深、高光更亮"),
    ("FLAT", "低对比、低饱和、黑位抬起，接近 log 平片"),
    ("FADE", "褪色哑光：黑位抬起、低饱和、略偏暖"),
    ("GOLD", "金黄色调：强暖高光，蓝通道大幅压低"),
    ("CROSS", "交叉冲洗感：青绿阴影 + 暖黄高光"),
    ("TEAL", "青橙色调：阴影偏青、高光偏橙"),
    ("INVERT", "全彩负片：RGB 直接反转，最容易确认 LUT 是否生效"),
    ("NIGHT", "夜视绿：亮度转单色绿色"),
    ("SWAPRB", "诊断用：交换红/蓝通道，转盘颜色会明显互换"),
    ("BWHIGH", "高反差黑白：Rec.709 亮度再加强对比"),
)


def write_lut(path: Path, name: str, size: int) -> None:
    lines = [
        f'TITLE "XT4 TEST {name}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    n = size
    for b in range(n):
        bv = b / (n - 1)
        for g in range(n):
            gv = g / (n - 1)
            for r in range(n):
                rv = r / (n - 1)
                out = look(name, rv, gv, bv)
                lines.append(f"{out[0]:.6f} {out[1]:.6f} {out[2]:.6f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--size", type=int, default=16, help="cube edge (16..65)")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "luts" / "test")
    args = ap.parse_args()
    if not 16 <= args.size <= 65:
        ap.error("--size must be between 16 and 65")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, _desc in LOOKS:
        path = args.out_dir / f"{name}.CUB"
        write_lut(path, name, args.size)
        print(f"wrote {path} ({args.size}^3, {path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
