#!/usr/bin/env python3
"""Static check: compiled X-T4 ELF has no leftover GFX100S addresses."""
import json, shutil, struct, subprocess, sys
from pathlib import Path
from capstone import *
from capstone.arm import ARM_OP_MEM, ARM_OP_IMM, ARM_REG_PC

ROOT = Path(__file__).resolve().parent.parent
ELF_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build' / 'af3.elf'
MAPPING_PATH = ROOT / 'docs' / 'xt4' / 'mappings.json'

def tool(name):
    for cand in (shutil.which(name), f'/opt/homebrew/opt/llvm/bin/{name}'):
        if cand and Path(cand).exists():
            return cand
    raise SystemExit(f'missing tool: {name}')

elf = ELF_PATH.read_bytes()
readelf = subprocess.check_output([tool('llvm-readelf'), '-S', '--wide', str(ELF_PATH)], text=True)
text_addr = text_off = text_size = None
for line in readelf.splitlines():
    if '] .text ' in line:
        p = line.split(); idx = p.index('.text')
        text_addr, text_off, text_size = int(p[idx+2], 16), int(p[idx+3], 16), int(p[idx+4], 16)
if text_size is None:
    raise SystemExit('no .text section')
code = elf[text_off:text_off+text_size]
md = Cs(CS_ARCH_ARM, CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN); md.detail = True
mapping = json.loads(MAPPING_PATH.read_text())
old_funcs = {int(k, 16) for k in mapping['functions_gfx100s_to_xt4']}
new_funcs = {int(v, 16) for v in mapping['functions_gfx100s_to_xt4'].values()}
old_data = {int(k, 16) for k in mapping['data_gfx100s_to_xt4']}
new_data = {int(v, 16) for v in mapping['data_gfx100s_to_xt4'].values()}
old_all, new_all = old_funcs | old_data, new_funcs | new_data
state, consts, lits = {}, [], []
for ins in md.disasm(code, text_addr):
    if ins.mnemonic in ('movw', 'movt') and len(ins.operands) >= 2 and ins.operands[1].type == ARM_OP_IMM:
        rd, imm = ins.operands[0].reg, ins.operands[1].imm
        if ins.mnemonic == 'movw':
            for r in ins.regs_write: state.pop(r, None)
            state[rd] = imm & 0xffff
        else:
            if rd in state: consts.append(((imm & 0xffff) << 16) | state[rd])
            for r in ins.regs_write: state.pop(r, None)
    elif ins.mnemonic.startswith('ldr') and '[pc' in ins.op_str.replace(' ', ''):
        for op in ins.operands:
            if op.type == ARM_OP_MEM and op.mem.base == ARM_REG_PC:
                tgt = ins.address + 8 + op.mem.disp
                off = tgt - text_addr
                if 0 <= off <= text_size - 4:
                    lits.append(int.from_bytes(code[off:off+4], 'little'))
        for r in ins.regs_write: state.pop(r, None)
    else:
        for r in ins.regs_write: state.pop(r, None)
vals = set(consts) | set(lits)
old_found = sorted(vals & old_all)
addr_like = sorted(v for v in vals if (0x01000000 <= v < 0x04A00000) or (0xFFF7C000 <= v <= 0xFFF7CFFF))
print(f'ELF {ELF_PATH.name} .text:', hex(text_addr), hex(text_size))
print('old GFX100S addresses found:', [hex(v) for v in old_found] or 'none')
print('address-like constants:')
for v in addr_like:
    tag = 'NEW_FUNC' if v in new_funcs else 'NEW_DATA' if v in new_data else 'SHARED/UNCHANGED' if v in (0xFFF7C33C, 0xFFF7C340) else 'OTHER'
    print(f'  0x{v:08X} {tag}')
if old_found:
    sys.exit(1)
print('verify_elf: PASS')
