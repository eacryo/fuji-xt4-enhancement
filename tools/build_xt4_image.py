#!/usr/bin/env python3
"""Build an experimental X-T4 2.12 SD-boot image with AF/eye hooks installed.

Inputs:
  * a Kailujiang/X-T4-SDboot-v1.0-compatible ffinit.bin/ffboot.bin pair,
  * build/af3.elf, build/eye_flow.elf and build/eye_window36.elf,
  * optionally build/af3-log.elf and build/logger.elf for the logging variant,
  * configs/xt4-2.12-hooks.json (verified stock site bytes, stub slots and targets).

The builder validates ELF type/segments/symbols, per-module .modulemeta ABI
versions, AF .af3features safety flags, base hook bytes, stub slots, memory
ranges and per-module logging dependencies before changing the base image. It
refuses safe AF images that still contain active .eye4/GFX100S fourth-window
paths, and refuses unversioned eye models or .logdeps that do not match the
supplied logger. It writes the module PT_LOAD segments, installs the functional
AF/eye hook trampolines, direct BL hooks and fixed patches, and updates the
loader's ffinit CRC32 field.

BSS inside the ffboot image is checked to be zero in the base bytes. BSS above
the image is allowed only for a module whose .zerobss metadata exactly names
that range, because the loader does not zero it and the module must clear it at
initialization. Runtime freedom and hook behaviour are still unvalidated on
X-T4; output is for offline experiments only. Never put an image from this tool
in a camera.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hotswap_format as hf  # noqa: E402
from patch_ffboot import (  # noqa: E402
    FFINIT_CRC_OFFSET,
    FFINIT_SIZE_OFFSET,
    FFINIT_SPAN_OFFSET,
    align_up,
    parse_segments,
)

STUB_SLOT_SIZE = 0x40
TRAMPOLINE_INSN = 0xE51FF004  # ldr pc, [pc, #-4] ; literal immediately follows
PUSH_ALL = 0xE92D5FFF      # push {r0-r12, lr}
MRS_APSR = 0xE10F0000      # mrs r0, apsr
PUSH_R0_R1 = 0xE92D0003    # push {r0, r1}
BLX_IP = 0xE12FFF3C        # blx ip
POP_R0_R1 = 0xE8BD0003     # pop {r0, r1}
MSR_APSR = 0xE12CF000      # msr apsr_nzcvqg, r0
POP_ALL = 0xE8BD5FFF       # pop {r0-r12, lr}

LOG_DEPS_MAGIC = 0x53444C47
LOG_DEPS_VERSION = 1
MODULE_META_MAGIC = 0x4D4F444D
MODULE_META_VERSION = 1
AF3_FEATURES_MAGIC = 0x46454154
AF3_FEATURES_VERSION = 1
AF3_FEATURE_EMPTY_RESCUE = 1 << 0
AF3_FEATURE_FOURTH = 1 << 1
AF3_FEATURE_REARM = 1 << 2
GFX100S_FOURTH_ADDRESSES = {
    0x0490705C,  # GFX_EYE_RING
    0x04907058,  # GFX_EYE_CURSOR
    0x0490F944,  # GFX_EYE_BEGIN
    0x0490F948,  # GFX_EYE_END
    0x0490F938,  # GFX_AF3_REQUEST_ID
}
SELFZERO_MAGIC = 0x5A45524F
SELFZERO_VERSION = 1

REQUIRED_TRAMPOLINE_HOOKS = {
    "phase", "observe", "filter", "map_eye_descriptor", "map_face",
    "cancelled", "complete", "accept", "prepare", "eye_missing_retry",
}
REQUIRED_DIRECT_BL_HOOKS = {
    "init", "box", "timer_create", "timer_cancel_a", "timer_cancel_b",
    "timer_cancel_c", "eye_resample", "eye_select", "eye_result",
}
# The Phase 1 LUT loader is always linked; an image that drops any of its
# wrappers would expose a custom LUT id on some paths and not others.  The
# stock bypass helper is deliberately not hooked: the param wrapper consults
# the original helper(ctx) and only returns the custom id on its direct-copy
# path, which keeps every lookup stateless and consistent across ready.
LUT_DIRECT_BL_HOOK_TARGETS = {
    "lut_get_count_a": "gfx_lut_get_count",
    "lut_get_count_clamp": "gfx_lut_get_count",
    "lut_get_ptr_a": "gfx_lut_get_ptr",
    "lut_get_ptr_b": "gfx_lut_get_ptr",
    "lut_param_id": "gfx_lut_param",
    "lut_enabled_monitor": "gfx_lut_enabled",
    "lut_enabled_photo": "gfx_lut_enabled",
}
REQUIRED_LUT_DIRECT_BL_HOOKS = set(LUT_DIRECT_BL_HOOK_TARGETS)
REQUIRED_FIXED_PATCHES = {"eye_window_count"}
REQUIRED_ENTRY_HOOKS = set()
REQUIRED_SYMBOL_PATCHES = set()

# Pure official X-T4 2.12 has no xt4-212 film-simulation extension at
# 0x01E0F040 and no donor E8E..E96 icon resources.  The stock-base mode keeps
# the original film/RAW menus and still installs the AI, Fn/Q, LUT, logging and
# hot-swap hooks.
STOCK_BASE_SKIP_HOOKS = {
    "film_virtual_branch",
    "film_raw_commit",
    "film_makernote_filmmode",
    "film_makernote_saturation",
    "raw_engine_first",
    "raw_engine_second",
}

FILM_OVERLAY_BASE = 0x00808000
FILM_OVERLAY_LANGUAGE_STRIDE = 0xC0
FILM_OVERLAY_LANGUAGES = 35
FILM_OVERLAY_DISABLE = (0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11)
FILM_GVFF_POINTERS = (
    (0x001EBABC, 0x002EDF8C),
    (0x001EBAEC, 0x002F3530),
    (0x001EE204, 0x00355CBC),
    (0x001EE240, 0x00359AAC),
    (0x001EECB4, 0x002F2DC0),
    (0x001EF3C8, 0x00566634),
    (0x001EF3F8, 0x0056821C),
    (0x001EFC98, 0x006A7904),
    (0x001EFCA4, 0x002EDA04),
    (0x001F025C, 0x006AA958),
)
FILM_GVFF_RANGES = (
    (0x002EDA04, 0x002EDF8C),
    (0x002EDF8C, 0x002EE500),
    (0x002F2DC0, 0x002F3530),
    (0x002F3530, 0x002F3C90),
    (0x00355CBC, 0x0035629C),
    (0x00359AAC, 0x0035A21C),
    (0x00566634, 0x00566B94),
    (0x0056821C, 0x00568814),
    (0x006A7904, 0x006A7EE4),
    (0x006AA958, 0x006AB0C8),
)
FILM_COLOR_RULE_PATCHES = (0x0140736D, 0x0140739D)
FILM_ICON_DONOR_SHA256 = (
    "9d1ef1e85e0f48a8e3dbf05e85a906ea81816462f7c6bb23a199419d85203163"
)
FILM_ICON_EXT_SOURCE_DIR = 0x002DA60C
FILM_ICON_EXT_DIR_BASE = 0x0088BFF4
FILM_ICON_EXT_OLD_CAP = 0xE8D
FILM_ICON_EXT_NEW_CAP = 0xE96
FILM_ICON_EXT_CAP_SITES = (
    0x03979200, 0x0397B04C, 0x0397B38C, 0x0397B5F4, 0x0397BD54,
    0x03D26230, 0x03D262B8, 0x03D2AD74, 0x03D2AFE8, 0x03D2B044,
    0x03D2B0A0, 0x03D2B0FC, 0x03D2B258, 0x03D2B348,
)
FILM_ICON_EXT_BASE_SITES = (
    0x03D2B004, 0x03D2B060, 0x03D2B0BC, 0x03D2B118,
)
FILM_ICON_STORAGE_BASE = 0x0088C100
FILM_ICON_STORAGE_END = 0x00890000


class BuildError(RuntimeError):
    pass


def _film_icon_contour(vertices, cubic_edges=()):
    """Encode one closed contour in the GVFF path command/point format."""
    commands = [2]
    points = [vertices[0]]
    for index in range(len(vertices)):
        start = vertices[index]
        end = vertices[(index + 1) % len(vertices)]
        if index in cubic_edges:
            dx, dy = end[0] - start[0], end[1] - start[1]
            commands.append(12)
            points.extend([
                (start[0] + dx / 3.0, start[1] + dy / 3.0),
                (start[0] + 2.0 * dx / 3.0, start[1] + 2.0 * dy / 3.0),
                end,
            ])
        else:
            commands.append(4)
            points.append(end)
    return commands, points


def _film_icon_rect(x0, y0, x1, y1, cubic_edges=(), reverse=False):
    vertices = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if reverse:
        vertices.reverse()
    return _film_icon_contour(vertices, cubic_edges)


def _film_icon_path(q_variant=False, outline=False):
    """Build a dedicated LUT film-frame glyph for the 36px or 80x48 icon."""
    contours = [
        _film_icon_rect(2.0, -32.0, 34.0, -4.0, (0, 1, 2, 3)),
        _film_icon_rect(5.0, -29.0, 31.0, -7.0,
                        (0, 1, 2, 3) if outline else (0, 1), reverse=True),
    ]
    for x0 in (7.5, 14.5, 21.5):
        contours.append(_film_icon_rect(x0, -31.2, x0 + 2.5, -29.8,
                                       reverse=True))
    if q_variant:
        contours.append(_film_icon_rect(15.0, -6.2, 19.0, -4.8, reverse=True))
    else:
        for x0 in (7.5, 14.5, 21.5):
            contours.append(_film_icon_rect(x0, -6.2, x0 + 2.5, -4.8,
                                           reverse=True))
    if outline:
        # Extra side film perforation used by the selected-row outline variant.
        contours.append(_film_icon_rect(3.0, -22.0, 4.0, -17.0, reverse=True))
    # Chamfered block letters L and T inside the film frame.
    contours.append(_film_icon_contour(
        [(6.0, -10.0), (7.0, -9.0), (11.0, -9.0), (12.0, -10.0),
         (12.0, -22.0), (13.0, -23.0), (17.0, -23.0), (18.0, -24.0),
         (18.0, -26.0), (17.0, -27.0), (7.0, -27.0), (6.0, -26.0)],
        (0,)))
    contours.append(_film_icon_contour(
        [(x, -36.0 - y) for x, y in
         [(21.0, -26.0), (22.0, -27.0), (29.0, -27.0), (30.0, -26.0),
          (30.0, -24.0), (27.0, -24.0), (27.0, -10.0), (26.0, -9.0),
          (25.0, -9.0), (24.0, -10.0), (24.0, -24.0), (21.0, -24.0)]],
        (0, 2, 4, 6, 8, 10) if outline else ()))
    commands = []
    points = []
    for contour_commands, contour_points in contours:
        commands.extend(contour_commands)
        points.extend(contour_points)
    if q_variant:
        # Match the native 80x48 donor path coordinates (x negative, y
        # positive); the renderer supplies the same transform as the donor.
        def transform(point):
            x, y = point
            return (
                3.0 + (x - 2.0) * (73.0 / 32.0),
                -46.0 + (y + 32.0) * (44.0 / 28.0),
            )
        points = [transform(point) for point in points]
    return commands, points


def _encode_film_icon_path(q_variant, outline=False):
    commands, points = _film_icon_path(q_variant, outline)
    if q_variant:
        expected_commands, expected_points = 56, 70
    elif outline:
        expected_commands, expected_points = 71, 101
    else:
        expected_commands, expected_points = 66, 80
    if len(commands) != expected_commands or len(points) != expected_points:
        raise BuildError(
            f"custom film icon path has {len(commands)} commands and "
            f"{len(points)} points; expected {expected_commands}/"
            f"{expected_points}")
    flat = [value for point in points for value in point]
    return bytes(commands), struct.pack(f"<{len(flat)}f", *flat)


def _make_custom_film_icon(donor, template_source, template_length, kind):
    q_variant = kind in ("customq", "customq_outline")
    outline = kind in ("custom36_outline",)
    template = bytearray(donor[template_source:
                               template_source + template_length])
    if template[:4] != b"GVFF":
        raise BuildError("custom film icon template is not a GVFF resource")
    if q_variant:
        count_off, bytes_off = 0x174, 0x178
        commands_off, commands_len = 0x17C, 56
        points_off, points_len = 0x1B8, 560
    elif outline:
        count_off, bytes_off = 0x12C, 0x130
        commands_off, commands_len = 0x134, 71
        points_off, points_len = 0x17C, 808
    else:
        count_off, bytes_off = 0x12C, 0x130
        commands_off, commands_len = 0x134, 66
        points_off, points_len = 0x178, 640
    if q_variant:
        expected = (56, 560)
    elif outline:
        expected = (71, 808)
    else:
        expected = (66, 640)
    if (struct.unpack_from("<I", template, count_off)[0],
            struct.unpack_from("<I", template, bytes_off)[0]) != expected:
        raise BuildError(
            f"unexpected donor GVFF path layout at {template_source:#x}")
    commands, points = _encode_film_icon_path(q_variant, outline)
    if len(commands) != commands_len or len(points) != points_len:
        raise BuildError("encoded custom GVFF path size mismatch")
    template[commands_off:commands_off + commands_len] = commands
    template[points_off:points_off + points_len] = points
    return bytes(template)


def install_extra_film_icons(image: bytearray, donor: bytes) -> dict:
    """Install dedicated 36x36 and 80x48 GVFF icons E8E..E93.

    The donor 2.12 base already extends the GVFF directory through E8D.  Its
    directory requires id <= E8D in fourteen code sites, so the build extends
    those caps uniformly to E93 and appends six entries in the donor's free
    directory tail.  RA/NN payloads come from the original donor image (after
    restore_stock_film_resources the old donor pointers are stock again).
    CUSTOM is a purpose-built LUT film-frame vector derived from the NN
    template.  Resource storage is the zero-filled 0x88C000..0x890000 hole.
    """
    if hashlib.sha256(donor).hexdigest() != FILM_ICON_DONOR_SHA256:
        raise BuildError("donor ffboot does not match the supported 2.12 base")
    if FILM_ICON_EXT_DIR_BASE + 12 < 0x0088C000:
        raise BuildError("film icon directory must start at 0x0088C000")
    for site in FILM_ICON_EXT_CAP_SITES:
        word = struct.unpack_from("<I", image, site)[0]
        if word not in (0xE3003E8D, 0xE3002E8D):
            raise BuildError(
                f"unexpected GVFF id-cap instruction at {site:#x}: {word:#x}")
    for site in FILM_ICON_EXT_BASE_SITES:
        movw = struct.unpack_from("<I", image, site)[0]
        movt = struct.unpack_from("<I", image, site + 4)[0]
        if movw != 0x830A160C or movt != 0x8340102D:
            raise BuildError(
                f"unexpected GVFF extension-directory base at {site:#x}: "
                f"{movw:#x}/{movt:#x}")
    icons = (
        # id, width, height, source address, source length, kind
        (0xE8E, 36, 36, 0x002EDA04, 0x588, "custom36"),
        (0xE8F, 36, 36, 0x002F2DC0, 0x770, "copy"),
        (0xE90, 36, 36, 0x002EDA04, 0x588, "copy"),
        (0xE91, 80, 48, 0x00566634, 0x560, "customq"),
        (0xE92, 80, 48, 0x0056821C, 0x5F8, "copy"),
        (0xE93, 80, 48, 0x00566634, 0x560, "copy"),
        (0xE94, 36, 36, 0x002F3530, 0x760, "copy"),
        (0xE95, 36, 36, 0x002EDF8C, 0x574, "copy"),
        (0xE96, 36, 36, 0x002EDA04, 0x588, "custom36"),
    )
    directory_end = FILM_ICON_EXT_DIR_BASE + (
        FILM_ICON_EXT_NEW_CAP - 0xE84 + 1) * 12
    if directory_end > FILM_ICON_STORAGE_BASE:
        raise BuildError("film icon directory overlaps resource payload")
    if any(image[0x0088C000:FILM_ICON_STORAGE_END]):
        raise BuildError("film icon storage is not zero in the base image")
    targets = []
    cursor = FILM_ICON_STORAGE_BASE
    for icon_id, width, height, source, length, kind in icons:
        cursor = (cursor + 3) & ~3
        if cursor + length > FILM_ICON_STORAGE_END:
            raise BuildError("film icon storage layout overflow")
        targets.append(cursor)
        cursor += length
    for index, (icon_id, width, height, source, length, kind) in enumerate(icons):
        if icon_id != 0xE8E + index:
            raise BuildError("film icon ids must be contiguous")
        if width > 0xFFFF or height > 0xFFFF or length > 0x800:
            raise BuildError(f"film icon {icon_id:#x} has invalid geometry")
        if donor[source:source + 4] != b"GVFF":
            raise BuildError(f"donor film icon source {source:#x} is not GVFF")
    report_icons = []
    # Preserve donor's existing E85..E8D entries while moving the directory
    # out of 0x2DA618.. which the camera clears at runtime.
    for icon_id in range(0xE85, 0xE8E):
        src = FILM_ICON_EXT_SOURCE_DIR + (icon_id - 0xE84) * 12
        dst = FILM_ICON_EXT_DIR_BASE + (icon_id - 0xE84) * 12
        image[dst:dst + 12] = donor[src:src + 12]
    for index, (icon_id, width, height, source, length, kind) in enumerate(icons):
        target = targets[index]
        if kind == "custom36":
            payload = _make_custom_film_icon(donor, source, length, kind)
        elif kind in ("custom36_outline", "customq"):
            payload = _make_custom_film_icon(donor, source, length, kind)
        else:
            payload = bytes(donor[source:source + length])
        if payload[:4] != b"GVFF":
            raise BuildError(f"film icon {icon_id:#x} payload is not GVFF")
        image[target:target + len(payload)] = payload
        entry = FILM_ICON_EXT_DIR_BASE + (icon_id - 0xE84) * 12
        image[entry:entry + 12] = struct.pack(
            "<HHII", width, height, 1, target)
        report_icons.append({
            "id": f"{icon_id:#x}", "width": width, "height": height,
            "target": f"{target:#x}",
            "source": "custom" if kind != "copy" else f"{source:#x}",
            "directory": f"{entry:#x}", "bytes": len(payload),
        })
    for site in FILM_ICON_EXT_CAP_SITES:
        word = struct.unpack_from("<I", image, site)[0]
        new_word = (0xE3003E96 if word == 0xE3003E8D else 0xE3002E96)
        struct.pack_into("<I", image, site, new_word)
    for site in FILM_ICON_EXT_CAP_SITES:
        word = struct.unpack_from("<I", image, site)[0]
        if word not in (0xE3003E96, 0xE3002E96):
            raise BuildError(f"failed to patch GVFF id cap at {site:#x}")
    for site in FILM_ICON_EXT_BASE_SITES:
        struct.pack_into("<I", image, site, 0x830B1FF4)
        struct.pack_into("<I", image, site + 4, 0x83401088)
    return {
        "donor_sha256": FILM_ICON_DONOR_SHA256,
        "new_max_id": f"{FILM_ICON_EXT_NEW_CAP:#x}",
        "cap_sites_patched": len(FILM_ICON_EXT_CAP_SITES),
        "directory_end": f"{directory_end:#x}",
        "directory_base": f"{FILM_ICON_EXT_DIR_BASE:#x}",
        "storage": [f"{FILM_ICON_STORAGE_BASE:#x}..{cursor:#x}"],
        "icons": report_icons,
    }


def restore_stock_film_resources(image: bytearray, stock: bytes) -> dict:
    """Restore stock Sepia/Monochrome UI resources while keeping donor extras.

    The xt4-212 base replaces the stock B&W/SEPIA resources with donor NN/RA
    text and icons.  Disable the eleven legacy text-overlay records per
    language (keeping the aspect-ratio and donor text records), restore the
    ten swapped GVFF icon directories and bodies, and put the two stock COLOR
    rule bytes back.  The caller still owns any optional X-M5 model-string
    variant.
    """
    if len(stock) != len(image):
        raise BuildError("stock ffboot size differs from base ffboot")
    for pointer_site, original_value in FILM_GVFF_POINTERS:
        actual = struct.unpack_from("<I", stock, pointer_site)[0]
        if actual != original_value:
            raise BuildError(
                f"stock ffboot does not look like official 2.12 at "
                f"{pointer_site:#x}: {actual:#x} != {original_value:#x}"
            )
    overlay_changed = 0
    for lang in range(FILM_OVERLAY_LANGUAGES):
        base = FILM_OVERLAY_BASE + lang * FILM_OVERLAY_LANGUAGE_STRIDE
        for index in FILM_OVERLAY_DISABLE:
            rec = base + index * 12
            start = struct.unpack_from("<I", image, rec)[0]
            end = struct.unpack_from("<I", image, rec + 4)[0]
            if end != start:
                struct.pack_into("<I", image, rec + 4, start)
                overlay_changed += 1
    pointer_changed = 0
    for pointer_site, _original in FILM_GVFF_POINTERS:
        new_word = stock[pointer_site:pointer_site + 4]
        if image[pointer_site:pointer_site + 4] != new_word:
            image[pointer_site:pointer_site + 4] = new_word
            pointer_changed += 1
    for start, end in FILM_GVFF_RANGES:
        image[start:end] = stock[start:end]
    color_changed = 0
    for site in FILM_COLOR_RULE_PATCHES:
        if image[site] != 0:
            image[site] = 0
            color_changed += 1
    return {
        "overlay_records_disabled": overlay_changed,
        "gvff_pointers_restored": pointer_changed,
        "gvff_ranges_restored": len(FILM_GVFF_RANGES),
        "color_rule_bytes_restored": color_changed,
    }


def as_int(value, field: str) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(value, 0)
    except (TypeError, ValueError) as exc:
        raise BuildError(f"{field}: invalid integer {value!r}") from exc


def _hex_bytes(hook: dict, field: str, length: int | None = None) -> bytes:
    value = hook.get(field)
    if not isinstance(value, str):
        raise BuildError(f"{hook.get('name', '?')}.{field}: expected hex string")
    try:
        raw = bytes.fromhex(value)
    except ValueError as exc:
        raise BuildError(f"{hook.get('name', '?')}.{field}: invalid hex") from exc
    if length is not None and len(raw) != length:
        raise BuildError(f"{hook.get('name', '?')}.{field}: expected {length} bytes")
    return raw


def elf_sections(data: bytes) -> list[dict]:
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise BuildError("expected a 32-bit little-endian ELF")
    shoff = struct.unpack_from("<I", data, 0x20)[0]
    shentsize = struct.unpack_from("<H", data, 0x2E)[0]
    shnum = struct.unpack_from("<H", data, 0x30)[0]
    shstrndx = struct.unpack_from("<H", data, 0x32)[0]
    if not shoff or not shnum or shentsize < 40:
        raise BuildError("ELF has an invalid section table")
    if shoff + shnum * shentsize > len(data):
        raise BuildError("ELF section table lies outside the file")
    sections = []
    for index in range(shnum):
        off = shoff + index * shentsize
        fields = struct.unpack_from("<10I", data, off)
        sections.append({
            "name_off": fields[0], "type": fields[1], "flags": fields[2],
            "addr": fields[3], "offset": fields[4], "size": fields[5],
            "link": fields[6], "info": fields[7], "align": fields[8],
            "entsize": fields[9], "name": "",
        })
    if shstrndx >= len(sections):
        raise BuildError("ELF section name table index is invalid")
    strsec = sections[shstrndx]
    if strsec["offset"] + strsec["size"] > len(data):
        raise BuildError("ELF section name table lies outside the file")
    strtab = data[strsec["offset"]:strsec["offset"] + strsec["size"]]
    for section in sections:
        name_off = section["name_off"]
        end = strtab.find(b"\0", name_off)
        if end >= 0:
            section["name"] = strtab[name_off:end].decode("utf-8", "replace")
    return sections


def read_section_bytes(data: bytes, name: str, label: str = "ELF") -> bytes | None:
    for section in elf_sections(data):
        if section["name"] == name:
            if section["offset"] + section["size"] > len(data):
                raise BuildError(f"{label}: section {name} lies outside the file")
            return data[section["offset"]:section["offset"] + section["size"]]
    return None


def read_section(path: Path, name: str) -> bytes | None:
    return read_section_bytes(path.read_bytes(), name, path.name)


def load_symbols_bytes(data: bytes, label: str = "ELF") -> dict[str, int]:
    """Return unique defined global/weak function and object symbols from an ELF."""
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise BuildError("expected a 32-bit little-endian ELF")
    e_type = struct.unpack_from("<H", data, 0x10)[0]
    e_machine = struct.unpack_from("<H", data, 0x12)[0]
    if e_type != 2:
        raise BuildError("expected an ET_EXEC ELF (not a relocatable object)")
    if e_machine != 40:
        raise BuildError("expected an EM_ARM ELF")
    sections = elf_sections(data)
    symbols: dict[str, int] = {}
    for section in sections:
        if section["type"] != 2:  # SHT_SYMTAB
            continue
        if section["link"] >= len(sections):
            raise BuildError("ELF symbol string table index is invalid")
        strings = sections[section["link"]]
        if strings["offset"] + strings["size"] > len(data):
            raise BuildError("ELF symbol string table lies outside the file")
        if section["offset"] + section["size"] > len(data):
            raise BuildError("ELF symbol table lies outside the file")
        strtab = data[strings["offset"]:strings["offset"] + strings["size"]]
        entsize = section["entsize"] or 16
        if entsize < 16 or section["size"] % entsize:
            raise BuildError("ELF symbol table has an invalid entry size")
        for off in range(section["offset"], section["offset"] + section["size"], entsize):
            st_name, st_value, _st_size, st_info, _st_other, st_shndx = \
                struct.unpack_from("<IIIBBH", data, off)
            if st_shndx == 0 or st_name == 0:
                continue
            bind = st_info >> 4
            typ = st_info & 0xF
            if typ not in (1, 2) or bind not in (1, 2):  # object/function, global/weak
                continue
            end = strtab.find(b"\0", st_name)
            if end < 0:
                raise BuildError("ELF symbol name is not terminated")
            name = strtab[st_name:end].decode("utf-8", "replace")
            if not name:
                continue
            previous = symbols.get(name)
            if previous is not None and previous != st_value:
                raise BuildError(
                    f"{label}: duplicate global symbol {name} at "
                    f"{previous:#x} and {st_value:#x}"
                )
            symbols[name] = st_value
    return symbols


def load_symbols(path: Path) -> dict[str, int]:
    return load_symbols_bytes(path.read_bytes(), path.name)


def parse_modulemeta(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .modulemeta section must be 16 bytes")
    magic, version, logging, log_interface = struct.unpack("<4I", raw)
    if magic != MODULE_META_MAGIC or version != MODULE_META_VERSION:
        raise BuildError("ELF .modulemeta section has an unsupported magic/version")
    if logging not in (0, 1):
        raise BuildError("ELF .modulemeta logging flag must be 0 or 1")
    if logging and log_interface != LOG_DEPS_VERSION:
        raise BuildError("ELF .modulemeta log interface version is unsupported")
    if not logging and log_interface != 0:
        raise BuildError("non-logging ELF .modulemeta log interface must be zero")
    return {
        "version": version,
        "logging": logging,
        "log_interface": log_interface,
    }


def parse_logdeps(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .logdeps section must be 16 bytes")
    magic, version, init_addr, emit_addr = struct.unpack("<4I", raw)
    if magic != LOG_DEPS_MAGIC or version != LOG_DEPS_VERSION:
        raise BuildError("ELF .logdeps section has an unsupported magic/version")
    if not init_addr or not emit_addr:
        raise BuildError("ELF .logdeps section has empty logger entry addresses")
    return {"init": init_addr, "emit": emit_addr}


def parse_features(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .af3features section must be 16 bytes")
    magic, version, flags, reserved = struct.unpack("<4I", raw)
    if magic != AF3_FEATURES_MAGIC or version != AF3_FEATURES_VERSION:
        raise BuildError("ELF .af3features section has an unsupported magic/version")
    if flags & ~(AF3_FEATURE_EMPTY_RESCUE | AF3_FEATURE_FOURTH | AF3_FEATURE_REARM):
        raise BuildError(f"ELF .af3features has unknown flags {flags:#x}")
    if reserved:
        raise BuildError("ELF .af3features reserved field must be zero")
    return {
        "version": version,
        "flags": flags,
        "empty_rescue": bool(flags & AF3_FEATURE_EMPTY_RESCUE),
        "fourth": bool(flags & AF3_FEATURE_FOURTH),
        "rearm": bool(flags & AF3_FEATURE_REARM),
    }


def parse_zerobss(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    if len(raw) != 16:
        raise BuildError("ELF .zerobss section must be 16 bytes")
    magic, version, start, end = struct.unpack("<4I", raw)
    if magic != SELFZERO_MAGIC or version != SELFZERO_VERSION:
        raise BuildError("ELF .zerobss section has an unsupported magic/version")
    if not start or end <= start or end > 0x100000000:
        raise BuildError("ELF .zerobss section has an invalid range")
    return {"start": start, "end": end}


def segment_is_selfzeroed(module: dict, segment: dict) -> bool:
    if segment["filesz"] != 0 or segment["memsz"] <= 0:
        return False
    for meta in (module.get("zerobss"), module.get("zerobss_extra")):
        if (meta is not None
                and segment["address"] == meta["start"]
                and segment["address"] + segment["memsz"] == meta["end"]):
            return True
    return False


def load_modules(items: list[tuple[str, Path]]) -> tuple[dict[str, int], list[dict], list[dict]]:
    """Load several module ELFs, merging symbols and keeping per-module metadata."""
    symbols: dict[str, int] = {}
    segments: list[dict] = []
    modules: list[dict] = []
    for role, path in items:
        if not path.exists():
            raise BuildError(f"{role}: ELF not found: {path}")
        # One immutable byte snapshot per module: symbols, loadable segments,
        # ABI metadata and the reported hash must all describe the same file.
        data = path.read_bytes()
        syms = load_symbols_bytes(data, path.name)
        for name, value in syms.items():
            previous = symbols.get(name)
            if previous is not None and previous != value:
                raise BuildError(
                    f"symbol {name} is defined at conflicting addresses "
                    f"{previous:#x} and {value:#x}"
                )
            symbols[name] = value
        try:
            segs = parse_segments(data)
        except ValueError as exc:
            raise BuildError(f"{path.name}: {exc}") from exc
        for seg in segs:
            if seg["filesz"] > seg["memsz"]:
                raise BuildError(f"{path.name}: PT_LOAD filesz exceeds memsz")
            if seg["filesz"] and (seg["flags"] & 2):
                raise BuildError(
                    f"{role}: writable initialized segment at {seg['address']:#x} "
                    "is not allowed; move mutable state to BSS"
                )
            if seg["paddr"] and seg["vaddr"] and seg["paddr"] != seg["vaddr"]:
                raise BuildError(
                    f"{path.name}: PT_LOAD paddr {seg['paddr']:#x} != "
                    f"vaddr {seg['vaddr']:#x}"
                )
            if seg["address"] != (seg["paddr"] or seg["vaddr"]):
                raise BuildError(f"{path.name}: inconsistent PT_LOAD address")
        raw_logdeps = read_section_bytes(data, ".logdeps", path.name)
        logdeps = parse_logdeps(raw_logdeps) if raw_logdeps is not None else None
        raw_meta = read_section_bytes(data, ".modulemeta", path.name)
        modulemeta = parse_modulemeta(raw_meta) if raw_meta is not None else None
        raw_zerobss = read_section_bytes(data, ".zerobss", path.name)
        zerobss = parse_zerobss(raw_zerobss) if raw_zerobss is not None else None
        raw_zerobss_extra = read_section_bytes(data, ".aizerobss", path.name)
        zerobss_extra = (parse_zerobss(raw_zerobss_extra)
                         if raw_zerobss_extra is not None else None)
        raw_features = read_section_bytes(data, ".af3features", path.name)
        features = parse_features(raw_features) if raw_features is not None else None
        eye4 = read_section_bytes(data, ".eye4", path.name)
        segments.extend(segs)
        modules.append({
            "role": role,
            "path": str(path),
            "sha256": hashlib.sha256(data).hexdigest(),
            "segments": segs,
            "symbols": syms,
            "logdeps": logdeps,
            "modulemeta": modulemeta,
            "zerobss": zerobss,
            "zerobss_extra": zerobss_extra,
            "features": features,
            "eye4_bytes": len(eye4) if eye4 is not None else 0,
        })
    return symbols, segments, modules


def _owner(modules: list[dict], name: str) -> tuple[dict, int] | None:
    for module in modules:
        if name in module["symbols"]:
            return module, module["symbols"][name]
    return None


def read_module_bytes(module: dict, address: int, size: int) -> bytes | None:
    for segment in module["segments"]:
        start = segment["address"]
        if start <= address and address + size <= start + segment["filesz"]:
            offset = address - start
            return segment["payload"][offset:offset + size]
    return None


def _in_exec_segment(module: dict, value: int) -> bool:
    for segment in module["segments"]:
        if (segment["filesz"] > 0 and (segment["flags"] & 1)
                and segment["address"] <= value < segment["address"] + segment["filesz"]):
            return True
    return False


def scan_high_addresses(module: dict) -> list[int]:
    """Conservatively scan executable segments for the five GFX100S addresses."""
    found: set[int] = set()
    for segment in module["segments"]:
        if not segment["filesz"] or not (segment["flags"] & 1):
            continue
        data = segment["payload"]
        lows: dict[int, int] = {}
        for off in range(0, len(data) - 3, 4):
            word = struct.unpack_from("<I", data, off)[0]
            if word in GFX100S_FOURTH_ADDRESSES:
                found.add(word)
            if (word >> 28) == 0xF:
                continue
            if (word & 0x0FF00000) == 0x03000000:  # movw
                reg = (word >> 12) & 0xF
                lows[reg] = ((word >> 4) & 0xF000) | (word & 0xFFF)
            elif (word & 0x0FF00000) == 0x03400000:  # movt
                reg = (word >> 12) & 0xF
                if reg in lows:
                    value = (((word >> 4) & 0xF000) | (word & 0xFFF)) << 16 | lows[reg]
                    if value in GFX100S_FOURTH_ADDRESSES:
                        found.add(value)
    return sorted(found)


HOTSWAP_AI_CODE_RANGE = (0x00860000, 0x0088B000)
AI_READONLY_CORE_SYMBOLS = (
    "gfx_ai_af_readonly_init", "gfx_ai_af_readonly_frame",
)


def scan_fixed_ai_references(module: dict) -> list[int]:
    """Find fixed AI addresses referenced by a pre-compat controller."""
    found: set[int] = set()
    start_ai, end_ai = HOTSWAP_AI_CODE_RANGE
    for segment in module["segments"]:
        if not segment["filesz"] or not (segment["flags"] & 1):
            continue
        data = segment["payload"]
        lows: dict[int, int] = {}
        for off in range(0, len(data) - 3, 4):
            word = struct.unpack_from("<I", data, off)[0]
            if start_ai <= word < end_ai:
                found.add(word)
            if (word >> 28) == 0xF:
                continue
            if (word & 0x0FF00000) == 0x03000000:  # movw
                reg = (word >> 12) & 0xF
                lows[reg] = ((word >> 4) & 0xF000) | (word & 0xFFF)
            elif (word & 0x0FF00000) == 0x03400000:  # movt
                reg = (word >> 12) & 0xF
                if reg in lows:
                    value = (
                        (((word >> 4) & 0xF000) | (word & 0xFFF)) << 16
                    ) | lows[reg]
                    if start_ai <= value < end_ai:
                        found.add(value)
    return sorted(found)


def hotswap_compat(modules: list[dict]) -> dict | None:
    owner = _owner(modules, "gfx_hotswap_compat")
    if owner is None:
        return None
    module, value = owner
    if module["role"] != "hotswap":
        raise BuildError("gfx_hotswap_compat is not in the hotswap controller")
    raw = read_module_bytes(module, value, 16)
    if raw is None:
        raise BuildError("gfx_hotswap_compat is not in a loadable controller segment")
    magic, version, abi, flags = struct.unpack("<4I", raw)
    if magic != 0x31435348 or version != 1:
        raise BuildError(
            f"unknown hotswap compatibility declaration magic={magic:#x} version={version}")
    if flags not in (1, 3):
        raise BuildError(f"invalid hotswap AI feature flags {flags:#x}")
    return {"abi": abi, "flags": flags}


def validate_controller_compat(modules: list[dict], symbols: dict[str, int],
                               cfg: dict) -> dict | None:
    owner = _owner(modules, "gfx_hotswap_init")
    if owner is None:
        return None
    controller = owner[0]
    if controller["role"] != "hotswap":
        raise BuildError("gfx_hotswap_init is not in the hotswap controller")
    compat = hotswap_compat(modules)
    ai_core = [name for name in AI_READONLY_CORE_SYMBOLS if name in symbols]
    if compat is None:
        fixed = scan_fixed_ai_references(controller)
        if fixed:
            shown = ", ".join(f"{value:#x}" for value in fixed[:4])
            raise BuildError(
                "legacy AI hot-swap controller references fixed AI code "
                f"({shown}) but lacks gfx_hotswap_compat; rebuild it from current "
                "sources instead of mixing it with a no-menu AF/LUT build")
        if ai_core:
            raise BuildError(
                "the AF ELF contains the AI runtime but the hotswap controller "
                "lacks the gfx_hotswap_compat declaration")
        return None
    expected_key = (
        "ai_build_abi_version" if compat["flags"] & 2
        else "ai_no_menu_abi_version"
    )
    if compat["abi"] != int(cfg[expected_key]):
        raise BuildError(
            f"AI hotswap controller compat ABI {compat['abi']} != "
            f"configured {expected_key} {cfg[expected_key]}")
    if not ai_core or len(ai_core) != len(AI_READONLY_CORE_SYMBOLS):
        raise BuildError(
            "AI hotswap controller requires the complete AI readonly AF runtime")
    return compat


def validate_af_features(modules: list[dict], allow_experimental_fourth: bool = False) -> dict:
    af_modules = [m for m in modules if m["role"] == "af"]
    if len(af_modules) != 1:
        raise BuildError("expected exactly one AF module")
    af = af_modules[0]
    features = af.get("features")
    if features is None:
        raise BuildError(
            "AF ELF lacks .af3features; rebuild it with the current build scripts "
            "(refusing an unversioned/old AF ELF)"
        )
    if features["fourth"] and not allow_experimental_fourth:
        raise BuildError(
            "AF ELF enables experimental GFX_AF3_FOURTH; pass "
            "--allow-experimental-fourth only for a deliberate experimental build"
        )
    has_eye_result = "gfx_af3_native_eye_result" in af["symbols"]
    wants_eye_result = features["empty_rescue"] or features["fourth"]
    if wants_eye_result != has_eye_result:
        raise BuildError(
            "AF .af3features disagrees with gfx_af3_native_eye_result presence "
            f"(features={features['flags']:#x}, symbol={'present' if has_eye_result else 'absent'})"
        )
    if not features["fourth"]:
        if af.get("eye4_bytes", 0):
            raise BuildError(
                "AF ELF without the GFX_AF3_FOURTH feature contains active .eye4 code"
            )
        if "gfx_af3_native_fourth" in af["symbols"]:
            raise BuildError(
                "AF ELF without the GFX_AF3_FOURTH feature defines gfx_af3_native_fourth"
            )
        high_addresses = scan_high_addresses(af)
        if high_addresses:
            raise BuildError(
                "safe AF ELF contains GFX100S fourth-window high addresses: "
                + ", ".join(f"{value:#x}" for value in high_addresses)
            )
    elif not af.get("eye4_bytes", 0):
        raise BuildError(
            "AF ELF declares the GFX_AF3_FOURTH feature but has no .eye4 code"
        )
    return features


def validate_log_dependencies(modules: list[dict],
                              allow_experimental_fourth: bool = False) -> dict | None:
    af_modules = [m for m in modules if m["role"] == "af"]
    if len(af_modules) != 1:
        raise BuildError("expected exactly one AF module")
    af = af_modules[0]
    validate_af_features(modules, allow_experimental_fourth)
    for module in modules:
        if module.get("modulemeta") is None:
            raise BuildError(
                f"{module['role']} ELF lacks .modulemeta; rebuild it with the current "
                "build scripts (refusing an unversioned/old ELF)"
            )
    meta = af["modulemeta"]
    logger_modules = [m for m in modules if m["role"] == "logger"]
    if len(logger_modules) > 1:
        raise BuildError("multiple logger modules were supplied")
    if logger_modules:
        logger = logger_modules[0]
        if logger["modulemeta"]["logging"] != 0:
            raise BuildError("logger ELF must not declare itself a logging client")
        if logger.get("logdeps") is not None:
            raise BuildError("logger ELF unexpectedly contains .logdeps")
    logging_modules = [m for m in modules
                       if m["role"] != "logger" and m["modulemeta"]["logging"] == 1]
    for module in modules:
        if module["role"] == "logger":
            continue
        if module["modulemeta"]["logging"] == 0 and module.get("logdeps") is not None:
            raise BuildError(
                f"non-logging {module['role']} ELF unexpectedly contains .logdeps"
            )
        if module["modulemeta"]["logging"] == 1 and module.get("logdeps") is None:
            raise BuildError(
                f"logging {module['role']} ELF is missing its .logdeps section"
            )
    if meta["logging"] == 0:
        if af.get("logdeps") is not None:
            raise BuildError("non-logging AF ELF unexpectedly contains .logdeps")
        if logger_modules:
            raise BuildError(
                "--logger-elf was supplied but the AF ELF is not a logging build"
            )
        if logging_modules:
            roles = ", ".join(m["role"] for m in logging_modules)
            raise BuildError(
                f"logging eye module(s) ({roles}) require a logging AF module "
                "and --logger-elf"
            )
        return None
    if not logger_modules:
        raise BuildError(
            "logging AF ELF requires --logger-elf; refusing to create an image "
            "that calls an uninstalled logger"
        )
    logger = logger_modules[0]
    for module in logging_modules:
        deps = module["logdeps"]
        for name, expected in (("gfx_sd_log_init", deps["init"]),
                               ("gfx_sd_log_emit", deps["emit"])):
            actual = logger["symbols"].get(name)
            if actual != expected:
                raise BuildError(
                    f"logger mismatch: {module['role']} expects {name} at {expected:#x}, "
                    f"supplied logger has {actual if actual is not None else 'no symbol'}"
                )
            if not _in_exec_segment(logger, actual):
                raise BuildError(f"logger {name} at {actual:#x} is not in executable code")
    return af["logdeps"]


def validate_manifest(manifest: dict) -> None:
    if manifest.get("schema") != 1:
        raise BuildError("unsupported hook manifest schema")
    lists = {}
    for key in ("trampoline_hooks", "direct_bl_hooks", "fixed_patches", "entry_hooks", "symbol_patches"):
        value = manifest.get(key)
        if not isinstance(value, list):
            raise BuildError(f"manifest {key} must be a list")
        lists[key] = value
        names = [h.get("name") for h in value if isinstance(h, dict)]
        if len(names) != len(value) or not all(isinstance(n, str) and n for n in names):
            raise BuildError(f"manifest {key} has missing/invalid hook names")
        if len(set(names)) != len(names):
            raise BuildError(f"manifest {key} has duplicate hook names")
    required = {
        "trampoline_hooks": REQUIRED_TRAMPOLINE_HOOKS,
        "direct_bl_hooks": REQUIRED_DIRECT_BL_HOOKS,
        "fixed_patches": REQUIRED_FIXED_PATCHES,
        "entry_hooks": REQUIRED_ENTRY_HOOKS,
        "symbol_patches": REQUIRED_SYMBOL_PATCHES,
    }
    for key, required_names in required.items():
        required_here = set(required_names)
        if key == "direct_bl_hooks":
            required_here |= REQUIRED_LUT_DIRECT_BL_HOOKS
        missing = required_here - {h["name"] for h in lists[key]}
        if missing:
            raise BuildError(f"manifest {key} is missing required hooks: {sorted(missing)}")
    for hook in lists["trampoline_hooks"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site", "stub", "target"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        if gfx_site & 3 or xt4_site & 3 or stub & 3:
            raise BuildError(f"{name}: trampoline site/stub must be word aligned")
        _hex_bytes(hook, "stock_bytes", 8)
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        if slot_size <= 0:
            raise BuildError(f"{name}: slot_size must be positive")
        if hook.get("custom") not in (None, "eye_missing_retry"):
            raise BuildError(f"{name}: unsupported custom template {hook.get('custom')!r}")
    for hook in lists["direct_bl_hooks"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site", "target"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if gfx_site & 3 or xt4_site & 3:
            raise BuildError(f"{name}: direct BL site must be word aligned")
        optional = hook.get("optional", False)
        if not isinstance(optional, bool):
            raise BuildError(f"{name}: optional must be true or false")
        if optional and name not in ("eye_result", "ai_fn_mode", "ai_fn_resolve",
                                     "ai_q_convert"):
            raise BuildError(
                f"{name}: only eye_result/ai_fn_mode/ai_fn_resolve/ai_q_convert hooks may be optional")
        if name == "eye_result":
            if hook.get("target") != "gfx_af3_native_eye_result":
                raise BuildError(
                    "eye_result hook must target gfx_af3_native_eye_result"
                )
            if not optional:
                raise BuildError(
                    "eye_result hook must stay optional so the default build can skip it"
                )
        _hex_bytes(hook, "stock_bytes", 4)
    for hook in lists["entry_hooks"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site", "target", "stock_bytes"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if gfx_site & 3 or xt4_site & 3:
            raise BuildError(f"{name}: entry hook site must be word aligned")
        _hex_bytes(hook, "stock_bytes", 8)
    for hook in lists["symbol_patches"]:
        name = hook["name"]
        for field in ("xt4_site", "target", "stock_bytes"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if xt4_site & 3:
            raise BuildError(f"{name}: symbol patch site must be word aligned")
        _hex_bytes(hook, "stock_bytes", 4)
    for hook in lists["fixed_patches"]:
        name = hook["name"]
        for field in ("gfx_site", "xt4_site"):
            if field not in hook:
                raise BuildError(f"{name}: missing {field}")
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        xt4_site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        if gfx_site & 3 or xt4_site & 3:
            raise BuildError(f"{name}: fixed patch site must be word aligned")
        expected = _hex_bytes(hook, "stock_bytes")
        patched = _hex_bytes(hook, "patched_bytes")
        if not expected or len(expected) != len(patched) or len(expected) > 16:
            raise BuildError(f"{name}: invalid fixed patch byte lengths")


def validate_symbol_targets(modules: list[dict], manifest: dict) -> None:
    for hook in manifest["trampoline_hooks"]:
        owner = _owner(modules, hook["target"])
        if owner is None:
            raise BuildError(
                f"{hook['name']}: target symbol {hook['target']} is not in the ELF"
            )
        module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
        if not _in_exec_segment(module, value):
            raise BuildError(
                f"{hook['name']}: target {hook['target']} at {value:#x} is not in "
                f"an executable file-backed segment of module {module['role']}"
            )
    for hook in manifest.get("symbol_patches", []):
        owner = _owner(modules, hook["target"])
        if owner is None:
            continue
        _module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
    for hook in manifest.get("entry_hooks", []):
        owner = _owner(modules, hook["target"])
        if owner is None:
            # verify_xt4_hooks does not load the hotswap controller ELF; the
            # real image builder checks the installed report count below.
            continue
        module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
        if not _in_exec_segment(module, value):
            raise BuildError(
                f"{hook['name']}: target {hook['target']} at {value:#x} is not in "
                f"an executable file-backed segment of module {module['role']}"
            )
    for hook in manifest["direct_bl_hooks"]:
        owner = _owner(modules, hook["target"])
        if owner is None:
            if hook.get("optional") or hook.get("fixed"):
                continue
            raise BuildError(
                f"{hook['name']}: target symbol {hook['target']} is not in the ELF"
            )
        module, value = owner
        if value & 3:
            raise BuildError(f"{hook['name']}: target {hook['target']} at {value:#x} is unaligned")
        if not _in_exec_segment(module, value):
            raise BuildError(
                f"{hook['name']}: target {hook['target']} at {value:#x} is not in "
                f"an executable file-backed segment of module {module['role']}"
            )
        expected_target = LUT_DIRECT_BL_HOOK_TARGETS.get(hook["name"])
        if expected_target is not None:
            if hook["target"] != expected_target:
                raise BuildError(
                    f"{hook['name']}: target must be {expected_target}, got {hook['target']}"
                )
            if module["role"] != "lut":
                raise BuildError(
                    f"{hook['name']}: target {hook['target']} must live in the lut module"
                )


def encode_arm_branch(condition: int, link: int, source: int, target: int) -> int:
    offset = target - (source + 8)
    if offset & 3:
        raise BuildError(f"branch target {target:#x} is not word aligned")
    imm = offset >> 2
    if not (-0x800000 <= imm <= 0x7FFFFF):
        raise BuildError(f"branch {source:#x} -> {target:#x} is out of range")
    return ((condition & 0xF) << 28) | 0x0A000000 | ((link & 1) << 24) | (imm & 0xFFFFFF)


def encode_branch(source: int, target: int) -> int:
    return encode_arm_branch(0xE, 0, source, target)


def encode_bl(source: int, target: int) -> int:
    return encode_arm_branch(0xE, 1, source, target)


def decode_branch_target(address: int, word: int) -> int:
    imm = word & 0xFFFFFF
    if imm & 0x800000:
        imm -= 0x1000000
    return address + 8 + (imm << 2)


def relocate_displaced_instruction(word: int, original_address: int,
                                   new_address: int) -> int:
    """Relocate ARM B/BL and reject unsupported PC-relative instructions."""
    if (word & 0x0E000000) == 0x0A000000:
        condition = (word >> 28) & 0xF
        link = (word >> 24) & 1
        if condition == 0xF:
            raise BuildError("unsupported unconditional/BLX branch in displaced instructions")
        target = decode_branch_target(original_address, word)
        return encode_arm_branch(condition, link, new_address, target)
    if (word & 0x0E000000) == 0x0C000000:
        raise BuildError("coprocessor/VFP instruction in displaced instructions is not supported")
    if (word & 0x0E000000) == 0x04000000:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        if rn == 0xF or rd == 0xF:
            raise BuildError("PC-relative load/store in displaced instructions is not supported")
    if (word & 0x0E000000) == 0x06000000:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        if rn == 0xF or rd == 0xF or (word & 0xF) == 0xF:
            raise BuildError("PC-relative register load/store in displaced instructions is not supported")
    if (word & 0x0C000000) == 0:
        rn = (word >> 16) & 0xF
        rd = (word >> 12) & 0xF
        uses_pc_rm = ((word >> 25) & 1) == 0 and (word & 0xF) == 0xF
        if rn == 0xF or rd == 0xF or uses_pc_rm:
            raise BuildError("PC-relative data-processing instruction in displaced instructions is not supported")
    if (word & 0x0FFFFFF0) in (0x012FFF10, 0x012FFF30) and (word & 0xF) == 0xF:
        raise BuildError("BX/BLX with PC in displaced instructions is not supported")
    return word


def register_number(name: str | None) -> int | None:
    if name is None:
        return None
    if not isinstance(name, str) or len(name) < 2 or name[0] != "r":
        raise BuildError(f"unsupported argument register {name!r}")
    try:
        number = int(name[1:])
    except ValueError as exc:
        raise BuildError(f"unsupported argument register {name!r}") from exc
    if not (0 <= number <= 12):
        raise BuildError(f"unsupported argument register {name!r}")
    return number


def build_trampoline_stub(stub: int, target: int, arg: str | None,
                          displaced: bytes, continuation: int,
                          displaced_site: int,
                          custom: str | None = None,
                          slot_size: int = STUB_SLOT_SIZE) -> tuple[bytes, dict]:
    if len(displaced) != 8:
        raise BuildError("a trampoline must displace exactly two ARM instructions")
    if custom is None:
        words = [PUSH_ALL, MRS_APSR, PUSH_R0_R1]
        arg_reg = register_number(arg)
        if arg_reg is not None:
            words.append(0xE1A00000 | arg_reg)  # mov r0, r<arg>
        ldr_index = len(words)
        words.append(0)  # ldr ip, [pc, #imm] -- filled in below
        words.extend([BLX_IP, POP_R0_R1, MSR_APSR, POP_ALL])
    elif custom == "eye_missing_retry":
        if arg is not None:
            raise BuildError("eye_missing_retry does not take a single arg register")
        words = [
            PUSH_ALL, MRS_APSR, PUSH_R0_R1,
            0xE24DD008,  # sub sp, sp, #8
            0xE1A00006,  # mov r0, r6
            0xE1A01008,  # mov r1, r8
            0xE1A02005,  # mov r2, r5
            0xE1A03007,  # mov r3, r7
            0xE58D4000,  # str r4, [sp]
            0xE59DC01C,  # ldr ip, [sp, #0x1c] (saved original r3)
            0xE58DC004,  # str ip, [sp, #4]
        ]
        ldr_index = len(words)
        words.append(0)  # ldr ip, [pc, #imm] -- filled in below
        words.extend([
            BLX_IP,
            0xE28DD008,  # add sp, sp, #8
            POP_R0_R1, MSR_APSR, POP_ALL,
        ])
    else:
        raise BuildError(f"unknown custom trampoline template {custom!r}")
    wrapper_insns = len(words)
    original_words = struct.unpack("<II", displaced)
    relocated_words = [
        relocate_displaced_instruction(
            word, displaced_site + index * 4, stub + (wrapper_insns + index) * 4
        )
        for index, word in enumerate(original_words)
    ]
    words.extend(relocated_words)
    branch_address = stub + len(words) * 4
    words.append(encode_branch(branch_address, continuation))
    literal_address = stub + len(words) * 4
    ldr_address = stub + ldr_index * 4
    imm = literal_address - (ldr_address + 8)
    if imm < 0 or imm > 0xFFF or (imm & 3):
        raise BuildError(f"stub literal {literal_address:#x} is out of LDR range")
    words[ldr_index] = 0xE59FC000 | imm
    words.append(target)
    payload = struct.pack(f"<{len(words)}I", *words)
    if len(payload) > slot_size:
        raise BuildError(f"stub at {stub:#x} exceeds its {slot_size:#x}-byte slot")
    return payload, {
        "wrapper_size": wrapper_insns * 4,
        "branch_address": branch_address,
        "literal_address": literal_address,
        "ldr_index": ldr_index,
        "displaced_bytes": struct.pack("<II", *relocated_words).hex(),
    }


def protected_ranges(manifest: dict) -> list[tuple[int, int, str]]:
    ranges = []
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        ranges.append((site, site + 8, f"trampoline site {name}"))
        ranges.append((stub, stub + slot_size, f"stub slot {name}"))
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        ranges.append((site, site + 4, f"direct BL site {name}"))
    for hook in manifest.get("entry_hooks", []):
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        ranges.append((site, site + 8, f"entry hook {name}"))
    for hook in manifest.get("symbol_patches", []):
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        ranges.append((site, site + 4, f"symbol patch {name}"))
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        size = len(_hex_bytes(hook, "stock_bytes"))
        ranges.append((site, site + size, f"fixed patch {name}"))
    return ranges


def check_protected_ranges(ranges: list[tuple[int, int, str]], image_len: int) -> None:
    for start, end, label in ranges:
        if start < 0 or end > image_len or start >= end:
            raise BuildError(f"{label}: range {start:#x}..{end:#x} is outside ffboot")
    for index, (start, end, label) in enumerate(ranges):
        for other_start, other_end, other_label in ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise BuildError(
                    f"protected ranges overlap: {label} {start:#x}..{end:#x} and "
                    f"{other_label} {other_start:#x}..{other_end:#x}"
                )


def validate_base_hooks(image: bytes | bytearray, manifest: dict) -> None:
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        expected = _hex_bytes(hook, "stock_bytes", 8)
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        if any(image[stub:stub + slot_size]):
            raise BuildError(f"{name}: stub slot {stub:#x} is not empty")
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes", 4)
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
    for hook in manifest.get("entry_hooks", []):
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
    for hook in manifest.get("symbol_patches", []):
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + len(expected)])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )


def install_hooks(image: bytearray, symbols: dict[str, int], manifest: dict,
                  redirect: dict[str, int] | None = None) -> dict:
    """Patch a bytearray in place; raises BuildError before any bad input."""
    report = {
        "trampoline_hooks": [],
        "direct_bl_hooks": [],
        "fixed_patches": [],
        "entry_hooks": [],
        "symbol_patches": [],
        "skipped_hooks": [],
    }
    for hook in manifest["trampoline_hooks"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        stub = as_int(hook["stub"], f"{name}.stub")
        target_name = hook["target"]
        target = symbols.get(target_name)
        if target is None:
            raise BuildError(f"{name}: target symbol {target_name} is not in the ELF")
        call_target = redirect.get(target_name, target) if redirect else target
        expected = _hex_bytes(hook, "stock_bytes", 8)
        slot_size = as_int(hook.get("slot_size", STUB_SLOT_SIZE), f"{name}.slot_size")
        if slot_size <= 0:
            raise BuildError(f"{name}: slot_size must be positive")
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        if any(image[stub:stub + slot_size]):
            raise BuildError(f"{name}: stub slot {stub:#x} is not empty")
        payload, layout = build_trampoline_stub(
            stub, call_target, hook.get("arg"), expected, site + 8,
            displaced_site=site, custom=hook.get("custom"), slot_size=slot_size
        )
        image[stub:stub + len(payload)] = payload
        site_payload = struct.pack("<II", 0xE51FF004, stub)
        image[site:site + 8] = site_payload
        report["trampoline_hooks"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "stub": f"{stub:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "call_address": f"{call_target:#x}",
            "redirected": bool(redirect and target_name in redirect),
            "arg": hook.get("arg"),
            "custom": hook.get("custom"),
            "slot_size": f"{slot_size:#x}",
            "wrapper_size": f"{layout['wrapper_size']:#x}",
            "ldr_index": layout["ldr_index"],
            "literal_address": f"{layout['literal_address']:#x}",
            "stub_bytes": payload.hex(),
            "displaced_bytes": layout["displaced_bytes"],
            "site_bytes": site_payload.hex(),
        })
    for hook in manifest["direct_bl_hooks"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        target_name = hook["target"]
        expected = _hex_bytes(hook, "stock_bytes", 4)
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        target = symbols.get(target_name)
        if target is None:
            if hook.get("fixed") and redirect is None:
                report["skipped_hooks"].append({
                    "name": name,
                    "reason": "fixed controller symbol not loaded by standalone verifier",
                })
                continue
            if hook.get("optional"):
                report["skipped_hooks"].append({
                    "name": name,
                    "reason": f"symbol {target_name} not present (optional)",
                })
                continue
            raise BuildError(f"{name}: target symbol {target_name} is not in the ELF")
        call_target = redirect.get(target_name, target) if redirect else target
        word = encode_bl(site, call_target)
        payload = struct.pack("<I", word)
        image[site:site + 4] = payload
        report["direct_bl_hooks"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "call_address": f"{call_target:#x}",
            "redirected": bool(redirect and target_name in redirect),
            "patched_bytes": payload.hex(),
            "patched_word": f"{word:#010x}",
        })
    for hook in manifest.get("entry_hooks", []):
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        target_name = hook["target"]
        target = symbols.get(target_name)
        if target is None:
            report["skipped_hooks"].append({
                "name": name,
                "reason": f"symbol {target_name} not present (entry hook)",
            })
            continue
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + 8])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        # ldr pc, [pc, #-4] ; literal target address.  The target is a naked
        # wrapper that replays the two displaced instructions on fallback.
        payload = struct.pack("<II", 0xE51FF004, target)
        image[site:site + 8] = payload
        report["entry_hooks"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "patched_bytes": payload.hex(),
        })
    for hook in manifest.get("symbol_patches", []):
        name = hook["name"]
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        target_name = hook["target"]
        target = symbols.get(target_name)
        if target is None:
            report["skipped_hooks"].append({
                "name": name,
                "reason": f"symbol {target_name} not present (symbol patch)",
            })
            continue
        expected = _hex_bytes(hook, "stock_bytes")
        actual = bytes(image[site:site + 4])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        payload = struct.pack("<I", target)
        image[site:site + 4] = payload
        report["symbol_patches"].append({
            "name": name,
            "xt4_site": f"{site:#x}",
            "target": target_name,
            "target_address": f"{target:#x}",
            "patched_bytes": payload.hex(),
        })
    for hook in manifest["fixed_patches"]:
        name = hook["name"]
        gfx_site = as_int(hook["gfx_site"], f"{name}.gfx_site")
        site = as_int(hook["xt4_site"], f"{name}.xt4_site")
        expected = _hex_bytes(hook, "stock_bytes")
        patched = _hex_bytes(hook, "patched_bytes")
        if not expected or len(expected) != len(patched) or len(expected) > 16:
            raise BuildError(f"{name}: invalid fixed patch byte lengths")
        actual = bytes(image[site:site + len(expected)])
        if actual != expected:
            raise BuildError(
                f"{name}: X-T4 site {site:#x} has {actual.hex()}, expected {expected.hex()}"
            )
        image[site:site + len(patched)] = patched
        report["fixed_patches"].append({
            "name": name,
            "gfx_site": f"{gfx_site:#x}",
            "xt4_site": f"{site:#x}",
            "stock_bytes": expected.hex(),
            "patched_bytes": patched.hex(),
        })
    return report


def load_hotswap_config(path: Path, manifest: dict) -> dict:
    if not path.exists():
        raise BuildError(f"hot-swap config not found: {path}")
    cfg = json.loads(path.read_text("utf-8"))
    if int(cfg.get("schema", 0)) != 1:
        raise BuildError("unsupported hot-swap config schema")
    if int(cfg.get("abi_version", hf.ABI_VERSION)) != hf.ABI_VERSION:
        raise BuildError(
            f"hot-swap config abi_version {cfg.get('abi_version')} != format ABI {hf.ABI_VERSION}")
    if int(cfg.get("ai_build_abi_version", hf.AI_BUILD_ABI_VERSION)) != \
            hf.AI_BUILD_ABI_VERSION:
        raise BuildError(
            f"hot-swap config ai_build_abi_version "
            f"{cfg.get('ai_build_abi_version')} != AI build ABI "
            f"{hf.AI_BUILD_ABI_VERSION}")
    if int(cfg.get("ai_no_menu_abi_version", hf.AI_NO_MENU_ABI_VERSION)) != \
            hf.AI_NO_MENU_ABI_VERSION:
        raise BuildError(
            f"hot-swap config ai_no_menu_abi_version "
            f"{cfg.get('ai_no_menu_abi_version')} != AI no-menu ABI "
            f"{hf.AI_NO_MENU_ABI_VERSION}")
    if int(str(cfg.get("trampoline_base")), 0) != 0x0089B000:
        raise BuildError("hot-swap config trampoline_base must be 0x0089B000")
    if int(cfg.get("trampoline_count", 0)) != hf.DISPATCH_WORDS:
        raise BuildError(f"hot-swap config trampoline_count must be {hf.DISPATCH_WORDS}")
    if int(str(cfg.get("hotswap_entry")), 0) != 0x0089C008:
        raise BuildError("hot-swap config hotswap_entry must be 0x0089C008")
    if int(str(cfg.get("slot_b_base")), 0) != hf.SLOT_B_BASE:
        raise BuildError("hot-swap config slot_b_base disagrees with the firmware layout")
    if int(str(cfg.get("slot_b_capacity")), 0) != hf.SLOT_B_CAP:
        raise BuildError("hot-swap config slot_b_capacity disagrees with the firmware layout")
    symbols = list(cfg.get("dispatch_symbols", []))
    if len(symbols) != hf.DISPATCH_USED or len(set(symbols)) != len(symbols):
        raise BuildError(
            f"hot-swap config dispatch_symbols must contain {hf.DISPATCH_USED} unique names")
    hook_targets = {hook["target"] for hook in manifest["trampoline_hooks"]}
    hook_targets |= {hook["target"] for hook in manifest["direct_bl_hooks"]
                     if not hook.get("fixed")
                     and not hook["name"].startswith(("lut_", "raw_", "ai_"))}
    if hook_targets != set(symbols):
        raise BuildError(
            "hot-swap config dispatch_symbols must equal the non-LUT hook targets: "
            f"missing={sorted(hook_targets - set(symbols))} "
            f"extra={sorted(set(symbols) - hook_targets)}")
    return cfg


def hotswap_a_segments(modules: list[dict]) -> list[tuple[int, bytes]]:
    """The A-slot payload derived from exactly the modules loaded into ffboot."""
    result: list[tuple[int, bytes]] = []
    for role in ("af", "eye_flow", "eye_window36"):
        matches = [module for module in modules if module["role"] == role]
        if len(matches) != 1:
            raise BuildError(f"expected exactly one {role} module for the hot-swap slot")
        module = matches[0]
        for seg in module["segments"]:
            if not seg["filesz"]:
                continue
            if seg["flags"] & 2:
                raise BuildError(
                    f"{role}: writable initialized segment at {seg['address']:#x} "
                    "is not allowed in a hot-swap slot")
            if role in ("af", "eye_window36") and not (seg["flags"] & 1):
                continue
            if not hf.range_ok(0, seg["address"], seg["filesz"]):
                # Eye flow ABI metadata at 0x89A8A0 is not runtime data.
                continue
            result.append((seg["address"], bytes(seg["payload"])))
    result.sort(key=lambda item: item[0])
    for (a0, d0), (a1, _d1) in zip(result, result[1:]):
        if a0 + len(d0) > a1:
            raise BuildError("hot-swap slot A segments overlap")
    if len(result) > hf.MAX_SEGMENTS:
        raise BuildError(f"hot-swap slot A has too many segments ({len(result)})")
    return result


def install_trampoline_table(image: bytearray, base: int, dispatch: list[int]) -> None:
    length = hf.DISPATCH_WORDS * 8
    if base < 0 or base + length > len(image):
        raise BuildError("trampoline table lies outside the ffboot image")
    if any(image[base:base + length]):
        raise BuildError(f"trampoline table range {base:#x}..{base + length:#x} is not zero")
    for index in range(hf.DISPATCH_WORDS):
        target = dispatch[index] if index < len(dispatch) else 0
        image[base + index * 8:base + index * 8 + 8] = struct.pack(
            "<II", TRAMPOLINE_INSN, target)


def validate_hotswap_container(path: Path, cfg: dict,
                               modules: list[dict], dispatch_a: list[int]) -> dict:
    if not path.exists():
        raise BuildError(f"hot-swap container not found: {path}")
    data = path.read_bytes()
    parsed = hf.parse_container(data)
    compat = hotswap_compat(modules)
    expected_abi = compat["abi"] if compat is not None else int(cfg["abi_version"])
    if parsed["abi_version"] != expected_abi:
        raise BuildError(
            f"hot-swap container ABI {parsed['abi_version']} != "
            f"controller build ABI {expected_abi}")
    slot0, slot1 = parsed["slots"]
    if slot0["dispatch"] != list(dispatch_a):
        raise BuildError(
            "hot-swap container slot A dispatch table does not match this build's ELF symbols")
    expected = hotswap_a_segments(modules)
    actual = [(seg["address"], bytes(seg["data"])) for seg in slot0["segments"]]
    if sorted(addr for addr, _payload in actual) != sorted(
            addr for addr, _payload in expected):
        raise BuildError("hot-swap container slot A segments do not match the modules in ffboot")
    expected_by_address = {addr: payload for addr, payload in expected}
    actual_by_address = {addr: payload for addr, payload in actual}
    for addr_a, data_a in actual_by_address.items():
        if data_a != expected_by_address.get(addr_a):
            raise BuildError(
                f"hot-swap container slot A data at {addr_a:#x} differs from the loaded module")
    if slot1["dispatch"][:hf.DISPATCH_USED] == [0] * hf.DISPATCH_USED:
        raise BuildError("hot-swap container slot B dispatch table is empty")
    slot1_ranges = []
    for seg in slot1["segments"]:
        if not hf.range_ok(1, seg["address"], seg["length"]):
            raise BuildError(
                f"hot-swap container slot B segment {seg['address']:#x}+{seg['length']:#x} "
                "is outside the Slot B range")
        slot1_ranges.append((seg["address"], seg["address"] + seg["length"]))
    slot1_ranges.sort()
    for (a0, a1), (b0, _b1) in zip(slot1_ranges, slot1_ranges[1:]):
        if a1 > b0:
            raise BuildError("hot-swap container slot B segments overlap")
    for word in slot1["dispatch"][:hf.DISPATCH_USED]:
        if word == 0 or word & 3 or not hf.range_ok(1, word, 4):
            raise BuildError("hot-swap container slot B dispatch target is invalid")
    if any(slot1["dispatch"][hf.DISPATCH_USED:]):
        raise BuildError("hot-swap container slot B has non-zero unused dispatch entries")
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "generation": f"{parsed['generation']:#010x}",
        "header_crc32": f"{parsed['header_crc32']:#010x}",
        "abi_version": parsed["abi_version"],
        "slot_a_segments": [
            {"address": f"{seg['address']:#x}", "length": f"{seg['length']:#x}"}
            for seg in slot0["segments"]
        ],
        "slot_b_segments": [
            {"address": f"{seg['address']:#x}", "length": f"{seg['length']:#x}"}
            for seg in slot1["segments"]
        ],
    }


def apply_elf_segments(image: bytearray, segments: list[dict], force: bool) -> tuple[list, list]:
    wrote = []
    zero_ranges = []
    for segment in segments:
        address = segment["address"]
        filesz = segment["filesz"]
        memsz = segment["memsz"]
        if address < 0 or filesz < 0 or memsz < filesz:
            raise BuildError(f"invalid PT_LOAD range at {address:#x}")
        if address + memsz > len(image):
            raise BuildError(
                f"module range {address:#x}..{address + memsz:#x} lies outside base "
                f"ffboot (0..{len(image):#x})"
            )
        if filesz:
            old = bytes(image[address:address + filesz])
            if old != segment["payload"] and any(old) and not force:
                raise BuildError(
                    f"refusing to overwrite non-zero bytes at {address:#x} (use --force)"
                )
            image[address:address + filesz] = segment["payload"]
            wrote.append((address, filesz))
        if memsz > filesz:
            zero_ranges.append((address + filesz, memsz - filesz))
    return wrote, zero_ranges


def same_path(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return a.samefile(b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def diff_regions(before: bytes | bytearray, after: bytes | bytearray) -> list[dict]:
    if len(before) != len(after):
        raise BuildError("cannot diff buffers of different lengths")
    regions = []
    index = 0
    while index < len(before):
        if before[index] == after[index]:
            index += 1
            continue
        start = index
        while index < len(before) and before[index] != after[index]:
            index += 1
        regions.append({
            "address": f"{start:#x}",
            "length": index - start,
            "orig": bytes(before[start:index]).hex(),
            "new": bytes(after[start:index]).hex(),
        })
    return regions


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffboot", type=Path, required=True, help="base ffboot.bin")
    parser.add_argument("--ffinit", type=Path, required=True, help="base ffinit.bin")
    parser.add_argument("--stock-ffboot", type=Path, default=None,
                        help="official X-T4 2.12 ffboot used to restore the original "
                             "SEPIA/MONOCHROME UI resources while keeping donor extras")
    parser.add_argument("--xm5-exif", action="store_true",
                        help="write X-M5 as the EXIF model (optional compatibility "
                             "mode for RAW tools that know X-M5 RealA/Nostalgic profiles)")
    parser.add_argument("--elf", type=Path, default=root / "build" / "af3.elf")
    parser.add_argument("--eye-flow-elf", type=Path, default=root / "build" / "eye_flow.elf")
    parser.add_argument("--eye-window36-elf", type=Path,
                        default=root / "build" / "eye_window36.elf")
    parser.add_argument("--logger-elf", type=Path, default=None,
                        help="optional SD diagnostic logger ELF (logging build only)")
    parser.add_argument("--lut-elf", type=Path, default=root / "build" / "lut.elf",
                        help="Phase 1 SD-card LUT loader ELF (fixed A:\\LUT.CUB path)")
    parser.add_argument("--hooks", type=Path, default=root / "configs" / "xt4-2.12-hooks.json")
    parser.add_argument("--hotswap-elf", type=Path, default=None,
                        help="fixed hot-swap controller ELF; enables the A/B hot-swap image")
    parser.add_argument("--hotswap-config", type=Path,
                        default=root / "configs" / "xt4-2.12-hotswap.json")
    parser.add_argument("--hotswap-container", type=Path, default=None,
                        help="HOTSWAP.BIN container to verify and copy next to the image")
    parser.add_argument("--output", type=Path, required=True, help="output directory")
    parser.add_argument("--force", action="store_true",
                        help="allow overwriting non-zero module segment bytes")
    parser.add_argument("--allow-experimental-fourth", action="store_true",
                        help="explicitly allow an experimental GFX_AF3_FOURTH AF ELF; "
                             "refused by default so a safe image cannot silently carry it")
    parser.add_argument("--stock-base", action="store_true",
                        help="pure official X-T4 2.12 base: keep stock film/RAW menus "
                             "and omit xt4-212-only film hooks/icons")
    args = parser.parse_args(argv)

    input_paths = [args.ffboot, args.ffinit, args.elf, args.eye_flow_elf,
                   args.eye_window36_elf, args.lut_elf, args.hooks]
    if args.stock_ffboot is not None:
        input_paths.append(args.stock_ffboot)
    if args.logger_elf is not None:
        input_paths.append(args.logger_elf)
    if args.hotswap_elf is not None:
        input_paths.extend([args.hotswap_elf, args.hotswap_config])
        if args.hotswap_container is not None:
            input_paths.append(args.hotswap_container)
    elif args.hotswap_container is not None:
        raise SystemExit("--hotswap-container requires --hotswap-elf")
    if args.hotswap_elf is not None and args.hotswap_container is None:
        raise SystemExit("--hotswap-elf requires --hotswap-container HOTSWAP.BIN")
    output_paths = [args.output / "ffboot.bin", args.output / "ffinit.bin",
                    args.output / "build-report.json"]
    if args.hotswap_elf is not None:
        output_paths.append(args.output / "HOTSWAP.BIN")
    for output_path in output_paths:
        for input_path in input_paths:
            if same_path(output_path, input_path):
                raise SystemExit(
                    f"refusing output path {output_path} that aliases input {input_path}"
                )
    if args.output.exists():
        raise SystemExit(
            f"output path {args.output} already exists; choose a new directory"
        )

    base_boot = args.ffboot.read_bytes()
    base_init = args.ffinit.read_bytes()
    if len(base_init) < FFINIT_SPAN_OFFSET + 4:
        raise SystemExit("ffinit is too small to contain the expected header fields")
    size = struct.unpack_from("<I", base_init, FFINIT_SIZE_OFFSET)[0]
    crc = struct.unpack_from("<I", base_init, FFINIT_CRC_OFFSET)[0]
    span = struct.unpack_from("<I", base_init, FFINIT_SPAN_OFFSET)[0]
    actual_crc = zlib.crc32(base_boot) & 0xFFFFFFFF
    actual_span = align_up(len(base_boot), 0x10000)
    if size != len(base_boot) or crc != actual_crc or span != actual_span:
        raise SystemExit(
            "base ffinit does not match base ffboot layout fields: "
            f"ffinit(len={size:#x}, crc={crc:#010x}, span={span:#x}) vs "
            f"ffboot(len={len(base_boot):#x}, crc={actual_crc:#010x}, span={actual_span:#x})"
        )

    manifest_bytes = args.hooks.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if args.stock_base:
        manifest = dict(manifest)
        for key in ("direct_bl_hooks", "entry_hooks"):
            manifest[key] = [
                hook for hook in manifest[key]
                if hook.get("name") not in STOCK_BASE_SKIP_HOOKS
            ]
        manifest["symbol_patches"] = [
            patch for patch in manifest["symbol_patches"]
            if not patch.get("name", "").startswith("film_")
        ]
    validate_manifest(manifest)
    hotswap_cfg = None
    if args.hotswap_elf is not None:
        hotswap_cfg = load_hotswap_config(args.hotswap_config, manifest)
    protected = protected_ranges(manifest)
    if hotswap_cfg is not None:
        tramp_base = int(str(hotswap_cfg["trampoline_base"]), 0)
        protected.append((tramp_base, tramp_base + hf.DISPATCH_WORDS * 8,
                          "hot-swap trampoline table"))
    check_protected_ranges(protected, len(base_boot))
    validate_base_hooks(base_boot, manifest)

    module_items = [
        ("af", args.elf),
        ("eye_flow", args.eye_flow_elf),
        ("eye_window36", args.eye_window36_elf),
        ("lut", args.lut_elf),
    ]
    if args.logger_elf is not None:
        module_items.append(("logger", args.logger_elf))
    if args.hotswap_elf is not None:
        module_items.append(("hotswap", args.hotswap_elf))
    symbols, segments, modules = load_modules(module_items)
    if hotswap_cfg is not None:
        validate_controller_compat(modules, symbols, hotswap_cfg)
    logdeps = validate_log_dependencies(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    af_features = validate_af_features(
        modules, allow_experimental_fourth=args.allow_experimental_fourth)
    af_module = next(module for module in modules if module["role"] == "af")
    validate_symbol_targets(modules, manifest)

    redirect = None
    dispatch_a = None
    hotswap_container = None
    if hotswap_cfg is not None:
        tramp_base = int(str(hotswap_cfg["trampoline_base"]), 0)
        if any(base_boot[tramp_base:tramp_base + hf.DISPATCH_WORDS * 8]):
            raise BuildError(
                f"trampoline table range {tramp_base:#x}.."
                f"{tramp_base + hf.DISPATCH_WORDS * 8:#x} is not zero in the base image")
        hot_owner = _owner(modules, "gfx_hotswap_init")
        expected_entry = int(str(hotswap_cfg["hotswap_entry"]), 0)
        if hot_owner is None or hot_owner[1] != expected_entry:
            raise BuildError(
                f"gfx_hotswap_init must be linked at {expected_entry:#x}, got "
                f"{hot_owner[1] if hot_owner else 'missing'}")
        dispatch_a = []
        for name in hotswap_cfg["dispatch_symbols"]:
            owner = _owner(modules, name)
            if owner is None:
                raise BuildError(f"hot-swap dispatch symbol {name} is missing")
            module, value = owner
            if value & 3 or not _in_exec_segment(module, value):
                raise BuildError(
                    f"hot-swap dispatch symbol {name} at {value:#x} is not aligned "
                    "executable code")
            dispatch_a.append(value)
        dispatch_a += [0] * (hf.DISPATCH_WORDS - len(dispatch_a))
        redirect = {
            name: tramp_base + index * 8
            for index, name in enumerate(hotswap_cfg["dispatch_symbols"])
        }
        for hook in manifest["trampoline_hooks"]:
            if hook["target"] not in redirect:
                raise BuildError(
                    f"trampoline hook {hook['name']} target {hook['target']} is not dispatched")
        for hook in manifest["direct_bl_hooks"]:
            if hook.get("fixed") or hook["name"].startswith(("lut_", "raw_", "ai_")):
                if hook["target"] in redirect:
                    raise BuildError(
                        f"fixed-address hook {hook['name']} must stay a direct call, "
                        "not a dispatched target")
            elif hook["target"] not in redirect:
                raise BuildError(
                    f"direct BL hook {hook['name']} target {hook['target']} is not dispatched")
        hotswap_container = validate_hotswap_container(
            args.hotswap_container, hotswap_cfg, modules, dispatch_a)

    all_ranges = []
    file_ranges = []
    outside_bss = []
    for module in modules:
        for segment in module["segments"]:
            address = segment["address"]
            filesz = segment["filesz"]
            memsz = segment["memsz"]
            if filesz > memsz:
                raise BuildError(f"{module['role']}: filesz exceeds memsz")
            outside = address + memsz > len(base_boot)
            if address < 0 or outside:
                if outside and segment_is_selfzeroed(module, segment):
                    pass
                else:
                    raise BuildError(
                        f"{module['role']} segment {address:#x}..{address + memsz:#x} "
                        f"lies outside base ffboot (0..{len(base_boot):#x}) and has no "
                        "matching .zerobss declaration"
                    )
            if outside and filesz:
                raise BuildError(
                    f"{module['role']} file bytes at {address:#x} lie outside "
                    "the ffboot image"
                )
            if memsz:
                all_ranges.append((address, address + memsz, module["role"]))
            if filesz:
                file_ranges.append((address, address + filesz, module["role"]))
            if memsz > filesz:
                zero_start = address + filesz
                if zero_start >= len(base_boot):
                    outside_bss.append((zero_start, memsz - filesz, module["role"]))
    for index, (start, end, role) in enumerate(all_ranges):
        for other_start, other_end, other_role in all_ranges[index + 1:]:
            if start < other_end and other_start < end:
                raise BuildError(
                    f"module {role} range {start:#x}..{end:#x} overlaps "
                    f"{other_role} range {other_start:#x}..{other_end:#x}"
                )
        for protected_start, protected_end, label in protected:
            if start < protected_end and protected_start < end:
                raise BuildError(
                    f"module {role} range {start:#x}..{end:#x} overlaps {label} "
                    f"{protected_start:#x}..{protected_end:#x}"
                )

    image = bytearray(base_boot)
    film_resource_report = None
    if args.stock_base:
        film_resource_report = {
            "mode": "stock_base",
            "stock_ffboot_used": False,
            "extra_film_icons": {"skipped": "pure official X-T4 2.12 base"},
        }
    elif args.stock_ffboot is not None:
        film_resource_report = restore_stock_film_resources(
            image, args.stock_ffboot.read_bytes())
    if not args.stock_base:
        extra_film_icons = install_extra_film_icons(image, base_boot)
        if film_resource_report is None:
            film_resource_report = {}
        film_resource_report["extra_film_icons"] = extra_film_icons
    if args.xm5_exif:
        if bytes(image[0xDA015C:0xDA0160]) != b"X-T4":
            raise BuildError("base EXIF model at 0xDA015C is not 'X-T4'")
        image[0xDA015E:0xDA0160] = b"M5"
    inside_segments = [
        segment for segment in segments
        if segment["address"] + segment["memsz"] <= len(image)
    ]
    wrote, zero_from_apply = apply_elf_segments(image, inside_segments, args.force)
    bss_notes = []
    for start, length in zero_from_apply:
        end = start + length
        if any(image[start:end]):
            raise BuildError(
                f"module zero-init range {start:#x}..{end:#x} is not zero in the base image"
            )
        bss_notes.append(
            f"BSS {start:#x}..{end:#x} ({length:#x} bytes) is inside ffboot image "
            "and the base bytes are zero; runtime freedom is still unverified"
        )
    for start, length, role in outside_bss:
        bss_notes.append(
            f"BSS {start:#x}..{start + length:#x} ({length:#x} bytes) is outside "
            f"the ffboot image; {role} clears it at initialization and its "
            ".zerobss metadata matches this range; runtime freedom is still unverified"
        )
    if len(image) != len(base_boot):
        raise SystemExit("internal error: image size changed")
    if hotswap_cfg is not None:
        tramp_base = int(str(hotswap_cfg["trampoline_base"]), 0)
        install_trampoline_table(image, tramp_base, dispatch_a)
    hook_report = install_hooks(image, symbols, manifest, redirect=redirect)
    if len(hook_report["entry_hooks"]) != len(manifest.get("entry_hooks", [])):
        raise BuildError(
            "entry hooks were not all installed: "
            f"installed={len(hook_report['entry_hooks'])} "
            f"expected={len(manifest.get('entry_hooks', []))}")
    installed_symbol_patches = {
        hook["name"] for hook in hook_report["symbol_patches"]
    }
    missing_symbol_patches = [
        hook["name"] for hook in manifest.get("symbol_patches", [])
        if not hook.get("optional")
        and hook["name"] not in installed_symbol_patches
    ]
    if missing_symbol_patches:
        raise BuildError(
            "required symbol patches were not installed: "
            f"{', '.join(missing_symbol_patches)}")
    shortcut_symbols = (
        "g_afmf_entries", "g_afmf_props", "g_fnchoice_entries",
        "g_fnchoice_props", "g_quick_entries", "g_quick_props",
        "g_vquick_entries", "g_vquick_props",
        "g_qfunc_entries", "g_qfunc_props", "gfx_ai_af_fn_resolve",
        "gfx_q_convert_resolve",
    )
    shortcut_present = [name for name in shortcut_symbols if name in symbols]
    hot_ai_marker = _owner(modules, "g_ai_lut_info")
    hot_touched_marker = _owner(modules, "g_lut_menu_touched")
    hot_abi_owner = _owner(modules, "gfx_ai_menu_abi")
    lut_lazy_owner = _owner(modules, "gfx_lut_lazy_load_marker")
    controller_compat = hotswap_compat(modules)
    controller_menu_declared = (
        controller_compat is not None and bool(controller_compat["flags"] & 2)
    )
    if (hot_ai_marker is not None or hot_touched_marker is not None or
            hot_abi_owner is not None or lut_lazy_owner is not None or
            controller_menu_declared) and \
            not shortcut_present:
        raise BuildError(
            "AI menu markers are present but the AF ELF does not define the "
            "full AI shortcut symbol set and gfx_ai_menu_abi")
    if shortcut_present:
        if len(shortcut_present) != len(shortcut_symbols):
            raise BuildError(
                "partial AI shortcut symbol set: "
                f"{', '.join(shortcut_present)}")
        installed_direct_bl = {
            hook["name"] for hook in hook_report["direct_bl_hooks"]
        }
        for required_hook in ("ai_fn_resolve", "ai_q_convert"):
            if required_hook not in installed_direct_bl:
                raise BuildError(
                    "AI shortcut tables are present but "
                    f"{required_hook} hook is missing")
        if not controller_menu_declared:
            raise BuildError(
                "AI shortcut tables require a hotswap controller declaring "
                "gfx_hotswap_compat with the AI_MENU feature flag")
        hot_owner = _owner(modules, "g_ai_lut_info")
        if (hot_owner is None or hot_owner[0]["role"] != "hotswap" or
                "g_lut_menu_touched" not in hot_owner[0]["symbols"]):
            raise BuildError(
                "AI shortcut tables require a hotswap controller built with "
                "the AI menu hooks")
        if hot_abi_owner is None or hot_abi_owner[0]["role"] != "hotswap":
            raise BuildError(
                "AI shortcut tables require controller ABI metadata "
                "gfx_ai_menu_abi")
        abi_bytes = read_module_bytes(hot_abi_owner[0], hot_abi_owner[1], 12)
        if abi_bytes is None:
            raise BuildError("gfx_ai_menu_abi is not in a loadable segment")
        abi_set, abi_get, abi_install = struct.unpack("<3I", abi_bytes)
        for label, got, sym in (
                ("set mode", abi_set, "gfx_ai_af_set_mode"),
                ("menu get", abi_get, "gfx_ai_af_menu_get_hook"),
                ("menu install", abi_install, "gfx_ai_af_menu_install")):
            want = symbols.get(sym)
            if want is None or got != want:
                raise BuildError(
                    f"AI menu controller {label} address {got:#x} does not "
                    f"match AF symbol {sym}="
                    f"{want if want is not None else 'missing'}")
        if lut_lazy_owner is None or lut_lazy_owner[0]["role"] != "lut":
            raise BuildError(
                "AI shortcut tables require a LUT module built with "
                "GFX_LUT_LAZY_LOAD")
        required_shortcut_patches = (
            "ai_afmf_menu_entries", "ai_afmf_menu_props",
            "ai_qfunc_entries", "ai_qfunc_props",
        )
        missing_required = [
            name for name in required_shortcut_patches
            if name not in installed_symbol_patches
        ]
        fnchoice_patches = [
            name for name in installed_symbol_patches
            if name.startswith("ai_fnchoice_")
        ]
        quick_patches = [
            name for name in installed_symbol_patches
            if name.startswith("ai_quick_")
        ]
        vquick_patches = [
            name for name in installed_symbol_patches
            if name.startswith("ai_vquick_")
        ]
        if missing_required or len(fnchoice_patches) != 8 or \
                len(quick_patches) != 50 or len(vquick_patches) != 50:
            raise BuildError(
                "partial AI shortcut table installation: expected all 4 Fn "
                "and 25+25 Q shared headers plus the AF/MF and Q-registry "
                f"patches; missing={missing_required}, "
                f"fnchoice={len(fnchoice_patches)}, quick={len(quick_patches)}, "
                f"vquick={len(vquick_patches)}")
    elif hot_abi_owner is not None:
        raise BuildError(
            "AI menu controller gfx_ai_menu_abi is present but the AF ELF "
            "does not define the AI shortcut symbol set")
    wants_eye_result = af_features["empty_rescue"] or af_features["fourth"]
    eye_result_installed = any(
        hook["name"] == "eye_result" for hook in hook_report["direct_bl_hooks"])
    eye_result_owner = _owner(modules, "gfx_af3_native_eye_result")
    if eye_result_owner is not None and eye_result_owner[0] is not af_module:
        raise BuildError(
            "gfx_af3_native_eye_result is defined outside the AF module"
        )
    if wants_eye_result != eye_result_installed:
        raise BuildError(
            "AF .af3features eye_result requirement disagrees with installed hooks "
            f"(required={wants_eye_result}, installed={eye_result_installed})"
        )
    if hotswap_cfg is not None:
        slot_b_end = hf.SLOT_B_BASE + hf.SLOT_B_CAP
        for start, end, role in all_ranges:
            if start < slot_b_end and hf.SLOT_B_BASE < end:
                raise BuildError(
                    f"module {role} range {start:#x}..{end:#x} overlaps the Slot B range "
                    f"{hf.SLOT_B_BASE:#x}..{slot_b_end:#x}")
    new_crc = zlib.crc32(image) & 0xFFFFFFFF
    new_init = bytearray(base_init)
    struct.pack_into("<I", new_init, FFINIT_CRC_OFFSET, new_crc)
    rollback = {
        "schema": 1,
        "base_ffboot_sha256": hashlib.sha256(base_boot).hexdigest(),
        "base_ffinit_sha256": hashlib.sha256(base_init).hexdigest(),
        "ffboot": diff_regions(base_boot, image),
        "ffinit": diff_regions(base_init, new_init),
    }
    rollback_text = json.dumps(rollback, ensure_ascii=False, indent=2) + "\n"

    report = {
        "schema": 1,
        "experimental": True,
        "base_ffboot_sha256": hashlib.sha256(base_boot).hexdigest(),
        "base_ffinit_sha256": hashlib.sha256(base_init).hexdigest(),
        "modules": [
            {
                "role": module["role"],
                "path": module["path"],
                "sha256": module["sha256"],
                "segments": [
                    {"address": f"{s['address']:#x}", "filesz": f"{s['filesz']:#x}",
                     "memsz": f"{s['memsz']:#x}", "flags": s["flags"]}
                    for s in module["segments"]
                ],
                "bss": [
                    {"address": f"{s['address'] + s['filesz']:#x}",
                     "size": f"{s['memsz'] - s['filesz']:#x}",
                     "runtime_zeroed": s["address"] + s["memsz"] > len(base_boot)}
                    for s in module["segments"] if s["memsz"] > s["filesz"]
                ],
                "logdeps": module["logdeps"],
                "modulemeta": module["modulemeta"],
                "features": module["features"],
                "zerobss": module["zerobss"],
            }
            for module in modules
        ],
        "hooks": {
            "path": str(args.hooks),
            "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "baseline": manifest.get("gfx_baseline"),
        },
        "logging_dependencies": logdeps,
        "af_features": af_features,
        "film_resource_restore": film_resource_report,
        "exif_model": "X-M5" if args.xm5_exif else "X-T4",
        "applied": hook_report,
        "bss_warnings": [],
        "bss_notes": bss_notes,
        "wrote_segments": [{"address": f"{a:#x}", "filesz": f"{n:#x}"} for a, n in wrote],
        "output": {
            "ffboot.bin": {
                "bytes": len(image), "crc32": f"{new_crc:#010x}",
                "sha256": hashlib.sha256(image).hexdigest(),
            },
            "ffinit.bin": {
                "bytes": len(new_init),
                "sha256": hashlib.sha256(new_init).hexdigest(),
            },
            "rollback.json": {
                "bytes": len(rollback_text.encode("utf-8")),
                "sha256": hashlib.sha256(rollback_text.encode("utf-8")).hexdigest(),
            },
        },
        "warning": "Offline experimental output only: BSS placement and hook behaviour "
                   "are not verified on X-T4; do not place this card in a camera.",
    }
    if hotswap_cfg is not None:
        tramp_base = int(str(hotswap_cfg["trampoline_base"]), 0)
        report["hotswap"] = {
            "config_path": str(args.hotswap_config),
            "config_sha256": hashlib.sha256(args.hotswap_config.read_bytes()).hexdigest(),
            "trampoline_base": f"{tramp_base:#x}",
            "dispatch_symbols": hotswap_cfg["dispatch_symbols"],
            "slot_a_targets": [f"{value:#x}" for value in dispatch_a],
            "slot_b_range": [f"{hf.SLOT_B_BASE:#x}",
                             f"{hf.SLOT_B_BASE + hf.SLOT_B_CAP:#x}"],
            "container": hotswap_container,
            "container_path": str(args.hotswap_container),
        }
        report["output"]["HOTSWAP.BIN"] = {
            "bytes": hotswap_container["bytes"],
            "sha256": hotswap_container["sha256"],
        }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".xt4-build-", dir=str(args.output.parent)))
    try:
        (staging / "ffboot.bin").write_bytes(image)
        (staging / "ffinit.bin").write_bytes(new_init)
        (staging / "rollback.json").write_text(rollback_text, "utf-8")
        if hotswap_cfg is not None:
            (staging / "HOTSWAP.BIN").write_bytes(args.hotswap_container.read_bytes())
        (staging / "build-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        os.replace(staging, args.output)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print(f"wrote module segments: {', '.join(f'{a:#x}+{n:#x}' for a, n in wrote)}")
    print(f"installed trampoline hooks: {len(hook_report['trampoline_hooks'])}")
    print(f"installed direct BL hooks: {len(hook_report['direct_bl_hooks'])}")
    print(f"installed fixed patches: {len(hook_report['fixed_patches'])}")
    if hook_report["skipped_hooks"]:
        print("skipped optional hooks: " + ", ".join(
            f"{h['name']} ({h['reason']})" for h in hook_report["skipped_hooks"]))
    print(f"ffboot.bin: {len(image)} bytes crc32={new_crc:#010x} "
          f"sha256={hashlib.sha256(image).hexdigest()}")
    print(f"ffinit.bin: {len(new_init)} bytes sha256={hashlib.sha256(new_init).hexdigest()}")
    if hotswap_cfg is not None:
        print(f"hot-swap trampoline table: {int(str(hotswap_cfg['trampoline_base']), 0):#x} "
              f"({len(hotswap_cfg['dispatch_symbols'])} dispatched functions)")
        print(f"HOTSWAP.BIN: {hotswap_container['bytes']} bytes "
              f"sha256={hotswap_container['sha256']}")
    print("EXPERIMENTAL OUTPUT ONLY: BSS placement and hook behaviour are unvalidated on "
          "X-T4. Do not place this card in a camera.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BuildError as exc:
        print(f"build_xt4_image: error: {exc}", file=sys.stderr)
        sys.exit(2)
