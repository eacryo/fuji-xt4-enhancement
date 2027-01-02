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

/* Shortcut entries are appended to the stock FUNCTION (Fn) SETTING and
 * EDIT/SAVE QUICK MENU item lists.  Fn rows use the synthetic setting IDs
 * 0x69/0x6a through the generic setting dispatcher; Q candidate rows use
 * in-range IDs 0x02/0x23 and the native Q conversion pipeline below. */
#define XT4_AI_SHORTCUT_BASE        0x045D0000u
#define XT4_AI_SHORTCUT_AI          0x69u
#define XT4_AI_SHORTCUT_LUT         0x6Au
#define XT4_AI_SHORTCUT_STATE_ADDR  (XT4_AI_SHORTCUT_BASE + 0x1800u)
#define XT4_FNCHOICE_ENTRIES_ADDR   (XT4_AI_SHORTCUT_BASE + 0x0000u)
#define XT4_FNCHOICE_PROPS_ADDR     (XT4_AI_SHORTCUT_BASE + 0x0240u)
#define XT4_QUICK_ENTRIES_ADDR      (XT4_AI_SHORTCUT_BASE + 0x1000u)
#define XT4_QUICK_PROPS_ADDR        (XT4_AI_SHORTCUT_BASE + 0x1120u)
#define XT4_FNCHOICE_STOCK_ENTRIES  0x0154C620u
#define XT4_FNCHOICE_STOCK_PROPS    0x0154C840u
#define XT4_QUICK_STOCK_ENTRIES     0x0152CBB0u
#define XT4_QUICK_STOCK_PROPS       0x0152CCB0u
#define XT4_FNCHOICE_STOCK_ROWS     67u
#define XT4_FNCHOICE_ENTRY_COUNT    70u  /* 67 stock + 2 shortcuts + sentinel */
#define XT4_QUICK_STOCK_ROWS        31u
#define XT4_QUICK_NONE_ROW          30u  /* trailing stock "None" row */
#define XT4_QUICK_ENTRY_COUNT       34u  /* 31 stock + 2 shortcuts + sentinel */
#define XT4_VIDEO_QUICK_STOCK_ROWS  26u
#define XT4_VIDEO_QUICK_NONE_ROW    25u  /* trailing stock "None" row */
#define XT4_VIDEO_QUICK_ENTRY_COUNT 29u  /* 26 stock + 2 shortcuts + sentinel */
#define XT4_VIDEO_QUICK_STOCK_ENTRIES 0x0152B888u
#define XT4_VIDEO_QUICK_STOCK_PROPS 0x0152B960u

/* Q quick-menu native pipeline.  The candidate editor converts its in-range
 * item_val to an 8-bit config value through group 0x30A, and the Q grid
 * converts that config value to a grid function ID through group 9.  Fn
 * shortcuts use the synthetic IDs 0x69/0x6A, but the stock Q candidate menu
 * only commits items in 0..0x40; our two Q rows therefore use two IDs that
 * are unused by both the still and movie quick-menu lists.  The conversion
 * resolver maps:
 *
 *   0x02/0x23 <-> 0x10/0x1F -> grid IDs 0x84/0x117
 *
 * The config bytes 0x10/0x1F are existing valid stock values; the untaken
 * stock group-9 reverse converter maps them to grid IDs 0x84/0x117.  Table 4
 * (the Q function registry at 0x01501A68) is extended with those two IDs and
 * their subtable pointers, so Q grid assembly stays on the stock path.
 */
#define XT4_AI_QREG_ENTRIES_ADDR     0x045D2000u
#define XT4_AI_QREG_PROPS_ADDR       0x045D2200u
#define XT4_AI_QREG_STOCK_ROWS       57u
#define XT4_AI_QREG_ENTRY_COUNT      60u  /* 57 stock + 2 + sentinel */
#define XT4_AI_QREG_TABLE_ADDR       0x01501A68u
#define XT4_AI_QREG_STOCK_ENTRIES    0x01500DB8u
#define XT4_AI_QREG_STOCK_PROPS      0x01500F88u
#define XT4_AI_QREG_STOCK_SENTINEL_PROPS 0x01501A38u
#define XT4_AI_QMENU_BLOCK_ADDR      0x045D2E00u
#define XT4_AI_QGRID_AI              0x84u
#define XT4_AI_QGRID_LUT             0x117u
#define XT4_AI_QCONFIG_AI            0x10u
#define XT4_AI_QCONFIG_LUT           0x1Fu
#define XT4_AI_QCAND_AI              0x02u
#define XT4_AI_QCAND_LUT             0x23u
#define XT4_AI_QMENU_TITLE_MSG       0x83Bu  /* MSG_TITLE_QMENU_AFMODE */
#define XT4_LUT_QMENU_TABLE_ADDR     0x045D3000u
#define XT4_LUT_QMENU_PROPS_ADDR     0x045D3300u
#define XT4_LUT_QMENU_ENTRIES_ADDR   0x045D4000u
#define XT4_LUT_QMENU_TBL_ID         0x4E6u
#define XT4_LUT_QMENU_TITLE_MSG      0x833u  /* MSG_TITLE_QMENU_FILMSIM */
#define XT4_LUT_QMENU_ICON           0xFF000E91u
#define XT4_AI_Q_LUT_FILE_GRP        0x7DBu
#define XT4_VIDEO_QUICK_ENTRIES_ADDR 0x045D4400u
#define XT4_VIDEO_QUICK_PROPS_ADDR   0x045D4500u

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
typedef struct {
    uint32_t file_commit_cb;
    uint32_t reserved[3];
} AiShortcutState;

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
_Static_assert(XT4_FNCHOICE_PROPS_ADDR + XT4_FNCHOICE_ENTRY_COUNT * sizeof(AiMenuProps)
               <= XT4_QUICK_ENTRIES_ADDR, "Fn shortcut arrays overlap quick arrays");
_Static_assert(XT4_QUICK_PROPS_ADDR + XT4_QUICK_ENTRY_COUNT * sizeof(AiMenuProps)
               <= XT4_AI_SHORTCUT_STATE_ADDR, "quick shortcut arrays overlap state");
_Static_assert(XT4_AI_SHORTCUT_STATE_ADDR + sizeof(AiShortcutState)
               <= XT4_AI_MENU_BLOCK_ADDR, "shortcut block overlaps AI menu block");
_Static_assert(XT4_AI_QREG_ENTRIES_ADDR + XT4_AI_QREG_ENTRY_COUNT * sizeof(AiMenuEntry)
               <= XT4_AI_QREG_PROPS_ADDR, "Q registry entries overlap properties");
_Static_assert(XT4_AI_QREG_PROPS_ADDR + XT4_AI_QREG_ENTRY_COUNT * sizeof(AiMenuProps)
               <= XT4_AI_QMENU_BLOCK_ADDR, "Q registry properties overlap AI Q menu");
_Static_assert(XT4_AI_QMENU_BLOCK_ADDR + sizeof(AiMenuBlock)
               <= XT4_LUT_QMENU_TABLE_ADDR, "AI Q menu overlaps LUT Q menu table");
_Static_assert(XT4_LUT_QMENU_TABLE_ADDR + sizeof(AiMenuTable)
               <= XT4_LUT_QMENU_PROPS_ADDR, "LUT Q menu table overlaps properties");
_Static_assert(XT4_LUT_QMENU_PROPS_ADDR + 65u * sizeof(AiMenuProps)
               <= XT4_AFMF_ENTRIES_ADDR, "LUT Q menu properties overlap AF/MF extension");
_Static_assert(XT4_LUT_QMENU_PROPS_ADDR + 65u * sizeof(AiMenuProps)
               <= XT4_LUT_QMENU_ENTRIES_ADDR, "LUT Q properties overlap entries");
_Static_assert(XT4_LUT_QMENU_ENTRIES_ADDR + 65u * sizeof(AiMenuEntry)
               <= XT4_VIDEO_QUICK_ENTRIES_ADDR, "LUT Q entries overlap video quick entries");
_Static_assert(XT4_VIDEO_QUICK_ENTRIES_ADDR +
               XT4_VIDEO_QUICK_ENTRY_COUNT * sizeof(AiMenuEntry)
               <= XT4_VIDEO_QUICK_PROPS_ADDR, "video quick entries overlap properties");
_Static_assert(XT4_VIDEO_QUICK_PROPS_ADDR +
               XT4_VIDEO_QUICK_ENTRY_COUNT * sizeof(AiMenuProps)
               <= XT4_AFMF_ENTRIES_ADDR, "video quick properties overlap AF/MF extension");

void gfx_ai_af_menu_install(void *lut_info);
uint32_t gfx_ai_af_set_mode(uint32_t mode);
uint32_t gfx_ai_af_menu_get_hook(uint32_t group, uint32_t *out);
void gfx_ai_af_shortcut_ai(void);
void gfx_ai_af_shortcut_lut(void);
#endif
