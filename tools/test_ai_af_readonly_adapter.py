#!/usr/bin/env python3
"""Unicorn test of the linked X-T4 read-only AI AF adapter.

Checks the exact AI BSS clear range, throttling counter/sequence, and the E0/E1
log payloads.  FaceHeadDet is stubbed to return one deterministic detection so
the real EyeHead inference and both log paths are exercised offline.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

LOG_EMIT = 0x00895A58


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--elf", type=Path, required=True)
    ap.add_argument("--eye-window-elf", type=Path)
    args = ap.parse_args()
    raw = args.elf.read_bytes()
    with args.elf.open("rb") as f:
        e = ELFFile(f)
        syms = {s.name: int(s["st_value"])
                for s in e.get_section_by_name(".symtab").iter_symbols() if s.name}
        segs = [(int(s["p_vaddr"]), int(s["p_memsz"]), int(s["p_flags"]),
                 raw[int(s["p_offset"]):int(s["p_offset"]) + int(s["p_filesz"])])
                for s in e.iter_segments()
                if s["p_type"] == "PT_LOAD" and int(s["p_memsz"])]

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mapped: set[int] = set()
    def ensure(addr: int, size: int) -> None:
        a0 = addr & ~0xFFF
        a1 = (addr + size + 0xFFF) & ~0xFFF
        for page in range(a0, a1, 0x1000):
            if page not in mapped:
                uc.mem_map(page, 0x1000, UC_PROT_ALL)
                mapped.add(page)

    for addr, memsz, _flags, data in segs:
        ensure(addr, memsz)
        if data:
            uc.mem_write(addr, data)
    ensure(0x895000, 0x1000)              # logger emit hook page
    ensure(0x06000000, 0x200000)          # stack + YYUV input
    ensure(0x0455B000, 0x1000)            # boot timing handoff (zero in test)
    ensure(0x01AF2C13, 4)                 # AF face-detection enabled flag
    ensure(0x01AF2C16, 4)                 # eye mode flag
    ensure(0x0127EC30, 4)                 # stock RTOS tick reader

    events: list[tuple[int, int, int, int, int]] = []
    fake_face = [False]
    fake_eye = [False]

    def hook(uc: Uc, address: int, _size: int, _ud: object) -> None:
        if address == LOG_EMIT:
            sp = uc.reg_read(UC_ARM_REG_SP)
            fifth = struct.unpack("<I", uc.mem_read(sp, 4))[0]
            events.append((uc.reg_read(UC_ARM_REG_R0),
                           uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2),
                           uc.reg_read(UC_ARM_REG_R3), fifth))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == (syms["ai_run_faceheaddet_v4"] & ~1) and fake_face[0]:
            # AiDetV4: cx=100, cy=80, h=60, face_q8=250, head_q8=10.
            uc.mem_write(syms["g_ro_dets"],
                         struct.pack("<hhhHH", 100, 80, 60, 250, 10))
            uc.reg_write(UC_ARM_REG_R0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == (syms["ai_run_eyehead_v4"] & ~1) and fake_eye[0]:
            uc.mem_write(syms["g_ro_eye"],
                         struct.pack("<HH7h2H", 200, 240, 100, 80, 60,
                                     112, 78, 88, 79, 200, 180))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    input_addr, stop = 0x06000000, 0x0601FFF0
    uc.mem_write(input_addr, b"\x80" * (640 * 480 * 2))
    uc.mem_write(0x01AF2C13, bytes((1,)))
    uc.mem_write(0x01AF2C16, bytes((1,)))
    uc.mem_write(0x0127EC30, struct.pack("<I", 0xE12FFF1E))  # bx lr
    uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
    uc.reg_write(UC_ARM_REG_LR, stop)
    uc.emu_start(syms["gfx_ai_af_readonly_init"], stop, count=20_000_000)

    # Confirm the declared extra BSS range was cleared.
    a0 = syms["__ai_bss_start"]
    a1 = syms["__ai_bss_end"]
    # The read-only image uses 0x2a29a BSS bytes; the opt-in pool-injection
    # state adds 16 bytes of request/freshness metadata in the same NOLOAD
    # segment.
    # V4.6.3 moved raw[24]/dets[8] into g_ws_c1, adding 704 bytes.
    if not (0x2A29A <= a1 - a0 <= 0x2A600):
        raise SystemExit(f"unexpected AI BSS size {a1 - a0:#x}")
    if any(uc.mem_read(a0, a1 - a0)):
        raise SystemExit("AI BSS was not cleared")

    fake_face[0] = True
    for request_id in (42, 42):
        uc.reg_write(UC_ARM_REG_R0, input_addr)
        uc.reg_write(UC_ARM_REG_R1, request_id)
        uc.reg_write(UC_ARM_REG_R2, 0)
        uc.reg_write(UC_ARM_REG_R3, 0)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_ai_af_readonly_frame"], stop, timeout=60_000_000)
    calls = struct.unpack("<I", uc.mem_read(syms["g_ro_calls"], 4))[0]
    seq = struct.unpack("<I", uc.mem_read(syms["g_ro_seq"], 4))[0]
    if calls != 2 or seq != 1:
        raise SystemExit(f"throttle state calls={calls} seq={seq}")
    if len(events) != 2 or events[0][0] != 0xE0 or events[1][0] != 0xE1:
        raise SystemExit(f"unexpected events {events}")
    e0, e1 = events
    if e0 != (0xE0, 1, 1, (100 << 16) | 80, (60 << 16) | 250):
        raise SystemExit(f"bad E0 {e0}")
    if e1[1] != 1:
        raise SystemExit(f"bad E1 {e1}")
    print(f"AI BSS clear 0x{a0:08x}..0x{a1:08x} OK")
    print(f"throttle calls={calls} inference seq={seq} OK")
    print(f"E0={e0}")
    print(f"E1={e1}")
    if "gfx_ai_af_xt4_inject_pool" in syms:
        pool, work = 0x06010000, 0x06011000
        inject = syms["gfx_ai_af_xt4_inject_pool"]
        def call_inject(request_id: int) -> int:
            uc.reg_write(UC_ARM_REG_R0, pool)
            uc.reg_write(UC_ARM_REG_R1, work)
            uc.reg_write(UC_ARM_REG_R2, request_id)
            uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
            uc.reg_write(UC_ARM_REG_LR, stop)
            uc.emu_start(inject, stop, timeout=20_000_000)
            return uc.reg_read(UC_ARM_REG_R0)

        # Stale request: refuses and does not log or write the pool.
        uc.mem_write(pool, b"\x00" * 64)
        uc.mem_write(work + 32, struct.pack("<I", 200))
        if call_inject(41) != 0 or any(uc.mem_read(pool, 64)):
            raise SystemExit("injection accepted a stale request")
        # Non-empty stock pool: refuses and preserves every byte.
        sentinel = b"\x01" + bytes(range(1, 64))
        uc.mem_write(pool, sentinel)
        if call_inject(42) != 0 or bytes(uc.mem_read(pool, 64)) != sentinel:
            raise SystemExit("injection overwrote a non-empty stock pool")
        # Empty pool + matching request: writes the expected candidate once.
        uc.mem_write(pool, b"\x00" * 64)
        if call_inject(42) != 1:
            raise SystemExit("injection refused an empty matching pool")
        values = struct.unpack("<IIIII", uc.mem_read(pool, 20))
        expected = (1, 3, 240, 68 * 128, 48 * 128)
        if values != expected:
            raise SystemExit(f"bad injected pool {values} != {expected}")
        if len(events) != 3 or events[2] != (0xE2, 1, 42, (3 << 16) | 64,
                                             (68 << 16) | 48):
            raise SystemExit(f"bad injection log {events[2:]}")
        # One-shot: the same request cannot inject twice.
        uc.mem_write(pool, b"\x00" * 64)
        if call_inject(42) != 0 or any(uc.mem_read(pool, 64)):
            raise SystemExit("injection was not one-shot")
        print(f"pool injection candidate={values} E2={events[2]} OK")

        # Exercise the actual linked wrapper call site: fresh inference on
        # request 43, stock 0x024CC948 stubbed to return, empty pool -> the
        # wrapper must call the AI pool injector using gfx_af3_runtime.requests
        # (offset 0x124 in this build).
        uc.mem_write(syms["g_ro_calls"], struct.pack("<I", 0))
        uc.reg_write(UC_ARM_REG_R0, input_addr)
        uc.reg_write(UC_ARM_REG_R1, 43)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_ai_af_readonly_frame"], stop, timeout=60_000_000)
        if "gfx_af3_runtime" not in syms:
            raise SystemExit("missing gfx_af3_runtime symbol")
        uc.mem_write(syms["gfx_af3_runtime"] + 0x124, struct.pack("<I", 43))
        ensure(0x024CC948, 4)
        uc.mem_write(0x024CC948, struct.pack("<I", 0xE12FFF1E))  # bx lr
        uc.mem_write(pool, b"\x00" * 64)
        uc.reg_write(UC_ARM_REG_R0, pool)
        uc.reg_write(UC_ARM_REG_R1, work)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_af3_native_eye_result"], stop, timeout=30_000_000)
        values = struct.unpack("<IIIII", uc.mem_read(pool, 20))
        if values != expected or events[-1][:3] != (0xE2, 2, 43):
            raise SystemExit(f"linked wrapper injection failed: {values} {events[-1]}")
        print(f"linked eye_result wrapper -> injection OK E2={events[-1]}")

    if "gfx_ai_af_xt4_apply_eye" in syms:
        if syms["gfx_ai_af_xt4_apply_eye"] & 1 != 1:
            raise SystemExit("AI eye hook symbol lacks Thumb interworking bit")
        if args.eye_window_elf:
            with args.eye_window_elf.open("rb") as ef:
                ee = ELFFile(ef)
                text = ee.get_section_by_name(".text")
                code = text.data()
                base = int(text["sh_addr"])
            expected = syms["gfx_ai_af_xt4_apply_eye"]
            built: dict[int, int] = {}
            hook_call_seen = False
            for off in range(0, min(len(code), 64), 4):
                w = struct.unpack_from("<I", code, off)[0]
                if (w & 0x0FF00000) == 0x03000000:  # ARM movw
                    rd = (w >> 12) & 15
                    built[rd] = ((w >> 16) & 15) << 12 | (w & 0xFFF)
                elif (w & 0x0FF00000) == 0x03400000:  # ARM movt
                    rd = (w >> 12) & 15
                    built[rd] = (built.get(rd, 0) & 0xFFFF) | \
                        ((((w >> 16) & 15) << 12 | (w & 0xFFF)) << 16)
                elif (w & 0xFFFFFFF0) == 0xE12FFF30:  # ARM blx rX
                    if built.get(w & 15) == expected:
                        hook_call_seen = True
            if not hook_call_seen:
                raise SystemExit(
                    f"eye window ELF does not blx to expected Thumb hook "
                    f"{expected:#x} (base {base:#x})")
            print(f"eye window ELF blx target={expected:#x} (Thumb bit set) OK")
        apply_eye = syms["gfx_ai_af_xt4_apply_eye"]
        desc, output = 0x06012000, 0x06013000
        fake_eye[0] = True

        def run_frame(request_id: int) -> None:
            uc.reg_write(UC_ARM_REG_R0, input_addr)
            uc.reg_write(UC_ARM_REG_R1, request_id)
            uc.reg_write(UC_ARM_REG_R2, 0)
            uc.reg_write(UC_ARM_REG_R3, 0)
            uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
            uc.reg_write(UC_ARM_REG_LR, stop)
            uc.emu_start(syms["gfx_ai_af_readonly_frame"], stop,
                         timeout=60_000_000)

        def call_apply(status: int) -> int:
            # 6 AAPCS args: r0..r3 plus output/status at [sp], [sp+4].
            stack = 0x0601F000 - 8
            uc.mem_write(stack, struct.pack("<II", output, status))
            uc.reg_write(UC_ARM_REG_R0, desc)
            uc.reg_write(UC_ARM_REG_R1, input_addr)
            uc.reg_write(UC_ARM_REG_R2, 640)
            uc.reg_write(UC_ARM_REG_R3, 480)
            uc.reg_write(UC_ARM_REG_SP, stack)
            uc.reg_write(UC_ARM_REG_LR, stop)
            uc.emu_start(apply_eye, stop, timeout=20_000_000)
            return uc.reg_read(UC_ARM_REG_R0)

        uc.mem_write(desc, b"\x00" * 192)
        uc.mem_write(desc + 6, struct.pack("<HH", 100, 80))
        uc.mem_write(output, struct.pack("<4H", 5, 6, 7, 8))

        # Fresh sampled request 44 with deterministic high-confidence eyes.
        uc.mem_write(syms["g_ro_calls"], struct.pack("<I", 0))
        run_frame(44)
        if call_apply(0) != 0 or \
                struct.unpack("<4H", uc.mem_read(output, 8)) != (5, 6, 7, 8):
            raise SystemExit("eye injection ignored original_status=0")
        if call_apply(1) != 1:
            raise SystemExit("eye injection rejected a matching fresh sample")
        got = struct.unpack("<4H", uc.mem_read(output, 8))
        if got != (112, 78, 88, 79):
            raise SystemExit(f"bad injected eyes {got}")
        if events[-1] != (0xE8, 44, (112 << 16) | 78, (88 << 16) | 79,
                          (200 << 16) | 240):
            raise SystemExit(f"bad E8 {events[-1]}")
        e8_event = events[-1]
        # One-shot: a second call must leave a sentinel output untouched.
        uc.mem_write(output, struct.pack("<4H", 21, 22, 23, 24))
        if call_apply(1) != 0 or \
                struct.unpack("<4H", uc.mem_read(output, 8)) != (21, 22, 23, 24):
            raise SystemExit("eye injection was not one-shot")

        # A newer prepare request without a new AI sample invalidates the
        # older sample even though g_ro_calls has not reached another sample.
        uc.mem_write(syms["g_ro_calls"], struct.pack("<I", 0))
        run_frame(45)
        run_frame(46)  # throttled, but advances g_ai_current_req
        if call_apply(1) != 0:
            raise SystemExit("eye injection accepted a stale request")

        # Descriptor center mismatch is refused and logged as E9.
        uc.mem_write(syms["g_ro_calls"], struct.pack("<I", 0))
        run_frame(47)
        uc.mem_write(desc + 6, struct.pack("<HH", 400, 80))
        before = len(events)
        if call_apply(1) != 0 or len(events) != before + 1 or \
                events[-1][0] != 0xE9:
            raise SystemExit("eye injection accepted a mismatched descriptor")
        print(f"eye output injection OK E8={e8_event} reject={events[-1]}")
    print("read-only AI AF adapter test OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
