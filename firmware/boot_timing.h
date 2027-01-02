/* SPDX-License-Identifier: GPL-2.0-only
 * Early boot timing handoff from the ffinit timing entry/decompression stage
 * to the AI adapter.  The record lives in the reserved AI region just above
 * the AI BSS, so application startup does not overwrite it.
 */
#ifndef XT4_BOOT_TIMING_H
#define XT4_BOOT_TIMING_H
#include <stdint.h>

#define XT4_BOOT_TIMING_ADDR 0x0455B000u
#define XT4_BOOT_TIMING_MAGIC 0x42544D31u /* '1MTB' little-endian */

/* u32 layout at XT4_BOOT_TIMING_ADDR:
 *   0 magic
 *   1 PMU marker (XT4_BOOT_TIMING_PMU_MARKER)
 *   2 t_boot_entry (PMCCNTR, 64-cycle units while PMCR.D=1)
 *   3 t_stage_entry
 *   4 t_stage_end
 *   5 stage version (currently 4)
 *   6 PMCR observed at stage entry
 *   7 PMCR observed at stage end
 *   8 PMCR read back right after timing-entry setup
 *   9 PMCNTENSET read back right after timing-entry setup
 *  10 value at the RTOS tick variable 0x0005BB64 when stage ends
 *
 * CNTFRQ/CNTPCT (CP15 c14) read as zero on the X-T4, so the q27 probe uses
 * the Cortex-A7 PMU cycle counter with the /64 clock divider.  Stock ffinit
 * contains PMU setup/read helpers (0xFFF14350/0xFFF14364); real-camera
 * confirmation of this PMU path is pending.  All recorded values have the same divisor; the
 * adapter emits a second FE event carrying (cycle_delta, RTOS_tick_delta)
 * so the host can convert cycles to seconds without assuming CPU frequency.
 */
#define XT4_BOOT_TIMING_VERSION 4u
#define XT4_BOOT_TIMING_PMU_MARKER 0x504D5531u /* 'PMU1' little-endian */
#define XT4_LOG_BOOT_TIMING 0xFCu
#define XT4_LOG_BOOT_TIMING_CAL 0xFEu

#endif
