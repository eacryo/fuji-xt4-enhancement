#!/usr/bin/env python3
"""Bit-exact ARM32 Unicorn vs host-C verification for the imported AI AF code.

This is a host/emulator proof of concept only.  It compiles the pure inference
layer into a standalone ARM ELF at the upstream test addresses and compares
face/eye outputs and both workspaces with the C reference implementation.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import subprocess
import time
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_R3, UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
AI = ROOT / "firmware" / "ai_af"
ARM_CLANG = Path("/opt/homebrew/opt/llvm/bin/clang")
HOST_CLANG = Path("/usr/bin/clang")


def run(*cmd: str | Path) -> None:
    args = [str(x) for x in cmd]
    subprocess.run(args, check=True)


def build_host(work: Path) -> Path:
    out = work / "ai_af_host"
    run(HOST_CLANG, "-DAI_HOST_C", "-O2", "-I", AI,
        AI / "ai_nn.c", AI / "ai_models.c", AI / "ai_tracker_v4.c",
        AI / "ai_af_poc_harness.c", ROOT / "tools" / "ai_af_poc_host.c",
        "-o", out)
    return out


def build_arm(work: Path) -> Path:
    base = [
        ARM_CLANG, "--target=armv7-none-eabi", "-mcpu=cortex-a7",
        "-mfloat-abi=soft", "-ffreestanding", "-fno-builtin",
        "-fno-stack-protector", "-ffunction-sections", "-fdata-sections",
    ]
    objs = []
    for name, mode, opt in (
        ("ai_smlad.S", "-marm", "-O2"),
        ("ai_nn.c", "-mthumb", "-O2"),
        ("ai_models.c", "-mthumb", "-O2"),
        ("ai_tracker_v4.c", "-mthumb", "-O2"),
        ("ai_af_poc_harness.c", "-marm", "-O2"),
    ):
        obj = work / (Path(name).stem + ".o")
        run(*base, mode, opt, "-I", AI, "-c", AI / name, "-o", obj)
        objs.append(obj)
    elf = work / "ai_af_poc.elf"
    run(*base, "-marm", "-nostdlib", "-fuse-ld=lld",
        "-Wl,-T," + str(AI / "ai_v40.ld"),
        "-Wl,-e,ai_poc_run", "-Wl,--gc-sections",
        "-Wl,-u,ai_poc_run", *objs, "-o", elf)
    return elf


def make_image() -> bytes:
    # Deterministic full-range YYUV-like bytes.  Every four bytes form
    # [Y0,Y1,Cb,Cr], matching the upstream input assumption.
    state = 0x4D595DF4
    out = bytearray(640 * 480 * 2)
    for i in range(len(out)):
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        out[i] = (state >> 24) & 0xFF
    return bytes(out)


def symbols(elf: Path) -> dict[str, tuple[int, int]]:
    with elf.open("rb") as f:
        e = ELFFile(f)
        symtab = e.get_section_by_name(".symtab")
        result = {}
        for sym in symtab.iter_symbols():
            if sym.name:
                result[sym.name] = (int(sym["st_value"]), int(sym["st_size"]))
        return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-ai-af-poc"))
    args = ap.parse_args()
    work = args.work
    work.mkdir(parents=True, exist_ok=True)

    print("building host reference ...", flush=True)
    host = build_host(work)
    print("building ARM32 Unicorn target ...", flush=True)
    elf = build_arm(work)

    image = make_image()
    yyv_path = work / "yyuv-640x480.bin"
    ref_path = work / "host-reference.bin"
    yyv_path.write_bytes(image)

    t0 = time.monotonic()
    run(host, yyv_path, ref_path)
    host_elapsed = time.monotonic() - t0
    ref = ref_path.read_bytes()
    print(f"host C reference: {host_elapsed:.3f}s, snapshot {len(ref)} bytes")

    syms = symbols(elf)
    for name in ("ai_poc_run", "g_ai_poc_face_count", "g_ai_poc_dets",
                 "g_ai_poc_eye", "g_ws_c1", "g_ws_c3"):
        print(f"  {name:22s} addr={syms[name][0]:#010x} size={syms[name][1]}")

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00850000, 0x20000, UC_PROT_ALL)
    mu.mem_map(0x04910000, 0x20000, UC_PROT_ALL)
    mu.mem_map(0x04AC0000, 0x80000, UC_PROT_ALL)
    mu.mem_map(0x06000000, 0x40000, UC_PROT_ALL)
    mu.mem_map(0x06100000, 0x100000, UC_PROT_ALL)
    raw_elf = elf.read_bytes()
    with elf.open("rb") as f:
        e = ELFFile(f)
        for seg in e.iter_segments():
            if seg["p_type"] == "PT_LOAD" and int(seg["p_filesz"]):
                mu.mem_write(int(seg["p_vaddr"]),
                             raw_elf[int(seg["p_offset"]):
                                     int(seg["p_offset"]) + int(seg["p_filesz"])])

    IN, STOP = 0x06100000, 0x0603FFF0
    mu.mem_write(IN, image)
    mu.reg_write(UC_ARM_REG_R0, IN)
    mu.reg_write(UC_ARM_REG_R1, 320)
    mu.reg_write(UC_ARM_REG_R2, 240)
    mu.reg_write(UC_ARM_REG_R3, 120)
    mu.reg_write(UC_ARM_REG_SP, 0x0603F000)
    mu.reg_write(UC_ARM_REG_LR, STOP)
    t0 = time.monotonic()
    mu.emu_start(syms["ai_poc_run"][0], STOP, timeout=300_000_000)
    arm_elapsed = time.monotonic() - t0

    parts = []
    for name in ("g_ai_poc_face_count", "g_ai_poc_dets",
                 "g_ai_poc_eye", "g_ws_c1", "g_ws_c3"):
        addr, size = syms[name]
        parts.append(bytes(mu.mem_read(addr, size)))
    arm_snapshot = b"".join(parts)
    if arm_snapshot != ref:
        for offset, (a, b) in enumerate(zip(ref, arm_snapshot)):
            if a != b:
                print(f"MISMATCH first at byte {offset}: host={a} arm={b}")
                break
        print(f"host={len(ref)} arm={len(arm_snapshot)}")
        return 1

    count = struct.unpack_from("<i", arm_snapshot, 0)[0]
    print(f"ARM32 Unicorn: {arm_elapsed:.3f}s")
    print(f"snapshot: {len(arm_snapshot)} bytes, sha256="
          f"{hashlib.sha256(arm_snapshot).hexdigest()}")
    print(f"face detections on random YYUV: {count}")
    print("PASS: ARM32 and host-C outputs/workspaces are byte-identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
