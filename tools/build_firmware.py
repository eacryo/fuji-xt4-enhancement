#!/usr/bin/env python3
"""Cross-platform one-command X-T4 firmware builder.

Builds every ELF/module and assembles the final ffboot/ffinit pair using only
Python's standard library plus an LLVM toolchain (clang + lld) in PATH.  The
base firmware pair is supplied by the user and is never bundled in the repo.

Examples:
  python3 tools/build_firmware.py --base-dir ./base
  py tools\\build_firmware.py --base-dir C:\\firmware\\base --output artifacts\\xt4-ai-menu
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import BuildError as ImageBuildError  # noqa: E402
from build_xt4_image import (  # noqa: E402
    FILM_ICON_DONOR_SHA256,
    elf_sections,
)

OFFICIAL_STOCK_BASE_SHA256 = (
    "938c8a213673ec8a54856a0d0cea4201248ee05a96d72f9bc569d8bcf256267a"
)


class BuildError(RuntimeError):
    pass


PROFILES = {
    "ai-menu": {
        "full": True, "hotswap": True, "ai": True, "menu": True,
        "inject_pool": True, "inject_eye": True, "tracker": True,
        "period": 1, "trace_div": 8,
    },
    # Stability bisect while the eye/tracker path is under investigation:
    # keep AI face-detection pool injection, omit eye-output injection and
    # the cross-core tracker handoff.
    "ai-menu-face": {
        "full": True, "hotswap": True, "ai": True, "menu": True,
        "inject_pool": True, "inject_eye": False, "tracker": False,
        "period": 1, "trace_div": 8,
    },
    "ai-no-menu": {
        "full": True, "hotswap": True, "ai": True, "menu": False,
        "inject_pool": True, "inject_eye": True, "tracker": True,
        "period": 1, "trace_div": 8,
    },
    "full-hotswap": {"full": True, "hotswap": True},
    "full": {"full": True},
    "default": {},
}

COMMON = [
    "--target=armv7-none-eabi", "-mcpu=cortex-a7", "-marm",
    "-mfloat-abi=soft", "-ffreestanding", "-fno-builtin",
    "-fno-stack-protector",
    "-I" + str(ROOT / "firmware"),
    "-I" + str(ROOT / "strategies"),
]
LINK_COMMON = [
    "--target=armv7-none-eabi", "-mcpu=cortex-a7", "-marm",
    "-mfloat-abi=soft", "-nostdlib", "-fuse-ld=lld",
]


def resolve_clang(explicit: str | None) -> Path:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env_clang = os.environ.get("CLANG")
    if env_clang:
        candidates.append(env_clang)
    if not candidates:
        candidates += [
            "/opt/homebrew/opt/llvm/bin/clang",
            "/usr/local/opt/llvm/bin/clang",
        ]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return Path(found).resolve()
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.resolve()
    found = shutil.which("clang")
    if found:
        return Path(found).resolve()
    raise BuildError(
        "clang was not found. Install LLVM (clang + lld) and put its bin "
        "directory on PATH, or pass --clang /path/to/clang."
    )


def run(cmd: list[str], env: dict[str, str], label: str) -> None:
    try:
        subprocess.run(cmd, check=True, env=env)
    except subprocess.CalledProcessError as exc:
        raise BuildError(
            f"{label} failed with exit code {exc.returncode}:\n  "
            + " ".join(str(part) for part in cmd)
        ) from exc
    except OSError as exc:
        raise BuildError(f"{label} could not start: {exc}") from exc


def read_symbols(path: Path) -> dict[str, int]:
    """Read all defined ELF symbols, including local logger data symbols."""
    try:
        data = path.read_bytes()
        if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
            raise ImageBuildError(f"{path.name}: expected a 32-bit little-endian ELF")
        sections = elf_sections(data)
        symbols: dict[str, int] = {}
        for section in sections:
            if section["type"] != 2:  # SHT_SYMTAB
                continue
            if section["link"] >= len(sections):
                raise ImageBuildError(f"{path.name}: invalid symbol string table")
            strings = sections[section["link"]]
            if strings["offset"] + strings["size"] > len(data):
                raise ImageBuildError(f"{path.name}: symbol string table outside file")
            if section["offset"] + section["size"] > len(data):
                raise ImageBuildError(f"{path.name}: symbol table outside file")
            strtab = data[strings["offset"]:strings["offset"] + strings["size"]]
            entsize = section["entsize"] or 16
            if entsize < 16 or section["size"] % entsize:
                raise ImageBuildError(f"{path.name}: invalid symbol entry size")
            for off in range(section["offset"],
                             section["offset"] + section["size"], entsize):
                st_name, st_value, _size, st_info, _other, st_shndx = \
                    struct.unpack_from("<IIIBBH", data, off)
                if st_shndx == 0 or st_name == 0:
                    continue
                typ = st_info & 0xF
                if typ not in (0, 1, 2):  # NOTYPE/OBJECT/FUNC
                    continue
                end = strtab.find(b"\0", st_name)
                if end < 0:
                    raise ImageBuildError(f"{path.name}: unterminated symbol name")
                name = strtab[st_name:end].decode("utf-8", "replace")
                if name:
                    symbols[name] = st_value
        return symbols
    except ImageBuildError as exc:
        raise BuildError(f"cannot read symbols from {path}: {exc}") from exc


def require_symbol(symbols: dict[str, int], name: str, label: str) -> int:
    value = symbols.get(name)
    if value is None:
        raise BuildError(f"{label}: missing symbol {name}")
    return value


def compile_and_link(clang: str, env: dict[str, str], cmd: list[str],
                     label: str) -> None:
    run([clang] + cmd, env, label)


def base_input(args: argparse.Namespace) -> tuple[Path, Path, Path | None]:
    base_dir = Path(args.base_dir).expanduser() if args.base_dir else None
    if base_dir is not None:
        base_dir = base_dir.resolve()
    def pick(explicit: str | None, names: tuple[str, ...], label: str) -> Path:
        if explicit:
            path = Path(explicit).expanduser()
            if not path.is_absolute():
                path = Path.cwd() / path
            path = path.resolve()
        elif base_dir is not None:
            path = None
            for name in names:
                candidate = base_dir / name
                if candidate.is_file():
                    path = candidate.resolve()
                    break
            if path is None:
                raise BuildError(
                    f"base directory {base_dir} has none of {', '.join(names)}")
        else:
            raise BuildError(f"{label} is required (or use --base-dir)")
        if not path.is_file():
            raise BuildError(f"{label} not found: {path}")
        return path
    ffboot = pick(args.base_ffboot, ("ffboot.bin", "FFBOOT.BIN"), "base ffboot")
    ffinit = pick(args.base_ffinit, ("ffinit.bin", "FFINIT.BIN"), "base ffinit")
    stock = None
    if args.stock_ffboot:
        path = Path(args.stock_ffboot).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        stock = path.resolve()
        if not stock.is_file():
            raise BuildError(f"stock ffboot not found: {stock}")
    return ffboot, ffinit, stock


def build(args: argparse.Namespace) -> dict:
    profile_name = args.profile
    profile = PROFILES[profile_name]
    full = bool(profile.get("full"))
    hotswap = bool(profile.get("hotswap"))
    ai = bool(profile.get("ai"))
    menu = bool(profile.get("menu"))
    inject_pool = bool(profile.get("inject_pool"))
    inject_eye = bool(profile.get("inject_eye"))
    tracker = bool(profile.get("tracker"))
    period = int(args.period if args.period is not None
                 else profile.get("period", 32))
    trace_div = int(args.trace_div if args.trace_div is not None
                    else profile.get("trace_div", 1))
    if period < 1:
        raise BuildError("--period must be >= 1")
    if trace_div < 1 or trace_div & (trace_div - 1):
        raise BuildError("--trace-div must be a positive power of two")
    if menu and not ai:
        raise BuildError("menu profile requires AI runtime")
    if hotswap and not full:
        raise BuildError("hot-swap profile requires FULL")
    if (inject_pool or inject_eye or tracker) and not ai:
        raise BuildError("AI feature selected without AI runtime")

    base_ffboot, base_ffinit, stock_ffboot = base_input(args)
    base_bytes = base_ffboot.read_bytes()
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    if args.stock_base:
        stock_base = True
    elif base_sha == FILM_ICON_DONOR_SHA256:
        stock_base = False
    elif base_sha == OFFICIAL_STOCK_BASE_SHA256:
        stock_base = True
    else:
        raise BuildError(
            "unrecognized base ffboot: expected the xt4-212/X-T4-SDboot base "
            f"({FILM_ICON_DONOR_SHA256}) or the pure official X-T4 2.12 "
            f"openfugaku base ({OFFICIAL_STOCK_BASE_SHA256}); got {base_sha}. "
            "Pass --stock-base explicitly for another pure-official layout."
        )
    if stock_base:
        print("[base] pure official X-T4 2.12 mode (xt4-212 film extras disabled)")
    clang = resolve_clang(args.clang)
    env = os.environ.copy()
    env["PATH"] = str(clang.parent) + os.pathsep + env.get("PATH", "")
    if shutil.which("ld.lld", path=env["PATH"]) is None:
        raise BuildError(
            "LLVM lld was not found (expected ld.lld next to clang or on PATH). "
            "Install the lld package or pass --clang from a complete LLVM toolchain."
        )
    clang_s = str(clang)

    output_arg = args.output or str(ROOT / "artifacts" / f"xt4-{profile_name}")
    output = Path(output_arg).expanduser()
    if not output.is_absolute():
        output = Path.cwd() / output
    output = output.resolve()
    if output.exists():
        raise BuildError(
            f"output directory already exists: {output}; choose a new --output "
            "or remove it explicitly before rebuilding")

    build_dir = Path(args.build_dir).expanduser() if args.build_dir else (
        ROOT / "build" / f"cross-{profile_name}")
    if not build_dir.is_absolute():
        build_dir = Path.cwd() / build_dir
    build_dir = build_dir.resolve()
    build_dir.mkdir(parents=True, exist_ok=True)

    marker = args.build_marker
    defines: list[str] = ["-DGFX_AF3_TARGET_XT4", "-DGFX_AF3_REARM"]
    if marker:
        defines.append(f"-DHS_BUILD_MARKER={marker}")
    if full:
        defines.append("-DGFX_AF3_EMPTY_RESCUE")
    if args.ac48:
        defines.append("-DGFX_AF3_AC48")
    if args.tone_test:
        defines.append("-DGFX_AF3_TEST_TONE_0_10")

    print(f"[1/8] logger ({profile_name})", flush=True)
    logger_obj = build_dir / "native_sd_diagnostic.o"
    logger_elf = build_dir / "logger.elf"
    compile_and_link(clang_s, env, COMMON + defines + [
        "-DGFX_SD_LOG_RTOS_CLOCK", "-DGFX_SD_DIAGNOSTIC", "-Os", "-c",
        str(ROOT / "firmware" / "native_sd_diagnostic.c"), "-o", str(logger_obj),
    ], "logger compile")
    compile_and_link(clang_s, env, LINK_COMMON + [
        "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-logger.ld"),
        "-Wl,-e,gfx_sd_log_init", str(logger_obj), "-o", str(logger_elf),
    ], "logger link")
    logger_symbols = read_symbols(logger_elf)
    log_emit = require_symbol(logger_symbols, "gfx_sd_log_emit", "logger")
    log_init = require_symbol(logger_symbols, "gfx_sd_log_init", "logger")
    log_flush = require_symbol(logger_symbols, "gfx_sd_log_request_flush", "logger")
    log_active = require_symbol(logger_symbols, "gfx_sdlog_active", "logger")
    log_path = require_symbol(logger_symbols, "gfx_sdlog_path", "logger")
    log_index = require_symbol(logger_symbols, "gfx_sdlog_file_index", "logger")

    print(f"[2/8] LUT loader ({profile_name})", flush=True)
    lut_extra = ["-DGFX_LUT_LAZY_LOAD=1"] if menu else []
    lut_obj = build_dir / "native_lut.o"
    lut_elf = build_dir / "lut.elf"
    compile_and_link(clang_s, env, COMMON + defines + lut_extra + [
        "-Oz", "-c", str(ROOT / "firmware" / "native_lut.c"), "-o", str(lut_obj),
    ], "LUT compile")
    compile_and_link(clang_s, env, LINK_COMMON + [
        "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-lut.ld"),
        "-Wl,-e,gfx_lut_get_count", str(lut_obj), "-o", str(lut_elf),
    ], "LUT link")

    print(f"[3/8] AF module ({profile_name})", flush=True)
    af_ld = ROOT / "configs" / ("xt4-2.12-full.ld" if full else "xt4-2.12.ld")
    af_runtime_obj = build_dir / "af3-runtime.o"
    af_extra: list[str] = []
    empty_rescue_obj = build_dir / "empty-rescue.o"
    if full:
        compile_and_link(clang_s, env, COMMON + defines + [
            "-Os", "-c", str(ROOT / "firmware" / "native_xp4_empty_rescue.c"),
            "-o", str(empty_rescue_obj),
        ], "empty-rescue compile")
        af_extra = [str(empty_rescue_obj)]
    compile_and_link(clang_s, env, COMMON + defines + [
        "-Os", "-c", str(ROOT / "firmware" / "native_xp4_af3_runtime.c"),
        "-o", str(af_runtime_obj),
    ], "AF runtime compile")
    af_elf = build_dir / "af3.elf"
    compile_and_link(clang_s, env, COMMON + defines + [
        "-O2", "-nostdlib", "-fuse-ld=lld", "-Wl,-T," + str(af_ld),
        "-Wl,-e,gfx_af3_native_init",
        str(ROOT / "strategies" / "native_xp4_af3.c"),
        str(ROOT / "strategies" / "native_xp4_170.c"),
        str(ROOT / "strategies" / "native_xp4_af3_live.c"),
        str(ROOT / "firmware" / "native_xp4_af3_geometry.c"),
        str(af_runtime_obj), *af_extra, "-o", str(af_elf),
    ], "AF link")

    log_defines = list(defines) + [
        "-DGFX_AF3_SD_LOG=1",
        f"-DGFX_AF3_LOG_EMIT=0x{log_emit:x}",
        f"-DGFX_AF3_LOG_INIT=0x{log_init:x}",
        "-DGFX_AF3_DATA_ADDRESS=0x04340000u",
        f"-DGFX_AI_AF_PERIOD={period}",
        f"-DGFX_AI_AF_TRACE_DIV={trace_div}",
    ]
    hotswap_abi = None
    hotswap_cfg = json.loads(
        (ROOT / "configs" / "xt4-2.12-hotswap.json").read_text("utf-8"))
    if hotswap:
        if ai:
            key = "ai_build_abi_version" if menu else "ai_no_menu_abi_version"
        else:
            key = "abi_version"
        hotswap_abi = int(hotswap_cfg[key])
        log_defines += [
            "-DGFX_HOTSWAP_ENABLE=1",
            f"-DGFX_HOTSWAP_ABI_VERSION={hotswap_abi}",
        ]
    if ai:
        log_defines.append("-DGFX_AI_AF_READONLY=1")
    if inject_pool:
        log_defines.append("-DGFX_AI_AF_INJECT_POOL=1")
    if inject_eye:
        log_defines.append("-DGFX_AI_AF_INJECT_EYE=1")
    if tracker:
        log_defines.append("-DGFX_AI_AF_TRACKER=1")

    ai_menu_defines = ["-DGFX_AI_AF_MENU=1"] if menu else []
    hotswap_ai_defines: list[str] = []
    if ai:
        hotswap_ai_defines.append("-DGFX_AI_AF_READONLY=1")
    if menu:
        hotswap_ai_defines.append("-DGFX_AI_AF_MENU=1")

    ai_objs: list[str] = []
    if ai:
        print(f"[4/8] AI AF objects ({profile_name})", flush=True)
        ai_dir = ROOT / "firmware" / "ai_af"
        ai_smlad = build_dir / "ai_smlad.o"
        compile_and_link(clang_s, env, COMMON + log_defines + ai_menu_defines + [
            "-O2", "-marm", "-c", str(ai_dir / "ai_smlad.S"), "-o", str(ai_smlad),
        ], "AI SMLAD compile")
        ai_objs.append(str(ai_smlad))
        for src in ("ai_nn", "ai_models", "ai_tracker_v4", "ai_af_xt4_readonly"):
            obj = build_dir / f"{src}.o"
            compile_and_link(clang_s, env, COMMON + log_defines + ai_menu_defines + [
                "-O2", "-mthumb", "-c", str(ai_dir / f"{src}.c"), "-o", str(obj),
            ], f"AI {src} compile")
            ai_objs.append(str(obj))
        ai_fn = build_dir / "ai_fn_bridge.o"
        compile_and_link(clang_s, env, COMMON + log_defines + ai_menu_defines + [
            "-O2", "-marm", "-c", str(ai_dir / "ai_fn_bridge.S"), "-o", str(ai_fn),
        ], "AI Fn bridge compile")
        ai_objs.append(str(ai_fn))
    else:
        print(f"[4/8] AI AF objects skipped ({profile_name})", flush=True)

    runtime_opt = "-Oz" if ai else "-Os"
    af_runtime_log_obj = build_dir / "af3-runtime-log.o"
    compile_and_link(clang_s, env, COMMON + log_defines + [
        runtime_opt, "-c", str(ROOT / "firmware" / "native_xp4_af3_runtime.c"),
        "-o", str(af_runtime_log_obj),
    ], "AF logging runtime compile")
    af_log_elf = build_dir / "af3-log.elf"
    compile_and_link(clang_s, env, COMMON + log_defines + [
        "-O2", "-nostdlib", "-fuse-ld=lld", "-Wl,-T," + str(af_ld),
        "-Wl,-e,gfx_af3_native_init",
        str(ROOT / "strategies" / "native_xp4_af3.c"),
        str(ROOT / "strategies" / "native_xp4_170.c"),
        str(ROOT / "strategies" / "native_xp4_af3_live.c"),
        str(ROOT / "firmware" / "native_xp4_af3_geometry.c"),
        str(af_runtime_log_obj), *ai_objs, *af_extra, "-o", str(af_log_elf),
    ], "AF logging link")

    print(f"[5/8] eye modules ({profile_name})", flush=True)
    af_log_symbols = read_symbols(af_log_elf)
    native_eye_defines = list(defines)
    eye_extra: list[str] = []
    ai_fixed_defines: list[str] = []
    if ai:
        fixed_init = require_symbol(
            af_log_symbols, "gfx_ai_af_readonly_init", "AF log")
        fixed_frame = require_symbol(
            af_log_symbols, "gfx_ai_af_readonly_frame", "AF log")
        fixed_inject = require_symbol(
            af_log_symbols, "gfx_ai_af_xt4_inject_pool", "AF log")
        ai_fixed_defines = [
            "-DGFX_AI_AF_FIXED_CALLS=1",
            f"-DGFX_AI_AF_FIXED_FRAME=0x{fixed_frame:x}",
            f"-DGFX_AI_AF_FIXED_INIT=0x{fixed_init:x}",
            f"-DGFX_AI_AF_FIXED_INJECT=0x{fixed_inject:x}",
        ]
    lut_menu_ai_defines: list[str] = []
    if menu:
        menu_set = require_symbol(
            af_log_symbols, "gfx_ai_af_set_mode", "AF log")
        menu_install = require_symbol(
            af_log_symbols, "gfx_ai_af_menu_install", "AF log")
        menu_get = require_symbol(
            af_log_symbols, "gfx_ai_af_menu_get_hook", "AF log")
        for name, value in (("set mode", menu_set), ("menu install", menu_install),
                            ("menu get", menu_get)):
            if not value & 1:
                raise BuildError(
                    f"AI menu function {name} address lacks Thumb bit: {value:#x}")
        lut_menu_ai_defines = [
            "-DGFX_AI_AF_MENU=1",
            f"-DGFX_AI_AF_FIXED_SET_MODE=0x{menu_set:x}",
            f"-DGFX_AI_AF_FIXED_MENU_INSTALL=0x{menu_install:x}",
            f"-DGFX_AI_AF_FIXED_MENU_GET_HOOK=0x{menu_get:x}",
        ]
    if inject_eye:
        eye_hook = require_symbol(
            af_log_symbols, "gfx_ai_af_xt4_apply_eye", "AF log")
        if not eye_hook & 1:
            raise BuildError(
                f"AI eye hook address lacks Thumb bit: {eye_hook:#x}")
        native_eye_defines.append(f"-DGFX_AI_AF_EYE_HOOK=0x{eye_hook:x}")

    eye_flow_obj = build_dir / "native_eye_flow.o"
    window36_obj = build_dir / "native_eye_window36.o"
    compile_and_link(clang_s, env, COMMON + defines + [
        "-O2", "-c", str(ROOT / "firmware" / "native_eye_flow.c"),
        "-o", str(eye_flow_obj),
    ], "eye flow compile")
    compile_and_link(clang_s, env, COMMON + native_eye_defines + eye_extra + [
        "-O2", "-c", str(ROOT / "firmware" / "native_eye_window36.c"),
        "-o", str(window36_obj),
    ], "eye window36 compile")
    eye_window36_elf = build_dir / "eye_window36.elf"
    eye_flow_elf = build_dir / "eye_flow.elf"
    compile_and_link(clang_s, env, LINK_COMMON + [
        "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-eye-window36.ld"),
        "-Wl,-e,gfx_native_eye_missing_retry", str(window36_obj),
        "-o", str(eye_window36_elf),
    ], "eye window36 link")
    compile_and_link(clang_s, env, LINK_COMMON + [
        "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-eye-flow.ld"),
        "-Wl,-e,gfx_eye_resample", str(eye_flow_obj), "-o", str(eye_flow_elf),
    ], "eye flow link")

    eye_model_elf = build_dir / "eye_flow_model.elf"
    eye_model_log_elf = build_dir / "eye_flow_model_log.elf"
    run([sys.executable, str(ROOT / "tools" / "build_eye_model.py"),
         "--clang", clang_s, "--output", str(eye_model_elf)], env, "eye model build")
    eye_model_log_cmd = [
        sys.executable, str(ROOT / "tools" / "build_eye_model.py"),
        "--clang", clang_s, "--logger-elf", str(logger_elf),
        "--output", str(eye_model_log_elf),
    ]
    if hotswap:
        eye_model_log_cmd += ["--emit-source", str(build_dir / "eye_flow_model_log.c")]
    run(eye_model_log_cmd, env, "logging eye model build")
    eye_flow_model_log_c = build_dir / "eye_flow_model_log.c"

    if hotswap:
        print(f"[6/8] hot-swap controller + Slot B ({profile_name})", flush=True)
        if hotswap_abi is None:
            raise BuildError("internal error: hot-swap ABI was not selected")
        hotswap_opt = "-Oz" if ai else "-Os"
        hotswap_obj = build_dir / "native_hotswap.o"
        lut_menu_obj = build_dir / "native_lut_menu.o"
        compile_and_link(clang_s, env, COMMON + defines + hotswap_ai_defines + [
            f"-DGFX_HOTSWAP_ABI_VERSION={hotswap_abi}",
            f"-DGFX_HOTSWAP_LOG_EMIT=0x{log_emit:x}",
            f"-DGFX_HOTSWAP_LOG_FLUSH=0x{log_flush:x}",
            f"-DGFX_HOTSWAP_LOG_ACTIVE_ADDR=0x{log_active:x}",
            f"-DGFX_HOTSWAP_LOG_PATH_ADDR=0x{log_path:x}",
            f"-DGFX_HOTSWAP_LOG_INDEX_ADDR=0x{log_index:x}",
            hotswap_opt, "-c", str(ROOT / "firmware" / "native_hotswap.c"),
            "-o", str(hotswap_obj),
        ], "hot-swap controller compile")
        compile_and_link(clang_s, env, COMMON + defines + lut_menu_ai_defines + [
            "-Os", "-c", str(ROOT / "firmware" / "native_lut_menu.c"),
            "-o", str(lut_menu_obj),
        ], "LUT menu controller compile")
        hotswap_elf = build_dir / "hotswap.elf"
        compile_and_link(clang_s, env, LINK_COMMON + [
            "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-hotswap.ld"),
            "-Wl,-e,gfx_hotswap_init", str(hotswap_obj), str(lut_menu_obj),
            "-o", str(hotswap_elf),
        ], "hot-swap controller link")

        hot_objs = build_dir / "hotswap_objs"
        hot_objs.mkdir(parents=True, exist_ok=True)
        hot_strategy_objs: list[str] = []
        for src in ("native_xp4_af3", "native_xp4_170", "native_xp4_af3_live"):
            obj = hot_objs / f"{src}.o"
            compile_and_link(clang_s, env, COMMON + log_defines + [
                "-O2", "-c", str(ROOT / "strategies" / f"{src}.c"), "-o", str(obj),
            ], f"Slot B {src} compile")
            hot_strategy_objs.append(str(obj))
        hot_geometry = hot_objs / "native_xp4_af3_geometry.o"
        compile_and_link(clang_s, env, COMMON + log_defines + [
            "-O2", "-c", str(ROOT / "firmware" / "native_xp4_af3_geometry.c"),
            "-o", str(hot_geometry),
        ], "Slot B geometry compile")
        hot_runtime = hot_objs / "native_xp4_af3_runtime_log.o"
        compile_and_link(clang_s, env, COMMON + log_defines + ai_fixed_defines + [
            runtime_opt, "-c", str(ROOT / "firmware" / "native_xp4_af3_runtime.c"),
            "-o", str(hot_runtime),
        ], "Slot B runtime compile")
        hot_eye_log = hot_objs / "eye_flow_model_log.o"
        compile_and_link(clang_s, env, COMMON + defines + [
            "-Os", f"-DGFX_EYE_LOG_INIT=0x{log_init:x}",
            f"-DGFX_EYE_LOG_EMIT=0x{log_emit:x}",
            "-c", str(eye_flow_model_log_c), "-o", str(hot_eye_log),
        ], "Slot B eye log compile")
        probe_obj = hot_objs / "hotswap_probe.o"
        compile_and_link(clang_s, env, COMMON + [
            "-c", str(ROOT / "firmware" / "hotswap_probe.S"), "-o", str(probe_obj),
        ], "Slot B probe compile")
        slot_b_elf = build_dir / "slot_b.elf"
        compile_and_link(clang_s, env, LINK_COMMON + [
            "-Wl,-T," + str(ROOT / "configs" / "xt4-2.12-slotb.ld"),
            "-Wl,-e,gfx_af3_native_init",
            *hot_strategy_objs, str(hot_geometry),
            *af_extra, str(window36_obj),
            str(hot_eye_log), str(probe_obj), str(hot_runtime),
            "-o", str(slot_b_elf),
        ], "Slot B link")
        run([
            sys.executable, str(ROOT / "tools" / "build_hotswap.py"),
            "--af-elf", str(af_log_elf),
            "--eye-flow-elf", str(eye_model_log_elf),
            "--eye-window36-elf", str(eye_window36_elf),
            "--slot-b-elf", str(slot_b_elf),
            "--abi-version", str(hotswap_abi),
            "--output", str(build_dir / "HOTSWAP.BIN"),
        ], env, "hot-swap container build")
    else:
        print(f"[6/8] hot-swap controller skipped ({profile_name})", flush=True)

    print(f"[7/8] image assembly ({profile_name})", flush=True)
    image_cmd = [
        sys.executable, str(ROOT / "tools" / "build_xt4_image.py"),
        "--ffboot", str(base_ffboot), "--ffinit", str(base_ffinit),
        "--elf", str(af_log_elf), "--logger-elf", str(logger_elf),
        "--eye-flow-elf", str(eye_model_log_elf),
        "--eye-window36-elf", str(eye_window36_elf),
        "--lut-elf", str(lut_elf), "--output", str(output),
    ]
    if stock_ffboot is not None:
        if not stock_base:
            image_cmd += ["--stock-ffboot", str(stock_ffboot)]
    if stock_base:
        image_cmd += ["--stock-base"]
    if hotswap:
        image_cmd += [
            "--hotswap-elf", str(build_dir / "hotswap.elf"),
            "--hotswap-container", str(build_dir / "HOTSWAP.BIN"),
        ]
    run(image_cmd, env, "image assembly")

    print(f"[8/8] hashes ({profile_name})", flush=True)
    result = {"profile": profile_name, "output": str(output)}
    for name in ("ffboot.bin", "ffinit.bin") + (("HOTSWAP.BIN",) if hotswap else ()):
        path = output / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        result[name] = {"sha256": digest, "bytes": path.stat().st_size}
        print(f"  {name}: {digest} ({path.stat().st_size} bytes)")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the modified X-T4 firmware locally (cross-platform; "
                    "requires Python 3 and an LLVM clang/lld toolchain).",
    )
    parser.add_argument("--profile", choices=sorted(PROFILES),
                        default="ai-menu",
                        help="build profile (default: ai-menu)")
    parser.add_argument("--base-dir",
                        help="directory containing user-supplied ffboot.bin and ffinit.bin")
    parser.add_argument("--base-ffboot", help="user-supplied base ffboot.bin")
    parser.add_argument("--base-ffinit", help="user-supplied base ffinit.bin")
    parser.add_argument("--stock-ffboot",
                        help="optional official 2.12 ffboot for film-resource restoration")
    parser.add_argument("--stock-base", action="store_true",
                        help="force pure official X-T4 2.12 base mode "
                             "(auto-detected for the known openfugaku base)")
    parser.add_argument("--output", default=None,
                        help="output directory (must not exist; default: "
                             "artifacts/xt4-<profile>)")
    parser.add_argument("--build-dir",
                        help="intermediate object/ELF directory (default: build/cross-<profile>)")
    parser.add_argument("--clang",
                        help="clang executable (default: $CLANG, Homebrew LLVM on macOS, or PATH)")
    parser.add_argument("--build-marker", default="0x00111602u",
                        help="0xBD log marker, or empty string to omit it")
    parser.add_argument("--period", type=int, default=None,
                        help="AI AF period override (profile default: 1 for AI)")
    parser.add_argument("--trace-div", type=int, default=None,
                        help="AI trace divisor override (profile default: 8 for AI)")
    parser.add_argument("--ac48", action="store_true",
                        help="enable the experimental AC48 thresholds")
    parser.add_argument("--tone-test", action="store_true",
                        help="enable GFX_AF3_TEST_TONE_0_10")
    args = parser.parse_args(argv)
    try:
        build(args)
    except (BuildError, ImageBuildError, OSError, ValueError, KeyError) as exc:
        print(f"build_firmware: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
