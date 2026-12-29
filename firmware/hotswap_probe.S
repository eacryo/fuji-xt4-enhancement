/* SPDX-License-Identifier: GPL-2.0-only
 * Tiny Slot B execution probe copied into the hot-swap container.
 * The fixed address is declared in hotswap_layout.h.  Returning 0x5A proves
 * that instruction fetch from the Slot B section is permitted after the
 * controller clears XN in the X-T4 page table.
 */
 .syntax unified
 .arm
 .section .slot_probe, "ax", %progbits
 .global gfx_hotswap_slot_probe
 .type gfx_hotswap_slot_probe, %function
gfx_hotswap_slot_probe:
    mov r0, #0x5A
    bx lr
