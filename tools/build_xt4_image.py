#!/usr/bin/env python3
"""Build an experimental X-T4 2.12 SD-boot image with AF/eye hooks installed.

Inputs:
  * a Kailujiang/X-T4-SDboot-v1.0-compatible ffinit.bin/ffboot.bin pair,
  * build/af3.elf, build/eye_flow.elf and build/eye_window36.elf,
  * optionally build/af3-log.elf and build/logger.elf for the logging variant,
  * configs/xt4-2.12-hooks.json (verified stock site bytes, stub slots and targets).

The builder checks every stock site and stub slot before changing it, writes the
ELF PT_LOAD segments, installs the functional AF/eye hook trampolines, direct BL
hooks and fixed patches, and updates the normal loader's ffinit CRC32 field.

The current BSS candidates are inside the ffboot image and the builder verifies
their base bytes are zero. Runtime freedom and hook behaviour are still
unvalidated on X-T4; output is for offline experiments only. Never put an image
from this tool in a camera.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patch_ffboot import (  # noqa: E402
    FFINIT_CRC_OFFSET,
    FFINIT_SIZE_OFFSET,
    FFINIT_SPAN_OFFSET,
    align_up,
    load_segments,
)

STUB_SLOT_SIZE = 0x40
PUSH_ALL = 0xE92D5FFF      # push {r0-r12, lr}
MRS_APSR = 0xE10F0000      # mrs r0, apsr
PUSH_R0_R1 = 0xE92D0003    # push {r0, r1}
BLX_IP = 0xE12FFF3C        # blx ip
POP_R0_R1 = 0xE8BD0003     # pop {r0, r1}
MSR_APSR = 0xE12CF000      # msr apsr_nzcvqg, r0
POP_ALL = 0xE8BD5FFF       # pop {r0-r12, lr}


class BuildError(RuntimeError):
    pass


def as_int(value, field: str) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(value, 0)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"{field}: invalid integer {value!r}") from exc


def load_symbols(path: Path) -> dict[str, int]:
    """Return named defined function symbols from an ELF32 little-endian file."""
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise BuildError("expected a 32-bit little-endian ELF")
    shoff = struct.unpack_from("<I", data, 0x20)[0]
    shentsize = struct.unpack_from("<H", data, 0x2E)[0]
    shnum = struct.unpack_from("<H", data, 0x30)[0]
    if not shoff or not shnum:
        raise BuildError("ELF has no section table")
    sections = []
    for index in range(shnum):
        off = shoff + index * shentsize
        fields = struct.unpack_from("<10I", data, off)
        sections.append({
            "name": fields[0],
            "type": fields[1],
            "flags": fields[2],
            "addr": fields[3],
            "offset": fields[4],
            "size": fields[5],
            "link": fields[6],
            "entsize": fields[9],
        })
    symbols: dict[str, int] = {}
    for section in sections:
        if section["type"] != 2:  # SHT_SYMTAB
            continue
        strings = sections[section["link"]]
        strtab = data[strings["offset"]:strings["offset"] + strings["size"]]
        entsize = section["entsize"] or 16
        for off in range(section["offset"], section["offset"] + section["size"], entsize):
            st_name, st_value, st_size, st_info, _st_other, st_shndx = \
                struct.unpack_from("<IIIBBH", data, off)
            if st_shndx == 0 or st_name == 0:
                continue
            if (st_info & 0xF) != 2:  # STT_FUNC
                continue
            end = strtab.find(b"\0", st_name)
            if end < 0:
                continue
            name = strtab[st_name:end].decode("utf-8", "replace")
            if name:
                symbols.setdefault(name, st_value)
    return symbols


def load_modules(items: list[tuple[str, Path]]) -> tuple[dict[str, int], list[dict], list[dict]]:
    """Load several module ELFs, merging symbols and keeping per-module metadata."""
    symbols: dict[str, int] = {}
    segments: list[dict] = []
    modules: list[dict] = []
    for role, path in items:
        syms = load_symbols(path)
        for name, value in syms.items():
            previous = symbols.get(name)
            if previous is not None and previous != value:
                raise BuildError(
                    f"symbol {name} is defined at conflicting addresses "
                    f"{previous:#x} and {value:#x}"
                )
            symbols[name] = value
        segs = load_segments(path)
        segments.extend(segs)
        modules.append({
            "role": role,
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "segments": segs,
        })
    return symbols, segments, modules


def encode_branch(source: int, target: int) -> int:
    offset = target - (source + 8)
    if offset & 3:
        raise BuildError(f"branch target {target:#x} is not word aligned")
    imm = offset >> 2
    if not (-0x800000 <= imm <= 0x7FFFFF):
        raise BuildError(f"branch {source:#x} -> {target:#x} is out of range")
    return 0xEA000000 | (imm & 0xFFFFFF)


def encode_bl(source: int, target: int) -> int:
    offset = target - (source + 8)
    if offset & 3:
        raise BuildError(f"BL target {target:#x} is not word aligned")
    imm = offset >> 2
    if not (-0x800000 <= imm <= 0x7FFFFF):
        raise BuildError(f"BL {source:#x} -> {target:#x} is out of range")
    return 0xEB000000 | (imm & 0xFFFFFF)


def register_number(name: str | None) -> int | None:
    if name is None:
        return None
    if not isinstance(name, str) or len(name) < 2 or name[0] != "r":
        raise BuildError(f"unsupported argument register {name!r}")
    try:
        number = int(name[1:])
    except ValueError as exc:
        raise BuildError(f"unsupported argument register {name!r}") from exc
    if not (0 <= number <= 12):
        raise BuildError(f"unsupported argument register {name!r}")
    return number


def build_trampoline_stub(stub: int, target: int, arg: str | None,
                          displaced: bytes, continuation: int,
                          custom: str | None = None,
                          slot_size: int = STUB_SLOT_SIZE) -> tuple[bytes, dict]:
    if len(displaced) != 8:
        raise BuildError("a trampoline must displace exactly two ARM instructions")
    if custom is None:
        words = [PUSH_ALL, MRS_APSR, PUSH_R0_R1]
        arg_reg = register_number(arg)
        if arg_reg is not None:
            words.append(0xE1A00000 | arg_reg)  # mov r0, r<arg>
        ldr_index = len(words)
        words.append(0)  # ldr ip, [pc, #imm] -- filled in below
        words.extend([BLX_IP, POP_R0_R1, MSR_APSR, POP_ALL])
    elif custom == "eye_missing_retry":
        if arg is not None:
            raise BuildError("eye_missing_retry does not take a single arg register")
        # Mirrors the GFX100S v34 wrapper: marshal r6/r8/r5/r7/r4 and the saved
        # original r3 into gfx_native_eye_missing_retry's six arguments.
        words = [
            PUSH_ALL, MRS_APSR, PUSH_R0_R1,
            0xE24DD008,  # sub sp, sp, #8
            0xE1A00006,  # mov r0, r6
            0xE1A01008,  # mov r1, r8
            0xE1A02005,  # mov r2, r5
            0xE1A03007,  # mov r3, r7
            0xE58D4000,  # str r4, [sp]
            0xE59DC01C,  # ldr ip, [sp, #0x1c] (saved original r3)
            0xE58DC004,  # str ip, [sp, #4]
        ]
        ldr_index = len(words)
        words.append(0)  # ldr ip, [pc, #imm] -- filled in below
        words.extend([
            BLX_IP,
            0xE28DD008,  # add sp, sp, #8
            POP_R0_R1, MSR_APSR, POP_ALL,
        ])
    else:
        raise BuildError(f"unknown custom trampoline template {custom!r}")
    wrapper_insns = len(words)
    words.extend(struct.unpack("<II", displaced))
    branch_address = stub + len(words) * 4
    words.append(encode_branch(branch_address, continuation))
    literal_address = stub + len(words) * 4
    ldr_address = stub + ldr_index * 4
    imm = literal_address - (ldr_address + 8)
    if imm < 0 or imm > 0xFFF or (imm & 3):
        raise BuildError(f"stub literal {literal_address:#x} is out of LDR range")
    words[ldr_index] = 0xE59FC000 | imm
    words.append(target)
    payload = struct.pack(f"<{len(words)}I", *words)
    if len(payload) > slot_size:
        raise BuildError(f"stub at {stub:#x} exceeds its {slot_size:#x}-byte slot")
    return payload, {
        "wrapper_size": wrapper_insns * 4,
        "branch_address": branch_address,
        "literal_address": literal_address,
        "ldr_index": ldr_index,
    }


def install_hooks(image: bytearray, symbols: dict[str, int], manifest: dict) -> dict:
    """Patch a bytearray in place; raises BuildError before touching bad input."""
    report = {
        "trampoline_hooks": [],
        "direct_bl_hooks": [],
        "fixed_patches": [],
        "skipped_hooks": [],
    }
    for hook in manifest.get("trampoline_hooks", []):
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        target_name = hook["target"]
        target = symbols.get(target_name)
        if target is None:
            raise BuildError(f"{name}: target symbol {target_name} is not in the ELF")
        expected = bytes.fromhex(hook["stock_bytes"])
        if len(expected) != 8:
            raise BuildError(f"{name}: stock_bytes must be 8 bytes")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        if slot_size <= 0:
            raise BuildError(f"{name}: slot_size must be positive")
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        if any(image[stub:stub + slot_size]):
            raise BuildError(f"{name}: stub slot {stub:#x} is not empty")
        payload, layout = build_trampoline_stub(
            stub, target, hook.get("arg"), expected, site + 8,
            custom=hook.get("custom"), slot_size=slot_size
        )
        image[stub:stub + len(payload)] = payload
        site_payload = struct.pack("<II", 0xE51FF004, stub)  # ldr pc, [pc, #-4]
        image[site:site + 8] = site_payload
        report["trampoline_hooks"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "stub": f"{stub:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "arg": hook.get("arg"),
            "custom": hook.get("custom"),
            "slot_size": f"{slot_size:#x}",
            "wrapper_size": f"{layout['wrapper_size']:#x}",
            "ldr_index": layout["ldr_index"],
            "literal_address": f"{layout['literal_address']:#x}",
            "stub_bytes": payload.hex(),
            "site_bytes": site_payload.hex(),
        })
    for hook in manifest.get("direct_bl_hooks", []):
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        target_name = hook["target"]
        expected = bytes.fromhex(hook["stock_bytes"])
        if len(expected) != 4:
            raise BuildError(f"{name}: stock_bytes must be 4 bytes")
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        target = symbols.get(target_name)
        if target is None:
            if hook.get("optional"):
                report["skipped_hooks"].append({
                    "name": name,
                    "reason": f"symbol {target_name} not present (optional)",
                })
                continue
            raise BuildError(f"{name}: target symbol {target_name} is not in the ELF")
        word = encode_bl(site, target)
        payload = struct.pack("<I", word)
        image[site:site + 4] = payload
        report["direct_bl_hooks"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "patched_bytes": payload.hex(),
            "patched_word": f"{word:#010x}",
        })
    for hook in manifest.get("fixed_patches", []):
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = bytes.fromhex(hook["stock_bytes"])
        patched = bytes.fromhex(hook["patched_bytes"])
        if not expected or len(expected) != len(patched) or len(expected) > 16:
            raise BuildError(f"{name}: invalid fixed patch byte lengths")
        actual = bytes(image[site:site + len(expected)])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        image[site:site + len(patched)] = patched
        report["fixed_patches"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "stock_bytes": expected.hex(),
            "patched_bytes": patched.hex(),
        })
    return report


def apply_elf_segments(image: bytearray, segments: list[dict], force: bool) -> tuple[list, list]:
    wrote = []
    bss = []
    for segment in segments:
        address, filesz, memsz = segment["address"], segment["filesz"], segment["memsz"]
        if filesz == 0:
            bss.append((address, memsz))
            continue
        if address + filesz > len(image):
            raise BuildError(
                f"segment {address:#x}..{address + filesz:#x} lies outside base ffboot "
                f"(0..{len(image):#x})"
            )
        old = bytes(image[address:address + filesz])
        if old != segment["payload"] and any(old) and not force:
            raise BuildError(
                f"refusing to overwrite non-zero bytes at {address:#x} (use --force)"
            )
        image[address:address + filesz] = segment["payload"]
        wrote.append((address, filesz))
    return wrote, bss


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True, help="base ffboot.bin")
    parser.add_argument("--ffinit", type=Path, required=True, help="base ffinit.bin")
    parser.add_argument("--elf", type=Path, default=root / "build" / "af3.elf")
    parser.add_argument("--eye-flow-elf", type=Path, default=root / "build" / "eye_flow.elf")
    parser.add_argument("--eye-window36-elf", type=Path,
                        default=root / "build" / "eye_window36.elf")
    parser.add_argument("--logger-elf", type=Path, default=None,
                        help="optional SD diagnostic logger ELF (logging build only)")
    parser.add_argument("--hooks", type=Path, default=root / "configs" / "xt4-2.12-hooks.json")
    parser.add_argument("--output", type=Path, required=True, help="output directory")
    parser.add_argument("--force", action="store_true",
                        help="allow overwriting non-zero module segment bytes")
    args = parser.parse_args(argv)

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
    manifest = json.loads(args.hooks.read_text("utf-8"))
    if manifest.get("schema") != 1:
        raise SystemExit("unsupported hook manifest schema")
    module_items = [
        ("af", args.elf),
        ("eye_flow", args.eye_flow_elf),
        ("eye_window36", args.eye_window36_elf),
    ]
    if args.logger_elf is not None:
        module_items.append(("logger", args.logger_elf))
    symbols, segments, modules = load_modules(module_items)
    slots = []
    for hook in manifest.get("trampoline_hooks", []):
        stub = as_int(hook["stub"], "stub")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), "slot_size")
        slots.append((stub, stub + slot_size))
    file_ranges = [(s["address"], s["address"] + s["filesz"])
                   for s in segments if s["filesz"]]
    bss_ranges = [(s["address"], s["address"] + s["memsz"])
                  for s in segments if not s["filesz"] and s["memsz"]]
    for index, (start, end) in enumerate(file_ranges):
        for other_start, other_end in file_ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise SystemExit(
                    f"module file segments overlap: {start:#x}..{end:#x} and "
                    f"{other_start:#x}..{other_end:#x}"
                )
    for index, (start, end) in enumerate(bss_ranges):
        for other_start, other_end in bss_ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise SystemExit(
                    f"module BSS ranges overlap: {start:#x}..{end:#x} and "
                    f"{other_start:#x}..{other_end:#x}"
                )
        for file_start, file_end in file_ranges:
            if start < file_end and file_start < end:
                raise SystemExit(
                    f"module BSS {start:#x}..{end:#x} overlaps file segment "
                    f"{file_start:#x}..{file_end:#x}"
                )
    for start, end in file_ranges:
        for slot_start, slot_end in slots:
            if start < slot_end and slot_start < end:
                raise SystemExit(
                    f"module segment {start:#x}..{end:#x} overlaps stub slot "
                    f"{slot_start:#x}..{slot_end:#x}"
                )
    image = bytearray(base_boot)
    wrote, bss = apply_elf_segments(image, segments, args.force)
    hook_report = install_hooks(image, symbols, manifest)
    if len(image) != len(base_boot):
        raise SystemExit("internal error: image size changed")
    new_crc = zlib.crc32(image) & 0xFFFFFFFF
    new_init = bytearray(base_init)
    struct.pack_into("<I", new_init, FFINIT_CRC_OFFSET, new_crc)
    bss_warnings = []
    bss_notes = []
    for address, memsz in bss:
        end = address + memsz
        if end <= len(image):
            if any(image[address:end]):
                raise SystemExit(
                    f"module BSS {address:#x}..{end:#x} lies inside base ffboot but "
                    "its bytes are not zero"
                )
            bss_notes.append(
                f"BSS {address:#x}..{end:#x} ({memsz:#x} bytes) is inside ffboot image "
                "and the base bytes are zero; runtime freedom is still unverified"
            )
        else:
            bss_warnings.append(
                f"BSS {address:#x}..{end:#x} ({memsz:#x} bytes) is OUTSIDE ffboot image; "
                "the loader does not zero it automatically"
            )
            print("warning: NOBITS/" + bss_warnings[-1], file=sys.stderr)
    args.output.mkdir(parents=True, exist_ok=True)
    boot_out = args.output / "ffboot.bin"
    init_out = args.output / "ffinit.bin"
    boot_out.write_bytes(image)
    init_out.write_bytes(new_init)
    report = {
        "schema": 1,
        "experimental": True,
        "base_ffboot_sha256": hashlib.sha256(base_boot).hexdigest(),
        "base_ffinit_sha256": hashlib.sha256(base_init).hexdigest(),
        "modules": [
            {
                "role": module["role"],
                "path": module["path"],
                "sha256": module["sha256"],
                "segments": [
                    {"address": f"{s['address']:#x}", "filesz": f"{s['filesz']:#x}",
                     "memsz": f"{s['memsz']:#x}", "flags": s["flags"]}
                    for s in module["segments"]
                ],
                "bss": [
                    {"address": f"{s['address']:#x}", "size": f"{s['memsz']:#x}"}
                    for s in module["segments"] if not s["filesz"] and s["memsz"]
                ],
            }
            for module in modules
        ],
        "hooks": {
            "path": str(args.hooks),
            "sha256": hashlib.sha256(args.hooks.read_bytes()).hexdigest(),
            "baseline": manifest.get("gfx_baseline"),
        },
        "applied": hook_report,
        "bss_warnings": bss_warnings,
        "bss_notes": bss_notes,
        "wrote_segments": [{"address": f"{a:#x}", "filesz": f"{n:#x}"} for a, n in wrote],
        "output": {
            "ffboot.bin": {
                "bytes": len(image), "crc32": f"{new_crc:#010x}",
                "sha256": hashlib.sha256(image).hexdigest(),
            },
            "ffinit.bin": {
                "bytes": len(new_init),
                "sha256": hashlib.sha256(new_init).hexdigest(),
            },
        },
        "warning": "Offline experimental output only: BSS placement and hook behaviour "
                   "are not verified on X-T4; do not place this card in a camera.",
    }
    (args.output / "build-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(f"wrote module segments: {', '.join(f'{a:#x}+{n:#x}' for a, n in wrote)}")
    print(f"installed trampoline hooks: {len(hook_report['trampoline_hooks'])}")
    print(f"installed direct BL hooks: {len(hook_report['direct_bl_hooks'])}")
    print(f"installed fixed patches: {len(hook_report['fixed_patches'])}")
    if hook_report["skipped_hooks"]:
        print("skipped optional hooks: " + ", ".join(
            f"{h['name']} ({h['reason']})" for h in hook_report["skipped_hooks"]))
    print(f"ffboot.bin: {len(image)} bytes crc32={new_crc:#010x} "
          f"sha256={hashlib.sha256(image).hexdigest()}")
    print(f"ffinit.bin: {len(new_init)} bytes sha256={hashlib.sha256(new_init).hexdigest()}")
    print("EXPERIMENTAL OUTPUT ONLY: BSS placement and hook behaviour are unvalidated on "
          "X-T4. Do not place this card in a camera.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as exc:
        print(f"build_xt4_image: error: {exc}", file=sys.stderr)
        sys.exit(2)
