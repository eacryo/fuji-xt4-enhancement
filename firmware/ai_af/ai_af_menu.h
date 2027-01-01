/* SPDX-License-Identifier: GPL-2.0-only
 * Shared AI AF menu constants/layout between the fixed X-T4 menu controller
 * and the fixed AI module.  The AF/MF SETTING extension (the fixed reserved
 * block at 0x045DF000) replaces the stock FOCUS AREA-first list with the AI
 * mode row first.  It lives outside __ai_bss_start..__ai_bss_end so the
 * runtime BSS clear never wipes it, and it is not present in non-AI builds.
 */
#ifndef XT4_AI_AF_MENU_H
#define XT4_AI_AF_MENU_H
#include <stdint.h>

#define XT4_AI_MENU_BLOCK_ADDR      0x045DF000u
#define XT4_AFMF_ENTRIES_ADDR       0x045DF100u
#define XT4_AFMF_PROPS_ADDR         0x045DF1A0u
#define XT4_AI_ROW_MODE             0x1E6u
#define XT4_AI_MODE_GRP             0x7DEu
#define XT4_AI_MODE_TID             0x4E5u
#define XT4_AFMF_TABLE              0x01512D08u
#define XT4_AFMF_STOCK_ENTRIES      0x015128E0u
#define XT4_AFMF_STOCK_PROPS        0x01512978u
#define XT4_AFMF_ROOT_TBL_ID        0x59u
#define XT4_AFMF_HEADER_MSG         0x355u
#define XT4_AFMF_STOCK_ROWS         18u
#define XT4_AFMF_ENTRY_COUNT        20u

typedef struct { uint32_t item_val; uint32_t sub_tbl; } AiMenuEntry;
typedef struct { uint32_t w[12]; } AiMenuProps;
typedef struct {
    uint16_t root_tbl_id, menu_type, disp_grp, pad06;
    uint32_t items_per_page, flags, parent, entries, props48, tbl_id;
} AiMenuTable;
typedef struct {
    AiMenuTable table;
    AiMenuEntry entries[4];
    AiMenuProps props[4];
} AiMenuBlock;

_Static_assert(sizeof(AiMenuEntry) == 8u, "AiMenuEntry ABI");
_Static_assert(sizeof(AiMenuProps) == 48u, "AiMenuProps ABI");
_Static_assert(sizeof(AiMenuTable) == 32u, "AiMenuTable ABI");
_Static_assert(sizeof(AiMenuBlock) == 256u, "AiMenuBlock ABI");
_Static_assert(XT4_AI_MENU_BLOCK_ADDR + sizeof(AiMenuBlock) <= XT4_AFMF_ENTRIES_ADDR,
               "AI child table must not overlap the AF/MF entries");
_Static_assert(XT4_AFMF_ENTRIES_ADDR + XT4_AFMF_ENTRY_COUNT * sizeof(AiMenuEntry)
               <= XT4_AFMF_PROPS_ADDR, "AF/MF entries overlap properties");
_Static_assert(XT4_AFMF_PROPS_ADDR + XT4_AFMF_ENTRY_COUNT * sizeof(AiMenuProps)
               <= 0x045E0000u, "AF/MF menu arrays leave the reserved AI BSS range");

void gfx_ai_af_menu_install(void);
uint32_t gfx_ai_af_set_mode(uint32_t mode);
uint32_t gfx_ai_af_menu_get_hook(uint32_t group, uint32_t *out);
#endif
