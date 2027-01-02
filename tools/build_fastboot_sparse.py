#!/usr/bin/env python3
"""Build the X-T4 fast-read + XTS1 sparse pair (experimental boot format).

Input ffboot is the raw 70.5 MB RAM image.  Output ffboot.bin is a compact XTS1
container (4 KiB header + concatenated nonzero page runs) whose length is
header_bytes + payload_bytes.  Output ffinit.bin keeps the openfugaku XP4
fast-read program at file offset 0x2000..0x3438, redirects its read target to
0x05000000, updates the configured length/CRC to the compact file, and calls
the new sparse stage from the original RAM-entry hook BL at 0x3388.

Unlike the XT4Z build, the on-card file is compact.  The existing ffinit_load
length equality check at 0x421c is therefore left untouched: the configured
length equals the on-card file length, so the read and length check both use
the compact size and no size-branch bypass is needed.  The fast-read program
itself CRC32-verifies the complete compact XTS1 file before the stage runs.

The stage is self-contained in the ffinit gap 0x3438..0x4000 (3016 bytes) and
is linked at 0xFFF13438.  The fast-read boot entry pointer at 0x337c is left
at its original 0xFFF14198 value.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_boot_container import build_sparse, verify_container  # noqa: E402

FFINIT_BASE = 0xFFF10000
FFINIT_SIZE = 0x0000A868
STAGE_OFFSET = 0x3438
STAGE_RUNTIME = FFINIT_BASE + STAGE_OFFSET
STAGE_LIMIT = 0x4000 - STAGE_OFFSET
ENTRY_POINTER_OFFSET = 0x337C
ENTRY_POINTER_ORIGINAL = 0xFFF14198
BL_SITE_OFFSET = 0x3388
BL_ORIGINAL = 0xEBFFFFAE  # BL to 0xFFF13248 (original packed-stage hook)
SIZE_CHECK_BRANCH_OFFSET = 0x421C
SIZE_CHECK_BRANCH_ORIGINAL = 0x0A000001  # BEQ 0xfff14228 (must stay)
CONFIG_OFFSET = 0x4780
CONFIG_WORDS = 4
COMPRESSED_BASE = 0x05000000
WORKSPACE = 0x04340000
IMAGE_SIZE = 0x0433D000
EXPECTED_HEADER_BYTES = 0x1000

# X-T4 2.12 fast-read template.  The four config words at 0x4780..0x478f are
# the only layout-specific bytes outside the untouched fast-read program.
_TEMPLATE_MASKED_SHA256 = (
    "c6ce4170bac679691b5216ba2ab260792e715a103e81ba374f1c88eb75de6968"
)
_CONFIG_FUNCTIONS = (
    0xFFF023D0,  # mount
    0xFFF02480,  # open
    0xFFF12BD8,  # read (fast-read entry)
    0xFFF027D8,  # close
    0xFFF14FA4,  # trailing template word kept verbatim
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def masked_template_sha256(ffinit: bytes) -> str:
    data = bytearray(ffinit)
    data[CONFIG_OFFSET:CONFIG_OFFSET + 16] = b"\0" * 16
    return sha256(bytes(data))


def encode_bl(site: int, target: int) -> int:
    delta = target - (site + 8)
    if delta % 4 or not -(1 << 25) <= delta < (1 << 25):
        raise ValueError("branch out of range")
    return 0xEB000000 | ((delta >> 2) & 0xFFFFFF)


def decode_bl(site: int, word: int) -> int:
    if (word & 0xFF000000) != 0xEB000000:
        raise ValueError("not a BL instruction")
    delta = word & 0xFFFFFF
    if delta & 0x800000:
        delta -= 0x1000000
    return site + 8 + (delta << 2)


def find_llvm_tool(name: str) -> str:
    llvm = Path("/opt/homebrew/Cellar/llvm/23.1.8/bin") / name
    if llvm.exists():
        return str(llvm)
    found = shutil.which(name)
    if found:
        return found
    raise SystemExit(f"required LLVM tool not found: {name}")


def compile_stage(
    source: Path,
    obj: Path,
    elf: Path,
    binary: Path,
    disassembly: Path,
    map_file: Path,
    opt: str,
    extra_flags: list[str] | None = None,
) -> int:
    clang = find_llvm_tool("clang")
    linker = Path("/opt/homebrew/bin/ld.lld")
    if not linker.exists():
        linker = Path("ld.lld")
    objcopy = find_llvm_tool("llvm-objcopy")
    objdump = find_llvm_tool("llvm-objdump")
    nm = find_llvm_tool("llvm-nm")

    link_script_text = (
        "ENTRY(xt4_sparse_entry)\n"
        "SECTIONS {\n"
        f"  . = 0x{STAGE_RUNTIME:08X};\n"
        "  .text : { KEEP(*(.text.entry)) *(.text*) }\n"
        f"  ASSERT(. <= 0x{FFINIT_BASE + 0x4000:08X}, "
        "\"sparse stage exceeds ffinit gap\")\n"
        "  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment*) "
        "*.(note*) *(.eh_frame*) }\n"
        "}\n"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".ld", delete=False) as script:
        script.write(link_script_text)
        link_script = Path(script.name)
    try:
        subprocess.run(
            [
                clang, "--target=armv7-none-eabi", "-mcpu=cortex-a7",
                "-marm", "-mfloat-abi=soft", f"-{opt}", "-ffreestanding",
                "-fno-builtin", "-fno-stack-protector", "-fno-pic",
                "-fno-pie", "-mno-unaligned-access", "-nostdlib",
                "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
                "-Wall", "-Wextra", "-Werror", "-Werror=unaligned-access",
                *(extra_flags or []),
                "-c", str(source), "-o", str(obj),
            ],
            check=True,
        )
        undefined = subprocess.run(
            [nm, "-u", str(obj)], check=True, capture_output=True, text=True
        ).stdout.strip()
        if undefined:
            raise SystemExit(f"stage has undefined symbols:\n{undefined}")
        subprocess.run(
            [
                str(linker), "-T", str(link_script), f"--Map={map_file}",
                str(obj), "-o", str(elf),
            ],
            check=True,
        )
        subprocess.run(
            [objcopy, "-O", "binary", str(elf), str(binary)], check=True
        )
        symbols = subprocess.run(
            [nm, "--defined-only", str(elf)], check=True,
            capture_output=True, text=True,
        ).stdout
        entry = None
        for line in symbols.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[2] == "xt4_sparse_entry":
                entry = int(parts[0], 16)
        if entry != STAGE_RUNTIME:
            raise SystemExit(
                f"stage entry symbol is {entry if entry is None else hex(entry)}, "
                f"expected {STAGE_RUNTIME:#x}"
            )
        dis = subprocess.run(
            [objdump, "-d", "--triple=armv7-none-eabi", str(elf)],
            check=True, capture_output=True, text=True,
        ).stdout
        disassembly.write_text(dis)
        if "wfi" not in dis:
            raise SystemExit("stage disassembly has no WFI fail-closed loop")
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
        default=Path(__file__).resolve().parent.parent / "firmware" /
        "xt4_sparse_stage.c",
        help="sparse stage C source",
    )
    ap.add_argument(
        "--opt", choices=("O2", "Os"), default="O2",
        help="clang optimization level for the stage (default: O2)",
    )
    ap.add_argument(
        "--no-clear-scratch", action="store_true",
        help="build a measurement variant that leaves the compact file in scratch",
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

    old_config = struct.unpack_from("<9I", ffinit_original, CONFIG_OFFSET)
    if old_config[3] != WORKSPACE or tuple(old_config[4:9]) != _CONFIG_FUNCTIONS:
        raise SystemExit("unexpected ffinit config function pointers/workspace")

    args.output.mkdir(parents=True)
    build_dir = args.output / "stage"
    build_dir.mkdir()
    stage_obj = build_dir / "xt4_sparse_stage.o"
    stage_elf = build_dir / "xt4_sparse_stage.elf"
    stage_bin = build_dir / "xt4_sparse_stage.bin"
    stage_dis = build_dir / "xt4_sparse_stage.dis"
    stage_map = build_dir / "xt4_sparse_stage.map"

    cppflags: list[str] = []
    if args.no_clear_scratch:
        cppflags.append("-DXTS1_CLEAR_SCRATCH=0")

    stage_size = compile_stage(
        args.source, stage_obj, stage_elf, stage_bin, stage_dis, stage_map,
        args.opt, extra_flags=cppflags,
    )
    if stage_size == 0 or stage_size > STAGE_LIMIT:
        raise SystemExit(
            f"sparse stage is {stage_size} bytes; limit is {STAGE_LIMIT}"
        )
    stage = stage_bin.read_bytes()

    container = build_sparse(raw)
    verify_container(container, raw)
    payload_bytes = struct.unpack_from("<I", container, 28)[0]
    if len(container) != EXPECTED_HEADER_BYTES + payload_bytes:
        raise SystemExit("internal XTS1 size mismatch")
    container_crc = zlib.crc32(container) & 0xFFFFFFFF
    header = struct.unpack_from("<IIIIIII", container, 4)
    _, _, _, _, _, run_count, _ = header

    ffinit = bytearray(ffinit_original)
    if any(ffinit[STAGE_OFFSET:0x4000]):
        raise SystemExit("ffinit stage gap is not empty")
    ffinit[STAGE_OFFSET:STAGE_OFFSET + stage_size] = stage
    if any(ffinit[STAGE_OFFSET + stage_size:0x4000]):
        raise SystemExit("unexpected non-zero bytes remain after stage")

    # Sanity-check the untouched template constants before patching.
    if struct.unpack_from("<I", ffinit, SIZE_CHECK_BRANCH_OFFSET)[0] != (
            SIZE_CHECK_BRANCH_ORIGINAL):
        raise SystemExit("unexpected ffinit file-size branch")
    if struct.unpack_from("<I", ffinit, ENTRY_POINTER_OFFSET)[0] != (
            ENTRY_POINTER_ORIGINAL):
        raise SystemExit("unexpected ffinit fast-read entry pointer")
    if struct.unpack_from("<I", ffinit, BL_SITE_OFFSET)[0] != BL_ORIGINAL:
        raise SystemExit("unexpected ffinit RAM-entry BL instruction")

    # Patch only the RAM-entry hook BL to the sparse stage; keep the boot entry
    # pointer (0x337c) and the file-size equality branch (0x421c) untouched.
    bl_word = encode_bl(FFINIT_BASE + BL_SITE_OFFSET, STAGE_RUNTIME)
    struct.pack_into("<I", ffinit, BL_SITE_OFFSET, bl_word)
    struct.pack_into(
        "<IIII", ffinit, CONFIG_OFFSET,
        COMPRESSED_BASE, len(container), container_crc, WORKSPACE,
    )

    # Post-patch verification.
    if decode_bl(FFINIT_BASE + BL_SITE_OFFSET,
                 struct.unpack_from("<I", ffinit, BL_SITE_OFFSET)[0]) != (
            STAGE_RUNTIME):
        raise SystemExit("BL patch verification failed")
    if struct.unpack_from("<I", ffinit, ENTRY_POINTER_OFFSET)[0] != (
            ENTRY_POINTER_ORIGINAL):
        raise SystemExit("boot entry pointer changed")
    if struct.unpack_from("<I", ffinit, SIZE_CHECK_BRANCH_OFFSET)[0] != (
            SIZE_CHECK_BRANCH_ORIGINAL):
        raise SystemExit("file-size equality branch changed")
    if bytes(ffinit[STAGE_OFFSET:STAGE_OFFSET + stage_size]) != stage:
        raise SystemExit("embedded stage mismatch")
    if struct.unpack_from("<4I", ffinit, CONFIG_OFFSET) != (
            COMPRESSED_BASE, len(container), container_crc, WORKSPACE):
        raise SystemExit("config patch verification failed")

    ffboot_path = args.output / "ffboot.bin"
    ffinit_path = args.output / "ffinit.bin"
    ffboot_path.write_bytes(container)
    ffinit_path.write_bytes(ffinit)

    pages = len(raw) // 4096
    zero_pages = pages - sum(
        struct.unpack_from("<I", container, 44 + i * 16 + 8)[0]
        for i in range(run_count)
    )
    report = {
        "format": "XTS1-sparse-stage-v1",
        "stage_source": str(args.source),
        "stage_opt": args.opt,
        "clear_scratch": not args.no_clear_scratch,
        "raw_ffboot_bytes": len(raw),
        "raw_ffboot_sha256": sha256(raw),
        "container_ffboot_bytes": len(container),
        "container_payload_bytes": payload_bytes,
        "container_header_bytes": EXPECTED_HEADER_BYTES,
        "container_run_count": run_count,
        "container_image_crc32": f"0x{struct.unpack_from('<I', container, 36)[0]:08x}",
        "container_crc32": f"0x{container_crc:08x}",
        "container_sha256": sha256(container),
        "expected_read_bytes": len(container),
        "read_reduction_bytes": len(raw) - len(container),
        "read_reduction_percent": round(
            100.0 * (len(raw) - len(container)) / len(raw), 3
        ),
        "zero_page_count": zero_pages,
        "zero_pages_percent": round(100.0 * zero_pages / pages, 3),
        "ffinit_bytes": len(ffinit),
        "ffinit_sha256": sha256(ffinit),
        "ffinit_template_masked_sha256": _TEMPLATE_MASKED_SHA256,
        "ffinit_base_sha256": sha256(ffinit_original),
        "stage_bytes": stage_size,
        "stage_gap_limit": STAGE_LIMIT,
        "stage_load_address": f"0x{STAGE_RUNTIME:08x}",
        "stage_sha256": sha256(stage),
        "stage_entry_symbol": "xt4_sparse_entry",
        "entry_pointer_0x337c": f"0x{ENTRY_POINTER_ORIGINAL:08x} (untouched)",
        "bl_site_0x3388": f"0x{bl_word:08x}",
        "bl_target": f"0x{STAGE_RUNTIME:08x}",
        "size_check_branch_0x421c": (
            f"0x{SIZE_CHECK_BRANCH_ORIGINAL:08x} (untouched, compact file)"
        ),
        "size_bypass": False,
        "config_payload_addr": f"0x{COMPRESSED_BASE:08x}",
        "config_payload_len": len(container),
        "config_payload_crc32": f"0x{container_crc:08x}",
        "config_workspace": f"0x{WORKSPACE:08x}",
        "expected_full_image_sha256": sha256(raw),
    }
    report_path = args.output / "build-report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")

    print(f"container:        {len(container):,} bytes "
          f"({run_count} runs, {payload_bytes:,} payload)")
    print(f"raw image:        {len(raw):,} bytes; read reduction "
          f"{100.0 * (len(raw) - len(container)) / len(raw):.2f}%")
    print(f"ffboot.bin sha256:{sha256(container)}")
    print(f"ffinit.bin sha256:{sha256(ffinit)}")
    print(f"stage:            {stage_size} bytes at 0x{STAGE_RUNTIME:08x} "
          f"(limit {STAGE_LIMIT})")
    print(f"BL 0x3388:        0x{bl_word:08x} -> 0x{STAGE_RUNTIME:08x}; "
          "entry 0x337c and size branch 0x421c untouched")
    print(f"output:           {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

