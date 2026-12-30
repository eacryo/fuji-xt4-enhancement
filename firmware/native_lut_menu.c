/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 experimental on-camera LUT menu prototype.
 *
 * The X-T4 stock UI uses the same FujiMenuTable / FujiMenuEntry /
 * FujiMenuItemProps layout as the GFX100S menu engine ported by
 * GFX100S-3000LUT.  We extend the stock IMAGE QUALITY table
 * (0x01516fa0) with three parent rows and implement the four menu-engine
 * hooks (pred/get/gate/commit).  This first stage is emulator-only: LUT FILE
 * uses a fixed placeholder list until directory enumeration is added.
 */
#include <stdint.h>
#include <stddef.h>

#define XT4_IQ_TABLE       0x01516FA0u
#define XT4_IQ_ENTRIES     0x01516A60u
#define XT4_IQ_PROPS       0x01516B20u
#define XT4_IQ_REAL_ROWS   23u
#define XT4_IQ_GROUP       9u
#define XT4_IQ_HEADER_MSG  0x356u

#define XT4_LUT_ROW_BASE   0x1E0u
#define XT4_MODE_GRP       0x7D9u
#define XT4_FOLDER_GRP     0x7DAu
#define XT4_FILE_GRP       0x7DBu

typedef struct {
    uint32_t item_val;
    uint32_t sub_tbl;
} MenuEntry;

typedef struct {
    uint32_t w[12];
} MenuProps;

typedef struct {
    uint16_t root_tbl_id;
    uint16_t menu_type;
    uint16_t disp_grp;
    uint16_t pad06;
    uint32_t items_per_page;
    uint32_t flags;
    uint32_t parent;
    uint32_t entries;
    uint32_t props48;
    uint32_t tbl_id;
} MenuTable;

_Static_assert(sizeof(MenuEntry) == 8u, "MenuEntry ABI");
_Static_assert(sizeof(MenuProps) == 48u, "MenuProps ABI");
_Static_assert(sizeof(MenuTable) == 32u, "MenuTable ABI");

MenuEntry g_iq_entries[XT4_IQ_REAL_ROWS + 3u + 1u];
MenuProps g_iq_props[XT4_IQ_REAL_ROWS + 3u + 1u];

static MenuTable g_mode_table;
static MenuTable g_folder_table;
static MenuTable g_file_table;
static MenuEntry g_mode_entries[4];
static MenuProps g_mode_props[4];
static MenuEntry g_folder_entries[65];
static MenuProps g_folder_props[65];
static MenuEntry g_file_entries[4];
static MenuProps g_file_props[4];
static char g_folder_labels[64][5];

static const char k_row_custom[] = "CUSTOM 3D LUT";
static const char k_row_folder[] = "LUT FOLDER";
static const char k_row_file[] = "LUT FILE";
static const char k_opt_off[] = "OFF";
static const char k_opt_display[] = "DISPLAY ONLY";
static const char k_opt_both[] = "STILLS + DISPLAY";
static const char k_file0[] = "BW.CUB";
static const char k_file1[] = "PORTRA.CUB";
static const char k_file2[] = "CINE1.CUB";

volatile uint32_t g_lut_menu_dbg[16];
volatile uint32_t g_lut_menu_mode;
volatile uint32_t g_lut_menu_folder;
volatile uint32_t g_lut_menu_file;
static volatile uint32_t g_lut_menu_init_done;

static void zero_bytes(void *dst, uint32_t len) {
    volatile uint8_t *p = (volatile uint8_t *)dst;
    while (len-- != 0u) *p++ = 0u;
}

static void clean_range(void *addr, uint32_t len) {
    uintptr_t start = (uintptr_t)addr;
    uintptr_t last = start + (uintptr_t)(len - 1u);
    uintptr_t line = start & ~(uintptr_t)63u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"((uint32_t)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

static void set_parent_props(MenuProps *p, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[0] = XT4_IQ_HEADER_MSG;
    p->w[1] = (uint32_t)(uintptr_t)label;
}

static void set_option_props(MenuProps *p, const char *label) {
    zero_bytes(p, sizeof(*p));
    p->w[1] = (uint32_t)(uintptr_t)label;
    p->w[2] = (uint32_t)(uintptr_t)label;
}

static void set_sentinel_props(MenuProps *p) {
    for (uint32_t i = 0u; i < 12u; ++i) p->w[i] = 0xFFFFFFFFu;
}

static void build_child_table(MenuTable *t, uint16_t group, uint32_t tid,
                              MenuEntry *entries, MenuProps *props,
                              uint32_t options) {
    t->root_tbl_id = 0x58u;
    t->menu_type = 0u;
    t->disp_grp = group;
    t->pad06 = 0u;
    t->items_per_page = 8u;
    t->flags = 0u;
    t->parent = XT4_IQ_TABLE;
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

__attribute__((used)) void gfx_lut_menu_init(void) {
    if (__atomic_exchange_n(&g_lut_menu_init_done, 1u, __ATOMIC_ACQ_REL) != 0u) return;

    for (uint32_t i = 0u; i < 64u; ++i) {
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

    g_lut_menu_mode = 0u;
    g_lut_menu_folder = 0u;
    g_lut_menu_file = 0u;
    g_lut_menu_dbg[9] = 1u;

    const char *mode_labels[3] = { k_opt_off, k_opt_display, k_opt_both };
    for (uint32_t i = 0u; i < 3u; ++i) set_option_props(&g_mode_props[i], mode_labels[i]);
    build_child_table(&g_mode_table, XT4_MODE_GRP, 0x4E0u,
                      g_mode_entries, g_mode_props, 3u);
    g_lut_menu_dbg[9] = 2u;

    for (uint32_t i = 0u; i < 64u; ++i) set_option_props(&g_folder_props[i], g_folder_labels[i]);
    build_child_table(&g_folder_table, XT4_FOLDER_GRP, 0x4E1u,
                      g_folder_entries, g_folder_props, 64u);
    g_lut_menu_dbg[9] = 3u;

    const char *file_labels[3] = { k_file0, k_file1, k_file2 };
    for (uint32_t i = 0u; i < 3u; ++i) set_option_props(&g_file_props[i], file_labels[i]);
    build_child_table(&g_file_table, XT4_FILE_GRP, 0x4E2u,
                      g_file_entries, g_file_props, 3u);
    g_lut_menu_dbg[9] = 4u;

    const volatile MenuEntry *src_e = (const volatile MenuEntry *)(uintptr_t)XT4_IQ_ENTRIES;
    const volatile MenuProps *src_p = (const volatile MenuProps *)(uintptr_t)XT4_IQ_PROPS;
    uint32_t d = 0u;
    for (uint32_t i = 0u; i < 4u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }
    g_lut_menu_dbg[9] = 5u;
    g_iq_entries[d].item_val = XT4_LUT_ROW_BASE;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_mode_table;
    set_parent_props(&g_iq_props[d], k_row_custom);
    d++;
    g_iq_entries[d].item_val = XT4_LUT_ROW_BASE + 1u;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_folder_table;
    set_parent_props(&g_iq_props[d], k_row_folder);
    d++;
    g_iq_entries[d].item_val = XT4_LUT_ROW_BASE + 2u;
    g_iq_entries[d].sub_tbl = (uint32_t)(uintptr_t)&g_file_table;
    set_parent_props(&g_iq_props[d], k_row_file);
    d++;
    g_lut_menu_dbg[9] = 6u;
    for (uint32_t i = 4u; i < XT4_IQ_REAL_ROWS + 1u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }

    g_lut_menu_dbg[9] = 7u;
    /* The IMAGE QUALITY menu-table header is patched at build time to point
     * at these two controller-BSS arrays (the ffboot page is not writable at
     * runtime).  No runtime table-header write is needed. */
    g_lut_menu_dbg[9] = 8u;

    clean_range((void *)g_iq_entries, sizeof(g_iq_entries));
    clean_range((void *)g_iq_props, sizeof(g_iq_props));
    clean_range((void *)&g_mode_table, sizeof(g_mode_table));
    clean_range((void *)&g_folder_table, sizeof(g_folder_table));
    clean_range((void *)&g_file_table, sizeof(g_file_table));
    clean_range((void *)g_mode_entries, sizeof(g_mode_entries));
    clean_range((void *)g_mode_props, sizeof(g_mode_props));
    clean_range((void *)g_folder_entries, sizeof(g_folder_entries));
    clean_range((void *)g_folder_props, sizeof(g_folder_props));
    clean_range((void *)g_file_entries, sizeof(g_file_entries));
    clean_range((void *)g_file_props, sizeof(g_file_props));
    clean_range((void *)g_folder_labels, sizeof(g_folder_labels));
    g_lut_menu_dbg[9] = 9u;
    g_lut_menu_dbg[0] = 1u;
}

static uint32_t is_custom_row(uint32_t item) {
    return item >= XT4_LUT_ROW_BASE && item <= XT4_LUT_ROW_BASE + 2u;
}

static uint32_t is_custom_group(uint32_t group, uint32_t *count) {
    if (group == XT4_MODE_GRP) { *count = 3u; return 1u; }
    if (group == XT4_FOLDER_GRP) { *count = 64u; return 1u; }
    if (group == XT4_FILE_GRP) { *count = 3u; return 1u; }
    return 0u;
}

__attribute__((used)) uint32_t gfx_lut_menu_pred_hook(uint32_t group, uint32_t item,
                                                      uint32_t *out) {
    g_lut_menu_dbg[1]++;
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = 0u;
        return 1u;
    }
    uint32_t count = 0u;
    if (is_custom_group(group, &count)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = (item < count) ? 0u : 3u;
        return 1u;
    }
    return 0u;
}

__attribute__((used)) uint32_t gfx_lut_menu_get_hook(uint32_t group, uint32_t *out) {
    g_lut_menu_dbg[3]++;
    if (group == XT4_MODE_GRP) {
        g_lut_menu_dbg[4]++;
        if (out) *out = g_lut_menu_mode;
        return 1u;
    }
    if (group == XT4_FOLDER_GRP) {
        g_lut_menu_dbg[4]++;
        if (out) *out = g_lut_menu_folder;
        return 1u;
    }
    if (group == XT4_FILE_GRP) {
        g_lut_menu_dbg[4]++;
        if (out) *out = g_lut_menu_file;
        return 1u;
    }
    return 0u;
}

__attribute__((used)) uint32_t gfx_lut_menu_gate_hook(uint32_t mode, uint32_t group,
                                                     uint32_t item, uint32_t *out) {
    g_lut_menu_dbg[5]++;
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[6]++;
        if (out) *out = 0u; /* container row: always open its child table */
        return 1u;
    }
    uint32_t count = 0u;
    if (is_custom_group(group, &count)) {
        g_lut_menu_dbg[6]++;
        if (out) *out = (item < count && mode == 1u) ? 1u : 0u;
        return 1u;
    }
    return 0u;
}

__attribute__((used)) uint32_t gfx_lut_menu_commit_hook(uint32_t group, uint32_t item) {
    g_lut_menu_dbg[7]++;
    if (group == XT4_MODE_GRP && item < 3u) {
        g_lut_menu_mode = item;
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_FOLDER_GRP && item < 64u) {
        g_lut_menu_folder = item;
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_FILE_GRP && item < 3u) {
        g_lut_menu_file = item;
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    return 0u;
}

/* Function-entry trampolines.  Each hook preserves caller registers, calls
 * the C helper and either returns handled (out value in r0 for get/pred/gate,
 * or 1 for commit) or replays the two displaced stock prologue instructions
 * and resumes at entry+8. */
__attribute__((naked, used, noinline)) void gfx_lut_menu_pred_entry(void) {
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

__attribute__((naked, used, noinline)) void gfx_lut_menu_get_entry(void) {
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

__attribute__((naked, used, noinline)) void gfx_lut_menu_gate_entry(void) {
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

__attribute__((naked, used, noinline)) void gfx_lut_menu_commit_entry(void) {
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
