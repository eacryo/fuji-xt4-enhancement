/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 experimental on-camera LUT menu.
 *
 * Extends the stock IMAGE QUALITY MenuTable with LUT FOLDER and LUT FILE
 * (+ scan task), and replaces its FILM SIMULATION row with a private table
 * that appends CUSTOM 3D LUT, REALA ACE and NOSTALGIC Neg. as extra slots.
 * The menu hooks run in the fixed hotswap controller.  The selected CUSTOM
 * file state is published in a shared block at the start of the LUT module's
 * fixed BSS arena (XT4_LUT_MENU_SHARED_ADDR), which the LUT loader watches.
 */
#include <stdint.h>
#include <stddef.h>
#include "card_lock.h"
#include "lut_menu_shared.h"
#ifdef GFX_AI_AF_MENU
#include "ai_af/ai_af_menu.h"
#ifndef GFX_AI_AF_FIXED_SET_MODE
#error "GFX_AI_AF_MENU requires GFX_AI_AF_FIXED_SET_MODE"
#endif
#ifndef GFX_AI_AF_FIXED_MENU_INSTALL
#error "GFX_AI_AF_MENU requires GFX_AI_AF_FIXED_MENU_INSTALL"
#endif
#ifndef GFX_AI_AF_FIXED_MENU_GET_HOOK
#error "GFX_AI_AF_MENU requires GFX_AI_AF_FIXED_MENU_GET_HOOK"
#endif
#endif

#define LM __attribute__((section(".text.lutmenu")))
#define LM_TASK __attribute__((section(".text.lutmenu_task")))
#define LM_HOOK __attribute__((section(".text.lutmenu_hooks")))
#define LE __attribute__((section(".text.film_extra")))
#define LE_RODATA __attribute__((section(".rodata.film_extra")))
#ifdef GFX_AI_AF_MENU
/* The extra AI get/commit branch uses the last few bytes of the hooks gap;
 * move this unrelated RAW helper into the film-extra gap for headroom. */
#define LM_RAW_HELPER LE
#define LUT_FILM_GATE LE
#define LUT_FILE_PROPS_ATTR __attribute__((noinline))
#else
#define LM_RAW_HELPER LM_HOOK
#define LUT_FILM_GATE LE
#define LUT_FILE_PROPS_ATTR \
    __attribute__((noinline, section(".text.lutmenu_task")))
#endif

#define XT4_IQ_TABLE          0x01516FA0u
#define XT4_IQ_ENTRIES        0x01516A60u
#define XT4_IQ_PROPS          0x01516B20u
#define XT4_IQ_REAL_ROWS      23u
#define XT4_IQ_MOVIE_TABLE    0x014F3C70u
#define XT4_IQ_MOVIE_ENTRIES  0x014F39D0u
#define XT4_IQ_MOVIE_PROPS    0x014F3A30u
#define XT4_IQ_MOVIE_REAL_ROWS 11u
#define XT4_IQ_GROUP          9u
#define XT4_IQ_HEADER_MSG     0x356u
#define XT4_IQ_INSERT_ROWS    3u

#define XT4_LUT_ROW_BASE      0x1E0u
#define XT4_LUT_ROW_MODE      XT4_LUT_ROW_BASE
#define XT4_LUT_ROW_FOLDER    (XT4_LUT_ROW_BASE + 1u)
#define XT4_LUT_ROW_FILE      (XT4_LUT_ROW_BASE + 2u)
#define XT4_FOLDER_GRP        0x7DAu
#define XT4_FILE_GRP          0x7DBu
#define XT4_LUT_MODE_GRP      0x7DCu
#define XT4_LUT_MODE_TID      0x4E3u
#define XT4_LUT_MODE_MOVIE_GRP 0x7DDu
#define XT4_LUT_MODE_MOVIE_TID 0x4E4u
#define XT4_FILM_STILL_GRP    0x42Eu
#define XT4_FILM_STILL_SUB_A  0x42Fu
#define XT4_FILM_STILL_SUB_B  0x430u
#define XT4_FILM_MOVIE_GRP    0x431u
#define XT4_FILM_MOVIE_SUB_A  0x432u
#define XT4_FILM_MOVIE_SUB_B  0x433u
#define XT4_FILM_BKT_FIRST    0x436u
#define XT4_FILM_BKT_LAST     0x43Bu
#define XT4_FILM_BKT_SLOTS    6u
#define XT4_RAW_GROUP         0x677u
#define XT4_FILM_STILL_ENTRIES 0x015150C0u
#define XT4_FILM_STILL_PROPS   0x01515128u
#define XT4_FILM_MOVIE_ENTRIES 0x01515608u
#define XT4_FILM_MOVIE_PROPS   0x01515670u
#define XT4_FILM_FN_ENTRIES    0x014EB970u
#define XT4_FILM_FN_PROPS      0x014EB9D8u
#define XT4_FILM_MOVIE_FN_ENTRIES 0x014EBEB8u
#define XT4_FILM_MOVIE_FN_PROPS   0x014EBF20u
#define XT4_FILM_FLAT_ENTRIES  0x01503D60u
#define XT4_FILM_FLAT_STILL_PROPS 0x01503DF8u
#define XT4_FILM_FLAT_MOVIE_PROPS 0x01504220u
#define XT4_FILM_BKT_PROPS     0x01514110u
#define XT4_RAW_ENTRIES        0x014FCE08u
#define XT4_RAW_PROPS          0x014FCEA0u
#define XT4_FILM_REAL_ROWS    12u
#define XT4_FILM_FLAT_ROWS    18u
#define XT4_FILM_EXTRA_ROWS   3u
#define XT4_FILM_CUSTOM_ITEM  0x1E3u
#define XT4_FILM_RA_ITEM      0x1E4u
#define XT4_FILM_NN_ITEM      0x1E5u

#define XT4_FILM_EXT_STOCK    0u
#define XT4_FILM_EXT_CUSTOM   1u
#define XT4_FILM_EXT_RA       2u
#define XT4_FILM_EXT_NN       3u

#define XT4_SLEEP_MS          ((int (*)(uint32_t))0x0004DDECu)
#define XT4_FS_MOUNTED        ((uint32_t (*)(uint32_t))0x01279528u)
#define XT4_FS_FIND_FIRST     ((void (*)(uint32_t, void (*)(int32_t), void *, const char *, const char *))0x0127A384u)
#define XT4_FS_FIND_NEXT      ((void (*)(uint32_t, void (*)(int32_t), void *))0x0127A3E0u)
#define XT4_SD_LOG_EMIT_ADDR  0x00895A58u

typedef struct { uint32_t item_val; uint32_t sub_tbl; } MenuEntry;
typedef struct { uint32_t w[12]; } MenuProps;
typedef struct {
    uint16_t root_tbl_id, menu_type, disp_grp, pad06;
    uint32_t items_per_page, flags, parent, entries, props48, tbl_id;
} MenuTable;
_Static_assert(sizeof(MenuEntry) == 8u, "MenuEntry ABI");
_Static_assert(sizeof(MenuProps) == 48u, "MenuProps ABI");
_Static_assert(sizeof(MenuTable) == 32u, "MenuTable ABI");

MenuEntry g_iq_entries[XT4_IQ_REAL_ROWS + XT4_IQ_INSERT_ROWS + 1u];
MenuProps g_iq_props[XT4_IQ_REAL_ROWS + XT4_IQ_INSERT_ROWS + 1u];
MenuEntry g_iq_movie_entries[XT4_IQ_MOVIE_REAL_ROWS + XT4_IQ_INSERT_ROWS + 1u];
MenuProps g_iq_movie_props[XT4_IQ_MOVIE_REAL_ROWS + XT4_IQ_INSERT_ROWS + 1u];
MenuEntry g_film_entries[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_props[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuEntry g_film_movie_entries[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_movie_props[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuEntry g_film_fn_entries[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_fn_props[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuEntry g_film_movie_fn_entries[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_movie_fn_props[XT4_FILM_REAL_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuEntry g_film_flat_entries[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_flat_still_props[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_flat_movie_props[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_film_bkt_props[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuEntry g_raw_entries[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
MenuProps g_raw_props[XT4_FILM_FLAT_ROWS + XT4_FILM_EXTRA_ROWS + 1u];
static MenuTable g_folder_table, g_file_table;
static MenuTable g_lut_mode_table;
static MenuTable g_movie_folder_table, g_movie_file_table, g_movie_mode_table;
static MenuEntry g_folder_entries[65];
static MenuProps g_folder_props[65];
static MenuEntry g_file_entries[65];
static MenuProps g_file_props[65];
static MenuEntry g_lut_mode_entries[4];
static MenuProps g_lut_mode_props[4];
static char g_folder_labels[XT4_LUT_MAX_FOLDERS][6];
static char g_file_labels[XT4_LUT_MAX_FILES][XT4_LUT_NAME_BYTES];
static uint8_t g_find_entry[192] __attribute__((aligned(64)));
static volatile uint32_t g_find_done, g_find_status;
#ifdef GFX_AI_AF_MENU
volatile uint8_t g_lut_menu_touched;
static uint32_t g_lut_publish_flags;
static LM void sync_shared(void);
static LM_TASK __attribute__((noinline)) void lut_publish_lock(void) {
    uint32_t flags;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid if\n\t"
                     : "=r"(flags) :: "memory");
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    while (__atomic_exchange_n(&ms->menu_lock, 1u, __ATOMIC_ACQUIRE)) { }
    g_lut_publish_flags = flags;
    sync_shared();
}
static LM_TASK __attribute__((noinline)) void lut_publish_unlock(void) {
    uint32_t flags = g_lut_publish_flags;
    volatile LutMenuShared *ms =
        (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
    __atomic_store_n(&ms->menu_lock, 0u, __ATOMIC_RELEASE);
    __asm__ volatile("msr cpsr_c, %0\n\t" :: "r"(flags) : "memory");
}
#endif
volatile uint32_t g_lut_menu_dbg[16];
volatile uint32_t g_film_extension;
volatile uint32_t g_film_extension_movie;
static volatile uint32_t g_film_mode_still;
static volatile uint32_t g_film_mode_movie;
volatile uint32_t g_film_active_movie;
volatile uint32_t g_film_extension_bkt[XT4_FILM_BKT_SLOTS];
volatile uint32_t g_film_extension_raw;
volatile uint32_t g_raw_engine_depth;
volatile uint32_t g_film_active_extension;
volatile uint32_t g_film_force_refresh;
uint32_t gfx_lut_menu_commit_hook(uint32_t group, uint32_t item);

#ifdef GFX_AI_AF_MENU
/* Keep the AI build's lutmenu init gap free for the lazy-scan helper. */
#define LM_ROW_RODATA
#else
#define LM_ROW_RODATA __attribute__((section(".rodata.lutmenu")))
#endif
static const char LM_ROW_RODATA k_row_folder[] = "LUT FOLDER";
static const char LM_ROW_RODATA k_row_file[] = "LUT FILE";
static const char k_no_file[] = "NO FILE";
static const char LM_ROW_RODATA k_scan_pattern[] = "*.CUB";
static const char k_film_custom[] = "CUSTOM 3D LUT";
static const char k_film_ra[] = "REALA ACE";
static const char k_film_nn[] = "NOSTALGIC Neg.";
static const char LE_RODATA k_mode_off[] = "OFF";
static const char LE_RODATA k_mode_display[] = "DISPLAY ONLY";
static const char LE_RODATA k_mode_stills[] = "STILLS + DISPLAY";

static LM volatile LutMenuShared *menu_state(void) {
    return (volatile LutMenuShared *)(uintptr_t)XT4_LUT_MENU_SHARED_ADDR;
}

static LM void dcache_clean_range(void *addr, uint32_t len) {
    uintptr_t line = (uintptr_t)addr & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)addr + (uintptr_t)(len - 1u);
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"((uint32_t)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

static LM void dcache_clean_inv_range(void *addr, uint32_t len) {
    uintptr_t line = (uintptr_t)addr & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)addr + (uintptr_t)(len - 1u);
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" :: "r"((uint32_t)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

LM_HOOK static __attribute__((noinline)) void film_diag(
    uint32_t event, uint32_t a, uint32_t b, uint32_t c, uint32_t d) {
    void (*emit)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t) =
        (void (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t))
        (uintptr_t)XT4_SD_LOG_EMIT_ADDR;
    emit(event, a, b, c, d);
}

/* Keep the single LUT-loader mode field in sync with the shooting mode that
 * the film producer is currently preparing.  The diagnostic build also uses
 * this fixed hook as evidence that a producer request was actually issued. */
LE void gfx_film_sync_mode(uint32_t is_movie) {
    volatile LutMenuShared *ms = menu_state();
    uint32_t movie = is_movie ? 1u : 0u;
    g_film_active_movie = movie;
    uint32_t mode = movie ? g_film_mode_movie : g_film_mode_still;
    if (ms->mode != mode) {
        ms->mode = mode;
        dcache_clean_inv_range((void *)ms, sizeof(*ms));
    }
}

static LM void zero_bytes(void *dst, uint32_t len) {
    volatile uint8_t *p = (volatile uint8_t *)dst;
    while (len-- != 0u) *p++ = 0u;
}

static LM void text_copy(char *dst, const char *src, uint32_t cap) {
    uint32_t i = 0u;
    while (i + 1u < cap && src[i] != '\0') { dst[i] = src[i]; i++; }
    dst[i] = '\0';
}

static LM int text_eq_ci(const char *a, const char *b) {
    for (;;) {
        char x = *a++, y = *b++;
        if (x >= 'a' && x <= 'z') x = (char)(x - 32);
        if (y >= 'a' && y <= 'z') y = (char)(y - 32);
        if (x != y) return 0;
        if (x == '\0') return 1;
    }
}

static LM void set_parent_props(MenuProps *p, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[0] = XT4_IQ_HEADER_MSG;
    p->w[1] = (uint32_t)(uintptr_t)label;
}

static LM void set_option_props(MenuProps *p, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[1] = (uint32_t)(uintptr_t)label;
    p->w[2] = (uint32_t)(uintptr_t)label;
}

/* LUT FILE uses the dedicated picker screen (menu_type=2, same layout family
 * as FILM SIMULATION) so the live preview remains visible while browsing.
 * AI builds have room in the main controller .text slot; non-AI builds place
 * it in the menu-task gap.  Callers replace the existing set_option_props BL. */
static LUT_FILE_PROPS_ATTR void set_file_option_props(
        MenuProps *p, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[0] = (uint32_t)(uintptr_t)k_row_file;
    /* Parent IMAGE QUALITY summary uses w[1], as on stock menu_type=2 rows
     * (e.g. GRAIN/COLOR CHROME EFFECT): an icon resource or a text pointer.
     * Keep w[2] as the picker's central filename and expose the same name in
     * w[1] so the LUT FILE row shows the current selection on the right. */
    p->w[1] = (uint32_t)(uintptr_t)label;
    p->w[2] = (uint32_t)(uintptr_t)label;
    p->w[4] = 0xFF000E91u;
}

/* Q/shortcut rows use a different 48-byte property layout: w[0] is the row
 * style and w[4] is the icon resource (0xFF000000 | resource id).  Keep the
 * text pointer fields populated as a fallback for shared label renderers. */
static LM void set_flat_option_props(MenuProps *p, uint32_t style,
                                     uint32_t icon, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[0] = style;
    p->w[1] = (uint32_t)(uintptr_t)label;
    p->w[2] = (uint32_t)(uintptr_t)label;
    p->w[4] = 0xFF000000u | icon;
}

/* RAW conversion uses a name-id/icon-id property layout, not direct string
 * pointers.  Use valid stock RAW resource ids as safe placeholders until the
 * RAW name table has dedicated extension entries. */
static LM_RAW_HELPER __attribute__((noinline)) void set_raw_option_props(
    MenuProps *p, uint32_t label_id, uint32_t icon_id) {
    /* The generic extension row already has w[0]=0 and all other words
     * zeroed; only replace the label pointer pair with RAW resource ids. */
    p->w[1] = label_id;
    p->w[2] = 0u;
    p->w[3] = icon_id;
}

static LM void set_sentinel_props(MenuProps *p) {
    for (uint32_t i = 0u; i < 12u; ++i) p->w[i] = 0xFFFFFFFFu;
}

static LM_TASK void init_film_rows(MenuEntry *dst_e, MenuProps *dst_p,
                                   const volatile MenuEntry *src_e,
                                   const volatile MenuProps *src_p,
                                   uint32_t rows) {
    for (uint32_t i = 0u; i < rows; ++i) {
        uint32_t item = src_e[i].item_val;
        dst_e[i].item_val = item;
        dst_e[i].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) dst_p[i].w[w] = src_p[i].w[w];
    }
    uint32_t n = rows;
    dst_e[n].item_val = XT4_FILM_RA_ITEM;
    dst_e[n].sub_tbl = 0u;
    set_option_props(&dst_p[n], k_film_ra);
    n++;
    dst_e[n].item_val = XT4_FILM_NN_ITEM;
    dst_e[n].sub_tbl = 0u;
    set_option_props(&dst_p[n], k_film_nn);
    n++;
    dst_e[n].item_val = XT4_FILM_CUSTOM_ITEM;
    dst_e[n].sub_tbl = 0u;
    set_option_props(&dst_p[n], k_film_custom);
    n++;
    dst_e[n].item_val = 0x7FFFFFFEu;
    dst_e[n].sub_tbl = 0u;
    set_sentinel_props(&dst_p[n]);
}

/* Menu row icons live in w[4] (0xFF000000 | resource id) and the row style
 * in w[0].  The builder installs dedicated GVFF ids E8E..E90 (36x36) for
 * CUSTOM 3D LUT, REALA ACE and NOSTALGIC Neg. */
static LM_TASK __attribute__((noinline)) void set_layered_film_extras(
    MenuProps *p, uint32_t style, uint32_t first) {
    static const uint32_t icons[3] = { 0xE8Fu, 0xE90u, 0xE8Eu };
    static const uint32_t outlines[3] = { 0xE94u, 0xE95u, 0xE96u };
    const char *labels[3] = { k_film_ra, k_film_nn, k_film_custom };
    for (uint32_t i = 0u; i < 3u; ++i) {
        set_flat_option_props(&p[first + i], style,
                              icons[i], labels[i]);
        p[first + i].w[6] = 0xFF000000u | outlines[i];
    }
}

static LM __attribute__((noinline)) void init_raw_table(void) {
    const volatile MenuEntry *raw_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_RAW_ENTRIES;
    const volatile MenuProps *raw_p =
        (const volatile MenuProps *)(uintptr_t)XT4_RAW_PROPS;
    init_film_rows(g_raw_entries, g_raw_props, raw_e, raw_p,
                   XT4_FILM_FLAT_ROWS);
    for (uint32_t i = 0u; i < 3u; ++i)
        set_raw_option_props(&g_raw_props[18u + i],
                             0xA2u + 2u * i, 0xA3u + 2u * i);
}

static void init_film_tables(void) {
    const volatile MenuEntry *still_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_FILM_STILL_ENTRIES;
    const volatile MenuProps *still_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_STILL_PROPS;
    const volatile MenuEntry *movie_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_FILM_MOVIE_ENTRIES;
    const volatile MenuProps *movie_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_MOVIE_PROPS;
    const volatile MenuEntry *fn_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_FILM_FN_ENTRIES;
    const volatile MenuProps *fn_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_FN_PROPS;
    const volatile MenuEntry *movie_fn_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_FILM_MOVIE_FN_ENTRIES;
    const volatile MenuProps *movie_fn_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_MOVIE_FN_PROPS;
    const volatile MenuEntry *flat_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_FILM_FLAT_ENTRIES;
    const volatile MenuProps *flat_still_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_FLAT_STILL_PROPS;
    const volatile MenuProps *flat_movie_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_FLAT_MOVIE_PROPS;
    const volatile MenuProps *bkt_p =
        (const volatile MenuProps *)(uintptr_t)XT4_FILM_BKT_PROPS;
    init_film_rows(g_film_entries, g_film_props, still_e, still_p,
                   XT4_FILM_REAL_ROWS);
    init_film_rows(g_film_movie_entries, g_film_movie_props, movie_e, movie_p,
                   XT4_FILM_REAL_ROWS);
    init_film_rows(g_film_fn_entries, g_film_fn_props, fn_e, fn_p,
                   XT4_FILM_REAL_ROWS);
    init_film_rows(g_film_movie_fn_entries, g_film_movie_fn_props,
                   movie_fn_e, movie_fn_p, XT4_FILM_REAL_ROWS);
    set_layered_film_extras(g_film_props, 0x2B8u, XT4_FILM_REAL_ROWS);
    set_layered_film_extras(g_film_movie_props, 0xAE7u, XT4_FILM_REAL_ROWS);
    set_layered_film_extras(g_film_fn_props, 0x2B8u, XT4_FILM_REAL_ROWS);
    set_layered_film_extras(g_film_movie_fn_props, 0xAE7u, XT4_FILM_REAL_ROWS);
    init_film_rows(g_film_flat_entries, g_film_flat_still_props, flat_e,
                   flat_still_p, XT4_FILM_FLAT_ROWS);
    init_film_rows(g_film_flat_entries, g_film_flat_movie_props, flat_e,
                   flat_movie_p, XT4_FILM_FLAT_ROWS);
    init_film_rows(g_film_flat_entries, g_film_bkt_props, flat_e, bkt_p,
                   XT4_FILM_FLAT_ROWS);
    init_raw_table();
    /* Q tiles use the 80x48 variants installed by the builder as E91..E93. */
    const uint32_t flat_icons[3] = { 0xE92u, 0xE93u, 0xE91u };
    const char *flat_labels[3] = { k_film_ra, k_film_nn, k_film_custom };
    for (uint32_t i = 0u; i < 3u; ++i) {
        set_flat_option_props(&g_film_flat_still_props[XT4_FILM_FLAT_ROWS + i],
                              0x833u, flat_icons[i], flat_labels[i]);
        set_flat_option_props(&g_film_flat_movie_props[XT4_FILM_FLAT_ROWS + i],
                              0xAE8u, flat_icons[i], flat_labels[i]);
    }
}

static __attribute__((noinline)) void build_child_table(
                              MenuTable *t, uint16_t root, uint32_t parent,
                              uint16_t group, uint32_t tid,
                              MenuEntry *entries, MenuProps *props,
                              uint32_t options) {
    t->root_tbl_id = root;
    t->menu_type = 0u;
    t->disp_grp = group;
    t->pad06 = 0u;
    t->items_per_page = 8u;
    t->flags = 0u;
    t->parent = parent;
    t->entries = (uint32_t)(uintptr_t)entries;
    t->props48 = (uint32_t)(uintptr_t)props;
    t->tbl_id = tid;
    for (uint32_t i = 0u; i < options; ++i) {
        entries[i].item_val = i;
        entries[i].sub_tbl = 0u;
    }
    entries[options].item_val = 0x7FFFFFFEu;
    entries[options].sub_tbl = 0u;
    set_sentinel_props(&props[options]);
}

static LM void set_folder_name(volatile LutMenuShared *ms, uint32_t folder) {
    const char *s = g_folder_labels[folder < XT4_LUT_MAX_FOLDERS ? folder : 0u];
    for (uint32_t i = 0u; i < 6u; ++i) {
        char c = s[i];
        ms->folder_name[i] = c;
        if (c == '\0') break;
    }
}

static LM void set_file_table(uint32_t count) {
    if (count == 0u) {
        g_file_entries[0].item_val = 0u;
        g_file_entries[0].sub_tbl = 0u;
        set_file_option_props(&g_file_props[0], k_no_file);
        g_file_entries[1].item_val = 0x7FFFFFFEu;
        g_file_entries[1].sub_tbl = 0u;
        set_sentinel_props(&g_file_props[1]);
    } else {
        for (uint32_t i = 0u; i < count; ++i) {
            g_file_entries[i].item_val = i;
            g_file_entries[i].sub_tbl = 0u;
            set_file_option_props(&g_file_props[i], g_file_labels[i]);
        }
        g_file_entries[count].item_val = 0x7FFFFFFEu;
        g_file_entries[count].sub_tbl = 0u;
        set_sentinel_props(&g_file_props[count]);
    }
    dcache_clean_range(g_file_entries, sizeof(g_file_entries));
    dcache_clean_range(g_file_props, sizeof(g_file_props));
}

static LM void init_folder_labels(void) {
    for (uint32_t i = 0u; i < XT4_LUT_MAX_FOLDERS; ++i) {
        uint32_t n = i + 1u;
        g_folder_labels[i][0] = 'L';
        g_folder_labels[i][1] = 'T';
        if (n < 10u) {
            g_folder_labels[i][2] = (char)('0' + n);
            g_folder_labels[i][3] = 0;
            g_folder_labels[i][4] = 0;
        } else {
            g_folder_labels[i][2] = (char)('0' + (n / 10u));
            g_folder_labels[i][3] = (char)('0' + (n % 10u));
            g_folder_labels[i][4] = 0;
        }
    }
}

/* Kept in the free gap between AF text and the AF hook stubs.  It builds both
 * the IQ mode-row subtable and the three inserted IQ rows. */
static LE __attribute__((noinline)) void init_iq_and_mode_rows(void) {
    build_child_table(&g_lut_mode_table, 0x58u, XT4_IQ_TABLE,
                      XT4_LUT_MODE_GRP, XT4_LUT_MODE_TID,
                      g_lut_mode_entries, g_lut_mode_props, 3u);
    set_option_props(&g_lut_mode_props[0], k_mode_off);
    set_option_props(&g_lut_mode_props[1], k_mode_display);
    set_option_props(&g_lut_mode_props[2], k_mode_stills);

    const volatile MenuEntry *src_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_IQ_ENTRIES;
    const volatile MenuProps *src_p =
        (const volatile MenuProps *)(uintptr_t)XT4_IQ_PROPS;
    uint32_t d = 0u;
    for (uint32_t i = 0u; i < 4u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }
    g_iq_entries[d].item_val = XT4_LUT_ROW_MODE;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_lut_mode_table;
    set_parent_props(&g_iq_props[d], k_film_custom);
    d++;
    g_iq_entries[d].item_val = XT4_LUT_ROW_FOLDER;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_folder_table;
    set_parent_props(&g_iq_props[d], k_row_folder);
    d++;
    g_iq_entries[d].item_val = XT4_LUT_ROW_FILE;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_file_table;
    set_parent_props(&g_iq_props[d], k_row_file);
    d++;
    for (uint32_t i = 4u; i < XT4_IQ_REAL_ROWS + 1u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }
    dcache_clean_range(&g_lut_mode_table, sizeof(g_lut_mode_table));
    dcache_clean_range(g_lut_mode_entries, sizeof(g_lut_mode_entries));
    dcache_clean_range(g_lut_mode_props, sizeof(g_lut_mode_props));
}

static LM_HOOK __attribute__((noinline)) void init_movie_iq_rows(void) {
    build_child_table(&g_movie_mode_table, 0x5Fu, XT4_IQ_MOVIE_TABLE,
                      XT4_LUT_MODE_MOVIE_GRP, XT4_LUT_MODE_MOVIE_TID,
                      g_lut_mode_entries, g_lut_mode_props, 3u);
    build_child_table(&g_movie_folder_table, 0x5Fu, XT4_IQ_MOVIE_TABLE,
                      XT4_FOLDER_GRP, 0x4E1u,
                      g_folder_entries, g_folder_props, XT4_LUT_MAX_FOLDERS);
    build_child_table(&g_movie_file_table, 0x5Fu, XT4_IQ_MOVIE_TABLE,
                      XT4_FILE_GRP, 0x4E2u, g_file_entries, g_file_props, 1u);
    const volatile MenuEntry *mv_e =
        (const volatile MenuEntry *)(uintptr_t)XT4_IQ_MOVIE_ENTRIES;
    const volatile MenuProps *mv_p =
        (const volatile MenuProps *)(uintptr_t)XT4_IQ_MOVIE_PROPS;
    uint32_t d = 0u;
    for (uint32_t i = 0u; i < 4u; ++i, ++d) {
        g_iq_movie_entries[d].item_val = mv_e[i].item_val;
        g_iq_movie_entries[d].sub_tbl = mv_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_movie_props[d].w[w] = mv_p[i].w[w];
    }
    g_iq_movie_entries[d].item_val = XT4_LUT_ROW_MODE;
    g_iq_movie_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_movie_mode_table;
    set_parent_props(&g_iq_movie_props[d], k_film_custom);
    d++;
    g_iq_movie_entries[d].item_val = XT4_LUT_ROW_FOLDER;
    g_iq_movie_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_movie_folder_table;
    set_parent_props(&g_iq_movie_props[d], k_row_folder);
    d++;
    g_iq_movie_entries[d].item_val = XT4_LUT_ROW_FILE;
    g_iq_movie_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_movie_file_table;
    set_parent_props(&g_iq_movie_props[d], k_row_file);
    d++;
    for (uint32_t i = 4u; i < XT4_IQ_MOVIE_REAL_ROWS + 1u; ++i, ++d) {
        g_iq_movie_entries[d].item_val = mv_e[i].item_val;
        g_iq_movie_entries[d].sub_tbl = mv_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_movie_props[d].w[w] = mv_p[i].w[w];
    }
    dcache_clean_range(g_iq_movie_entries, sizeof(g_iq_movie_entries));
    dcache_clean_range(g_iq_movie_props, sizeof(g_iq_movie_props));
    dcache_clean_range(&g_movie_mode_table, sizeof(g_movie_mode_table));
    dcache_clean_range(&g_movie_folder_table, sizeof(g_movie_folder_table));
    dcache_clean_range(&g_movie_file_table, sizeof(g_movie_file_table));
}

#ifdef GFX_AI_AF_MENU
/* Pass both the existing LUT commit callback and the live file table to the
 * fixed AI installer without adding code to the tight LUT init section. */
typedef struct {
    void *commit_cb;
    void *file_table;
} AiLutInfo;
const AiLutInfo __attribute__((used, section(".rodata.film_extra")))
    g_ai_lut_info = {
        (void *)(uintptr_t)&gfx_lut_menu_commit_hook,
        (void *)(uintptr_t)&g_file_table,
    };
typedef struct {
    uint32_t set_mode;
    uint32_t menu_get;
    uint32_t menu_install;
} AiMenuAbi;
const AiMenuAbi __attribute__((used, section(".rodata.film_extra")))
    gfx_ai_menu_abi = {
        GFX_AI_AF_FIXED_SET_MODE,
        GFX_AI_AF_FIXED_MENU_GET_HOOK,
        GFX_AI_AF_FIXED_MENU_INSTALL,
    };
#endif

LM void gfx_lut_menu_init(void) {
    if (__atomic_exchange_n(&g_lut_menu_dbg[15], 1u, __ATOMIC_ACQ_REL) != 0u) return;
    init_folder_labels();
    for (uint32_t i = 0u; i < XT4_LUT_MAX_FOLDERS; ++i)
        set_option_props(&g_folder_props[i], g_folder_labels[i]);
    build_child_table(&g_folder_table, 0x58u, XT4_IQ_TABLE,
                      XT4_FOLDER_GRP, 0x4E1u,
                      g_folder_entries, g_folder_props, XT4_LUT_MAX_FOLDERS);
    for (uint32_t i = 0u; i < XT4_LUT_MAX_FILES; ++i) g_file_labels[i][0] = '\0';
    for (uint32_t i = 0u; i < 65u; ++i) { g_file_entries[i].item_val = 0; g_file_entries[i].sub_tbl = 0; }
    set_file_table(0u);
    build_child_table(&g_file_table, 0x58u, XT4_IQ_TABLE,
                      XT4_FILE_GRP, 0x4E2u, g_file_entries, g_file_props, 1u);
    init_film_tables();
    init_iq_and_mode_rows();
    init_movie_iq_rows();
    g_file_table.menu_type = 2u;
    g_movie_file_table.menu_type = 2u;
#ifdef GFX_AI_AF_MENU
    ((void (*)(void *))(uintptr_t)GFX_AI_AF_FIXED_MENU_INSTALL)(
        (void *)(uintptr_t)&g_ai_lut_info);
#endif

    volatile LutMenuShared *ms = menu_state();
    /* Default the still side's CUSTOM 3D LUT to STILLS + DISPLAY.  The LUT
     * task auto-scans LT1 and loads file 0 when mode != OFF, so the default
     * is actually applied to live view and still capture rather than merely
     * shown in the menu.  The movie side keeps its independent OFF default;
     * the user can still select OFF or DISPLAY ONLY from either menu. */
    g_film_extension = XT4_FILM_EXT_CUSTOM;
    g_film_extension_movie = XT4_FILM_EXT_STOCK;
    g_film_mode_still = XT4_LUT_MODE_STILLS_DISPLAY;
    g_film_mode_movie = XT4_LUT_MODE_OFF;
    /* Force the first stock film update to pass its cached-equality check so
     * the default STILLS + DISPLAY selection is actually applied to the
     * monitor/still LUT lookups at boot (not only shown in the menu). */
    g_film_force_refresh = 1u;
    g_film_active_movie = 0u;
    for (uint32_t i = 0u; i < XT4_FILM_BKT_SLOTS; ++i)
        g_film_extension_bkt[i] = XT4_FILM_EXT_STOCK;
    g_film_extension_raw = XT4_FILM_EXT_STOCK;
    zero_bytes((void *)ms, sizeof(*ms));
    ms->mode = XT4_LUT_MODE_STILLS_DISPLAY;
    ms->folder = 0u;
    ms->file = 0u;
    ms->file_count = 0u;
    ms->generation = 1u;
#ifdef GFX_AI_AF_MENU
    /* Defer the first folder scan until the LUT menu or its shortcut is used;
     * this removes the boot-time FileX scan and LUT file preload from startup. */
    ms->scan_pending = 0u;
    g_lut_menu_touched = 0u;
#else
    ms->scan_pending = 1u;
#endif
    set_folder_name(ms, 0u);
    ms->file_name[0] = '\0';
    /* Publish the magic last so the LUT task never acts on a half-written
     * block during startup. */
    ms->magic = XT4_LUT_MENU_MAGIC;
    dcache_clean_inv_range((void *)ms, sizeof(*ms));

    dcache_clean_range(g_iq_entries, sizeof(g_iq_entries));
    dcache_clean_range(g_iq_props, sizeof(g_iq_props));
    dcache_clean_range(&g_folder_table, sizeof(g_folder_table));
    dcache_clean_range(&g_file_table, sizeof(g_file_table));
    dcache_clean_range(g_film_entries, sizeof(g_film_entries));
    dcache_clean_range(g_film_props, sizeof(g_film_props));
    dcache_clean_range(g_film_movie_entries, sizeof(g_film_movie_entries));
    dcache_clean_range(g_film_movie_props, sizeof(g_film_movie_props));
    dcache_clean_range(g_film_fn_entries, sizeof(g_film_fn_entries));
    dcache_clean_range(g_film_fn_props, sizeof(g_film_fn_props));
    dcache_clean_range(g_film_movie_fn_entries, sizeof(g_film_movie_fn_entries));
    dcache_clean_range(g_film_movie_fn_props, sizeof(g_film_movie_fn_props));
    dcache_clean_range(g_film_flat_entries, sizeof(g_film_flat_entries));
    dcache_clean_range(g_film_flat_still_props, sizeof(g_film_flat_still_props));
    dcache_clean_range(g_film_flat_movie_props, sizeof(g_film_flat_movie_props));
    dcache_clean_range(g_film_bkt_props, sizeof(g_film_bkt_props));
    dcache_clean_range(g_raw_entries, sizeof(g_raw_entries));
    dcache_clean_range(g_raw_props, sizeof(g_raw_props));
    dcache_clean_range(g_folder_entries, sizeof(g_folder_entries));
    dcache_clean_range(g_folder_props, sizeof(g_folder_props));
    dcache_clean_range(g_folder_labels, sizeof(g_folder_labels));
    g_lut_menu_dbg[0] = 1u;
    g_lut_menu_dbg[9] = 9u;
}

static LM uint32_t is_custom_row(uint32_t item) {
#ifdef GFX_AI_AF_MENU
    /* 0x1E3..0x1E5 are film-row items in other groups, never AF/MF items. */
    return item >= XT4_LUT_ROW_BASE && item <= XT4_AI_ROW_MODE;
#else
    return item >= XT4_LUT_ROW_BASE && item <= XT4_LUT_ROW_BASE + 2u;
#endif
}

static LM uint32_t is_film_extra(uint32_t item) {
    return item == XT4_FILM_CUSTOM_ITEM || item == XT4_FILM_RA_ITEM ||
           item == XT4_FILM_NN_ITEM;
}

static LM uint32_t is_film_group(uint32_t group) {
    return group == XT4_FILM_STILL_GRP || group == XT4_FILM_MOVIE_GRP ||
           group == XT4_RAW_GROUP ||
           (group >= XT4_FILM_BKT_FIRST && group <= XT4_FILM_BKT_LAST);
}

static LM volatile uint32_t *film_extension_ptr(uint32_t group) {
    if (group == XT4_FILM_MOVIE_GRP) return &g_film_extension_movie;
    if (group == XT4_RAW_GROUP) return &g_film_extension_raw;
    if (group >= XT4_FILM_BKT_FIRST && group <= XT4_FILM_BKT_LAST)
        return &g_film_extension_bkt[group - XT4_FILM_BKT_FIRST];
    return &g_film_extension;
}

static LM uint32_t is_custom_group(uint32_t group, uint32_t *count) {
    volatile LutMenuShared *ms = menu_state();
    if (group == XT4_FOLDER_GRP) { *count = XT4_LUT_MAX_FOLDERS; return 1u; }
    if (group == XT4_FILE_GRP) { *count = ms->file_count; return 1u; }
    if (group == XT4_LUT_MODE_GRP || group == XT4_LUT_MODE_MOVIE_GRP) {
        *count = 3u;
        return 1u;
    }
#ifdef GFX_AI_AF_MENU
    if (group == XT4_AI_MODE_GRP) {
        *count = 3u;
        return 1u;
    }
#endif
    return 0u;
}

#ifdef GFX_AI_AF_MENU
static LM __attribute__((noinline)) void lut_menu_touch(volatile LutMenuShared *ms) {
    if (g_lut_menu_touched) return;
    ms->scan_request = 1u;
    /* Callers immediately invoke sync_shared(), which cleans/invalidates the
     * whole shared block for the LUT task. */
}
#endif

static LM void sync_shared(void) {
    dcache_clean_inv_range((void *)menu_state(), sizeof(LutMenuShared));
}

uint32_t gfx_lut_menu_pred_hook(uint32_t group, uint32_t item, uint32_t *out) {
    g_lut_menu_dbg[1]++;
#ifdef GFX_AI_AF_MENU
    /* The stock Q-grid predicate maps grid IDs 0x84/0x117 to unrelated
     * shooting-mode settings (0x3CF/0x3D6).  Those checks can disable our
     * tiles in real camera states even though their own subtables are
     * editable.  Claim only these two exact grid IDs; all other stock Q
     * grid items continue through the original predicate. */
    if (group == 9u && (item == XT4_AI_QGRID_AI || item == XT4_AI_QGRID_LUT)) {
        if (out) *out = 0u;
        return 1u;
    }
    /* Refresh the fixed-count Q proxy before its item predicates run. */
    if (group == XT4_FILE_GRP) {
        uint32_t ignored = 0u;
        (void)((uint32_t (*)(uint32_t, uint32_t *))(uintptr_t)
               GFX_AI_AF_FIXED_MENU_GET_HOOK)(group, &ignored);
    }
#endif
    if (is_film_group(group)) {
        g_lut_menu_dbg[12]++;
        if (is_film_extra(item)) {
            if (out) *out = 0u;
            return 1u;
        }
        return 0u;
    }
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = 0u;
        return 1u;
    }
    uint32_t count = 0u;
    if (group == XT4_FOLDER_GRP || group == XT4_FILE_GRP)
        sync_shared();
    if (is_custom_group(group, &count)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = (item < count || (group == XT4_FILE_GRP && count == 0u && item == 0u)) ? 0u : 3u;
        return 1u;
    }
    return 0u;
}

LM_HOOK uint32_t gfx_lut_menu_get_hook(uint32_t group, uint32_t *out) {
    volatile LutMenuShared *ms = menu_state();
    if (is_film_group(group)) {
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[12]++;
#endif
        sync_shared();
        uint32_t ext = *film_extension_ptr(group);
        if (ext >= XT4_FILM_EXT_CUSTOM && ext <= XT4_FILM_EXT_NN) {
            if (out) *out = 0x1E2u + ext;
            return 1u;
        }
        return 0u;
    }
#ifdef GFX_AI_AF_MENU
    {
        uint32_t handled = ((uint32_t (*)(uint32_t, uint32_t *))(uintptr_t)
                            GFX_AI_AF_FIXED_MENU_GET_HOOK)(group, out);
        if (handled) return handled;
    }
#endif
    if (group == XT4_LUT_MODE_GRP || group == XT4_LUT_MODE_MOVIE_GRP) {
        sync_shared();
        if (out) *out = group == XT4_LUT_MODE_MOVIE_GRP ?
            g_film_mode_movie : g_film_mode_still;
        return 1u;
    }
    if (group == XT4_FOLDER_GRP) {
        g_lut_menu_dbg[4]++;
#ifdef GFX_AI_AF_MENU
        lut_menu_touch(ms);
#endif
        sync_shared();
        if (out) *out = ms->folder;
        return 1u;
    }
    if (group == XT4_FILE_GRP) {
        g_lut_menu_dbg[4]++;
#ifdef GFX_AI_AF_MENU
        lut_menu_touch(ms);
#endif
        sync_shared();
        if (out) *out = ms->file;
        return 1u;
    }
    return 0u;
}

LUT_FILM_GATE static __attribute__((noinline)) uint32_t film_extra_gate(
    uint32_t mode, uint32_t group, uint32_t item, uint32_t *out) {
    uint32_t shooting = group == XT4_FILM_STILL_GRP ||
                        group == XT4_FILM_MOVIE_GRP;
    uint32_t allowed = (mode == 1u ||
                        (shooting && (mode == 2u || mode == 3u))) ? 1u : 0u;
    if (out) *out = allowed;
    return 1u;
}

/* Called at the stock BL 0x0228AC98 -> 0x02289808.  That function compares
 * the request film byte at [r0+0x88] with its cached value and returns early
 * when they match.  Extension-only changes keep the same PROVIA backing, so
 * consume one pending marker and enter the original update at 0x02289820
 * (after the equality check) for the next allowed (r1 != 0) update. */
LM_TASK __attribute__((naked, used, noinline)) void gfx_film_change_notify_entry(void) {
    __asm__ volatile(
        "cmp r1, #0\n"
        "beq 1f\n"
        "ldr r2, =g_film_force_refresh\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "beq 1f\n"
        "ldr r3, =g_film_force_refresh\n"
        "mov r2, #0\n"
        "str r2, [r3]\n"
        "push {r0, r1, r2, lr}\n"
        "sub sp, sp, #8\n"
        "mov r2, #1\n"
        "str r2, [sp]\n"
        "mov r0, #0xC5\n"
        "ldr r1, [sp, #12]\n"
        "ldr r2, [sp, #8]\n"
        "ldrb r3, [r2, #0x88]\n"
        "movw r12, #0x5a58\n"
        "movt r12, #0x89\n"
        "blx r12\n"
        "add sp, sp, #8\n"
        "pop {r0, r1, r2, lr}\n"
        "ldrb r2, [r0, #0x88]\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x02289820\n"
        "1:\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x02289808\n"
    );
}

LM_HOOK uint32_t gfx_lut_menu_gate_hook(uint32_t mode, uint32_t group, uint32_t item, uint32_t *out) {
#ifdef GFX_AI_AF_MENU
    g_lut_menu_dbg[6]++;
#else
    g_lut_menu_dbg[5]++;
#endif
#ifdef GFX_AI_AF_MENU
    /* Fn assignment gates otherwise call the stock converter directly.  Accept
     * our two synthetic Fn candidates before the stock path reaches it. */
    if ((uint32_t)(group - 0x416u) <= (0x42Du - 0x416u) &&
        (uint32_t)(item - 0x69u) <= 1u) {
        if (out) *out = 1u;
        return 1u;
    }
#endif
    if (is_film_group(group)) {
        g_lut_menu_dbg[12]++;
        if (is_film_extra(item))
            return film_extra_gate(mode, group, item, out);
        return 0u;
    }
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[6]++;
#endif
        if (out) *out = 0u;
        return 1u;
    }
    uint32_t count = 0u;
    if (group == XT4_FOLDER_GRP || group == XT4_FILE_GRP)
        sync_shared();
    if (is_custom_group(group, &count)) {
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[6]++;
#endif
        uint32_t valid = item < count || (group == XT4_FILE_GRP && count == 0u && item == 0u);
        if (out) *out = (valid && mode == 1u) ? 1u : 0u;
        return 1u;
    }
    return 0u;
}

LE uint32_t gfx_lut_menu_commit_hook(uint32_t group, uint32_t item) {
#ifndef GFX_AI_AF_MENU
    g_lut_menu_dbg[7]++;
#endif
#ifdef GFX_AI_AF_MENU
    g_lut_menu_dbg[8]++;
#endif
    sync_shared();
    volatile LutMenuShared *ms = menu_state();
    if (is_film_group(group)) {
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[13]++;
        g_lut_menu_dbg[14] = item;
#endif
        uint32_t movie = group == XT4_FILM_MOVIE_GRP ? 1u : 0u;
        uint32_t bkt = group >= XT4_FILM_BKT_FIRST &&
                       group <= XT4_FILM_BKT_LAST;
        uint32_t passive = bkt || group == XT4_RAW_GROUP;
        volatile uint32_t *extp = film_extension_ptr(group);
        uint32_t old_ext = *extp;
        if (is_film_extra(item)) {
            uint32_t ext = XT4_FILM_EXT_STOCK;
            if (item == XT4_FILM_CUSTOM_ITEM) ext = XT4_FILM_EXT_CUSTOM;
            else if (item == XT4_FILM_RA_ITEM) ext = XT4_FILM_EXT_RA;
            else if (item == XT4_FILM_NN_ITEM) ext = XT4_FILM_EXT_NN;
            uint32_t mode = ext == XT4_FILM_EXT_CUSTOM ?
                XT4_LUT_MODE_STILLS_DISPLAY : XT4_LUT_MODE_OFF;
            *extp = ext;
            if (passive) {
                /* BKT slots are applied per exposure; the active shooting
                 * state and shared LUT mode are not changed by this menu. */
            } else if (movie) {
                g_film_mode_movie = mode;
                g_film_active_movie = 1u;
            } else {
                g_film_mode_still = mode;
                g_film_active_movie = 0u;
            }
            if (!passive && (old_ext != ext || ms->mode != mode)) {
                ms->mode = mode;
                ms->monitor_refresh = 1u;
                g_film_force_refresh = 1u;
                dcache_clean_inv_range((void *)ms, sizeof(*ms));
            }
            /* Let the original commit continue with legal item 0 (PROVIA).
             * BKT/RAW stay passive; still/movie later pass the stock gate
             * (mode 2/3) and reach the setting propagation needed by live
             * view.  The extension state above still routes the next render
             * request to CUSTOM/RA/NN. */
            return passive ? 1u : 2u;
        }
        *extp = XT4_FILM_EXT_STOCK;
        if (!passive && old_ext != XT4_FILM_EXT_STOCK) {
            g_film_force_refresh = 1u;
            ms->monitor_refresh = 1u;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
        uint32_t target_mode = movie ? g_film_mode_movie : g_film_mode_still;
        uint32_t idle_mode = target_mode == XT4_LUT_MODE_DISPLAY_ONLY ?
            XT4_LUT_MODE_DISPLAY_ONLY : XT4_LUT_MODE_OFF;
        if (passive) {
            /* No active-mode transition for a bracket slot. */
        } else if (movie) {
            g_film_mode_movie = idle_mode;
            g_film_active_movie = 1u;
        } else {
            g_film_mode_still = idle_mode;
            g_film_active_movie = 0u;
        }
        if (!passive && ms->mode != idle_mode) {
            ms->mode = idle_mode;
            ms->monitor_refresh = 1u;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
        return 0u;
    }
#ifdef GFX_AI_AF_MENU
    if (group == XT4_AI_MODE_GRP && item < 3u) {
        (void)((uint32_t (*)(uint32_t))(uintptr_t)
               GFX_AI_AF_FIXED_SET_MODE)(item);
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[8]++;
#endif
        return 1u;
    }
#endif
    if (group == XT4_FILM_STILL_SUB_A || group == XT4_FILM_STILL_SUB_B) {
        uint32_t idle_mode = g_film_mode_still == XT4_LUT_MODE_DISPLAY_ONLY ?
            XT4_LUT_MODE_DISPLAY_ONLY : XT4_LUT_MODE_OFF;
        g_film_extension = XT4_FILM_EXT_STOCK;
        g_film_mode_still = idle_mode;
        g_film_active_movie = 0u;
        if (ms->mode != idle_mode) {
            ms->mode = idle_mode;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
    }
    if (group == XT4_FILM_MOVIE_SUB_A || group == XT4_FILM_MOVIE_SUB_B) {
        uint32_t idle_mode = g_film_mode_movie == XT4_LUT_MODE_DISPLAY_ONLY ?
            XT4_LUT_MODE_DISPLAY_ONLY : XT4_LUT_MODE_OFF;
        g_film_extension_movie = XT4_FILM_EXT_STOCK;
        g_film_mode_movie = idle_mode;
        g_film_active_movie = 1u;
        if (ms->mode != idle_mode) {
            ms->mode = idle_mode;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
    }
    if ((group == XT4_LUT_MODE_GRP || group == XT4_LUT_MODE_MOVIE_GRP) &&
        item < 3u) {
        uint32_t movie = group == XT4_LUT_MODE_MOVIE_GRP ? 1u : 0u;
        volatile uint32_t *extp = movie ? &g_film_extension_movie :
                                          &g_film_extension;
        uint32_t old_ext = *extp;
        uint32_t old_mode = movie ? g_film_mode_movie : g_film_mode_still;
        uint32_t mode = item;
        if (item == 2u) {
            *extp = XT4_FILM_EXT_CUSTOM;
        } else {
            *extp = XT4_FILM_EXT_STOCK;
        }
        if (movie) {
            g_film_mode_movie = mode;
            g_film_active_movie = 1u;
        } else {
            g_film_mode_still = mode;
            g_film_active_movie = 0u;
        }
        if (old_ext != *extp || old_mode != mode || ms->mode != mode) {
            ms->mode = mode;
            ms->monitor_refresh = 1u;
            g_film_force_refresh = 1u;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[8]++;
#endif
        return 1u;
    }
    if (group == XT4_FOLDER_GRP && item < XT4_LUT_MAX_FOLDERS) {
#ifdef GFX_AI_AF_MENU
        lut_publish_lock();
#endif
        if (ms->folder != item) {
            ms->folder = item;
            set_folder_name(ms, item);
            ms->file = 0u;
            ms->file_count = 0u;
            ms->file_name[0] = '\0';
            ms->scan_pending = 1u;
            ms->generation++;
            set_file_table(0u);
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
#ifdef GFX_AI_AF_MENU
        lut_publish_unlock();
#endif
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[8]++;
#endif
        return 1u;
    }
    if (group == XT4_FILE_GRP) {
#ifdef GFX_AI_AF_MENU
        lut_publish_lock();
#endif
        if (ms->file_count != 0u && item < ms->file_count && ms->file != item) {
            ms->file = item;
            text_copy((char *)ms->file_name, g_file_labels[item], XT4_LUT_NAME_BYTES);
            ms->generation++;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
#ifdef GFX_AI_AF_MENU
        lut_publish_unlock();
#endif
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[8]++;
#endif
        return 1u;
    }
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
#ifndef GFX_AI_AF_MENU
        g_lut_menu_dbg[8]++;
#endif
        return 1u;
    }
    return 0u;
}

static LM_TASK void find_cb(int32_t status) {
    g_find_status = (uint32_t)status;
    __atomic_store_n(&g_find_done, 1u, __ATOMIC_RELEASE);
}

static LM int find_wait(void) {
    for (uint32_t i = 0u; i < 2000u; ++i) {
        if (__atomic_load_n(&g_find_done, __ATOMIC_ACQUIRE)) return 1;
        (void)XT4_SLEEP_MS(1u);
    }
    return 0;
}

static LM int name_cmp(const char *a, const char *b) {
    for (;;) {
        char x = *a++, y = *b++;
        if (x >= 'a' && x <= 'z') x = (char)(x - 32);
        if (y >= 'a' && y <= 'z') y = (char)(y - 32);
        if (x != y) return (int)(unsigned char)x - (int)(unsigned char)y;
        if (x == '\0') return 0;
    }
}

static LM void sort_file_labels(uint32_t count) {
    char tmp[XT4_LUT_NAME_BYTES];
    for (uint32_t i = 1u; i < count; ++i) {
        text_copy(tmp, g_file_labels[i], sizeof(tmp));
        uint32_t j = i;
        while (j > 0u && name_cmp(g_file_labels[j - 1u], tmp) > 0) {
            text_copy(g_file_labels[j], g_file_labels[j - 1u], XT4_LUT_NAME_BYTES);
            j--;
        }
        text_copy(g_file_labels[j], tmp, XT4_LUT_NAME_BYTES);
    }
}

static LM int scan_folder(uint32_t folder, uint32_t *out_count) {
    *out_count = 0u;
#ifdef GFX_AI_AF_MENU
    if (XT4_FS_MOUNTED('A') != 4u) return -2;
#else
    if (XT4_FS_MOUNTED('A') != 4u) return 0;
#endif
    int locked = 0;
    for (uint32_t i = 0u; i < 1000u; ++i) {
        int r = gfx_card_lock_try();
        if (r > 0) { locked = 1; break; }
        if (r < 0) return -1;
        (void)XT4_SLEEP_MS(1u);
    }
    if (!locked) return -1;
    char dir[12];
    dir[0] = 'A'; dir[1] = ':'; dir[2] = '\\';
    const char *ln = g_folder_labels[folder];
    for (uint32_t i = 0u; i < 5u; ++i) dir[3u + i] = ln[i];
    uint32_t count = 0u;
    for (uint32_t i = 0u; i < 128u; ++i) {
        for (uint32_t k = 0u; k < sizeof(g_find_entry); ++k) g_find_entry[k] = 0u;
        dcache_clean_range(g_find_entry, sizeof(g_find_entry));
        g_find_done = 0u;
        g_find_status = 0xFFFFFFFFu;
        if (i == 0u)
            XT4_FS_FIND_FIRST('A', find_cb, g_find_entry, dir, k_scan_pattern);
        else
            XT4_FS_FIND_NEXT('A', find_cb, g_find_entry);
        if (!find_wait()) {
            gfx_card_lock_poison();
            return -1;
        }
        dcache_clean_inv_range(g_find_entry, sizeof(g_find_entry));
        if (g_find_status != 0u) break;
        if ((g_find_entry[0x30] & 0x10u) != 0u) continue;
        uint32_t n = 0u;
        while (n < 191u && g_find_entry[n] != 0u) n++;
        uint32_t at = 0u;
        for (uint32_t k = 0u; k < n; ++k)
            if (g_find_entry[k] == '\\' || g_find_entry[k] == '/') at = k + 1u;
        uint32_t len = n - at;
        if (len < 5u || len > 47u) continue;
        const char *leaf = (const char *)g_find_entry + at;
        if (leaf[0] == '.' && leaf[1] == '_') continue;
        if ((leaf[len - 4u] | 0x20) != '.' || (leaf[len - 3u] | 0x20) != 'c' ||
            (leaf[len - 2u] | 0x20) != 'u' || (leaf[len - 1u] | 0x20) != 'b') continue;
        int dup = 0;
        for (uint32_t k = 0u; k < count; ++k)
            if (text_eq_ci(g_file_labels[k], leaf)) { dup = 1; break; }
        if (dup) continue;
        if (count < XT4_LUT_MAX_FILES) {
            for (uint32_t k = 0u; k < len; ++k) g_file_labels[count][k] = leaf[k];
            g_file_labels[count][len] = '\0';
            count++;
        }
    }
    gfx_card_lock_release();
    sort_file_labels(count);
    *out_count = count;
    return 0;
}

/* Kept in the film-extra gap so the tightly packed LUT task section does not
 * grow past its 0xA60-byte linker limit.  When the LUT task finishes loading
 * it raises monitor_refresh; this asks the stock film-update path for one
 * forced refresh so a cold-boot STILLS + DISPLAY default is actually applied
 * without a menu interaction. */
__attribute__((noinline)) static void request_default_lut_refresh(
        volatile LutMenuShared *ms) {
    if (ms->monitor_refresh != 0u)
        g_film_force_refresh = 1u;
}

LM_TASK void gfx_lut_menu_task(void) {
    volatile LutMenuShared *ms = menu_state();
    sync_shared();
    request_default_lut_refresh(ms);
    if (ms->magic != XT4_LUT_MENU_MAGIC || ms->scan_pending == 0u) return;
    uint32_t folder = ms->folder;
    if (folder >= XT4_LUT_MAX_FOLDERS) { ms->scan_pending = 0u; return; }
    uint32_t count = 0u;
    int rc = scan_folder(folder, &count);
    if (rc != 0) return;
    sync_shared();
    if (ms->folder != folder) return;
#ifdef GFX_AI_AF_MENU
    lut_publish_lock();
    if (ms->magic != XT4_LUT_MENU_MAGIC || ms->folder != folder ||
        ms->scan_pending == 0u) {
        lut_publish_unlock();
        return;
    }
#endif
    set_file_table(count);
    if (count != 0u) {
        uint32_t file = ms->file < count ? ms->file : 0u;
        ms->file = file;
        text_copy((char *)ms->file_name, g_file_labels[file], XT4_LUT_NAME_BYTES);
    } else {
        ms->file = 0u;
        ms->file_name[0] = '\0';
    }
    ms->file_count = count;
    ms->scan_pending = 0u;
    ms->generation++;
    dcache_clean_inv_range((void *)ms, sizeof(*ms));
#ifdef GFX_AI_AF_MENU
    lut_publish_unlock();
#endif
    g_lut_menu_dbg[10]++;
    g_lut_menu_dbg[11] = count;
#ifdef GFX_AI_AF_MENU
    /* A completed scan owns the published label list.  Do not let the lazy
     * menu touch or the shortcut trigger a second scan while these names are
     * in use. */
    g_lut_menu_touched = 1u;
#endif
}

__attribute__((naked, used, noinline, section(".text.lutmenu_hooks"))) void gfx_lut_menu_pred_entry(void) {
    __asm__ volatile(
        "push {r0-r3, r12, lr}\n"
        "sub sp, sp, #8\n"
        "uxth r0, r0\n"
        "mov r2, sp\n"
        "bl gfx_lut_menu_pred_hook\n"
        "cmp r0, #0\n"
        "bne 1f\n"
        "add sp, sp, #8\n"
        "pop {r0-r3, r12, lr}\n"
        ".word 0xE92D4FF0\n"
        ".word 0xE28DB020\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x02067164\n"
        "1:\n"
        "ldr r0, [sp, #0]\n"
        "add sp, sp, #12\n"
        "pop {r1-r3, r12, pc}\n"
    );
}

__attribute__((naked, used, noinline, section(".text.lutmenu_hooks"))) void gfx_lut_menu_get_entry(void) {
    __asm__ volatile(
        "push {r0-r3, r12, lr}\n"
        "sub sp, sp, #8\n"
        "uxth r0, r0\n"
        "mov r1, sp\n"
        "bl gfx_lut_menu_get_hook\n"
        "cmp r0, #0\n"
        "bne 1f\n"
        "add sp, sp, #8\n"
        "pop {r0-r3, r12, lr}\n"
        ".word 0xE92D4FF0\n"
        ".word 0xE28DB020\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x0205DB60\n"
        "1:\n"
        "ldr r0, [sp, #0]\n"
        "add sp, sp, #12\n"
        "pop {r1-r3, r12, pc}\n"
    );
}

__attribute__((naked, used, noinline, section(".text.lutmenu_hooks"))) void gfx_lut_menu_gate_entry(void) {
    __asm__ volatile(
        "push {r0-r3, r12, lr}\n"
        "sub sp, sp, #8\n"
        "uxth r1, r1\n"
        "mov r3, sp\n"
        "bl gfx_lut_menu_gate_hook\n"
        "cmp r0, #0\n"
        "bne 1f\n"
        "add sp, sp, #8\n"
        "pop {r0-r3, r12, lr}\n"
        ".word 0xE92D4830\n"
        ".word 0xE28DB00C\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x0205BE54\n"
        "1:\n"
        "ldr r0, [sp, #0]\n"
        "add sp, sp, #12\n"
        "pop {r1-r3, r12, pc}\n"
    );
}

__attribute__((naked, used, noinline, section(".text.lutmenu_hooks"))) void gfx_lut_menu_commit_entry(void) {
    __asm__ volatile(
        "push {r0-r3, r12, lr}\n"
        "uxth r0, r0\n"
        "bl gfx_lut_menu_commit_hook\n"
        "cmp r0, #1\n"
        "beq 1f\n"
        "subs r0, r0, #2\n"
        "strge r0, [sp, #4]\n"
        "pop {r0-r3, r12, lr}\n"
        ".word 0xE92D4FF0\n"
        ".word 0xE28DB020\n"
        "ldr pc, [pc, #-4]\n"
        ".word 0x02051804\n"
        "1:\n"
        "pop {r0-r3, r12, pc}\n"
    );
}

/* xt4-212 diverting the stock class producer to 0x01E0F040: keep the
 * original producer class for stock simulations (this restores the stock
 * B&W/SEPIA classes the donor had hijacked), and select the donor's NN/RA
 * identity only for our extra menu entries.  CUSTOM uses the PROVIA class
 * (5) so it keeps a normal colour/direct-LUT path independent of the
 * previously selected film simulation. */
__attribute__((naked, used, noinline))
void gfx_film_virtual_branch_entry(void) {
    __asm__ volatile(
        "str r2, [sp, #-12]!\n"
        "str lr, [sp, #8]\n"
        "ldr r2, =g_raw_engine_depth\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "beq 15f\n"
        "ldr r2, =g_film_extension_raw\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "bne 14f\n"
        "15:\n"
        "sub r12, r0, #0x5a\n"
        "ldrb r12, [r12, #0x48]\n"
        "cmp r12, #2\n"
        "bne 10f\n"
        "ldr r2, =g_film_extension_movie\n"
        "b 11f\n"
        "10:\n"
        "ldr r2, =g_film_extension\n"
        "b 11f\n"
        "14:\n"
        "ldr r2, =g_film_extension_raw\n"
        "11:\n"
        "ldr r2, [r2]\n"
        "ldr r12, =g_film_active_extension\n"
        "str r2, [r12]\n"
        "cmp r2, #0\n"
        "beq 5f\n"
        "cmp r2, #1\n"
        "beq 1f\n"
        "cmp r2, #3\n"
        "bhi 5f\n"
        "mov r3, #10\n"
        "rsb r2, r2, #4\n"
        "strb r2, [r0, #0x1b]\n"
        "strb r3, [r0]\n"
        "b 4f\n"
        "1:\n"
        "mov r3, #5\n"
        "mov r2, #0\n"
        "strb r2, [r0, #0x1b]\n"
        "strb r3, [r0]\n"
        "b 4f\n"
        "5:\n"
        "mov r2, #0\n"
        "strb r2, [r0, #0x1b]\n"
        "strb r3, [r0]\n"
        "4:\n"
        "ldr r2, =g_raw_engine_depth\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "beq 16f\n"
        "ldr r2, =g_film_extension_raw\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "bne 12f\n"
        "16:\n"
        "sub r12, r0, #0x5a\n"
        "ldrb r12, [r12, #0x48]\n"
        "cmp r12, #2\n"
        "moveq r12, #1\n"
        "movne r12, #0\n"
        "ldr r2, =g_film_active_movie\n"
        "ldr r2, [r2]\n"
        "cmp r2, r12\n"
        "beq 12f\n"
        "mov r0, r12\n"
        "bl gfx_film_sync_mode\n"
        "12:\n"
        "ldr lr, [sp, #8]\n"
        "ldr r2, [sp], #12\n"
        "ldr pc, =0x02098bb0\n"
        ".ltorg\n"
    );
}

/* In-camera RAW conversion has its own film selector (group 0x677) and
 * independent commit function at 0x020375D4.  For the three synthetic items,
 * store the requested extension and commit legal PROVIA base parameters
 * (item 0) through the original function.  Original items replay unchanged. */
LM __attribute__((naked, used, noinline))
void gfx_film_raw_commit_entry(void) {
    __asm__ volatile(
        "movw r12, #0x677\n"
        "cmp r0, r12\n"
        "bne 1f\n"
        "movw r12, #0x1e3\n"
        "sub r12, r1, r12\n"
        "cmp r12, #2\n"
        "bhi 6f\n"
        "add r2, r12, #1\n"
        "mov r1, #0\n"
        "b 7f\n"
        "6:\n"
        "mov r2, #0\n"
        "7:\n"
        "ldr r3, =g_film_extension_raw\n"
        "str r2, [r3]\n"
        "1:\n"
        ".word 0xE92D4BF0\n"
        ".word 0xE28DB01C\n"
        "ldr pc, =0x020375DC\n"
        ".ltorg\n"
    );
}

/* Both RAW-conversion engine call sites carry ten arguments (r0-r3 plus six
 * words on the stack).  Copy those stack arguments to our own aligned frame
 * and keep the saved registers above the call frame so the original engine
 * observes the exact incoming ABI. */
__attribute__((naked, used, noinline))
uint32_t gfx_film_raw_engine_wrap(void) {
    __asm__ volatile(
        "push {r4,r5,r6,lr}\n"
        "sub sp, sp, #24\n"
        "ldr r4, =g_raw_engine_depth\n"
        "ldr r5, [r4]\n"
        "add r5, r5, #1\n"
        "str r5, [r4]\n"
        "add r4, sp, #40\n"
        "ldmia r4!, {r5,r12,lr}\n"
        "stmia sp, {r5,r12,lr}\n"
        "ldmia r4!, {r5,r12,lr}\n"
        "str r5, [sp, #12]\n"
        "str r12, [sp, #16]\n"
        "str lr, [sp, #20]\n"
        "ldr r12, =0x021A27C8\n"
        "blx r12\n"
        "ldr r4, =g_raw_engine_depth\n"
        "ldr r5, [r4]\n"
        "sub r5, r5, #1\n"
        "str r5, [r4]\n"
        "add sp, sp, #24\n"
        "pop {r4,r5,r6,pc}\n"
        ".ltorg\n"
    );
}

/* Fuji MakerNote 0x1401 FilmMode encoder at 0x0221D1B0.
 * NN/RA use Fuji's standard 0x0A00/0x0B00 codes.  CUSTOM has no standard
 * profile, so it is tagged as the legal color PROVIA base (0x0000) instead
 * of leaving a donor/B&W code.  All stock simulations run the original. */
LM __attribute__((naked, used, noinline))
void gfx_film_metadata_filmmode_entry(void) {
    __asm__ volatile(
        "ldr r2, =g_film_active_extension\n"
        "ldr r2, [r2]\n"
        "cmp r2, #3\n"
        "bne 1f\n"
        "movw r0, #0x0a00\n"
        "bx lr\n"
        "1:\n"
        "cmp r2, #2\n"
        "bne 2f\n"
        "movw r0, #0x0b00\n"
        "bx lr\n"
        "2:\n"
        "cmp r2, #1\n"
        "bne 3f\n"
        "mov r0, #0\n"
        "bx lr\n"
        "3:\n"
        "str r11, [sp, #-4]!\n"
        "add r11, sp, #0\n"
        "ldr pc, =0x0221d1b8\n"
        ".ltorg\n"
    );
}

/* Fuji MakerNote 0x1003 Saturation encoder at 0x0221CAB4.  The three extra
 * film modes are color simulations, so clear any inherited mono/sepia
 * saturation marker with the standard 0x8000 Film Simulation value. */
__attribute__((naked, used, noinline))
void gfx_film_metadata_saturation_entry(void) {
    __asm__ volatile(
        "ldr r2, =g_film_active_extension\n"
        "ldr r2, [r2]\n"
        "cmp r2, #0\n"
        "beq 1f\n"
        "movw r0, #0x8000\n"
        "bx lr\n"
        "1:\n"
        "str r11, [sp, #-4]!\n"
        "add r11, sp, #0\n"
        "ldr pc, =0x0221cabc\n"
        ".ltorg\n"
    );
}
