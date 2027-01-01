#!/usr/bin/env python3
"""Shared XTH1 hot-swap container format for the X-T4 hot-swap prototype.

The byte layout must match firmware/native_hotswap.c and
firmware/hotswap_layout.h.  Header block is 4096 bytes (2232-byte structure
plus zero padding), followed by both slots' segment payloads in slot order.
All integers are little-endian.
"""
from __future__ import annotations

import struct
import zlib

MAGIC = 0x31485458          # 'XTH1'
VERSION = 1
HEADER_SIZE = 4096
STRUCT_SIZE = 2232
MAX_SEGMENTS = 4
DISPATCH_WORDS = 256
DISPATCH_USED = 17
SLOT_COUNT = 2
# Bump whenever the fixed trampoline/controller layout or the dispatch ABI
# changes.  ABI 2 moved the trampoline table to 0x0089B000 and the controller
# to 0x0089C008; an ABI 1 camera must reject ABI 2 containers.
ABI_VERSION = 2
# AI builds compile the fixed AI runtime and menu calls by absolute address.
# The menu and no-menu AI layouts also differ from each other, so each uses a
# distinct container ABI that the cold-boot controller and image builder
# require.
AI_BUILD_ABI_VERSION = 3
AI_NO_MENU_ABI_VERSION = 4
MAX_FILE_BYTES = 0x00100000
SLOT_B_BASE = 0x04510000
SLOT_B_CAP = 0x00020000
SLOT_A_RANGES = (
    (0x00890000, 0x00894200),   # AF .text; film_extra begins at 0x894200
    (0x00898000, 0x00898400),   # eye missing-retry helper
    (0x00899000, 0x008995A0),   # eye flow/model .text; task begins at 0x8995a0
    (0x0089A000, 0x0089A8A0),   # 2200-byte eye ranker data
)

_HEADER_FMT = "<IHHIIII"    # magic, version, header_size, total_size, crc, gen, abi
_SLOT_FMT = "<IIII"         # slot_id, segment_count, payload_crc32, reserved
_SEG_FMT = "<IIII"          # address, length, file_offset, crc32


def crc32(data: bytes, value: int = 0) -> int:
    return zlib.crc32(data, value) & 0xFFFFFFFF


def range_ok(slot: int, address: int, length: int) -> bool:
    if length == 0 or address & 3 or address + length < address:
        return False
    end = address + length
    if slot == 1:
        return address >= SLOT_B_BASE and end <= SLOT_B_BASE + SLOT_B_CAP
    if slot != 0:
        return False
    return any(address >= start and end <= stop for start, stop in SLOT_A_RANGES)


def _pack_slot(slot_id: int, segments: list[dict], dispatch: list[int]) -> bytes:
    if len(segments) < 1 or len(segments) > MAX_SEGMENTS:
        raise ValueError(f"slot {slot_id}: segment count {len(segments)} out of range")
    if len(dispatch) != DISPATCH_WORDS:
        raise ValueError(f"slot {slot_id}: dispatch must have {DISPATCH_WORDS} words")
    segs = []
    payload_crc = 0
    for seg in segments:
        segs.append((seg["address"], len(seg["data"]), seg["file_offset"], seg["crc32"]))
        payload_crc = crc32(seg["data"], payload_crc)
    out = bytearray(struct.pack(_SLOT_FMT, slot_id, len(segs), payload_crc, 0))
    out += struct.pack("<256I", *dispatch)
    for seg in segs:
        out += struct.pack(_SEG_FMT, *seg)
    out += b"\x00" * ((MAX_SEGMENTS - len(segs)) * 16)
    if len(out) != 1104:
        raise ValueError(f"internal slot size {len(out)} != 1104")
    return bytes(out)


def build_container(slot_specs: list[dict], generation: int,
                    abi_version: int = ABI_VERSION) -> bytes:
    """slot_specs: [{slot_id, segments:[{address,data}], dispatch:[256 words]}]."""
    if len(slot_specs) != SLOT_COUNT:
        raise ValueError("exactly two slot specs are required")
    payload = bytearray()
    cursor = HEADER_SIZE
    packed_slots = []
    for spec in slot_specs:
        segments = []
        for seg in spec["segments"]:
            data = bytes(seg["data"])
            if not range_ok(spec["slot_id"], seg["address"], len(data)):
                raise ValueError(
                    f"slot {spec['slot_id']} segment {seg['address']:#x}+{len(data):#x} "
                    "is outside its allowed range")
            segments.append({
                "address": seg["address"],
                "data": data,
                "file_offset": cursor,
                "crc32": crc32(data),
            })
            payload += data
            cursor += len(data)
        packed_slots.append(_pack_slot(spec["slot_id"], segments, spec["dispatch"]))
    total_size = cursor
    if total_size > MAX_FILE_BYTES:
        raise ValueError("container exceeds the firmware size limit")
    header = bytearray(struct.pack(_HEADER_FMT, MAGIC, VERSION, HEADER_SIZE,
                                   total_size, 0, generation & 0xFFFFFFFF,
                                   abi_version & 0xFFFFFFFF))
    header += b"".join(packed_slots)
    if len(header) != STRUCT_SIZE:
        raise ValueError(f"internal header size {len(header)} != {STRUCT_SIZE}")
    struct.pack_into("<I", header, 12, crc32(bytes(header)))
    header += b"\x00" * (HEADER_SIZE - STRUCT_SIZE)
    return bytes(header) + bytes(payload)


def parse_container(data: bytes) -> dict:
    if len(data) < HEADER_SIZE:
        raise ValueError("container is smaller than the 4096-byte header block")
    magic, version, header_size, total_size, header_crc, generation, abi = (
        struct.unpack_from(_HEADER_FMT, data, 0))
    if magic != MAGIC:
        raise ValueError(f"bad container magic {magic:#x}")
    if version != VERSION or header_size != HEADER_SIZE:
        raise ValueError(f"unsupported container version/header {version}/{header_size}")
    if total_size != len(data):
        raise ValueError(f"container total_size {total_size} != file size {len(data)}")
    if total_size > MAX_FILE_BYTES:
        raise ValueError("container exceeds the firmware size limit")
    header = bytearray(data[:STRUCT_SIZE])
    struct.pack_into("<I", header, 12, 0)
    if crc32(bytes(header)) != header_crc:
        raise ValueError("container header CRC mismatch")

    slots = []
    offset = 24
    cursor = HEADER_SIZE
    for expected_id in range(SLOT_COUNT):
        slot_id, seg_count, payload_crc, _reserved = struct.unpack_from(
            _SLOT_FMT, data, offset)
        offset += 16
        dispatch = list(struct.unpack_from("<256I", data, offset))
        offset += 1024
        if slot_id != expected_id:
            raise ValueError(f"slot order mismatch: got slot_id {slot_id}, expected {expected_id}")
        if seg_count < 1 or seg_count > MAX_SEGMENTS:
            raise ValueError(f"slot {slot_id}: bad segment count {seg_count}")
        segments = []
        for _ in range(MAX_SEGMENTS):
            address, length, file_offset, seg_crc = struct.unpack_from(
                _SEG_FMT, data, offset)
            offset += 16
            if length == 0:
                continue
            if file_offset != cursor:
                raise ValueError(
                    f"slot {slot_id}: segment file offset {file_offset:#x} "
                    f"does not follow cursor {cursor:#x}")
            if file_offset + length > len(data):
                raise ValueError(f"slot {slot_id}: segment data lies outside the container")
            payload = data[file_offset:file_offset + length]
            if crc32(payload) != seg_crc:
                raise ValueError(f"slot {slot_id}: segment at {address:#x} CRC mismatch")
            segments.append({
                "address": address,
                "length": length,
                "file_offset": file_offset,
                "crc32": seg_crc,
                "data": payload,
            })
            cursor += length
        if len(segments) != seg_count:
            raise ValueError(f"slot {slot_id}: found {len(segments)} segments, expected {seg_count}")
        combined = 0
        for seg in segments:
            combined = crc32(seg["data"], combined)
        if combined != payload_crc:
            raise ValueError(f"slot {slot_id}: payload CRC mismatch")
        slots.append({
            "slot_id": slot_id,
            "segments": segments,
            "dispatch": dispatch,
            "payload_crc32": payload_crc,
        })
    if cursor != len(data):
        raise ValueError(f"trailing container bytes: consumed {cursor:#x}, file {len(data):#x}")
    return {
        "magic": magic,
        "version": version,
        "generation": generation,
        "abi_version": abi,
        "header_crc32": header_crc,
        "total_size": total_size,
        "slots": slots,
    }
