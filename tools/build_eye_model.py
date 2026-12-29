#!/usr/bin/env python3
"""Build a versioned X-T4 eye ranker ELF against the current SD logger.

The ranker model is generated from configs/eye-ranker.json with the X-T4
accept/margin overrides from configs/xt4-2.12-eye-model.json. Every output
carries .modulemeta; logging variants also carry .logdeps, derived from the
logger ELF in the same invocation so a stale logger address cannot be linked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import (  # noqa: E402
    BuildError,
    load_symbols_bytes,
    parse_logdeps,
    parse_modulemeta,
    read_section_bytes,
)
from patch_ffboot import parse_segments  # noqa: E402

MODEL_BYTES = 2200
MODEL_TREES = 12
MODEL_NODES = 180


def load_model(config_path: Path, accept_override: int | None,
               margin_override: int | None) -> tuple[dict, bytes, dict]:
    config = json.loads(config_path.read_text("utf-8"))
    binary = bytes.fromhex(config["binary_hex"])
    if len(binary) != MODEL_BYTES:
        raise BuildError(f"eye model blob is {len(binary)} bytes, expected {MODEL_BYTES}")
    enabled, trees, accept, margin = struct.unpack_from("<4i", binary, 0)
    roots = list(struct.unpack_from("<12h", binary, 16))
    nodes = [struct.unpack_from("<6h", binary, 40 + index * 12)
             for index in range(MODEL_NODES)]
    if enabled != 1 or trees != MODEL_TREES or trees != config.get("trees", trees):
        raise BuildError("eye model header does not match the configured tree count")
    for root in roots:
        if not 0 <= root < MODEL_NODES:
            raise BuildError(f"eye model root {root} is out of range")
    for index, (feature, threshold, left, right, score, unused) in enumerate(nodes):
        if feature >= 0:
            if feature >= 17:
                raise BuildError(f"eye model node {index} feature {feature} is out of range")
            if not (0 <= left < MODEL_NODES and 0 <= right < MODEL_NODES):
                raise BuildError(f"eye model node {index} child index is out of range")
    # Validate each tree is acyclic and bounded in depth.
    depths = {}
    for root in roots:
        stack = [(root, 0)]
        while stack:
            index, depth = stack.pop()
            if depth > max(1, int(config.get("depth", 3))):
                raise BuildError(f"eye model node {index} exceeds the configured depth")
            if index in depths:
                if depths[index] != depth:
                    raise BuildError(f"eye model node {index} is reached at conflicting depths")
                continue
            depths[index] = depth
            feature, _threshold, left, right, _score, _unused = nodes[index]
            if feature >= 0:
                stack.append((left, depth + 1))
                stack.append((right, depth + 1))
    if config.get("nodes") is not None and config["nodes"] != len(depths):
        raise BuildError("reachable eye model node count does not match configs/eye-ranker.json")
    accept = accept if accept_override is None else accept_override
    margin = margin if margin_override is None else margin_override
    if not 0 <= accept <= 0x7FFFFFFF or not 0 <= margin <= 0x7FFFFFFF:
        raise BuildError("eye model accept/margin must be non-negative 32-bit integers")
    blob = bytearray(binary)
    struct.pack_into("<4i", blob, 0, 1, trees, accept, margin)
    metadata = {
        "enabled": 1,
        "trees": trees,
        "accept": accept,
        "margin": margin,
        "reachable_nodes": len(depths),
    }
    return config, bytes(blob), metadata


def generate_source(source_path: Path, output_path: Path, blob: bytes) -> Path:
    enabled, trees, accept, margin = struct.unpack_from("<4i", blob, 0)
    roots = struct.unpack_from("<12h", blob, 16)
    nodes = [struct.unpack_from("<6h", blob, 40 + index * 12)
             for index in range(MODEL_NODES)]
    literal = (
        "{" + ",".join(map(str, (enabled, trees, accept, margin))) + ",{"
        + ",".join(map(str, roots)) + "},{"
        + ",".join("{" + ",".join(map(str, row)) + "}" for row in nodes) + "}}"
    )
    text = source_path.read_text("utf-8")
    token = "volatile EyeRankModel gfx_eye_rank_model = {0};"
    if text.count(token) != 1:
        raise BuildError("native_eye_flow.c model definition anchor was not found exactly once")
    text = text.replace(
        token,
        'static const EyeRankModel gfx_eye_rank_model __attribute__((used, section(".eye_rank_model"))) = '
        + literal + ";",
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text, "utf-8")
    return output_path


def logger_addresses(logger_elf: Path) -> tuple[int, int]:
    data = logger_elf.read_bytes()
    symbols = load_symbols_bytes(data, logger_elf.name)
    segments = parse_segments(data)
    values = []
    for name in ("gfx_sd_log_init", "gfx_sd_log_emit"):
        value = symbols.get(name)
        if value is None:
            raise BuildError(f"logger {logger_elf} has no {name} symbol")
        if not any(segment["filesz"] > 0 and (segment["flags"] & 1)
                   and segment["address"] <= value < segment["address"] + segment["filesz"]
                   for segment in segments):
            raise BuildError(f"logger {name} at {value:#x} is not in executable code")
        values.append(value)
    return values[0], values[1]


def build(args: argparse.Namespace) -> dict:
    def resolve(path: Path) -> Path:
        return path if path.is_absolute() else ROOT / path

    config_path = args.config if args.config.is_absolute() else ROOT / args.config
    model_config = json.loads(config_path.read_text("utf-8"))
    model_path = resolve(args.model) if args.model is not None else ROOT / model_config.get(
        "model", "configs/eye-ranker.json")
    source_path = resolve(args.source)
    linker_path = resolve(args.linker) if args.linker is not None else ROOT / model_config.get(
        "linker", "configs/xt4-2.12-eye-model.ld")
    accept = args.accept if args.accept is not None else model_config.get("accept")
    margin = args.margin if args.margin is not None else model_config.get("margin")
    _config, blob, model_meta = load_model(model_path, accept, margin)
    logging = args.logger_elf is not None
    logger_path = resolve(args.logger_elf) if args.logger_elf is not None else None
    init_addr = emit_addr = 0
    if logging:
        init_addr, emit_addr = logger_addresses(logger_path)
    output = args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    emit_source = resolve(args.emit_source) if args.emit_source is not None else None
    inputs = [("config", config_path), ("model", model_path), ("source", source_path),
              ("linker", linker_path)]
    if logger_path is not None:
        inputs.append(("logger", logger_path))
    for label, input_path in inputs:
        try:
            aliased = (output.exists() and input_path.exists()
                       and output.samefile(input_path))
        except OSError:
            aliased = False
        if aliased or output.resolve() == input_path.resolve():
            raise BuildError(f"output {output} aliases the {label} input {input_path}")
    # Generated C/object files live only in a temporary directory; never derive
    # their path from firmware/native_eye_flow.c or the caller's output path.
    tmpdir = Path(tempfile.mkdtemp(prefix=".xt4-eye-model-", dir=str(output.parent)))
    # Keep the basename stable so STT_FILE (and therefore the ELF hash) does
    # not depend on the random temporary directory.
    generated = tmpdir / f"{output.stem}.c"
    obj = tmpdir / f"{output.stem}.o"
    try:
        generate_source(source_path, generated, blob)
        if emit_source is not None:
            emit_source.parent.mkdir(parents=True, exist_ok=True)
            emit_source.write_text(generated.read_text("utf-8"), "utf-8")
        clang = str(args.clang or ("/opt/homebrew/opt/llvm/bin/clang"
                                   if Path("/opt/homebrew/opt/llvm/bin/clang").exists()
                                   else "clang"))
        common = [
            clang, "--target=armv7-none-eabi", "-mcpu=cortex-a7", "-marm",
            "-mfloat-abi=soft", "-ffreestanding", "-fno-builtin",
            "-fno-stack-protector", "-I" + str(ROOT / "firmware"), "-Os",
        ]
        if logging:
            common += [f"-DGFX_EYE_LOG_INIT=0x{init_addr:08x}u",
                       f"-DGFX_EYE_LOG_EMIT=0x{emit_addr:08x}u"]
        subprocess.run(common + ["-c", str(generated), "-o", str(obj)], check=True)
        entry = args.entry or model_config.get("entry", "gfx_eye_resample")
        subprocess.run(
            common + ["-nostdlib", "-fuse-ld=lld", "-Wl,-T," + str(linker_path),
                      "-Wl,-e," + entry, str(obj), "-o", str(output)],
            check=True,
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    output_data = output.read_bytes()
    meta = parse_modulemeta(read_section_bytes(output_data, ".modulemeta", output.name))
    deps = parse_logdeps(read_section_bytes(output_data, ".logdeps", output.name))
    if meta is None or meta["logging"] != (1 if logging else 0):
        raise BuildError("built eye model has wrong or missing .modulemeta logging state")
    if logging:
        if deps != {"init": init_addr, "emit": emit_addr}:
            raise BuildError("built eye model .logdeps does not match the supplied logger")
    elif deps is not None:
        raise BuildError("non-logging eye model unexpectedly contains .logdeps")
    model_section = read_section_bytes(output_data, ".eye_model", output.name)
    if model_section != blob:
        raise BuildError("built .eye_model bytes do not match the generated model")
    symbols = load_symbols_bytes(output_data, output.name)
    for name in (entry, "gfx_eye_region_features", "gfx_eye_select"):
        if name not in symbols:
            raise BuildError(f"built eye model is missing symbol {name}")
    return {
        "output": str(output),
        "sha256": hashlib.sha256(output_data).hexdigest(),
        "model": model_meta,
        "logging": logging,
        "logger": {"init": init_addr, "emit": emit_addr} if logging else None,
        "symbols": {name: symbols[name] for name in
                    (entry, "gfx_eye_region_features", "gfx_eye_select")},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clang", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "xt4-2.12-eye-model.json")
    parser.add_argument("--model", type=Path, default=None)
    parser.add_argument("--source", type=Path, default=ROOT / "firmware" / "native_eye_flow.c")
    parser.add_argument("--linker", type=Path, default=None)
    parser.add_argument("--logger-elf", type=Path, default=None,
                        help="current logger ELF; supplying it builds a logging eye model")
    parser.add_argument("--entry", default=None)
    parser.add_argument("--accept", type=int, default=None)
    parser.add_argument("--margin", type=int, default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--emit-source", type=Path, default=None,
                        help="optional path to keep the generated ranker C source "
                             "(needed for the Slot B mega link)")
    args = parser.parse_args(argv)
    try:
        result = build(args)
    except (BuildError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"build_eye_model: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"eye model OK -> {result['output']} "
          f"(accept={result['model']['accept']} margin={result['model']['margin']} "
          f"trees={result['model']['trees']} logging={'yes' if result['logging'] else 'no'} "
          f"sha256={result['sha256'][:16]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
