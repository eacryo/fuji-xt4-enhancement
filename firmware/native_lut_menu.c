/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 experimental on-camera LUT menu.
 *
 * Extends the stock IMAGE QUALITY MenuTable with CUSTOM 3D LUT, LUT FOLDER
 * and LUT FILE (+ scan task).  The menu hooks run in the fixed hotswap
 * controller; their code is placed in the free 0x00898200 gap so the
 * controller's existing code slot is not exhausted.  The selected state is
 * published in a shared block at the start of the LUT module's fixed BSS
 * arena (XT4_LUT_MENU_SHARED_ADDR), which the LUT loader watches for reloads.
 */
#include <stdint.h>
#include <stddef.h>
#include "card_lock.h"
#include "lut_menu_shared.h"

#define LM __attribute__((section(".text.lutmenu")))
#define LM_TASK __attribute__((section(".text.lutmenu_task")))
#define LM_HOOK __attribute__((section(".text.lutmenu_hooks")))

#define XT4_IQ_TABLE          0x01516FA0u
#define XT4_IQ_ENTRIES        0x01516A60u
#define XT4_IQ_PROPS          0x01516B20u
#define XT4_IQ_REAL_ROWS      23u
#define XT4_IQ_GROUP          9u
#define XT4_IQ_HEADER_MSG     0x356u

#define XT4_LUT_ROW_BASE      0x1E0u
#define XT4_MODE_GRP          0x7D9u
#define XT4_FOLDER_GRP        0x7DAu
#define XT4_FILE_GRP          0x7DBu

#define XT4_SLEEP_MS          ((int (*)(uint32_t))0x0004DDECu)
#define XT4_FS_MOUNTED        ((uint32_t (*)(uint32_t))0x01279528u)
#define XT4_FS_FIND_FIRST     ((void (*)(uint32_t, void (*)(int32_t), void *, const char *, const char *))0x0127A384u)
#define XT4_FS_FIND_NEXT      ((void (*)(uint32_t, void (*)(int32_t), void *))0x0127A3E0u)

typedef struct { uint32_t item_val; uint32_t sub_tbl; } MenuEntry;
typedef struct { uint32_t w[12]; } MenuProps;
typedef struct {
    uint16_t root_tbl_id, menu_type, disp_grp, pad06;
    uint32_t items_per_page, flags, parent, entries, props48, tbl_id;
} MenuTable;
_Static_assert(sizeof(MenuEntry) == 8u, "MenuEntry ABI");
_Static_assert(sizeof(MenuProps) == 48u, "MenuProps ABI");
_Static_assert(sizeof(MenuTable) == 32u, "MenuTable ABI");

MenuEntry g_iq_entries[XT4_IQ_REAL_ROWS + 3u + 1u];
MenuProps g_iq_props[XT4_IQ_REAL_ROWS + 3u + 1u];
static MenuTable g_mode_table, g_folder_table, g_file_table;
static MenuEntry g_mode_entries[4];
static MenuProps g_mode_props[4];
static MenuEntry g_folder_entries[65];
static MenuProps g_folder_props[65];
static MenuEntry g_file_entries[65];
static MenuProps g_file_props[65];
static char g_folder_labels[XT4_LUT_MAX_FOLDERS][8];
static char g_file_labels[XT4_LUT_MAX_FILES][XT4_LUT_NAME_BYTES];
static uint8_t g_find_entry[192] __attribute__((aligned(64)));
static volatile uint32_t g_find_done, g_find_status;
volatile uint32_t g_lut_menu_dbg[16];

static const char __attribute__((section(".rodata.lutmenu"))) k_row_custom[] = "CUSTOM 3D LUT";
static const char __attribute__((section(".rodata.lutmenu"))) k_row_folder[] = "LUT FOLDER";
static const char __attribute__((section(".rodata.lutmenu"))) k_row_file[] = "LUT FILE";
static const char __attribute__((section(".rodata.lutmenu"))) k_opt_off[] = "OFF";
static const char __attribute__((section(".rodata.lutmenu"))) k_opt_display[] = "DISPLAY ONLY";
static const char __attribute__((section(".rodata.lutmenu"))) k_opt_both[] = "STILLS + DISPLAY";
static const char __attribute__((section(".rodata.lutmenu"))) k_no_file[] = "NO FILE";
static const char __attribute__((section(".rodata.lutmenu"))) k_scan_pattern[] = "*.CUB";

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

static LM void set_sentinel_props(MenuProps *p) {
    for (uint32_t i = 0u; i < 12u; ++i) p->w[i] = 0xFFFFFFFFu;
}

static LM void build_child_table(MenuTable *t, uint16_t group, uint32_t tid,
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

static LM void set_folder_name(volatile LutMenuShared *ms, uint32_t folder) {
    const char *s = g_folder_labels[folder < XT4_LUT_MAX_FOLDERS ? folder : 0u];
    for (uint32_t i = 0u; i < 8u; ++i) {
        char c = s[i];
        ms->folder_name[i] = c;
        if (c == '\0') break;
    }
}

static LM void set_file_table(uint32_t count) {
    if (count == 0u) {
        g_file_entries[0].item_val = 0u;
        g_file_entries[0].sub_tbl = 0u;
        set_option_props(&g_file_props[0], k_no_file);
        g_file_entries[1].item_val = 0x7FFFFFFEu;
        g_file_entries[1].sub_tbl = 0u;
        set_sentinel_props(&g_file_props[1]);
    } else {
        for (uint32_t i = 0u; i < count; ++i) {
            g_file_entries[i].item_val = i;
            g_file_entries[i].sub_tbl = 0u;
            set_option_props(&g_file_props[i], g_file_labels[i]);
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

LM void gfx_lut_menu_init(void) {
    if (__atomic_exchange_n(&g_lut_menu_dbg[15], 1u, __ATOMIC_ACQ_REL) != 0u) return;
    init_folder_labels();
    const char *mode_labels[3] = { k_opt_off, k_opt_display, k_opt_both };
    for (uint32_t i = 0u; i < 3u; ++i) set_option_props(&g_mode_props[i], mode_labels[i]);
    build_child_table(&g_mode_table, XT4_MODE_GRP, 0x4E0u, g_mode_entries, g_mode_props, 3u);
    for (uint32_t i = 0u; i < XT4_LUT_MAX_FOLDERS; ++i)
        set_option_props(&g_folder_props[i], g_folder_labels[i]);
    build_child_table(&g_folder_table, XT4_FOLDER_GRP, 0x4E1u,
                      g_folder_entries, g_folder_props, XT4_LUT_MAX_FOLDERS);
    for (uint32_t i = 0u; i < XT4_LUT_MAX_FILES; ++i) g_file_labels[i][0] = '\0';
    for (uint32_t i = 0u; i < 65u; ++i) { g_file_entries[i].item_val = 0; g_file_entries[i].sub_tbl = 0; }
    set_file_table(0u);
    build_child_table(&g_file_table, XT4_FILE_GRP, 0x4E2u, g_file_entries, g_file_props, 1u);

    const volatile MenuEntry *src_e = (const volatile MenuEntry *)(uintptr_t)XT4_IQ_ENTRIES;
    const volatile MenuProps *src_p = (const volatile MenuProps *)(uintptr_t)XT4_IQ_PROPS;
    uint32_t d = 0u;
    for (uint32_t i = 0u; i < 4u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }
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
    for (uint32_t i = 4u; i < XT4_IQ_REAL_ROWS + 1u; ++i, ++d) {
        g_iq_entries[d].item_val = src_e[i].item_val;
        g_iq_entries[d].sub_tbl = src_e[i].sub_tbl;
        for (uint32_t w = 0u; w < 12u; ++w) g_iq_props[d].w[w] = src_p[i].w[w];
    }

    volatile LutMenuShared *ms = menu_state();
    zero_bytes((void *)ms, sizeof(*ms));
    ms->mode = XT4_LUT_MODE_OFF;
    ms->folder = 0u;
    ms->file = 0u;
    ms->file_count = 0u;
    ms->generation = 1u;
    ms->scan_pending = 1u;
    set_folder_name(ms, 0u);
    ms->file_name[0] = '\0';
    /* Publish the magic last so the LUT task never acts on a half-written
     * block during startup. */
    ms->magic = XT4_LUT_MENU_MAGIC;
    dcache_clean_inv_range((void *)ms, sizeof(*ms));

    dcache_clean_range(g_iq_entries, sizeof(g_iq_entries));
    dcache_clean_range(g_iq_props, sizeof(g_iq_props));
    dcache_clean_range(&g_mode_table, sizeof(g_mode_table));
    dcache_clean_range(&g_folder_table, sizeof(g_folder_table));
    dcache_clean_range(&g_file_table, sizeof(g_file_table));
    dcache_clean_range(g_mode_entries, sizeof(g_mode_entries));
    dcache_clean_range(g_mode_props, sizeof(g_mode_props));
    dcache_clean_range(g_folder_entries, sizeof(g_folder_entries));
    dcache_clean_range(g_folder_props, sizeof(g_folder_props));
    dcache_clean_range(g_folder_labels, sizeof(g_folder_labels));
    g_lut_menu_dbg[0] = 1u;
    g_lut_menu_dbg[9] = 9u;
}

static LM uint32_t is_custom_row(uint32_t item) {
    return item >= XT4_LUT_ROW_BASE && item <= XT4_LUT_ROW_BASE + 2u;
}

static LM uint32_t is_custom_group(uint32_t group, uint32_t *count) {
    volatile LutMenuShared *ms = menu_state();
    if (group == XT4_MODE_GRP) { *count = 3u; return 1u; }
    if (group == XT4_FOLDER_GRP) { *count = XT4_LUT_MAX_FOLDERS; return 1u; }
    if (group == XT4_FILE_GRP) { *count = ms->file_count; return 1u; }
    return 0u;
}

static LM void sync_shared(void) {
    dcache_clean_inv_range((void *)menu_state(), sizeof(LutMenuShared));
}

LM_HOOK uint32_t gfx_lut_menu_pred_hook(uint32_t group, uint32_t item, uint32_t *out) {
    g_lut_menu_dbg[1]++;
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = 0u;
        return 1u;
    }
    uint32_t count = 0u;
    if (group == XT4_MODE_GRP || group == XT4_FOLDER_GRP || group == XT4_FILE_GRP)
        sync_shared();
    if (is_custom_group(group, &count)) {
        g_lut_menu_dbg[2]++;
        if (out) *out = (item < count || (group == XT4_FILE_GRP && count == 0u && item == 0u)) ? 0u : 3u;
        return 1u;
    }
    return 0u;
}

LM_HOOK uint32_t gfx_lut_menu_get_hook(uint32_t group, uint32_t *out) {
    g_lut_menu_dbg[3]++;
    volatile LutMenuShared *ms = menu_state();
    if (group == XT4_MODE_GRP) {
        g_lut_menu_dbg[4]++;
        sync_shared();
        if (out) *out = ms->mode;
        return 1u;
    }
    if (group == XT4_FOLDER_GRP) {
        g_lut_menu_dbg[4]++;
        sync_shared();
        if (out) *out = ms->folder;
        return 1u;
    }
    if (group == XT4_FILE_GRP) {
        g_lut_menu_dbg[4]++;
        sync_shared();
        if (out) *out = ms->file;
        return 1u;
    }
    return 0u;
}

LM_HOOK uint32_t gfx_lut_menu_gate_hook(uint32_t mode, uint32_t group, uint32_t item, uint32_t *out) {
    g_lut_menu_dbg[5]++;
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[6]++;
        if (out) *out = 0u;
        return 1u;
    }
    uint32_t count = 0u;
    if (group == XT4_MODE_GRP || group == XT4_FOLDER_GRP || group == XT4_FILE_GRP)
        sync_shared();
    if (is_custom_group(group, &count)) {
        g_lut_menu_dbg[6]++;
        uint32_t valid = item < count || (group == XT4_FILE_GRP && count == 0u && item == 0u);
        if (out) *out = (valid && mode == 1u) ? 1u : 0u;
        return 1u;
    }
    return 0u;
}

LM_HOOK uint32_t gfx_lut_menu_commit_hook(uint32_t group, uint32_t item) {
    g_lut_menu_dbg[7]++;
    sync_shared();
    volatile LutMenuShared *ms = menu_state();
    if (group == XT4_MODE_GRP && item < 3u) {
        if (ms->mode != item) {
            /* Mode is polled by the LUT task independently; do not bump the
             * file generation here, so scrolling OFF -> DISPLAY ONLY ->
             * STILLS + DISPLAY does not reload the same table twice. */
            ms->mode = item;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_FOLDER_GRP && item < XT4_LUT_MAX_FOLDERS) {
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
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_FILE_GRP) {
        if (ms->file_count != 0u && item < ms->file_count && ms->file != item) {
            ms->file = item;
            text_copy((char *)ms->file_name, g_file_labels[item], XT4_LUT_NAME_BYTES);
            ms->generation++;
            dcache_clean_inv_range((void *)ms, sizeof(*ms));
        }
        g_lut_menu_dbg[8]++;
        return 1u;
    }
    if (group == XT4_IQ_GROUP && is_custom_row(item)) {
        g_lut_menu_dbg[8]++;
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
    if (XT4_FS_MOUNTED('A') != 4u) return 0;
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

LM_TASK void gfx_lut_menu_task(void) {
    volatile LutMenuShared *ms = menu_state();
    sync_shared();
    if (ms->magic != XT4_LUT_MENU_MAGIC || ms->scan_pending == 0u) return;
    uint32_t folder = ms->folder;
    if (folder >= XT4_LUT_MAX_FOLDERS) { ms->scan_pending = 0u; return; }
    uint32_t count = 0u;
    int rc = scan_folder(folder, &count);
    if (rc != 0) return;
    sync_shared();
    if (ms->folder != folder) return;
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
    g_lut_menu_dbg[10]++;
    g_lut_menu_dbg[11] = count;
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
