/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only Slot B probe payload for keyless activation research.
 *
 * Linked at 0x0452F000 and entered through a trampoline installed at the
 * normal Slot B probe (0x0452FF00).  It only reads RAM/CP15 state and writes
 * diagnostic log events; it does not send SGIs, change MMU state, touch
 * unknown MMIO or modify any file.  Returning 0xB00700DD (not 0x5A) makes the
 * hot-swap controller reject the probe commit and keep the active slot.
 */
#include <stdint.h>

typedef void (*gfx_log_emit_fn)(uint32_t, uint32_t, uint32_t, uint32_t,
                                uint32_t);
typedef void (*gfx_log_flush_fn)(void);

#define GFX_LOG_EMIT  ((gfx_log_emit_fn)0x00895A58u)
#define GFX_LOG_FLUSH ((gfx_log_flush_fn)0x00895B98u)

static inline uint32_t rd32(uint32_t address) {
    return *(volatile const uint32_t *)(uintptr_t)address;
}

__attribute__((noinline)) uint32_t keyless_diag_payload(void) {
    uint32_t ttbr0 = 0u;
    uint32_t ttbcr = 0u;
    __asm__ volatile("mrc p15, 0, %0, c2, c0, 0" : "=r"(ttbr0));
    __asm__ volatile("mrc p15, 0, %0, c2, c0, 2" : "=r"(ttbcr));

    GFX_LOG_EMIT(0xBCu,
                 rd32(0x00082C1Cu),  /* runtime Boot Reason */
                 rd32(0x00082C20u),  /* power settings valid */
                 rd32(0x00082C24u),
                 rd32(0x00082C28u));

    GFX_LOG_EMIT(0xBDu,
                 rd32(0x019828C0u),  /* four-core sync markers */
                 rd32(0x019828C4u),
                 rd32(0x019828C8u),
                 rd32(0x019828CCu));

    GFX_LOG_EMIT(0xBEu,
                 rd32(0x017893B0u),  /* SGI 12/13/14/15 handlers */
                 rd32(0x017893C4u),
                 rd32(0x017893D8u),
                 rd32(0x017893ECu));

    GFX_LOG_EMIT(0xBFu,
                 rd32(0x02D1620Cu),  /* runtime SRAM buffer pointers */
                 rd32(0x02D16210u),
                 rd32(0x0005B088u),  /* MMU init sync variable */
                 rd32(0x01A230A4u));

    uint32_t l1 = ttbr0 & 0xFFFFC000u;
    if (l1 == 0x0011C000u && (ttbcr & 0x80000007u) == 0u) {
        GFX_LOG_EMIT(0xC0u,
                     ttbr0,
                     ttbcr,
                     rd32(l1 + 0xFFFu * 4u),
                     rd32(l1 + 0x045u * 4u));
    } else {
        GFX_LOG_EMIT(0xC0u, ttbr0, ttbcr, 0u, 0u);
    }

    GFX_LOG_FLUSH();
    return 0xB00700DDu;
}
