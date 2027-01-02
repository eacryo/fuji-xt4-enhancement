#!/usr/bin/env python3
"""Measure X-T4 SD-boot image reduction options without modifying firmware.

The reported byte counts are decimal MB (1,000,000 bytes), matching the
existing boot-speed discussion.  The tool is intentionally read-only: it
inspects an ffboot RAM image, an optional ffinit first stage, and an optional
stock ffboot used to estimate an overlay patch.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import struct
import zlib
from pathlib import Path

PAGE = 4096
FAST_READ_START = 0x2000
FAST_READ_END = 0x3400
FAST_READ_GAP_END = 0x3F00
ZERO_RANGES_START = 0x3F00


def page_runs(image: bytes, want_zero: bool) -> list[tuple[int, int]]:
    """Return half-open [start, end) page runs selected by want_zero."""
    out: list[tuple[int, int]] = []
    start = None
    for index in range(len(image) // PAGE):
        zero = not any(image[index * PAGE:(index + 1) * PAGE])
        selected = zero == want_zero
        if selected and start is None:
            start = index
        elif not selected and start is not None:
            out.append((start, index))
            start = None
    if start is not None:
        out.append((start, len(image) // PAGE))
    return out


def load_lz4():
    candidates = [
        "/opt/homebrew/lib/liblz4.dylib",
        "liblz4.so.1",
        "liblz4.so",
        ctypes.util.find_library("lz4"),
        None,
    ]
    seen = set()
    for name in candidates:
        if name is None or name in seen:
            continue
        seen.add(name)
        try:
            lib = ctypes.CDLL(name)
            lib.LZ4_compressBound.argtypes = [ctypes.c_int]
            lib.LZ4_compressBound.restype = ctypes.c_int
            lib.LZ4_compress_default.argtypes = [
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ]
            lib.LZ4_compress_default.restype = ctypes.c_int
            return lib
        except OSError:
            continue
    return None


def lz4_payload(lib, data: bytes, out: ctypes.Array) -> int:
    size = lib.LZ4_compress_default(data, out, len(data), len(out))
    if size <= 0:
        raise ValueError("LZ4_compress_default failed")
    return size


def summarize_ffboot(image: bytes, lz4) -> dict:
    pages = len(image) // PAGE
    zero_pages = sum(
        1 for i in range(pages) if not any(image[i * PAGE:(i + 1) * PAGE])
    )
    zero_runs = page_runs(image, True)
    nonzero_runs = page_runs(image, False)
    payload_bytes = (pages - zero_pages) * PAGE
    bitmap_bytes = (pages + 7) // 8
    # Boot-friendly bitmap layout: one 4 KiB header page + bitmap + paid pages.
    sparse_bitmap_bytes = PAGE + bitmap_bytes + payload_bytes
    # A boot-friendly run-list layout uses one 4 KiB header page and one
    # 16-byte {dst_page, src_offset, page_count, payload_crc32} record per run.
    sparse_runlist_bytes = 4096 + payload_bytes
    result = {
        "image_bytes": len(image),
        "pages": pages,
        "zero_pages": zero_pages,
        "nonzero_pages": pages - zero_pages,
        "zero_page_percent": zero_pages * 100.0 / pages,
        "zero_runs": len(zero_runs),
        "nonzero_runs": len(nonzero_runs),
        "max_zero_run_pages": max((b - a for a, b in zero_runs), default=0),
        "sparse_payload_bytes": payload_bytes,
        "sparse_bitmap_bytes": sparse_bitmap_bytes,
        "sparse_runlist_bytes": sparse_runlist_bytes,
        "sparse_reduction_percent": (
            (len(image) - payload_bytes) * 100.0 / len(image)
        ),
        "lz4": {},
    }
    if lz4 is None:
        return result
    out = ctypes.create_string_buffer(lz4.LZ4_compressBound(len(image)))
    result["lz4"]["whole_raw_block"] = lz4_payload(lz4, image, out)
    # One independent block per non-zero run, matching FCZ1-style staging.
    run_payload = 0
    run_sizes = []
    for start, end in nonzero_runs:
        data = image[start * PAGE:end * PAGE]
        size = lz4_payload(lz4, data, out)
        run_payload += size
        run_sizes.append(size)
    result["lz4"]["nonzero_run_payload"] = run_payload
    result["lz4"]["nonzero_run_sizes"] = run_sizes
    result["lz4"]["nonzero_run_container"] = (
        64 + 12 * len(nonzero_runs) + 4 * len(run_sizes) + run_payload
    )
    result["lz4"]["nonzero_run_4k_container"] = 4096 + run_payload
    for kib in (64, 1024):
        total = 0
        count = 0
        for offset in range(0, len(image), kib * 1024):
            size = lz4_payload(lz4, image[offset:offset + kib * 1024], out)
            total += size
            count += 1
        result["lz4"][f"{kib}k_blocks"] = total + 4 * count
    return result


def summarize_ffinit(data: bytes, ffboot: bytes) -> dict:
    nonzero_fast = sum(1 for x in data[FAST_READ_START:FAST_READ_END] if x)
    expected_len, expected_crc, span = struct.unpack_from("<III", data, 0x4784)
    actual_crc = zlib.crc32(ffboot) & 0xFFFFFFFF
    return {
        "ffinit_bytes": len(data),
        "fast_read_nonzero_bytes_0x2000_0x3400": nonzero_fast,
        "fast_read_present": nonzero_fast != 0,
        "expected_ffboot_bytes": expected_len,
        "expected_ffboot_crc32": f"0x{expected_crc:08x}",
        "actual_ffboot_crc32": f"0x{actual_crc:08x}",
        "crc_matches": expected_crc == actual_crc,
        "length_matches": expected_len == len(ffboot),
        "span_bytes": span,
        "zero_ranges_stage_present": any(data[ZERO_RANGES_START:0x3F68]),
        "free_gap_after_fast_read_to_zero_stage":
            FAST_READ_GAP_END - 0x3438,
        "free_gap_after_fast_read_to_template": 0x4000 - 0x3438,
    }


def summarize_overlay(image: bytes, stock: bytes, lz4) -> dict:
    if len(image) != len(stock):
        raise SystemExit("ffboot and stock must have the same length")
    if len(image) % PAGE:
        raise SystemExit("ffboot length is not 4 KiB aligned")
    changed_pages = []
    changed_bytes = 0
    diff_runs = []
    run_start = None
    for index in range(len(image) // PAGE):
        a = image[index * PAGE:(index + 1) * PAGE]
        b = stock[index * PAGE:(index + 1) * PAGE]
        if a != b:
            changed_pages.append(index)
            changed_bytes += sum(x != y for x, y in zip(a, b))
            if run_start is None:
                run_start = index
        elif run_start is not None:
            diff_runs.append((run_start, index))
            run_start = None
    if run_start is not None:
        diff_runs.append((run_start, len(image) // PAGE))
    page_map = b"".join(struct.pack("<H", i) for i in changed_pages)
    full_pages = b"".join(
        image[i * PAGE:(i + 1) * PAGE] for i in changed_pages
    )
    xor_pages = b"".join(
        bytes(x ^ y for x, y in zip(
            image[i * PAGE:(i + 1) * PAGE], stock[i * PAGE:(i + 1) * PAGE]
        ))
        for i in changed_pages
    )
    result = {
        "changed_pages": len(changed_pages),
        "changed_page_percent": len(changed_pages) * 100.0 / (len(image) // PAGE),
        "changed_bytes": changed_bytes,
        "diff_page_runs": len(diff_runs),
        "changed_page_metadata_bytes": 4 + len(page_map),
        "full_page_overlay_raw_bytes": 4 + len(page_map) + len(full_pages),
        "xor_page_overlay_raw_bytes": 4 + len(page_map) + len(xor_pages),
    }
    if lz4 is not None:
        out = ctypes.create_string_buffer(lz4.LZ4_compressBound(len(full_pages)))
        result["full_page_overlay_lz4_bytes"] = (
            4 + len(page_map) + lz4_payload(lz4, page_map + full_pages, out)
        )
        result["xor_page_overlay_lz4_bytes"] = (
            4 + len(page_map) + lz4_payload(lz4, page_map + xor_pages, out)
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True)
    parser.add_argument("--ffinit", type=Path)
    parser.add_argument("--stock-ffboot", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    image = args.ffboot.read_bytes()
    lz4 = load_lz4()
    report = {"ffboot": summarize_ffboot(image, lz4), "lz4_available": lz4 is not None}
    if args.ffinit:
        report["ffinit"] = summarize_ffinit(args.ffinit.read_bytes(), image)
    if args.stock_ffboot:
        report["stock_overlay"] = summarize_overlay(
            image, args.stock_ffboot.read_bytes(), lz4
        )

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    b = report["ffboot"]
    print(f"ffboot: {b['image_bytes']:,} bytes ({b['image_bytes'] / 1e6:.2f} MB)")
    print(
        f"  pages={b['pages']} zero={b['zero_pages']} "
        f"({b['zero_page_percent']:.2f}%) zero_runs={b['zero_runs']} "
        f"max_zero_run={b['max_zero_run_pages']} pages"
    )
    print(
        f"  sparse payload={b['sparse_payload_bytes']:,} bytes "
        f"({b['sparse_payload_bytes'] / 1e6:.2f} MB, "
        f"reduction={b['sparse_reduction_percent']:.1f}%)"
    )
    print(
        f"  sparse bitmap container={b['sparse_bitmap_bytes']:,} bytes; "
        f"run-list container={b['sparse_runlist_bytes']:,} bytes"
    )
    if report["lz4_available"]:
        l = b["lz4"]
        print(
            f"  LZ4-1 whole raw block={l['whole_raw_block']:,} bytes "
            f"({l['whole_raw_block'] / 1e6:.2f} MB, "
            f"reduction={(b['image_bytes'] - l['whole_raw_block']) * 100 / b['image_bytes']:.1f}%)"
        )
        print(
            f"  LZ4-1 non-zero runs={l['nonzero_run_container']:,} bytes "
            f"({l['nonzero_run_container'] / 1e6:.2f} MB); "
            f"64KiB blocks={l['64k_blocks']:,}; 1MiB blocks={l['1024k_blocks']:,}"
        )
        print(
            f"  LZ4-1 non-zero-run container with 4KiB header="
            f"{l['nonzero_run_4k_container']:,} bytes "
            f"({l['nonzero_run_4k_container'] / 1e6:.2f} MB)"
        )
    else:
        print("  LZ4 unavailable (install liblz4 to measure compressed sizes)")
    if "ffinit" in report:
        f = report["ffinit"]
        print(
            f"ffinit: {f['ffinit_bytes']:,} bytes fast_read={f['fast_read_present']} "
            f"({f['fast_read_nonzero_bytes_0x2000_0x3400']:,} non-zero bytes); "
            f"CRC match={f['crc_matches']}"
        )
        print(
            f"  zero-ranges stage={f['zero_ranges_stage_present']}; "
            f"free after fast-read: {f['free_gap_after_fast_read_to_zero_stage']:,} "
            f"bytes before the optional zero-stage slot, "
            f"{f['free_gap_after_fast_read_to_template']:,} bytes to the template"
        )
    if "stock_overlay" in report:
        o = report["stock_overlay"]
        print(
            f"overlay vs stock: {o['changed_pages']} changed pages "
            f"({o['changed_page_percent']:.2f}%), {o['changed_bytes']:,} changed bytes"
        )
        print(
            f"  full-page raw={o['full_page_overlay_raw_bytes']:,} bytes; "
            f"XOR raw={o['xor_page_overlay_raw_bytes']:,} bytes"
        )
        if "xor_page_overlay_lz4_bytes" in o:
            print(
                f"  LZ4 full-page={o['full_page_overlay_lz4_bytes']:,} bytes; "
                f"LZ4 XOR={o['xor_page_overlay_lz4_bytes']:,} bytes"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
