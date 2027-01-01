/* SPDX-License-Identifier: GPL-2.0-only
 * Shared layout for the X-T4 2.12 SD-triggered A/B RAM hot-swap prototype.
 *
 * The trampoline table and the control module are part of the cold-boot
 * ffboot image.  Slot A is the existing set of fixed-address modules in the
 * ffboot image; Slot B is a contiguous relocation at 0x04510000 in the RAM
 * range above ffboot that the stock emulator left untouched.  The image
 * builder and the container packer must agree with these constants.
 */
#ifndef GFX_HOTSWAP_LAYOUT_H
#define GFX_HOTSWAP_LAYOUT_H
#include <stdint.h>

#define GFX_HOTSWAP_TRAMP_BASE      0x0089B000u
#define GFX_HOTSWAP_TRAMP_COUNT     256u
#define GFX_HOTSWAP_TRAMP_BYTES     (GFX_HOTSWAP_TRAMP_COUNT * 8u)
#define GFX_HOTSWAP_INIT_ADDR       0x0089C008u

#define GFX_HOTSWAP_SLOT_COUNT      2u
#define GFX_HOTSWAP_SLOT_A          0u
#define GFX_HOTSWAP_SLOT_B          1u
#define GFX_HOTSWAP_SLOT_B_BASE     0x04510000u
#define GFX_HOTSWAP_SLOT_B_CAP      0x00020000u
#define GFX_HOTSWAP_SLOT_PROBE_ADDR 0x0452FF00u
#define GFX_HOTSWAP_SLOT_PROBE_VALUE 0x5Au

#define GFX_HOTSWAP_ABI_VERSION_DEFAULT 2u
#ifndef GFX_HOTSWAP_ABI_VERSION
#define GFX_HOTSWAP_ABI_VERSION GFX_HOTSWAP_ABI_VERSION_DEFAULT
#endif

/* Explicit controller declaration checked by the offline image builder.
 * Default non-AI controllers keep ABI 2 and do not emit this marker. */
#define GFX_HOTSWAP_COMPAT_MAGIC      0x31435348u /* 'HSC1' */
#define GFX_HOTSWAP_COMPAT_VERSION    1u
#define GFX_HOTSWAP_FEATURE_AI_READONLY 1u
#define GFX_HOTSWAP_FEATURE_AI_MENU     2u

#define GFX_HOTSWAP_MAGIC           0x31485458u /* 'XTH1' */
#define GFX_HOTSWAP_FORMAT_VERSION  1u
#define GFX_HOTSWAP_HEADER_SIZE     4096u
#define GFX_HOTSWAP_STRUCT_SIZE     2232u
#define GFX_HOTSWAP_MAX_SEGMENTS    4u
#define GFX_HOTSWAP_DISPATCH_WORDS  256u
#define GFX_HOTSWAP_DISPATCH_USED   17u
#define GFX_HOTSWAP_FILE_PATH       "A:\\HOTSWAP.BIN"

#endif
