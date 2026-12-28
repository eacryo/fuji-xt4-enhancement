#!/usr/bin/env python3
"""Emulate compiled gfx_af3_native_area with mock X-T4 input/default/helper memory."""
import struct, subprocess, shutil, sys
from pathlib import Path
from unicorn import *
from unicorn.arm_const import *
ROOT = Path(__file__).resolve().parent.parent
ELF_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'build' / 'af3.elf'
elf = ELF_PATH.read_bytes()
def tool(name):
    for cand in (shutil.which(name), f'/opt/homebrew/opt/llvm/bin/{name}'):
        if cand and Path(cand).exists(): return cand
    raise SystemExit(f'missing tool: {name}')
out = subprocess.check_output([tool('llvm-readelf'), '-S', '--wide', str(ELF_PATH)], text=True)
text_addr = text_off = text_size = None
for line in out.splitlines():
    if '] .text ' in line:
        p = line.split(); idx = p.index('.text')
        text_addr, text_off, text_size = int(p[idx+2], 16), int(p[idx+3], 16), int(p[idx+4], 16)
code = elf[text_off:text_off+text_size]
nm = subprocess.check_output([tool('llvm-nm'), '-n', str(ELF_PATH)], text=True)
syms = {p[2]: int(p[0], 16) for l in nm.splitlines() if len(p := l.split()) == 3}
fn = syms['gfx_af3_native_area']
uc = Uc(UC_ARCH_ARM, UC_MODE_ARM); PAGE = 0x1000
def map_page(addr, size=PAGE):
    base = addr & ~(PAGE-1); n = ((addr+size-base+PAGE-1)//PAGE)*PAGE
    uc.mem_map(base, n, UC_PROT_ALL)
map_page(0x890000, 0x5000); uc.mem_write(0x890000, code)
map_page(0x01AF2000, 0x2000); map_page(0x024D6000, 0x1000); map_page(0x012AA000, 0x1000)
map_page(0x70000000, 0x20000)
STACK, SENTINEL, AREA = 0x70010000, 0x7001F000, 0x70008000
uc.mem_write(SENTINEL, struct.pack('<I', 0xE12FFF1E))       # bx lr
uc.mem_write(0x012AA320, struct.pack('<I', 0xE12FFF1E))     # helper stub
INPUT = 0x01AF2808
for off, val in {0x59C:1, 0x70:0x33, 0x6A:0x11, 0x9F:0x22, 0xAD:0x33, 0x9B:0x44, 0x9C:0x55, 0x9D:0x66, 0x9E:0x77}.items():
    uc.mem_write(INPUT+off, bytes([val]))
defs = [0xff, 0xff, 0xffffffff, 0x8181, 1, 1, 0]
uc.mem_write(0x024D6A8C, struct.pack('<7I', *defs))
captured = {}
def hook(uc, address, size, user):
    if address == 0x012AA320:
        captured['desc'] = bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R0), 28))
        uc.mem_write(uc.reg_read(UC_ARM_REG_R1), struct.pack('<6I', 11, 22, 33, 44, 55, 66))
        uc.reg_write(UC_ARM_REG_R0, 0); uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    elif address == SENTINEL:
        uc.emu_stop()
uc.hook_add(UC_HOOK_CODE, hook)
uc.reg_write(UC_ARM_REG_SP, STACK); uc.reg_write(UC_ARM_REG_LR, SENTINEL); uc.reg_write(UC_ARM_REG_R0, AREA)
uc.emu_start(fn, SENTINEL+4, count=100000)
desc = captured.get('desc')
expected = bytearray(struct.pack('<7I', 640, 480, *defs[2:]))
expected[8:14] = bytes([1, 0x11, 0x22, 0x33, 0x44, 0x55])
struct.pack_into('<I', expected, 16, 0x66); struct.pack_into('<I', expected, 20, 0x77); struct.pack_into('<I', expected, 24, 0)
area = struct.unpack('<6I', uc.mem_read(AREA, 24))
ok = desc == bytes(expected) and area == (11,22,33,44,55,66)
print('descriptor:', desc.hex() if desc else None)
print('expected  :', bytes(expected).hex())
print('area out  :', area)
print('emulate_geometry:', 'PASS' if ok else 'FAIL')
sys.exit(0 if ok else 1)
