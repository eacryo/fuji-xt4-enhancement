/* SPDX-License-Identifier: GPL-2.0-only */
/* Shared one-file-at-a-time gate for our own SD card users (the optional SD
 * logger and the Phase 1 LUT loader).  States:
 *   0 free, 1 held by one of our modules, 2 poisoned.
 * A module that cannot confirm that its file was closed sets POISONED instead
 * of releasing; both modules then stop opening further files until reboot, so
 * an unknown still-open handle is never compounded by another one.
 *
 * The word lives in the LUT module's guard segment at 0x00897F78
 * (configs/xt4-2.12-lut.ld declares it as .bss.cardlock NOLOAD so the builder
 * checks zero base bytes and overlap).  It does not coordinate with stock
 * itself: at most one of our files is open so stock keeps its second handle. */
#ifndef GFX_CARD_LOCK_H
#define GFX_CARD_LOCK_H
#include <stdint.h>

#define GFX_CARD_LOCK_ADDR 0x00897F78u

static inline int gfx_card_lock_try(void) {
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)GFX_CARD_LOCK_ADDR;
    uint32_t expected = 0u;
    if (__atomic_compare_exchange_n(lock, &expected, 1u, 0,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return 1;
    return __atomic_load_n(lock, __ATOMIC_ACQUIRE) == 2u ? -1 : 0;
}

/* Releases held -> free.  Never clears POISONED. */
static inline void gfx_card_lock_release(void) {
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)GFX_CARD_LOCK_ADDR;
    uint32_t expected = 1u;
    (void)__atomic_compare_exchange_n(lock, &expected, 0u, 0,
                                      __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
}

static inline int gfx_card_lock_poisoned(void) {
    return __atomic_load_n((volatile uint32_t *)(uintptr_t)GFX_CARD_LOCK_ADDR,
                           __ATOMIC_ACQUIRE) == 2u;
}

/* File state unknown: stop all further file opens from both modules. */
static inline void gfx_card_lock_poison(void) {
    __atomic_store_n((volatile uint32_t *)(uintptr_t)GFX_CARD_LOCK_ADDR,
                     2u, __ATOMIC_RELEASE);
}
#endif
