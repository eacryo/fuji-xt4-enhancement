/* SPDX-License-Identifier: GPL-2.0-only
 * Early boot timing handoff from the q24+ ffinit decompression stage to the
 * SD logger.  The record lives at the start of the logger BSS, outside the
 * raw RAM image, and is read before gfx_sd_log_init clears that BSS.
 */
#ifndef XT4_BOOT_TIMING_H
#define XT4_BOOT_TIMING_H
#include <stdint.h>

#define XT4_BOOT_TIMING_ADDR 0x045F0000u
#define XT4_BOOT_TIMING_MAGIC 0x42544D31u /* '1MTB' little-endian */

/* u32 layout at XT4_BOOT_TIMING_ADDR:
 *   0 magic
 *   1 CNTFRQ (generic counter frequency, 0 if unavailable)
 *   2..3 t_boot_entry (generic counter, 64-bit)
 *   4..5 t_stage_entry
 *   6..7 t_stage_end
 *   8 stage version (currently 2)
 */
#define XT4_BOOT_TIMING_VERSION 2u
#define XT4_LOG_BOOT_TIMING 0xFCu

#endif
