#!/usr/bin/env python3
"""Prepare an experimental X-T4 SD-boot ffboot from an ELF module.

The base ffinit/ffboot pair must use the X-T4 service-card layout that stores
the ffboot length at ffinit+0x4784, its CRC32 at +0x4788 and its 64 KiB-aligned
span at +0x478C. This is the layout used by Kailujiang/X-T4-SDboot v1.0
(X-T4 2.12); other loaders are refused unless their header matches the base.

Only PT_LOAD file bytes are copied into the raw ffboot RAM image. BSS is NOT
written; a BSS range beyond the image (or anywhere else) is still unverified.
This tool is for offline experiments only and produces nothing that is ready
to place on a camera.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

FFINIT_SIZE_OFFSET = 0x4784
FFINIT_CRC_OFFSET = 0x4788
FFINIT_SPAN_OFFSET = 0x478C
PT_LOAD = 1


def align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def same_path(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return a.samefile(b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def parse_segments(data: bytes) -> list[dict]:
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise ValueError("expected a 32-bit little-endian ELF")
    if len(data) < 0x34:
        raise ValueError("ELF header is truncated")
    phoff = struct.unpack_from("<I", data, 0x1C)[0]
    phentsize = struct.unpack_from("<H", data, 0x2A)[0]
    phnum = struct.unpack_from("<H", data, 0x2C)[0]
    segments = []
    for index in range(phnum):
        off = phoff + index * phentsize
        (p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz,
         p_flags, p_align) = struct.unpack_from("<8I", data, off)
        if p_type != PT_LOAD:
            continue
        if p_filesz > p_memsz:
            raise ValueError(f"PT_LOAD filesz {p_filesz:#x} exceeds memsz {p_memsz:#x}")
        if p_offset + p_filesz > len(data):
            raise ValueError("PT_LOAD file range lies outside the ELF file")
        address = p_paddr or p_vaddr
        segments.append({
            "address": address,
            "vaddr": p_vaddr,
            "paddr": p_paddr,
            "offset": p_offset,
            "align": p_align,
            "filesz": p_filesz,
            "memsz": p_memsz,
            "flags": p_flags,
            "payload": data[p_offset:p_offset + p_filesz],
        })
    return segments


def load_segments(path: Path) -> list[dict]:
    return parse_segments(path.read_bytes())


def check_zero_tail(image: bytes | bytearray, start: int, length: int) -> bool:
    """Reject nonzero in-image bytes even when the tail crosses the image end.

    Returns True when part of the zero-init tail lies outside the image.
    """
    end = start + length
    inside_end = min(end, len(image))
    if start < inside_end and any(image[start:inside_end]):
        raise ValueError(
            f"BSS/zero tail {start:#x}..{end:#x} contains non-zero bytes inside the image"
        )
    return end > len(image)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True, help="base ffboot.bin")
    parser.add_argument("--ffinit", type=Path, required=True, help="base ffinit.bin")
    parser.add_argument("--elf", type=Path, required=True, help="compiled module ELF")
    parser.add_argument("--output", type=Path, required=True, help="output directory")
    parser.add_argument("--force", action="store_true",
                        help="allow overwriting non-zero bytes in the base image")
    args = parser.parse_args(argv)

    for output_path in (args.output / "ffboot.bin", args.output / "ffinit.bin"):
        for input_path in (args.ffboot, args.ffinit, args.elf):
            if same_path(output_path, input_path):
                raise SystemExit(
                    f"refusing output path {output_path} that aliases input {input_path}"
                )
    if args.output.exists():
        raise SystemExit(
            f"output path {args.output} already exists; choose a new directory"
        )

    base_boot = args.ffboot.read_bytes()
    base_init = args.ffinit.read_bytes()
    if len(base_init) < FFINIT_SPAN_OFFSET + 4:
        raise SystemExit("ffinit is too small to contain the expected header fields")

    size = struct.unpack_from("<I", base_init, FFINIT_SIZE_OFFSET)[0]
    crc = struct.unpack_from("<I", base_init, FFINIT_CRC_OFFSET)[0]
    span = struct.unpack_from("<I", base_init, FFINIT_SPAN_OFFSET)[0]
    actual_crc = zlib.crc32(base_boot) & 0xFFFFFFFF
    actual_span = align_up(len(base_boot), 0x10000)
    if size != len(base_boot) or crc != actual_crc or span != actual_span:
        raise SystemExit(
            "base ffinit does not match base ffboot layout fields: "
            f"ffinit(len={size:#x}, crc={crc:#010x}, span={span:#x}) vs "
            f"ffboot(len={len(base_boot):#x}, crc={actual_crc:#010x}, span={actual_span:#x})"
        )

    image = bytearray(base_boot)
    zero_tails = []
    full_ranges = []
    wrote = []
    for segment in load_segments(args.elf):
        address, filesz, memsz = segment["address"], segment["filesz"], segment["memsz"]
        if address < 0 or memsz < filesz:
            raise SystemExit(f"invalid PT_LOAD range at {address:#x}")
        full_ranges.append((address, address + memsz))
        if filesz:
            if address + filesz > len(image):
                raise SystemExit(
                    f"segment {address:#x}..{address + filesz:#x} lies outside base ffboot "
                    f"(0..{len(image):#x})"
                )
            old = bytes(image[address:address + filesz])
            if old != segment["payload"] and any(old) and not args.force:
                raise SystemExit(
                    f"refusing to overwrite non-zero bytes at {address:#x} "
                    "(pass --force to override)"
                )
            image[address:address + filesz] = segment["payload"]
            wrote.append((address, filesz))
        if memsz > filesz:
            zero_tails.append((address + filesz, memsz - filesz))

    for index, (start, end) in enumerate(full_ranges):
        for other_start, other_end in full_ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise SystemExit(
                    f"PT_LOAD ranges overlap: {start:#x}..{end:#x} and "
                    f"{other_start:#x}..{other_end:#x}"
                )

    for start, length in zero_tails:
        end = start + length
        try:
            outside = check_zero_tail(image, start, length)
        except ValueError as exc:
            raise SystemExit(f"refusing: {exc}") from exc
        if outside:
            print(f"warning: BSS/zero tail {start:#x}..{end:#x} ({length:#x} bytes) "
                  "is OUTSIDE ffboot image; the loader does not zero it automatically",
                  file=sys.stderr)
        else:
            print(f"warning: BSS/zero tail {start:#x}..{end:#x} ({length:#x} bytes) "
                  "is inside ffboot image and zero; runtime freedom is still unverified",
                  file=sys.stderr)

    if len(image) != len(base_boot):
        raise SystemExit("internal error: image size changed")

    new_crc = zlib.crc32(image) & 0xFFFFFFFF
    new_init = bytearray(base_init)
    struct.pack_into("<I", new_init, FFINIT_CRC_OFFSET, new_crc)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".ffboot-build-", dir=str(args.output.parent)))
    try:
        (staging / "ffboot.bin").write_bytes(image)
        (staging / "ffinit.bin").write_bytes(new_init)
        os.replace(staging, args.output)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print(f"wrote segments: {', '.join(f'{a:#x}+{n:#x}' for a, n in wrote)}")
    print(f"ffboot.bin: {len(image)} bytes crc32={new_crc:#010x} "
          f"sha256={hashlib.sha256(image).hexdigest()}")
    print(f"ffinit.bin: {len(new_init)} bytes sha256={hashlib.sha256(new_init).hexdigest()}")
    print("EXPERIMENTAL OUTPUT ONLY: hook stubs are not installed and module placement/"
          "BSS are not validated on X-T4. Do not place this card in a camera.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
