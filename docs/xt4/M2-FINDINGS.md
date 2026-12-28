# M2 findings: X-T4 SD-boot image and hook layers (2026-12-28)

Status: offline analysis only. No image produced here has been placed on a camera.

## 1. X-T4-SDboot v1.0 (Kailujiang) image format

Release assets inspected (not redistributed in this repository):

- `ffinit.bin`: 43,112 bytes (`0xA868`), SHA-256 `437e7555...098989b`
- `ffboot.bin`: 70,504,448 bytes (`0x433D000`), SHA-256 `9d1ef1e8...5203163`
- Fastboot variant differs only in `ffinit.bin` bytes at `0x42C8..0x42CB`
  (normal: `BL` to a CRC routine; fastboot: a load that skips it). `ffboot.bin` is identical.

`ffboot.bin` is a raw RAM image addressed from `0x00000000` (first bytes are ARM vectors
`18 f0 9f e5 ...`). It contains, byte-for-byte at their X-T4 load addresses, the official
X-T4 2.12 decoded FFLZ sections:

| Section | Load address | Match in ffboot |
|---|---:|---|
| sec0 | `0x01021000` | exact at `0x01021000` |
| sec1 | `0x01E0F000` | exact at `0x01E0F000` |
| sec2 | `0x03979000` | exact at `0x03979000` |
| sec3 | `0x001E0000` | exact at `0x001E0000` |

`ffinit.bin` embeds the ffboot identity in little-endian u32 fields:

| ffinit offset | value in v1.0 | meaning |
|---:|---:|---|
| `0x4784` | `0x0433D000` | ffboot byte length |
| `0x4788` | `0xA67E3D98` | CRC32 of ffboot (matches `zlib.crc32`) |
| `0x478C` | `0x04340000` | ffboot length rounded up to 64 KiB |

The normal loader computes the ffboot CRC and compares it with `[ffinit+0x4788]`; the
fastboot variant replaces that call with a load so the comparison always succeeds.
To use a modified ffboot with the normal loader, update the length/CRC fields; with the
fastboot loader the CRC check is skipped (updating the field is still harmless).

### Offline patcher

`tools/patch_ffboot.py` writes PT_LOAD file segments from an ELF32 ARM module into a
caller-supplied base ffboot and updates the CRC at `ffinit+0x4788` after checking that the
base ffinit's length/CRC/span fields match the base ffboot. It refuses non-ELF input,
mismatched bases and accidental overwrites of non-zero bytes (unless `--force`).

Tested against the Kailujiang v1.0 base + current `build/af3.elf` (2026-12-28):

- copied `.text` (`0x890000`, `0x3e30` bytes) into the zero gap in ffboot and verified the
  bytes match the ELF;
- ffinit changed only at `0x4788..0x478B` (new CRC32 `0x28c5b44d`);
- no camera use. See `docs/xt4/evidence/m2-ffboot-patch.txt`.

**Open placement issue:** `.bss` is provisionally at `0x4930000..0x4ABF195`, which is
**outside** the 70.5 MB ffboot image (`0x0000000..0x433D000`). The patcher warns that the
loader does not zero this BSS. `0x890000` code is inside a zero gap of the image (no
existing code overwritten), but runtime use of both ranges on X-T4 is still unverified.
Do not treat the generated pair as boot-ready.

## 2. Hook architecture in gfx100s-firmware v34

There are two distinct hook layers in the GFX100S adaptation, and the 26 `eye.json` sites
are not the whole AF layer:

1. **Diagnostic + eye-logic layer** (`assets/modules/eye.json` + `eye.bin`):
   - 23 of the 26 records are 8-byte `ldr pc,[pc,#-4]` trampolines to stubs
     `0x896000..0x897600`. Every one of those stubs saves all registers/APSR, passes an
     event number + saved register frame to `0x88AFE0` (the event/diagnostic dispatcher),
     restores everything, then executes displaced stock instructions and branches back.
     They are diagnostics/logging wrappers, not the AF scheduling logic.
   - 3 records are small in-place eye-logic patches:
     - `0x025A78C0`: `BL 0x025A75E8` → `BL 0x00899000` (`gfx_eye_resample`);
     - `0x025A797C`: `BL 0x025A5EF0` → `BL 0x0089939C` (`gfx_eye_select`);
     - `0x025A7A90`: `mov r3,#0x28` → `#0x24` (40 → 36 search windows).
   - Their X-T4 site addresses are mapped in `PORTING-CHECKLIST.md` §6
     (`0x024C8864`, `0x024C8920`, `0x024C8A34` for these three; the diagnostic sites are
     the remaining 23).
2. **Functional AF hook layer** (v25 `assets/v25/baseline-edits.json.gz` + v34
   `assets/v34/layout.json` edits):
   - The GFX100S baseline contains additional stock patch sites in the fdet/app regions and
     stub code at `0x894000..0x8941C0`, `0x894C00..0x894E40`, plus the dispatcher/eye
     logic. The stubs call targets in the GFX100S AF module region, consistent with
     `gfx_af3_native_accept`, `gfx_af3_native_filter`, `gfx_af3_native_prepare`,
     `gfx_af3_native_map_eye_descriptor`, `gfx_af3_native_complete` and
     `gfx_af3_native_timer_create` (a local GFX100S rebuild with a different Clang version
     places the literal targets inside the corresponding functions; treat the exact
     stub→symbol mapping as preliminary until rebuilt with the release toolchain).
   - v34 `layout.json` contains 31 relocations in the compiled AF code / injected stub
     regions and 29 edits (stub rewrites/stock instruction patches), e.g. edits at
     `0x894C00..0x894E00` and stock patches at `0x025B...`.
   - Therefore installing only the mapped `eye.json` sites is **not** enough for the AF
     port: the functional call sites/stubs (which call our `gfx_af3_native_*` and replace
     stock calls) still have to be ported to X-T4. That requires mapping the v25 baseline
     stock patch sites and rewriting the functional stubs with X-T4 target addresses and
     the matching displaced instructions.

### 2.1 Functional hook stock sites (GFX100S v34 → X-T4)

The final v34 functional hooks are trampolines at the following stock sites. The GFX100S
site, the final stub it reaches, and the mapped X-T4 site are:

| GFX100S stock site | GFX v34 stub | X-T4 stock site |
|---:|---:|---:|
| `0x025A9D54` | `0x894CC0` | `0x024CACF8` |
| `0x025B3B1C` | `0x894DC0` | `0x024D455C` |
| `0x025B3CFC` | `0x894C00` | `0x024D473C` |
| `0x025B3D64` | `0x894E00` | `0x024D47A4` |
| `0x025B3F1C` | `0x894D40` | `0x024D495C` |
| `0x025B48AC` | `0x894D80` | `0x024D52EC` |
| `0x025B4C14` | `0x894D00` | `0x024D5654` |
| `0x025B4F48` | `0x894C40` | `0x024D5990` |
| `0x025B4FC8` | `0x894C80` | `0x024D5A10` |

X-T4 sites were found by unique normalized instruction-window matches around the site
(the X-T4 counterparts are in sec1). The GFX stubs are tiny preserve-register/APSR wrappers
around a call to an AF-module function, followed by the displaced stock instructions and a
branch back. Mapping each stub to the exact `gfx_af3_native_*` symbol and rewriting the
stub/displaced instructions for X-T4 is the next implementation step.

There are also small 1–3-byte in-place branch patches in the v34 layout edits (for example
at `0x025B4850`, `0x025B4910`, `0x025B4AE4`, `0x025B4C88`, `0x025B4CB4`, `0x025B4D64`,
`0x025B0604`) which appear to redirect additional calls/branches to these or other stubs.
They are not resolved yet; decoding them requires the matching GFX100S 2.12/2.13 stock base
used by the baseline builder.

Some source notes that help the next step:

- The three small eye-logic patches are independent of the functional AF layer and can be
  ported first if a minimal eye-search-only build is wanted.
- The diagnostic wrappers (`0x896xxx` + dispatcher `0x88AFE0`) are optional for the first
  AF build; they exist for SD logging and snapshot observation. Our runtime compiles
  `trace()` to a no-op when `GFX_AF3_LOG_EMIT` is undefined.
- Our adapted module build without `GFX_AF3_FOURTH` is smaller (`0x3e30` text) than the
  GFX100S v34 layout (`0x4c00` slot), so any functional stub referencing a symbol should be
  resolved from our own `build/af3.elf` symbol table, not copied from GFX addresses.

## 3. Next steps

1. Resolve each functional v34 stub's AF function and displaced instructions, write the
   X-T4 stubs for the mapped sites above, and decode the remaining small branch patches.
2. Decide a verified BSS placement (inside/outside ffboot) and check with the X-T4 emulator
   (FujiMod) before any camera attempt.
3. Rebuild the image with `tools/patch_ffboot.py` only after hook stubs are installed; test
   boot in emulator/first on a sacrificial SD card, never write internal flash.
4. Detection model/threshold/YYUV calibration and logger runtime verification remain open
   from M1.
