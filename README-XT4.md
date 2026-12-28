# X-T4 2.12 port of the XP4 AF module (M1 offline build)

This branch is based on `xlxsui/fuji-xp4-face` and adapted for **FUJIFILM X-T4 v2.12**
using the address map in `docs/xt4/mappings.json`. It is **not** an installable image yet and
must not be flashed or copied to a camera.

## What changed

- Replaced GFX100S 2.13 function addresses with their X-T4 2.12 counterparts:
  timer create/delete, mutex get/put, fdet init, eye sin/cos, eye init/select/search,
  task submit, pool read, SDK conversion/read, timer close, scalar setter and geometry helper.
- Replaced fdet state/BSS addresses and the 13 context ranges using the fixed-offset
  mapping derived from aligned disassembly. Relative offsets in the mapped blocks are identical.
- `gfx_af3_native_area()` now reads the **X-T4** input-state field offsets
  (`0x59C`, `0x70`, `0x6A`, `0x9F`, `0xAD`, `0x9B`, `0x9C`, `0x9D`, `0x9E` — see source for
  the exact fields) and the X-T4 defaults table (`0x024D6A8C`), calling the X-T4 geometry helper.
- Mutex IDs used by the history switch changed from `0x91` / `0x97` to `0x8C` / `0x8F`.
- `trace()` becomes a compile-time no-op when `GFX_AF3_LOG_EMIT` is not defined, so the first
  build does not read unverified GFX100S high-address runtime buffers.
- Added the GFX100S SD diagnostic logger (`firmware/native_sd_diagnostic.c/.h`) with its file/task
  primitives mapped to X-T4. `gfx_sd_log_heap()` is stubbed until the X-T4 heap head/lock are
  mapped. The logger is compiled separately and is not yet linked or initialized.
- Added X-T4 config and provisional linker script:
  - `configs/xt4-2.12-runtime.json` enables `GFX_AF3_REARM` only.
    `GFX_AF3_FOURTH` and `GFX_AF3_LOG_EMIT` are intentionally not defined in this first build.
  - `configs/xt4-2.12.ld` keeps the GFX100S candidate placement (`0x890000` code,
    `0x4930000` BSS) **provisionally**; these locations are not verified on X-T4.

## Build (offline)

Requires an LLVM toolchain with ARM target and `ld.lld` (on macOS: `brew install llvm lld`).

```sh
sh build_arm.sh
./tools/run_checks.sh     # needs capstone + unicorn; uses /tmp/xt4-venv/bin/python if present
```

Current outputs (LLVM 23.1.8, Apple Silicon host):

- `build/af3.elf`: `.text` at `0x890000` size `0x3e30` (15,920 B), entry `gfx_af3_native_init` at
  `0x891928`; `.bss` at provisional `0x4930000` size `0x18f195` (~1.63 MB); no undefined symbols.
- `build/native_eye_flow.o`, `build/native_eye_window36.o`: mapped eye modules, compiled only.
- `build/native_sd_diagnostic.o`: mapped SD logger, compiled only (`.text` 2,769 B, `.bss` 34,960 B).

`tools/verify_elf.py` checks that no GFX100S address from `mappings.json` remains in the linked
AF3 ELF and that mapped function/data addresses are present. `tools/emulate_geometry.py` maps mock
X-T4 input/default/helper memory under Unicorn, executes the compiled `gfx_af3_native_area()`,
captures the 28-byte descriptor passed to the helper, and checks the expected field offsets and
the copied result. Both pass in `docs/xt4/evidence/m1-checks.log` (2026-12-28).

## Not yet done / not verified

- **Placement**: whether `0x890000` / `0x4930000` are safe executable/BSS ranges on X-T4.
- **Hook stubs and image builder**: the 26 GFX100S eye-module hook sites are mapped in
  `docs/xt4/PORTING-CHECKLIST.md` §6, but X-T4 trampolines, displaced instructions and an X-T4 FFLZ
  rebuild/packaging tool are not implemented. A full RAM image / SD cold-boot card is not built.
- **Runtime high addresses**: `GFX_EYE_RING/CURSOR/BEGIN/END` and `GFX_AF3_REQUEST_ID` at
  `0x0490xxxx` (needed for the fourth window) are unverified for X-T4 and currently disabled.
- **Calibration**: detection model/thresholds and the 640×480 YYUV input plane still come from the
  GFX100S adaptation in `native_xp4_170.c` and `configs/`. They must be extracted/re-tuned for X-T4.
- **Logger runtime**: file/volume/task API semantics, task ID 201 availability, and logger init
  integration remain to be verified; the logger object has not been linked into the image.
- **No hardware testing** has been done. Keep using SD-card cold boot only (no internal flash)
  if this reaches hardware; pull card/battery to recover from a RAM-only failure.

## License / sources

Derived from GPL-2.0-only `fuji-xp4-face` (see `LICENSE`, `UPSTREAM.md`) and GPL-2.0-only
`gfx100s-firmware` (`src/eye_search/native_sd_diagnostic.*`). X-T4 port changes: 2026-12-28.
