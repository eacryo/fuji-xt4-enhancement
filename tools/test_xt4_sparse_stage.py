#!/usr/bin/env python3
"""Unicorn test for the X-T4 ffinit XTS1 sparse boot stage and container.

Covers:
  * XTS1 header/record layout, CRCs, sizes and byte-identical output to
    tools/build_boot_container.py --format sparse, plus full reconstruction of
    the 70.5 MB raw q28 image;
  * sparse stage execution (Unicorn) rebuilding the raw image byte-for-byte,
    zero-filling skipped pages, clearing the compact buffer and leaving
    unrelated RAM untouched;
  * fail-closed WFI behaviour for bad magic/header CRC/fields/records,
    payload/config mismatches and an oversized run;
  * full ffinit_load -> fast-read read stub -> real ffinit CRC32 -> RAM-entry
    hook -> sparse stage -> enter-RAM handoff, including acceptance of the
    compact on-card file length (no size-branch bypass) and rejection of a
    raw-length card file, a short read and a corrupt container CRC.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
import time
import zlib
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_SP,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_boot_container import build_sparse, verify_container  # noqa: E402

FFINIT_BASE = 0xFFF10000
FFINIT_SIZE = 0xA868
STAGE_OFFSET = 0x3438
STAGE_RUNTIME = FFINIT_BASE + STAGE_OFFSET
STAGE_LIMIT = 0x4000 - STAGE_OFFSET
ENTRY_POINTER_OFFSET = 0x337C
ENTRY_POINTER_ORIGINAL = 0xFFF14198
BL_OFFSET = 0x3388
SIZE_BRANCH_OFFSET = 0x421C
SIZE_BRANCH_ORIGINAL = 0x0A000001
CONFIG_OFFSET = 0x4780
SCRATCH = 0x05000000
STACK = 0x7001E000
SENTINEL = 0x7001F000
WORKSPACE = 0x04340000
IMAGE_BYTES = 0x0433D000
HEADER_BYTES = 4096
PAGE_SIZE = 4096
FFINIT_LOAD = 0xFFF14198
FFINIT_ENTER_RAM = 0xFFF14340
FFINIT_ERROR_WFI = 0xFFF14348
STUBS = (0x70010000, 0x70010004, 0x70010008, 0x7001000C)
SCRATCH_END = SCRATCH + 0x02400000  # 36 MiB staging hole 0x05000000..0x07400000
WFI_OPCODE = 0xE320F003
TEMPLATE_MASKED_SHA256 = (
    "c6ce4170bac679691b5216ba2ab260792e715a103e81ba374f1c88eb75de6968"
)
CONFIG_FUNCTIONS = (
    0xFFF023D0, 0xFFF02480, 0xFFF12BD8, 0xFFF027D8, 0xFFF14FA4,
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def put_u32(data: bytearray, offset: int, value: int) -> None:
    struct.pack_into("<I", data, offset, value)


def fix_header_crc(header: bytearray) -> None:
    put_u32(header, 40, 0)
    put_u32(header, 40, zlib.crc32(header) & 0xFFFFFFFF)


def decode_bl(site: int, word: int) -> int | None:
    if (word & 0xFF000000) != 0xEB000000:
        return None
    delta = word & 0xFFFFFF
    if delta & 0x800000:
        delta -= 0x1000000
    return site + 8 + (delta << 2)


def check_container(raw: bytes, container: bytes) -> dict:
    if container[:4] != b"XTS1":
        raise SystemExit("container magic mismatch")
    (version, header_bytes, image_bytes, page_size, page_count, run_count,
     payload_bytes) = struct.unpack_from("<7I", container, 4)
    if (version, header_bytes, image_bytes, page_size, page_count) != (
            1, HEADER_BYTES, len(raw), PAGE_SIZE, len(raw) // PAGE_SIZE):
        raise SystemExit("container header fields mismatch")
    if u32(container, 32) != 0:
        raise SystemExit("reserved header word at offset 32 is not zero")
    if image_bytes != page_count * PAGE_SIZE:
        raise SystemExit("image_bytes != page_count * page_size")
    if run_count == 0 or 44 + run_count * 16 > HEADER_BYTES:
        raise SystemExit("run table does not fit the 4 KiB header")
    if len(container) != HEADER_BYTES + payload_bytes:
        raise SystemExit("container length != header_bytes + payload_bytes")
    if u32(container, 36) != (zlib.crc32(raw) & 0xFFFFFFFF):
        raise SystemExit("image_crc32 mismatch")
    stored_header_crc = u32(container, 40)
    header = bytearray(container[:HEADER_BYTES])
    put_u32(header, 40, 0)
    if (zlib.crc32(header) & 0xFFFFFFFF) != stored_header_crc:
        raise SystemExit("header_crc32 mismatch")
    if any(container[44 + run_count * 16:HEADER_BYTES]):
        raise SystemExit("nonzero bytes after the run table in header")

    reconstructed = bytearray(len(raw))
    cursor_page = 0
    cursor_src = HEADER_BYTES
    nonzero_bytes = 0
    for index in range(run_count):
        off = 44 + index * 16
        dst_page, src_offset, pages, crc = struct.unpack_from("<4I", container, off)
        if pages == 0:
            raise SystemExit(f"run {index} has zero pages")
        if dst_page < cursor_page or dst_page >= page_count:
            raise SystemExit(f"run {index} dst page out of order/range")
        if pages > page_count - dst_page:
            raise SystemExit(f"run {index} exceeds image pages")
        if src_offset != cursor_src or src_offset % 4:
            raise SystemExit(f"run {index} src offset is not sequential/4-aligned")
        size = pages * PAGE_SIZE
        if src_offset + size > len(container):
            raise SystemExit(f"run {index} exceeds payload")
        run_data = container[src_offset:src_offset + size]
        if (zlib.crc32(run_data) & 0xFFFFFFFF) != crc:
            raise SystemExit(f"run {index} CRC mismatch")
        reconstructed[dst_page * PAGE_SIZE:dst_page * PAGE_SIZE + size] = run_data
        cursor_page = dst_page + pages
        cursor_src = src_offset + size
        nonzero_bytes += size
    if cursor_src != len(container):
        raise SystemExit("runs do not cover the whole payload")
    if bytes(reconstructed) != raw:
        raise SystemExit("Python reconstruction differs from raw ffboot")
    if container != build_sparse(raw):
        raise SystemExit("container differs from build_boot_container --format sparse")
    verify_container(container, raw)

    # The stage relies on the on-card file being exactly header+payload bytes.
    if payload_bytes > IMAGE_BYTES:
        raise SystemExit("payload_bytes exceeds image")
    print(
        f"XTS1 container OK: {len(container):,} B read = 4 KiB header + "
        f"{payload_bytes:,} B payload, {run_count} runs, "
        f"{page_count - nonzero_bytes // PAGE_SIZE} zero pages "
        f"({len(raw) - len(container):,} B / "
        f"{100.0 * (len(raw) - len(container)) / len(raw):.2f}% saved vs raw), "
        "byte-identical to build_boot_container --format sparse"
    )
    return {
        "run_count": run_count,
        "payload_bytes": payload_bytes,
        "nonzero_bytes": nonzero_bytes,
        "zero_pages": page_count - nonzero_bytes // PAGE_SIZE,
    }


def check_stage_disassembly(stage: bytes, dis_path: Path | None) -> None:
    wfi_offsets = [
        off for off in range(0, len(stage) - 3, 4)
        if u32(stage, off) == WFI_OPCODE
    ]
    if not wfi_offsets:
        raise SystemExit("stage binary has no WFI instruction")
    if dis_path is not None and dis_path.exists():
        text = dis_path.read_text()
        if "wfi" not in text:
            raise SystemExit("stage disassembly has no wfi")
        if re.search(r"^\s*[0-9a-f]+:\s+[0-9a-f]+\s+bl\b", text, re.M):
            raise SystemExit("stage calls an external function (bl)")
        bad_width = re.search(r"\b(ldrh|strh|ldrsb|ldrsh|ldrd|strd)\b", text)
        if bad_width:
            raise SystemExit(f"stage uses half/64-bit load/store: {bad_width.group(0)}")
        for line in text.splitlines():
            m = re.match(
                r"^\s*[0-9a-f]+:\s+[0-9a-f]+\s+(\S+)\s*(.*)$", line
            )
            if not m:
                continue
            mnemonic, operands = m.group(1), m.group(2)
            base = re.match(r"^(ldr|str)(b|h|sb|sh|d)?", mnemonic)
            if not base or base.group(2) is not None:
                continue  # only word ldr/str need alignment analysis
            bracket = re.search(r"\[([^\]]*)\]", operands)
            if not bracket:
                raise SystemExit(f"unparsed word load/store: {line.strip()}")
            inner = bracket.group(1)
            if "," in inner:
                reg, offset = [p.strip() for p in inner.split(",", 1)]
                if not offset.startswith("#"):
                    raise SystemExit(
                        f"word load/store with register offset: {line.strip()}"
                    )
            for imm in re.findall(r"#(-?(?:0x[0-9a-fA-F]+|\d+))", operands):
                value = int(imm, 0)
                if value % 4:
                    raise SystemExit(
                        f"word load/store with unaligned immediate: {line.strip()}"
                    )
        print(
            "stage disassembly OK: no external bl, no unaligned word/halfword "
            f"loads/stores, {len(wfi_offsets)} WFI fail-closed sites"
        )
    return wfi_offsets


def check_ffinit(
    ffinit: bytes, template: bytes | None, stage: bytes, container: bytes
) -> None:
    if len(ffinit) != FFINIT_SIZE:
        raise SystemExit("unexpected ffinit length")
    config = struct.unpack_from("<4I", ffinit, CONFIG_OFFSET)
    expected_config = (
        SCRATCH, len(container), zlib.crc32(container) & 0xFFFFFFFF, WORKSPACE,
    )
    if config != expected_config:
        raise SystemExit(
            f"ffinit config mismatch: {[hex(x) for x in config]} != "
            f"{[hex(x) for x in expected_config]}"
        )
    funcs = struct.unpack_from("<5I", ffinit, CONFIG_OFFSET + 16)
    if funcs != CONFIG_FUNCTIONS:
        raise SystemExit("ffinit config function pointers changed")
    if u32(ffinit, ENTRY_POINTER_OFFSET) != ENTRY_POINTER_ORIGINAL:
        raise SystemExit("fast-read boot entry pointer 0x337c was changed")
    if u32(ffinit, SIZE_BRANCH_OFFSET) != SIZE_BRANCH_ORIGINAL:
        raise SystemExit("file-size equality branch 0x421c was changed/bypassed")
    bl = u32(ffinit, BL_OFFSET)
    target = decode_bl(FFINIT_BASE + BL_OFFSET, bl)
    if target != STAGE_RUNTIME:
        raise SystemExit(f"RAM-entry BL 0x3388 points at {target}, not stage")
    if not 0 < len(stage) <= STAGE_LIMIT:
        raise SystemExit("unexpected compiled stage size")
    if ffinit[STAGE_OFFSET:STAGE_OFFSET + len(stage)] != stage:
        raise SystemExit("ffinit does not contain the compiled stage")
    if any(ffinit[STAGE_OFFSET + len(stage):0x4000]):
        raise SystemExit("unexpected nonzero bytes after stage")
    if template is not None:
        if len(template) != FFINIT_SIZE:
            raise SystemExit("unexpected ffinit template length")
        masked = bytearray(template)
        masked[CONFIG_OFFSET:CONFIG_OFFSET + 16] = b"\0" * 16
        if sha256(bytes(masked)) != TEMPLATE_MASKED_SHA256:
            raise SystemExit("ffinit template is not the expected fast-read base")
        allowed = [(CONFIG_OFFSET, CONFIG_OFFSET + 16),
                   (BL_OFFSET, BL_OFFSET + 4),
                   (STAGE_OFFSET, STAGE_OFFSET + len(stage))]
        for off in range(FFINIT_SIZE):
            if any(lo <= off < hi for lo, hi in allowed):
                continue
            if ffinit[off] != template[off]:
                raise SystemExit(f"unexpected ffinit change at file offset {off:#x}")
        print(
            "ffinit patch OK: only config, BL 0x3388 and stage gap changed; "
            "entry 0x337c and size branch 0x421c untouched"
        )
    else:
        print(
            "ffinit config/BL/stage OK (no --ffinit-template supplied for "
            "byte-diff check)"
        )
    print(
        f"stage OK: {len(stage)} B at 0x{STAGE_RUNTIME:08x} "
        f"(gap limit {STAGE_LIMIT} B, headroom {STAGE_LIMIT - len(stage)} B)"
    )


def stage_wfi_addresses(stage: bytes) -> list[int]:
    return [
        STAGE_RUNTIME + off for off in range(0, len(stage) - 3, 4)
        if u32(stage, off) == WFI_OPCODE
    ]


def map_machine(fill: bool, ffinit: bytes, container: bytes) -> Uc:
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0x00000000, 0x07400000, UC_PROT_ALL)
    uc.mem_map(FFINIT_BASE, 0x10000, UC_PROT_ALL)
    uc.mem_map(0x70000000, 0x20000, UC_PROT_ALL)
    uc.mem_write(FFINIT_BASE, ffinit)
    if fill:
        uc.mem_write(0x00000000, b"\xA5" * IMAGE_BYTES)
        uc.mem_write(0x04400000, b"\x5A" * 0x1000)  # gap canary
        uc.mem_write(SCRATCH, b"\xCC" * (SCRATCH_END - SCRATCH))
    uc.mem_write(SCRATCH, container)
    return uc


def add_wfi_hooks(uc: Uc, addresses: list[int], state: dict) -> None:
    def stop(uc_: Uc, address: int, size: int, user_data) -> None:
        state["hit_wfi"] = address
        uc_.emu_stop()

    for address in addresses:
        uc.hook_add(UC_HOOK_CODE, stop, begin=address, end=address)


def run_stage_once(
    uc: Uc, state: dict, expected_clear: bool, container: bytes, raw: bytes
) -> tuple[int, float]:
    state["hit_wfi"] = None
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    start = time.perf_counter()
    uc.emu_start(STAGE_RUNTIME, SENTINEL, count=2_000_000_000)
    elapsed = time.perf_counter() - start
    pc = uc.reg_read(UC_ARM_REG_PC)
    if pc != SENTINEL:
        raise SystemExit(
            f"success case halted at {pc:#x} (WFI {state['hit_wfi']})"
        )
    image = bytes(uc.mem_read(0, IMAGE_BYTES))
    if image != raw:
        raise SystemExit("stage reconstructed image differs from raw ffboot")
    file_bytes = len(container)
    scratch = bytes(uc.mem_read(SCRATCH, SCRATCH_END - SCRATCH))
    if expected_clear:
        if any(scratch[:file_bytes]):
            raise SystemExit("compact payload buffer was not cleared")
    elif scratch[:file_bytes] != container:
        raise SystemExit("no-clear variant unexpectedly modified the payload buffer")
    if scratch[file_bytes:file_bytes + 0x2000] != b"\xCC" * 0x2000:
        raise SystemExit("stage wrote beyond the compact file in scratch")
    if bytes(uc.mem_read(0x04400000, 0x1000)) != b"\x5A" * 0x1000:
        raise SystemExit("stage wrote outside image/scratch (gap canary changed)")
    return pc, elapsed


def run_stage_success(
    ffinit: bytes, container: bytes, raw: bytes, stage: bytes,
    expected_clear: bool,
) -> float:
    uc = map_machine(True, ffinit, container)
    state: dict = {"hit_wfi": None}
    add_wfi_hooks(uc, stage_wfi_addresses(stage), state)
    _, elapsed = run_stage_once(uc, state, expected_clear, container, raw)
    print(
        f"sparse stage rebuild OK: {len(container):,} B compact -> "
        f"{len(raw):,} B raw, byte-identical; zero gaps and "
        + ("cleared scratch verified" if expected_clear else
           "no-clear variant left payload intact")
        + f" (Unicorn wall {elapsed:.2f}s)"
    )
    return elapsed


def run_stage_failures(
    ffinit: bytes, container: bytes, stage: bytes, container_info: dict
) -> None:
    """Bad header/record/config cases must stop in one of the WFI halt loops."""
    uc = map_machine(False, ffinit, container)
    state: dict = {"hit_wfi": None}
    wfi_addrs = stage_wfi_addresses(stage)
    add_wfi_hooks(uc, wfi_addrs, state)
    original_header = bytes(container[:HEADER_BYTES])
    base_config = bytes(ffinit[CONFIG_OFFSET:CONFIG_OFFSET + 16])
    file_bytes = len(container)
    payload_bytes = container_info["payload_bytes"]
    page_count = IMAGE_BYTES // PAGE_SIZE

    def run_case(
        name: str, header: bytearray, config: bytes | None = None
    ) -> None:
        uc.mem_write(SCRATCH, bytes(header))
        uc.mem_write(FFINIT_BASE + CONFIG_OFFSET,
                     config if config is not None else base_config)
        state["hit_wfi"] = None
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, SENTINEL)
        uc.emu_start(STAGE_RUNTIME, SENTINEL, count=1_000_000_000)
        pc = uc.reg_read(UC_ARM_REG_PC)
        if pc == SENTINEL:
            raise SystemExit(f"{name}: stage returned success instead of WFI")
        if pc not in wfi_addrs:
            raise SystemExit(f"{name}: stopped at {pc:#x}, not a WFI halt site")
        print(f"  fail-closed OK: {name} (PC {pc:#x})")

    def header_with(mutator) -> bytearray:
        h = bytearray(original_header)
        mutator(h)
        fix_header_crc(h)
        return h

    # Header magic / CRC / field checks.
    h = bytearray(original_header)
    h[0] ^= 0xFF
    run_case("bad magic", h)
    h = bytearray(original_header)
    h[100] ^= 0x01  # header padding byte, no CRC recompute
    run_case("bad header CRC", h)
    run_case("bad version", header_with(
        lambda x: put_u32(x, 4, 2)))
    run_case("bad header_bytes", header_with(
        lambda x: put_u32(x, 8, 2048)))
    run_case("bad page_size", header_with(
        lambda x: put_u32(x, 16, 2048)))
    run_case("bad image_bytes", header_with(
        lambda x: put_u32(x, 12, IMAGE_BYTES - PAGE_SIZE)))
    run_case("bad page_count", header_with(
        lambda x: put_u32(x, 20, page_count - 1)))
    run_case("run_count = 0", header_with(
        lambda x: put_u32(x, 24, 0)))
    run_case("run_count > 253", header_with(
        lambda x: put_u32(x, 24, 254)))
    run_case("payload_bytes != configured file length", header_with(
        lambda x: put_u32(x, 28, payload_bytes - PAGE_SIZE)))
    run_case("payload_bytes larger than read length", header_with(
        lambda x: put_u32(x, 28, payload_bytes + PAGE_SIZE)))

    # Record 0 field checks.
    def rec0(field_off: int, value: int):
        return header_with(lambda x: put_u32(x, 44 + field_off, value))

    first_dst, first_src, first_pages = struct.unpack_from("<3I", container, 44)
    run_case("dst_page out of range", rec0(0, page_count))
    run_case("dst_page below cursor (decreasing)", header_with(
        lambda x: put_u32(x, 44 + 16, 0)))
    run_case("pages = 0", rec0(8, 0))
    run_case("pages past image end", rec0(8, page_count - first_dst + 1))
    run_case("src_offset not sequential",
             rec0(4, first_src + PAGE_SIZE))
    run_case("src_offset inside header", rec0(4, 0))

    # Last record: shrink payload and config length together so the run's
    # src_offset is still sequential and in range but its length overruns the
    # configured payload (tests the exact per-run length check).
    last_record = 44 + (container_info["run_count"] - 1) * 16
    last_dst, last_src, last_pages = struct.unpack_from(
        "<3I", container, last_record)
    short_payload = payload_bytes - PAGE_SIZE
    h = header_with(lambda x: put_u32(x, 28, short_payload))
    config = bytearray(base_config)
    put_u32(config, 4, HEADER_BYTES + short_payload)
    run_case("run length overruns payload (config length shrunk)", h, bytes(config))

    # Last record shortened so the run table no longer covers payload_bytes.
    run_case("run table sum != payload_bytes", header_with(
        lambda x: put_u32(x, last_record + 8, last_pages - 1)))

    # Stage/config consistency checks.
    config = bytearray(base_config)
    put_u32(config, 4, file_bytes + HEADER_BYTES)
    run_case("stage config length != header file length",
             bytearray(original_header), bytes(config))
    config = bytearray(base_config)
    put_u32(config, 0, SCRATCH + 0x01000000)
    run_case("stage config payload address mismatch",
             bytearray(original_header), bytes(config))
    uc.mem_write(FFINIT_BASE + CONFIG_OFFSET, base_config)
    print("  all bad-header/record/config cases halted fail-closed in WFI")


def make_ffinit_with_stubs(ffinit: bytes) -> bytes:
    patched = bytearray(ffinit)
    struct.pack_into("<4I", patched, CONFIG_OFFSET + 16, *STUBS)
    return bytes(patched)


def run_ffinit_flow(
    ffinit: bytes,
    container: bytes,
    raw: bytes,
    stage: bytes,
    metadata_len: int,
    read_data: bytes,
    fill: bool,
) -> tuple[int, float, dict, bytes]:
    """Emulate ffinit_load with fake FileX mount/open/read/close stubs.

    The real fast-read CRC routine (ffinit 0x14158 -> 0x131dc table CRC) is
    executed over the bytes returned by the read stub; the real RAM-entry hook
    at 0x13380 then calls the patched BL -> sparse stage, and the hook finally
    enters RAM through 0xFFF14340 (`mov r0,#0; bx r0`).
    """
    machine_ffinit = make_ffinit_with_stubs(ffinit)
    uc = map_machine(fill, machine_ffinit, container)
    for stub in STUBS:
        uc.mem_write(stub, struct.pack("<I", 0xE12FFF1E))  # bx lr
    state = {
        "metadata_len": metadata_len,
        "read_data": read_data,
        "calls": {"mount": 0, "open": 0, "read": 0, "close": 0},
        "read_args": None,
        "stage_entered": 0,
        "hit_wfi": None,
    }

    def stub_hook(uc_: Uc, address: int, size: int, user_data) -> None:
        if address == STUBS[0]:  # mount
            state["calls"]["mount"] += 1
            uc_.reg_write(UC_ARM_REG_R0, 0)
        elif address == STUBS[1]:  # open: publish u64 on-card file length
            state["calls"]["open"] += 1
            uc_.mem_write(WORKSPACE + 0x250,
                          struct.pack("<Q", state["metadata_len"]))
            uc_.reg_write(UC_ARM_REG_R0, 0)
        elif address == STUBS[2]:  # read: fill payload buffer, report bytes read
            state["calls"]["read"] += 1
            dst = uc_.reg_read(UC_ARM_REG_R1)
            want = uc_.reg_read(UC_ARM_REG_R2)
            state["read_args"] = (dst, want)
            data = state["read_data"]
            count = min(len(data), want)
            uc_.mem_write(dst, data[:count])
            uc_.mem_write(WORKSPACE + 0x290, struct.pack("<I", count))
            uc_.reg_write(UC_ARM_REG_R0, 0)
        elif address == STUBS[3]:  # close
            state["calls"]["close"] += 1
            uc_.reg_write(UC_ARM_REG_R0, 0)

    uc.hook_add(UC_HOOK_CODE, stub_hook, begin=STUBS[0], end=STUBS[-1])

    def stage_entry(uc_: Uc, address: int, size: int, user_data) -> None:
        state["stage_entered"] += 1

    uc.hook_add(UC_HOOK_CODE, stage_entry,
                begin=STAGE_RUNTIME, end=STAGE_RUNTIME)

    def stop_hook(uc_: Uc, address: int, size: int, user_data) -> None:
        state["hit_wfi"] = address
        uc_.emu_stop()

    for address in stage_wfi_addresses(stage) + [FFINIT_ERROR_WFI]:
        uc.hook_add(UC_HOOK_CODE, stop_hook, begin=address, end=address)

    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    start = time.perf_counter()
    uc.emu_start(FFINIT_LOAD, 0, count=5_000_000_000)
    elapsed = time.perf_counter() - start
    pc = uc.reg_read(UC_ARM_REG_PC)
    return pc, elapsed, state, bytes(uc.mem_read(0, IMAGE_BYTES)) if fill else b""


def test_ffinit_flow(
    ffinit: bytes, container: bytes, raw: bytes, stage: bytes,
    expected_clear: bool,
) -> None:
    file_bytes = len(container)

    # 1. Compact on-card file length is accepted; no size-branch bypass.
    pc, elapsed, state, image = run_ffinit_flow(
        ffinit, container, raw, stage, metadata_len=file_bytes,
        read_data=container, fill=True,
    )
    if state["hit_wfi"] is not None:
        raise SystemExit(
            f"ffinit flow halted at WFI {state['hit_wfi']:#x} "
            f"(stage_entered={state['stage_entered']})"
        )
    if pc != 0:
        raise SystemExit(f"ffinit flow did not enter RAM at address 0 (PC {pc:#x})")
    if state["stage_entered"] != 1:
        raise SystemExit("ffinit flow did not call the sparse stage exactly once")
    if state["calls"] != {"mount": 1, "open": 1, "read": 1, "close": 1}:
        raise SystemExit(f"unexpected FileX call trace: {state['calls']}")
    if state["read_args"] != (SCRATCH, file_bytes):
        raise SystemExit(
            f"fast-read request was {state['read_args']}, expected "
            f"({SCRATCH:#x}, {file_bytes})"
        )
    if image != raw:
        raise SystemExit("ffinit flow image differs from raw ffboot")
    print(
        "ffinit_load flow OK: compact on-card length accepted without bypass, "
        f"fast-read asked for ({SCRATCH:#x}, {file_bytes:,}), real CRC32 passed, "
        "RAM-entry BL ran sparse stage, hook entered RAM at 0 "
        f"(Unicorn wall {elapsed:.2f}s)"
    )

    # 2. A raw 70.5 MB on-card length must be rejected by the untouched
    #    0x421c equality check before any read occurs.
    pc, _, state, _ = run_ffinit_flow(
        ffinit, container, raw, stage, metadata_len=IMAGE_BYTES,
        read_data=container, fill=False,
    )
    if state["hit_wfi"] != FFINIT_ERROR_WFI or state["stage_entered"] != 0:
        raise SystemExit("raw-length card file unexpectedly reached the stage")
    if state["calls"]["read"] != 0:
        raise SystemExit("ffinit_load read the file despite the size mismatch")
    print("ffinit_load rejects 70.5 MB on-card length (WFI, no read, no stage) OK")

    # 3. A short read must be rejected after the read, before CRC/stage.
    pc, _, state, _ = run_ffinit_flow(
        ffinit, container, raw, stage, metadata_len=file_bytes,
        read_data=container[:-PAGE_SIZE], fill=False,
    )
    if state["hit_wfi"] != FFINIT_ERROR_WFI or state["stage_entered"] != 0:
        raise SystemExit("short read unexpectedly reached the stage")
    if state["calls"]["read"] != 1:
        raise SystemExit("short-read case did not call read once")
    print("ffinit_load rejects short read (WFI, no stage) OK")

    # 4. Corrupt compact container: fast-read CRC32 must reject before stage.
    corrupted = bytearray(container)
    corrupted[-1] ^= 0x01
    pc, _, state, _ = run_ffinit_flow(
        ffinit, container, raw, stage, metadata_len=file_bytes,
        read_data=bytes(corrupted), fill=False,
    )
    if state["hit_wfi"] != FFINIT_ERROR_WFI or state["stage_entered"] != 0:
        raise SystemExit("corrupt container unexpectedly reached the stage")
    print("ffinit_load/fast-read rejects corrupt container CRC (WFI, no stage) OK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-ffboot", type=Path, required=True)
    parser.add_argument("--ffinit", type=Path, required=True,
                        help="patched sparse ffinit.bin")
    parser.add_argument("--boot-ffboot", type=Path, required=True,
                        help="compact XTS1 ffboot.bin")
    parser.add_argument("--ffinit-template", type=Path, default=None,
                        help="original raw fast-read ffinit for byte-diff check")
    parser.add_argument("--stage", type=Path, default=None,
                        help="compiled stage .bin (default: next to ffinit)")
    parser.add_argument("--stage-dis", type=Path, default=None,
                        help="stage disassembly (default: next to stage)")
    parser.add_argument("--build-report", type=Path, default=None,
                        help="build-report.json (default: next to ffinit)")
    parser.add_argument("--skip-ffinit-flow", action="store_true",
                        help="skip the slower full ffinit_load emulation")
    args = parser.parse_args()

    raw = args.raw_ffboot.read_bytes()
    ffinit = args.ffinit.read_bytes()
    container = args.boot_ffboot.read_bytes()
    if len(raw) != IMAGE_BYTES:
        raise SystemExit(f"unexpected raw ffboot length {len(raw):#x}")
    if len(ffinit) != FFINIT_SIZE:
        raise SystemExit("unexpected ffinit length")

    stage_path = args.stage
    if stage_path is None:
        stage_path = args.ffinit.parent / "stage" / "xt4_sparse_stage.bin"
        if not stage_path.exists():
            stage_path = args.ffinit.parent / "xt4_sparse_stage.bin"
    stage_dis = args.stage_dis
    if stage_dis is None:
        stage_dis = stage_path.with_suffix(".dis")
    report_path = args.build_report
    if report_path is None:
        report_path = args.ffinit.parent / "build-report.json"
    expected_clear = True
    if report_path.exists():
        report = json.loads(report_path.read_text())
        expected_clear = bool(report.get("clear_scratch", True))
        if report.get("stage_sha256") and stage_path.exists():
            if sha256(stage_path.read_bytes()) != report["stage_sha256"]:
                raise SystemExit("stage binary hash != build report")

    stage = ffinit[STAGE_OFFSET:0x4000].rstrip(b"\0")
    if stage_path.exists():
        stage = stage_path.read_bytes()
    if not stage:
        raise SystemExit("could not locate compiled stage")

    container_info = check_container(raw, container)
    check_stage_disassembly(stage, stage_dis)
    check_ffinit(
        ffinit, args.ffinit_template.read_bytes()
        if args.ffinit_template else None,
        stage, container,
    )

    run_stage_success(ffinit, container, raw, stage, expected_clear)
    run_stage_failures(ffinit, container, stage, container_info)

    if not args.skip_ffinit_flow:
        test_ffinit_flow(ffinit, container, raw, stage, expected_clear)

    print("ALL XTS1 SPARSE STAGE TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
