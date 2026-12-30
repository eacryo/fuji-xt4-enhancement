#!/usr/bin/env python3
"""Build a one-shot Slot B probe/diagnostic XTH1 container.

The normal XTH1 package has three Slot B segments (AF/eye code, eye model,
and the 8-byte probe at 0x0452FF00).  This tool installs a trampoline at the
probe address and appends a fourth Slot B segment carrying an experiment
payload.  A payload must return through the probe's caller; returning a value
other than 0x5A deliberately rejects the commit so the active slot stays
unchanged.  This is an offline tool only: it never writes a camera or SD card.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hotswap_format as hf  # noqa: E402

PROBE_ADDR = 0x0452FF00
DEFAULT_PAYLOAD_ADDR = 0x0452F000
TRAMPOLINE_INSN = 0xE51FF004  # ldr pc, [pc, #-4]; literal follows


def build(base: bytes, payload: bytes, payload_addr: int, generation: int) -> bytes:
    parsed = hf.parse_container(base)
    if parsed["abi_version"] != hf.ABI_VERSION:
        raise ValueError(
            f"base container ABI {parsed['abi_version']} != {hf.ABI_VERSION}")
    slots = parsed["slots"]
    slot_b = slots[1]
    segments = slot_b["segments"]
    if len(segments) >= hf.MAX_SEGMENTS:
        raise ValueError("Slot B already has the maximum number of segments")
    probe = next((s for s in segments if s["address"] == PROBE_ADDR), None)
    if probe is None or len(probe["data"]) != 8:
        raise ValueError("base Slot B has no 8-byte probe segment")
    if payload_addr % 4 or payload_addr == PROBE_ADDR:
        raise ValueError("payload address must be word-aligned and not the probe")
    if not hf.range_ok(1, payload_addr, len(payload)):
        raise ValueError("payload is outside Slot B")
    if any(not (payload_addr + len(payload) <= s["address"] or
                s["address"] + len(s["data"]) <= payload_addr)
           for s in segments):
        raise ValueError("payload overlaps an existing Slot B segment")
    probe["data"] = struct.pack("<II", TRAMPOLINE_INSN, payload_addr)
    segments.append({"address": payload_addr, "data": payload})
    return hf.build_container(slots, generation=generation,
                              abi_version=hf.ABI_VERSION)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-container", type=Path,
                        default=Path("artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN"))
    parser.add_argument("--payload-bin", type=Path, required=True,
                        help="raw ARM code linked at --payload-address")
    parser.add_argument("--payload-address", type=lambda v: int(v, 0),
                        default=DEFAULT_PAYLOAD_ADDR)
    parser.add_argument("--generation", type=lambda v: int(v, 0), default=0x42500010)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = build(args.base_container.read_bytes(), args.payload_bin.read_bytes(),
                 args.payload_address, args.generation)
    verified = hf.parse_container(data)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(f"wrote {args.output} ({len(data)} bytes)")
    print(f"header CRC32 {verified['header_crc32']:#010x} "
          f"generation {verified['generation']:#010x} "
          f"abi {verified['abi_version']}")
    print(f"SHA-256 {hashlib.sha256(data).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
