#!/usr/bin/env python3
"""Static check: compiled X-T4 ELF has no scanned leftover GFX100S addresses.

Scans movw/movt constants, PC-relative literal loads and direct B/BL targets in
the ELF's .text section. "PASS" means none of the mapped old GFX100S addresses
appeared in those scanned forms; it is not a proof about every possible byte.
"""
import argparse
import json
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_GRP_JUMP, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import elf_sections, load_symbols_bytes  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("elf", nargs="?", type=Path, default=ROOT / "build" / "af3.elf")
parser.add_argument("--expect-af3-flags", type=lambda value: int(value, 0), default=None,
                    help="require exact .af3features flags for the AF ELF")
parser.add_argument("--allow-experimental-fourth", action="store_true",
                    help="explicitly allow an experimental GFX_AF3_FOURTH ELF")
args = parser.parse_args()
ELF_PATH = args.elf
MAPPING_PATH = ROOT / "docs" / "xt4" / "mappings.json"
HIGH_ADDRESSES = {
    0x0490705C,  # GFX_EYE_RING
    0x04907058,  # GFX_EYE_CURSOR
    0x0490F944,  # GFX_EYE_BEGIN
    0x0490F948,  # GFX_EYE_END
    0x0490F938,  # GFX_AF3_REQUEST_ID
}
AF3_FEATURE_FOURTH = 1 << 1


elf = ELF_PATH.read_bytes()
sections = elf_sections(elf)
text_section = next((section for section in sections if section["name"] == ".text"), None)
if text_section is None:
    raise SystemExit("no .text section")
text_addr, text_off, text_size = (text_section["addr"], text_section["offset"],
                                  text_section["size"])
if text_off + text_size > len(elf):
    raise SystemExit("verify_elf: .text section lies outside the file")
feature_section = next(
    (section for section in sections if section["name"] == ".af3features"), None)
eye4_section = next(
    (section for section in sections if section["name"] == ".eye4"), None)
eye4_size = eye4_section["size"] if eye4_section is not None else 0
symbols = load_symbols_bytes(elf, ELF_PATH.name)
is_af = "gfx_af3_native_init" in symbols
code = elf[text_off:text_off + text_size]
md = Cs(CS_ARCH_ARM, CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN)
md.detail = True
md.skipdata = True
mapping = json.loads(MAPPING_PATH.read_text())
old_funcs = {int(k, 16) for k in mapping["functions_gfx100s_to_xt4"]}
new_funcs = {int(v, 16) for v in mapping["functions_gfx100s_to_xt4"].values()}
old_data = {int(k, 16) for k in mapping["data_gfx100s_to_xt4"]}
new_data = {int(v, 16) for v in mapping["data_gfx100s_to_xt4"].values()}
for entry in mapping.get("logging_dependencies_gfx100s_to_xt4", {}).values():
    if isinstance(entry, list) and len(entry) >= 2:
        old_funcs.add(int(entry[0], 16))
        new_funcs.add(int(entry[1], 16))
old_all, new_all = old_funcs | old_data, new_funcs | new_data
state, consts, lits, branch_targets = {}, [], [], []
skipped_values = []
decoded_bytes = 0
skipped_bytes = 0
covered_bytes = 0
for ins in md.disasm(code, text_addr):
    covered_bytes += ins.size
    if ins.id == 0 or ins.mnemonic.startswith(".byte"):
        skipped_bytes += ins.size
        for off in range(0, len(ins.bytes) - 3, 4):
            skipped_values.append(int.from_bytes(ins.bytes[off:off + 4], "little"))
        continue
    decoded_bytes += ins.size
    if ins.mnemonic == "movw":
        for r in ins.regs_write:
            state.pop(r, None)
        if len(ins.operands) >= 2 and ins.operands[1].type == ARM_OP_IMM:
            state[ins.operands[0].reg] = ins.operands[1].imm & 0xffff
    elif ins.mnemonic == "movt":
        if len(ins.operands) >= 2 and ins.operands[1].type == ARM_OP_IMM:
            rd = ins.operands[0].reg
            if rd in state:
                consts.append(((ins.operands[1].imm & 0xffff) << 16) | state[rd])
        for r in ins.regs_write:
            state.pop(r, None)
    elif ins.mnemonic.startswith("ldr") and "[pc" in ins.op_str.replace(" ", ""):
        for op in ins.operands:
            if op.type == ARM_OP_MEM and op.mem.base == ARM_REG_PC:
                tgt = ins.address + 8 + op.mem.disp
                off = tgt - text_addr
                if 0 <= off <= text_size - 4:
                    lits.append(int.from_bytes(code[off:off + 4], "little"))
        for r in ins.regs_write:
            state.pop(r, None)
    elif ins.group(CS_GRP_JUMP):
        if ins.operands and ins.operands[0].type == ARM_OP_IMM:
            branch_targets.append(ins.operands[0].imm)
        for r in ins.regs_write:
            state.pop(r, None)
    else:
        for r in ins.regs_write:
            state.pop(r, None)
vals = set(consts) | set(lits)
old_found = sorted(vals & old_all)
old_branches = [t for t in branch_targets if t in old_all]
old_skipped = sorted(set(skipped_values) & old_all)
mapped = sorted(vals & (old_all | new_all))
other_like = sorted(v for v in vals if v not in old_all | new_all and
                    ((0x01000000 <= v < 0x04A00000) or (0xFFF7C000 <= v <= 0xFFF7CFFF)))
print(f"ELF {ELF_PATH.name} .text:", hex(text_addr), hex(text_size))
residual = text_size - covered_bytes
print(f"decoded coverage: {decoded_bytes}/{text_size} bytes; skipped data: "
      f"{skipped_bytes} bytes; residual/padding: {residual} bytes")
print("old GFX100S constants found:", [hex(v) for v in old_found] or "none")
print("old GFX100S direct branch targets found:",
      [hex(v) for v in sorted(set(old_branches))] or "none")
print("old GFX100S words in skipped data found:",
      [hex(v) for v in old_skipped] or "none")
print("mapped address constants:")
for v in mapped:
    tag = ("NEW_FUNC" if v in new_funcs else "NEW_DATA" if v in new_data
           else "OLD_GFX" if v in old_all else "SHARED/UNCHANGED")
    print(f"  0x{v:08X} {tag}")
if other_like:
    print("other address-like constants:")
    for v in other_like:
        print(f"  0x{v:08X} OTHER")
safe_scan_failed = False
if feature_section is not None and not is_af:
    sys.exit("verify_elf: non-AF ELF contains .af3features")
if is_af:
    if feature_section is None:
        sys.exit("verify_elf: AF ELF lacks .af3features; refusing an unversioned/old AF ELF")
    feature_off, feature_size = feature_section["offset"], feature_section["size"]
    if feature_size != 16 or feature_off + 16 > len(elf):
        sys.exit("verify_elf: invalid .af3features section")
    magic, version, flags, reserved = struct.unpack_from("<4I", elf, feature_off)
    if magic != 0x46454154 or version != 1 or reserved:
        sys.exit("verify_elf: unsupported .af3features section")
    print(f"AF3 features: flags=0x{flags:08x}")
    if args.expect_af3_flags is not None and flags != args.expect_af3_flags:
        sys.exit(f"verify_elf: AF3 features are 0x{flags:08x}, expected "
                 f"0x{args.expect_af3_flags:08x}")
    if (flags & AF3_FEATURE_FOURTH) and not args.allow_experimental_fourth:
        sys.exit("verify_elf: experimental GFX_AF3_FOURTH feature present; "
                 "pass --allow-experimental-fourth only for a deliberate experimental build")
    if flags & AF3_FEATURE_FOURTH:
        print("AF3 fourth window: EXPERIMENTAL flag set; high-address scan skipped")
    else:
        high_found = sorted(vals & HIGH_ADDRESSES)
        high_branches = sorted(t for t in branch_targets if t in HIGH_ADDRESSES)
        high_skipped = sorted(set(skipped_values) & HIGH_ADDRESSES)
        high_symbol = "gfx_af3_native_fourth" in symbols
        if eye4_size:
            print(f"AF3 safe check: non-empty .eye4 section ({eye4_size} bytes)")
            safe_scan_failed = True
        if high_symbol:
            print("AF3 safe check: gfx_af3_native_fourth symbol present")
            safe_scan_failed = True
        if high_found or high_branches or high_skipped:
            print("AF3 high-address constants found:",
                  [hex(v) for v in high_found] or "none")
            print("AF3 high-address branch targets found:",
                  [hex(v) for v in high_branches] or "none")
            print("AF3 high-address words in skipped data found:",
                  [hex(v) for v in high_skipped] or "none")
            safe_scan_failed = True
        else:
            print("AF3 high-address scan: none; active fourth-window symbol: none")
elif args.expect_af3_flags is not None:
    sys.exit("verify_elf: --expect-af3-flags requires an AF ELF")
if old_found or old_branches or old_skipped or residual < 0 or residual >= 4 or safe_scan_failed:
    sys.exit(1)
print("verify_elf: PASS (scanned constants/literals/direct branches only)")
