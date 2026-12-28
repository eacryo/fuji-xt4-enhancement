#!/usr/bin/env python3
"""Offline self-test for the X-T4 AF hook installer.

Builds a synthetic stock image in memory, installs the hooks through
tools/build_xt4_image.py, checks every reference with Capstone, and runs each
trampoline wrapper in Unicorn to verify argument setup, register/flag restoration,
and the return to the displaced-instruction boundary.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_MODE_ARM,
    Uc,
)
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
    as_int,
    install_hooks,
    load_modules,
)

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, default=ROOT / "build" / "af3.elf")
    parser.add_argument("--logger-elf", type=Path, default=None)
    args = parser.parse_args(argv)
    manifest_path = ROOT / "configs" / "xt4-2.12-hooks.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    module_items = [
        ("af", args.elf),
        ("eye_flow", ROOT / "build" / "eye_flow.elf"),
        ("eye_window36", ROOT / "build" / "eye_window36.elf"),
    ]
    if args.logger_elf is not None:
        module_items.append(("logger", args.logger_elf))
    symbols, _segments, _modules = load_modules(module_items)
    if manifest.get("schema") != 1:
        fail("unsupported manifest schema")

    tramps = manifest.get("trampoline_hooks", [])
    directs = manifest.get("direct_bl_hooks", [])
    fixed = manifest.get("fixed_patches", [])
    max_addr = max(
        [as_int(h["xt4_site"], "xt4_site") + 8 for h in tramps]
        + [as_int(h["xt4_site"], "xt4_site") + 4 for h in directs]
        + [as_int(h["xt4_site"], "xt4_site") + len(bytes.fromhex(h["patched_bytes"]))
           for h in fixed]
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

    report = install_hooks(image, symbols, manifest)
    if len(report["trampoline_hooks"]) != len(tramps):
        fail("not every trampoline hook was installed")
    expected_direct = sum(
        1 for h in directs if not h.get("optional") or h["target"] in symbols
    )
    if len(report["direct_bl_hooks"]) != expected_direct:
        fail("unexpected number of direct BL hooks")
    if len(report["fixed_patches"]) != len(fixed):
        fail("not every fixed patch was installed")
    if "gfx_af3_native_fourth" not in symbols and not any(
        h["name"] == "fourth" for h in report["skipped_hooks"]
    ):
        fail("optional fourth hook was neither installed nor reported skipped")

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
        displaced = bytes.fromhex(hook["stock_bytes"])
        if bytes(image[stub + wrapper:stub + wrapper + 8]) != displaced:
            fail(f"{applied['name']}: displaced instructions are wrong")
        branch = struct.unpack_from("<I", image, stub + wrapper + 8)[0]
        if (branch >> 24) != 0xEA:
            fail(f"{applied['name']}: tail is not an unconditional branch")
        imm = branch & 0xFFFFFF
        if imm & 0x800000:
            imm -= 0x1000000
        branch_target = stub + wrapper + 8 + 8 + (imm << 2)
        if branch_target != site + 8:
            fail(f"{applied['name']}: tail branch targets {branch_target:#x}, not {site + 8:#x}")
        # Check the LDR ip immediate points at the literal.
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
        imm = word & 0xFFFFFF
        if imm & 0x800000:
            imm -= 0x1000000
        if site + 8 + (imm << 2) != target:
            fail(f"{applied['name']}: BL target is wrong")

    for applied in report["fixed_patches"]:
        site = as_int(applied["xt4_site"], "xt4_site")
        patched = bytes.fromhex(applied["patched_bytes"])
        if bytes(image[site:site + len(patched)]) != patched:
            fail(f"{applied['name']}: fixed patch bytes are wrong")

    # Unicorn wrapper test: replace each target with code that clobbers r0-r2
    # and flags, then returns. The wrapper must restore the original state and
    # pass the selected argument register as r0.
    clobber = struct.pack("<4I", 0xE3A00055, 0xE3A01066, 0xE3B02000, 0xE12FFF1E)
    for applied in report["trampoline_hooks"]:
        hook = tramp_by_name[applied["name"]]
        stub = as_int(applied["stub"], "stub")
        target = as_int(applied["target_address"], "target_address")
        wrapper = as_int(applied["wrapper_size"], "wrapper_size")
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.mem_map(0x00890000, 0x10000)
        uc.mem_map(0x00100000, 0x10000)
        uc.mem_write(stub, bytes.fromhex(applied["stub_bytes"]))
        uc.mem_write(target, clobber)
        initial = {reg: 0x100 + i for i, reg in enumerate(ALL_REGS)}
        initial[UC_ARM_REG_LR] = 0x0000BEEF
        initial[UC_ARM_REG_SP] = 0x0010F000
        for reg, value in initial.items():
            uc.reg_write(reg, value)
        # Keep Unicorn's current ARM mode bits; only change the APSR fields.
        base_cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        initial_cpsr = (base_cpsr & ~0xF80F0000) | 0xA8050000  # NZCVQ+GE sample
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
        except Exception as exc:  # unicorn raises UcError
            fail(f"{applied['name']}: unicorn error: {exc}")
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
            fail(f"{applied['name']}: did not stop at the displaced-instruction boundary")
        for reg in ALL_REGS:
            if uc.reg_read(reg) != initial[reg]:
                fail(f"{applied['name']}: register {reg} was not restored")
        if uc.reg_read(UC_ARM_REG_LR) != initial[UC_ARM_REG_LR]:
            fail(f"{applied['name']}: LR was not restored")
        if uc.reg_read(UC_ARM_REG_SP) != initial[UC_ARM_REG_SP]:
            fail(f"{applied['name']}: SP was not restored")
        if (uc.reg_read(UC_ARM_REG_CPSR) & 0xF80F0000) != (initial_cpsr & 0xF80F0000):
            fail(f"{applied['name']}: APSR flags were not restored")

    label = args.elf.name
    print(f"verify_xt4_hooks [{label}]: {len(report['trampoline_hooks'])} trampoline hooks, "
          f"{len(report['direct_bl_hooks'])} direct BL hooks, "
          f"{len(report['fixed_patches'])} fixed patches, "
          f"{len(report['skipped_hooks'])} optional hooks skipped")
    print(f"verify_xt4_hooks [{label}]: unicorn wrapper test PASS "
          f"({len(report['trampoline_hooks'])})")
    print(f"verify_xt4_hooks [{label}]: PASS")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as exc:
        fail(str(exc))
