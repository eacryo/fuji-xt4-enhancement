#!/usr/bin/env python3
"""Pack the X-T4 2.12 XTH1 hot-swap container (both slots + dispatch tables).

Slot A is the existing fixed-address layout:
  * AF .text (executable PT_LOAD of af3-log.elf)
  * eye_flow_model_log.elf (text + read-only ranker data)
  * eye_window36.elf .text
Slot B is the same AF/eye sources linked contiguously at 0x04510000.
The dispatch symbol order is fixed by configs/xt4-2.12-hotswap.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import (  # noqa: E402
    BuildError,
    elf_sections,
    load_symbols_bytes,
    parse_logdeps,
    parse_modulemeta,
    read_section_bytes,
)
from patch_ffboot import parse_segments  # noqa: E402
import hotswap_format as hf  # noqa: E402

# Read-only AI AF diagnostic code/weights are fixed in the cold-boot image,
# not part of the hot-swappable Slot A/B container.
FIXED_AI_CODE_RANGE = (0x00860000, 0x0088B000)


def load_elf(path: Path, label: str) -> tuple[dict, list[dict], bytes]:
    if not path.exists():
        raise BuildError(f"{label}: ELF not found: {path}")
    data = path.read_bytes()
    return load_symbols_bytes(data, path.name), parse_segments(data), data


def resolve_dispatch(names: list[str], symbols: dict[str, int],
                     exec_ranges: list[tuple[int, int]], label: str) -> list[int]:
    table = []
    for name in names:
        value = symbols.get(name)
        if value is None:
            raise BuildError(f"{label}: dispatch symbol {name} is missing")
        if value & 3:
            raise BuildError(f"{label}: dispatch symbol {name} at {value:#x} is unaligned")
        if not any(start <= value < end for start, end in exec_ranges):
            raise BuildError(
                f"{label}: dispatch symbol {name} at {value:#x} is not in executable code")
        table.append(value)
    return table + [0] * (hf.DISPATCH_WORDS - len(table))


def nonempty_ro_segments(segments: list[dict], executable_only: bool) -> list[dict]:
    result = []
    for seg in segments:
        if not seg["filesz"]:
            continue
        if seg["flags"] & 2:
            raise BuildError(
                f"writable initialized segment at {seg['address']:#x} is not allowed in a slot")
        if executable_only and not (seg["flags"] & 1):
            continue
        result.append(seg)
    return result


def section_bss(data: bytes, label: str) -> tuple[int, int] | None:
    for section in elf_sections(data):
        if section["name"] == ".bss":
            return section["addr"], section["size"]
    return None


def build(args: argparse.Namespace) -> dict:
    config = json.loads(args.hotswap_config.read_text("utf-8"))
    if int(config.get("schema", 0)) != 1:
        raise BuildError("unsupported hot-swap config schema")
    default_abi = int(config.get("abi_version", hf.ABI_VERSION))
    ai_build_abi = int(config.get("ai_build_abi_version", hf.AI_BUILD_ABI_VERSION))
    ai_no_menu_abi = int(config.get("ai_no_menu_abi_version",
                                   hf.AI_NO_MENU_ABI_VERSION))
    if default_abi != hf.ABI_VERSION:
        raise BuildError(
            f"hot-swap config abi_version {default_abi} != format ABI {hf.ABI_VERSION}")
    if ai_build_abi != hf.AI_BUILD_ABI_VERSION:
        raise BuildError(
            f"hot-swap config ai_build_abi_version {ai_build_abi} != "
            f"AI build ABI {hf.AI_BUILD_ABI_VERSION}")
    if ai_no_menu_abi != hf.AI_NO_MENU_ABI_VERSION:
        raise BuildError(
            f"hot-swap config ai_no_menu_abi_version {ai_no_menu_abi} != "
            f"AI no-menu ABI {hf.AI_NO_MENU_ABI_VERSION}")
    abi_version = default_abi if args.abi_version is None else int(args.abi_version)
    if abi_version not in (default_abi, ai_build_abi, ai_no_menu_abi):
        raise BuildError(
            f"container ABI {abi_version} is not one of the supported ABIs "
            f"({default_abi}/{ai_build_abi}/{ai_no_menu_abi})")
    tramp_base = int(str(config["trampoline_base"]), 0)
    if tramp_base != 0x0089B000:
        raise BuildError(f"trampoline_base {tramp_base:#x} disagrees with firmware layout")
    if int(str(config["slot_b_base"]), 0) != hf.SLOT_B_BASE:
        raise BuildError("slot_b_base disagrees with firmware layout")
    if int(str(config["slot_b_capacity"]), 0) != hf.SLOT_B_CAP:
        raise BuildError("slot_b_capacity disagrees with firmware layout")
    dispatch_symbols = list(config["dispatch_symbols"])
    if len(dispatch_symbols) != hf.DISPATCH_USED or len(set(dispatch_symbols)) != len(dispatch_symbols):
        raise BuildError(f"dispatch_symbols must contain {hf.DISPATCH_USED} unique names")

    manifest = json.loads(args.hooks.read_text("utf-8"))
    hook_targets = set()
    for hook in manifest["trampoline_hooks"]:
        hook_targets.add(hook["target"])
    for hook in manifest["direct_bl_hooks"]:
        if not hook.get("fixed") and not hook["name"].startswith(("lut_", "raw_", "ai_")):
            hook_targets.add(hook["target"])
    if hook_targets != set(dispatch_symbols):
        missing = sorted(hook_targets - set(dispatch_symbols))
        extra = sorted(set(dispatch_symbols) - hook_targets)
        raise BuildError(
            f"dispatch symbols must match the non-LUT hook targets exactly "
            f"(missing={missing}, extra={extra})")

    af_syms, af_segs, af_data = load_elf(args.af_elf, "slot A AF")
    eye_syms, eye_segs, eye_data = load_elf(args.eye_flow_elf, "slot A eye flow")
    win_syms, win_segs, win_data = load_elf(args.eye_window36_elf, "slot A eye retry")
    b_syms, b_segs, b_data = load_elf(args.slot_b_elf, "slot B")
    if not args.eye_flow_elf.name.endswith("_log.elf"):
        raise BuildError("slot A eye flow must be the logging model variant (eye_flow_model_log.elf)")

    if "gfx_af3_native_eye_result" not in af_syms:
        raise BuildError(
            "slot A AF ELF lacks gfx_af3_native_eye_result; the hot-swap build requires FULL")
    af_meta = parse_modulemeta(read_section_bytes(af_data, ".modulemeta", args.af_elf.name))
    eye_meta = parse_modulemeta(read_section_bytes(eye_data, ".modulemeta", args.eye_flow_elf.name))
    if af_meta is None or af_meta["logging"] != 1 or af_meta.get("log_interface") != 1:
        raise BuildError("slot A AF ELF is not the SD logging variant")
    if eye_meta is None or eye_meta["logging"] != 1:
        raise BuildError("slot A eye flow ELF is not the SD logging variant")
    if parse_logdeps(read_section_bytes(af_data, ".logdeps", args.af_elf.name)) is None:
        raise BuildError("slot A AF ELF lacks .logdeps")
    if parse_logdeps(read_section_bytes(eye_data, ".logdeps", args.eye_flow_elf.name)) is None:
        raise BuildError("slot A eye flow ELF lacks .logdeps")
    if args.af_elf.parent.name != "full":
        # A caller may use a custom OUT directory; only the symbol/flags above
        # are authoritative.  Keep this as a note in the manifest rather than
        # rejecting a valid full log build in an unusual directory.
        pass

    a_segments: list[tuple[int, bytes]] = []
    a_exec_ranges: list[tuple[int, int]] = []
    for label, segs, executable_only in (
            ("AF", af_segs, True),
            ("eye flow", eye_segs, False),
            ("eye window36", win_segs, True)):
        chosen = nonempty_ro_segments(segs, executable_only)
        if label == "AF":
            chosen = [
                seg for seg in chosen
                if not (FIXED_AI_CODE_RANGE[0] <= seg["address"]
                        and seg["address"] + seg["filesz"]
                        <= FIXED_AI_CODE_RANGE[1])
            ]
        # The eye flow ELF places its 16-byte ABI metadata in a separate
        # read-only segment at 0x89A8A0; metadata is not runtime code/data and
        # is deliberately not copied into the slot.  Code/model segments must
        # stay inside the fixed-range layout.
        allowed = [seg for seg in chosen
                   if hf.range_ok(0, seg["address"], seg["filesz"])]
        if executable_only and len(allowed) != len(chosen):
            raise BuildError(f"slot A {label} executable segment is outside the allowed layout")
        chosen = allowed
        if not chosen:
            raise BuildError(f"slot A {label} has no loadable file segments")
        for seg in chosen:
            address, payload = seg["address"], bytes(seg["payload"])
            a_segments.append((address, payload))
            if seg["flags"] & 1:
                a_exec_ranges.append((address, address + len(payload)))
    # Check overlap and segment count.
    a_sorted = sorted(a_segments, key=lambda item: item[0])
    for (a0, d0), (a1, _d1) in zip(a_sorted, a_sorted[1:]):
        if a0 + len(d0) > a1:
            raise BuildError(f"slot A segments overlap at {a0:#x} and {a1:#x}")
    a_segments = a_sorted
    if len(a_segments) > hf.MAX_SEGMENTS:
        raise BuildError(f"slot A has {len(a_segments)} segments, max {hf.MAX_SEGMENTS}")

    b_segments = nonempty_ro_segments(b_segs, False)
    if not b_segments:
        raise BuildError("slot B has no loadable file segments")
    if len(b_segments) > hf.MAX_SEGMENTS:
        raise BuildError(f"slot B has {len(b_segments)} segments, max {hf.MAX_SEGMENTS}")
    b_sorted = sorted(b_segments, key=lambda seg: seg["address"])
    b_exec_ranges: list[tuple[int, int]] = []
    for index, seg in enumerate(b_sorted):
        address, payload = seg["address"], bytes(seg["payload"])
        if not hf.range_ok(1, address, len(payload)):
            raise BuildError(
                f"slot B segment {address:#x}+{len(payload):#x} is outside "
                f"{hf.SLOT_B_BASE:#x}..{hf.SLOT_B_BASE + hf.SLOT_B_CAP:#x}")
        if index and b_sorted[index - 1]["address"] + b_sorted[index - 1]["filesz"] > address:
            raise BuildError("slot B segments overlap")
        if seg["flags"] & 1:
            b_exec_ranges.append((address, address + len(payload)))
    if not b_exec_ranges:
        raise BuildError("slot B has no executable segment")

    a_symbols = {}
    for syms in (af_syms, eye_syms, win_syms):
        for name, value in syms.items():
            previous = a_symbols.get(name)
            if previous is not None and previous != value:
                raise BuildError(f"symbol {name} has conflicting A addresses {previous:#x}/{value:#x}")
            a_symbols[name] = value
    dispatch_a = resolve_dispatch(dispatch_symbols, a_symbols, a_exec_ranges, "slot A")
    dispatch_b = resolve_dispatch(dispatch_symbols, b_syms, b_exec_ranges, "slot B")

    a_bss = section_bss(af_data, "slot A AF")
    b_bss = section_bss(b_data, "slot B")
    if a_bss is None or b_bss is None or a_bss != b_bss:
        raise BuildError(
            f"slot A/B AF BSS layout mismatch: A={a_bss} B={b_bss}; "
            "hot-swapping across an incompatible shared-state layout is refused")
    if section_bss(eye_data, "slot A eye flow") is not None:
        raise BuildError("slot A eye flow model must not carry mutable BSS")

    slot0 = {
        "slot_id": 0,
        "segments": [{"address": addr, "data": data} for addr, data in a_segments],
        "dispatch": dispatch_a,
    }
    slot1 = {
        "slot_id": 1,
        "segments": [{"address": seg["address"], "data": bytes(seg["payload"])}
                     for seg in b_sorted],
        "dispatch": dispatch_b,
    }
    generation = 0
    for slot in (slot0, slot1):
        for seg in slot["segments"]:
            generation = hf.crc32(seg["data"], generation)
    container = hf.build_container([slot0, slot1], generation, abi_version)
    parsed = hf.parse_container(container)  # self-check

    args.output.parent.mkdir(parents=True, exist_ok=True)
    final_tmp = args.output.with_suffix(args.output.suffix + ".tmp")
    final_tmp.write_bytes(container)
    os.replace(final_tmp, args.output)

    report = {
        "container": str(args.output),
        "bytes": len(container),
        "sha256": hashlib.sha256(container).hexdigest(),
        "generation": f"{generation:#010x}",
        "abi_version": abi_version,
        "header_crc32": f"{parsed['header_crc32']:#010x}",
        "dispatch_symbols": dispatch_symbols,
        "slot_a": [
            {"address": f"{seg['address']:#x}", "length": f"{seg['length']:#x}",
             "file_offset": f"{seg['file_offset']:#x}", "crc32": f"{seg['crc32']:#010x}"}
            for seg in parsed["slots"][0]["segments"]
        ],
        "slot_b": [
            {"address": f"{seg['address']:#x}", "length": f"{seg['length']:#x}",
             "file_offset": f"{seg['file_offset']:#x}", "crc32": f"{seg['crc32']:#010x}"}
            for seg in parsed["slots"][1]["segments"]
        ],
    }
    print(f"hot-swap container OK -> {args.output}")
    print(f"  size={len(container)} sha256={report['sha256']}")
    print(f"  generation={generation:#010x} header_crc={parsed['header_crc32']:#010x}")
    for name, value_b, value_a in zip(dispatch_symbols, dispatch_b, dispatch_a):
        print(f"  {name}: A={value_a:#010x} B={value_b:#010x}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--af-elf", type=Path, default=ROOT / "build" / "full" / "af3-log.elf")
    parser.add_argument("--eye-flow-elf", type=Path,
                        default=ROOT / "build" / "full" / "eye_flow_model_log.elf")
    parser.add_argument("--eye-window36-elf", type=Path,
                        default=ROOT / "build" / "full" / "eye_window36.elf")
    parser.add_argument("--slot-b-elf", type=Path,
                        default=ROOT / "build" / "full" / "slot_b.elf")
    parser.add_argument("--hooks", type=Path, default=ROOT / "configs" / "xt4-2.12-hooks.json")
    parser.add_argument("--hotswap-config", type=Path,
                        default=ROOT / "configs" / "xt4-2.12-hotswap.json")
    parser.add_argument("--abi-version", type=int, default=None,
                        help="container ABI (default 2, AI menu 3, AI no-menu 4)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        build(args)
    except (BuildError, ValueError, OSError, KeyError) as exc:
        print(f"build_hotswap: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
