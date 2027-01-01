/* SPDX-License-Identifier: GPL-2.0-only
 * Shared state between the X-T4 fixed hotswap controller (menu UI and card
 * scan) and the fixed LUT module.  The struct lives at a fixed address inside
 * the LUT module BSS reservation so both ELFs agree without linking together.
 */
#ifndef XT4_LUT_MENU_SHARED_H
#define XT4_LUT_MENU_SHARED_H
#include <stdint.h>

#define XT4_LUT_MENU_SHARED_ADDR   0x0450FF00u
#define XT4_LUT_MENU_MAGIC         0x314D554Cu /* 'LUM1' */
#define XT4_LUT_MODE_OFF           0u
#define XT4_LUT_MODE_DISPLAY_ONLY  1u
#define XT4_LUT_MODE_STILLS_DISPLAY 2u
#define XT4_LUT_MAX_FOLDERS        64u
#define XT4_LUT_MAX_FILES          64u
#define XT4_LUT_NAME_BYTES         48u

typedef struct {
    uint32_t magic;
    uint32_t mode;
    uint32_t folder;       /* 0 = LT1 ... 63 = LT64 */
    uint32_t file;         /* index in folder, 0..file_count-1 */
    uint32_t file_count;   /* number of scanned .CUB files */
    uint32_t generation;   /* incremented on any selection/scan change */
    uint32_t scan_pending; /* controller task scans selected folder again */
    uint32_t monitor_refresh; /* controller/LUT task asks next ISP update to rebuild monitor LUT */
    char folder_name[8];   /* "LT1" .. "LT64" */
    char file_name[48];    /* selected leaf name, no drive/folder */
#if defined(GFX_AI_AF_MENU) || defined(GFX_LUT_LAZY_LOAD)
    uint32_t scan_request; /* menu/shortcut asks the LUT task to recheck first scan */
    uint32_t menu_lock;    /* shared controller/LUT-task publication lock */
#endif
} LutMenuShared;

#if defined(GFX_AI_AF_MENU) || defined(GFX_LUT_LAZY_LOAD)
_Static_assert(sizeof(LutMenuShared) == 96u, "LutMenuShared AI-menu ABI");
#else
_Static_assert(sizeof(LutMenuShared) == 88u, "LutMenuShared ABI");
#endif

#endif
