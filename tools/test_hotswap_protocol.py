#!/usr/bin/env python3
"""End-to-end protocol regression for the Mac-side hot-swap server.

Starts tools/hotswap_server.py on a loopback port and acts as the camera for
v2 no-update, module hot-swap, AF-log upload, SD_OTA and invalid-pair paths.
It also checks old v1 XT4Q/Xt4R compatibility.  No camera or SD card is used.
"""
from __future__ import annotations

import argparse
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import hotswap_format as hf

ROOT = Path(__file__).resolve().parent.parent
REQUEST_MAGIC = 0x56345458
REQUEST_MAGIC_V1 = 0x51345458
RESPONSE_MAGIC = 0x53345458
RESPONSE_MAGIC_V1 = 0x52345458
LOG_MAGIC = 0x4C345458
SDOTA_MAGIC = 0x46345458
DIAG_MAGIC = 0x44345458
CMD_NONE, CMD_HOTSWAP, CMD_SENDLOG, CMD_SDOTA, CMD_DELTA = 0, 1, 2, 3, 4
DELTA_PROGRESS_MAGIC = 0x50525855


def choose_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def recv_exact(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError(f"wanted {size}, got {len(data)}")
        data += chunk
    return data


class Camera:
    def __init__(self, port: int) -> None:
        self.port = port

    def connect(self) -> socket.socket:
        return socket.create_connection(("127.0.0.1", self.port), timeout=10)

    def request_v2(self, active_slot: int = 0, last_crc: int = 0,
                   abi: int | None = None) -> tuple[socket.socket, int, int]:
        if abi is None:
            abi = hf.ABI_VERSION
        sock = self.connect()
        sock.sendall(struct.pack("<IIII", REQUEST_MAGIC, active_slot, last_crc, abi))
        magic, cmd, length = struct.unpack("<III", recv_exact(sock, 12))
        if magic != RESPONSE_MAGIC:
            raise AssertionError(f"response magic {magic:#x}")
        return sock, cmd, length

    def request_v1(self) -> tuple[socket.socket, int]:
        sock = self.connect()
        sock.sendall(struct.pack("<IIII", REQUEST_MAGIC_V1, 0, 0, 1))
        magic, length = struct.unpack("<II", recv_exact(sock, 8))
        if magic != RESPONSE_MAGIC_V1:
            raise AssertionError(f"v1 response magic {magic:#x}")
        return sock, length


def wait_for(predicate, what: str, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for {what}")


class Server:
    def __init__(self, args, tmp: Path, port: int, ffboot: Path,
                 ffinit: Path, mismatch: bool = False,
                 delta_file: Path | None = None,
                 container: Path | None = None) -> None:
        self.tmp = tmp
        self.port = port
        self.log_path = tmp / "server.log"
        self.log_dir = tmp / "logs"
        self.trigger = tmp / "arm"
        self.log_trigger = tmp / "log"
        self.sdota_trigger = tmp / "sdota"
        self.delta_trigger = tmp / "delta"
        self.log_dir.mkdir(exist_ok=True)
        self.log_handle = self.log_path.open("wb")
        cmd = [
            args.python, str(args.server),
            "--container", str(container or args.container),
            "--bind", "127.0.0.1", "--port", str(port),
            "--trigger-file", str(self.trigger),
            "--log-trigger-file", str(self.log_trigger),
            "--log-dir", str(self.log_dir),
            "--sdota-ffboot", str(ffboot),
            "--sdota-ffinit", str(ffinit),
            "--sdota-trigger-file", str(self.sdota_trigger),
            "--delta-trigger-file", str(self.delta_trigger),
        ]
        if delta_file is not None:
            cmd += ["--delta-file", str(delta_file)]
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(cmd, stdout=self.log_handle,
                                     stderr=subprocess.STDOUT, env=env)
        wait_for(self.listening, "server listen", 10.0)

    def listening(self) -> bool:
        if self.proc.poll() is not None:
            raise AssertionError(f"server exited: {self.log_path.read_text(errors='replace')}")
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                return True
        except OSError:
            return False

    def text(self) -> str:
        self.log_handle.flush()
        return self.log_path.read_text(errors="replace")

    def arm_file(self, path: Path) -> None:
        path.write_text("1")
        wait_for(lambda: not path.exists(), f"{path.name} to be consumed")
        time.sleep(0.3)  # arm() runs after the watcher unlinks the file

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.log_handle.close()


def run(args) -> None:
    container = args.container.resolve()
    ffboot = args.ffboot.resolve()
    ffinit = args.ffinit.resolve()
    if not container.exists() or not ffboot.exists() or not ffinit.exists():
        raise SystemExit("container/ffboot/ffinit not found; pass their paths explicitly")

    container_data = container.read_bytes()
    ffboot_data = ffboot.read_bytes()
    ffinit_data = ffinit.read_bytes()
    ffboot_crc = zlib.crc32(ffboot_data) & 0xFFFFFFFF
    ffinit_crc = zlib.crc32(ffinit_data) & 0xFFFFFFFF

    with tempfile.TemporaryDirectory(prefix="xt4-hotswap-protocol-") as td:
        tmp = Path(td)
        port = args.port or choose_port()
        delta_file = tmp / "delta.bin"
        delta_header = struct.pack("<8I", 0x4C445458, 1, len(ffboot_data),
                                   len(ffinit_data), ffboot_crc, ffinit_crc, 1, 0)
        delta_payload = delta_header + struct.pack("<5I", 1, 0, 8, 0x12345678,
                                                   0x9ABCDEF0) + b"12345678"
        delta_file.write_bytes(delta_payload)
        srv = Server(args, tmp, port, ffboot, ffinit, delta_file=delta_file)
        cam = Camera(port)
        try:
            # Disarmed v2 poll.
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()

            # Invalid ABI is rejected without arming/consuming anything.
            sock, cmd, length = cam.request_v2(abi=99)
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()
            # ABI 1 is the old trampoline layout and must also be refused.
            sock, cmd, length = cam.request_v2(abi=hf.ABI_VERSION - 1)
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()
            # An AI-build ABI 3 camera must not be served the ABI 2 container.
            sock, cmd, length = cam.request_v2(abi=hf.AI_BUILD_ABI_VERSION)
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()

            # Old v1 request remains accepted and disarmed.
            sock, length = cam.request_v1()
            assert length == 0
            sock.close()

            # Module hot-swap: exactly one delivery, then disarmed again.
            srv.arm_file(srv.trigger)
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_HOTSWAP, len(container_data))
            body = recv_exact(sock, length)
            sock.close()
            assert body == container_data
            sock, cmd, length = cam.request_v2(last_crc=0)
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()
            print("PASS v2 hot-swap container delivery and one-shot disarm")

            # AF log upload: XT4L header, chunks, zero terminator, CRC32.
            log_data = (b"AFLOG test row 00000001,00000000\n" * 300)
            log_crc = zlib.crc32(log_data) & 0xFFFFFFFF
            srv.arm_file(srv.log_trigger)
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_SENDLOG, 0)
            sock.sendall(struct.pack("<IIII", LOG_MAGIC, 0, 7, 0))
            for off in range(0, len(log_data), 1000):
                chunk = log_data[off:off + 1000]
                sock.sendall(struct.pack("<I", len(chunk)) + chunk)
            sock.sendall(struct.pack("<II", 0, log_crc))
            sock.close()
            wait_for(lambda: any(srv.log_dir.glob("AF000007-*.LOG")),
                     "uploaded AF log")
            saved = next(srv.log_dir.glob("AF000007-*.LOG")).read_bytes()
            assert saved == log_data
            print("PASS AF log upload and CRC-verified save")

            # Direct diagnostic result channel (XT4D), independent of SD logs.
            sock = cam.connect()
            values = (0x11111111, 0x22222222, 0x33333333)
            sock.sendall(struct.pack("<IIII", DIAG_MAGIC, len(values), 1, 0) +
                          struct.pack(f"<{len(values)}I", *values))
            sock.close()
            wait_for(lambda: any(srv.log_dir.glob("DIAG-*.txt")), "DIAG result file")
            diag_text = next(srv.log_dir.glob("DIAG-*.txt")).read_text()
            assert all(f"{v:#010x}" in diag_text for v in values)
            print("PASS direct diagnostic result channel")

            # SD_OTA: metadata, both files byte-for-byte, status 0.
            srv.arm_file(srv.sdota_trigger)
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_SDOTA, 0)
            sock.settimeout(300)
            meta = struct.unpack("<IIIIII", recv_exact(sock, 24))
            assert meta == (SDOTA_MAGIC, len(ffboot_data), ffboot_crc,
                            len(ffinit_data), ffinit_crc, 0), tuple(hex(x) for x in meta)
            assert recv_exact(sock, len(ffboot_data)) == ffboot_data
            assert recv_exact(sock, len(ffinit_data)) == ffinit_data
            sock.sendall(struct.pack("<I", 0))
            sock.close()
            wait_for(lambda: "SD_OTA finished: status=0 (OK)" in srv.text(),
                     "SD_OTA completion log")
            print("PASS SD_OTA metadata, 70.5 MB ffboot, ffinit and status=0")

            # Page delta: cmd=4, raw payload, camera stage frames and status.
            srv.arm_file(srv.delta_trigger)
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_DELTA, 0)
            assert recv_exact(sock, len(delta_payload)) == delta_payload
            sock.sendall(struct.pack("<4I", DELTA_PROGRESS_MAGIC, 1, 0, 1))
            sock.sendall(struct.pack("<I", 0))
            sock.close()
            wait_for(lambda: "DELTA finished: status=0 (OK)" in srv.text(),
                     "DELTA completion log")
            sock, cmd, length = cam.request_v2()
            assert (cmd, length) == (CMD_NONE, 0)
            sock.close()
            print("PASS DELTA cmd=4 payload, progress frame and one-shot status=0")

            # A mismatched pair must be refused without launching a transfer.
            bad_tmp = tmp / "bad"
            bad_tmp.mkdir()
            bad_ffboot = bad_tmp / "ffboot.bin"
            bad_ffboot.write_bytes(b"\0" * 0x4800)
            srv2 = Server(args, bad_tmp, choose_port(), bad_ffboot, ffinit)
            try:
                cam2 = Camera(srv2.port)
                srv2.arm_file(srv2.sdota_trigger)
                sock, cmd, length = cam2.request_v2()
                assert (cmd, length) == (CMD_NONE, 0)
                sock.close()
                wait_for(lambda: "SD_OTA ffinit/ffboot mismatch" in srv2.text(),
                         "mismatch refusal log")
                print("PASS mismatched ffboot/ffinit pair refused")
            finally:
                srv2.stop()
            if args.ai_container is not None:
                ai_tmp = tmp / "ai-container"
                ai_tmp.mkdir()
                ai_data = args.ai_container.read_bytes()
                srv_ai = Server(args, ai_tmp, choose_port(), ffboot, ffinit,
                                container=args.ai_container)
                try:
                    cam_ai = Camera(srv_ai.port)
                    srv_ai.arm_file(srv_ai.trigger)
                    # The ABI 2 camera must be refused and must not consume the
                    # one-shot arm; the matching ABI 3 camera then receives it.
                    sock, cmd, length = cam_ai.request_v2(abi=hf.ABI_VERSION)
                    assert (cmd, length) == (CMD_NONE, 0)
                    sock.close()
                    sock, cmd, length = cam_ai.request_v2(
                        abi=hf.AI_BUILD_ABI_VERSION)
                    assert (cmd, length) == (CMD_HOTSWAP, len(ai_data))
                    assert recv_exact(sock, length) == ai_data
                    sock.close()
                    sock, cmd, length = cam_ai.request_v2(
                        abi=hf.AI_BUILD_ABI_VERSION)
                    assert (cmd, length) == (CMD_NONE, 0)
                    sock.close()
                    print("PASS ABI 2/3 container matching and one-shot refusal")
                finally:
                    srv_ai.stop()
            if args.ai_no_menu_container is not None:
                ai_tmp = tmp / "ai-no-menu-container"
                ai_tmp.mkdir()
                ai_data = args.ai_no_menu_container.read_bytes()
                srv_ai = Server(
                    args, ai_tmp, choose_port(), ffboot, ffinit,
                    container=args.ai_no_menu_container)
                try:
                    cam_ai = Camera(srv_ai.port)
                    srv_ai.arm_file(srv_ai.trigger)
                    sock, cmd, length = cam_ai.request_v2(abi=hf.ABI_VERSION)
                    assert (cmd, length) == (CMD_NONE, 0)
                    sock.close()
                    sock, cmd, length = cam_ai.request_v2(
                        abi=hf.AI_BUILD_ABI_VERSION)
                    assert (cmd, length) == (CMD_NONE, 0)
                    sock.close()
                    sock, cmd, length = cam_ai.request_v2(
                        abi=hf.AI_NO_MENU_ABI_VERSION)
                    assert (cmd, length) == (CMD_HOTSWAP, len(ai_data))
                    assert recv_exact(sock, length) == ai_data
                    sock.close()
                    sock, cmd, length = cam_ai.request_v2(
                        abi=hf.AI_NO_MENU_ABI_VERSION)
                    assert (cmd, length) == (CMD_NONE, 0)
                    sock.close()
                    print("PASS ABI 4 container matching and ABI 2/3 refusal")
                finally:
                    srv_ai.stop()
        except Exception:
            print("---- hot-swap server log ----")
            print(srv.text())
            raise
        finally:
            srv.stop()

    print("hotswap server protocol regression: PASS")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=ROOT / "tools" / "hotswap_server.py")
    parser.add_argument("--container", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "HOTSWAP.BIN")
    parser.add_argument("--ffboot", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "ffboot.bin")
    parser.add_argument("--ffinit", type=Path,
                        default=ROOT / "artifacts" / "xt4-2.12-hotswap-experimental" / "ffinit.bin")
    parser.add_argument("--ai-container", type=Path, default=None,
                        help="optional ABI 3 AI container for the cross-ABI protocol test")
    parser.add_argument("--ai-no-menu-container", type=Path, default=None,
                        help="optional ABI 4 AI no-menu container for the cross-ABI test")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--port", type=int, default=0,
                        help="loopback port (0 picks a free port)")
    args = parser.parse_args()
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
