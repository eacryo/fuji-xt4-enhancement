#!/usr/bin/env python3
"""Build the X-T4 fast-read + XT4Z LZ4 pair (experimental boot format).

Input ffboot is the raw RAM image.  Output ffboot is a compact XT4Z container;
output ffinit keeps the openfugaku XP4 fast-read program, redirects its read
target to 0x05000000, updates length/CRC to the compact file, and calls the
new decompression stage in the free ffinit gap before entering the image.

The on-card ffboot is intentionally compact, so its length differs from the raw
image.  The current XTDL v1 page delta cannot truncate a file; deployment of
this experimental pair needs a full SD_OTA write or an offline card copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_boot_container import build_lz4, load_lz4  # noqa: E402

FFINIT_BASE = 0xFFF10000
FFINIT_SIZE = 0x0000A868
STAGE_OFFSET = 0x3438
STAGE_RUNTIME = FFINIT_BASE + STAGE_OFFSET
DECOMP_RUNTIME = FFINIT_BASE + 0x3500
STAGE_LIMIT = 0x4000 - STAGE_OFFSET
ENTRY_POINTER_OFFSET = 0x337C
BL_SITE_OFFSET = 0x3388
# ffinit_load normally requires the on-card file size to equal the configured
# payload length.  Keep the on-card file at 70.5 MB so XTDL v1 page deltas can
# update it in place; this BEQ (0x0A000001) is replaced by an unconditional B
# (0xEA000001) to the following check, while the SD read still asks only for
# the compact payload length.
SIZE_CHECK_BRANCH_OFFSET = 0x421C
CONFIG_OFFSET = 0x4780
COMPRESSED_BASE = 0x05000000
IMAGE_SIZE = 0x0433D000
# q21 openfugaku XP4 fast-read template with payload address/size/CRC/workspace
# and last CRC word masked out.  This rejects other ffinit layouts.
_TEMPLATE_MASKED_SHA256 = (
    "c6ce4170bac679691b5216ba2ab260792e715a103e81ba374f1c88eb75de6968"
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def masked_template_sha256(ffinit: bytes) -> str:
    data = bytearray(ffinit)
    # Config words at 0x4780..0x478f and the duplicated CRC fields at
    # 0x4788 are the only version-specific bytes in this ffinit template.
    data[0x4780:0x4790] = b"\0" * 16
    return sha256(bytes(data))


def encode_bl(site: int, target: int) -> int:
    delta = target - (site + 8)
    if delta % 4 or not -(1 << 25) <= delta < (1 << 25):
        raise ValueError("branch out of range")
    return 0xEB000000 | ((delta >> 2) & 0xFFFFFF)


def compile_stage(source: Path, obj: Path, binary: Path) -> int:
    llvm = Path("/opt/homebrew/Cellar/llvm/23.1.8/bin")
    clang = llvm / "clang"
    if not clang.exists():
        clang = Path("clang")
    linker = Path("/opt/homebrew/bin/ld.lld")
    if not linker.exists():
        linker = Path("ld.lld")
    with tempfile.NamedTemporaryFile("w", suffix=".ld", delete=False) as script:
        script.write(
            "ENTRY(xt4_boot_timing_entry)\n"
            "SECTIONS {\n"
            f"  . = 0x{STAGE_RUNTIME:08X};\n"
            "  .text.timing : { KEEP(*(.text.timing)) }\n"
            f"  ASSERT(. <= 0x{DECOMP_RUNTIME:08X}, "
            "\"boot timing entry overlaps decompressor\")\n"
            f"  . = 0x{DECOMP_RUNTIME:08X};\n"
            "  .text.decomp : { *(.text.decomp) *(.text*) }\n"
            "  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment*) "
            "*.(note*) *(.eh_frame*) }\n"
            "}\n"
        )
        link_script = Path(script.name)
    try:
        subprocess.run(
            [
                str(clang), "--target=armv7-none-eabi", "-mcpu=cortex-a7",
                "-marm", "-mfloat-abi=soft", "-O2", "-ffreestanding",
                "-fno-builtin", "-fno-stack-protector", "-fno-pic",
                "-fno-pie", "-mno-unaligned-access", "-nostdlib",
                "-c", str(source), "-o", str(obj),
            ],
            check=True,
        )
        subprocess.run(
            [
                str(linker), "-T", str(link_script), "--oformat=binary",
                str(obj), "-o", str(binary),
            ],
            check=True,
        )
    finally:
        link_script.unlink(missing_ok=True)
    return binary.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ffboot", type=Path, required=True, help="raw RAM image")
    ap.add_argument("--ffinit", type=Path, required=True, help="fast-read ffinit")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument(
        "--source", type=Path,
        default=Path(__file__).resolve().parent.parent / "firmware" / "xt4_boot_stage.c",
    )
    args = ap.parse_args()

    if args.output.exists():
        raise SystemExit(f"refusing to reuse existing output directory {args.output}")
    raw = args.ffboot.read_bytes()
    if len(raw) != IMAGE_SIZE:
        raise SystemExit(
            f"raw ffboot is {len(raw):#x} bytes; this stage supports {IMAGE_SIZE:#x}"
        )
    ffinit_original = args.ffinit.read_bytes()
    if len(ffinit_original) != FFINIT_SIZE:
        raise SystemExit("ffinit must be exactly 43,112 bytes")
    if masked_template_sha256(ffinit_original) != _TEMPLATE_MASKED_SHA256:
        raise SystemExit("ffinit is not the expected X-T4 2.12 fast-read template")

    args.output.mkdir(parents=True)
    stage_obj = args.output / "xt4_boot_stage.o"
    stage_bin = args.output / "xt4_boot_stage.bin"
    stage_size = compile_stage(args.source, stage_obj, stage_bin)
    if stage_size == 0 or stage_size > STAGE_LIMIT:
        raise SystemExit(
            f"decompression stage is {stage_size} bytes; limit is {STAGE_LIMIT}"
        )
    stage = stage_bin.read_bytes()
    decomp_offset = DECOMP_RUNTIME - STAGE_RUNTIME
    if decomp_offset + 4 > len(stage) or struct.unpack_from(
            "<I", stage, decomp_offset)[0] != 0xE92D4FF0:
        raise SystemExit("unexpected decompressor entry prologue")

    lib = load_lz4()
    container = build_lz4(raw, lib)
    if len(container) != 0x1000 + struct.unpack_from("<I", container, 28)[0]:
        raise SystemExit("internal XT4Z size mismatch")

    ffinit = bytearray(ffinit_original)
    old_size_branch = struct.unpack_from("<I", ffinit, SIZE_CHECK_BRANCH_OFFSET)[0]
    if old_size_branch != 0x0A000001:
        raise SystemExit(
            f"unexpected ffinit file-size branch {old_size_branch:#010x}"
        )
    struct.pack_into("<I", ffinit, SIZE_CHECK_BRANCH_OFFSET, 0xEA000001)
    if any(ffinit[STAGE_OFFSET:STAGE_OFFSET + stage_size]):
        raise SystemExit("ffinit stage gap is not empty")
    ffinit[STAGE_OFFSET:STAGE_OFFSET + stage_size] = stage
    old_entry_pointer = struct.unpack_from("<I", ffinit, ENTRY_POINTER_OFFSET)[0]
    if old_entry_pointer != 0xFFF14198:
        raise SystemExit(
            f"unexpected ffinit fast-read entry pointer {old_entry_pointer:#010x}"
        )
    struct.pack_into("<I", ffinit, ENTRY_POINTER_OFFSET, STAGE_RUNTIME)
    struct.pack_into(
        "<I", ffinit, BL_SITE_OFFSET,
        encode_bl(FFINIT_BASE + BL_SITE_OFFSET, DECOMP_RUNTIME),
    )
    if any(ffinit[STAGE_OFFSET + stage_size:0x3F00]):
        raise SystemExit("unexpected non-zero bytes remain after stage")
    struct.pack_into(
        "<IIII", ffinit, CONFIG_OFFSET,
        COMPRESSED_BASE, len(container), zlib.crc32(container) & 0xFFFFFFFF,
        0x04340000,
    )
    # Keep the duplicated ffinit length/CRC/span header fields coherent for
    # any tooling that inspects them.  The loader uses the config triple above.
    struct.pack_into(
        "<II", ffinit, 0x4784, len(container),
        zlib.crc32(container) & 0xFFFFFFFF,
    )

    # Keep the on-card length equal to the raw image length.  Only the compact
    # container prefix is read by the new loader; the untouched tail keeps the
    # first experimental page delta under the existing 4096-record limit.
    on_card = container + raw[len(container):]
    if len(on_card) != len(raw):
        raise SystemExit("internal on-card length mismatch")
    ffboot_path = args.output / "ffboot.bin"
    ffinit_path = args.output / "ffinit.bin"
    ffboot_path.write_bytes(on_card)
    ffinit_path.write_bytes(ffinit)
    report = {
        "format": "XT4Z-lz4-stage-v1",
        "raw_ffboot_bytes": len(raw),
        "container_ffboot_bytes": len(container),
        "on_card_ffboot_bytes": len(on_card),
        "ffinit_bytes": len(ffinit),
        "stage_load_address": f"0x{STAGE_RUNTIME:08x}",
        "decompress_load_address": f"0x{DECOMP_RUNTIME:08x}",
        "stage_bytes": stage_size,
        "stage_gap_limit": STAGE_LIMIT,
        "compressed_base": f"0x{COMPRESSED_BASE:08x}",
        "container_crc32": f"0x{zlib.crc32(container) & 0xFFFFFFFF:08x}",
        "ffboot_sha256": sha256(on_card),
        "ffinit_sha256": sha256(ffinit),
        "ffinit_base_sha256": sha256(ffinit_original),
    }
    (args.output / "build-report.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(f"container prefix:  {len(container):,} bytes")
    print(
        f"on-card ffboot:   {len(on_card):,} bytes sha256={sha256(on_card)}"
    )
    print(f"patched ffinit:   {len(ffinit):,} bytes sha256={sha256(ffinit)}")
    print(f"stage:            {stage_size} bytes at 0x{STAGE_RUNTIME:08x} / {STAGE_LIMIT}")
    print(f"output:           {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
