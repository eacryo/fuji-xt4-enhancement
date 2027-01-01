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

/* X-T4's generic Fn/Q setting dispatcher receives a button number, calls
 * 0x0112442C to map it to the actual bound setting ID, and branches through
 * a 0..0x68 table.  This resolver replaces that call site.  For stock IDs it
 * calls the original mapper and returns the mapped value.  For our synthetic
 * IDs 0x69/0x6a it runs the shortcut and returns 0x42, whose jump-table slot
 * is the stock epilogue (mov r4,#0; return). */
#ifdef GFX_AI_AF_MENU
    .global gfx_ai_af_fn_resolve
    .type gfx_ai_af_fn_resolve, %function
gfx_ai_af_fn_resolve:
    push {r4, lr}
    ldr r3, =0x0112442C
    blx r3
    mov r4, r0
    cmp r0, #0x69
    beq 2f
    cmp r0, #0x6a
    beq 3f
    mov r0, r4
    pop {r4, pc}
2:
    ldr r3, =gfx_ai_af_shortcut_ai
    blx r3
    mov r0, #0x42              /* jump-table index 66 -> stock epilogue */
    pop {r4, pc}
3:
    ldr r3, =gfx_ai_af_shortcut_lut
    blx r3
    mov r0, #0x42
    pop {r4, pc}
    .size gfx_ai_af_fn_resolve, .-gfx_ai_af_fn_resolve

/* X-T4's generic value-conversion function at 0x01022F7C is used both by the
 * Q candidate editor (group 0x30A: candidate item_val -> config byte) and by
 * the Q grid assembler (group 9: config byte -> grid function ID).  The hook
 * replaces the inner BL at 0x01022F84, so the stock wrapper still builds and
 * drops its frame.  We only intercept our two private rows; every other call
 * tail-jumps to the real converter at 0x01121F5C.
 *
 * Table layout and call convention:
 *   r0 group, r1 input value, r2 input column (0 = row index),
 *   r3 output column (0 = row index, 1..4 = columns), result in r0.
 * Candidate table:  row index = item_val, column 1 = config byte.
 * Grid table:       row index = grid function ID, column 1 = config byte.
 * Stock successful conversions clear the error byte at 0x01786AAC, so our
 * successful rows do the same.
 */
    .global gfx_q_convert_resolve
    .type gfx_q_convert_resolve, %function
gfx_q_convert_resolve:
    push {r2, r3, r4, lr}
    movw r12, #0x84a
    cmp r0, r12
    bhi 8f
    ldr r4, =0x01700694
    ldr r4, [r4, r0, lsl #2]
    ldr r12, =0x014C4580
    cmp r4, r12
    beq 16f
    ldr r12, =0x014CED60
    cmp r4, r12
    beq 4f
    ldr r12, =0x014C8990
    cmp r4, r12
    beq 6f
    b 8f
4:  /* candidate item_val -> config byte */
    cmp r2, #0
    bne 5f
    cmp r3, #1
    bne 8f
    cmp r1, #0x02
    beq 10f
    cmp r1, #0x23
    beq 11f
    b 8f
5:  /* config byte -> candidate item_val (editor echo) */
    cmp r2, #1
    bne 8f
    cmp r3, #0
    bne 8f
    cmp r1, #0xFC
    moveq r0, #0x02
    beq 9f
    cmp r1, #0xFD
    moveq r0, #0x23
    beq 9f
    b 8f
6:  /* config byte -> grid function ID */
    cmp r2, #1
    bne 8f
    cmp r3, #0
    bne 8f
    cmp r1, #0xFC
    beq 12f
    cmp r1, #0xFD
    beq 13f
    b 8f
8:
    pop {r2, r3, r4, lr}
    ldr r12, =0x01121F5C
    bx r12
9:
    ldr r12, =0x01786AAC
    mov r2, #0
    strb r2, [r12]
    pop {r2, r3, r4, lr}
    bx lr
10:
    movw r0, #0xFC
    b 9b
11:
    movw r0, #0xFD
    b 9b
12:
    movw r0, #0x1CC
    b 9b
13:
    movw r0, #0x1D0
    b 9b
16: /* Fn assignment candidate item_val <-> stored binding ID.  The stock
     * Fn table ends at item 0x68; our two appended candidates use the
     * synthetic binding IDs 0x69/0x6A. */
    cmp r2, #0
    bne 17f
    cmp r3, #1
    bne 8b
    b 18f
17: cmp r2, #1
    bne 8b
    cmp r3, #0
    bne 8b
18: cmp r1, #0x69
    beq 19f
    cmp r1, #0x6a
    beq 20f
    b 8b
19: mov r0, #0x69
    b 9b
20: mov r0, #0x6a
    b 9b
    .size gfx_q_convert_resolve, .-gfx_q_convert_resolve
#endif

    .ltorg
    .section .note.GNU-stack,"",%progbits
