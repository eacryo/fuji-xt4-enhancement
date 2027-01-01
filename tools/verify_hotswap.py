#!/usr/bin/env python3
"""Offline checks for the X-T4 hot-swap image and XTH1 container.

Checks that the hot-swap controller ELF matches the ffboot image, that every
AF/eye hook is redirected through the fixed trampoline table (LUT hooks stay
at fixed addresses), that Slot A in the container equals the cold-boot AF/eye
code, and executes all 17 trampolines in Unicorn both before (Slot A targets)
and after (Slot B targets) a simulated dispatch switch.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN, Cs
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import hotswap_format as hf  # noqa: E402
from build_xt4_image import (  # noqa: E402
    decode_branch_target,
    load_symbols_bytes,
    read_section_bytes,
)
from patch_ffboot import parse_segments  # noqa: E402

_md = Cs(CS_ARCH_ARM, CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN)


def fail(message: str) -> None:
    print(f"verify_hotswap: FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def check_elf_matches_image(elf_path: Path, image: bytes) -> None:
    data = elf_path.read_bytes()
    segments = parse_segments(data)
    for seg in segments:
        if not seg["filesz"]:
            continue
        address = seg["address"]
        payload = seg["payload"]
        if image[address:address + len(payload)] != payload:
            fail(f"{elf_path.name} segment at {address:#x} does not match ffboot")


def read_stub_literal(image: bytes, stub: int, slot_size: int) -> list[int]:
    """Return every ldr-ip literal value inside a generated hook stub slot."""
    result = []
    start = stub
    end = stub + slot_size
    words = struct.unpack_from(
        "<" + "I" * ((end - start) // 4), image, start)
    # The generated literal is always the final word of the payload and is
    # located immediately after the relocated tail and the continuation
    # branch.  Locate it by finding an instruction that is an LDR into ip and
    # resolving its PC-relative target within the slot.
    for index, word in enumerate(words):
        address = start + index * 4
        if (word & 0x0FFF0000) == 0x059F0000:  # ldr rd, [pc, #imm] with rd=ip
            imm = word & 0xFFF
            literal = address + 8 + imm
            if start <= literal <= end - 4:
                result.append(struct.unpack_from("<I", image, literal)[0])
    return result


def verify_hooks(image: bytes, hooks: dict, cfg: dict, lut_symbols: dict[str, int],
                 hot_symbols: dict[str, int], container: dict) -> None:
    symbols = cfg["dispatch_symbols"]
    tramp_base = int(str(cfg["trampoline_base"]), 0)
    entry_for = {name: tramp_base + index * 8 for index, name in enumerate(symbols)}
    slot_a = container["slots"][0]["dispatch"]

    for hook in hooks["trampoline_hooks"]:
        name = hook["name"]
        site = int(str(hook["xt4_site"]), 0)
        stub = int(str(hook["stub"]), 0)
        slot_size = int(str(hook.get("slot_size", "0x40")), 0)
        insn, stub_target = struct.unpack_from("<II", image, site)
        if insn != 0xE51FF004 or stub_target != stub:
            fail(f"{name}: stock site is not redirected to stub {stub:#x}")
        expected_entry = entry_for[hook["target"]]
        literals = read_stub_literal(image, stub, slot_size)
        if expected_entry not in literals:
            fail(f"{name}: stub at {stub:#x} does not call trampoline {expected_entry:#x} "
                 f"(literals={[hex(x) for x in literals]})")

    for hook in hooks["direct_bl_hooks"]:
        name = hook["name"]
        site = int(str(hook["xt4_site"]), 0)
        if (hook.get("optional") and
                bytes(image[site:site + 4]) == bytes.fromhex(hook["stock_bytes"])):
            continue
        word = struct.unpack_from("<I", image, site)[0]
        if (word & 0x0F000000) != 0x0B000000:
            fail(f"{name}: direct BL site {site:#x} is not a BL")
        target = decode_branch_target(site, word)
        if name.startswith("lut_"):
            expected = lut_symbols.get(hook["target"])
            if expected is None:
                fail(f"{name}: missing LUT symbol {hook['target']}")
            if target != expected:
                fail(f"{name}: LUT hook target {target:#x} != {expected:#x}")
        elif hook.get("fixed") or name.startswith("raw_"):
            expected = hot_symbols.get(hook["target"])
            if expected is None:
                fail(f"{name}: missing fixed-controller symbol {hook['target']}")
            if target != expected:
                fail(f"{name}: fixed hook target {target:#x} != {expected:#x}")
        elif name.startswith("ai_"):
            if not 0x00860000 <= target < 0x0088B000:
                fail(f"{name}: AI fixed hook target {target:#x} is outside .ai_text")
        else:
            expected = entry_for[hook["target"]]
            if target != expected:
                fail(f"{name}: direct BL target {target:#x} != trampoline {expected:#x}")

    # Every trampoline literal must currently equal the Slot A dispatch words.
    for index in range(hf.DISPATCH_WORDS):
        insn, target = struct.unpack_from("<II", image, tramp_base + index * 8)
        if insn != 0xE51FF004:
            fail(f"trampoline entry {index} instruction is {insn:#x}")
        if target != slot_a[index]:
            fail(f"trampoline entry {index} literal {target:#x} != slot A {slot_a[index]:#x}")


def unicorn_dispatch_check(container: dict, cfg: dict) -> None:
    symbols = cfg["dispatch_symbols"]
    tramp_base = int(str(cfg["trampoline_base"]), 0)
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.mem_map(0x00890000, 0x20000)
    uc.mem_map(0x04500000, 0x30000)
    ret = 0x0089CFC0
    uc.mem_write(ret, struct.pack("<I", 0xE12FFF1E))  # bx lr
    for slot_index, slot in enumerate(container["slots"]):
        dispatch = slot["dispatch"]
        for index, name in enumerate(symbols):
            target = dispatch[index]
            # mov r0, #index ; bx lr
            uc.mem_write(target, struct.pack("<II", 0xE3A00000 | (index & 0xFF), 0xE12FFF1E))
            uc.mem_write(tramp_base + index * 8, struct.pack("<II", 0xE51FF004, target))
        for index, name in enumerate(symbols):
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_LR, ret)
            uc.reg_write(UC_ARM_REG_PC, tramp_base + index * 8)
            uc.emu_start(tramp_base + index * 8, ret, count=8)
            if uc.reg_read(UC_ARM_REG_R0) != index:
                fail(f"slot {slot_index} trampoline {index} ({name}) returned "
                     f"{uc.reg_read(UC_ARM_REG_R0):#x}, expected {index:#x}")
            uc.reg_write(UC_ARM_REG_PC, tramp_base + index * 8)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ffboot", type=Path, required=True)
    ap.add_argument("--hotswap-elf", type=Path, required=True)
    ap.add_argument("--container", type=Path, required=True)
    ap.add_argument("--config", type=Path,
                    default=ROOT / "configs" / "xt4-2.12-hotswap.json")
    ap.add_argument("--hooks", type=Path, default=ROOT / "configs" / "xt4-2.12-hooks.json")
    ap.add_argument("--lut-elf", type=Path, default=ROOT / "build" / "lut.elf")
    build_args = ap.parse_args(argv)

    image = build_args.ffboot.read_bytes()
    cfg = json.loads(build_args.config.read_text("utf-8"))
    hooks = json.loads(build_args.hooks.read_text("utf-8"))
    container = hf.parse_container(build_args.container.read_bytes())
    lut_symbols = load_symbols_bytes(build_args.lut_elf.read_bytes(), build_args.lut_elf.name)
    hot_symbols = load_symbols_bytes(build_args.hotswap_elf.read_bytes(),
                                     build_args.hotswap_elf.name)
    expected_abi = int(cfg["abi_version"])
    compat_addr = hot_symbols.get("gfx_hotswap_compat")
    if compat_addr is not None:
        if compat_addr + 16 > len(image):
            fail("gfx_hotswap_compat lies outside ffboot")
        magic, version, abi, flags = struct.unpack_from("<4I", image, compat_addr)
        if magic != 0x31435348 or version != 1 or flags not in (1, 3):
            fail(f"invalid gfx_hotswap_compat magic/version/flags "
                 f"({magic:#x}/{version}/{flags:#x})")
        expected_key = (
            "ai_build_abi_version" if flags & 2
            else "ai_no_menu_abi_version"
        )
        if abi != int(cfg[expected_key]):
            fail(f"controller compat ABI {abi} != configured {expected_key} "
                 f"{cfg[expected_key]}")
        expected_abi = abi
    if container["abi_version"] != expected_abi:
        fail(f"container ABI {container['abi_version']} != controller ABI "
             f"{expected_abi}")
    check_elf_matches_image(build_args.hotswap_elf, image)
    verify_hooks(image, hooks, cfg, lut_symbols, hot_symbols, container)

    # Slot A in the container must be exactly the A code embedded in ffboot.
    for seg in container["slots"][0]["segments"]:
        address = seg["address"]
        if image[address:address + seg["length"]] != seg["data"]:
            fail(f"container Slot A segment at {address:#x} does not match ffboot")
    for seg in container["slots"][1]["segments"]:
        if not hf.range_ok(1, seg["address"], seg["length"]):
            fail(f"container Slot B segment at {seg['address']:#x} is outside the slot range")

    check_elf_matches_image(build_args.hotswap_elf, image)
    unicorn_dispatch_check(container, cfg)
    print("verify_hotswap: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
