#!/usr/bin/env python3
"""Negative ABI, build-mode and snapshot tests against a complete build directory.

This is deliberately separate from verify_xt4_hooks.py so an archive of a single
ELF pair can be verified without requiring every sibling build artifact.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import struct
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from build_xt4_image import (  # noqa: E402
    AF3_FEATURE_FOURTH,
    AF3_FEATURE_EMPTY_RESCUE,
    BuildError,
    load_modules,
    validate_af_features,
    validate_log_dependencies,
    validate_manifest,
)


def fail(message: str) -> None:
    raise SystemExit(f"verify_abi_negative: FAIL: {message}")


def expect_error(fn, label: str, contains: str | None = None) -> str:
    try:
        fn()
    except (BuildError, ValueError) as exc:
        text = str(exc)
        if contains and contains not in text:
            fail(f"{label}: expected error containing {contains!r}, got {text!r}")
        return text
    fail(f"{label}: expected BuildError was not raised")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--expect-af3-flags", type=lambda value: int(value, 0),
                        default=None)
    parser.add_argument("--allow-experimental-fourth", action="store_true")
    args = parser.parse_args(argv)
    build_dir = args.build_dir
    allow_fourth = args.allow_experimental_fourth

    required = ("af3.elf", "af3-log.elf", "eye_flow.elf", "eye_flow_model.elf",
                "eye_flow_model_log.elf", "eye_window36.elf", "logger.elf")
    for name in required:
        if not (build_dir / name).exists():
            fail(f"missing build artifact: {build_dir / name}")

    try:
        default_fixture = load_modules([
            ("af", build_dir / "af3.elf"),
            ("eye_flow", build_dir / "eye_flow.elf"),
            ("eye_window36", build_dir / "eye_window36.elf"),
        ])[2]
        logging_fixture = load_modules([
            ("af", build_dir / "af3-log.elf"),
            ("eye_flow", build_dir / "eye_flow_model_log.elf"),
            ("eye_window36", build_dir / "eye_window36.elf"),
            ("logger", build_dir / "logger.elf"),
        ])[2]
    except BuildError as exc:
        fail(f"could not load build fixtures: {exc}")

    def check(mods):
        return validate_log_dependencies(
            mods, allow_experimental_fourth=allow_fourth)

    def check_safe(mods):
        return validate_log_dependencies(mods, allow_experimental_fourth=False)

    default_af = next(m for m in default_fixture if m["role"] == "af")
    logging_af = next(m for m in logging_fixture if m["role"] == "af")
    if args.expect_af3_flags is not None:
        for label, module in (("af3.elf", default_af), ("af3-log.elf", logging_af)):
            flags = module["features"]["flags"]
            if flags != args.expect_af3_flags:
                fail(f"{label}: AF3 features are 0x{flags:08x}, expected "
                     f"0x{args.expect_af3_flags:08x}")
    flags = default_af["features"]["flags"]
    if flags & AF3_FEATURE_FOURTH and not allow_fourth:
        expect_error(lambda: validate_af_features(default_fixture, False),
                     "experimental fourth feature without --allow-experimental-fourth",
                     "experimental GFX_AF3_FOURTH")
    elif flags & AF3_FEATURE_FOURTH:
        validate_af_features(default_fixture, True)

    # Positive controls: the complete fixtures must be valid before mutations.
    if check(default_fixture) is not None:
        fail("default fixture unexpectedly declared logging dependencies")
    if check(logging_fixture) is None:
        fail("logging fixture did not declare logging dependencies")

    experimental_fixture = bool(flags & AF3_FEATURE_FOURTH)
    safe_fixture = None
    if not experimental_fixture:
        # Build a guaranteed safe AF fixture for safe-mode negative cases.
        safe_fixture = copy.deepcopy(default_fixture)
        safe_af = next(m for m in safe_fixture if m["role"] == "af")
        safe_af["features"]["fourth"] = False
        safe_af["features"]["flags"] &= ~AF3_FEATURE_FOURTH
        safe_af["eye4_bytes"] = 0
        safe_af["symbols"].pop("gfx_af3_native_fourth", None)
        validate_af_features(copy.deepcopy(safe_fixture), allow_fourth)

    # logger / logdeps pairing
    expect_error(lambda: check([m for m in logging_fixture if m["role"] != "logger"]),
                 "logging modules without logger", "requires --logger-elf")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "logger")["symbols"]["gfx_sd_log_init"] += 4
    expect_error(lambda: check(wrong), "logger init mismatch", "logger mismatch")

    logging_eye = next(m for m in logging_fixture if m["role"] == "eye_flow")
    current_emit = logging_eye["logdeps"]["emit"]
    old_emit = 0x008958A8
    if old_emit == current_emit:
        old_emit += 4
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "eye_flow")["logdeps"]["emit"] = old_emit
    expect_error(lambda: check(wrong), "old eye logger emit address",
                 "logger mismatch")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "eye_flow")["logdeps"]["emit"] += 4
    expect_error(lambda: check(wrong), "eye logger emit mismatch", "logger mismatch")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "eye_flow")["logdeps"]["init"] += 4
    expect_error(lambda: check(wrong), "eye logger init mismatch", "logger mismatch")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "eye_flow")["modulemeta"] = None
    expect_error(lambda: check(wrong), "unversioned eye model", "lacks .modulemeta")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "eye_flow")["logdeps"] = None
    expect_error(lambda: check(wrong), "logging eye model without logdeps",
                 "missing its .logdeps")
    wrong = copy.deepcopy(logging_fixture)
    eye = next(m for m in wrong if m["role"] == "eye_flow")
    eye["modulemeta"]["logging"] = 0
    expect_error(lambda: check(wrong), "non-logging eye model with logdeps",
                 "unexpectedly contains .logdeps")
    wrong = copy.deepcopy(logging_fixture)
    next(m for m in wrong if m["role"] == "logger")["modulemeta"] = None
    expect_error(lambda: check(wrong), "unversioned logger", "lacks .modulemeta")

    # Mixed configurations: replace, do not append, the eye module.
    mixed = copy.deepcopy(safe_fixture if safe_fixture is not None else default_fixture)
    mixed = [m for m in mixed if m["role"] != "eye_flow"]
    mixed.append(copy.deepcopy(logging_eye))
    if len([m for m in mixed if m["role"] == "eye_flow"]) != 1:
        fail("mixed fixture has the wrong number of eye_flow modules")
    expect_error(lambda: check(mixed), "logging eye model with non-logging AF",
                 "logging eye module")
    mixed = copy.deepcopy(safe_fixture if safe_fixture is not None else default_fixture)
    mixed.append(copy.deepcopy(
        next(m for m in logging_fixture if m["role"] == "logger")))
    expect_error(lambda: check(mixed), "default AF with logger", "not a logging build")

    # Metadata and feature negatives.
    stale = copy.deepcopy(safe_fixture if safe_fixture is not None else default_fixture)
    next(m for m in stale if m["role"] == "af")["modulemeta"] = None
    expect_error(lambda: check(stale), "AF without modulemeta", "lacks .modulemeta")
    stale = copy.deepcopy(safe_fixture if safe_fixture is not None else default_fixture)
    next(m for m in stale if m["role"] == "af")["features"] = None
    expect_error(lambda: check(stale), "AF without .af3features", "lacks .af3features")
    if safe_fixture is not None:
        stale = copy.deepcopy(safe_fixture)
        af_bad = next(m for m in stale if m["role"] == "af")
        af_bad["features"]["fourth"] = True
        af_bad["features"]["flags"] |= AF3_FEATURE_FOURTH
        expect_error(lambda: check_safe(stale),
                     "fourth feature requires explicit experimental allowance",
                     "experimental GFX_AF3_FOURTH")
        stale = copy.deepcopy(safe_fixture)
        af_bad = next(m for m in stale if m["role"] == "af")
        af_bad["eye4_bytes"] = 4
        expect_error(lambda: check(stale), "safe AF with stray .eye4", ".eye4")
        stale = copy.deepcopy(safe_fixture)
        af_bad = next(m for m in stale if m["role"] == "af")
        af_bad["symbols"]["gfx_af3_native_fourth"] = 0x00897200
        expect_error(lambda: check(stale), "safe AF with fourth symbol",
                     "gfx_af3_native_fourth")
        stale = copy.deepcopy(safe_fixture)
        af_bad = next(m for m in stale if m["role"] == "af")
        af_bad["symbols"].pop("gfx_af3_native_eye_result", None)
        af_bad["features"]["empty_rescue"] = True
        af_bad["features"]["flags"] |= AF3_FEATURE_EMPTY_RESCUE
        expect_error(lambda: check(stale), "empty-rescue feature without wrapper",
                     "gfx_af3_native_eye_result")
        stale = copy.deepcopy(safe_fixture)
        af_bad = next(m for m in stale if m["role"] == "af")
        for segment in af_bad["segments"]:
            if segment["filesz"] and (segment["flags"] & 1):
                # movw r0,#0xf938 ; movt r0,#0x0490 -> 0x0490F938
                segment["payload"] += struct.pack("<II", 0xE30F0938, 0xE3400490)
                break
        expect_error(lambda: check(stale), "safe AF with high-address movw/movt",
                     "high addresses")
    elif allow_fourth:
        stale = copy.deepcopy(default_fixture)
        next(m for m in stale if m["role"] == "af")["eye4_bytes"] = 0
        expect_error(lambda: validate_af_features(stale, True),
                     "experimental fourth without .eye4 code", ".eye4")

    manifest = json.loads(
        (ROOT / "configs" / "xt4-2.12-hooks.json").read_text("utf-8"))
    broken = copy.deepcopy(manifest)
    for hook in broken["direct_bl_hooks"]:
        if hook["name"] == "eye_result":
            hook["target"] = "gfx_af3_native_fourth"
    expect_error(lambda: validate_manifest(broken),
                 "eye_result target must be gfx_af3_native_eye_result",
                 "eye_result hook must target")

    # Regression test: one ELF, one read. A second read must not change any
    # metadata, segments or reported hash for the same module.
    target = build_dir / "af3.elf"
    first = target.read_bytes()
    second = (build_dir / "af3-log.elf").read_bytes()
    real_read = Path.read_bytes
    reads = []

    def flaky_read(self):
        if self.resolve() == target.resolve():
            reads.append(self)
            return first if len(reads) == 1 else second
        return real_read(self)

    with patch.object(Path, "read_bytes", flaky_read):
        snapshot = load_modules([("af", target)])[2][0]
    if len(reads) != 1:
        fail(f"load_modules read the same ELF {len(reads)} times; expected 1")
    if snapshot["sha256"] != hashlib.sha256(first).hexdigest():
        fail("module metadata/hash did not come from the single read snapshot")
    if snapshot["modulemeta"]["logging"] != default_af["modulemeta"]["logging"]:
        fail("module metadata changed with a second file version")

    print(f"verify_abi_negative [{build_dir.name}]: ABI/mode/snapshot negative tests PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuildError as exc:
        fail(str(exc))
