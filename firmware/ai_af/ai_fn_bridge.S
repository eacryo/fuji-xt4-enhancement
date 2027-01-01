/* SPDX-License-Identifier: GPL-2.0-only
 * ARM bridge for the X-T4 "AE/AWB lock only" Fn handler.
 *
 * The stock ARM handler calls 0x01FAF9B8 with the key event.  Keep that call
 * unchanged, then on KEY_DOWN (event 0) call the Thumb runtime toggle.
 * This object is linked into the fixed .ai_text region, not a hot-swap slot.
 */
    .syntax unified
    .arm
    .section .text.ai_fn_bridge, "ax", %progbits
    .global gfx_ai_af_fn_bridge
    .type gfx_ai_af_fn_bridge, %function
gfx_ai_af_fn_bridge:
    push {r4, lr}
    mov r4, r0
    ldr r3, =0x01FAF9B8
    blx r3
    cmp r4, #0
    bne 1f
    ldr r3, =gfx_ai_af_toggle_mode
    blx r3
1:
    pop {r4, pc}
    .size gfx_ai_af_fn_bridge, .-gfx_ai_af_fn_bridge

    .ltorg
    .section .note.GNU-stack,"",%progbits
