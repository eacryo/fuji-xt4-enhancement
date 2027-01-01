#!/usr/bin/env python3
"""Offline self-test for the X-T4 AF hook installer.

Builds a synthetic stock image in memory, installs the hooks through
tools/build_xt4_image.py, checks every reference with Capstone, and runs each
trampoline in Unicorn.  Besides argument setup, register/APSR restoration and
the return to the displaced-instruction boundary, the non-`cancelled` hooks are
executed through their relocated tail to the continuation address, and any
original BL in the displaced pair must reach its original destination.
"""
from __future__ import annotations

import argparse
import copy
import json
import struct
import sys
from collections import Counter
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN, Cs
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_CPSR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_R11,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import (  # noqa: E402
    BuildError,
    STUB_SLOT_SIZE,
    apply_elf_segments,
    as_int,
    install_hooks,
    load_modules,
    parse_zerobss,
    relocate_displaced_instruction,
    segment_is_selfzeroed,
    validate_af_features,
    validate_log_dependencies,
    validate_manifest,
    validate_symbol_targets,
)
from patch_ffboot import check_zero_tail  # noqa: E402

REG_IDS = {
    "r0": UC_ARM_REG_R0, "r1": UC_ARM_REG_R1, "r2": UC_ARM_REG_R2,
    "r3": UC_ARM_REG_R3, "r4": UC_ARM_REG_R4, "r5": UC_ARM_REG_R5,
    "r6": UC_ARM_REG_R6, "r7": UC_ARM_REG_R7, "r8": UC_ARM_REG_R8,
    "r9": UC_ARM_REG_R9, "r10": UC_ARM_REG_R10, "r11": UC_ARM_REG_R11,
    "r12": UC_ARM_REG_R12, "sp": UC_ARM_REG_SP, "lr": UC_ARM_REG_LR,
}
ALL_REGS = [
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_R12,
]


def fail(message: str) -> None:
    raise SystemExit(f"verify_xt4_hooks: FAIL: {message}")


def expect_error(fn, label: str) -> None:
    try:
        fn()
    except (BuildError, ValueError):
        return
    fail(f"{label}: expected BuildError was not raised")


def decode_arm_branch(address: int, word: int):
    if (word & 0x0E000000) != 0x0A000000:
        return None
    imm = word & 0xFFFFFF
    if imm & 0x800000:
        imm -= 0x1000000
    return address + 8 + (imm << 2), (word >> 28) & 0xF, (word >> 24) & 1


def encode_arm_branch(condition: int, link: int, address: int, target: int) -> int:
    offset = target - (address + 8)
    if offset & 3:
        fail(f"branch target {target:#x} is not word aligned")
    imm = offset >> 2
    if not (-0x800000 <= imm <= 0x7FFFFF):
        fail(f"branch {address:#x} -> {target:#x} is out of range")
    return ((condition & 0xF) << 28) | 0x0A000000 | ((link & 1) << 24) | (imm & 0xFFFFFF)


def expected_relocated_tail(stock: bytes, site: int, new_address: int) -> bytes:
    words = struct.unpack("<II", stock)
    relocated = []
    for index, word in enumerate(words):
        decoded = decode_arm_branch(site + index * 4, word)
        if decoded is None:
            relocated.append(word)
        else:
            target, condition, link = decoded
            relocated.append(encode_arm_branch(condition, link, new_address + index * 4, target))
    return struct.pack("<II", *relocated)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, default=ROOT / "build" / "af3.elf")
    parser.add_argument("--eye-flow-elf", type=Path, default=ROOT / "build" / "eye_flow.elf")
    parser.add_argument("--eye-window36-elf", type=Path,
                        default=ROOT / "build" / "eye_window36.elf")
    parser.add_argument("--lut-elf", type=Path, default=ROOT / "build" / "lut.elf",
                        help="Phase 1 SD-card LUT loader ELF (fixed A:\\LUT.CUB path)")
    parser.add_argument("--logger-elf", type=Path, default=None)
    parser.add_argument("--expect-af3-flags", type=lambda value: int(value, 0), default=None,
                        help="require an exact AF feature mask (e.g. 4 default, 5 safe FULL)")
    parser.add_argument("--allow-experimental-fourth", action="store_true",
                        help="explicitly allow an experimental GFX_AF3_FOURTH ELF")
    args = parser.parse_args(argv)

    manifest_path = ROOT / "configs" / "xt4-2.12-hooks.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    validate_manifest(manifest)
    module_items = [
        ("af", args.elf),
        ("eye_flow", args.eye_flow_elf),
        ("eye_window36", args.eye_window36_elf),
        ("lut", args.lut_elf),
    ]
    if args.logger_elf is not None:
        module_items.append(("logger", args.logger_elf))
    symbols, _segments, modules = load_modules(module_items)
    af_module = next(module for module in modules if module["role"] == "af")
    if not any(segment_is_selfzeroed(af_module, segment)
               for segment in af_module["segments"]):
        fail("AF BSS outside ffboot lacks matching .zerobss metadata")
    logger_module = next((module for module in modules if module["role"] == "logger"), None)
    if logger_module is not None and not any(
        segment_is_selfzeroed(logger_module, segment)
        for segment in logger_module["segments"]
    ):
        fail("logger BSS outside ffboot lacks matching .zerobss metadata")
    validate_symbol_targets(modules, manifest)
    start_deps = validate_log_dependencies(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    af_features = validate_af_features(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    if args.expect_af3_flags is not None and af_features["flags"] != args.expect_af3_flags:
        fail(f"AF features are 0x{af_features['flags']:08x}, expected "
             f"0x{args.expect_af3_flags:08x}")
    if args.logger_elf is not None and start_deps is None:
        fail("logging variant did not declare logging dependencies")
    if args.logger_elf is None and start_deps is not None:
        fail("non-logging variant unexpectedly declared logging dependencies")

    tramps = manifest["trampoline_hooks"]
    directs = manifest["direct_bl_hooks"]
    fixed = manifest["fixed_patches"]
    max_addr = max(
        [as_int(h["xt4_site"], "xt4_site") + 8 for h in tramps]
        + [as_int(h["xt4_site"], "xt4_site") + 4 for h in directs]
        + [as_int(h["xt4_site"], "xt4_site") + len(bytes.fromhex(h["patched_bytes"]))
           for h in fixed]
        + [as_int(h["xt4_site"], "xt4_site") + 4
           for h in manifest.get("symbol_patches", [])]
        + [as_int(h["stub"], "stub")
           + as_int(h.get("slot_size", STUB_SLOT_SIZE), "slot_size") for h in tramps]
    )
    image = bytearray(max_addr + 0x100)
    for hook in tramps:
        site = as_int(hook["xt4_site"], "xt4_site")
        image[site:site + 8] = bytes.fromhex(hook["stock_bytes"])
    for hook in directs:
        site = as_int(hook["xt4_site"], "xt4_site")
        image[site:site + 4] = bytes.fromhex(hook["stock_bytes"])
    for hook in fixed:
        site = as_int(hook["xt4_site"], "xt4_site")
        data = bytes.fromhex(hook["stock_bytes"])
        image[site:site + len(data)] = data
    for hook in manifest.get("symbol_patches", []):
        site = as_int(hook["xt4_site"], "xt4_site")
        image[site:site + 4] = bytes.fromhex(hook["stock_bytes"])

    report = install_hooks(image, symbols, manifest)
    if len(report["trampoline_hooks"]) != len(tramps):
        fail("not every trampoline hook was installed")
    expected_direct = sum(
        1 for h in directs
        if not (h.get("fixed") and h["target"] not in symbols)
        and (not h.get("optional") or h["target"] in symbols)
    )
    if len(report["direct_bl_hooks"]) != expected_direct:
        fail("unexpected number of direct BL hooks")
    if len(report["fixed_patches"]) != len(fixed):
        fail("not every fixed patch was installed")
    expected_symbol = sum(
        1 for h in manifest.get("symbol_patches", []) if h["target"] in symbols)
    if len(report["symbol_patches"]) != expected_symbol:
        fail("unexpected number of symbol patches installed")
    eye_result_hook = next(h for h in directs if h["name"] == "eye_result")
    if eye_result_hook.get("target") != "gfx_af3_native_eye_result":
        fail("eye_result hook does not target gfx_af3_native_eye_result")
    eye_result_installed = any(
        h["name"] == "eye_result" for h in report["direct_bl_hooks"])
    wants_eye_result = af_features["empty_rescue"] or af_features["fourth"]
    if wants_eye_result != eye_result_installed:
        fail(f"AF feature flags 0x{af_features['flags']:08x} require eye_result="
             f"{wants_eye_result}, but installed={eye_result_installed}")
    if wants_eye_result:
        applied_eye_result = next(
            h for h in report["direct_bl_hooks"] if h["name"] == "eye_result")
        if applied_eye_result["target"] != "gfx_af3_native_eye_result":
            fail("installed eye_result hook has the wrong target")

    md = Cs(CS_ARCH_ARM, CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN)
    md.detail = True
    tramp_by_name = {h["name"]: h for h in tramps}
    for applied in report["trampoline_hooks"]:
        hook = tramp_by_name[applied["name"]]
        site = as_int(applied["xt4_site"], "xt4_site")
        stub = as_int(applied["stub"], "stub")
        target = as_int(applied["target_address"], "target_address")
        site_words = struct.unpack_from("<II", image, site)
        if site_words[0] != 0xE51FF004 or site_words[1] != stub:
            fail(f"{applied['name']}: site trampoline is wrong")
        stub_data = bytes.fromhex(applied["stub_bytes"])
        if bytes(image[stub:stub + len(stub_data)]) != stub_data:
            fail(f"{applied['name']}: stub bytes changed after install")
        wrapper = as_int(applied["wrapper_size"], "wrapper_size")
        literal_addr = as_int(applied["literal_address"], "literal_address")
        if len(stub_data) != wrapper + 8 + 4 + 4:
            fail(f"{applied['name']}: unexpected stub length")
        if struct.unpack_from("<I", image, literal_addr)[0] != target:
            fail(f"{applied['name']}: literal does not point at target")
        stock = bytes.fromhex(hook["stock_bytes"])
        expected_tail = expected_relocated_tail(stock, site, stub + wrapper)
        actual_tail = bytes(image[stub + wrapper:stub + wrapper + 8])
        if actual_tail != expected_tail:
            fail(f"{applied['name']}: displaced instructions are not relocated: "
                 f"{actual_tail.hex()} != {expected_tail.hex()}")
        if bytes.fromhex(applied["displaced_bytes"]) != expected_tail:
            fail(f"{applied['name']}: report displaced_bytes is wrong")
        branch = struct.unpack_from("<I", image, stub + wrapper + 8)[0]
        if (branch >> 24) != 0xEA:
            fail(f"{applied['name']}: tail is not an unconditional branch")
        branch_target = decode_arm_branch(stub + wrapper + 8, branch)[0]
        if branch_target != site + 8:
            fail(f"{applied['name']}: tail branch targets {branch_target:#x}, not {site + 8:#x}")
        ldr_index = as_int(applied["ldr_index"], "ldr_index")
        ldr_addr = stub + ldr_index * 4
        ldr = struct.unpack_from("<I", image, ldr_addr)[0]
        if (ldr & 0xFFFFF000) != 0xE59FC000:
            fail(f"{applied['name']}: ldr ip is not encoded at {ldr_addr:#x}")
        if ldr_addr + 8 + (ldr & 0xFFF) != literal_addr:
            fail(f"{applied['name']}: ldr ip does not address the literal")
        if not list(md.disasm(stub_data[:wrapper], stub)):
            fail(f"{applied['name']}: capstone could not decode the wrapper")

    for applied in report["direct_bl_hooks"]:
        site = as_int(applied["xt4_site"], "xt4_site")
        target = as_int(applied["target_address"], "target_address")
        word = struct.unpack_from("<I", image, site)[0]
        if (word >> 24) != 0xEB:
            fail(f"{applied['name']}: direct hook is not a BL")
        if decode_arm_branch(site, word)[0] != target:
            fail(f"{applied['name']}: BL target is wrong")

    for applied in report["fixed_patches"]:
        site = as_int(applied["xt4_site"], "xt4_site")
        patched = bytes.fromhex(applied["patched_bytes"])
        if bytes(image[site:site + len(patched)]) != patched:
            fail(f"{applied['name']}: fixed patch bytes are wrong")

    # Builder negative tests independent of any real base image.
    broken = copy.deepcopy(manifest)
    broken["trampoline_hooks"] = [h for h in broken["trampoline_hooks"]
                                  if h["name"] != "accept"]
    expect_error(lambda: validate_manifest(broken), "missing required trampoline")
    broken = copy.deepcopy(manifest)
    broken["schema"] = 2
    expect_error(lambda: validate_manifest(broken), "wrong manifest schema")
    expect_error(
        lambda: relocate_displaced_instruction(0xE59F0000, 0x01000000, 0x02000000),
        "PC-relative literal load in displaced tail",
    )
    expect_error(
        lambda: relocate_displaced_instruction(0xE79F0001, 0x01000000, 0x02000000),
        "PC-relative register load with PC base",
    )
    expect_error(
        lambda: relocate_displaced_instruction(0xED9F0B00, 0x1000, 0x2000),
        "VFP PC-relative load in displaced tail",
    )
    expect_error(
        lambda: relocate_displaced_instruction(0xE580F000, 0x1000, 0x2000),
        "PC stored as data in displaced tail",
    )
    crossing = bytearray(0x1000)
    crossing[0xFFF] = 1
    expect_error(lambda: check_zero_tail(crossing, 0xFF0, 0x20),
                 "non-zero cross-boundary zero tail")
    zero_tail_image = bytearray(0x1000)
    if check_zero_tail(zero_tail_image, 0xFF0, 0x20) is not True:
        fail("cross-boundary zero tail was not reported as partially outside")
    broken = copy.deepcopy(manifest)
    for hook in broken["direct_bl_hooks"]:
        if hook["name"] == "init":
            hook["optional"] = True
            hook["target"] = "missing_symbol"
    expect_error(lambda: validate_manifest(broken), "required hook marked optional")
    broken = copy.deepcopy(manifest)
    for hook in broken["direct_bl_hooks"]:
        if hook["name"] == "eye_result":
            hook["target"] = "gfx_af3_native_fourth"
    expect_error(lambda: validate_manifest(broken),
                 "eye_result hook pointing at the wrong target")
    broken = copy.deepcopy(manifest)
    for hook in broken["direct_bl_hooks"]:
        if hook["name"] == "eye_result":
            hook["optional"] = False
    expect_error(lambda: validate_manifest(broken),
                 "eye_result hook marked non-optional")
    # The Phase 1 LUT wrapper set is required as a whole, and each wrapper must
    # target its own function in the LUT module.
    broken = copy.deepcopy(manifest)
    broken["direct_bl_hooks"] = [h for h in broken["direct_bl_hooks"]
                                 if h["name"] != "lut_get_ptr_a"]
    expect_error(lambda: validate_manifest(broken),
                 "missing required LUT hook")
    broken = copy.deepcopy(manifest)
    for hook in broken["direct_bl_hooks"]:
        if hook["name"] == "lut_param_id":
            hook["target"] = "gfx_lut_get_count"
    expect_error(lambda: validate_symbol_targets(modules, broken),
                 "LUT hook pointing at the wrong target")
    scratch = bytearray(0x200)
    wrote, zero_ranges = apply_elf_segments(
        scratch,
        [{"address": 0x100, "filesz": 4, "memsz": 8, "payload": b"\x01\x02\x03\x04"}],
        False,
    )
    if wrote != [(0x100, 4)] or zero_ranges != [(0x104, 4)]:
        fail("mixed PT_LOAD zero tail was not reported")
    expect_error(
        lambda: apply_elf_segments(
            scratch,
            [{"address": 0x1F0, "filesz": 0, "memsz": 0x20, "payload": b""}],
            False,
        ),
        "BSS tail outside image",
    )
    zero_meta = parse_zerobss(struct.pack("<4I", 0x5A45524F, 1, 0x4340000, 0x4340100))
    zero_module = {
        "role": "af",
        "zerobss": zero_meta,
        "segments": [{"address": 0x4340000, "filesz": 0, "memsz": 0x100, "flags": 6}],
    }
    if not segment_is_selfzeroed(zero_module, zero_module["segments"][0]):
        fail("matching .zerobss metadata was not accepted")
    wrong_zero_module = copy.deepcopy(zero_module)
    wrong_zero_module["segments"][0]["memsz"] = 0x200
    if segment_is_selfzeroed(wrong_zero_module, wrong_zero_module["segments"][0]):
        fail("mismatched .zerobss metadata was accepted")
    expect_error(
        lambda: parse_zerobss(struct.pack("<4I", 0, 1, 0x4340000, 0x4340100)),
        ".zerobss bad magic",
    )
    fake_modules = [{
        "role": "af", "symbols": {"fake_target": 0x00B00000},
        "segments": [{"address": 0x00B00000, "filesz": 0, "memsz": 0x100, "flags": 6}],
    }]
    expect_error(
        lambda: validate_symbol_targets(fake_modules, {
            "trampoline_hooks": [{"name": "x", "target": "fake_target"}],
            "direct_bl_hooks": [],
        }),
        "hook target outside executable segment",
    )
    clobber = struct.pack("<4I", 0xE3A00055, 0xE3A01066, 0xE3B02000, 0xE12FFF1E)
    for applied in report["trampoline_hooks"]:
        hook = tramp_by_name[applied["name"]]
        site = as_int(applied["xt4_site"], "xt4_site")
        stub = as_int(applied["stub"], "stub")
        target = as_int(applied["target_address"], "target_address")
        wrapper = as_int(applied["wrapper_size"], "wrapper_size")
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.mem_map(0x00890000, 0x10000)
        uc.mem_map(0x024C0000, 0x20000)
        uc.mem_map(0x01270000, 0x10000)
        uc.mem_map(0x00100000, 0x10000)
        uc.mem_write(site, bytes.fromhex(hook["stock_bytes"]))
        uc.mem_write(stub, bytes.fromhex(applied["stub_bytes"]))
        uc.mem_write(target, clobber)
        initial = {reg: 0x100 + i for i, reg in enumerate(ALL_REGS)}
        initial[UC_ARM_REG_LR] = 0x0000BEEF
        initial[UC_ARM_REG_SP] = 0x0010F000
        # Keep r4 on mapped scratch memory for tails that read [r4].
        initial[UC_ARM_REG_R4] = 0x0010E000
        for reg, value in initial.items():
            uc.reg_write(reg, value)
        base_cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        initial_cpsr = (base_cpsr & ~0xF80F0000) | 0xA8050000
        uc.reg_write(UC_ARM_REG_CPSR, initial_cpsr)
        called = {}

        def on_target(uc_obj, address, _size, _user, _name=applied["name"]):
            called["r0"] = uc_obj.reg_read(UC_ARM_REG_R0)
            called["r1"] = uc_obj.reg_read(UC_ARM_REG_R1)
            called["r2"] = uc_obj.reg_read(UC_ARM_REG_R2)
            called["r3"] = uc_obj.reg_read(UC_ARM_REG_R3)
            if hook.get("custom") == "eye_missing_retry":
                sp = uc_obj.reg_read(UC_ARM_REG_SP)
                called["stack"] = struct.unpack("<II", uc_obj.mem_read(sp, 8))

        uc.hook_add(UC_HOOK_CODE, on_target, begin=target, end=target)
        try:
            uc.emu_start(stub, stub + wrapper)
        except Exception as exc:
            fail(f"{applied['name']}: unicorn wrapper error: {exc}")
        if "r0" not in called:
            fail(f"{applied['name']}: target was not called")
        arg = hook.get("arg")
        if hook.get("custom") == "eye_missing_retry":
            actual = (called["r0"], called["r1"], called["r2"], called["r3"])
            expected = (
                initial[UC_ARM_REG_R6], initial[UC_ARM_REG_R8],
                initial[UC_ARM_REG_R5], initial[UC_ARM_REG_R7],
            )
            if actual != expected:
                fail(f"{applied['name']}: custom arguments {actual} != {expected}")
            if called.get("stack") != (initial[UC_ARM_REG_R4], initial[UC_ARM_REG_R3]):
                fail(f"{applied['name']}: custom stack arguments are wrong")
        elif arg is not None and called["r0"] != initial[REG_IDS[arg]]:
            fail(f"{applied['name']}: target r0={called['r0']:#x}, "
                 f"expected {arg}={initial[REG_IDS[arg]]:#x}")
        if uc.reg_read(UC_ARM_REG_PC) != stub + wrapper:
            fail(f"{applied['name']}: did not stop at the displaced boundary")
        for reg in ALL_REGS:
            if uc.reg_read(reg) != initial[reg]:
                fail(f"{applied['name']}: register {reg} was not restored")
        if uc.reg_read(UC_ARM_REG_LR) != initial[UC_ARM_REG_LR]:
            fail(f"{applied['name']}: LR was not restored")
        if uc.reg_read(UC_ARM_REG_SP) != initial[UC_ARM_REG_SP]:
            fail(f"{applied['name']}: SP was not restored")
        if (uc.reg_read(UC_ARM_REG_CPSR) & 0xF80F0000) != (initial_cpsr & 0xF80F0000):
            fail(f"{applied['name']}: APSR flags were not restored")

        if hook["name"] == "cancelled":
            # The displaced pair ends in `pop {... pc}`: it returns to the
            # caller, not to site+8. Static relocation checks cover it.
            continue
        stock_word0, stock_word1 = struct.unpack("<II", bytes.fromhex(hook["stock_bytes"]))
        expected_targets = Counter()
        for index, word in enumerate((stock_word0, stock_word1)):
            decoded = decode_arm_branch(site + index * 4, word)
            if decoded is not None:
                branch_target = decoded[0]
                if not (0x00890000 <= branch_target < 0x008A0000
                        or 0x024C0000 <= branch_target < 0x024E0000
                        or 0x01270000 <= branch_target < 0x01280000):
                    fail(f"{applied['name']}: branch tail target {branch_target:#x} "
                         "is outside the Unicorn test mappings")
                expected_targets[branch_target] += 1
                uc.mem_write(branch_target, struct.pack("<I", 0xE12FFF1E))  # bx lr
        tail_hits = Counter()

        def on_tail(uc_obj, address, _size, _user):
            tail_hits[address] += 1

        for branch_target in expected_targets:
            uc.hook_add(UC_HOOK_CODE, on_tail, begin=branch_target, end=branch_target)
        try:
            uc.emu_start(stub + wrapper, site + 8)
        except Exception as exc:
            fail(f"{applied['name']}: unicorn tail error: {exc}")
        if uc.reg_read(UC_ARM_REG_PC) != site + 8:
            fail(f"{applied['name']}: tail did not reach continuation {site + 8:#x}")
        if tail_hits != expected_targets:
            fail(f"{applied['name']}: relocated branch targets {dict(tail_hits)} "
                 f"!= expected {dict(expected_targets)}")

    label = args.elf.name
    print(f"verify_xt4_hooks [{label}]: {len(report['trampoline_hooks'])} trampoline hooks, "
          f"{len(report['direct_bl_hooks'])} direct BL hooks, "
          f"{len(report['fixed_patches'])} fixed patches, "
          f"{len(report['skipped_hooks'])} optional hooks skipped")
    print(f"verify_xt4_hooks [{label}]: unicorn wrapper + relocated-tail test PASS "
          f"({len(report['trampoline_hooks'])})")
    print(f"verify_xt4_hooks [{label}]: PASS")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as exc:
        fail(str(exc))
