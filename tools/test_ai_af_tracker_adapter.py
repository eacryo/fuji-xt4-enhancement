#!/usr/bin/env python3
"""Unicorn test for the X-T4 tracker-mode AI adapter.

Stubs FaceHeadDet/EyeHead with deterministic results, then checks:
  - Face -> eye verification -> lock transition;
  - single-core Core3 mimic / eye selection and E8 output;
  - pool candidate generation;
  - descriptor mismatch rejection;
  - AF enable / eye-mode / suspend runtime gating.
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

LOG_EMIT = 0x00895A58


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--elf", type=Path, required=True)
    args = ap.parse_args()
    raw = args.elf.read_bytes()
    with args.elf.open("rb") as f:
        elf = ELFFile(f)
        syms = {s.name: int(s["st_value"])
                for s in elf.get_section_by_name(".symtab").iter_symbols() if s.name}
        segs = [(int(s["p_vaddr"]), int(s["p_memsz"]),
                 raw[int(s["p_offset"]):int(s["p_offset"]) + int(s["p_filesz"])])
                for s in elf.iter_segments()
                if s["p_type"] == "PT_LOAD" and int(s["p_memsz"])]

    required = ("gfx_ai_af_readonly_frame", "gfx_ai_af_xt4_apply_eye",
                "gfx_ai_af_xt4_inject_pool", "gfx_ai_af_set_suspended",
                "ai_tracker_v4_c1_step", "ai_tracker_v4_c3_step")
    for name in required:
        if name not in syms:
            raise SystemExit(f"missing tracker test symbol {name}")

    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mapped: set[int] = set()
    def ensure(addr: int, size: int) -> None:
        a0, a1 = addr & ~0xFFF, (addr + size + 0xFFF) & ~0xFFF
        for page in range(a0, a1, 0x1000):
            if page not in mapped:
                uc.mem_map(page, 0x1000, UC_PROT_ALL)
                mapped.add(page)
    for addr, memsz, data in segs:
        ensure(addr, memsz)
        if data:
            uc.mem_write(addr, data)
    for addr, size in ((0x895000, 0x1000), (0x06000000, 0x200000),
                       (0x01AF2C13, 4), (0x0127EC30, 4), (0x0007A55C, 4),
                       (0x045F0000, 0x1000)):
        ensure(addr, size)

    events: list[tuple[int, int, int, int, int]] = []
    fake_face = [True]
    good_eye = [True]
    tick = [100]
    eye_calls = [0]
    face_calls = [0]
    fn_original_calls = [0]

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
        elif address == 0x0127EC30:
            tick[0] += 1
            uc.mem_write(uc.reg_read(UC_ARM_REG_R0), struct.pack("<I", tick[0]))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == 0x01FAF9B8:
            fn_original_calls[0] += 1
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == (syms["ai_run_faceheaddet_v4"] & ~1):
            face_calls[0] += 1
            if fake_face[0]:
                uc.mem_write(uc.reg_read(UC_ARM_REG_R1),
                             struct.pack("<hhhHH", 100, 80, 60, 250, 10))
                uc.reg_write(UC_ARM_REG_R0, 1)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif address == (syms["ai_run_eyehead_v4"] & ~1):
            eye_calls[0] += 1
            cx, cy, h = (uc.reg_read(UC_ARM_REG_R1),
                         uc.reg_read(UC_ARM_REG_R2),
                         uc.reg_read(UC_ARM_REG_R3))
            res_ptr = struct.unpack("<I", uc.mem_read(
                uc.reg_read(UC_ARM_REG_SP), 4))[0]
            uc.mem_write(res_ptr, struct.pack(
                "<HH7h2H", 200, 240, cx, cy, h,
                cx + 8, cy - 2, cx - 8, cy - 1,
                200 if good_eye[0] else 0, 180 if good_eye[0] else 0))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook)
    ensure(0x01FAF9B8, 4)
    uc.mem_write(0x01FAF9B8, struct.pack("<I", 0xE12FFF1E))  # bx lr fallback
    input_addr, stop = 0x06000000, 0x0601FFF0
    uc.mem_write(input_addr, b"\x80" * (640 * 480 * 2))
    uc.mem_write(0x01AF2C13, bytes((1,)))  # AF face-detection enabled
    uc.mem_write(0x01AF2C16, bytes((1,)))  # eye mode = Auto
    uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
    uc.reg_write(UC_ARM_REG_LR, stop)
    uc.emu_start(syms["gfx_ai_af_readonly_init"], stop, count=20_000_000)
    if any(uc.mem_read(syms["__ai_bss_start"],
                       syms["__ai_bss_end"] - syms["__ai_bss_start"])):
        raise SystemExit("AI BSS not cleared")

    def frame(request_id: int, ax: int = 100, ay: int = 80) -> None:
        uc.reg_write(UC_ARM_REG_R0, input_addr)
        uc.reg_write(UC_ARM_REG_R1, request_id)
        uc.reg_write(UC_ARM_REG_R2, ax)
        uc.reg_write(UC_ARM_REG_R3, ay)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_ai_af_readonly_frame"], stop,
                     timeout=60_000_000)

    desc, output, pool, work = (0x06011000, 0x06012000,
                                0x06013000, 0x06014000)
    def write_desc(cx: int = 100, cy: int = 80) -> None:
        uc.mem_write(desc, b"\x00" * 192)
        uc.mem_write(desc + 6, struct.pack("<HH", cx, cy))
    write_desc()
    uc.mem_write(work + 32, struct.pack("<I", 200))

    def apply_eye(req: int) -> int:
        stack = 0x0601F000 - 8
        uc.mem_write(stack, struct.pack("<II", output, 1))
        uc.reg_write(UC_ARM_REG_R0, desc)
        uc.reg_write(UC_ARM_REG_R1, input_addr)
        uc.reg_write(UC_ARM_REG_R2, 640)
        uc.reg_write(UC_ARM_REG_R3, 480)
        uc.reg_write(UC_ARM_REG_SP, stack)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_ai_af_xt4_apply_eye"], stop,
                     timeout=20_000_000)
        return uc.reg_read(UC_ARM_REG_R0)

    def inject(req: int) -> tuple[int, tuple[int, ...]]:
        uc.reg_write(UC_ARM_REG_R0, pool)
        uc.reg_write(UC_ARM_REG_R1, work)
        uc.reg_write(UC_ARM_REG_R2, req)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.emu_start(syms["gfx_ai_af_xt4_inject_pool"], stop,
                     timeout=20_000_000)
        return (uc.reg_read(UC_ARM_REG_R0),
                struct.unpack("<IIIII", uc.mem_read(pool, 20)))

    # Frame 1: unlocked face candidate becomes pending (no E0 target yet).
    frame(1)
    if face_calls[0] != 1:
        raise SystemExit(f"frame1 did not run face detection: {face_calls[0]} "
                         f"events={events[-5:]}")
    if events[-2][:3] != (0xE0, 1, 0):
        raise SystemExit(f"frame1 did not produce empty E0: {events[-3:]}")
    # Full-autonomous gate: while scanning (no locked target), an active AI
    # request must suppress a non-empty stock pool.
    uc.mem_write(pool, b"\x01" + b"\xaa" * 63)
    ret, vals = inject(1)
    if ret != 2 or vals[0] != 0:
        raise SystemExit(f"unlocked scan did not suppress stock pool: {ret} {vals}")
    # Frame 2: pending eye verification locks the target.
    frame(2)
    if events[-2][:3] != (0xE0, 2, 1):
        raise SystemExit(f"frame2 did not lock: {events[-3:]}")
    if events[-1][0] != 0xEA:
        raise SystemExit(f"missing EA tracker event: {events[-1]}")

    # Pool injection should now offer the tracked box at request 2.
    uc.mem_write(pool, b"\x00" * 64)
    ret, vals = inject(2)
    if ret != 1 or vals != (1, 3, 240, 68 * 128, 48 * 128):
        raise SystemExit(f"tracker pool inject bad: {ret} {vals}")
    if events[-1][0] != 0xE2:
        raise SystemExit("tracker pool injection did not log E2")

    # Eye output from the Core3 mimic on the initial lock.
    uc.mem_write(output, b"\x00" * 8)
    if apply_eye(2) != 1:
        raise SystemExit("apply_eye refused locked request 2")
    got = struct.unpack("<4H", uc.mem_read(output, 8))
    if got != (108, 78, 0, 0):
        raise SystemExit(f"bad tracker eye output req2: {got}")
    if events[-1][0] != 0xE8 or events[-2][0] != 0xE1:
        raise SystemExit("missing E1/E8 after eye application")

    # Frame 3: Core3 ACK promotes to the c3_active fast path; descriptor
    # mismatch must be rejected, then the matching descriptor succeeds.
    frame(3)
    if events[-2][:3] != (0xE0, 3, 1):
        raise SystemExit("frame3 lost lock")
    # A locked tracker must take over a non-empty stock pool consistently.
    uc.mem_write(pool, b"\x01" + b"\xaa" * 63)
    ret, vals = inject(3)
    if ret != 1 or vals != (1, 3, 240, 68 * 128, 48 * 128):
        raise SystemExit(f"tracker did not override non-empty pool: {ret} {vals}")
    write_desc(300, 300)
    uc.mem_write(output, struct.pack("<4H", 9, 8, 7, 6))
    if apply_eye(3) != 0 or \
            struct.unpack("<4H", uc.mem_read(output, 8)) != (9, 8, 7, 6):
        raise SystemExit("mismatch descriptor overwrote output")
    if events[-1][0] != 0xE9:
        raise SystemExit("mismatch did not log E9")
    write_desc()
    if apply_eye(3) != 1:
        raise SystemExit("matching descriptor on frame3 refused")
    got = struct.unpack("<4H", uc.mem_read(output, 8))
    if got != (108, 78, 0, 0):
        raise SystemExit(f"bad tracker eye output req3: {got}")

    # Switch eye mode to Right (2): Core3 select must choose e1 pair.
    uc.mem_write(0x01AF2C16, bytes((2,)))
    frame(4)
    uc.mem_write(output, b"\x00" * 8)
    if apply_eye(4) != 1:
        raise SystemExit("Right eye mode injection failed")
    got = struct.unpack("<4H", uc.mem_read(output, 8))
    if got != (0, 0, 92, 79):
        raise SystemExit(f"Right eye mode output wrong: {got}")

    # Tracker status=2 (head-only, no visible eyes): c3_step must run into a
    # temporary buffer and apply_eye must preserve the stock output.
    good_eye[0] = False
    frame(5)
    uc.mem_write(output, struct.pack("<4H", 31, 32, 33, 34))
    mark = len(events)
    if apply_eye(5) != 0 or \
            struct.unpack("<4H", uc.mem_read(output, 8)) != (31, 32, 33, 34):
        raise SystemExit("head-only/rejected c3 result overwrote stock output")
    if not any(ev[0] == 0xF2 and ev[2] == 2 for ev in events[mark:]):
        raise SystemExit(f"missing F2 head-only rejection: {events[mark:]}")

    # Runtime gating: AF disabled -> no E0/EA; eye mode disabled -> no E0/EA;
    # suspend hook -> no E0/EA, and stale eye sample cannot apply.
    mark = len(events)
    uc.mem_write(0x01AF2C16, bytes((1,)))
    uc.mem_write(0x01AF2C13, bytes((0,)))
    frame(6)
    if any(ev[0] in (0xE0, 0xEA, 0xE8) for ev in events[mark:]) or \
            events[-1][0] != 0xEB or events[-1][2:] != (0, 1, 0):
        raise SystemExit(f"AF-disable gate failed: {events[mark:]}")
    if apply_eye(6) != 0:
        raise SystemExit("stale eye applied while AF disabled")

    mark = len(events)
    uc.mem_write(0x01AF2C13, bytes((1,)))
    uc.mem_write(0x01AF2C16, bytes((0,)))
    frame(7)
    if any(ev[0] in (0xE0, 0xEA) for ev in events[mark:]):
        raise SystemExit(f"eye-mode-disable gate failed: {events[mark:]}")

    uc.mem_write(0x01AF2C16, bytes((1,)))
    def set_suspended(value: int) -> None:
        uc.reg_write(UC_ARM_REG_R0, value)
        uc.reg_write(UC_ARM_REG_LR, stop)
        uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
        uc.emu_start(syms["gfx_ai_af_set_suspended"], stop, timeout=10_000_000)

    set_suspended(1)
    mark = len(events)
    frame(8)
    if any(ev[0] in (0xE0, 0xEA) for ev in events[mark:]):
        raise SystemExit(f"suspend gate failed: {events[mark:]}")
    set_suspended(0)
    frame(9)  # re-enable logs active gate and resumes tracker from reset
    if not any(ev[0] == 0xEB and ev[2:] == (1, 1, 0)
               for ev in events[mark:]):
        raise SystemExit(f"re-enable did not log active gate: {events[mark:]}")
    set_suspended(1)
    mark = len(events)
    frame(10)
    if any(ev[0] in (0xE0, 0xEA) for ev in events[mark:]) or \
            events[-1] != (0xEB, 10, 1, 1, 1):
        raise SystemExit(f"suspend transition failed: {events[mark:]}")

    if "gfx_ai_af_fn_bridge" in syms:
        bridge = syms["gfx_ai_af_fn_bridge"]
        mode_addr = syms["g_ai_af_mode"]
        def call_bridge(event: int) -> int:
            uc.reg_write(UC_ARM_REG_R0, event)
            uc.reg_write(UC_ARM_REG_LR, stop)
            uc.reg_write(UC_ARM_REG_SP, 0x0601F000)
            uc.emu_start(bridge, stop, timeout=10_000_000)
            return uc.mem_read(mode_addr, 1)[0]

        before_mode = uc.mem_read(mode_addr, 1)[0]
        mark = len(events)
        after_mode = call_bridge(0)
        if fn_original_calls[0] != 1 or after_mode != ((before_mode + 1) % 3):
            raise SystemExit("Fn bridge failed to call stock handler/toggle mode")
        if not any(ev[0] == 0xF3 for ev in events[mark:]):
            raise SystemExit("Fn mode toggle did not log F3")
        after_up = call_bridge(0x800)
        if fn_original_calls[0] != 2 or after_up != after_mode:
            raise SystemExit("Fn bridge toggled on key-up")
        # Cycle to OFF (pet -> off) and confirm the next prepare is gated out.
        call_bridge(0)
        if uc.mem_read(mode_addr, 1)[0] != 2:
            raise SystemExit("Fn bridge did not reach OFF mode")
        set_suspended(0)
        mark = len(events)
        frame(11)
        if any(ev[0] in (0xE0, 0xEA, 0xE1, 0xE8) for ev in events[mark:]):
            raise SystemExit("OFF mode did not gate AI")
        call_bridge(0)  # back to human
        if uc.mem_read(mode_addr, 1)[0] != 0:
            raise SystemExit("Fn bridge did not cycle back to HUMAN")
        print("Fn bridge human/pet/off cycle and key-up filter OK")

    pool_state_syms = (
        "g_ai_active", "g_ai_valid", "g_ai_req", "g_ai_cx", "g_ai_cy",
        "g_ai_h", "g_ai_af_mode",
    )
    if all(name in syms for name in pool_state_syms):
        mode_addr = syms["g_ai_af_mode"]
        uc.mem_write(mode_addr, b"\x00")
        uc.mem_write(syms["g_ai_active"], b"\x01")
        uc.mem_write(syms["g_ai_cx"], struct.pack("<h", 320))
        uc.mem_write(syms["g_ai_cy"], struct.pack("<h", 240))
        size_req = 0x12345

        def inject_height(height: int, cx: int = 320) -> int:
            uc.mem_write(syms["g_ai_cx"], struct.pack("<h", cx))
            uc.mem_write(syms["g_ai_h"], struct.pack("<h", height))
            uc.mem_write(syms["g_ai_valid"], b"\x01")
            uc.mem_write(syms["g_ai_req"], struct.pack("<I", size_req))
            uc.mem_write(pool, b"\x00" * 64)
            ret, vals = inject(size_req)
            if ret != 1:
                raise SystemExit(f"hysteresis inject failed at h={height}: {ret}")
            return vals[1]

        # 115 px is exactly the 102/128 boundary.  A 1-px wobble must not
        # immediately switch the seed class; only crossing the +/-8 px band
        # may change it.
        checks = [
            (115, 5, 320), (116, 5, 320), (120, 5, 320), (124, 6, 320),
            (120, 6, 320), (110, 6, 320), (106, 5, 320),
            # A different target center resets the class and re-quantizes.
            (116, 6, 500), (115, 6, 500), (106, 5, 500),
        ]
        for height, want, cx in checks:
            got = inject_height(height, cx)
            if got != want:
                raise SystemExit(
                    f"pool size hysteresis h={height} cx={cx}: got k={got}, "
                    f"expected {want}")
        print("pool seed size hysteresis across the 102/128 boundary OK")

    print(f"tracker face calls={face_calls[0]} eye calls={eye_calls[0]}")
    print("tracker lock, pool, eye selection, E8/E9 and runtime gates OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
