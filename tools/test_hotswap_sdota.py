#!/usr/bin/env python3
"""Offline regression for the camera-side SD_OTA file writer.

The firmware builds hs_sdota_write_file() as a normal ARM function that calls
fixed-address stock FileX wrappers and hs_sock_recv_all().  This test loads
hotswap.elf into Unicorn, replaces those callees with small Python stubs, and
exercises the create/overwrite/partial-write/CRC/error paths without touching
a camera or an SD card.
"""
from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

# Stock synchronous FileX wrappers in X-T4 2.12.  The open/close/write/seek
# wrappers are already used by the SD logger and hot-swap controller.
XT4_SYNC_OPEN = 0x0127A55C
XT4_SYNC_CLOSE = 0x0127A658
XT4_SYNC_WRITE = 0x0127A728
XT4_SYNC_SEEK = 0x0127A78C
XT4_SYNC_READ = 0x0127A6C4
XT4_FS_MOUNTED = 0x01279528
CARD_LOCK_PAGE = 0x00897000

PAGE = 0x1000
STACK_BASE = 0x30000000
STACK_SIZE = 0x20000
STACK_TOP = STACK_BASE + STACK_SIZE - 0x100
SENTINEL = STACK_BASE + STACK_SIZE - 0x40
PATH_ADDR = STACK_BASE + 0x1000
BIG_FILE = 10000  # > 2 * 4096, so chunk boundaries are exercised
LOG_STUB_BASE = 0x00895000
LOG_STUB_SIZE = 0x2000


def page_down(value: int) -> int:
    return value & ~(PAGE - 1)


def page_up(value: int) -> int:
    return (value + PAGE - 1) & ~(PAGE - 1)


class Firmware:
    def __init__(self, path: Path) -> None:
        with path.open("rb") as stream:
            elf = ELFFile(stream)
            self.segments = []
            for segment in elf.iter_segments():
                if segment["p_type"] != "PT_LOAD":
                    continue
                vaddr = int(segment["p_vaddr"])
                memsz = int(segment["p_memsz"])
                filesz = int(segment["p_filesz"])
                data = bytes(segment.data()[:filesz]) if filesz else b""
                if memsz:
                    self.segments.append((vaddr, memsz, data))
            symtab = elf.get_section_by_name(".symtab")
            if symtab is None:
                raise SystemExit(f"{path}: no .symtab (need an unstripped hotswap.elf)")
            symbols = {sym.name: int(sym["st_value"]) for sym in symtab.iter_symbols()
                       if sym.name}
        for needed in ("hs_sdota_write_file", "hs_net_delta", "hs_sock_recv_all", "hs_sock_send_all"):
            if needed not in symbols:
                raise SystemExit(f"{path}: missing symbol {needed}; rebuild hotswap.elf")
        self.sdota_write_file = symbols["hs_sdota_write_file"]
        self.recv_all = symbols["hs_sock_recv_all"]
        self.send_all = symbols["hs_sock_send_all"]
        self.net_delta = symbols["hs_net_delta"]

    def map_into(self, uc: Uc) -> None:
        mapped: set[int] = set()

        def ensure(start: int, size: int) -> None:
            for page in range(page_down(start), page_up(start + size), PAGE):
                if page not in mapped:
                    uc.mem_map(page, PAGE, UC_PROT_ALL)
                    mapped.add(page)

        for vaddr, memsz, data in self.segments:
            ensure(vaddr, memsz)
            if data:
                uc.mem_write(vaddr, data)
        for start, size in (
            (XT4_SYNC_OPEN, PAGE),
            (XT4_SYNC_READ, PAGE),
            (XT4_FS_MOUNTED, PAGE),
            (CARD_LOCK_PAGE, PAGE),
            (STACK_BASE, STACK_SIZE),
        ):
            ensure(start, size)
        ensure(LOG_STUB_BASE, LOG_STUB_SIZE)
        uc.mem_write(CARD_LOCK_PAGE, b"\0" * PAGE)
        # hs_log_event may call the fixed logger entry on a write-failure
        # diagnostic.  Return immediately from anything in the logger range.
        uc.mem_write(LOG_STUB_BASE,
                     struct.pack("<I", 0xE12FFF1E) * (LOG_STUB_SIZE // 4))
        # Every intercepted callee returns with bx lr before the Python hook
        # supplies its result in r0.
        for addr in (self.recv_all, self.send_all, XT4_SYNC_OPEN, XT4_SYNC_CLOSE,
                     XT4_SYNC_WRITE, XT4_SYNC_SEEK, XT4_SYNC_READ, XT4_FS_MOUNTED):
            uc.mem_write(addr, struct.pack("<I", 0xE12FFF1E))


class Scenario:
    def __init__(
        self,
        *,
        existing: dict[str, bytes] | None = None,
        close_fail_handles: set[int] | None = None,
        seek_fail_handles: set[int] | None = None,
        write_fail_handles: set[int] | None = None,
        create_fail: bool = False,
        open_existing_fail: bool = False,
        mode1_existing_fail: bool = False,
        probe_close_fail: bool = False,
        recv_fail_after: int | None = None,
        max_write: int | None = None,
    ) -> None:
        self.files: dict[str, bytes] = dict(existing or {})
        self.close_fail_handles = close_fail_handles or set()
        self.seek_fail_handles = seek_fail_handles or set()
        self.write_fail_handles = write_fail_handles or set()
        self.create_fail = create_fail
        self.open_existing_fail = open_existing_fail
        self.mode1_existing_fail = mode1_existing_fail
        self.probe_close_fail = probe_close_fail
        self.recv_fail_after = recv_fail_after
        self.max_write = max_write
        self.next_handle = 0x200
        self.handles: dict[int, str] = {}
        self.handle_modes: dict[int, int] = {}
        self.positions: dict[int, int] = {}
        self.open_calls: list[tuple[str, int]] = []
        self.close_calls: list[int] = []
        self.seek_calls: list[int] = []
        self.write_calls: list[tuple[int, int]] = []
        self.data = b""
        self.received = 0
        self.progress_frames: list[tuple[int, int, int, int]] = []
        self.sent_payloads: list[bytes] = []

    def path_at(self, uc: Uc, addr: int) -> str:
        raw = uc.mem_read(addr, 128).split(b"\0", 1)[0]
        return raw.decode("ascii", "replace")

    def make_hook(self, fw: Firmware, uc: Uc):
        def hook(uc: Uc, address: int, size: int, user_data) -> None:
            if address == fw.send_all:
                fd = uc.reg_read(UC_ARM_REG_R0)
                buf = uc.reg_read(UC_ARM_REG_R1)
                length = uc.reg_read(UC_ARM_REG_R2)
                if fd == 0x55:
                    payload = bytes(uc.mem_read(buf, length))
                    self.sent_payloads.append(payload)
                    if length >= 16:
                        self.progress_frames.append(struct.unpack("<4I", payload[:16]))
                uc.reg_write(UC_ARM_REG_R0, 1)
                return
            if address == XT4_FS_MOUNTED:
                uc.reg_write(UC_ARM_REG_R0, 4)
                return
            if address == fw.recv_all:
                fd = uc.reg_read(UC_ARM_REG_R0)
                buf = uc.reg_read(UC_ARM_REG_R1)
                length = uc.reg_read(UC_ARM_REG_R2)
                if fd != 0x55:
                    uc.reg_write(UC_ARM_REG_R0, 0)
                    return
                if self.recv_fail_after is not None and self.received >= self.recv_fail_after:
                    uc.reg_write(UC_ARM_REG_R0, 0)
                    return
                take = min(length, len(self.data) - self.received)
                if take <= 0:
                    uc.reg_write(UC_ARM_REG_R0, 0)
                    return
                uc.mem_write(buf, self.data[self.received:self.received + take])
                self.received += take
                uc.reg_write(UC_ARM_REG_R0, 1)
                return

            if address == XT4_SYNC_OPEN:
                path = self.path_at(uc, uc.reg_read(UC_ARM_REG_R0))
                mode = uc.reg_read(UC_ARM_REG_R1)
                self.open_calls.append((path, mode))
                if mode == 0:
                    if path in self.files:
                        handle = self.next_handle
                        self.next_handle += 1
                        self.handles[handle] = path
                        self.handle_modes[handle] = 0
                        uc.reg_write(UC_ARM_REG_R0, handle)
                    else:
                        uc.reg_write(UC_ARM_REG_R0, 0)
                elif mode == 1:
                    if self.create_fail or (path in self.files and self.mode1_existing_fail):
                        uc.reg_write(UC_ARM_REG_R0, 0)
                    else:
                        handle = self.next_handle
                        self.next_handle += 1
                        self.handles[handle] = path
                        self.handle_modes[handle] = 1
                        self.positions[handle] = 0
                        self.files[path] = b""
                        uc.reg_write(UC_ARM_REG_R0, handle)
                elif mode in (2, 3):
                    if self.open_existing_fail or path not in self.files:
                        uc.reg_write(UC_ARM_REG_R0, 0)
                    else:
                        handle = self.next_handle
                        self.next_handle += 1
                        self.handles[handle] = path
                        self.handle_modes[handle] = mode
                        self.positions[handle] = len(self.files[path]) if mode == 2 else 0
                        uc.reg_write(UC_ARM_REG_R0, handle)
                else:
                    uc.reg_write(UC_ARM_REG_R0, 0)
                return

            if address == XT4_SYNC_CLOSE:
                handle = uc.reg_read(UC_ARM_REG_R0)
                self.close_calls.append(handle)
                fail = (handle in self.close_fail_handles or
                        (self.probe_close_fail and self.handle_modes.get(handle) == 0))
                uc.reg_write(UC_ARM_REG_R0, 1 if fail else 0)
                return

            if address == XT4_SYNC_READ:
                handle = uc.reg_read(UC_ARM_REG_R0)
                length = uc.reg_read(UC_ARM_REG_R1)
                buf = uc.reg_read(UC_ARM_REG_R2)
                path = self.handles.get(handle)
                if path is None:
                    uc.reg_write(UC_ARM_REG_R0, -1 & 0xFFFFFFFF)
                    return
                current = self.files.get(path, b"")
                position = self.positions.get(handle, 0)
                payload = current[position:position + length]
                uc.mem_write(buf, payload)
                self.positions[handle] = position + len(payload)
                uc.reg_write(UC_ARM_REG_R0, len(payload))
                return

            if address == XT4_SYNC_SEEK:
                handle = uc.reg_read(UC_ARM_REG_R0)
                # AAPCS pads the 64-bit offset: r1 is unused padding, the
                # offset is in r2:r3 and whence is the first stack argument.
                offset = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
                whence = struct.unpack("<I", uc.mem_read(uc.reg_read(UC_ARM_REG_SP), 4))[0]
                self.seek_calls.append(handle)
                fail = handle in self.seek_fail_handles or whence != 0 or handle not in self.handles
                if not fail:
                    path = self.handles[handle]
                    if offset > len(self.files.get(path, b"")):
                        fail = True
                    else:
                        self.positions[handle] = offset
                uc.reg_write(UC_ARM_REG_R0, 1 if fail else 0)
                return

            if address == XT4_SYNC_WRITE:
                handle = uc.reg_read(UC_ARM_REG_R0)
                length = uc.reg_read(UC_ARM_REG_R1)
                data_addr = uc.reg_read(UC_ARM_REG_R2)
                self.write_calls.append((handle, length))
                if handle in self.write_fail_handles:
                    uc.reg_write(UC_ARM_REG_R0, -1 & 0xFFFFFFFF)
                    return
                take = length if self.max_write is None else min(length, self.max_write)
                payload = bytes(uc.mem_read(data_addr, take))
                path = self.handles.get(handle)
                if path is None:
                    uc.reg_write(UC_ARM_REG_R0, -1 & 0xFFFFFFFF)
                    return
                current = self.files.get(path, b"")
                position = self.positions.get(handle, len(current))
                self.files[path] = current[:position] + payload + current[position + take:]
                self.positions[handle] = position + take
                uc.reg_write(UC_ARM_REG_R0, take)
                return

        return hook


def run_case(
    fw: Firmware,
    *,
    name: str,
    data: bytes,
    expected_crc: int,
    path: str = "A:\\FFBOOT.BIN",
    scenario: Scenario | None = None,
    expect_rc: int,
    existing: dict[str, bytes] | None = None,
    expect_files: dict[str, bytes] | None = None,
    expect_open_modes: list[int] | None = None,
    expect_close_count: int | None = None,
    expect_seek_count: int | None = None,
) -> None:
    sc = scenario or Scenario(existing=existing)
    sc.data = data
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    fw.map_into(uc)
    uc.mem_write(PATH_ADDR, path.encode("ascii") + b"\0")
    uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    uc.reg_write(UC_ARM_REG_R0, PATH_ADDR)
    uc.reg_write(UC_ARM_REG_R1, len(data))
    uc.reg_write(UC_ARM_REG_R2, expected_crc)
    uc.reg_write(UC_ARM_REG_R3, 0x55)
    uc.hook_add(UC_HOOK_CODE, sc.make_hook(fw, uc))
    uc.emu_start(fw.sdota_write_file, SENTINEL, count=20_000_000)
    rc = uc.reg_read(UC_ARM_REG_R0)
    if rc != expect_rc:
        raise AssertionError(f"{name}: rc={rc}, expected {expect_rc}")
    if expect_files is not None:
        if sc.files != expect_files:
            raise AssertionError(
                f"{name}: files {[(k, len(v)) for k, v in sc.files.items()]}, "
                f"expected {[(k, len(v)) for k, v in expect_files.items()]}"
            )
    if expect_open_modes is not None:
        modes = [mode for _, mode in sc.open_calls]
        if modes != expect_open_modes:
            raise AssertionError(f"{name}: open modes {modes}, expected {expect_open_modes}")
    if expect_close_count is not None and len(sc.close_calls) != expect_close_count:
        raise AssertionError(
            f"{name}: close calls {sc.close_calls}, expected count {expect_close_count}"
        )
    if expect_seek_count is not None and len(sc.seek_calls) != expect_seek_count:
        raise AssertionError(
            f"{name}: seek calls {sc.seek_calls}, expected count {expect_seek_count}"
        )
    print(f"PASS {name}")


def run_delta(fw: Firmware, delta: bytes, files: dict[str, bytes], *, expect_status: int,
              expect_files: dict[str, bytes]) -> Scenario:
    sc = Scenario(existing=dict(files))
    sc.data = delta
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    fw.map_into(uc)
    uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
    uc.reg_write(UC_ARM_REG_LR, SENTINEL)
    uc.reg_write(UC_ARM_REG_R0, 0x55)
    uc.hook_add(UC_HOOK_CODE, sc.make_hook(fw, uc))
    uc.emu_start(fw.net_delta, SENTINEL, count=40_000_000)
    small = [payload for payload in sc.sent_payloads if len(payload) == 4]
    if small:
        got = struct.unpack("<I", small[-1])[0]
        if got != expect_status:
            raise AssertionError(f"delta status {got}, expected {expect_status}")
    elif expect_status == 0:
        raise AssertionError("delta sent no final status")
    if sc.files != expect_files:
        raise AssertionError(
            f"delta files differ: {[(k, len(v)) for k, v in sc.files.items()]}, "
            f"expected {[(k, len(v)) for k, v in expect_files.items()]}"
        )
    return sc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hotswap-elf", type=Path, required=True,
                        help="unstripped hotswap.elf from a GFX_HOTSWAP=1 build")
    args = parser.parse_args()
    fw = Firmware(args.hotswap_elf)

    small = b"X-T4 SD_OTA test image\n" * 200
    small_crc = zlib.crc32(small) & 0xFFFFFFFF
    big = bytes((i * 37 + 11) & 0xFF for i in range(BIG_FILE))
    big_crc = zlib.crc32(big) & 0xFFFFFFFF
    path = "A:\\FFBOOT.BIN"

    # Creation path: mode 1 creates, seek 0 is issued, 4 KiB chunks are written
    # and the received bytes close with a matching CRC.
    sc = Scenario()
    run_case(fw, name="create-and-write", data=small, expected_crc=small_crc,
             scenario=sc, expect_rc=0, expect_files={path: small},
             expect_open_modes=[1], expect_close_count=1, expect_seek_count=1)
    if sc.received != len(small):
        raise AssertionError(f"create-and-write: received {sc.received}, expected {len(small)}")
    if not any(frame[0] == 0x50525854 for frame in sc.progress_frames):
        raise AssertionError("create-and-write: no SD_OTA progress frames")

    # Existing file: mode 1 succeeds and is treated as create/overwrite, then
    # seek 0, write and close.  The file is replaced from offset 0.
    sc = Scenario(existing={path: b"old-content"})
    run_case(fw, name="overwrite-existing", data=small, expected_crc=small_crc,
             scenario=sc, expect_rc=0, expect_files={path: small},
             expect_open_modes=[1], expect_close_count=1, expect_seek_count=1)

    # Partial writes: FileX returns short counts; the loop must continue.
    sc = Scenario(max_write=777)
    run_case(fw, name="partial-write-loop", data=big, expected_crc=big_crc,
             scenario=sc, expect_rc=0, expect_files={path: big})
    if len(sc.write_calls) <= 1:
        raise AssertionError("partial-write-loop: write loop did not make progress")

    # CRC mismatch is detected only after the file is closed.
    sc = Scenario()
    run_case(fw, name="crc-mismatch", data=small, expected_crc=small_crc ^ 1,
             scenario=sc, expect_rc=9, expect_files={path: small},
             expect_close_count=1)

    # Receive interruption maps to status 3 and still closes the handle.
    sc = Scenario(recv_fail_after=100)
    run_case(fw, name="receive-failure", data=small, expected_crc=small_crc,
             scenario=sc, expect_rc=3, expect_close_count=1)

    # Open/seek/write/close failures map to their documented status codes.
    run_case(fw, name="open-existing-failure", data=small, expected_crc=small_crc,
             scenario=Scenario(existing={path: b"x"}, mode1_existing_fail=True,
                               open_existing_fail=True),
             expect_rc=5, expect_open_modes=[1, 0, 2], expect_close_count=1)
    run_case(fw, name="create-failure", data=small, expected_crc=small_crc,
             scenario=Scenario(create_fail=True), expect_rc=5,
             expect_open_modes=[1, 0], expect_close_count=0)

    sc = Scenario(existing={path: b"x"})
    sc.seek_fail_handles = set()  # populate handles first, then fail by address below
    # The seek-failure scenario needs the mode-2 handle; use a wrapper scenario
    # that fails every seek rather than a pre-known handle.
    class SeekFail(Scenario):
        def make_hook(self, fw, uc):
            base = super().make_hook(fw, uc)

            def hook(uc, address, size, user_data):
                if address == XT4_SYNC_SEEK:
                    self.seek_calls.append(uc.reg_read(UC_ARM_REG_R0))
                    uc.reg_write(UC_ARM_REG_R0, 1)
                    return
                base(uc, address, size, user_data)

            return hook

    run_case(fw, name="seek-failure", data=small, expected_crc=small_crc,
             scenario=SeekFail(existing={path: b"x"}), expect_rc=6,
             expect_close_count=1, expect_seek_count=1)

    class WriteFail(Scenario):
        def make_hook(self, fw, uc):
            base = super().make_hook(fw, uc)

            def hook(uc, address, size, user_data):
                if address == XT4_SYNC_WRITE:
                    self.write_calls.append((uc.reg_read(UC_ARM_REG_R0),
                                             uc.reg_read(UC_ARM_REG_R1)))
                    uc.reg_write(UC_ARM_REG_R0, 0xFFFFFFFF)
                    return
                base(uc, address, size, user_data)

            return hook

    run_case(fw, name="write-failure", data=small, expected_crc=small_crc,
             scenario=WriteFail(), expect_rc=7, expect_close_count=1)

    class CloseFail(Scenario):
        def make_hook(self, fw, uc):
            base = super().make_hook(fw, uc)

            def hook(uc, address, size, user_data):
                if address == XT4_SYNC_CLOSE:
                    self.close_calls.append(uc.reg_read(UC_ARM_REG_R0))
                    uc.reg_write(UC_ARM_REG_R0, 1)
                    return
                base(uc, address, size, user_data)

            return hook

    run_case(fw, name="close-failure", data=small, expected_crc=small_crc,
             scenario=CloseFail(), expect_rc=8, expect_close_count=1)

    class ProbeCloseFail(Scenario):
        def make_hook(self, fw, uc):
            base = super().make_hook(fw, uc)

            def hook(uc, address, size, user_data):
                if address == XT4_SYNC_CLOSE:
                    self.close_calls.append(uc.reg_read(UC_ARM_REG_R0))
                    uc.reg_write(UC_ARM_REG_R0, 1)
                    return
                base(uc, address, size, user_data)

            return hook

    run_case(fw, name="probe-close-failure", data=small, expected_crc=small_crc,
             scenario=ProbeCloseFail(existing={path: b"x"}, mode1_existing_fail=True),
             expect_rc=10, expect_open_modes=[1, 0],
             expect_close_count=1, expect_seek_count=0)

    # Page-delta updater (command 4): validate old pages, patch through mode-2
    # seek/write, then confirm read-back through mode-0 handles.
    base_fb = bytearray((i * 17 + 3) & 0xFF for i in range(32768))
    base_fi = bytearray((i * 29 + 5) & 0xFF for i in range(20480))
    target_fb = bytearray(base_fb)
    target_fi = bytearray(base_fi)
    target_fb[8192:8200] = b"DELTA123"
    target_fb[4096] ^= 0xFF
    target_fi[4096:4100] = b"UPDT"
    records = []
    for file_id, base, target in ((1, bytes(base_fb), bytes(target_fb)),
                                  (2, bytes(base_fi), bytes(target_fi))):
        for offset in range(0, len(target), 4096):
            old_page, new_page = base[offset:offset + 4096], target[offset:offset + 4096]
            if old_page == new_page:
                continue
            records.append(struct.pack(
                "<IIIII", file_id, offset, len(new_page),
                zlib.crc32(old_page) & 0xFFFFFFFF,
                zlib.crc32(new_page) & 0xFFFFFFFF) + new_page)
    delta = struct.pack(
        "<8I", 0x4C445458, 1, len(base_fb), len(base_fi),
        zlib.crc32(bytes(target_fb)) & 0xFFFFFFFF,
        zlib.crc32(bytes(target_fi)) & 0xFFFFFFFF,
        len(records), 0) + b"".join(records)
    files = {"A:\\FFBOOT.BIN": bytes(base_fb), "A:\\FFINIT.BIN": bytes(base_fi)}
    expected = {"A:\\FFBOOT.BIN": bytes(target_fb), "A:\\FFINIT.BIN": bytes(target_fi)}
    sc = run_delta(fw, delta, files, expect_status=0, expect_files=expected)
    print(f"PASS delta-pages ({len(records)} records)")

    # Wrong base page must fail before any write and report status 9.
    bad = dict(files)
    bad["A:\\FFBOOT.BIN"] = bytes(base_fb[:4096]) + b"\x00" * 4096 + bytes(base_fb[8192:])
    run_delta(fw, delta, bad, expect_status=9, expect_files=bad)
    print("PASS delta-base-mismatch")

    print("hotswap SD_OTA writer regression: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
