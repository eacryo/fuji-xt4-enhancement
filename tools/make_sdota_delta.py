#!/usr/bin/env python3
"""Create a page-granular SD_OTA delta from one firmware pair to another.

The camera-side first implementation of command 4 (HS_NET_CMD_DELTA) accepts a
32-byte header followed by one record per changed 4 KiB page:

  header: magic 'XTDL', version 1, ffboot_len, ffinit_len,
          target_ffboot_crc32, target_ffinit_crc32, records, 0
  record: file_id (1=ffboot, 2=ffinit), offset, length, old_crc32,
          new_crc32, then `length` bytes of target data

Each changed page carries CRC32 of both the base page (validated before any
write) and the replacement page (checked after receive and after read-back).
Both files must keep the same length between base and target.
"""
from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

MAGIC = 0x4C445458  # 'XTDL' little-endian
VERSION = 1
PAGE = 4096


def page_records(file_id: int, base: bytes, target: bytes) -> list[bytes]:
    if len(base) != len(target):
        raise ValueError(f"file_id {file_id}: base length {len(base)} != target {len(target)}")
    records: list[bytes] = []
    for offset in range(0, len(target), PAGE):
        old_page = base[offset:offset + PAGE]
        new_page = target[offset:offset + PAGE]
        if old_page == new_page:
            continue
        records.append(struct.pack(
            "<IIIII", file_id, offset, len(new_page),
            zlib.crc32(old_page) & 0xFFFFFFFF,
            zlib.crc32(new_page) & 0xFFFFFFFF,
        ) + new_page)
    return records


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-ffboot", type=Path, required=True)
    ap.add_argument("--base-ffinit", type=Path, required=True)
    ap.add_argument("--target-ffboot", type=Path, required=True)
    ap.add_argument("--target-ffinit", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args(argv)

    base_ffboot = args.base_ffboot.read_bytes()
    base_ffinit = args.base_ffinit.read_bytes()
    target_ffboot = args.target_ffboot.read_bytes()
    target_ffinit = args.target_ffinit.read_bytes()
    if not (0x4800 <= len(target_ffboot) <= 0x05000000):
        raise SystemExit("target ffboot has invalid length")
    if not (0x4800 <= len(target_ffinit) <= 0x20000):
        raise SystemExit("target ffinit has invalid length")
    records = (page_records(1, base_ffboot, target_ffboot)
               + page_records(2, base_ffinit, target_ffinit))
    if not (1 <= len(records) <= 4096):
        raise SystemExit(f"delta has {len(records)} records; camera accepts 1..4096")
    header = struct.pack(
        "<8I", MAGIC, VERSION, len(target_ffboot), len(target_ffinit),
        zlib.crc32(target_ffboot) & 0xFFFFFFFF,
        zlib.crc32(target_ffinit) & 0xFFFFFFFF,
        len(records), 0,
    )
    payload = header + b"".join(records)
    args.output.write_bytes(payload)
    pages_fb = sum(1 for r in records if struct.unpack_from("<I", r, 0)[0] == 1)
    pages_fi = len(records) - pages_fb
    print(f"delta: {len(payload)} bytes, {len(records)} pages "
          f"(ffboot {pages_fb}, ffinit {pages_fi}); output {args.output}")
    print(f"target ffboot sha256 {__import__('hashlib').sha256(target_ffboot).hexdigest()}")
    print(f"target ffinit sha256 {__import__('hashlib').sha256(target_ffinit).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
