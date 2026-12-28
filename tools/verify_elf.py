#!/usr/bin/env python3
"""Static check: compiled X-T4 ELF has no scanned leftover GFX100S addresses.

Scans movw/movt constants, PC-relative literal loads and direct B/BL targets in
the ELF's .text section. "PASS" means none of the mapped old GFX100S addresses
appeared in those scanned forms; it is not a proof about every possible byte.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_GRP_JUMP, CS_MODE_ARM, CS_MODE_LITTLE_ENDIAN, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC

ROOT = Path(__file__).resolve().parent.parent
ELF_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build" / "af3.elf"
MAPPING_PATH = ROOT / "docs" / "xt4" / "mappings.json"


def tool(name):
    for cand in (shutil.which(name), f"/opt/homebrew/opt/llvm/bin/{name}"):
        if cand and Path(cand).exists():
            return cand
    raise SystemExit(f"missing tool: {name}")


elf = ELF_PATH.read_bytes()
readelf = subprocess.check_output([tool("llvm-readelf"), "-S", "--wide", str(ELF_PATH)], text=True)
text_addr = text_off = text_size = None
for line in readelf.splitlines():
    if "] .text " in line:
        p = line.split()
        idx = p.index(".text")
        text_addr, text_off, text_size = int(p[idx + 2], 16), int(p[idx + 3], 16), int(p[idx + 4], 16)
if text_size is None:
    raise SystemExit("no .text section")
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
if old_found or old_branches or old_skipped or residual < 0 or residual >= 4:
    sys.exit(1)
print("verify_elf: PASS (scanned constants/literals/direct branches only)")
