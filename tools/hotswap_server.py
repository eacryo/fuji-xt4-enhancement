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

CMD_NONE = 0
CMD_HOTSWAP = 1
CMD_SENDLOG = 2


def recv_exact(conn: socket.socket, length: int) -> bytes | None:
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


class HotswapServer:
    def __init__(self, container: Path, bind: str, port: int,
                 trigger_file: Path, armed: bool = False,
                 log_trigger_file: Path | None = None,
                 log_dir: Path | None = None) -> None:
        self.container = container
        self.bind = bind
        self.port = port
        self.trigger_file = trigger_file
        self.log_trigger_file = log_trigger_file or Path("/tmp/xt4-hotswap.log")
        self.log_dir = log_dir or (ROOT / "artifacts" / "xt4-wifi-logs")
        self._lock = threading.Lock()
        self._last_error_sig: str | None = None
        self._last_state: dict[str, tuple[int, int]] = {}
        self._armed = bool(armed)
        self._log_armed = False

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
            except OSError as exc:
                print(f"[hotswap] trigger file error: {exc}", flush=True)
            time.sleep(0.2)

    def read_stdin(self) -> None:
        try:
            for line in sys.stdin:
                if line.strip().lower() in ("log", "l", "getlog"):
                    self.arm_log("stdin")
                else:
                    self.arm("stdin")
        except (OSError, ValueError):
            return

    def current(self) -> tuple[bytes, int] | None:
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
        with self._lock:
            self._last_error_sig = None
        return data, int(parsed["header_crc32"])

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
            if abi != hf.ABI_VERSION:
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_NONE, 0))
                return
            if self._take_log_armed():
                print(f"[hotswap] requesting camera log from {addr[0]}",
                      flush=True)
                conn.sendall(struct.pack("<III", RESPONSE_MAGIC_V2, CMD_SENDLOG, 0))
                self.receive_log(conn, addr)
                return
            current = self.current()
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
                f"'log' to request one AF log upload; logs -> {self.log_dir}.",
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
    parser.add_argument("--arm", action="store_true",
                        help="arm one container delivery immediately at startup")
    args = parser.parse_args(argv)
    try:
        HotswapServer(args.container.resolve(), args.bind, args.port,
                      args.trigger_file.resolve(), args.arm,
                      args.log_trigger_file.resolve(),
                      args.log_dir.resolve()).serve_forever()
    except KeyboardInterrupt:
        print("\n[hotswap] stopped", flush=True)
    except OSError as exc:
        print(f"[hotswap] cannot listen on {args.bind}:{args.port}: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
