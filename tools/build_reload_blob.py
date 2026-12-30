#!/usr/bin/env python3
"""Pack/unpack the compact XT4R staging image for a future RAM reloader.

The raw ffboot is 70,504,448 bytes but only about 8,563 of its 17,213 4 KiB
pages are nonzero.  XT4R stores:
  64-byte header, page bitmap, then the nonzero pages in increasing order.
A loader can reconstruct the exact raw image by zeroing the destination and
copying payload pages according to the bitmap.
"""
from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

MAGIC = 0x52345458  # 'XT4R' little-endian
VERSION = 1
HEADER = struct.Struct("<IIIIIIIIII24s")
assert HEADER.size == 64
PAGE = 4096


def crc(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def pack(raw: bytes) -> bytes:
    page_count = (len(raw) + PAGE - 1) // PAGE
    padded = raw + b"\0" * (page_count * PAGE - len(raw))
    bitmap = bytearray((page_count + 7) // 8)
    nonzero = []
    for index in range(page_count):
        page = padded[index * PAGE:(index + 1) * PAGE]
        if any(page):
            bitmap[index >> 3] |= 1 << (index & 7)
            nonzero.append(page)
    payload = b"".join(nonzero)
    header = HEADER.pack(MAGIC, VERSION, len(raw), PAGE, page_count,
                         len(nonzero), len(payload), crc(raw), len(bitmap),
                         crc(bytes(bitmap) + payload), b"\0" * 24)
    return header + bytes(bitmap) + payload


def unpack(blob: bytes) -> bytes:
    if len(blob) < HEADER.size:
        raise ValueError("short XT4R header")
    (magic, version, image_size, page_size, page_count, nonzero_pages,
     payload_size, image_crc, bitmap_size, payload_crc, _reserved) = HEADER.unpack(
        blob[:HEADER.size])
    if magic != MAGIC or version != VERSION:
        raise ValueError("bad XT4R magic/version")
    if page_size != PAGE or page_count != (image_size + PAGE - 1) // PAGE:
        raise ValueError("bad XT4R geometry")
    if len(blob) != HEADER.size + bitmap_size + payload_size:
        raise ValueError("bad XT4R length")
    if payload_size != nonzero_pages * PAGE:
        raise ValueError("bad XT4R payload count")
    bitmap = blob[HEADER.size:HEADER.size + bitmap_size]
    payload = blob[HEADER.size + bitmap_size:]
    if crc(bitmap + payload) != payload_crc:
        raise ValueError("bad XT4R payload CRC")
    if sum(bin(b).count("1") for b in bitmap) != nonzero_pages:
        raise ValueError("bad XT4R bitmap population")
    out = bytearray(image_size)
    payload_at = 0
    for index in range(page_count):
        if bitmap[index >> 3] & (1 << (index & 7)):
            start = index * PAGE
            take = min(PAGE, image_size - start)
            out[start:start + take] = payload[payload_at:payload_at + take]
            payload_at += PAGE
    if crc(out) != image_crc:
        raise ValueError("bad reconstructed image CRC")
    return bytes(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", type=Path,
                        help="unpack and compare an existing XT4R blob with --ffboot")
    args = parser.parse_args()
    raw = args.ffboot.read_bytes()
    if args.check:
        restored = unpack(args.check.read_bytes())
        if restored != raw:
            raise SystemExit("XT4R reconstruction differs from ffboot")
        print(f"XT4R check OK: {args.check} reconstructs {len(raw)} bytes")
        return 0
    if args.output is None:
        raise SystemExit("--output is required unless --check is used")
    blob = pack(raw)
    restored = unpack(blob)
    if restored != raw:
        raise SystemExit("internal XT4R round-trip failed")
    args.output.write_bytes(blob)
    page_count = (len(raw) + PAGE - 1) // PAGE
    print(f"wrote {args.output}: {len(blob)} bytes "
          f"({page_count} pages, {(len(blob) - HEADER.size - (page_count + 7)//8)//PAGE} nonzero)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
