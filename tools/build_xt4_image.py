#!/usr/bin/env python3
"""Build an experimental X-T4 2.12 SD-boot image with AF/eye hooks installed.

Inputs:
  * a Kailujiang/X-T4-SDboot-v1.0-compatible ffinit.bin/ffboot.bin pair,
  * build/af3.elf, build/eye_flow.elf and build/eye_window36.elf,
  * optionally build/af3-log.elf and build/logger.elf for the logging variant,
  * configs/xt4-2.12-hooks.json (verified stock site bytes, stub slots and targets).

The builder validates ELF type/segments/symbols, per-module .modulemeta ABI
versions, AF .af3features safety flags, base hook bytes, stub slots, memory
ranges and per-module logging dependencies before changing the base image. It
refuses safe AF images that still contain active .eye4/GFX100S fourth-window
paths, and refuses unversioned eye models or .logdeps that do not match the
supplied logger. It writes the module PT_LOAD segments, installs the functional
AF/eye hook trampolines, direct BL hooks and fixed patches, and updates the
loader's ffinit CRC32 field.

BSS inside the ffboot image is checked to be zero in the base bytes. BSS above
the image is allowed only for a module whose .zerobss metadata exactly names
that range, because the loader does not zero it and the module must clear it at
initialization. Runtime freedom and hook behaviour are still unvalidated on
X-T4; output is for offline experiments only. Never put an image from this tool
in a camera.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patch_ffboot import (  # noqa: E402
    FFINIT_CRC_OFFSET,
    FFINIT_SIZE_OFFSET,
    FFINIT_SPAN_OFFSET,
    align_up,
    parse_segments,
)

STUB_SLOT_SIZE = 0x40
PUSH_ALL = 0xE92D5FFF      # push {r0-r12, lr}
MRS_APSR = 0xE10F0000      # mrs r0, apsr
PUSH_R0_R1 = 0xE92D0003    # push {r0, r1}
BLX_IP = 0xE12FFF3C        # blx ip
POP_R0_R1 = 0xE8BD0003     # pop {r0, r1}
MSR_APSR = 0xE12CF000      # msr apsr_nzcvqg, r0
POP_ALL = 0xE8BD5FFF       # pop {r0-r12, lr}

LOG_DEPS_MAGIC = 0x53444C47
LOG_DEPS_VERSION = 1
MODULE_META_MAGIC = 0x4D4F444D
MODULE_META_VERSION = 1
AF3_FEATURES_MAGIC = 0x46454154
AF3_FEATURES_VERSION = 1
AF3_FEATURE_EMPTY_RESCUE = 1 << 0
AF3_FEATURE_FOURTH = 1 << 1
AF3_FEATURE_REARM = 1 << 2
GFX100S_FOURTH_ADDRESSES = {
    0x0490705C,  # GFX_EYE_RING
    0x04907058,  # GFX_EYE_CURSOR
    0x0490F944,  # GFX_EYE_BEGIN
    0x0490F948,  # GFX_EYE_END
    0x0490F938,  # GFX_AF3_REQUEST_ID
}
SELFZERO_MAGIC = 0x5A45524F
SELFZERO_VERSION = 1

REQUIRED_TRAMPOLINE_HOOKS = {
    "phase", "observe", "filter", "map_eye_descriptor", "map_face",
    "cancelled", "complete", "accept", "prepare", "eye_missing_retry",
}
REQUIRED_DIRECT_BL_HOOKS = {
    "init", "box", "timer_create", "timer_cancel_a", "timer_cancel_b",
    "timer_cancel_c", "eye_resample", "eye_select", "eye_result",
}
REQUIRED_FIXED_PATCHES = {"eye_window_count"}


class BuildError(RuntimeError):
    pass


def as_int(value, field: str) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(value, 0)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"{field}: invalid integer {value!r}") from exc


def _hex_bytes(hook: dict, field: str, length: int | None = None) -> bytes:
    value = hook.get(field)
    if not isinstance(value, str):
        raise BuildError(f"{hook.get('name', '?')}.{field}: expected hex string")
    try:
        raw = bytes.fromhex(value)
    except ValueError as exc:
        raise BuildError(f"{hook.get('name', '?')}.{field}: invalid hex") from exc
    if length is not None and len(raw) != length:
        raise BuildError(f"{hook.get('name', '?')}.{field}: expected {length} bytes")
    return raw


def elf_sections(data: bytes) -> list[dict]:
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise BuildError("expected a 32-bit little-endian ELF")
    shoff = struct.unpack_from("<I", data, 0x20)[0]
    shentsize = struct.unpack_from("<H", data, 0x2E)[0]
    shnum = struct.unpack_from("<H", data, 0x30)[0]
    shstrndx = struct.unpack_from("<H", data, 0x32)[0]
    if not shoff or not shnum or shentsize < 40:
        raise BuildError("ELF has an invalid section table")
    if shoff + shnum * shentsize > len(data):
        raise BuildError("ELF section table lies outside the file")
    sections = []
    for index in range(shnum):
        off = shoff + index * shentsize
        fields = struct.unpack_from("<10I", data, off)
        sections.append({
            "name_off": fields[0], "type": fields[1], "flags": fields[2],
            "addr": fields[3], "offset": fields[4], "size": fields[5],
            "link": fields[6], "info": fields[7], "align": fields[8],
            "entsize": fields[9], "name": "",
        })
    if shstrndx >= len(sections):
        raise BuildError("ELF section name table index is invalid")
    strsec = sections[shstrndx]
    if strsec["offset"] + strsec["size"] > len(data):
        raise BuildError("ELF section name table lies outside the file")
    strtab = data[strsec["offset"]:strsec["offset"] + strsec["size"]]
    for section in sections:
        name_off = section["name_off"]
        end = strtab.find(b"\0", name_off)
        if end >= 0:
            section["name"] = strtab[name_off:end].decode("utf-8", "replace")
    return sections


def read_section_bytes(data: bytes, name: str, label: str = "ELF") -> bytes | None:
    for section in elf_sections(data):
        if section["name"] == name:
            if section["offset"] + section["size"] > len(data):
                raise BuildError(f"{label}: section {name} lies outside the file")
            return data[section["offset"]:section["offset"] + section["size"]]
    return None


def read_section(path: Path, name: str) -> bytes | None:
    return read_section_bytes(path.read_bytes(), name, path.name)


def load_symbols_bytes(data: bytes, label: str = "ELF") -> dict[str, int]:
    """Return unique defined global/weak function symbols from an ARM ELF snapshot."""
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise BuildError("expected a 32-bit little-endian ELF")
    e_type = struct.unpack_from("<H", data, 0x10)[0]
    e_machine = struct.unpack_from("<H", data, 0x12)[0]
    if e_type != 2:
        raise BuildError("expected an ET_EXEC ELF (not a relocatable object)")
    if e_machine != 40:
        raise BuildError("expected an EM_ARM ELF")
    sections = elf_sections(data)
    symbols: dict[str, int] = {}
    for section in sections:
        if section["type"] != 2:  # SHT_SYMTAB
            continue
        if section["link"] >= len(sections):
            raise BuildError("ELF symbol string table index is invalid")
        strings = sections[section["link"]]
        if strings["offset"] + strings["size"] > len(data):
            raise BuildError("ELF symbol string table lies outside the file")
        if section["offset"] + section["size"] > len(data):
            raise BuildError("ELF symbol table lies outside the file")
        strtab = data[strings["offset"]:strings["offset"] + strings["size"]]
        entsize = section["entsize"] or 16
        if entsize < 16 or section["size"] % entsize:
            raise BuildError("ELF symbol table has an invalid entry size")
        for off in range(section["offset"], section["offset"] + section["size"], entsize):
            st_name, st_value, _st_size, st_info, _st_other, st_shndx = \
                struct.unpack_from("<IIIBBH", data, off)
            if st_shndx == 0 or st_name == 0:
                continue
            bind = st_info >> 4
            typ = st_info & 0xF
            if typ != 2 or bind not in (1, 2):  # STT_FUNC, global/weak
                continue
            end = strtab.find(b"\0", st_name)
            if end < 0:
                raise BuildError("ELF symbol name is not terminated")
            name = strtab[st_name:end].decode("utf-8", "replace")
            if not name:
                continue
            previous = symbols.get(name)
            if previous is not None and previous != st_value:
                raise BuildError(
                    f"{label}: duplicate global symbol {name} at "
                    f"{previous:#x} and {st_value:#x}"
                )
            symbols[name] = st_value
    return symbols


def load_symbols(path: Path) -> dict[str, int]:
    return load_symbols_bytes(path.read_bytes(), path.name)


def parse_modulemeta(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .modulemeta section must be 16 bytes")
    magic, version, logging, log_interface = struct.unpack("<4I", raw)
    if magic != MODULE_META_MAGIC or version != MODULE_META_VERSION:
        raise BuildError("ELF .modulemeta section has an unsupported magic/version")
    if logging not in (0, 1):
        raise BuildError("ELF .modulemeta logging flag must be 0 or 1")
    if logging and log_interface != LOG_DEPS_VERSION:
        raise BuildError("ELF .modulemeta log interface version is unsupported")
    if not logging and log_interface != 0:
        raise BuildError("non-logging ELF .modulemeta log interface must be zero")
    return {
        "version": version,
        "logging": logging,
        "log_interface": log_interface,
    }


def parse_logdeps(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .logdeps section must be 16 bytes")
    magic, version, init_addr, emit_addr = struct.unpack("<4I", raw)
    if magic != LOG_DEPS_MAGIC or version != LOG_DEPS_VERSION:
        raise BuildError("ELF .logdeps section has an unsupported magic/version")
    if not init_addr or not emit_addr:
        raise BuildError("ELF .logdeps section has empty logger entry addresses")
    return {"init": init_addr, "emit": emit_addr}


def parse_features(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .af3features section must be 16 bytes")
    magic, version, flags, reserved = struct.unpack("<4I", raw)
    if magic != AF3_FEATURES_MAGIC or version != AF3_FEATURES_VERSION:
        raise BuildError("ELF .af3features section has an unsupported magic/version")
    if flags & ~(AF3_FEATURE_EMPTY_RESCUE | AF3_FEATURE_FOURTH | AF3_FEATURE_REARM):
        raise BuildError(f"ELF .af3features has unknown flags {flags:#x}")
    if reserved:
        raise BuildError("ELF .af3features reserved field must be zero")
    return {
        "version": version,
        "flags": flags,
        "empty_rescue": bool(flags & AF3_FEATURE_EMPTY_RESCUE),
        "fourth": bool(flags & AF3_FEATURE_FOURTH),
        "rearm": bool(flags & AF3_FEATURE_REARM),
    }


def parse_zerobss(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .zerobss section must be 16 bytes")
    magic, version, start, end = struct.unpack("<4I", raw)
    if magic != SELFZERO_MAGIC or version != SELFZERO_VERSION:
        raise BuildError("ELF .zerobss section has an unsupported magic/version")
    if not start or end <= start or end > 0x100000000:
        raise BuildError("ELF .zerobss section has an invalid range")
    return {"start": start, "end": end}


def segment_is_selfzeroed(module: dict, segment: dict) -> bool:
    meta = module.get("zerobss")
    return (
        meta is not None
        and segment["filesz"] == 0
        and segment["memsz"] > 0
        and segment["address"] == meta["start"]
        and segment["address"] + segment["memsz"] == meta["end"]
    )


def load_modules(items: list[tuple[str, Path]]) -> tuple[dict[str, int], list[dict], list[dict]]:
    """Load several module ELFs, merging symbols and keeping per-module metadata."""
    symbols: dict[str, int] = {}
    segments: list[dict] = []
    modules: list[dict] = []
    for role, path in items:
        if not path.exists():
            raise BuildError(f"{role}: ELF not found: {path}")
        # One immutable byte snapshot per module: symbols, loadable segments,
        # ABI metadata and the reported hash must all describe the same file.
        data = path.read_bytes()
        syms = load_symbols_bytes(data, path.name)
        for name, value in syms.items():
            previous = symbols.get(name)
            if previous is not None and previous != value:
                raise BuildError(
                    f"symbol {name} is defined at conflicting addresses "
                    f"{previous:#x} and {value:#x}"
                )
            symbols[name] = value
        try:
            segs = parse_segments(data)
        except ValueError as exc:
            raise BuildError(f"{path.name}: {exc}") from exc
        for seg in segs:
            if seg["filesz"] > seg["memsz"]:
                raise BuildError(f"{path.name}: PT_LOAD filesz exceeds memsz")
            if seg["filesz"] and (seg["flags"] & 2):
                raise BuildError(
                    f"{role}: writable initialized segment at {seg['address']:#x} "
                    "is not allowed; move mutable state to BSS"
                )
            if seg["paddr"] and seg["vaddr"] and seg["paddr"] != seg["vaddr"]:
                raise BuildError(
                    f"{path.name}: PT_LOAD paddr {seg['paddr']:#x} != "
                    f"vaddr {seg['vaddr']:#x}"
                )
            if seg["address"] != (seg["paddr"] or seg["vaddr"]):
                raise BuildError(f"{path.name}: inconsistent PT_LOAD address")
        raw_logdeps = read_section_bytes(data, ".logdeps", path.name)
        logdeps = parse_logdeps(raw_logdeps) if raw_logdeps is not None else None
        raw_meta = read_section_bytes(data, ".modulemeta", path.name)
        modulemeta = parse_modulemeta(raw_meta) if raw_meta is not None else None
        raw_zerobss = read_section_bytes(data, ".zerobss", path.name)
        zerobss = parse_zerobss(raw_zerobss) if raw_zerobss is not None else None
        raw_features = read_section_bytes(data, ".af3features", path.name)
        features = parse_features(raw_features) if raw_features is not None else None
        eye4 = read_section_bytes(data, ".eye4", path.name)
        segments.extend(segs)
        modules.append({
            "role": role,
            "path": str(path),
            "sha256": hashlib.sha256(data).hexdigest(),
            "segments": segs,
            "symbols": syms,
            "logdeps": logdeps,
            "modulemeta": modulemeta,
            "zerobss": zerobss,
            "features": features,
            "eye4_bytes": len(eye4) if eye4 is not None else 0,
        })
    return symbols, segments, modules


def _owner(modules: list[dict], name: str) -> tuple[dict, int] | None:
    for module in modules:
        if name in module["symbols"]:
            return module, module["symbols"][name]
    return None


def _in_exec_segment(module: dict, value: int) -> bool:
    for segment in module["segments"]:
        if (segment["filesz"] > 0 and (segment["flags"] & 1)
                and segment["address"] <= value < segment["address"] + segment["filesz"]):
            return True
    return False


def scan_high_addresses(module: dict) -> list[int]:
    """Conservatively scan executable segments for the five GFX100S addresses."""
    found: set[int] = set()
    for segment in module["segments"]:
        if not segment["filesz"] or not (segment["flags"] & 1):
            continue
        data = segment["payload"]
        lows: dict[int, int] = {}
        for off in range(0, len(data) - 3, 4):
            word = struct.unpack_from("<I", data, off)[0]
            if word in GFX100S_FOURTH_ADDRESSES:
                found.add(word)
            if (word >> 28) == 0xF:
                continue
            if (word & 0x0FF00000) == 0x03000000:  # movw
                reg = (word >> 12) & 0xF
                lows[reg] = ((word >> 4) & 0xF000) | (word & 0xFFF)
            elif (word & 0x0FF00000) == 0x03400000:  # movt
                reg = (word >> 12) & 0xF
                if reg in lows:
                    value = (((word >> 4) & 0xF000) | (word & 0xFFF)) << 16 | lows[reg]
                    if value in GFX100S_FOURTH_ADDRESSES:
                        found.add(value)
    return sorted(found)


def validate_af_features(modules: list[dict], allow_experimental_fourth: bool = False) -> dict:
    af_modules = [m for m in modules if m["role"] == "af"]
    if len(af_modules) != 1:
        raise BuildError("expected exactly one AF module")
    af = af_modules[0]
    features = af.get("features")
    if features is None:
        raise BuildError(
            "AF ELF lacks .af3features; rebuild it with the current build scripts "
            "(refusing an unversioned/old AF ELF)"
        )
    if features["fourth"] and not allow_experimental_fourth:
        raise BuildError(
            "AF ELF enables experimental GFX_AF3_FOURTH; pass "
            "--allow-experimental-fourth only for a deliberate experimental build"
        )
    has_eye_result = "gfx_af3_native_eye_result" in af["symbols"]
    wants_eye_result = features["empty_rescue"] or features["fourth"]
    if wants_eye_result != has_eye_result:
        raise BuildError(
            "AF .af3features disagrees with gfx_af3_native_eye_result presence "
            f"(features={features['flags']:#x}, symbol={'present' if has_eye_result else 'absent'})"
        )
    if not features["fourth"]:
        if af.get("eye4_bytes", 0):
            raise BuildError(
                "AF ELF without the GFX_AF3_FOURTH feature contains active .eye4 code"
            )
        if "gfx_af3_native_fourth" in af["symbols"]:
            raise BuildError(
                "AF ELF without the GFX_AF3_FOURTH feature defines gfx_af3_native_fourth"
            )
        high_addresses = scan_high_addresses(af)
        if high_addresses:
            raise BuildError(
                "safe AF ELF contains GFX100S fourth-window high addresses: "
                + ", ".join(f"{value:#x}" for value in high_addresses)
            )
    elif not af.get("eye4_bytes", 0):
        raise BuildError(
            "AF ELF declares the GFX_AF3_FOURTH feature but has no .eye4 code"
        )
    return features


def validate_log_dependencies(modules: list[dict],
                              allow_experimental_fourth: bool = False) -> dict | None:
    af_modules = [m for m in modules if m["role"] == "af"]
    if len(af_modules) != 1:
        raise BuildError("expected exactly one AF module")
    af = af_modules[0]
    validate_af_features(modules, allow_experimental_fourth)
    for module in modules:
        if module.get("modulemeta") is None:
            raise BuildError(
                f"{module['role']} ELF lacks .modulemeta; rebuild it with the current "
                "build scripts (refusing an unversioned/old ELF)"
            )
    meta = af["modulemeta"]
    logger_modules = [m for m in modules if m["role"] == "logger"]
    if len(logger_modules) > 1:
        raise BuildError("multiple logger modules were supplied")
    if logger_modules:
        logger = logger_modules[0]
        if logger["modulemeta"]["logging"] != 0:
            raise BuildError("logger ELF must not declare itself a logging client")
        if logger.get("logdeps") is not None:
            raise BuildError("logger ELF unexpectedly contains .logdeps")
    logging_modules = [m for m in modules
                       if m["role"] != "logger" and m["modulemeta"]["logging"] == 1]
    for module in modules:
        if module["role"] == "logger":
            continue
        if module["modulemeta"]["logging"] == 0 and module.get("logdeps") is not None:
            raise BuildError(
                f"non-logging {module['role']} ELF unexpectedly contains .logdeps"
            )
        if module["modulemeta"]["logging"] == 1 and module.get("logdeps") is None:
            raise BuildError(
                f"logging {module['role']} ELF is missing its .logdeps section"
            )
    if meta["logging"] == 0:
        if af.get("logdeps") is not None:
            raise BuildError("non-logging AF ELF unexpectedly contains .logdeps")
        if logger_modules:
            raise BuildError(
                "--logger-elf was supplied but the AF ELF is not a logging build"
            )
        if logging_modules:
            roles = ", ".join(m["role"] for m in logging_modules)
            raise BuildError(
                f"logging eye module(s) ({roles}) require a logging AF module "
                "and --logger-elf"
            )
        return None
    if not logger_modules:
        raise BuildError(
            "logging AF ELF requires --logger-elf; refusing to create an image "
            "that calls an uninstalled logger"
        )
    logger = logger_modules[0]
    for module in logging_modules:
        deps = module["logdeps"]
        for name, expected in (("gfx_sd_log_init", deps["init"]),
                               ("gfx_sd_log_emit", deps["emit"])):
            actual = logger["symbols"].get(name)
            if actual != expected:
                raise BuildError(
                    f"logger mismatch: {module['role']} expects {name} at {expected:#x}, "
                    f"supplied logger has {actual if actual is not None else 'no symbol'}"
                )
            if not _in_exec_segment(logger, actual):
                raise BuildError(f"logger {name} at {actual:#x} is not in executable code")
    return af["logdeps"]


def validate_manifest(manifest: dict) -> None:
    if manifest.get("schema") != 1:
        raise BuildError("unsupported hook manifest schema")
    lists = {}
    for key in ("trampoline_hooks", "direct_bl_hooks", "fixed_patches"):
        value = manifest.get(key)
        if not isinstance(value, list):
            raise BuildError(f"manifest {key} must be a list")
        lists[key] = value
        names = [h.get("name") for h in value if isinstance(h, dict)]
        if len(names) != len(value) or not all(isinstance(n, str) and n for n in names):
            raise BuildError(f"manifest {key} has missing/invalid hook names")
        if len(set(names)) != len(names):
            raise BuildError(f"manifest {key} has duplicate hook names")
    required = {
        "trampoline_hooks": REQUIRED_TRAMPOLINE_HOOKS,
        "direct_bl_hooks": REQUIRED_DIRECT_BL_HOOKS,
        "fixed_patches": REQUIRED_FIXED_PATCHES,
    }
    for key, required_names in required.items():
        missing = required_names - {h["name"] for h in lists[key]}
        if missing:
            raise BuildError(f"manifest {key} is missing required hooks: {sorted(missing)}")
    for hook in lists["trampoline_hooks"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site", "stub", "target"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        if gfx_site & 3 or xt4_site & 3 or stub & 3:
            raise BuildError(f"{name}: trampoline site/stub must be word aligned")
        _hex_bytes(hook, "stock_bytes", 8)
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        if slot_size <= 0:
            raise BuildError(f"{name}: slot_size must be positive")
        if hook.get("custom") not in (None, "eye_missing_retry"):
            raise BuildError(f"{name}: unsupported custom template {hook.get('custom')!r}")
    for hook in lists["direct_bl_hooks"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site", "target"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if gfx_site & 3 or xt4_site & 3:
            raise BuildError(f"{name}: direct BL site must be word aligned")
        optional = hook.get("optional", False)
        if not isinstance(optional, bool):
            raise BuildError(f"{name}: optional must be true or false")
        if optional and name != "eye_result":
            raise BuildError(f"{name}: only the eye_result hook may be optional")
        if name == "eye_result":
            if hook.get("target") != "gfx_af3_native_eye_result":
                raise BuildError(
                    "eye_result hook must target gfx_af3_native_eye_result"
                )
            if not optional:
                raise BuildError(
                    "eye_result hook must stay optional so the default build can skip it"
                )
        _hex_bytes(hook, "stock_bytes", 4)
    for hook in lists["fixed_patches"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if gfx_site & 3 or xt4_site & 3:
            raise BuildError(f"{name}: fixed patch site must be word aligned")
        expected = _hex_bytes(hook, "stock_bytes")
        patched = _hex_bytes(hook, "patched_bytes")
        if not expected or len(expected) != len(patched) or len(expected) > 16:
            raise BuildError(f"{name}: invalid fixed patch byte lengths")


def validate_symbol_targets(modules: list[dict], manifest: dict) -> None:
    for hook in manifest["trampoline_hooks"]:
        owner = _owner(modules, hook["target"])
        if owner is None:
            raise BuildError(
                f"{hook['name']}: target symbol {hook['target']} is not in the ELF"
            )
        module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
        if not _in_exec_segment(module, value):
            raise BuildError(
                f"{hook['name']}: target {hook['target']} at {value:#x} is not in "
                f"an executable file-backed segment of module {module['role']}"
            )
    for hook in manifest["direct_bl_hooks"]:
        owner = _owner(modules, hook["target"])
        if owner is None:
            if hook.get("optional"):
                continue
            raise BuildError(
                f"{hook['name']}: target symbol {hook['target']} is not in the ELF"
            )
        module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
        if not _in_exec_segment(module, value):
            raise BuildError(
                f"{hook['name']}: target {hook['target']} at {value:#x} is not in "
                f"an executable file-backed segment of module {module['role']}"
            )


def encode_arm_branch(condition: int, link: int, source: int, target: int) -> int:
    offset = target - (source + 8)
    if offset & 3:
        raise BuildError(f"branch target {target:#x} is not word aligned")
    imm = offset >> 2
    if not (-0x800000 <= imm <= 0x7FFFFF):
        raise BuildError(f"branch {source:#x} -> {target:#x} is out of range")
    return ((condition & 0xF) << 28) | 0x0A000000 | ((link & 1) << 24) | (imm & 0xFFFFFF)


def encode_branch(source: int, target: int) -> int:
    return encode_arm_branch(0xE, 0, source, target)


def encode_bl(source: int, target: int) -> int:
    return encode_arm_branch(0xE, 1, source, target)


def decode_branch_target(address: int, word: int) -> int:
    imm = word & 0xFFFFFF
    if imm & 0x800000:
        imm -= 0x1000000
    return address + 8 + (imm << 2)


def relocate_displaced_instruction(word: int, original_address: int,
                                   new_address: int) -> int:
    """Relocate ARM B/BL and reject unsupported PC-relative instructions."""
    if (word & 0x0E000000) == 0x0A000000:
        condition = (word >> 28) & 0xF
        link = (word >> 24) & 1
        if condition == 0xF:
            raise BuildError("unsupported unconditional/BLX branch in displaced instructions")
        target = decode_branch_target(original_address, word)
        return encode_arm_branch(condition, link, new_address, target)
    if (word & 0x0E000000) == 0x0C000000:
        raise BuildError("coprocessor/VFP instruction in displaced instructions is not supported")
    if (word & 0x0E000000) == 0x04000000:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        if rn == 0xF or rd == 0xF:
            raise BuildError("PC-relative load/store in displaced instructions is not supported")
    if (word & 0x0E000000) == 0x06000000:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        if rn == 0xF or rd == 0xF or (word & 0xF) == 0xF:
            raise BuildError("PC-relative register load/store in displaced instructions is not supported")
    if (word & 0x0C000000) == 0:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        uses_pc_rm = ((word >> 25) & 1) == 0 and (word & 0xF) == 0xF
        if rn == 0xF or rd == 0xF or uses_pc_rm:
            raise BuildError("PC-relative data-processing instruction in displaced instructions is not supported")
    if (word & 0x0FFFFFF0) in (0x012FFF10, 0x012FFF30) and (word & 0xF) == 0xF:
        raise BuildError("BX/BLX with PC in displaced instructions is not supported")
    return word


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
                          displaced_site: int,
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
    original_words = struct.unpack("<II", displaced)
    relocated_words = [
        relocate_displaced_instruction(
            word, displaced_site + index * 4, stub + (wrapper_insns + index) * 4
        )
        for index, word in enumerate(original_words)
    ]
    words.extend(relocated_words)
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
        "displaced_bytes": struct.pack("<II", *relocated_words).hex(),
    }


def protected_ranges(manifest: dict) -> list[tuple[int, int, str]]:
    ranges = []
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        ranges.append((site, site + 8, f"trampoline site {name}"))
        ranges.append((stub, stub + slot_size, f"stub slot {name}"))
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        ranges.append((site, site + 4, f"direct BL site {name}"))
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        size = len(_hex_bytes(hook, "stock_bytes"))
        ranges.append((site, site + size, f"fixed patch {name}"))
    return ranges


def check_protected_ranges(ranges: list[tuple[int, int, str]], image_len: int) -> None:
    for start, end, label in ranges:
        if start < 0 or end > image_len or start >= end:
            raise BuildError(f"{label}: range {start:#x}..{end:#x} is outside ffboot")
    for index, (start, end, label) in enumerate(ranges):
        for other_start, other_end, other_label in ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise BuildError(
                    f"protected ranges overlap: {label} {start:#x}..{end:#x} and "
                    f"{other_label} {other_start:#x}..{other_end:#x}"
                )


def validate_base_hooks(image: bytes | bytearray, manifest: dict) -> None:
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        expected = _hex_bytes(hook, "stock_bytes", 8)
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        if any(image[stub:stub + slot_size]):
            raise BuildError(f"{name}: stub slot {stub:#x} is not empty")
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes", 4)
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + len(expected)])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )


def install_hooks(image: bytearray, symbols: dict[str, int], manifest: dict) -> dict:
    """Patch a bytearray in place; raises BuildError before any bad input."""
    report = {
        "trampoline_hooks": [],
        "direct_bl_hooks": [],
        "fixed_patches": [],
        "skipped_hooks": [],
    }
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        target_name = hook["target"]
        target = symbols.get(target_name)
        if target is None:
            raise BuildError(f"{name}: target symbol {target_name} is not in the ELF")
        expected = _hex_bytes(hook, "stock_bytes", 8)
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
            displaced_site=site, custom=hook.get("custom"), slot_size=slot_size
        )
        image[stub:stub + len(payload)] = payload
        site_payload = struct.pack("<II", 0xE51FF004, stub)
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
            "displaced_bytes": layout["displaced_bytes"],
            "site_bytes": site_payload.hex(),
        })
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        target_name = hook["target"]
        expected = _hex_bytes(hook, "stock_bytes", 4)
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
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        patched = _hex_bytes(hook, "patched_bytes")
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
    zero_ranges = []
    for segment in segments:
        address = segment["address"]
        filesz = segment["filesz"]
        memsz = segment["memsz"]
        if address < 0 or filesz < 0 or memsz < filesz:
            raise BuildError(f"invalid PT_LOAD range at {address:#x}")
        if address + memsz > len(image):
            raise BuildError(
                f"module range {address:#x}..{address + memsz:#x} lies outside base "
                f"ffboot (0..{len(image):#x})"
            )
        if filesz:
            old = bytes(image[address:address + filesz])
            if old != segment["payload"] and any(old) and not force:
                raise BuildError(
                    f"refusing to overwrite non-zero bytes at {address:#x} (use --force)"
                )
            image[address:address + filesz] = segment["payload"]
            wrote.append((address, filesz))
        if memsz > filesz:
            zero_ranges.append((address + filesz, memsz - filesz))
    return wrote, zero_ranges


def same_path(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return a.samefile(b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def diff_regions(before: bytes | bytearray, after: bytes | bytearray) -> list[dict]:
    if len(before) != len(after):
        raise BuildError("cannot diff buffers of different lengths")
    regions = []
    index = 0
    while index < len(before):
        if before[index] == after[index]:
            index += 1
            continue
        start = index
        while index < len(before) and before[index] != after[index]:
            index += 1
        regions.append({
            "address": f"{start:#x}",
            "length": index - start,
            "orig": bytes(before[start:index]).hex(),
            "new": bytes(after[start:index]).hex(),
        })
    return regions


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
    parser.add_argument("--allow-experimental-fourth", action="store_true",
                        help="explicitly allow an experimental GFX_AF3_FOURTH AF ELF; "
                             "refused by default so a safe image cannot silently carry it")
    args = parser.parse_args(argv)

    input_paths = [args.ffboot, args.ffinit, args.elf, args.eye_flow_elf,
                   args.eye_window36_elf, args.hooks]
    if args.logger_elf is not None:
        input_paths.append(args.logger_elf)
    output_paths = [args.output / "ffboot.bin", args.output / "ffinit.bin",
                    args.output / "build-report.json"]
    for output_path in output_paths:
        for input_path in input_paths:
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

    manifest_bytes = args.hooks.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    validate_manifest(manifest)
    protected = protected_ranges(manifest)
    check_protected_ranges(protected, len(base_boot))
    validate_base_hooks(base_boot, manifest)

    module_items = [
        ("af", args.elf),
        ("eye_flow", args.eye_flow_elf),
        ("eye_window36", args.eye_window36_elf),
    ]
    if args.logger_elf is not None:
        module_items.append(("logger", args.logger_elf))
    symbols, segments, modules = load_modules(module_items)
    logdeps = validate_log_dependencies(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    af_features = validate_af_features(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    af_module = next(module for module in modules if module["role"] == "af")
    validate_symbol_targets(modules, manifest)

    all_ranges = []
    file_ranges = []
    outside_bss = []
    for module in modules:
        for segment in module["segments"]:
            address = segment["address"]
            filesz = segment["filesz"]
            memsz = segment["memsz"]
            if filesz > memsz:
                raise BuildError(f"{module['role']}: filesz exceeds memsz")
            outside = address + memsz > len(base_boot)
            if address < 0 or outside:
                if outside and segment_is_selfzeroed(module, segment):
                    pass
                else:
                    raise BuildError(
                        f"{module['role']} segment {address:#x}..{address + memsz:#x} "
                        f"lies outside base ffboot (0..{len(base_boot):#x}) and has no "
                        "matching .zerobss declaration"
                    )
            if outside and filesz:
                raise BuildError(
                    f"{module['role']} file bytes at {address:#x} lie outside "
                    "the ffboot image"
                )
            if memsz:
                all_ranges.append((address, address + memsz, module["role"]))
            if filesz:
                file_ranges.append((address, address + filesz, module["role"]))
            if memsz > filesz:
                zero_start = address + filesz
                if zero_start >= len(base_boot):
                    outside_bss.append((zero_start, memsz - filesz, module["role"]))
    for index, (start, end, role) in enumerate(all_ranges):
        for other_start, other_end, other_role in all_ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise BuildError(
                    f"module {role} range {start:#x}..{end:#x} overlaps "
                    f"{other_role} range {other_start:#x}..{other_end:#x}"
                )
        for protected_start, protected_end, label in protected:
            if start < protected_end and protected_start < end:
                raise BuildError(
                    f"module {role} range {start:#x}..{end:#x} overlaps {label} "
                    f"{protected_start:#x}..{protected_end:#x}"
                )

    image = bytearray(base_boot)
    inside_segments = [
        segment for segment in segments
        if segment["address"] + segment["memsz"] <= len(image)
    ]
    wrote, zero_from_apply = apply_elf_segments(image, inside_segments, args.force)
    bss_notes = []
    for start, length in zero_from_apply:
        end = start + length
        if any(image[start:end]):
            raise BuildError(
                f"module zero-init range {start:#x}..{end:#x} is not zero in the base image"
            )
        bss_notes.append(
            f"BSS {start:#x}..{end:#x} ({length:#x} bytes) is inside ffboot image "
            "and the base bytes are zero; runtime freedom is still unverified"
        )
    for start, length, role in outside_bss:
        bss_notes.append(
            f"BSS {start:#x}..{start + length:#x} ({length:#x} bytes) is outside "
            f"the ffboot image; {role} clears it at initialization and its "
            ".zerobss metadata matches this range; runtime freedom is still unverified"
        )
    if len(image) != len(base_boot):
        raise SystemExit("internal error: image size changed")
    hook_report = install_hooks(image, symbols, manifest)
    wants_eye_result = af_features["empty_rescue"] or af_features["fourth"]
    eye_result_installed = any(
        hook["name"] == "eye_result" for hook in hook_report["direct_bl_hooks"])
    eye_result_owner = _owner(modules, "gfx_af3_native_eye_result")
    if eye_result_owner is not None and eye_result_owner[0] is not af_module:
        raise BuildError(
            "gfx_af3_native_eye_result is defined outside the AF module"
        )
    if wants_eye_result != eye_result_installed:
        raise BuildError(
            "AF .af3features eye_result requirement disagrees with installed hooks "
            f"(required={wants_eye_result}, installed={eye_result_installed})"
        )
    new_crc = zlib.crc32(image) & 0xFFFFFFFF
    new_init = bytearray(base_init)
    struct.pack_into("<I", new_init, FFINIT_CRC_OFFSET, new_crc)
    rollback = {
        "schema": 1,
        "base_ffboot_sha256": hashlib.sha256(base_boot).hexdigest(),
        "base_ffinit_sha256": hashlib.sha256(base_init).hexdigest(),
        "ffboot": diff_regions(base_boot, image),
        "ffinit": diff_regions(base_init, new_init),
    }
    rollback_text = json.dumps(rollback, ensure_ascii=False, indent=2) + "\n"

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
                    {"address": f"{s['address'] + s['filesz']:#x}",
                     "size": f"{s['memsz'] - s['filesz']:#x}",
                     "runtime_zeroed": s["address"] + s["memsz"] > len(base_boot)}
                    for s in module["segments"] if s["memsz"] > s["filesz"]
                ],
                "logdeps": module["logdeps"],
                "modulemeta": module["modulemeta"],
                "features": module["features"],
                "zerobss": module["zerobss"],
            }
            for module in modules
        ],
        "hooks": {
            "path": str(args.hooks),
            "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "baseline": manifest.get("gfx_baseline"),
        },
        "logging_dependencies": logdeps,
        "af_features": af_features,
        "applied": hook_report,
        "bss_warnings": [],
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
            "rollback.json": {
                "bytes": len(rollback_text.encode("utf-8")),
                "sha256": hashlib.sha256(rollback_text.encode("utf-8")).hexdigest(),
            },
        },
        "warning": "Offline experimental output only: BSS placement and hook behaviour "
                   "are not verified on X-T4; do not place this card in a camera.",
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".xt4-build-", dir=str(args.output.parent)))
    try:
        (staging / "ffboot.bin").write_bytes(image)
        (staging / "ffinit.bin").write_bytes(new_init)
        (staging / "rollback.json").write_text(rollback_text, "utf-8")
        (staging / "build-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        os.replace(staging, args.output)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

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
