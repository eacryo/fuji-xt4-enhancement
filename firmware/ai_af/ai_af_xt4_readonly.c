/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 read-only AI AF diagnostic adapter.
 *
 * Reads the current 640x480 YYUV frame from the stock AF3 prepare request,
 * runs the imported all-integer FaceHeadDet-V4 / EyeHead-V4 models on a
 * throttled subset of frames, and writes compact result events to AF*.LOG.
 * It does not modify the request, face pool, descriptors or lens state.
 */
#include "ai_models.h"
#include "boot_timing.h"
#ifdef GFX_AI_AF_MENU
#include "ai_af_menu.h"
#include "lut_menu_shared.h"

/* Fixed AF/MF SETTING extension arrays live outside the runtime AI BSS clear
 * range.  Mark them as absolute OBJECT symbols so the image builder can
 * redirect the stock MenuTable only when this AI object is present. */
__asm__(
    ".globl g_afmf_entries\n"
    ".type g_afmf_entries, %object\n"
    ".set g_afmf_entries, 0x045DF100\n"
    ".globl g_afmf_props\n"
    ".type g_afmf_props, %object\n"
    ".set g_afmf_props, 0x045DF1A0\n"
    ".globl g_fnchoice_entries\n"
    ".type g_fnchoice_entries, %object\n"
    ".set g_fnchoice_entries, 0x045D0000\n"
    ".globl g_fnchoice_props\n"
    ".type g_fnchoice_props, %object\n"
    ".set g_fnchoice_props, 0x045D0240\n"
    ".globl g_quick_entries\n"
    ".type g_quick_entries, %object\n"
    ".set g_quick_entries, 0x045D1000\n"
    ".globl g_quick_props\n"
    ".type g_quick_props, %object\n"
    ".set g_quick_props, 0x045D1120\n"
    ".globl g_qfunc_entries\n"
    ".type g_qfunc_entries, %object\n"
    ".set g_qfunc_entries, 0x045D2000\n"
    ".globl g_qfunc_props\n"
    ".type g_qfunc_props, %object\n"
    ".set g_qfunc_props, 0x045D2200\n"
    ".globl g_vquick_entries\n"
    ".type g_vquick_entries, %object\n"
    ".set g_vquick_entries, 0x045D4400\n"
    ".globl g_vquick_props\n"
    ".type g_vquick_props, %object\n"
    ".set g_vquick_props, 0x045D4500\n"
);
#endif

#ifndef GFX_AF3_LOG_EMIT
#error "read-only AI AF adapter requires the logging AF build"
#endif

#define AI_LOG_EMIT ((void (*)(u32, u32, u32, u32, u32))GFX_AF3_LOG_EMIT)

static AiDetV4 g_ro_dets[AI_MAX_DETS];
static AiEyeHeadRes g_ro_eye;
static u32 g_ro_calls;
static u8 g_ai_boot_timing_logged;
static u8 g_ai_boot_pmu_cal_pending;
static u8 g_ai_boot_pmu_cal_logged;
static u32 g_ai_boot_pmu_first_cycle;
static u32 g_ai_boot_pmu_first_tick;

static u32 ai_timing_pmu_cycles(void) {
    u32 value;
    __asm__ volatile("mrc p15, 0, %0, c9, c13, 0" : "=r"(value));
    return value;
}

static u32 ai_timing_pmu_control(void) {
    u32 value;
    __asm__ volatile("mrc p15, 0, %0, c9, c12, 0" : "=r"(value));
    return value;
}

static u32 ai_timing_rtos_tick(void) {
    u32 tick = 0;
    ((void (*)(u32 *, u32 *))0x0127EC30u)(&tick, 0);
    return tick;
}

/* The ffinit timing entry/decompression stage leaves its PMU-cycle timing
 * record in the reserved AI region.  Emit it once with the first AF request,
 * after the logger task is active, without shifting any fixed logger symbol
 * address.  The FC payload is marker/read/decode/post in PMCCNTR units (/64);
 * a later FE event provides (cycle_delta, RTOS_tick_delta) for calibration. */
static void ai_log_boot_timing_once(void) {
    if (g_ai_boot_timing_logged) return;
    g_ai_boot_timing_logged = 1u;
    volatile u32 *bt = (volatile u32 *)(uintptr_t)XT4_BOOT_TIMING_ADDR;
    if (bt[0] != XT4_BOOT_TIMING_MAGIC) {
        if (bt[0] || bt[1])
            AI_LOG_EMIT(0xFDu, XT4_BOOT_TIMING_ADDR, bt[0], bt[1], bt[2]);
        return;
    }
    if (bt[1] != XT4_BOOT_TIMING_PMU_MARKER ||
        bt[5] < XT4_BOOT_TIMING_VERSION) {
        AI_LOG_EMIT(0xFBu, XT4_BOOT_TIMING_ADDR, bt[1], bt[5], bt[6]);
        return;
    }
    u32 start = bt[2];
    u32 stage = bt[3];
    u32 end = bt[4];
    u32 ai_pmcr = ai_timing_pmu_control();
    u32 now = ai_timing_pmu_cycles();
    u32 tick = ai_timing_rtos_tick();
    AI_LOG_EMIT(0xFAu, bt[8], bt[6], bt[7], ai_pmcr);
    AI_LOG_EMIT(0xFBu, bt[10], tick, end, now);
    if ((ai_pmcr & 0x9u) != 0x9u) {
        /* Enable the PMU for the FE calibration if application startup reset
         * it.  Re-enable without resetting P/C, then take a fresh first
         * cycle so FE always measures a valid interval. */
        __asm__ volatile(
            "mov r0, #9\n"
            "mcr p15, 0, r0, c9, c12, 0\n"
            "mov r0, #0x80000000\n"
            "mcr p15, 0, r0, c9, c12, 1\n"
            ::: "r0", "memory"
        );
    }
    g_ai_boot_pmu_first_cycle = ai_timing_pmu_cycles();
    g_ai_boot_pmu_first_tick = tick;
    g_ai_boot_pmu_cal_pending = 1u;
    AI_LOG_EMIT(XT4_LOG_BOOT_TIMING, XT4_BOOT_TIMING_PMU_MARKER,
                stage - start, end - stage, now - end);
}

static void ai_log_boot_timing_calibrate(void) {
    if (!g_ai_boot_pmu_cal_pending || g_ai_boot_pmu_cal_logged) return;
    u32 tick = ai_timing_rtos_tick();
    u32 tick_delta = tick - g_ai_boot_pmu_first_tick;
    if (tick_delta < 50u) return;
    u32 cycles = ai_timing_pmu_cycles();
    u32 cycle_delta = cycles - g_ai_boot_pmu_first_cycle;
    g_ai_boot_pmu_cal_logged = 1u;
    AI_LOG_EMIT(XT4_LOG_BOOT_TIMING_CAL, cycle_delta, tick_delta,
                ai_timing_pmu_control(), cycles);
}

static u32 g_ro_seq;
#if defined(GFX_AI_AF_INJECT_POOL) || defined(GFX_AI_AF_INJECT_EYE) || \
    defined(GFX_AI_AF_TRACKER)
static i16 g_ai_cx, g_ai_cy, g_ai_h;
#endif
#ifdef GFX_AI_AF_INJECT_POOL
static u32 g_ai_req;
static u8 g_ai_valid;
#ifdef GFX_AI_AF_TRACKER
/* Last injected size class and anchor.  Keeping the class across the 1-pixel
 * height quantization boundary prevents 102/128-px seed chatter while the
 * same face is stable.  A large center jump starts a fresh class. */
static u8 g_ai_pool_k, g_ai_pool_k_valid;
static i16 g_ai_pool_k_cx, g_ai_pool_k_cy;
#endif
#endif
#ifdef GFX_AI_AF_INJECT_EYE
static u32 g_ai_eye_req;
static u8 g_ai_eye_valid;
#endif
#if defined(GFX_AI_AF_INJECT_EYE) || defined(GFX_AI_AF_TRACKER)
static u32 g_ai_current_req;
#endif
#ifdef GFX_AI_AF_TRACKER
static u8 g_ai_active;
static u8 g_ai_suspended;
static u8 g_ai_gate_state;
static i16 g_ai_logged_anchor_x, g_ai_logged_anchor_y;
#endif
static u8 g_ai_mode_seen;
extern volatile u8 g_ai_af_mode;

u32 gfx_ai_af_set_mode(u32 next) {
    if (next > 2u) return g_ai_af_mode;
    u8 old = g_ai_af_mode;
    if (old == (u8)next) return g_ai_af_mode;
    g_ai_af_mode = (u8)next;
    g_ai_mode_seen = old; /* force the next prepare to invalidate samples */
#if defined(GFX_AI_AF_INJECT_POOL) && defined(GFX_AI_AF_TRACKER)
    g_ai_pool_k_valid = 0u;
#endif
#ifdef GFX_AI_AF_INJECT_POOL
    g_ai_valid = 0u;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
    g_ai_eye_valid = 0u;
#endif
    AI_LOG_EMIT(0xF3u, next, old, 0u, 0u);
    return g_ai_af_mode;
}

u32 gfx_ai_af_toggle_mode(void) {
    u8 old = g_ai_af_mode;
    u8 next = (u8)(old == 0u ? 1u : old == 1u ? 2u : 0u);
    return gfx_ai_af_set_mode(next);
}

#ifdef GFX_AI_AF_MENU
static void ai_lut_qprops_sync(void);

u32 gfx_ai_af_menu_get_hook(u32 group, u32 *out) {
    if (group == XT4_AI_Q_LUT_FILE_GRP) {
        ai_lut_qprops_sync();
        return 0u;
    }
    if (group != XT4_AI_MODE_GRP) return 0u;
    if (out) *out = g_ai_af_mode;
    return 1u;
}

static const char k_ai_menu_row[] = "AI AF MODE";
static const char k_ai_menu_human[] = "HUMAN";
static const char k_ai_menu_cat[] = "CAT & DOG";
static const char k_ai_menu_off[] = "OFF";
static const char k_ai_shortcut_ai[] = "AI AF MODE";
static const char k_ai_shortcut_lut[] = "LUT SELECT";

static void ai_menu_zero(void *dst, u32 len) {
    volatile u8 *p = (volatile u8 *)dst;
    while (len-- != 0u) *p++ = 0u;
}

static void ai_menu_build_table(AiMenuTable *t, u16 root, u32 parent, u16 group,
                                u32 tid, AiMenuEntry *e, AiMenuProps *p) {
    const char *labels[3] = { k_ai_menu_human, k_ai_menu_cat, k_ai_menu_off };
    ai_menu_zero(t, sizeof(*t));
    t->root_tbl_id = root;
    t->menu_type = 0u;
    t->disp_grp = group;
    t->items_per_page = 8u;
    t->flags = 0u;
    t->parent = parent;
    t->entries = (u32)(uintptr_t)e;
    t->props48 = (u32)(uintptr_t)p;
    t->tbl_id = tid;
    for (u32 i = 0u; i < 3u; ++i) {
        e[i].item_val = i;
        e[i].sub_tbl = 0u;
        ai_menu_zero(&p[i], sizeof(p[i]));
        p[i].w[1] = (u32)(uintptr_t)labels[i];
        p[i].w[2] = (u32)(uintptr_t)labels[i];
    }
    e[3].item_val = 0x7FFFFFFEu;
    e[3].sub_tbl = 0u;
    for (u32 w = 0u; w < 12u; ++w) p[3].w[w] = 0xFFFFFFFFu;
}

/* Dedicated Q-grid subtable for AI AF MODE.  The stock Q subtables use
 * root_tbl_id=3, menu_type=1 and items_per_page=5.  The Q title renderer
 * accepts a plain string pointer in w[0] (its generic string drawing path),
 * and reads the current-value 80x48 icon from w[4].  The current item is
 * obtained through the normal group-0x7DE commit/get hooks. */
static void ai_menu_build_qtable(AiMenuTable *t, AiMenuEntry *e, AiMenuProps *p) {
    static const char *const labels[3] = {
        k_ai_menu_human, k_ai_menu_cat, k_ai_menu_off,
    };
    static const u32 icons[3] = {
        0xFF000894u, 0xFF000895u, 0xFF000896u,
    };
    ai_menu_zero(t, sizeof(*t));
    t->root_tbl_id = 3u;
    t->menu_type = 1u;
    t->disp_grp = XT4_AI_MODE_GRP;
    t->items_per_page = 5u;
    t->flags = 0u;
    t->parent = XT4_AI_QREG_TABLE_ADDR;
    t->entries = (u32)(uintptr_t)e;
    t->props48 = (u32)(uintptr_t)p;
    t->tbl_id = XT4_AI_MODE_TID;
    for (u32 i = 0u; i < 3u; ++i) {
        e[i].item_val = i;
        e[i].sub_tbl = 0u;
        ai_menu_zero(&p[i], sizeof(p[i]));
        p[i].w[0] = (u32)(uintptr_t)k_ai_shortcut_ai;
        p[i].w[1] = (u32)(uintptr_t)labels[i];
        p[i].w[2] = (u32)(uintptr_t)labels[i];
        p[i].w[4] = icons[i];
    }
    e[3].item_val = 0x7FFFFFFEu;
    e[3].sub_tbl = 0u;
    for (u32 w = 0u; w < 12u; ++w) p[3].w[w] = 0xFFFFFFFFu;
}

static void ai_menu_dcache_clean(void *addr, u32 len) {
    uintptr_t line = (uintptr_t)addr & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)addr + (uintptr_t)(len - 1u);
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"((u32)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

static void ai_menu_dcache_clean_inv(void *addr, u32 len) {
    uintptr_t line = (uintptr_t)addr & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)addr + (uintptr_t)(len - 1u);
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" :: "r"((u32)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

static void ai_lut_qprops_fallback(AiMenuProps *q) {
    ai_menu_zero(q, sizeof(*q));
    q->w[0] = (u32)(uintptr_t)k_ai_shortcut_lut;
    q->w[1] = (u32)(uintptr_t)k_ai_shortcut_lut;
    q->w[2] = (u32)(uintptr_t)k_ai_shortcut_lut;
    q->w[4] = XT4_LUT_QMENU_ICON;
}

static void ai_lut_qprops_set_row(AiMenuProps *q,
                                  const volatile AiMenuProps *file_props,
                                  u32 row) {
    ai_menu_zero(q, sizeof(*q));
    q->w[0] = (u32)(uintptr_t)k_ai_shortcut_lut;
    q->w[1] = file_props[row].w[1];
    q->w[2] = file_props[row].w[2];
    q->w[4] = XT4_LUT_QMENU_ICON;
}

static u32 ai_shared_lock(void) {
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    u32 flags;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid if\n\t"
                     : "=r"(flags) :: "memory");
    while (__atomic_exchange_n(&ms->menu_lock, 1u, __ATOMIC_ACQUIRE)) { }
    return flags;
}

static void ai_shared_unlock(u32 flags) {
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    __atomic_store_n(&ms->menu_lock, 0u, __ATOMIC_RELEASE);
    __asm__ volatile("msr cpsr_c, %0\n\t" :: "r"(flags) : "memory");
}

/* Keep the Q-side LUT property array in sync with the live file table.
 * Called from the menu get path before the Q grid reads this slot.  The
 * shared lock serializes the snapshot with the controller/LUT publication. */
static void ai_lut_qprops_sync(void) {
    AiShortcutState *sc = (AiShortcutState *)(uintptr_t)XT4_AI_SHORTCUT_STATE_ADDR;
    u32 ft = sc->reserved[0];
    if (!ft) return;
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    u32 flags = ai_shared_lock();
    ai_menu_dcache_clean_inv((void *)ms, sizeof(*ms));
    if (ms->magic != XT4_LUT_MENU_MAGIC) {
        ai_shared_unlock(flags);
        return;
    }
    u32 count = ms->file_count;
    u32 generation = ms->generation;
    if (sc->reserved[1] == generation && sc->reserved[2] == count) {
        ai_shared_unlock(flags);
        return;
    }

    const volatile AiMenuTable *ftbl =
        (const volatile AiMenuTable *)(uintptr_t)ft;
    const volatile AiMenuProps *fprops =
        (const volatile AiMenuProps *)(uintptr_t)ftbl->props48;
    AiMenuProps *qprops = (AiMenuProps *)(uintptr_t)XT4_LUT_QMENU_PROPS_ADDR;
    u32 rows = count;
    if (rows == 0u) rows = 1u;
    if (rows > 64u) rows = 64u;
    for (u32 i = 0u; i < rows; ++i)
        ai_lut_qprops_set_row(&qprops[i], fprops, i);
    for (u32 i = rows; i < XT4_LUT_MAX_FILES; ++i)
        ai_lut_qprops_fallback(&qprops[i]);
    ai_menu_dcache_clean(qprops, XT4_LUT_MAX_FILES * sizeof(qprops[0]));
    sc->reserved[1] = generation;
    sc->reserved[2] = count;
    ai_shared_unlock(flags);
}

static void ai_menu_copy_rows(AiMenuEntry *de, AiMenuProps *dp,
                              const volatile AiMenuEntry *se,
                              const volatile AiMenuProps *sp, u32 rows) {
    for (u32 i = 0u; i < rows; ++i) {
        de[i].item_val = se[i].item_val;
        de[i].sub_tbl = se[i].sub_tbl;
        for (u32 w = 0u; w < 12u; ++w) dp[i].w[w] = sp[i].w[w];
    }
}

static void ai_menu_set_sentinel(AiMenuEntry *e, AiMenuProps *p, u32 index) {
    e[index].item_val = 0x7FFFFFFEu;
    e[index].sub_tbl = 0u;
    for (u32 w = 0u; w < 12u; ++w) p[index].w[w] = 0xFFFFFFFFu;
}

void gfx_ai_af_menu_install(void *lut_info) {
    u32 lut_commit_cb = 0u;
    u32 lut_file_table = 0u;
    if (lut_info) {
        const volatile u32 *info = (const volatile u32 *)lut_info;
        lut_commit_cb = info[0];
        lut_file_table = info[1];
    }
    AiMenuBlock *blk = (AiMenuBlock *)(uintptr_t)XT4_AI_MENU_BLOCK_ADDR;
    AiMenuEntry *e = (AiMenuEntry *)(uintptr_t)XT4_AFMF_ENTRIES_ADDR;
    AiMenuProps *p = (AiMenuProps *)(uintptr_t)XT4_AFMF_PROPS_ADDR;
    const volatile AiMenuEntry *se =
        (const volatile AiMenuEntry *)(uintptr_t)XT4_AFMF_STOCK_ENTRIES;
    const volatile AiMenuProps *sp =
        (const volatile AiMenuProps *)(uintptr_t)XT4_AFMF_STOCK_PROPS;
    ai_menu_zero(blk, sizeof(*blk));
    ai_menu_build_table(&blk->table, XT4_AFMF_ROOT_TBL_ID, XT4_AFMF_TABLE,
                        XT4_AI_MODE_GRP, XT4_AI_MODE_TID,
                        blk->entries, blk->props);
    for (u32 i = 0u; i < XT4_AFMF_STOCK_ROWS; ++i) {
        e[i + 1u].item_val = se[i].item_val;
        e[i + 1u].sub_tbl = se[i].sub_tbl;
        for (u32 w = 0u; w < 12u; ++w) p[i + 1u].w[w] = sp[i].w[w];
    }
    e[0].item_val = XT4_AI_ROW_MODE;
    e[0].sub_tbl = (u32)(uintptr_t)&blk->table;
    ai_menu_zero(&p[0], sizeof(p[0]));
    p[0].w[0] = XT4_AFMF_HEADER_MSG;
    p[0].w[1] = (u32)(uintptr_t)k_ai_menu_row;
    e[XT4_AFMF_ENTRY_COUNT - 1u].item_val = 0x7FFFFFFEu;
    e[XT4_AFMF_ENTRY_COUNT - 1u].sub_tbl = 0u;
    for (u32 w = 0u; w < 12u; ++w)
        p[XT4_AFMF_ENTRY_COUNT - 1u].w[w] = 0xFFFFFFFFu;
    ai_menu_dcache_clean(blk, sizeof(*blk));
    ai_menu_dcache_clean(e, XT4_AFMF_ENTRY_COUNT * sizeof(*e));
    ai_menu_dcache_clean(p, XT4_AFMF_ENTRY_COUNT * sizeof(*p));

    /* Append our two shortcuts to both the Fn function list and the quick-menu
     * item list.  The stock rows are copied byte-for-byte; only the list tails
     * and their existing table headers are redirected. */
    AiMenuEntry *fe = (AiMenuEntry *)(uintptr_t)XT4_FNCHOICE_ENTRIES_ADDR;
    AiMenuProps *fp = (AiMenuProps *)(uintptr_t)XT4_FNCHOICE_PROPS_ADDR;
    const volatile AiMenuEntry *fse =
        (const volatile AiMenuEntry *)(uintptr_t)XT4_FNCHOICE_STOCK_ENTRIES;
    const volatile AiMenuProps *fsp =
        (const volatile AiMenuProps *)(uintptr_t)XT4_FNCHOICE_STOCK_PROPS;
    ai_menu_copy_rows(fe, fp, fse, fsp, XT4_FNCHOICE_STOCK_ROWS);
    fe[XT4_FNCHOICE_STOCK_ROWS].item_val = XT4_AI_SHORTCUT_AI;
    fe[XT4_FNCHOICE_STOCK_ROWS].sub_tbl = 0u;
    ai_menu_zero(&fp[XT4_FNCHOICE_STOCK_ROWS], sizeof(fp[0]));
    fp[XT4_FNCHOICE_STOCK_ROWS].w[2] = (u32)(uintptr_t)k_ai_shortcut_ai;
    fe[XT4_FNCHOICE_STOCK_ROWS + 1u].item_val = XT4_AI_SHORTCUT_LUT;
    fe[XT4_FNCHOICE_STOCK_ROWS + 1u].sub_tbl = 0u;
    ai_menu_zero(&fp[XT4_FNCHOICE_STOCK_ROWS + 1u], sizeof(fp[0]));
    fp[XT4_FNCHOICE_STOCK_ROWS + 1u].w[2] = (u32)(uintptr_t)k_ai_shortcut_lut;
    ai_menu_set_sentinel(fe, fp, XT4_FNCHOICE_ENTRY_COUNT - 1u);
    ai_menu_dcache_clean(fe, XT4_FNCHOICE_ENTRY_COUNT * sizeof(*fe));
    ai_menu_dcache_clean(fp, XT4_FNCHOICE_ENTRY_COUNT * sizeof(*fp));

    AiMenuEntry *qe = (AiMenuEntry *)(uintptr_t)XT4_QUICK_ENTRIES_ADDR;
    AiMenuProps *qp = (AiMenuProps *)(uintptr_t)XT4_QUICK_PROPS_ADDR;
    const volatile AiMenuEntry *qse =
        (const volatile AiMenuEntry *)(uintptr_t)XT4_QUICK_STOCK_ENTRIES;
    const volatile AiMenuProps *qsp =
        (const volatile AiMenuProps *)(uintptr_t)XT4_QUICK_STOCK_PROPS;
    ai_menu_copy_rows(qe, qp, qse, qsp, XT4_QUICK_NONE_ROW);
    qe[XT4_QUICK_NONE_ROW].item_val = XT4_AI_QCAND_AI;
    qe[XT4_QUICK_NONE_ROW].sub_tbl = 0u;
    ai_menu_zero(&qp[XT4_QUICK_NONE_ROW], sizeof(qp[0]));
    qp[XT4_QUICK_NONE_ROW].w[0] = 0x848u;
    qp[XT4_QUICK_NONE_ROW].w[2] = (u32)(uintptr_t)k_ai_shortcut_ai;
    qp[XT4_QUICK_NONE_ROW].w[4] = 0xFF000B18u;  /* stock AF-mode Q row icon */
    qe[XT4_QUICK_NONE_ROW + 1u].item_val = XT4_AI_QCAND_LUT;
    qe[XT4_QUICK_NONE_ROW + 1u].sub_tbl = 0u;
    ai_menu_zero(&qp[XT4_QUICK_NONE_ROW + 1u], sizeof(qp[0]));
    qp[XT4_QUICK_NONE_ROW + 1u].w[0] = 0x848u;
    qp[XT4_QUICK_NONE_ROW + 1u].w[2] =
        (u32)(uintptr_t)k_ai_shortcut_lut;
    qp[XT4_QUICK_NONE_ROW + 1u].w[4] = 0xFF000B09u;  /* stock film-sim Q icon */
    /* Keep stock "None" as the last selectable row. */
    ai_menu_copy_rows(&qe[XT4_QUICK_NONE_ROW + 2u],
                      &qp[XT4_QUICK_NONE_ROW + 2u],
                      &qse[XT4_QUICK_NONE_ROW],
                      &qsp[XT4_QUICK_NONE_ROW], 1u);
    ai_menu_set_sentinel(qe, qp, XT4_QUICK_ENTRY_COUNT - 1u);
    ai_menu_dcache_clean(qe, XT4_QUICK_ENTRY_COUNT * sizeof(*qe));
    ai_menu_dcache_clean(qp, XT4_QUICK_ENTRY_COUNT * sizeof(*qp));

    /* Video mode uses a separate 26-row Q candidate list.  Extend it
     * independently so the same two shortcuts are available there without
     * disturbing the still-mode editor. */
    AiMenuEntry *vqe = (AiMenuEntry *)(uintptr_t)XT4_VIDEO_QUICK_ENTRIES_ADDR;
    AiMenuProps *vqp = (AiMenuProps *)(uintptr_t)XT4_VIDEO_QUICK_PROPS_ADDR;
    const volatile AiMenuEntry *vqse =
        (const volatile AiMenuEntry *)(uintptr_t)XT4_VIDEO_QUICK_STOCK_ENTRIES;
    const volatile AiMenuProps *vqsp =
        (const volatile AiMenuProps *)(uintptr_t)XT4_VIDEO_QUICK_STOCK_PROPS;
    ai_menu_copy_rows(vqe, vqp, vqse, vqsp, XT4_VIDEO_QUICK_NONE_ROW);
    vqe[XT4_VIDEO_QUICK_NONE_ROW].item_val = XT4_AI_QCAND_AI;
    vqe[XT4_VIDEO_QUICK_NONE_ROW].sub_tbl = 0u;
    ai_menu_zero(&vqp[XT4_VIDEO_QUICK_NONE_ROW], sizeof(vqp[0]));
    vqp[XT4_VIDEO_QUICK_NONE_ROW].w[0] = 0x848u;
    vqp[XT4_VIDEO_QUICK_NONE_ROW].w[2] =
        (u32)(uintptr_t)k_ai_shortcut_ai;
    vqp[XT4_VIDEO_QUICK_NONE_ROW].w[4] = 0xFF000B18u;
    vqe[XT4_VIDEO_QUICK_NONE_ROW + 1u].item_val = XT4_AI_QCAND_LUT;
    vqe[XT4_VIDEO_QUICK_NONE_ROW + 1u].sub_tbl = 0u;
    ai_menu_zero(&vqp[XT4_VIDEO_QUICK_NONE_ROW + 1u], sizeof(vqp[0]));
    vqp[XT4_VIDEO_QUICK_NONE_ROW + 1u].w[0] = 0x848u;
    vqp[XT4_VIDEO_QUICK_NONE_ROW + 1u].w[2] =
        (u32)(uintptr_t)k_ai_shortcut_lut;
    vqp[XT4_VIDEO_QUICK_NONE_ROW + 1u].w[4] = 0xFF000B09u;
    ai_menu_copy_rows(&vqe[XT4_VIDEO_QUICK_NONE_ROW + 2u],
                      &vqp[XT4_VIDEO_QUICK_NONE_ROW + 2u],
                      &vqse[XT4_VIDEO_QUICK_NONE_ROW],
                      &vqsp[XT4_VIDEO_QUICK_NONE_ROW], 1u);
    ai_menu_set_sentinel(vqe, vqp, XT4_VIDEO_QUICK_ENTRY_COUNT - 1u);
    ai_menu_dcache_clean(vqe, XT4_VIDEO_QUICK_ENTRY_COUNT * sizeof(*vqe));
    ai_menu_dcache_clean(vqp, XT4_VIDEO_QUICK_ENTRY_COUNT * sizeof(*vqp));

    /* Dedicated Q subtable for the AI three-state setting.  Its props use
     * the Q display layout (w[0] title message, w[4] current-value icon);
     * the menu text pointers remain as a fallback for shared renderers. */
    AiMenuBlock *qblk = (AiMenuBlock *)(uintptr_t)XT4_AI_QMENU_BLOCK_ADDR;
    ai_menu_zero(qblk, sizeof(*qblk));
    ai_menu_build_qtable(&qblk->table, qblk->entries, qblk->props);
    ai_menu_dcache_clean(qblk, sizeof(*qblk));

    /* Q proxy table for the LUT file list.  The LUT controller remains
     * unchanged: its static info block supplies the live file table pointer,
     * and we copy the stock root/group/entries/props behind a Q-compatible
     * static header.  The Q grid opens the normal LUT file list.
     *
     * Keep the proxy's entry count fixed at the maximum so the stock menu
     * row-count pass never caches a one-row table before the first scan
     * publishes the real files.  The live file count is enforced by the
     * 0x7DB predicate/gate hooks, and the labels are refreshed in sync. */
    AiMenuTable *lqt = (AiMenuTable *)(uintptr_t)XT4_LUT_QMENU_TABLE_ADDR;
    ai_menu_zero(lqt, sizeof(*lqt));
    if (lut_file_table) {
        const volatile AiMenuTable *ft =
            (const volatile AiMenuTable *)(uintptr_t)lut_file_table;
        lqt->root_tbl_id = 3u;
        lqt->menu_type = 1u;
        lqt->disp_grp = ft->disp_grp;
        lqt->items_per_page = 5u;
        lqt->flags = 0u;
        lqt->parent = XT4_AI_QREG_TABLE_ADDR;
        lqt->entries = XT4_LUT_QMENU_ENTRIES_ADDR;
        lqt->props48 = XT4_LUT_QMENU_PROPS_ADDR;
        lqt->tbl_id = XT4_LUT_QMENU_TBL_ID;
        {
            const volatile AiMenuProps *fprops =
                (const volatile AiMenuProps *)(uintptr_t)ft->props48;
            AiMenuProps *qprops =
                (AiMenuProps *)(uintptr_t)XT4_LUT_QMENU_PROPS_ADDR;
            for (u32 i = 0u; i < XT4_LUT_MAX_FILES; ++i)
                ai_lut_qprops_fallback(&qprops[i]);
            ai_lut_qprops_set_row(&qprops[0], fprops, 0u);
            for (u32 w = 0u; w < 12u; ++w)
                qprops[XT4_LUT_MAX_FILES].w[w] = 0xFFFFFFFFu;
            ai_menu_dcache_clean(qprops,
                                 (XT4_LUT_MAX_FILES + 1u) * sizeof(qprops[0]));
            AiMenuEntry *qentries =
                (AiMenuEntry *)(uintptr_t)XT4_LUT_QMENU_ENTRIES_ADDR;
            for (u32 i = 0u; i < XT4_LUT_MAX_FILES; ++i) {
                qentries[i].item_val = i;
                qentries[i].sub_tbl = 0u;
            }
            qentries[XT4_LUT_MAX_FILES].item_val = 0x7FFFFFFEu;
            qentries[XT4_LUT_MAX_FILES].sub_tbl = 0u;
            ai_menu_dcache_clean(
                qentries, (XT4_LUT_MAX_FILES + 1u) * sizeof(qentries[0]));
        }
    }
    ai_menu_dcache_clean(lqt, sizeof(*lqt));

    /* Copy the stock Q function registry (table 4) and append two new grid
     * IDs.  Q slots store the existing valid stock config bytes 0x10/0x1F;
     * the untouched stock grid converter maps them to grid IDs 0x84/0x117. */
    AiMenuEntry *qre = (AiMenuEntry *)(uintptr_t)XT4_AI_QREG_ENTRIES_ADDR;
    AiMenuProps *qrp = (AiMenuProps *)(uintptr_t)XT4_AI_QREG_PROPS_ADDR;
    const volatile AiMenuEntry *qrse =
        (const volatile AiMenuEntry *)(uintptr_t)XT4_AI_QREG_STOCK_ENTRIES;
    const volatile AiMenuProps *qrsp =
        (const volatile AiMenuProps *)(uintptr_t)XT4_AI_QREG_STOCK_PROPS;
    ai_menu_copy_rows(qre, qrp, qrse, qrsp, XT4_AI_QREG_STOCK_ROWS);
    qre[XT4_AI_QREG_STOCK_ROWS].item_val = XT4_AI_QGRID_AI;
    qre[XT4_AI_QREG_STOCK_ROWS].sub_tbl = (u32)(uintptr_t)&qblk->table;
    ai_menu_zero(&qrp[XT4_AI_QREG_STOCK_ROWS], sizeof(qrp[0]));
    qre[XT4_AI_QREG_STOCK_ROWS + 1u].item_val = XT4_AI_QGRID_LUT;
    qre[XT4_AI_QREG_STOCK_ROWS + 1u].sub_tbl = (u32)(uintptr_t)lqt;
    ai_menu_zero(&qrp[XT4_AI_QREG_STOCK_ROWS + 1u], sizeof(qrp[0]));
    qre[XT4_AI_QREG_ENTRY_COUNT - 1u].item_val = 0x7FFFFFFEu;
    qre[XT4_AI_QREG_ENTRY_COUNT - 1u].sub_tbl = 0u;
    {
        const volatile u32 *sentinel =
            (const volatile u32 *)(uintptr_t)XT4_AI_QREG_STOCK_SENTINEL_PROPS;
        for (u32 w = 0u; w < 12u; ++w)
            qrp[XT4_AI_QREG_ENTRY_COUNT - 1u].w[w] = sentinel[w];
    }
    ai_menu_dcache_clean(qre, XT4_AI_QREG_ENTRY_COUNT * sizeof(*qre));
    ai_menu_dcache_clean(qrp, XT4_AI_QREG_ENTRY_COUNT * sizeof(*qrp));

    AiShortcutState *sc = (AiShortcutState *)(uintptr_t)XT4_AI_SHORTCUT_STATE_ADDR;
    ai_menu_zero(sc, sizeof(*sc));
    sc->file_commit_cb = lut_commit_cb;
    sc->reserved[0] = lut_file_table;
    sc->reserved[1] = 0u;
    sc->reserved[2] = 0xFFFFFFFFu;
    ai_menu_dcache_clean(sc, sizeof(*sc));
}

void gfx_ai_af_shortcut_ai(void) {
    (void)gfx_ai_af_toggle_mode();
}

void gfx_ai_af_shortcut_lut(void) {
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    ai_menu_dcache_clean_inv((void *)ms, sizeof(LutMenuShared));
    if (ms->magic != XT4_LUT_MENU_MAGIC) return;
    if (ms->file_count == 0u || ms->scan_pending != 0u) {
        if (ms->file_count == 0u) ms->scan_request = 1u;
        ai_menu_dcache_clean_inv((void *)ms, sizeof(LutMenuShared));
        AI_LOG_EMIT(0xF6u, ms->file, ms->file_count, ms->mode, 1u);
        return;
    }
    u32 next = ms->file + 1u;
    if (next >= ms->file_count) next = 0u;
    u32 cb = *(volatile u32 *)(uintptr_t)XT4_AI_SHORTCUT_STATE_ADDR;
    if (cb) {
        ((u32 (*)(u32, u32))(uintptr_t)cb)(0x7DBu, next);
    }
    ai_menu_dcache_clean_inv((void *)ms, sizeof(LutMenuShared));
    AI_LOG_EMIT(0xF6u, ms->file, ms->file_count, ms->mode, 0u);
}
#endif

#ifdef GFX_AI_AF_TRACKER
static u8 g_ai_c1_core_logged, g_ai_c1_core;
static u8 g_ai_c3_core_logged, g_ai_c3_core;
static u32 ai_cpu_core(void) {
    u32 v;
    __asm__ volatile("mrc p15,0,%0,c0,c0,5" : "=r"(v));
    return v & 3u;
}
#endif

extern u8 __ai_bss_start[];
extern u8 __ai_bss_end[];
__attribute__((used, section(".zerobss.ai")))
static const u32 g_ai_zero_bss[4] = {
    0x5A45524Fu, 1u,
    (u32)(unsigned long)__ai_bss_start,
    (u32)(unsigned long)__ai_bss_end,
};

void gfx_ai_af_readonly_init(void) {
    for (volatile u8 *p = __ai_bss_start; p < __ai_bss_end; ++p) *p = 0u;
}

static u32 pack_i16(i16 a, i16 b) {
    return ((u32)(u16)a << 16) | (u32)(u16)b;
}

#if defined(GFX_AI_AF_INJECT_EYE) || defined(GFX_AI_AF_TRACKER)
static int ai_abs(int v) { return v < 0 ? -v : v; }
#endif

#if defined(GFX_AI_AF_INJECT_EYE) && !defined(GFX_AI_AF_TRACKER)
static int ai_eye_geom_ok(const AiEyeHeadRes *e) {
    int h = (int)e->h;
    if (h < 28 || h > 406) return 0;
    int dx = (int)e->e0x - (int)e->e1x;
    int dy = ai_abs((int)e->e0y - (int)e->e1y);
    if (dx < -4 || dx > (h * 78) / 100) return 0;
    if (dy > (h * 40) / 100) return 0;
    int emy = ((int)e->e0y + (int)e->e1y) >> 1;
    if (emy < (int)e->cy - (h * 48) / 100 ||
        emy > (int)e->cy + (h * 24) / 100) return 0;
    return 1;
}
#endif

#ifdef GFX_AI_AF_TRACKER
static u32 ai_read_tick(void) {
    u32 tick = 0;
    ((void (*)(u32 *, u32 *))0x0127EC30u)(&tick, 0);
    return tick;
}

void gfx_ai_af_set_suspended(u32 suspended) {
    g_ai_suspended = suspended ? 1u : 0u;
#ifdef GFX_AI_AF_INJECT_POOL
    g_ai_valid = 0u;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
    g_ai_eye_valid = 0u;
#endif
}
#endif

void gfx_ai_af_readonly_frame(const u8 *yyuv, u32 request_id,
                              i32 anchor_x, i32 anchor_y) {
    ai_log_boot_timing_once();
    ai_log_boot_timing_calibrate();
#if !defined(GFX_AI_AF_INJECT_POOL) && !defined(GFX_AI_AF_INJECT_EYE) && \
    !defined(GFX_AI_AF_TRACKER)
    (void)request_id;
#endif
#ifndef GFX_AI_AF_TRACKER
    (void)anchor_x;
    (void)anchor_y;
#endif
#if defined(GFX_AI_AF_INJECT_EYE) || defined(GFX_AI_AF_TRACKER)
    g_ai_current_req = request_id;
#endif
    if (!yyuv) {
#ifdef GFX_AI_AF_INJECT_POOL
        g_ai_valid = 0u;
        g_ai_req = request_id;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
        g_ai_eye_valid = 0u;
        g_ai_eye_req = request_id;
#endif
        return;
    }
    if (g_ai_mode_seen != (u8)g_ai_af_mode) {
        g_ai_mode_seen = (u8)g_ai_af_mode;
#ifdef GFX_AI_AF_INJECT_POOL
        g_ai_valid = 0u;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
        g_ai_eye_valid = 0u;
#endif
#ifdef GFX_AI_AF_TRACKER
        if (g_ai_active) ai_tracker_v4_reset(anchor_x, anchor_y);
        g_ai_active = 0u;
#endif
        g_ro_calls = 0u;
    }
    if (g_ai_af_mode == 2u) return;
#ifdef GFX_AI_AF_TRACKER
    {
        u8 enabled = *(volatile u8 *)0x01AF2C13u != 0u;
        u8 eye_mode = *(volatile u8 *)0x01AF2C16u;
        u8 active = (u8)(enabled && eye_mode && !g_ai_suspended);
        if (g_ai_gate_state != active) {
            g_ai_gate_state = active;
            AI_LOG_EMIT(0xEBu, request_id, enabled, eye_mode, g_ai_suspended);
        }
        if (!active) {
            if (g_ai_active) {
                ai_tracker_v4_reset(anchor_x, anchor_y);
                g_ai_active = 0u;
                g_ro_calls = 0u;
            }
#ifdef GFX_AI_AF_INJECT_POOL
            g_ai_valid = 0u;
            g_ai_req = request_id;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
            g_ai_eye_valid = 0u;
            g_ai_eye_req = request_id;
#endif
            return;
        }
        if (!g_ai_active) {
            ai_tracker_v4_reset(anchor_x, anchor_y);
            g_ai_active = 1u;
            g_ro_calls = 0u;
        }
        if (g_ai_logged_anchor_x != (i16)anchor_x ||
            g_ai_logged_anchor_y != (i16)anchor_y) {
            g_ai_logged_anchor_x = (i16)anchor_x;
            g_ai_logged_anchor_y = (i16)anchor_y;
            AI_LOG_EMIT(0xEDu, request_id,
                        pack_i16((i16)anchor_x, (i16)anchor_y), 0u, 0u);
        }
        g_ro_calls++;
#ifndef GFX_AI_AF_PERIOD
#define GFX_AI_AF_PERIOD 32u
#endif
        if (((g_ro_calls - 1u) % GFX_AI_AF_PERIOD) != 0u) return;
        u32 tick = ai_read_tick();
#ifdef GFX_AI_AF_TRACKER
        u32 core = ai_cpu_core();
        if (!g_ai_c1_core_logged || g_ai_c1_core != (u8)core) {
            g_ai_c1_core_logged = 1u;
            g_ai_c1_core = (u8)core;
            AI_LOG_EMIT(0xF4u, request_id, 1u, core, 0u);
        }
#endif
        ai_tracker_v4_c1_step(yyuv, (int)anchor_x, (int)anchor_y, tick, eye_mode);
        g_ro_seq++;
#ifdef GFX_AI_AF_INJECT_POOL
        g_ai_valid = 0u;
        g_ai_req = request_id;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
        g_ai_eye_valid = 0u;
        g_ai_eye_req = request_id;
#endif
        if (g_c1_to_c3.valid) {
            g_ai_cx = g_c1_to_c3.face_cx;
            g_ai_cy = g_c1_to_c3.face_cy;
            g_ai_h = g_c1_to_c3.face_h;
#ifdef GFX_AI_AF_INJECT_POOL
            if ((g_c1_to_c3.face_q8 >= 96u || g_c1_to_c3.head_q8 >= 142u) &&
                g_c1_to_c3.face_h >= 28 && g_c1_to_c3.face_h <= 406)
                g_ai_valid = 1u;
#endif
#ifdef GFX_AI_AF_INJECT_EYE
            g_ai_eye_valid = 1u;
#endif
            if ((g_ro_seq & (GFX_AI_AF_TRACE_DIV - 1u)) == 0u)
                AI_LOG_EMIT(0xE0u, g_ro_seq, 1u,
                            pack_i16(g_c1_to_c3.face_cx, g_c1_to_c3.face_cy),
                            ((u32)g_c1_to_c3.face_h << 16) | g_c1_to_c3.face_q8);
        } else {
            if ((g_ro_seq & (GFX_AI_AF_TRACE_DIV - 1u)) == 0u)
                AI_LOG_EMIT(0xE0u, g_ro_seq, 0u, 0u, 0u);
        }
        if ((g_ro_seq & (GFX_AI_AF_TRACE_DIV - 1u)) == 0u)
            AI_LOG_EMIT(0xEAu, request_id,
                        ((u32)eye_mode << 24) |
                        ((u32)g_c1_to_c3.mode_flags << 16) |
                        ((u32)g_c1_to_c3.face_q8 << 8) | g_c1_to_c3.head_q8,
                        pack_i16(g_c1_to_c3.face_cx, g_c1_to_c3.face_cy),
                        g_c1_to_c3.face_h);
        return;
    }
#endif
#ifndef GFX_AI_AF_TRACKER
    g_ro_calls++;
    /* First valid frame, then one frame at the configured interval
     * (default 32; 1 runs inference on every prepare request). */
#ifndef GFX_AI_AF_PERIOD
#define GFX_AI_AF_PERIOD 32u
#endif
    if (((g_ro_calls - 1u) % GFX_AI_AF_PERIOD) != 0u) return;

    int count = ai_run_faceheaddet_v4(yyuv, g_ro_dets, AI_MAX_DETS);
    if (count < 0) count = 0;
    if (count > AI_MAX_DETS) count = AI_MAX_DETS;
    g_ro_seq++;
#if defined(GFX_AI_AF_INJECT_POOL) || defined(GFX_AI_AF_INJECT_EYE)
    if (count > 0) {
        g_ai_cx = g_ro_dets[0].cx;
        g_ai_cy = g_ro_dets[0].cy;
        g_ai_h = g_ro_dets[0].h;
    }
#endif
#ifdef GFX_AI_AF_INJECT_EYE
    g_ai_eye_valid = 0u;
    g_ai_eye_req = request_id;
#endif
#ifdef GFX_AI_AF_INJECT_POOL
    g_ai_valid = 0u;
    g_ai_req = request_id;
    if (count > 0 && g_ro_dets[0].face_q8 >= 96u &&
        g_ro_dets[0].h >= 28 && g_ro_dets[0].h <= 406) {
        g_ai_valid = 1u;
    }
#endif

    i16 cx = 0, cy = 0, h = 0;
    u16 face_q = 0, head_q = 0;
    if (count > 0) {
        cx = g_ro_dets[0].cx;
        cy = g_ro_dets[0].cy;
        h = g_ro_dets[0].h;
        face_q = g_ro_dets[0].face_q8;
        head_q = g_ro_dets[0].head_q8;
    }
    AI_LOG_EMIT(0xE0u, g_ro_seq, (u32)count,
                pack_i16(cx, cy), ((u32)h << 16) | face_q);

    if (count > 0) {
        ai_run_eyehead_v4(yyuv, cx, cy, h, &g_ro_eye, &g_ws_c3);
#ifdef GFX_AI_AF_INJECT_EYE
        if (g_ro_eye.face_q8 >= 114u &&
            g_ro_eye.vis0_q8 >= 88u && g_ro_eye.vis1_q8 >= 88u &&
            g_ro_eye.e0x > 0 && g_ro_eye.e0x < 639 &&
            g_ro_eye.e0y > 0 && g_ro_eye.e0y < 479 &&
            g_ro_eye.e1x > 0 && g_ro_eye.e1x < 639 &&
            g_ro_eye.e1y > 0 && g_ro_eye.e1y < 479 &&
            ai_eye_geom_ok(&g_ro_eye)) {
            g_ai_eye_valid = 1u;
        }
#endif
        AI_LOG_EMIT(0xE1u, g_ro_seq,
                    ((u32)g_ro_eye.head_q8 << 16) | g_ro_eye.face_q8,
                    pack_i16(g_ro_eye.e0x, g_ro_eye.e0y),
                    pack_i16(g_ro_eye.e1x, g_ro_eye.e1y));
    }
#endif
}

#ifdef GFX_AI_AF_INJECT_POOL
/* Experimental fallback: only fill an EMPTY stock face pool for the exact
 * request whose YYUV frame produced the fresh AI detection.  Existing stock
 * candidates are never overwritten.  The stock eye search / PDAF pipeline
 * still consumes the pool and performs its normal lens control. */
u32 gfx_ai_af_xt4_inject_pool(u8 *pool, const u32 *work, u32 request_id) {
    static const u16 sizes[12] =
        {32, 40, 51, 64, 81, 102, 128, 161, 203, 256, 323, 406};
    if (!pool || !work || request_id != g_ai_req) return 0u;
#ifdef GFX_AI_AF_TRACKER
    /* Fully autonomous tracker gate: while AI owns the current sampled
     * request, an unlocked scan suppresses stock faces instead of letting
     * stock reacquire a different target.  Return 2 means "pool deliberately
     * cleared, skip stock + empty rescue". */
    if (!g_ai_active || g_ai_af_mode == 2u) {
        g_ai_pool_k_valid = 0u;
        return 0u;
    }
    if (!g_ai_valid || g_ai_h < 28 || g_ai_h > 406) {
        g_ai_pool_k_valid = 0u;
        ((volatile u32 *)pool)[0] = 0u;
        return 2u;
    }
#else
    if (!g_ai_valid) return 0u;
    if (pool[0] != 0u) return 0u;
    if (g_ai_h < 28 || g_ai_h > 406) return 0u;
#endif

    int k = 0;
#ifdef GFX_AI_AF_TRACKER
    /* 16 in doubled-height units = +/-8 px of face height hysteresis. */
    if (g_ai_pool_k_valid &&
        ai_abs((int)g_ai_cx - (int)g_ai_pool_k_cx) <= 24 &&
        ai_abs((int)g_ai_cy - (int)g_ai_pool_k_cy) <= 24) {
        k = (int)g_ai_pool_k;
        if (k > 11) k = 11;
        while (k < 11 &&
               (int)g_ai_h * 2 > (int)sizes[k] + (int)sizes[k + 1] + 16) ++k;
        while (k > 0 &&
               (int)g_ai_h * 2 < (int)sizes[k - 1] + (int)sizes[k] - 16) --k;
    } else {
        while (k < 11 &&
               (int)g_ai_h * 2 > (int)sizes[k] + (int)sizes[k + 1]) ++k;
    }
    g_ai_pool_k = (u8)k;
    g_ai_pool_k_valid = 1u;
    g_ai_pool_k_cx = g_ai_cx;
    g_ai_pool_k_cy = g_ai_cy;
#else
    while (k < 11 && (int)g_ai_h * 2 > (int)sizes[k] + (int)sizes[k + 1]) ++k;
#endif
    int sz = sizes[k];
    /* The record is injected before stock pool_read(), which derives the
     * descriptor geometry from this seed. */
    int x = (int)g_ai_cx - (sz >> 1);
    int y = (int)g_ai_cy - (sz >> 1);
    if (x < 0) x = 0;
    if (y < 0) y = 0;
    if (x > 640 - sz) x = 640 - sz;
    if (y > 480 - sz) y = 480 - sz;

    u32 quality = work[8] < 240u ? 240u : work[8];
    for (u32 i = 1; i < 0x1b8u; ++i) pool[i] = 0;
    ((volatile u32 *)pool)[1] = (u32)k;
    ((volatile u32 *)pool)[2] = quality;
    ((volatile u32 *)pool)[3] = (u32)x * 128u;
    ((volatile u32 *)pool)[4] = (u32)y * 128u;
    pool[0] = 1u;
    AI_LOG_EMIT(0xE2u, g_ro_seq, request_id,
                ((u32)k << 16) | (u32)sz, ((u32)x << 16) | (u32)y);
    g_ai_valid = 0u;
    return 1u;
}
#endif

#ifdef GFX_AI_AF_INJECT_EYE
/* Experimental eye-output injection, called from the verified X-T4 eye
 * entry.  Only overrides when this exact request produced a high-confidence
 * AI face + two plausible eyes and the stock descriptor still targets that
 * face.  Otherwise stock eye results/retry remain untouched. */
u32 gfx_ai_af_xt4_apply_eye(const u8 *descriptor, const u8 *image,
                            u32 width, u32 height, u16 *output,
                            u32 original_status) {
#ifdef GFX_AI_AF_TRACKER
    if (!descriptor || !output || !image || width != 640u || height != 480u ||
        !original_status) return 0u;
    if (!g_ai_eye_valid || g_ai_current_req != g_ai_eye_req ||
        !g_c1_to_c3.valid) return 0u;
    const u16 *d = (const u16 *)descriptor;
    int dcx = (int)d[3], dcy = (int)d[4];
    AI_LOG_EMIT(0xECu, g_ai_current_req, pack_i16((i16)dcx, (i16)dcy),
                pack_i16(g_c1_to_c3.face_cx, g_c1_to_c3.face_cy),
                ((u32)d[6] << 16) | d[7]);
    int tol = (int)g_c1_to_c3.face_h / 4;
    if (tol < 32) tol = 32;
    if (tol > (int)g_c1_to_c3.face_h) tol = (int)g_c1_to_c3.face_h;
    if (ai_abs(dcx - (int)g_c1_to_c3.face_cx) > tol ||
        ai_abs(dcy - (int)g_c1_to_c3.face_cy) > tol) {
        AI_LOG_EMIT(0xE9u, g_ai_current_req, pack_i16((i16)dcx, (i16)dcy),
                    pack_i16(g_c1_to_c3.face_cx, g_c1_to_c3.face_cy),
                    ((u32)g_c1_to_c3.face_q8 << 16) | g_c1_to_c3.head_q8);
        return 0u;
    }
    u32 tick = ai_read_tick();
    if ((u32)(tick - g_c1_to_c3.tick) > 20u) return 0u;
#ifdef GFX_AI_AF_TRACKER
    u32 core = ai_cpu_core();
    if (!g_ai_c3_core_logged || g_ai_c3_core != (u8)core) {
        g_ai_c3_core_logged = 1u;
        g_ai_c3_core = (u8)core;
        AI_LOG_EMIT(0xF4u, g_ai_current_req, 2u, core, 0u);
    }
    /* V4.6.3: stock can invoke the eye hook directly from Core 1 as well as
     * Core 3.  Never touch g_ws_c3/g_c3/g_c3_to_c1 from Core 1; only copy the
     * already computed C1 handoff eyes when they match this descriptor. */
    if (core == 1u) {
        u16 copy[4] = {g_c1_to_c3.out_eye[0], g_c1_to_c3.out_eye[1],
                       g_c1_to_c3.out_eye[2], g_c1_to_c3.out_eye[3]};
        if (!copy[0] && !copy[2]) return 0u;
        output[0] = copy[0]; output[1] = copy[1];
        output[2] = copy[2]; output[3] = copy[3];
        AI_LOG_EMIT(0xE1u, g_ro_seq,
                    ((u32)g_c1_to_c3.head_q8 << 16) | g_c1_to_c3.face_q8,
                    pack_i16((i16)copy[0], (i16)copy[1]),
                    pack_i16((i16)copy[2], (i16)copy[3]));
        AI_LOG_EMIT(0xE8u, g_ai_current_req,
                    pack_i16((i16)copy[0], (i16)copy[1]),
                    pack_i16((i16)copy[2], (i16)copy[3]),
                    ((u32)g_c1_to_c3.face_q8 << 16) | g_c1_to_c3.head_q8);
        g_ai_eye_valid = 0u;
        return 1u;
    }
#endif
    u16 result[4] = {0u, 0u, 0u, 0u};
    ai_tracker_v4_c3_step(image, descriptor, result, tick);
    if (g_c3_to_c1.status != 1u ||
        (!result[0] && !result[2])) {
        AI_LOG_EMIT(0xF2u, g_ai_current_req, g_c3_to_c1.status,
                    pack_i16((i16)result[0], (i16)result[1]),
                    pack_i16((i16)result[2], (i16)result[3]));
        return 0u;
    }
    output[0] = result[0];
    output[1] = result[1];
    output[2] = result[2];
    output[3] = result[3];
    AI_LOG_EMIT(0xE1u, g_ro_seq,
                ((u32)g_c3_to_c1.head_q8 << 16) | g_c3_to_c1.face_q8,
                pack_i16((i16)result[0], (i16)result[1]),
                pack_i16((i16)result[2], (i16)result[3]));
    AI_LOG_EMIT(0xE8u, g_ai_current_req,
                pack_i16((i16)result[0], (i16)result[1]),
                pack_i16((i16)result[2], (i16)result[3]),
                ((u32)g_c3_to_c1.face_q8 << 16) | g_c3_to_c1.head_q8);
    g_ai_eye_valid = 0u;
    return 1u;
#else
    (void)image;
    if (!descriptor || !output || width != 640u || height != 480u ||
        !original_status) return 0u;
    if (!g_ai_eye_valid || g_ai_current_req != g_ai_eye_req) return 0u;

    const u16 *d = (const u16 *)descriptor;
    int dcx = (int)d[3], dcy = (int)d[4];
    int tol = (int)g_ai_h / 4;
    if (tol < 32) tol = 32;
    if (tol > (int)g_ai_h) tol = (int)g_ai_h;
    if (ai_abs(dcx - (int)g_ai_cx) > tol ||
        ai_abs(dcy - (int)g_ai_cy) > tol) {
        AI_LOG_EMIT(0xE9u, g_ai_current_req, pack_i16((i16)dcx, (i16)dcy),
                    pack_i16(g_ai_cx, g_ai_cy),
                    ((u32)g_ro_eye.face_q8 << 16) | g_ro_eye.head_q8);
        return 0u;
    }

    output[0] = (u16)g_ro_eye.e0x;
    output[1] = (u16)g_ro_eye.e0y;
    output[2] = (u16)g_ro_eye.e1x;
    output[3] = (u16)g_ro_eye.e1y;
    AI_LOG_EMIT(0xE8u, g_ai_current_req,
                pack_i16(g_ro_eye.e0x, g_ro_eye.e0y),
                pack_i16(g_ro_eye.e1x, g_ro_eye.e1y),
                ((u32)g_ro_eye.face_q8 << 16) | g_ro_eye.head_q8);
    g_ai_eye_valid = 0u;
    return 1u;
#endif
}
#endif
