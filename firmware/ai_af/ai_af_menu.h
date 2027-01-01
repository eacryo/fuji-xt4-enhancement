/* SPDX-License-Identifier: GPL-2.0-only
 * Shared AI AF menu constants/layout between the fixed X-T4 menu controller
 * and the fixed AI module.  The three-option child table lives in a reserved
 * block at the end of the experimental AI BSS range so the non-AI controller
 * keeps its original byte-exact layout.
 */
#ifndef XT4_AI_AF_MENU_H
#define XT4_AI_AF_MENU_H
#include <stdint.h>

#define XT4_AI_MENU_BLOCK_ADDR      0x045DF000u
#define XT4_AI_ROW_MODE             0x1E6u
#define XT4_AI_MODE_GRP             0x7DEu
#define XT4_AI_MODE_MOVIE_GRP       0x7DFu
#define XT4_AI_MODE_TID             0x4E5u
#define XT4_AI_MODE_MOVIE_TID       0x4E6u
#define XT4_AI_ROW_INDEX            7u
#define XT4_AI_STILL_ENTRY_COUNT    28u
#define XT4_AI_MOVIE_ENTRY_COUNT    16u

typedef struct { uint32_t item_val; uint32_t sub_tbl; } AiMenuEntry;
typedef struct { uint32_t w[12]; } AiMenuProps;
typedef struct {
    uint16_t root_tbl_id, menu_type, disp_grp, pad06;
    uint32_t items_per_page, flags, parent, entries, props48, tbl_id;
} AiMenuTable;
typedef struct {
    AiMenuTable table[2];
    AiMenuEntry entries[4];
    AiMenuProps props[4];
} AiMenuBlock;

_Static_assert(sizeof(AiMenuEntry) == 8u, "AiMenuEntry ABI");
_Static_assert(sizeof(AiMenuProps) == 48u, "AiMenuProps ABI");
_Static_assert(sizeof(AiMenuTable) == 32u, "AiMenuTable ABI");
_Static_assert(sizeof(AiMenuBlock) == 288u, "AiMenuBlock ABI");
_Static_assert(XT4_AI_MENU_BLOCK_ADDR + sizeof(AiMenuBlock) <= 0x045E0000u,
               "AI menu block must stay inside the reserved AI BSS range");

void gfx_ai_af_menu_install(void *still_entries, void *still_props,
                            void *movie_entries, void *movie_props);
uint32_t gfx_ai_af_get_mode(void);
uint32_t gfx_ai_af_set_mode(uint32_t mode);
uint32_t gfx_ai_af_menu_get_hook(uint32_t group, uint32_t *out);
#endif
