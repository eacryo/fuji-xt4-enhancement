#!/usr/bin/env python3
"""Build and verify reference XTS1 sparse / XT4Z LZ4 boot-container payloads.

This is an offline format prototype.  It produces files for loader development
and round-trip tests; the current X-T4 ffinit cannot boot these containers.

The on-card file can optionally be padded to the original ffboot length.  That
keeps the existing page-delta update protocol (which cannot truncate a file)
usable while the new loader reads only the header and recorded payload.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import struct
import zlib
from pathlib import Path

PAGE = 4096
HEADER = 4096
MAGIC_SPARSE = b"XTS1"
MAGIC_LZ4 = b"XT4Z"


def load_lz4():
    names = [
        "/opt/homebrew/lib/liblz4.dylib",
        "liblz4.so.1",
        "liblz4.so",
        ctypes.util.find_library("lz4"),
    ]
    for name in names:
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
            lib.LZ4_compressBound.argtypes = [ctypes.c_int]
            lib.LZ4_compressBound.restype = ctypes.c_int
            lib.LZ4_compress_default.argtypes = [
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ]
            lib.LZ4_compress_default.restype = ctypes.c_int
            lib.LZ4_decompress_safe.argtypes = [
                ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int,
            ]
            lib.LZ4_decompress_safe.restype = ctypes.c_int
            return lib
        except (OSError, AttributeError):
            continue
    raise SystemExit("liblz4 is required for XT4Z")


def nonzero_runs(image: bytes) -> list[tuple[int, int]]:
    runs = []
    start = None
    for index in range(len(image) // PAGE):
        nonzero = any(image[index * PAGE:(index + 1) * PAGE])
        if nonzero and start is None:
            start = index
        elif not nonzero and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(image) // PAGE))
    return runs


def header_crc(header: bytearray) -> int:
    struct.pack_into("<I", header, 40, 0)
    crc = zlib.crc32(header) & 0xFFFFFFFF
    struct.pack_into("<I", header, 40, crc)
    return crc


def build_sparse(image: bytes) -> bytes:
    runs = nonzero_runs(image)
    records = bytearray()
    payload = bytearray()
    for start, end in runs:
        data = image[start * PAGE:end * PAGE]
        records += struct.pack(
            "<IIII", start, HEADER + len(payload), end - start,
            zlib.crc32(data) & 0xFFFFFFFF,
        )
        payload += data
    if 44 + len(records) > HEADER:
        raise ValueError("sparse run table exceeds its 4 KiB header page")
    header = bytearray(HEADER)
    header[0:4] = MAGIC_SPARSE
    struct.pack_into(
        "<IIIIIII", header, 4, 1, HEADER, len(image), PAGE,
        len(image) // PAGE, len(runs), len(payload),
    )
    struct.pack_into("<I", header, 36, zlib.crc32(image) & 0xFFFFFFFF)
    header[44:44 + len(records)] = records
    header_crc(header)
    out = header + payload
    if len(out) != HEADER + len(payload):
        raise AssertionError("sparse payload length mismatch")
    return bytes(out)


def build_lz4(image: bytes, lib) -> bytes:
    runs = nonzero_runs(image)
    records = bytearray()
    payload = bytearray()
    bound = lib.LZ4_compressBound((max(end - start for start, end in runs)) * PAGE)
    scratch = ctypes.create_string_buffer(bound)
    for start, end in runs:
        raw = image[start * PAGE:end * PAGE]
        size = lib.LZ4_compress_default(raw, scratch, len(raw), bound)
        if size <= 0:
            raise ValueError("LZ4 compression failed")
        compressed = scratch.raw[:size]
        records += struct.pack(
            "<IIIII", start, HEADER + len(payload), end - start, size,
            zlib.crc32(raw) & 0xFFFFFFFF,
        )
        payload += compressed
    if 44 + len(records) > HEADER:
        raise ValueError("LZ4 run table exceeds its 4 KiB header page")
    header = bytearray(HEADER)
    header[0:4] = MAGIC_LZ4
    struct.pack_into(
        "<IIIIIII", header, 4, 1, HEADER, len(image), PAGE,
        len(image) // PAGE, len(runs), len(payload),
    )
    struct.pack_into("<I", header, 36, zlib.crc32(image) & 0xFFFFFFFF)
    header[44:44 + len(records)] = records
    header_crc(header)
    return bytes(header + payload)


def verify_container(container: bytes, original: bytes, lib=None) -> None:
    if container[:4] not in (MAGIC_SPARSE, MAGIC_LZ4):
        raise ValueError("bad container magic")
    (version, header_bytes, image_bytes, page_size, page_count,
     run_count, payload_bytes) = struct.unpack_from("<IIIIIII", container, 4)
    if (version, header_bytes, image_bytes, page_size, page_count) != (
            1, HEADER, len(original), PAGE, len(original) // PAGE):
        raise ValueError("container header mismatch")
    expected_image_crc = struct.unpack_from("<I", container, 36)[0]
    stored_header_crc = struct.unpack_from("<I", container, 40)[0]
    check_header = bytearray(container[:HEADER])
    if header_crc(check_header) != stored_header_crc:
        raise ValueError("container header CRC mismatch")
    if len(container) < header_bytes + payload_bytes:
        raise ValueError("container payload is truncated")
    reconstructed = bytearray(image_bytes)
    record_size = 16 if container[:4] == MAGIC_SPARSE else 20
    for index in range(run_count):
        off = 44 + index * record_size
        if container[:4] == MAGIC_SPARSE:
            start, src, pages, crc = struct.unpack_from("<IIII", container, off)
            size = pages * PAGE
            raw = container[src:src + size]
            if (zlib.crc32(raw) & 0xFFFFFFFF) != crc:
                raise ValueError(f"sparse run {index} CRC mismatch")
        else:
            start, src, pages, size, crc = struct.unpack_from(
                "<IIIII", container, off
            )
            if lib is None:
                raise ValueError("liblz4 required to verify XT4Z")
            compressed = container[src:src + size]
            out = ctypes.create_string_buffer(pages * PAGE)
            got = lib.LZ4_decompress_safe(
                compressed, out, len(compressed), len(out)
            )
            if got != pages * PAGE:
                raise ValueError(f"LZ4 run {index} decompressed to {got}")
            raw = out.raw
            if (zlib.crc32(raw) & 0xFFFFFFFF) != crc:
                raise ValueError(f"LZ4 run {index} CRC mismatch")
        reconstructed[start * PAGE:start * PAGE + len(raw)] = raw
    if zlib.crc32(reconstructed) & 0xFFFFFFFF != expected_image_crc:
        raise ValueError("reconstructed image CRC mismatch")
    if bytes(reconstructed) != original:
        raise ValueError("reconstructed image differs from source")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True)
    parser.add_argument("--format", choices=("sparse", "lz4"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--pad-to-image-size", action="store_true",
        help="keep the on-card file at the original 70.5 MB length for page-delta compatibility",
    )
    args = parser.parse_args()
    image = args.ffboot.read_bytes()
    if len(image) % PAGE:
        raise SystemExit("ffboot is not 4 KiB aligned")
    lib = load_lz4() if args.format == "lz4" else None
    container = build_sparse(image) if args.format == "sparse" else build_lz4(image, lib)
    actual_payload = len(container)
    verify_container(container, image, lib)
    if args.pad_to_image_size:
        if actual_payload > len(image):
            raise SystemExit("container is larger than the source image")
        container += b"\0" * (len(image) - len(container))
    args.output.write_bytes(container)
    print(
        f"{args.format}: payload={actual_payload:,} bytes "
        f"file={len(container):,} bytes "
        f"sha256={hashlib.sha256(container).hexdigest()}"
    )
    print("round-trip reconstruction PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
