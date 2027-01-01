#!/usr/bin/env python3
"""Emulator test for the X-T4 SD-triggered A/B RAM hot-swap prototype.

Uses the official X-T4 NOR/handoff setup already used by the LUT emulator test
(/tmp/xt4-emu-run by default).  Injects HOTSWAP.BIN on virtual SD card 1, runs
the FujiMod application-start emulator, and checks:
  * the fixed hot-swap task was created and committed once;
  * the trampoline literal table now points at Slot B targets;
  * Slot B memory equals the container's Slot B payload;
  * Slot A memory in ffboot was not modified by the swap.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import hotswap_format as hf  # noqa: E402


def load_symbols(elf: Path) -> dict[str, int]:
    nm = shutil.which("llvm-nm") or ("/opt/homebrew/opt/llvm/bin/llvm-nm"
                                     if Path("/opt/homebrew/opt/llvm/bin/llvm-nm").exists()
                                     else "nm")
    out = subprocess.check_output([nm, "-n", str(elf)], text=True)
    symbols = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


STATE_FIELDS = [
    "magic", "started", "task_result", "active_slot", "generation",
    "last_header_crc32", "last_error", "polls", "open_ok", "read_ok",
    "bytes_read", "close_fail", "fs_dead", "commits", "status_written",
    "last_target", "last_slot_segments", "status_file_index", "status_result",
    "fs_done", "fs_status", "fs_value", "reserved",
    "net_configured", "net_attempts", "net_connects", "net_fail",
    "net_bytes", "net_last_err", "net_host_ip", "net_host_port",
    "net_commits", "net_duplicates",
    "diag_state", "diag_at",
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--emulator", type=Path,
                    default=Path("/tmp/fujimod-cli/extracted/bin/fujimod-emulator"))
    ap.add_argument("--ffboot", type=Path, default=Path("/tmp/xt4-hs-image/ffboot.bin"))
    ap.add_argument("--container", type=Path, default=Path("/tmp/xt4-hotswap-build/HOTSWAP.BIN"))
    ap.add_argument("--hotswap-elf", type=Path,
                    default=Path("/tmp/xt4-hotswap-build/hotswap.elf"))
    ap.add_argument("--emo", type=Path, default=Path("/tmp/xt4-emu-run"))
    ap.add_argument("--work", type=Path, default=Path("/tmp/xt4-hotswap-emu"))
    ap.add_argument("--seconds", type=int, default=14)
    ap.add_argument("--wall-seconds", type=int, default=420)
    ap.add_argument("--no-file", action="store_true",
                    help="do not put HOTSWAP.BIN on the virtual card; expect no swap")
    ap.add_argument("--bad-crc", action="store_true",
                    help="put a container with a corrupted header CRC on the card; expect no swap")
    ap.add_argument("--reject-abi", action="store_true",
                    help="expect the controller to reject a mismatched container ABI "
                         "with HS_ERR_HEADER and no swap")
    ap.add_argument("--net-config", default=None,
                    help="put A:\\HS_NET.TXT with this host:port on the card; the SD path "
                         "must then be ignored (Wi-Fi is down in the emulator, so no swap)")
    args = ap.parse_args(argv)

    args.ffboot = args.ffboot.resolve()
    args.container = args.container.resolve()
    args.hotswap_elf = args.hotswap_elf.resolve()
    args.emulator = args.emulator.resolve()
    args.emo = args.emo.resolve()
    container = args.container.read_bytes()
    if args.bad_crc:
        corrupted = bytearray(container)
        corrupted[64] ^= 0xFF
        container = bytes(corrupted)
    parsed = hf.parse_container(args.container.read_bytes())

    symbols = load_symbols(args.hotswap_elf)
    state_addr = symbols["g_hs"]
    header_addr = symbols["g_hs_header"]

    args.work.mkdir(parents=True, exist_ok=True)
    work = args.work / f"run-{os.getpid()}-{int(time.time() * 1000)}"
    work.mkdir(parents=True, exist_ok=False)
    print(f"work dir: {work}", flush=True)

    emo = args.emo
    handoff = emo / "official-setup-dump-out/dump-10aec.bin"
    base_plan = json.loads((emo / "p0-safe-plan.json").read_text("utf-8"))
    plan = {
        "configuration_id": "xt4-212",
        "flash": str(emo / "official-setup-nor.bin"),
        "images": [
            {"address": 0, "file": str(args.ffboot),
             "sha256": hashlib.sha256(args.ffboot.read_bytes()).hexdigest()},
            {"address": 0x10AEC, "file": str(handoff),
             "sha256": hashlib.sha256(handoff.read_bytes()).hexdigest()},
        ],
        "board": base_plan["board"],
    }
    plan_path = work / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=1) + "\n", "utf-8")
    card = {"present": True}
    if args.net_config is not None:
        net_path = work / "HS_NET.TXT"
        net_path.write_text(args.net_config + "\n", "utf-8")
        card["files"] = {"HS_NET.TXT": {"source": str(net_path)}}
    if not args.no_file:
        card_path = work / "HOTSWAP.BIN"
        card_path.write_bytes(container)
        card.setdefault("files", {})["HOTSWAP.BIN"] = {"source": str(card_path)}
    camera = {
        "body": "xt4", "firmware": "2.12",
        "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
        "application_plan": str(plan_path),
        "sd_card": card,
        "engine": "unicorn",
    }
    camera_path = work / "camera.json"
    camera_path.write_text(json.dumps(camera, indent=1) + "\n", "utf-8")

    b_len = max((seg["address"] + seg["length"] - hf.SLOT_B_BASE
                 for seg in parsed["slots"][1]["segments"]), default=0)
    b_len = (b_len + 0xFF) & ~0xFF
    out = work / "out"
    cmd = [
        str(args.emulator), "boot", "--camera", str(camera_path),
        "--seconds", str(args.seconds), "--wall-seconds", str(args.wall_seconds),
        "--output", str(out),
        "--dump", (
            "0x%08X:0x100;0x%08X:0x900;0x0089B000:0x800;0x%08X:0x%X;"
            "0x00890000:0x4200;0x0011C000:0x1000"
            % (state_addr, header_addr, hf.SLOT_B_BASE, b_len)
        ),
    ]
    log = work / "run.log"
    print("+ " + " ".join(cmd), flush=True)
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        print(f"emulator exited {proc.returncode}; see {log}", file=sys.stderr)
        return proc.returncode

    def dump(addr: int) -> bytes:
        for name in (f"dump-{addr:x}.bin", f"dump-{addr:08x}.bin"):
            p = out / name
            if p.exists():
                return p.read_bytes()
        raise SystemExit(f"missing dump for {addr:#x} in {work / 'out'}")

    def word(buf: bytes, offset: int) -> int:
        return struct.unpack_from("<I", buf, offset)[0]

    state = dump(state_addr)
    fields = {name: word(state, index * 4) for index, name in enumerate(STATE_FIELDS)}
    print("  state:", {k: hex(v) if k in ("magic", "last_header_crc32") else v
                       for k, v in fields.items()})

    tramp = dump(0x0089B000)
    targets_now = [word(tramp, i * 8 + 4) for i in range(hf.DISPATCH_WORDS)]
    b_mem = dump(hf.SLOT_B_BASE)
    header_mem = dump(header_addr)
    a_after = dump(0x00890000)
    a_before = args.ffboot.read_bytes()[0x00890000:0x00890000 + 0x4200]
    l1 = dump(0x0011C000)
    slot_b_l1 = struct.unpack_from("<I", l1, 0x45 * 4)[0]

    errors = []
    if fields["magic"] != 0x31485348:
        errors.append(f"state magic={fields['magic']:#x}")
    if fields["started"] != 1 or fields["task_result"] != 0:
        errors.append(f"task start failed: started={fields['started']} result={fields['task_result']}")
    if args.net_config is not None:
        host, _, port_text = args.net_config.partition(":")
        expected_ip = int.from_bytes(socket.inet_aton(host), "little")
        expected_port = int(port_text) if port_text else 18765
        if fields["net_configured"] != 1:
            errors.append("HS_NET.TXT was not accepted")
        if fields["net_host_ip"] != expected_ip or fields["net_host_port"] != expected_port:
            errors.append(
                f"net config parsed as {fields['net_host_ip']:#x}:{fields['net_host_port']} "
                f"expected {expected_ip:#x}:{expected_port}")
        if fields["net_attempts"] != 0:
            errors.append(f"network attempted with WLAN handle down: attempts={fields['net_attempts']}")
        if fields["commits"] != 0 or fields["active_slot"] != 0:
            errors.append(
                f"SD path must be ignored when HS_NET.TXT exists: commits={fields['commits']} "
                f"active={fields['active_slot']}")
        if fields["net_commits"] != 0:
            errors.append("unexpected network commit in the emulator")
    elif args.no_file or args.bad_crc or args.reject_abi:
        if fields["commits"] != 0 or fields["active_slot"] != 0:
            errors.append(
                f"unexpected swap without a valid file: commits={fields['commits']} "
                f"active={fields['active_slot']} error={fields['last_error']}")
        if (args.bad_crc or args.reject_abi) and fields["last_error"] != 2:
            errors.append(
                f"header rejection error code is {fields['last_error']}, expected 2")
        expected_a = parsed["slots"][0]["dispatch"]
        if targets_now[:hf.DISPATCH_USED] != expected_a[:hf.DISPATCH_USED]:
            errors.append("trampoline table changed without a valid swap")
    else:
        if fields["close_fail"] != 0 or fields["fs_dead"] != 0:
            errors.append(f"file close/dead state: close_fail={fields['close_fail']} fs_dead={fields['fs_dead']}")
        if fields["commits"] < 1 or fields["active_slot"] != 1 or fields["last_target"] != 1:
            errors.append(
                f"swap did not complete: commits={fields['commits']} active={fields['active_slot']} "
                f"last_target={fields['last_target']} last_error={fields['last_error']}")
        if fields["generation"] != parsed["generation"]:
            errors.append(
                f"generation {fields['generation']:#x} != {parsed['generation']:#x}")
        if fields["last_header_crc32"] != parsed["header_crc32"]:
            errors.append("header CRC state does not match the container")
        if fields["open_ok"] < 1 or fields["read_ok"] < 1 or fields["bytes_read"] < len(container):
            errors.append(
                f"reader counters: open={fields['open_ok']} read={fields['read_ok']} "
                f"bytes={fields['bytes_read']} file={len(container)}")
        expected_b = parsed["slots"][1]["dispatch"]
        if targets_now != expected_b:
            diff = [i for i in range(hf.DISPATCH_WORDS) if targets_now[i] != expected_b[i]]
            errors.append(f"trampoline literals differ at {diff[:8]}")
        for seg in parsed["slots"][1]["segments"]:
            off = seg["address"] - hf.SLOT_B_BASE
            if b_mem[off:off + seg["length"]] != seg["data"]:
                errors.append(f"Slot B memory differs at {seg['address']:#x}")
        if a_after != a_before:
            errors.append("Slot A cold-boot AF code was modified while swapping to B")
        if header_mem[:hf.STRUCT_SIZE] != args.container.read_bytes()[:hf.STRUCT_SIZE]:
            errors.append("controller header copy differs from the container")
        if (slot_b_l1 & 3) != 2 or (slot_b_l1 & 0xFFF00000) != 0x04500000:
            errors.append(f"Slot B L1 entry has unexpected layout: {slot_b_l1:#x}")
        elif slot_b_l1 & 0x10:
            errors.append(f"Slot B L1 entry still has XN set after commit: {slot_b_l1:#x}")

    if errors:
        print("FAIL: " + "; ".join(errors))
        return 1
    print("HOTSWAP emulator test OK" if not (args.no_file or args.bad_crc or
                                             args.reject_abi or args.net_config)
          else "HOTSWAP negative emulator test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
