#!/usr/bin/env python3
"""LAN server for the X-T4 hot-swap client and on-demand camera log upload.

Camera protocol v2 (little-endian):
  camera -> host: 16 bytes  {u32 'XT4V', active_slot, last_header_crc32, abi_version}
  host -> camera: 12 bytes  {u32 'XT4S', cmd, length}
  cmd=0: no update (length=0)
  cmd=1: HOTSWAP container follows (length = container bytes)
  cmd=2: please upload the current SD AF log (length=0)

Log upload (camera -> host, after cmd=2):
  16-byte header {u32 'XT4L', status, file_index, reserved}
  then repeated [u32 len][len bytes], then u32 len=0 and u32 CRC-32 trailer.
  status 0 means data follows; nonzero means no log/error and no data follows.

The old v1 protocol ('XT4Q' -> 8-byte 'XT4R' response) is still accepted for
firmware that predates log upload.  The camera polls every ~2 s.

Delivery is operator-controlled:
  * touch the --trigger-file (default /tmp/xt4-hotswap.arm) or press Enter
    in an interactive server to deliver the container once;
  * touch --log-trigger-file (default /tmp/xt4-hotswap.log) or type "log"
    to request one upload of the current AF log.

The container file is re-read per request.  Uploaded logs are saved under
--log-dir with a timestamp, after CRC verification.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import socket
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import hotswap_format as hf  # noqa: E402

REQUEST_MAGIC_V1 = 0x51345458   # 'XT4Q'
RESPONSE_MAGIC_V1 = 0x52345458  # 'XT4R'
REQUEST_MAGIC_V2 = 0x56345458   # 'XT4V'
RESPONSE_MAGIC_V2 = 0x53345458  # 'XT4S'
LOG_MAGIC = 0x4C345458          # 'XT4L'
DIAG_MAGIC = 0x44345458         # 'XT4D' (diagnostic probe result)
STAGE_REQUEST_MAGIC = 0x50345458   # 'XT4P' (camera asks for an XT4R staging blob)
STAGE_RESPONSE_MAGIC = 0x54345458  # 'XT4T' (staging blob response)
LUT_REQUEST_MAGIC = 0x57345458      # 'XT4W' (camera asks for LUT.CUB)

CMD_NONE = 0
CMD_HOTSWAP = 1
CMD_SENDLOG = 2
CMD_SDOTA = 3
CMD_DELTA = 4
SDOTA_MAGIC = 0x46345458  # 'XT4F'
SDOTA_PROGRESS_MAGIC = 0x50525854  # 'TXRP' progress frame from newer firmware
DELTA_MAGIC = 0x4C445458  # 'XTDL' page-delta header
DELTA_PROGRESS_MAGIC = 0x50525855  # 'TXUP' delta stage frame
DELTA_VERSION = 1


def recv_exact(conn: socket.socket, length: int) -> bytes | None:
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


def sendall_with_progress(conn: socket.socket, data: bytes, label: str,
                          step: int = 8 * 1024 * 1024) -> None:
    """Send one SD_OTA file and print progress every `step` bytes.

    A failing card write leaves the camera unable to answer; seeing the last
    acknowledged byte helps distinguish an early transport/write failure from
    a failure near the end of ffboot or during ffinit.  The protocol itself is
    unchanged (the receiver sees one contiguous TCP byte stream).
    """
    total = len(data)
    sent = 0
    next_report = step
    started = time.monotonic()
    while sent < total:
        piece = data[sent:sent + 262144]
        try:
            conn.sendall(piece)
        except OSError as exc:
            elapsed = max(time.monotonic() - started, 0.001)
            print(f"[hotswap] SD_OTA {label}: send failed after "
                  f"{sent}/{total} bytes ({elapsed:.1f}s): {exc}", flush=True)
            raise
        sent += len(piece)
        if sent >= next_report or sent == total:
            elapsed = max(time.monotonic() - started, 0.001)
            print(f"[hotswap] SD_OTA {label}: sent {sent}/{total} bytes "
                  f"({elapsed:.1f}s)", flush=True)
            while next_report <= sent:
                next_report += step


def sdota_reader(conn: socket.socket, state: dict, done: threading.Event) -> None:
    """Read camera progress frames and the final SD_OTA status concurrently.

    New camera firmware sends 16-byte frames {magic, (tag<<8)|stage, received,
    written} while the host is still sending ffboot.  Older firmware sends only
    the final 4-byte status.  The stage distinguishes a camera stuck waiting
    for the next socket chunk from one stuck inside the FileX write.
    """
    printed: dict[int, int] = {}
    try:
        while True:
            raw = recv_exact(conn, 4)
            if raw is None:
                state["error"] = "camera closed before status"
                return
            value = struct.unpack("<I", raw)[0]
            if value == SDOTA_PROGRESS_MAGIC:
                body = recv_exact(conn, 12)
                if body is None:
                    state["error"] = "truncated camera progress frame"
                    return
                phase, received, written = struct.unpack("<III", body)
                state["last"] = (phase, received, written)
                tag, stage = phase >> 8, phase & 0xFF
                previous = printed.get(tag, -1)
                if received == 0 or received - previous >= (1 << 20) or stage in (1, 5, 6):
                    names = {1: "opened", 2: "waiting-for-data",
                             3: "received/writing", 5: "closing", 6: "closed"}
                    print(f"[hotswap] SD_OTA camera file{tag} "
                          f"stage={stage}({names.get(stage, '?')}) "
                          f"recv={received} written={written}", flush=True)
                    printed[tag] = max(previous, received)
                continue
            state["status"] = value
            return
    except OSError as exc:
        state["error"] = str(exc)
    finally:
        done.set()


def delta_reader(conn: socket.socket, state: dict, done: threading.Event) -> None:
    """Consume camera delta stage frames (16 bytes) until the final status."""
    try:
        while True:
            raw = recv_exact(conn, 4)
            if raw is None:
                state["error"] = "camera closed before delta status"
                return
            value = struct.unpack("<I", raw)[0]
            if value == DELTA_PROGRESS_MAGIC:
                body = recv_exact(conn, 12)
                if body is None:
                    state["error"] = "truncated delta stage frame"
                    return
                code, index, detail = struct.unpack("<III", body)
                state["last"] = (code, index, detail)
                if code == 0xFF:
                    print(f"[hotswap] DELTA camera error stage={detail:#x} "
                          f"record={index}", flush=True)
                else:
                    print(f"[hotswap] DELTA camera stage={code:#x} "
                          f"record={index} detail={detail:#x}", flush=True)
                continue
            state["status"] = value
            return
    except OSError as exc:
        state["error"] = str(exc)
    finally:
        done.set()


class HotswapServer:
    def __init__(self, container: Path, bind: str, port: int,
                 trigger_file: Path, armed: bool = False,
                 log_trigger_file: Path | None = None,
                 log_dir: Path | None = None,
                 sdota_ffboot: Path | None = None,
                 sdota_ffinit: Path | None = None,
                 sdota_trigger_file: Path | None = None,
                 stage_blob: Path | None = None,
                 lut_file: Path | None = None,
                 delta_file: Path | None = None,
                 delta_trigger_file: Path | None = None) -> None:
        self.container = container
        self.bind = bind
        self.port = port
        self.trigger_file = trigger_file
        self.log_trigger_file = log_trigger_file or Path("/tmp/xt4-hotswap.log")
        self.log_dir = log_dir or (ROOT / "artifacts" / "xt4-wifi-logs")
        package = ROOT / "artifacts" / "xt4-2.12-hotswap-experimental"
        self.sdota_ffboot = sdota_ffboot or (package / "ffboot.bin")
        self.sdota_ffinit = sdota_ffinit or (package / "ffinit.bin")
        self.sdota_trigger_file = sdota_trigger_file or Path("/tmp/xt4-hotswap.sdota")
        self.stage_blob = stage_blob
        self.lut_file = lut_file or (package / 'LUT.CUB')
        self.delta_file = delta_file or Path("/tmp/xt4-sdota-delta.bin")
        self.delta_trigger_file = (delta_trigger_file
                                   or Path("/tmp/xt4-hotswap.delta"))
        self._lock = threading.Lock()
        self._last_error_sig: str | None = None
        self._last_state: dict[str, tuple[int, int]] = {}
        self._armed = bool(armed)
        self._log_armed = False
        self._sdota_armed = False
        self._delta_armed = False
        self._abi_warned = False

    def arm(self, why: str) -> None:
        with self._lock:
            already = self._armed
            self._armed = True
        if not already:
            print(f"[hotswap] container armed ({why}); waiting for the next "
                  "camera poll", flush=True)

    def arm_log(self, why: str) -> None:
        with self._lock:
            already = self._log_armed
            self._log_armed = True
        if not already:
            print(f"[hotswap] log request armed ({why}); waiting for the next "
                  "camera poll", flush=True)

    def arm_sdota(self, why: str) -> None:
        with self._lock:
            already = self._sdota_armed
            self._sdota_armed = True
        if not already:
            print(f"[hotswap] SD_OTA armed ({why}); waiting for the next "
                  "camera poll (writes ffboot.bin/ffinit.bin to the SD card)",
                  flush=True)

    def arm_delta(self, why: str) -> None:
        with self._lock:
            already = self._delta_armed
            self._delta_armed = True
        if not already:
            print(f"[hotswap] DELTA armed ({why}); waiting for the next "
                  "camera poll (patches changed 4 KiB pages in place)", flush=True)

    def _take_delta_armed(self) -> bool:
        with self._lock:
            armed = self._delta_armed
            self._delta_armed = False
            return armed

    def _take_armed(self) -> bool:
        with self._lock:
            armed = self._armed
            self._armed = False
            return armed

    def _take_log_armed(self) -> bool:
        with self._lock:
            armed = self._log_armed
            self._log_armed = False
            return armed

    def _take_sdota_armed(self) -> bool:
        with self._lock:
            armed = self._sdota_armed
            self._sdota_armed = False
            return armed

    def _armed_now(self) -> bool:
        with self._lock:
            return self._armed

    def _note_camera(self, addr: tuple[str, int], active_slot: int,
                     last_crc: int) -> None:
        with self._lock:
            state = (active_slot, last_crc)
            if self._last_state.get(addr[0]) == state:
                return
            self._last_state[addr[0]] = state
        print(f"[hotswap] camera {addr[0]} polling active={active_slot} "
              f"old={last_crc:#010x} (container_armed={self._armed_now()})",
              flush=True)

    def watch_trigger(self) -> None:
        while True:
            try:
                if self.trigger_file.exists():
                    self.trigger_file.unlink(missing_ok=True)
                    self.arm(f"trigger file {self.trigger_file}")
                if self.log_trigger_file.exists():
                    self.log_trigger_file.unlink(missing_ok=True)
                    self.arm_log(f"trigger file {self.log_trigger_file}")
                if self.sdota_trigger_file.exists():
                    self.sdota_trigger_file.unlink(missing_ok=True)
                    self.arm_sdota(f"trigger file {self.sdota_trigger_file}")
                if self.delta_trigger_file.exists():
                    self.delta_trigger_file.unlink(missing_ok=True)
                    self.arm_delta(f"trigger file {self.delta_trigger_file}")
            except OSError as exc:
                print(f"[hotswap] trigger file error: {exc}", flush=True)
            time.sleep(0.2)

    def read_stdin(self) -> None:
        try:
            for line in sys.stdin:
                command = line.strip().lower()
                if command in ("sdota", "ota", "base"):
                    self.arm_sdota("stdin")
                elif command in ("delta", "patch"):
                    self.arm_delta("stdin")
                elif command in ("log", "l", "getlog"):
                    self.arm_log("stdin")
                else:
                    self.arm("stdin")
        except (OSError, ValueError):
            return

    def current(self, expected_abi: int | None = None) -> tuple[bytes, int] | None:
        """Return (container bytes, header_crc32) or None if missing/invalid."""
        try:
            data = self.container.read_bytes()
        except OSError as exc:
            sig = f"missing:{exc}"
            with self._lock:
                if self._last_error_sig != sig:
                    self._last_error_sig = sig
                    print(f"[hotswap] cannot read {self.container}: {exc}",
                          flush=True)
            return None
        try:
            parsed = hf.parse_container(data)
        except ValueError as exc:
            sig = "invalid:" + hashlib.sha256(data).hexdigest()
            with self._lock:
                if self._last_error_sig != sig:
                    self._last_error_sig = sig
                    print(f"[hotswap] refusing invalid container "
                          f"{self.container}: {exc}", flush=True)
            return None
        if expected_abi is not None and int(parsed["abi_version"]) != expected_abi:
            sig = f"abi:{parsed['abi_version']}:{expected_abi}"
            with self._lock:
                if self._last_error_sig != sig:
                    self._last_error_sig = sig
                    print(
                        f"[hotswap] refusing container {self.container}: "
                        f"ABI {parsed['abi_version']} does not match camera "
                        f"ABI {expected_abi}", flush=True)
            return None
        with self._lock:
            self._last_error_sig = None
        return data, int(parsed["header_crc32"])

    def load_sdota_pair(self) -> tuple[bytes, bytes, bytes] | None:
        """Validate an ffboot/ffinit pair and build the 24-byte metadata."""
        try:
            ffboot = self.sdota_ffboot.read_bytes()
            ffinit = self.sdota_ffinit.read_bytes()
        except OSError as exc:
            print(f"[hotswap] cannot read SD_OTA files: {exc}", flush=True)
            return None
        if not ffboot or len(ffboot) > 0x05000000 or len(ffinit) < 0x4790:
            print("[hotswap] SD_OTA pair has an invalid size", flush=True)
            return None
        if ffboot[:4] == b"XT4Z":
            # Experimental compressed-boot pair: ffinit loads only the XT4Z
            # prefix to 0x05000000, bypasses the raw-file size equality check,
            # and decompresses it before entering the image.  A padded on-card
            # file is allowed; only the recorded prefix is sent.
            payload_addr, size, crc, _workspace = struct.unpack_from(
                "<IIII", ffinit, 0x4780
            )
            actual_crc = zlib.crc32(ffboot[:size]) & 0xFFFFFFFF
            header_pages = struct.unpack_from("<I", ffboot, 8)[0] if len(ffboot) >= 12 else 0
            header_payload = struct.unpack_from("<I", ffboot, 28)[0] if len(ffboot) >= 32 else 0
            if (payload_addr != 0x05000000 or size < 0x1000
                    or len(ffboot) < size or crc != actual_crc
                    or header_pages != 0x1000
                    or header_payload + header_pages != size
                    or struct.unpack_from("<I", ffinit, 0x421C)[0] != 0xEA000001):
                print("[hotswap] SD_OTA compressed XT4Z pair mismatch", flush=True)
                return None
            meta = struct.pack(
                "<IIIIII", SDOTA_MAGIC, size, actual_crc,
                len(ffinit), zlib.crc32(ffinit) & 0xFFFFFFFF, 0)
            print(
                f"[hotswap] SD_OTA compressed XT4Z pair accepted: "
                f"send {size:,} of {len(ffboot):,} ffboot bytes",
                flush=True,
            )
            return meta, ffboot[:size], ffinit
        size, crc, span = struct.unpack_from("<III", ffinit, 0x4784)
        actual_crc = zlib.crc32(ffboot) & 0xFFFFFFFF
        actual_span = (len(ffboot) + 0xFFFF) & ~0xFFFF
        if size != len(ffboot) or crc != actual_crc or span != actual_span:
            print(
                "[hotswap] SD_OTA ffinit/ffboot mismatch: "
                f"ffinit(len={size:#x}, crc={crc:#010x}, span={span:#x}) vs "
                f"ffboot(len={len(ffboot):#x}, crc={actual_crc:#010x}, "
                f"span={actual_span:#x})",
                flush=True,
            )
            return None
        meta = struct.pack(
            "<IIIIII", SDOTA_MAGIC, len(ffboot), actual_crc,
            len(ffinit), zlib.crc32(ffinit) & 0xFFFFFFFF, 0)
        return meta, ffboot, ffinit

    def receive_log(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        raw = recv_exact(conn, 16)
        if raw is None:
            print(f"[hotswap] {addr[0]} log upload: missing header", flush=True)
            return
        magic, status, index, _reserved = struct.unpack("<IIII", raw)
        if magic != LOG_MAGIC:
            print(f"[hotswap] {addr[0]} log upload: bad magic {magic:#x}",
                  flush=True)
            return
        if status != 0:
            print(f"[hotswap] camera {addr[0]} reported no log "
                  f"(status={status})", flush=True)
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = self.log_dir / f"AF{index:06d}-{stamp}.LOG"
        tmp = dest.with_suffix(dest.suffix + ".part")
        crc = 0
        total = 0
        try:
            with tmp.open("wb") as out:
                while True:
                    raw_len = recv_exact(conn, 4)
                    if raw_len is None:
                        raise ValueError("truncated chunk length")
                    length = struct.unpack("<I", raw_len)[0]
                    if length == 0:
                        break
                    if length > 65536:
                        raise ValueError(f"chunk too large: {length}")
                    data = recv_exact(conn, length)
                    if data is None:
                        raise ValueError("truncated chunk data")
                    out.write(data)
                    crc = zlib.crc32(data, crc)
                    total += len(data)
            raw_crc = recv_exact(conn, 4)
            if raw_crc is None:
                raise ValueError("truncated CRC trailer")
            expected = struct.unpack("<I", raw_crc)[0]
            actual = crc & 0xFFFFFFFF
            if actual != expected:
                raise ValueError(
                    f"CRC mismatch: got {actual:#010x}, expected {expected:#010x}")
            os.replace(tmp, dest)
            print(f"[hotswap] saved camera log {dest} ({total} bytes, "
                  f"crc={actual:#010x})", flush=True)
        except (OSError, ValueError) as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            print(f"[hotswap] {addr[0]} log upload failed: {exc}", flush=True)

    def handle(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        conn.settimeout(15.0)
        try:
            raw = recv_exact(conn, 16)
            if raw is None:
                return
            magic, active_slot, last_crc, abi = struct.unpack("<IIII", raw)
            if magic == STAGE_REQUEST_MAGIC:
                if self.stage_blob is None:
                    return
                try:
                    data = self.stage_blob.read_bytes()
                except OSError as exc:
                    print(f"[hotswap] cannot read staging blob: {exc}", flush=True)
                    return
                if len(data) < 64 or len(data) > 0x02400000:
                    print("[hotswap] staging blob has invalid size", flush=True)
                    return
                conn.settimeout(120.0)
                conn.sendall(struct.pack("<IIII", STAGE_RESPONSE_MAGIC, len(data), 0, 1))
                conn.sendall(data)
                print(f"[hotswap] staging blob sent to {addr[0]} "
                      f"({len(data)} bytes)", flush=True)
                return
            if magic == LUT_REQUEST_MAGIC:
                try:
                    data = self.lut_file.read_bytes()
                except OSError as exc:
                    print(f"[hotswap] cannot read LUT file: {exc}", flush=True)
                    return
                if len(data) < 4096 or len(data) > 0x00100000:
                    print("[hotswap] LUT file has invalid size", flush=True)
                    return
                conn.settimeout(120.0)
                crc = zlib.crc32(data) & 0xFFFFFFFF
                conn.sendall(struct.pack("<IIII", LUT_REQUEST_MAGIC, len(data), crc, 1))
                conn.sendall(data)
                print(f"[hotswap] LUT sent to {addr[0]} ({len(data)} bytes, crc={crc:#010x})",
                      flush=True)
                status_raw = recv_exact(conn, 4)
                status = struct.unpack("<I", status_raw)[0] if status_raw else None
                names = {0: "OK", 1: "card lock", 2: "open", 3: "seek",
                         4: "network receive", 5: "write", 6: "close",
                         7: "CRC mismatch"}
                print(f"[hotswap] LUT write finished: status={status} "
                      f"({names.get(status, 'no status')})", flush=True)
                return
            if magic == DIAG_MAGIC:
                count = active_slot
                if count > 4608:
                    return
                body = recv_exact(conn, count * 4)
                if body is None:
                    return
                values = struct.unpack(f"<{count}I", body)
                self.log_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                path = self.log_dir / f"DIAG-{stamp}.txt"
                path.write_text(
                    f"magic={magic:#010x} version={last_crc} count={count}\n"
                    + " ".join(f"{v:#010x}" for v in values) + "\n")
                if count <= 64:
                    print(
                        f"[hotswap] diagnostic from {addr[0]}: "
                        + " ".join(f"{v:#010x}" for v in values)
                        + f" -> {path}",
                        flush=True,
                    )
                else:
                    print(
                        f"[hotswap] diagnostic from {addr[0]}: "
                        f"{count} words saved -> {path}",
                        flush=True,
                    )
                return
            if magic not in (REQUEST_MAGIC_V1, REQUEST_MAGIC_V2):
                return
            self._note_camera(addr, active_slot, last_crc)

            if magic == REQUEST_MAGIC_V1:
                # Compatibility with the first camera build: no log upload.
                if abi != hf.ABI_VERSION:
                    conn.sendall(struct.pack("<II", RESPONSE_MAGIC_V1, 0))
                    return
                current = self.current()
                if current is None:
                    conn.sendall(struct.pack("<II", RESPONSE_MAGIC_V1, 0))
                    return
                data, header_crc = current
                if last_crc == header_crc:
                    if self._take_armed():
                        print(f"[hotswap] camera {addr[0]} already has "
                              f"crc={header_crc:#010x}; disarmed", flush=True)
                    conn.sendall(struct.pack("<II", RESPONSE_MAGIC_V1, 0))
                    return
                if not self._take_armed():
                    conn.sendall(struct.pack("<II", RESPONSE_MAGIC_V1, 0))
                    return
                print(f"[hotswap] {addr[0]}:{addr[1]} active={active_slot} "
                      f"old={last_crc:#010x} -> serving {len(data)} bytes "
                      f"crc={header_crc:#010x}", flush=True)
                conn.sendall(struct.pack("<II", RESPONSE_MAGIC_V1, len(data)))
                conn.sendall(data)
                return

            # v2 protocol
            supported_abis = (
                hf.ABI_VERSION, hf.AI_BUILD_ABI_VERSION,
                hf.AI_NO_MENU_ABI_VERSION,
            )
            if abi not in supported_abis:
                if not self._abi_warned:
                    print(
                        f"[hotswap] camera {addr[0]} requested hot-swap ABI "
                        f"{abi}, server accepts ABI {hf.ABI_VERSION} and "
                        f"{hf.AI_BUILD_ABI_VERSION}/{hf.AI_NO_MENU_ABI_VERSION}; "
                        "refusing until the camera runs the matching image",
                        flush=True,
                    )
                    self._abi_warned = True
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                return
            if self._take_delta_armed():
                try:
                    payload = self.delta_file.read_bytes()
                except OSError as exc:
                    print(f"[hotswap] cannot read DELTA file: {exc}", flush=True)
                    conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                    return
                if len(payload) < 32:
                    print("[hotswap] DELTA file is too short", flush=True)
                    conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                    return
                magic, version, fb_len, fi_len, fb_crc, fi_crc, records, _ = struct.unpack_from("<8I", payload, 0)
                if magic != DELTA_MAGIC or version != DELTA_VERSION:
                    print("[hotswap] DELTA file has bad magic/version", flush=True)
                    conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                    return
                conn.settimeout(120.0)
                print(f"[hotswap] DELTA from {addr[0]}: sending {len(payload)} bytes, "
                      f"{records} pages, ffboot {fb_len} crc={fb_crc:#010x}, "
                      f"ffinit {fi_len} crc={fi_crc:#010x}", flush=True)
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_DELTA, 0))
                state: dict = {}
                done = threading.Event()
                reader = threading.Thread(target=delta_reader,
                                          args=(conn, state, done), daemon=True)
                reader.start()
                try:
                    conn.sendall(payload)
                except OSError as exc:
                    done.wait(0.5)
                    print(f"[hotswap] DELTA: send failed: {exc}; "
                          f"last camera stage={state.get('last')}", flush=True)
                    return
                if not done.wait(300.0):
                    print("[hotswap] DELTA: camera did not send final status; "
                          f"last stage={state.get('last')}", flush=True)
                    return
                if "status" not in state:
                    print(f"[hotswap] DELTA: no final status ({state.get('error')}); "
                          f"last stage={state.get('last')}", flush=True)
                    return
                status = state["status"]
                status_names = {
                    0: "OK", 1: "card lock unavailable", 2: "card not mounted",
                    3: "network error", 4: "bad delta header", 5: "file open failed",
                    6: "seek/read failed", 7: "file write failed", 8: "file close failed",
                    9: "base page CRC mismatch", 10: "new page CRC mismatch",
                    11: "read-back CRC mismatch", 12: "bad delta record",
                }
                print(f"[hotswap] DELTA finished: status={status} "
                      f"({status_names.get(status, 'unknown')}); "
                      "power-cycle and SD cold-boot (Fn1 + rear dial) to run the new base",
                      flush=True)
                return
            if self._take_sdota_armed():
                pair = self.load_sdota_pair()
                if pair is None:
                    conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                    return
                meta, ffboot, ffinit = pair
                # ~70.5 MB over the camera's 2.4 GHz link can take several
                # minutes; keep the upload alive without waiting forever.
                conn.settimeout(1800.0)
                print(
                    f"[hotswap] SD_OTA from {addr[0]}: sending ffboot "
                    f"{len(ffboot)} bytes + ffinit {len(ffinit)} bytes "
                    f"(ffboot crc={zlib.crc32(ffboot) & 0xFFFFFFFF:#010x}); "
                    "keep camera powered",
                    flush=True,
                )
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_SDOTA, 0))
                conn.sendall(meta)
                state: dict = {}
                done = threading.Event()
                reader = threading.Thread(target=sdota_reader,
                                          args=(conn, state, done), daemon=True)
                reader.start()
                try:
                    sendall_with_progress(conn, ffboot, "ffboot")
                    sendall_with_progress(conn, ffinit, "ffinit")
                except OSError:
                    # Let the reader consume frames that arrived before the RST.
                    done.wait(0.5)
                    last = state.get("last")
                    if last is not None:
                        phase, received, written = last
                        print(f"[hotswap] SD_OTA last camera progress: file"
                              f"{phase >> 8} stage={phase & 0xFF} "
                              f"recv={received} written={written}", flush=True)
                    print("[hotswap] SD_OTA aborted while sending; "
                          "camera did not answer (check its screen and power)",
                          flush=True)
                    return
                if not done.wait(30.0):
                    last = state.get("last")
                    print("[hotswap] SD_OTA: camera did not send final status "
                          f"(last progress={last})", flush=True)
                    return
                if "status" not in state:
                    print(f"[hotswap] SD_OTA: no final status ({state.get('error')}); "
                          f"last progress={state.get('last')}", flush=True)
                    return
                status = state["status"]
                status_names = {
                    0: "OK",
                    1: "card lock unavailable",
                    2: "card drive not mounted",
                    3: "network error",
                    4: "bad metadata",
                    5: "file open failed",
                    6: "file seek failed",
                    7: "file write failed",
                    8: "file close failed",
                    9: "CRC mismatch",
                    10: "fallback probe close failed",
                }
                print(
                    f"[hotswap] SD_OTA finished: status={status} "
                    f"({status_names.get(status, 'unknown')}); "
                    "power-cycle and SD cold-boot (Fn1 + rear dial) to run the new base",
                    flush=True,
                )
                return
            if self._take_log_armed():
                print(f"[hotswap] requesting camera log from {addr[0]}",
                      flush=True)
                # The live AF log can grow to several MiB; allow enough time
                # for the camera's 2.4 GHz link to upload it.
                conn.settimeout(120.0)
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_SENDLOG, 0))
                self.receive_log(conn, addr)
                return
            current = self.current(expected_abi=abi)
            if current is None:
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                return
            data, header_crc = current
            if last_crc == header_crc:
                if self._take_armed():
                    print(f"[hotswap] camera {addr[0]} already has "
                          f"crc={header_crc:#010x}; disarmed", flush=True)
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                return
            if not self._take_armed():
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                return
            print(f"[hotswap] {addr[0]}:{addr[1]} active={active_slot} "
                  f"old={last_crc:#010x} -> serving {len(data)} bytes "
                  f"crc={header_crc:#010x}", flush=True)
            conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_HOTSWAP,
                                     len(data)))
            conn.sendall(data)
        except (OSError, ValueError) as exc:
            print(f"[hotswap] {addr[0]}:{addr[1]} error: {exc}", flush=True)
        finally:
            conn.close()

    def serve_forever(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.bind, self.port))
            srv.listen(8)
            threading.Thread(target=self.watch_trigger, daemon=True).start()
            if sys.stdin.isatty():
                threading.Thread(target=self.read_stdin, daemon=True).start()
            print(
                f"[hotswap] listening on {self.bind}:{self.port}, "
                f"container {self.container}; DISARMED by default. "
                f"Create {self.trigger_file} or press Enter to deliver the "
                f"container once; create {self.log_trigger_file} or type "
                f"'log' to request one AF log upload; create "
                f"{self.sdota_trigger_file} or type 'sdota' to write "
                f"{self.sdota_ffboot} + {self.sdota_ffinit} to the camera SD "
                f"card; logs -> {self.log_dir}.",
                flush=True,
            )
            while True:
                conn, addr = srv.accept()
                threading.Thread(target=self.handle, args=(conn, addr),
                                 daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", type=Path,
                        default=ROOT / "build" / "HOTSWAP.BIN",
                        help="path to the XTH1 container to serve")
    parser.add_argument("--bind", default="0.0.0.0",
                        help="listen address (default all interfaces)")
    parser.add_argument("--port", type=int, default=18765,
                        help="TCP port (default 18765)")
    parser.add_argument("--trigger-file", type=Path,
                        default=Path("/tmp/xt4-hotswap.arm"),
                        help="arms one container delivery when this file appears")
    parser.add_argument("--log-trigger-file", type=Path,
                        default=Path("/tmp/xt4-hotswap.log"),
                        help="arms one camera AF-log upload when this file appears")
    parser.add_argument("--log-dir", type=Path,
                        default=ROOT / "artifacts" / "xt4-wifi-logs",
                        help="directory where uploaded camera logs are saved")
    parser.add_argument("--sdota-ffboot", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "ffboot.bin",
                        help="ffboot.bin to write to the camera SD card")
    parser.add_argument("--sdota-ffinit", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "ffinit.bin",
                        help="matching ffinit.bin to write to the camera SD card")
    parser.add_argument("--sdota-trigger-file", type=Path,
                        default=Path("/tmp/xt4-hotswap.sdota"),
                        help="arms one SD_OTA base-firmware write when this file appears")
    parser.add_argument("--stage-blob", type=Path,
                        help="experimental XT4R stage blob served on XT4P requests "
                             "(do not enable until staging memory ownership is proven)")
    parser.add_argument("--lut-file", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "LUT.CUB",
                        help="LUT.CUB served on XT4W requests (default package LUT.CUB)")
    parser.add_argument("--delta-file", type=Path,
                        default=Path("/tmp/xt4-sdota-delta.bin"),
                        help="precomputed page-delta file served to CMD_DELTA")
    parser.add_argument("--delta-trigger-file", type=Path,
                        default=Path("/tmp/xt4-hotswap.delta"),
                        help="arms one page-delta update when this file appears")
    parser.add_argument("--arm", action="store_true",
                        help="arm one container delivery immediately at startup")
    args = parser.parse_args(argv)
    try:
        HotswapServer(args.container.resolve(), args.bind, args.port,
                      args.trigger_file.resolve(), args.arm,
                      args.log_trigger_file.resolve(),
                      args.log_dir.resolve(),
                      args.sdota_ffboot.resolve(),
                      args.sdota_ffinit.resolve(),
                      args.sdota_trigger_file.resolve(),
                      args.stage_blob.resolve() if args.stage_blob else None,
                      args.lut_file.resolve(),
                      args.delta_file.resolve(),
                      args.delta_trigger_file.resolve()).serve_forever()
    except KeyboardInterrupt:
        print("\n[hotswap] stopped", flush=True)
    except OSError as exc:
        print(f"[hotswap] cannot listen on {args.bind}:{args.port}: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
