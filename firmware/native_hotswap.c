/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 A/B RAM hot-swap controller.
 *
 * This module lives at fixed 0x0089C008 (never part of a swap slot).  It polls
 * A:\HOTSWAP.BIN through the same stock async FileX API used by the LUT
 * loader, verifies the container, writes the *inactive* slot, and then swaps
 * the fixed trampoline table at 0x0089B000 after a full D-Cache clean and
 * I-Cache invalidate.  The active slot's code is never overwritten.
 *
 * Slot A is the cold-boot set of AF/eye modules in the ffboot image.  Slot B
 * is a relocation of the same sources at 0x04510000, in the RAM range above
 * ffboot that the stock emulator left untouched for 40 guest seconds.  The
 * shared AF BSS stays at its existing fixed address in both slots.
 *
 * Two transports are supported:
 *   - SD fallback: poll A:\HOTSWAP.BIN through the stock async FileX API.
 *   - Network (preferred when A:\HS_NET.TXT exists): connect to a host TCP
 *     server through the stock KASAGO stack and download the same XTH1
 *     container.  The camera must already have Wi-Fi up through the stock
 *     connection mode (for example Wireless Tether Shooting Fixed); this
 *     module never initialises the radio itself.  This path fetches a new
 *     container without removing the SD card or rebooting.
 */
#include <stdint.h>
#include <stddef.h>
#include "module_meta.h"
#include "card_lock.h"
#include "hotswap_layout.h"

#define HS_TASK_ID                 203u
#define HS_TASK_PRIORITY           14u
#define HS_TASK_STACK_BYTES        8192u
#define HS_POLL_MS                 2000u
#define HS_WAIT_TICKS              800u      /* 8 s at the stock 100 Hz tick */
#define HS_LOCK_WAIT_ITERATIONS    1000u
#define HS_MAX_FILE_BYTES          0x00100000u
#define HS_STATE_MAGIC             0x31485348u /* 'HSH1' */
#define HS_NET_CONFIG_PATH         "A:\\HS_NET.TXT"
#define HS_NET_PORT_DEFAULT        18765u
#define HS_NET_WAIT_SLICES         100u      /* 100 * 20 ms = 2 s connect budget */
#define HS_NET_IO_SLICES           500u      /* 500 * 20 ms = 10 s I/O budget */
#define HS_NET_MSG_DONTWAIT        0x80u
#define HS_NET_ERR_WOULDBLOCK      235
#define HS_NET_ERR_INPROGRESS      236
#define HS_NET_REQ_MAGIC           0x56345458u /* 'XT4V' little-endian */
#define HS_NET_RESP_MAGIC          0x53345458u /* 'XT4S' little-endian */
#define HS_NET_LOG_MAGIC           0x4C345458u /* 'XT4L' little-endian */
#define HS_NET_CMD_NONE            0u
#define HS_NET_CMD_HOTSWAP         1u
#define HS_NET_CMD_SENDLOG         2u
#define HS_NET_CMD_SDOTA           3u
#define HS_NET_CMD_DELTA           4u
#define HS_SDOTA_MAGIC             0x46345458u /* 'XT4F' little-endian */
#define HS_SDOTA_PROGRESS_MAGIC    0x50525854u /* 'TXRP' progress frame */
#define HS_SDOTA_FFBOOT_PATH       "A:\\FFBOOT.BIN"
#define HS_SDOTA_FFINIT_PATH       "A:\\FFINIT.BIN"
#define HS_SDOTA_MAX_FFBOOT_BYTES  0x05000000u /* 80 MiB */
#define HS_SDOTA_MAX_FFINIT_BYTES  0x00020000u
#define HS_DELTA_MAGIC             0x4C445458u /* 'XTDL' little-endian */
#define HS_DELTA_PROGRESS_MAGIC    0x50525855u /* 'TXUP' delta stage frame */
#define HS_DELTA_VERSION           1u
#define HS_DELTA_MAX_RECORDS       4096u
#define HS_DELTA_MAX_FILE_BYTES    0x05000000u
#define XT4_WLAN_HANDLE_ADDR       0x0394AD84u /* KASAGO active interface handle; 0 = down */

#define XT4_TASK_CREATE            ((int (*)(uint32_t, const void *))0x0004C1E0u)
#define XT4_TASK_NAME              ((int (*)(uint32_t, const char *))0x00058FD8u)
#define XT4_TICK                   ((void (*)(uint32_t *, uint32_t))0x0127EC30u)
#define XT4_SLEEP_MS               ((int (*)(uint32_t))0x0004DDECu)
#define XT4_FS_MOUNTED             ((uint32_t (*)(uint32_t))0x01279528u)
#define XT4_FS_OPEN                ((uint32_t (*)(void (*)(int32_t, uint32_t), const char *, uint32_t))0x01279E40u)
#define XT4_FS_READ                ((void (*)(void (*)(int32_t, uint32_t), uint32_t, uint32_t, void *))0x01279F1Cu)
#define XT4_FS_CLOSE               ((void (*)(void (*)(int32_t, uint32_t), uint32_t, uint32_t, uint32_t))0x01279FC4u)
#define XT4_DRIVE_SLOTS            ((volatile uint32_t *)0x018EAA2Cu)
#define XT4_DRIVE_DRIVERS          ((volatile uint32_t *)0x018EACD8u)
/* Synchronous FileX wrappers used by the SD logger for creating small files. */
#define XT4_SYNC_OPEN              ((uint32_t (*)(const char *, uint32_t))0x0127A55Cu)
#define XT4_SYNC_CLOSE             ((int (*)(uint32_t, uint32_t, uint32_t))0x0127A658u)
#define XT4_SYNC_READ              ((int (*)(uint32_t, uint32_t, void *))0x0127A6C4u)
#define XT4_SYNC_WRITE             ((int (*)(uint32_t, uint32_t, const void *))0x0127A728u)
#define XT4_SYNC_SEEK              ((int (*)(uint32_t, unsigned long long, uint32_t))0x0127A78Cu)
/* X-T4 2.12 KASAGO socket entry points mapped from GFX100S 2.13 references by
 * instruction-normalised matching (80/80 instructions for the large
 * functions, 15/15 for get_sock_err). */
#define XT4_SOCK_SOCKET            ((int (*)(int, int, int))0x041B5DDCu)
#define XT4_SOCK_CONNECT           ((int (*)(int, const void *, int))0x041B3214u)
#define XT4_SOCK_SELECT            ((int (*)(int, void *, void *, void *, void *))0x041B4914u)
#define XT4_SOCK_RECV              ((int (*)(int, void *, int, int))0x041B3E10u)
#define XT4_SOCK_SEND              ((int (*)(int, const void *, int, int))0x041B4F88u)
#define XT4_SOCK_CLOSE             ((int (*)(int))0x041B3070u)
#define XT4_SOCK_SET_BLOCKING      ((int (*)(int, int))0x041B2F8Cu)
#define XT4_SOCK_GET_ERR           ((int (*)(int))0x041B34E0u)

typedef struct {
    uint32_t address;
    uint32_t length;
    uint32_t file_offset;
    uint32_t crc32;
} HsSegment;

typedef struct {
    uint32_t slot_id;
    uint32_t segment_count;
    uint32_t payload_crc32;
    uint32_t reserved;
    uint32_t dispatch[GFX_HOTSWAP_DISPATCH_WORDS];
    HsSegment segment[GFX_HOTSWAP_MAX_SEGMENTS];
} HsSlot;

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t header_size;
    uint32_t total_size;
    uint32_t header_crc32;
    uint32_t generation;
    uint32_t abi_version;
    HsSlot slot[GFX_HOTSWAP_SLOT_COUNT];
} HsHeader;

_Static_assert(sizeof(HsSegment) == 16u, "HsSegment ABI");
_Static_assert(sizeof(HsSlot) == 1104u, "HsSlot ABI");
_Static_assert(sizeof(HsHeader) == GFX_HOTSWAP_STRUCT_SIZE, "HsHeader ABI");

typedef struct {
    uint32_t magic;
    uint32_t started;
    uint32_t task_result;
    uint32_t active_slot;
    uint32_t generation;
    uint32_t last_header_crc32;
    uint32_t last_error;
    uint32_t polls;
    uint32_t open_ok;
    uint32_t read_ok;
    uint32_t bytes_read;
    uint32_t close_fail;
    uint32_t fs_dead;
    uint32_t commits;
    uint32_t status_written;
    uint32_t last_target;
    uint32_t last_slot_segments;
    uint32_t status_file_index;
    uint32_t status_result;
    uint32_t fs_done;
    uint32_t fs_status;
    uint32_t fs_value;
    uint32_t reserved;
    uint32_t net_configured;
    uint32_t net_attempts;
    uint32_t net_connects;
    uint32_t net_fail;
    uint32_t net_bytes;
    uint32_t net_last_err;
    uint32_t net_host_ip;
    uint32_t net_host_port;
    uint32_t net_commits;
    uint32_t net_duplicates;
    uint32_t diag_state;
    uint32_t diag_at;
} HsState;

enum {
    HS_ERR_NONE = 0u,
    HS_ERR_OPEN = 1u,
    HS_ERR_HEADER = 2u,
    HS_ERR_READ = 3u,
    HS_ERR_CRC = 4u,
    HS_ERR_CLOSE = 5u,
    HS_ERR_LAYOUT = 6u,
    HS_ERR_SAME = 7u,
    HS_ERR_NET = 8u,
};

typedef struct {
    uint32_t handle;
    uint32_t buffer_pos;
    uint32_t buffer_len;
    uint32_t eof;
} HsReader;

typedef struct {
    uint8_t len;
    uint8_t family;
    uint16_t port;
    uint32_t address;
    uint8_t zero[8];
} HsSockAddr;

typedef struct {
    int32_t sec;
    int32_t usec;
} HsTimeval;

typedef struct {
    uint32_t magic;
    uint32_t active_slot;
    uint32_t last_header_crc32;
    uint32_t abi_version;
} HsNetRequest;

typedef struct {
    uint32_t magic;
    uint32_t cmd;
    uint32_t length;
} HsNetResponse;

typedef struct {
    uint32_t magic;
    uint32_t status;
    uint32_t file_index;
    uint32_t reserved;
} HsNetLogHeader;

typedef struct {
    uint32_t magic;
    uint32_t ffboot_length;
    uint32_t ffboot_crc32;
    uint32_t ffinit_length;
    uint32_t ffinit_crc32;
    uint32_t flags;
} HsSdOtaMeta;

typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t ffboot_length;
    uint32_t ffinit_length;
    uint32_t ffboot_crc32;
    uint32_t ffinit_crc32;
    uint32_t records;
    uint32_t reserved;
} HsDeltaHeader;

typedef struct {
    uint32_t file_id;      /* 1 = ffboot.bin, 2 = ffinit.bin */
    uint32_t offset;
    uint32_t length;       /* 1..sizeof(g_hs_chunk), offset 4 KiB aligned */
    uint32_t old_crc32;    /* expected CRC32 of current page */
    uint32_t new_crc32;    /* expected CRC32 of replacement page */
} HsDeltaRecord;

#ifndef HS_BUILD_MARKER
#define HS_BUILD_MARKER 0x00111601u
#endif

_Static_assert(sizeof(HsSockAddr) == 16u, "HsSockAddr ABI");
_Static_assert(sizeof(HsTimeval) == 8u, "HsTimeval ABI");
_Static_assert(sizeof(HsNetRequest) == 16u, "HsNetRequest ABI");
_Static_assert(sizeof(HsNetResponse) == 12u, "HsNetResponse ABI");
_Static_assert(sizeof(HsNetLogHeader) == 16u, "HsNetLogHeader ABI");
_Static_assert(sizeof(HsSdOtaMeta) == 24u, "HsSdOtaMeta ABI");
_Static_assert(sizeof(HsDeltaHeader) == 32u, "HsDeltaHeader ABI");
_Static_assert(sizeof(HsDeltaRecord) == 20u, "HsDeltaRecord ABI");

extern HsState g_hs;

static void hs_log_event(uint32_t event, uint32_t a, uint32_t b,
                         uint32_t c, uint32_t d) {
#ifdef GFX_HOTSWAP_LOG_EMIT
    ((void (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t))GFX_HOTSWAP_LOG_EMIT)(
        event, a, b, c, d);
#else
    (void)event; (void)a; (void)b; (void)c; (void)d;
#endif
}

static void hs_log_flush(void) {
#ifdef GFX_HOTSWAP_LOG_FLUSH
    ((void (*)(void))GFX_HOTSWAP_LOG_FLUSH)();
#endif
}

/* Log state transitions to the AF SD logger (event IDs 0xB1..0xB5) and
 * throttle repeated network failures to one record per 30 attempts. */
static void hs_net_diag(uint32_t state, uint32_t a, uint32_t b,
                        uint32_t c, uint32_t d) {
    int changed = g_hs.diag_state != state;
    int periodic = (state == 2u || state == 3u) &&
                   (g_hs.net_attempts - g_hs.diag_at >= 30u);
    if (!changed && !periodic) return;
    g_hs.diag_state = state;
    g_hs.diag_at = g_hs.net_attempts;
    uint32_t event = state == 0u ? 0xB5u
                   : state == 1u ? 0xB1u
                   : state == 2u ? 0xB2u : 0xB3u;
    hs_log_event(event, a, b, c, d);
    hs_log_flush();
}

HsState g_hs;
static HsHeader g_hs_header;
static uint8_t g_hs_chunk[GFX_HOTSWAP_HEADER_SIZE] __attribute__((aligned(64)));
static uint8_t g_hs_stack[HS_TASK_STACK_BYTES] __attribute__((aligned(16)));
static char g_hs_fs_drive;
static volatile uint32_t g_hs_sdota_tag;

/* Zero-initialized in-image guard: the first call wins, later calls are no-ops. */
static volatile uint32_t g_hs_started __attribute__((section(".hotswap_guard")));

extern unsigned char __hotswap_bss_start[];
extern unsigned char __hotswap_bss_end[];

__attribute__((used, section(".zerobss")))
static const uint32_t g_hs_zero_bss[4] = {
    0x5A45524Fu, 1u,
    (uint32_t)(uintptr_t)__hotswap_bss_start,
    (uint32_t)(uintptr_t)__hotswap_bss_end,
};

__attribute__((used, section(".modulemeta")))
static const uint32_t g_hs_module_meta[4] = {
    GFX_MODULE_META_MAGIC, GFX_MODULE_ABI_VERSION, 0u, 0u,
};

#if defined(GFX_AI_AF_READONLY) || defined(GFX_AI_AF_MENU)
#ifdef GFX_AI_AF_MENU
#define GFX_HOTSWAP_COMPAT_AI_FLAGS \
    (GFX_HOTSWAP_FEATURE_AI_READONLY | GFX_HOTSWAP_FEATURE_AI_MENU)
#else
#define GFX_HOTSWAP_COMPAT_AI_FLAGS GFX_HOTSWAP_FEATURE_AI_READONLY
#endif
/* Lives in the 16-byte spare at the end of the fixed menu segment.  The
 * builder validates the explicit feature flags and ABI; older controllers
 * without this declaration are rejected when they reference fixed AI code. */
__attribute__((used, section(".rodata.lutmenu"), aligned(4)))
const uint32_t gfx_hotswap_compat[4] = {
    GFX_HOTSWAP_COMPAT_MAGIC,
    GFX_HOTSWAP_COMPAT_VERSION,
    GFX_HOTSWAP_ABI_VERSION,
    GFX_HOTSWAP_COMPAT_AI_FLAGS,
};
#endif

void *memcpy(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n-- > 0u) *d++ = *s++;
    return dst;
}

void *memset(void *dst, int c, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n-- > 0u) *d++ = (uint8_t)c;
    return dst;
}

static void hs_fence(void) {
    __asm__ volatile("dmb sy" ::: "memory");
}

static uint32_t hs_crc32_update(uint32_t crc, const void *data, uint32_t len) {
    const uint8_t *p = (const uint8_t *)data;
    while (len-- > 0u) {
        crc ^= *p++;
        for (uint32_t i = 0u; i < 8u; ++i) {
            uint32_t mask = 0u - (crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return crc;
}

static uint32_t hs_crc32(const void *data, uint32_t len) {
    return ~hs_crc32_update(0xFFFFFFFFu, data, len);
}

static void hs_dcache_clean(void *address, uint32_t len) {
    if (len == 0u) return;
    uintptr_t first = (uintptr_t)address & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)address + (uintptr_t)len - 1u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (uintptr_t line = first; line <= last; line += 64u) {
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"((uint32_t)line) : "memory");
        if (line > (uintptr_t)0xFFFFFF80u) break;
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

static void hs_dcache_clean_inv(void *address, uint32_t len) {
    if (len == 0u) return;
    uintptr_t first = (uintptr_t)address & ~(uintptr_t)63u;
    uintptr_t last = (uintptr_t)address + (uintptr_t)len - 1u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (uintptr_t line = first; line <= last; line += 64u) {
        __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" :: "r"((uint32_t)line) : "memory");
        if (line > (uintptr_t)0xFFFFFF80u) break;
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

static void hs_icache_invalidate(void) {
    uint32_t zero = 0u;
    __asm__ volatile(
        "dsb sy\n\t"
        "dsb ish\n\t"
        "mcr p15, 0, %0, c7, c1, 0\n\t"   /* ICIALLUIS: all cores, inner shareable */
        "mcr p15, 0, %0, c7, c5, 0\n\t"
        "mcr p15, 0, %0, c7, c1, 6\n\t"   /* BPIALLIS */
        "mcr p15, 0, %0, c7, c5, 6\n\t"
        "dsb sy\n\t"
        "dsb ish\n\t"
        "isb\n\t"
        :: "r"(zero) : "memory");
}

static uint32_t hs_irq_save(void) {
    uint32_t flags;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid if\n\t" : "=r"(flags) :: "memory");
    return flags;
}

static void hs_irq_restore(uint32_t flags) {
    __asm__ volatile("msr cpsr_c, %0\n\t" :: "r"(flags) : "memory");
}

static uint32_t hs_tick(void) {
    uint32_t ticks = 0u;
    XT4_TICK(&ticks, 0u);
    return ticks;
}

static void hs_fs_callback(int32_t status, uint32_t value) {
    g_hs.fs_status = (uint32_t)status;
    g_hs.fs_value = value;
    hs_fence();
    __atomic_store_n(&g_hs.fs_done, 1u, __ATOMIC_RELEASE);
}

static int hs_fs_wait(void) {
    uint32_t start = hs_tick();
    while (!__atomic_load_n(&g_hs.fs_done, __ATOMIC_ACQUIRE)) {
        if ((uint32_t)(hs_tick() - start) > HS_WAIT_TICKS) {
            g_hs.fs_dead = 1u;
            return 0;
        }
        (void)XT4_SLEEP_MS(1u);
    }
    hs_fence();
    return 1;
}

static int hs_drive_ok(char drive) {
    return drive >= 'A' && drive <= 'Z' &&
           XT4_FS_MOUNTED((uint32_t)drive) == 4u;
}

static int hs_lock_acquire(void) {
    for (uint32_t i = 0u; i < HS_LOCK_WAIT_ITERATIONS; ++i) {
        int r = gfx_card_lock_try();
        if (r > 0) return 1;
        if (r < 0) return -1;
        (void)XT4_SLEEP_MS(1u);
    }
    return 0;
}

static uint32_t hs_open_path(const char *path) {
    if (g_hs.fs_dead || path == (const char *)0 || path[0] == '\0') return 0u;
    g_hs_fs_drive = path[0];
    if (!hs_drive_ok(g_hs_fs_drive)) return 0u;
    g_hs.fs_done = 0u;
    g_hs.fs_status = 0u;
    g_hs.fs_value = 0u;
    hs_fence();
    (void)XT4_FS_OPEN(hs_fs_callback, path, 0u);
    if (!hs_fs_wait()) return 0u;
    if (g_hs.fs_status != 0u || g_hs.fs_value == 0u) return 0u;
    g_hs.open_ok++;
    return g_hs.fs_value;
}

static uint32_t hs_open(void) {
    return hs_open_path(GFX_HOTSWAP_FILE_PATH);
}

static int hs_fill(HsReader *reader) {
    if (reader->eof) return 0;
    char drive = g_hs_fs_drive != '\0' ? g_hs_fs_drive : 'A';
    if (g_hs.fs_dead || !hs_drive_ok(drive)) {
        g_hs.fs_dead = 1u;
        return -1;
    }
    hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
    g_hs.fs_done = 0u;
    g_hs.fs_status = 0u;
    g_hs.fs_value = 0u;
    hs_fence();
    XT4_FS_READ(hs_fs_callback, reader->handle, sizeof(g_hs_chunk), g_hs_chunk);
    if (!hs_fs_wait()) return -1;
    if (g_hs.fs_status == 8u) {
        reader->eof = 1u;
        reader->buffer_pos = 0u;
        reader->buffer_len = 0u;
        return 0;
    }
    if (g_hs.fs_status != 0u) return -1;
    uint32_t got = g_hs.fs_value;
    if (got == 0u) {
        reader->eof = 1u;
        reader->buffer_pos = 0u;
        reader->buffer_len = 0u;
        return 0;
    }
    if (got > sizeof(g_hs_chunk)) return -1;
    hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
    reader->buffer_pos = 0u;
    reader->buffer_len = got;
    g_hs.read_ok++;
    g_hs.bytes_read += got;
    return 1;
}

static int hs_read_exact(HsReader *reader, void *dst, uint32_t len) {
    uint8_t *out = (uint8_t *)dst;
    while (len > 0u) {
        if (reader->buffer_pos == reader->buffer_len) {
            if (hs_fill(reader) <= 0) return 0;
        }
        uint32_t avail = reader->buffer_len - reader->buffer_pos;
        uint32_t take = len < avail ? len : avail;
        memcpy(out, g_hs_chunk + reader->buffer_pos, take);
        out += take;
        reader->buffer_pos += take;
        len -= take;
    }
    return 1;
}

static int hs_skip(HsReader *reader, uint32_t len) {
    while (len > 0u) {
        if (reader->buffer_pos == reader->buffer_len) {
            if (hs_fill(reader) <= 0) return 0;
        }
        uint32_t avail = reader->buffer_len - reader->buffer_pos;
        uint32_t take = len < avail ? len : avail;
        reader->buffer_pos += take;
        len -= take;
    }
    return 1;
}

/* Close the handle and release (or poison) the shared card lock. */
static int hs_finish_file(uint32_t handle) {
    char drive = g_hs_fs_drive != '\0' ? g_hs_fs_drive : 'A';
    if (g_hs.fs_dead || !hs_drive_ok(drive)) {
        g_hs.fs_dead = 1u;
        gfx_card_lock_poison();
        return 0;
    }
    g_hs.fs_done = 0u;
    g_hs.fs_status = 0u;
    g_hs.fs_value = 0u;
    hs_fence();
    XT4_FS_CLOSE(hs_fs_callback, handle, 0u, 0u);
    if (!hs_fs_wait()) {
        g_hs.close_fail++;
        g_hs.fs_dead = 1u;
        gfx_card_lock_poison();
        return 0;
    }
    if (g_hs.fs_status != 0u) {
        g_hs.close_fail++;
        g_hs.fs_dead = 1u;
        gfx_card_lock_poison();
        return 0;
    }
    gfx_card_lock_release();
    return 1;
}

static int hs_range_ok(uint32_t slot, uint32_t address, uint32_t length) {
    if (length == 0u || (address & 3u) != 0u || address + length < address) return 0;
    if (slot == GFX_HOTSWAP_SLOT_B) {
        uint32_t end = address + length;
        return address >= GFX_HOTSWAP_SLOT_B_BASE &&
               end <= GFX_HOTSWAP_SLOT_B_BASE + GFX_HOTSWAP_SLOT_B_CAP;
    }
    if (slot != GFX_HOTSWAP_SLOT_A) return 0;
    /* Slot A is the existing fixed-address AF/eye module layout. */
    static const uint32_t ranges[4][2] = {
        { 0x00890000u, 0x00894200u }, /* AF .text; film_extra begins at 0x894200 */
        { 0x00898000u, 0x00898400u }, /* eye missing-retry helper */
        { 0x00899000u, 0x008995A0u }, /* eye flow/model .text; task begins at 0x8995a0 */
        { 0x0089A000u, 0x0089A8A0u }, /* 2200-byte eye ranker data */
    };
    uint32_t end = address + length;
    for (uint32_t i = 0u; i < 4u; ++i) {
        if (address >= ranges[i][0] && end <= ranges[i][1]) return 1;
    }
    return 0;
}

/* Returns target slot + 1, or 0 when the header is invalid. */
static uint32_t hs_validate_header(void) {
    HsHeader *h = &g_hs_header;
    if (h->magic != GFX_HOTSWAP_MAGIC ||
        h->version != GFX_HOTSWAP_FORMAT_VERSION ||
        h->header_size != GFX_HOTSWAP_HEADER_SIZE ||
        h->abi_version != GFX_HOTSWAP_ABI_VERSION) return 0u;
    if (h->total_size < GFX_HOTSWAP_HEADER_SIZE || h->total_size > HS_MAX_FILE_BYTES)
        return 0u;

    uint32_t expected_crc = h->header_crc32;
    h->header_crc32 = 0u;
    uint32_t actual_crc = hs_crc32(h, sizeof(*h));
    h->header_crc32 = expected_crc;
    if (actual_crc != expected_crc) return 0u;

    if (h->slot[0].slot_id != 0u || h->slot[1].slot_id != 1u) return 0u;
    uint32_t cursor = GFX_HOTSWAP_HEADER_SIZE;
    for (uint32_t s = 0u; s < GFX_HOTSWAP_SLOT_COUNT; ++s) {
        HsSlot *slot = &h->slot[s];
        if (slot->segment_count == 0u || slot->segment_count > GFX_HOTSWAP_MAX_SEGMENTS)
            return 0u;
        for (uint32_t j = 0u; j < slot->segment_count; ++j) {
            HsSegment *seg = &slot->segment[j];
            if (seg->length == 0u || seg->file_offset != cursor) return 0u;
            if (seg->length > 0x00100000u || cursor + seg->length < cursor) return 0u;
            cursor += seg->length;
        }
    }
    if (cursor != h->total_size) return 0u;

    uint32_t target = 1u - (g_hs.active_slot & 1u);
    HsSlot *slot = &h->slot[target];
    for (uint32_t j = 0u; j < slot->segment_count; ++j) {
        HsSegment *seg = &slot->segment[j];
        if (!hs_range_ok(target, seg->address, seg->length)) return 0u;
        for (uint32_t k = 0u; k < j; ++k) {
            HsSegment *other = &slot->segment[k];
            uint32_t a0 = seg->address, a1 = a0 + seg->length;
            uint32_t b0 = other->address, b1 = b0 + other->length;
            if (a0 < b1 && b0 < a1) return 0u;
        }
    }
    for (uint32_t i = 0u; i < GFX_HOTSWAP_DISPATCH_WORDS; ++i) {
        uint32_t word = slot->dispatch[i];
        if (i < GFX_HOTSWAP_DISPATCH_USED) {
            if (word == 0u || (word & 3u) != 0u ||
                !hs_range_ok(target, word, 4u)) return 0u;
        } else if (word != 0u) {
            return 0u;
        }
    }
    return target + 1u;
}

/* X-T4 maps the high RAM used for Slot B as XN (execute-never) by default:
 * L1[0x04500000] = 0x04516c16 (bit4 XN=1), while executable code sections
 * such as 0x00800000 use 0x00816c06 (bit4 XN=0).  Clearing bit4 of the
 * 1 MiB section descriptor and broadcasting a TLB invalidate makes the Slot B
 * section executable.  Fail closed if the table layout is unexpected. */
static int hs_make_slot_b_executable(void) {
    uint32_t ttbr0 = 0u;
    __asm__ volatile("mrc p15, 0, %0, c2, c0, 0" : "=r"(ttbr0));
    uint32_t table = ttbr0 & 0xFFFFC000u;
    volatile uint32_t *entry =
        (volatile uint32_t *)(uintptr_t)(table + 0x45u * 4u);
    uint32_t value = *entry;
    if ((value & 3u) != 2u || (value & 0xFFF00000u) != 0x04500000u) {
        hs_log_event(0xB6u, value, value, table, 0u);
        hs_log_flush();
        return 0;
    }
    if ((value & 0x10u) == 0u) {
        hs_log_event(0xB6u, value, value, table, 2u);
        hs_log_flush();
        return 1;
    }
    *entry = value & ~0x10u;
    hs_dcache_clean((void *)entry, 4u);
    uint32_t zero = 0u;
    __asm__ volatile(
        "dsb sy\n\t"
        "dsb ish\n\t"
        "mcr p15, 0, %0, c8, c3, 0\n\t" /* TLBIALLIS */
        "mcr p15, 0, %0, c8, c7, 0\n\t" /* TLBIALL */
        "dsb sy\n\t"
        "dsb ish\n\t"
        "isb\n\t"
        :: "r"(zero) : "memory");
    hs_log_event(0xB6u, value, value & ~0x10u, table, 1u);
    hs_log_flush();
    return 1;
}

static int hs_commit(uint32_t target, uint32_t generation, uint32_t header_crc) {
    HsSlot *slot = &g_hs_header.slot[target];
    for (uint32_t j = 0u; j < slot->segment_count; ++j) {
        HsSegment *seg = &slot->segment[j];
        hs_dcache_clean((void *)(uintptr_t)seg->address, seg->length);
    }
    hs_dcache_clean(&g_hs_header, sizeof(g_hs_header));
    if (target == GFX_HOTSWAP_SLOT_B) {
        if (!hs_make_slot_b_executable()) return 0;
        hs_icache_invalidate();
        hs_log_event(0xB7u, GFX_HOTSWAP_SLOT_PROBE_ADDR, 0u, 0u, 0u);
        hs_log_flush();
        uint32_t probe_result =
            ((uint32_t (*)(void))(uintptr_t)GFX_HOTSWAP_SLOT_PROBE_ADDR)();
        hs_log_event(0xB8u, probe_result, GFX_HOTSWAP_SLOT_PROBE_VALUE, 0u,
                     probe_result == GFX_HOTSWAP_SLOT_PROBE_VALUE ? 1u : 0u);
        hs_log_flush();
        if (probe_result != GFX_HOTSWAP_SLOT_PROBE_VALUE) return 0;
    }

    uint32_t flags = hs_irq_save();
    volatile uint32_t *trampoline =
        (volatile uint32_t *)(uintptr_t)(GFX_HOTSWAP_TRAMP_BASE + 4u);
    for (uint32_t i = 0u; i < GFX_HOTSWAP_DISPATCH_WORDS; ++i)
        trampoline[i * 2u] = slot->dispatch[i];
    hs_dcache_clean((void *)(uintptr_t)GFX_HOTSWAP_TRAMP_BASE, GFX_HOTSWAP_TRAMP_BYTES);
    hs_icache_invalidate();
    g_hs.active_slot = target;
    g_hs.generation = generation;
    g_hs.last_header_crc32 = header_crc;
    g_hs.last_target = target;
    g_hs.last_slot_segments = slot->segment_count;
    g_hs.commits++;
    hs_irq_restore(flags);
    return 1;
}

static char *hs_hex8(char *out, uint32_t value) {
    static const char digits[] = "0123456789ABCDEF";
    for (uint32_t shift = 28u; ; shift -= 4u) {
        *out++ = digits[(value >> shift) & 15u];
        if (shift == 0u) break;
    }
    return out;
}

static void hs_write_status(uint32_t target, uint32_t generation, uint32_t crc) {
    if (g_hs.fs_dead) return;
    int lr = hs_lock_acquire();
    if (lr <= 0) {
        if (lr < 0) g_hs.fs_dead = 1u;
        return;
    }
    if (!hs_drive_ok('A')) {
        gfx_card_lock_release();
        return;
    }
    char path[16] = "A:\\HS000001.TXT";
    static const char digits[] = "0123456789ABCDEF";
    uint32_t handle = 0u;
    for (;;) {
        g_hs.status_file_index++;
        if (g_hs.status_file_index > 0xFFFFFFu) {
            gfx_card_lock_release();
            return;
        }
        for (uint32_t i = 0u; i < 6u; ++i)
            path[5u + i] = digits[(g_hs.status_file_index >> (20u - i * 4u)) & 15u];
        uint32_t probe = XT4_SYNC_OPEN(path, 0u);
        if (!probe) break;
        if (XT4_SYNC_CLOSE(probe, 0u, 0u) != 0) {
            g_hs.close_fail++;
            g_hs.fs_dead = 1u;
            gfx_card_lock_poison();
            return;
        }
    }
    handle = XT4_SYNC_OPEN(path, 1u);
    if (!handle) {
        gfx_card_lock_release();
        return;
    }
    char text[96];
    char *p = text;
    const char *prefix = "XTH1 OK slot=";
    while (*prefix) *p++ = *prefix++;
    *p++ = (char)('0' + (target & 1u));
    const char *segs = " segs=";
    while (*segs) *p++ = *segs++;
    p = hs_hex8(p, g_hs.last_slot_segments);
    const char *gen = " gen=";
    while (*gen) *p++ = *gen++;
    p = hs_hex8(p, generation);
    const char *crcs = " crc=";
    while (*crcs) *p++ = *crcs++;
    p = hs_hex8(p, crc);
    *p++ = '\n';
    uint32_t text_len = (uint32_t)(p - text);
    int written = XT4_SYNC_WRITE(handle, text_len, text);
    int closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
    g_hs.status_result = (written == (int)text_len && closed == 0) ? 1u : 0u;
    if (closed != 0) {
        g_hs.close_fail++;
        g_hs.fs_dead = 1u;
        gfx_card_lock_poison();
        return;
    }
    g_hs.status_written = g_hs.status_result;
    gfx_card_lock_release();
}

static void hs_poll_once(void) {
    g_hs.polls++;
    if (g_hs.fs_dead) return;
    int lr = hs_lock_acquire();
    if (lr < 0) {
        g_hs.fs_dead = 1u;
        return;
    }
    if (lr == 0) return;

    uint32_t handle = hs_open();
    if (!handle) {
        if (g_hs.fs_dead) gfx_card_lock_poison();
        else gfx_card_lock_release();
        return;
    }
    HsReader reader;
    reader.handle = handle;
    reader.buffer_pos = 0u;
    reader.buffer_len = 0u;
    reader.eof = 0u;

    int ok = 1;
    int same = 0;
    uint32_t target = 0u;

    if (hs_fill(&reader) <= 0 || reader.buffer_len < sizeof(g_hs_header)) {
        ok = 0;
        g_hs.last_error = HS_ERR_READ;
    }
    if (ok) {
        memcpy(&g_hs_header, g_hs_chunk, sizeof(g_hs_header));
        reader.buffer_pos = sizeof(g_hs_header);
        if (!hs_skip(&reader, GFX_HOTSWAP_HEADER_SIZE - sizeof(g_hs_header))) {
            ok = 0;
            g_hs.last_error = HS_ERR_READ;
        }
    }
    if (ok) {
        uint32_t selected = hs_validate_header();
        if (!selected) {
            ok = 0;
            g_hs.last_error = HS_ERR_HEADER;
        } else {
            target = selected - 1u;
            if (g_hs.last_header_crc32 != 0u &&
                g_hs.last_header_crc32 == g_hs_header.header_crc32) {
                same = 1;
                ok = 0;
                g_hs.last_error = HS_ERR_NONE;
            }
        }
    }
    if (ok) {
        HsSlot *slot = &g_hs_header.slot[target];
        for (uint32_t s = 0u; s < GFX_HOTSWAP_SLOT_COUNT && ok; ++s) {
            HsSlot *cur = &g_hs_header.slot[s];
            for (uint32_t j = 0u; j < cur->segment_count; ++j) {
                HsSegment *seg = &cur->segment[j];
                if (s == target) {
                    if (!hs_read_exact(&reader, (void *)(uintptr_t)seg->address, seg->length)) {
                        ok = 0;
                        g_hs.last_error = HS_ERR_READ;
                    } else if (hs_crc32((const void *)(uintptr_t)seg->address,
                                        seg->length) != seg->crc32) {
                        ok = 0;
                        g_hs.last_error = HS_ERR_CRC;
                    }
                } else if (!hs_skip(&reader, seg->length)) {
                    ok = 0;
                    g_hs.last_error = HS_ERR_READ;
                }
                if (!ok) break;
            }
        }
        if (ok) {
            uint32_t crc = 0xFFFFFFFFu;
            for (uint32_t j = 0u; j < slot->segment_count; ++j) {
                HsSegment *seg = &slot->segment[j];
                crc = hs_crc32_update(crc, (const void *)(uintptr_t)seg->address,
                                      seg->length);
            }
            crc = ~crc;
            if (crc != slot->payload_crc32) {
                ok = 0;
                g_hs.last_error = HS_ERR_CRC;
            }
        }
    }

    if (!hs_finish_file(handle)) {
        ok = 0;
        if (g_hs.last_error == HS_ERR_NONE) g_hs.last_error = HS_ERR_CLOSE;
    }
    if (ok && !same) {
        if (hs_commit(target, g_hs_header.generation, g_hs_header.header_crc32)) {
            g_hs.last_error = HS_ERR_NONE;
            hs_write_status(target, g_hs_header.generation,
                            g_hs_header.header_crc32);
        } else {
            g_hs.last_error = HS_ERR_LAYOUT;
        }
    }
}

static uint16_t hs_htons(uint16_t value) {
    return (uint16_t)((value >> 8u) | (value << 8u));
}

static int hs_parse_dec(const char **cursor, uint32_t limit, uint32_t *out) {
    const char *p = *cursor;
    uint32_t value = 0u;
    uint32_t digits = 0u;
    while (*p >= '0' && *p <= '9') {
        value = value * 10u + (uint32_t)(*p - '0');
        if (value > limit) return 0;
        ++p;
        ++digits;
    }
    if (digits == 0u) return 0;
    *cursor = p;
    *out = value;
    return 1;
}

/* Accepted forms: "192.168.1.20:18765", "192.168.1.20 18765",
 * "192.168.1.20" (default port), with optional CR/LF/whitespace at the end. */
static int hs_parse_net_config(const char *text, uint32_t len,
                               uint32_t *ip_be, uint16_t *port) {
    char buf[64];
    if (len >= sizeof(buf)) len = (uint32_t)sizeof(buf) - 1u;
    memcpy(buf, text, len);
    buf[len] = '\0';
    const char *p = buf;
    uint32_t octet[4];
    for (uint32_t i = 0u; i < 4u; ++i) {
        if (!hs_parse_dec(&p, 255u, &octet[i])) return 0;
        if (i < 3u) {
            if (*p != '.') return 0;
            ++p;
        }
    }
    while (*p == ' ' || *p == '\t') ++p;
    uint32_t value = HS_NET_PORT_DEFAULT;
    if (*p == ':' || *p == ',') {
        ++p;
        while (*p == ' ' || *p == '\t') ++p;
        if (!hs_parse_dec(&p, 65535u, &value) || value == 0u) return 0;
    } else if (*p >= '0' && *p <= '9') {
        if (!hs_parse_dec(&p, 65535u, &value) || value == 0u) return 0;
    }
    if (*p != '\0' && *p != '\r' && *p != '\n' && *p != ' ' && *p != '\t') return 0;
    *ip_be = octet[0] | (octet[1] << 8u) | (octet[2] << 16u) | (octet[3] << 24u);
    *port = (uint16_t)value;
    return 1;
}

static void hs_read_net_config(void) {
    if (g_hs.net_configured || g_hs.fs_dead) return;
    if (!hs_drive_ok('A')) return;
    int locked = hs_lock_acquire();
    if (locked < 0) {
        g_hs.fs_dead = 1u;
        return;
    }
    if (locked == 0) return;
    uint32_t handle = hs_open_path(HS_NET_CONFIG_PATH);
    if (!handle) {
        if (g_hs.fs_dead) gfx_card_lock_poison();
        else gfx_card_lock_release();
        return;
    }
    HsReader reader;
    reader.handle = handle;
    reader.buffer_pos = 0u;
    reader.buffer_len = 0u;
    reader.eof = 0u;
    char text[64];
    uint32_t len = 0u;
    if (hs_fill(&reader) > 0) {
        len = reader.buffer_len > sizeof(text) - 1u
            ? (uint32_t)sizeof(text) - 1u : reader.buffer_len;
        memcpy(text, g_hs_chunk, len);
    }
    if (!hs_finish_file(handle)) return;
    if (len == 0u) return;
    uint32_t ip = 0u;
    uint16_t port = 0u;
    if (!hs_parse_net_config(text, len, &ip, &port)) return;
    g_hs.net_host_ip = ip;
    g_hs.net_host_port = port;
    g_hs.net_configured = 1u;
    hs_log_event(0xB0u, ip, port, g_hs.active_slot, GFX_HOTSWAP_ABI_VERSION);
    hs_log_flush();
}

static int hs_wlan_up(void) {
    return *(volatile uint32_t *)(uintptr_t)XT4_WLAN_HANDLE_ADDR != 0u;
}

static int hs_sock_wait(int fd, int write, uint32_t slices) {
    if (fd < 0 || fd >= 512) return 0;
    for (uint32_t i = 0u; i < slices; ++i) {
        if (!hs_wlan_up()) return 0;
        uint32_t fds[16];
        memset(fds, 0, sizeof(fds));
        fds[(uint32_t)fd >> 5u] |= 1u << ((uint32_t)fd & 31u);
        HsTimeval tv;
        tv.sec = 0;
        tv.usec = 20000;
        int rc = XT4_SOCK_SELECT(
            fd + 1,
            write ? (void *)0 : (void *)fds,
            write ? (void *)fds : (void *)0,
            (void *)0,
            &tv);
        if (rc > 0) return 1;
        if (rc < 0) return 0;
    }
    return 0;
}

static int hs_sock_send_all(int fd, const void *buffer, uint32_t len) {
    const uint8_t *p = (const uint8_t *)buffer;
    uint32_t offset = 0u;
    while (offset < len) {
        if (!hs_wlan_up()) return 0;
        int n = XT4_SOCK_SEND(fd, p + offset, (int)(len - offset),
                              (int)HS_NET_MSG_DONTWAIT);
        if (n > 0) {
            offset += (uint32_t)n;
            continue;
        }
        int err = XT4_SOCK_GET_ERR(fd);
        if (err == HS_NET_ERR_WOULDBLOCK &&
            hs_sock_wait(fd, 1, HS_NET_IO_SLICES)) continue;
        return 0;
    }
    return 1;
}

static int hs_sock_recv_all(int fd, void *buffer, uint32_t len) {
    uint8_t *p = (uint8_t *)buffer;
    uint32_t offset = 0u;
    while (offset < len) {
        if (!hs_wlan_up()) return 0;
        int n = XT4_SOCK_RECV(fd, p + offset, (int)(len - offset),
                              (int)HS_NET_MSG_DONTWAIT);
        if (n > 0) {
            offset += (uint32_t)n;
            continue;
        }
        if (n == 0) return 0;
        int err = XT4_SOCK_GET_ERR(fd);
        if (err == HS_NET_ERR_WOULDBLOCK &&
            hs_sock_wait(fd, 0, HS_NET_IO_SLICES)) continue;
        return 0;
    }
    return 1;
}

static int hs_sock_connect(void) {
    if (!hs_wlan_up()) return -1;
    int fd = XT4_SOCK_SOCKET(2, 1, 0);
    if (fd < 0) return -1;
    (void)XT4_SOCK_SET_BLOCKING(fd, 0);
    HsSockAddr sa;
    memset(&sa, 0, sizeof(sa));
    sa.len = 16u;
    sa.family = 2u;
    sa.port = hs_htons(g_hs.net_host_port);
    sa.address = g_hs.net_host_ip;
    int rc = XT4_SOCK_CONNECT(fd, &sa, 16);
    if (rc < 0) {
        int err = XT4_SOCK_GET_ERR(fd);
        if (err != HS_NET_ERR_WOULDBLOCK && err != HS_NET_ERR_INPROGRESS) {
            (void)XT4_SOCK_CLOSE(fd);
            return -1;
        }
        if (!hs_sock_wait(fd, 1, HS_NET_WAIT_SLICES)) {
            (void)XT4_SOCK_CLOSE(fd);
            return -1;
        }
    }
    return fd;
}

static int hs_net_send_log_status(int fd, uint32_t status) {
    HsNetLogHeader header;
    header.magic = HS_NET_LOG_MAGIC;
    header.status = status;
    header.file_index = 0u;
    header.reserved = 0u;
    return hs_sock_send_all(fd, &header, sizeof(header));
}

/* Uses the logger's current log path/size symbols (addresses passed by the
 * build script) to read the active AF log through the same async FileX API.
 * Wire format: 16-byte header, then [u32 len][len bytes] chunks, then a zero
 * length and a final IEEE CRC-32. */
static void hs_net_upload_log(int fd) {
#if defined(GFX_HOTSWAP_LOG_ACTIVE_ADDR) && defined(GFX_HOTSWAP_LOG_PATH_ADDR) && \
    defined(GFX_HOTSWAP_LOG_INDEX_ADDR)
    if (*(volatile uint32_t *)(uintptr_t)GFX_HOTSWAP_LOG_ACTIVE_ADDR == 0u) {
        (void)hs_net_send_log_status(fd, 1u);
        return;
    }
    int locked = hs_lock_acquire();
    if (locked <= 0) {
        if (locked < 0) g_hs.fs_dead = 1u;
        (void)hs_net_send_log_status(fd, 3u);
        return;
    }
    const volatile char *src =
        (const volatile char *)(uintptr_t)GFX_HOTSWAP_LOG_PATH_ADDR;
    char path[16];
    uint32_t i = 0u;
    for (; i < 15u; ++i) {
        char c = src[i];
        path[i] = c;
        if (c == '\0') break;
    }
    if (i == 15u) path[15] = '\0';
    if (path[0] < 'A' || path[0] > 'Z' || path[1] != ':') {
        gfx_card_lock_release();
        (void)hs_net_send_log_status(fd, 2u);
        return;
    }
    uint32_t handle = hs_open_path(path);
    if (!handle) {
        if (g_hs.fs_dead) gfx_card_lock_poison();
        else gfx_card_lock_release();
        (void)hs_net_send_log_status(fd, 4u);
        return;
    }
    HsNetLogHeader header;
    header.magic = HS_NET_LOG_MAGIC;
    header.status = 0u;
    header.file_index =
        *(volatile uint32_t *)(uintptr_t)GFX_HOTSWAP_LOG_INDEX_ADDR;
    header.reserved = 0u;
    if (!hs_sock_send_all(fd, &header, sizeof(header))) {
        (void)hs_finish_file(handle);
        return;
    }
    HsReader reader;
    reader.handle = handle;
    reader.buffer_pos = 0u;
    reader.buffer_len = 0u;
    reader.eof = 0u;
    uint32_t crc = 0xFFFFFFFFu;
    int ok = 1;
    for (;;) {
        int rc = hs_fill(&reader);
        if (rc < 0) {
            ok = 0;
            break;
        }
        if (rc == 0) break;
        uint32_t chunk = reader.buffer_len;
        if (!hs_sock_send_all(fd, &chunk, sizeof(chunk)) ||
            !hs_sock_send_all(fd, g_hs_chunk, chunk)) {
            ok = 0;
            break;
        }
        crc = hs_crc32_update(crc, g_hs_chunk, chunk);
    }
    if (!hs_finish_file(handle)) ok = 0;
    if (!ok) return;
    uint32_t zero = 0u;
    uint32_t final_crc = ~crc;
    if (!hs_sock_send_all(fd, &zero, sizeof(zero)) ||
        !hs_sock_send_all(fd, &final_crc, sizeof(final_crc))) return;
#else
    (void)hs_net_send_log_status(fd, 1u);
#endif
}

/* Diagnostic progress on the same TCP connection, while the server is still
 * sending ffboot.  Frame: {magic, (tag<<8)|stage, bytes_received, bytes_written}.
 * stage 1=file opened, 2=waiting for next socket chunk, 3=chunk received and
 * about to be written, 5=closing, 6=file closed.  The server reader consumes
 * these concurrently, so the last received frame survives a camera hang even
 * when the card logger cannot run because hs_net_sdota holds the card lock. */
static void hs_sdota_progress(int fd, uint32_t tag, uint32_t stage,
                              uint32_t received, uint32_t written) {
    uint32_t frame[4];
    frame[0] = HS_SDOTA_PROGRESS_MAGIC;
    frame[1] = (tag << 8u) | stage;
    frame[2] = received;
    frame[3] = written;
    (void)hs_sock_send_all(fd, frame, sizeof(frame));
}

static void hs_delta_progress(int fd, uint32_t code, uint32_t index,
                              uint32_t detail) {
    uint32_t frame[4];
    frame[0] = HS_DELTA_PROGRESS_MAGIC;
    frame[1] = code;
    frame[2] = index;
    frame[3] = detail;
    (void)hs_sock_send_all(fd, frame, sizeof(frame));
}

static int hs_sdota_write_file(const char *path, uint32_t length,
                               uint32_t expected_crc, int fd) {
    if (length == 0u) return 4;
    uint32_t mode = 1u;
    uint32_t handle = XT4_SYNC_OPEN(path, 1u);
    if (handle == 0u) {
        /* Some stock file systems refuse create mode for an existing file.
         * Fall back to the old probe/open-existing path (used by the SD
         * logger), but prefer create/overwrite first so a fresh file gets a
         * clean allocation chain. */
        uint32_t probe = XT4_SYNC_OPEN(path, 0u);
        if (probe == 0u) return 5;
        if (XT4_SYNC_CLOSE(probe, 0u, 0u) != 0) return 10;
        mode = 2u;
        handle = XT4_SYNC_OPEN(path, 2u);
        if (handle == 0u) return 5;
    }
    if (XT4_SYNC_SEEK(handle, 0ULL, 0u) != 0) {
        (void)XT4_SYNC_CLOSE(handle, 0u, 0u);
        return 6;
    }
    uint32_t crc = 0xFFFFFFFFu;
    uint32_t remaining = length;
    uint32_t received = 0u, written = 0u;
    uint32_t tag = g_hs_sdota_tag;
    int rc = 0;
    hs_sdota_progress(fd, tag, 1u, 0u, 0u);
    while (remaining > 0u) {
        uint32_t chunk = remaining > (uint32_t)sizeof(g_hs_chunk)
            ? (uint32_t)sizeof(g_hs_chunk) : remaining;
        hs_sdota_progress(fd, tag, 2u, received, written);
        if (!hs_sock_recv_all(fd, g_hs_chunk, chunk)) {
            rc = 3;
            break;
        }
        received += chunk;
        hs_sdota_progress(fd, tag, 3u, received, written);
        uint32_t off = 0u;
        while (off < chunk) {
            int n = XT4_SYNC_WRITE(handle, chunk - off, g_hs_chunk + off);
            if (n <= 0) {
                hs_log_event(0xBAu, 0x100u | mode,
                             (length - remaining) + off,
                             (uint32_t)n, handle);
                rc = 7;
                break;
            }
            off += (uint32_t)n;
        }
        if (rc != 0) break;
        written += chunk;
        crc = hs_crc32_update(crc, g_hs_chunk, chunk);
        remaining -= chunk;
    }
    hs_sdota_progress(fd, tag, 5u, received, written);
    int closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
    if (rc == 0 && closed != 0) rc = 8;
    if (rc == 0 && (~crc) != expected_crc) rc = 9;
    hs_sdota_progress(fd, tag, 6u, received, written);
    return rc;
}

/* Differential whole-image update.  The host sends a small header and one
 * record per changed 4 KiB page.  Each page is validated twice against the
 * existing file before it is touched, written through the same mode-2
 * seek/write pattern used by the SD logger, then read back through a fresh
 * read-mode handle and checked again.  This avoids the destructive mode-1
 * directory-entry replacement and the multi-minute open handle of the full
 * 70 MB SD_OTA path. */
__attribute__((noinline, used)) static void hs_net_delta(int fd) {
    HsDeltaHeader header;
    memset(&header, 0, sizeof(header));
    uint32_t status = 0u;
    int locked = hs_lock_acquire();
    if (locked <= 0) {
        if (locked < 0) g_hs.fs_dead = 1u;
        status = 1u;
        goto finish;
    }
    if (!hs_drive_ok('A')) {
        status = 2u;
        goto finish;
    }
    if (!hs_sock_recv_all(fd, &header, sizeof(header)) ||
        header.magic != HS_DELTA_MAGIC ||
        header.version != HS_DELTA_VERSION ||
        header.reserved != 0u ||
        header.ffboot_length < 0x4800u ||
        header.ffboot_length > HS_DELTA_MAX_FILE_BYTES ||
        header.ffinit_length < 0x4800u ||
        header.ffinit_length > HS_SDOTA_MAX_FFINIT_BYTES ||
        header.records == 0u || header.records > HS_DELTA_MAX_RECORDS) {
        status = 4u;
        goto finish;
    }
    hs_delta_progress(fd, 1u, 0u, header.records);
    for (uint32_t i = 0u; i < header.records; ++i) {
        HsDeltaRecord rec;
        if (!hs_sock_recv_all(fd, &rec, sizeof(rec))) {
            status = 3u;
            break;
        }
        if ((rec.file_id != 1u && rec.file_id != 2u) ||
            rec.length == 0u || rec.length > (uint32_t)sizeof(g_hs_chunk) ||
            (rec.offset & 4095u) != 0u) {
            status = 12u;
            break;
        }
        uint32_t file_length = rec.file_id == 1u ? header.ffboot_length
                                                 : header.ffinit_length;
        if (rec.offset > file_length || rec.length > file_length - rec.offset) {
            status = 12u;
            break;
        }
        const char *path = rec.file_id == 1u ? HS_SDOTA_FFBOOT_PATH
                                             : HS_SDOTA_FFINIT_PATH;
        int fail = 0;

        /* 1. Read the old page through a read-mode handle and verify base. */
        hs_delta_progress(fd, 10u, i, rec.offset);
        uint32_t handle = XT4_SYNC_OPEN(path, 0u);
        if (handle == 0u) { status = 5u; hs_delta_progress(fd, 0xFFu, i, 5u); break; }
        hs_delta_progress(fd, 11u, i, handle);
        if (XT4_SYNC_SEEK(handle, (unsigned long long)rec.offset, 0u) != 0) {
            status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 60u);
        }
        if (!fail) {
            hs_delta_progress(fd, 12u, i, rec.offset);
            hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
            int n = XT4_SYNC_READ(handle, rec.length, g_hs_chunk);
            hs_delta_progress(fd, 13u, i, (uint32_t)n);
            if (n != (int)rec.length) { status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 61u); }
            else {
                hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
                if (hs_crc32(g_hs_chunk, rec.length) != rec.old_crc32) {
                    status = 9u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 9u);
                } else {
                    hs_delta_progress(fd, 14u, i, 0u);
                }
            }
        }
        int closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
        if (closed != 0) {
            g_hs.fs_dead = 1u;
            gfx_card_lock_poison();
            if (!fail) status = 8u;
            fail = 1;
        }
        if (fail) break;

        /* 2. Receive the replacement page into RAM. */
        if (!hs_sock_recv_all(fd, g_hs_chunk, rec.length)) { status = 3u; break; }
        hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
        if (hs_crc32(g_hs_chunk, rec.length) != rec.new_crc32) {
            status = 10u; break;
        }

        /* 3. Overwrite exactly this page through mode 2 ('a', writable
         * existing file).  Stock FileX supports backward seeks and in-place
         * writes in this mode; mode 3 ('s') internally becomes 'w' and
         * destroys the old file.  The on-disk names MUST be uppercase
         * (FFBOOT.BIN / FFINIT.BIN): stock writable close hashes the raw
         * serialized UTF-16 filename to rebuild the exFAT NameHash, and a
         * lowercase on-disk name gets an invalid hash (fsck "Invalid file
         * name"). */
        hs_delta_progress(fd, 20u, i, 2u);
        handle = XT4_SYNC_OPEN(path, 2u);
        if (handle == 0u) { status = 5u; hs_delta_progress(fd, 0xFFu, i, 50u); break; }
        hs_delta_progress(fd, 21u, i, handle);
        if (XT4_SYNC_SEEK(handle, (unsigned long long)rec.offset, 0u) != 0) {
            status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 62u);
        } else {
            hs_delta_progress(fd, 22u, i, rec.offset);
        }
        if (!fail) {
            uint32_t off = 0u;
            while (off < rec.length) {
                uint32_t piece = rec.length - off;
                int n = XT4_SYNC_WRITE(handle, piece, g_hs_chunk + off);
                if (n <= 0 || (uint32_t)n > piece) { status = 7u; fail = 1; break; }
                off += (uint32_t)n;
            }
        }
        if (!fail) {
            hs_delta_progress(fd, 23u, i, rec.length);
            /* Leave the append-mode handle at the original EOF before close. */
            if (XT4_SYNC_SEEK(handle, (unsigned long long)file_length, 0u) != 0) {
                status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 65u);
            }
        }
        closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
        if (closed != 0) {
            g_hs.fs_dead = 1u;
            gfx_card_lock_poison();
            if (!fail) status = 8u;
            fail = 1;
            hs_delta_progress(fd, 0xFFu, i, 80u);
        } else if (!fail) {
            hs_delta_progress(fd, 24u, i, 0u);
        }
        if (fail) break;

        /* 4. Independent read-back through a fresh read-mode handle. */
        handle = XT4_SYNC_OPEN(path, 0u);
        if (handle == 0u) { status = 5u; hs_delta_progress(fd, 0xFFu, i, 51u); break; }
        hs_delta_progress(fd, 30u, i, handle);
        if (XT4_SYNC_SEEK(handle, (unsigned long long)rec.offset, 0u) != 0) {
            status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 63u);
        } else {
            hs_delta_progress(fd, 31u, i, rec.offset);
        }
        if (!fail) {
            hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
            int n = XT4_SYNC_READ(handle, rec.length, g_hs_chunk);
            hs_delta_progress(fd, 32u, i, (uint32_t)n);
            if (n != (int)rec.length) { status = 6u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 64u); }
            else {
                hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
                if (hs_crc32(g_hs_chunk, rec.length) != rec.new_crc32) {
                    status = 11u; fail = 1; hs_delta_progress(fd, 0xFFu, i, 11u);
                } else {
                    hs_delta_progress(fd, 33u, i, 0u);
                }
            }
        }
        closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
        if (closed != 0) {
            g_hs.fs_dead = 1u;
            gfx_card_lock_poison();
            if (!fail) status = 8u;
            fail = 1;
        }
        if (fail) break;
        hs_delta_progress(fd, 40u, i, 0u);
    }
finish:
    if (locked > 0) gfx_card_lock_release();
    if (status != 0u) hs_delta_progress(fd, 0xFFu, header.records, status);
    (void)hs_sock_send_all(fd, &status, sizeof(status));
    hs_log_event(0xB9u, status, header.ffboot_length, header.ffinit_length,
                 header.records);
    hs_log_flush();
}

/* Wireless whole-firmware write: receive ffboot.bin and ffinit.bin from the
 * host, write them to the SD root through the stock synchronous FileX
 * wrappers, and report a status code back.  The camera keeps running the old
 * RAM image; the new base takes effect on the next SD cold boot.
 * Status codes (also logged as event 0xB9.a):
 *   0 OK, 1 lock, 2 drive, 3 network, 4 metadata, 5 open, 6 seek,
 *   7 write, 8 close, 9 CRC mismatch, 10 probe close. */
static void hs_net_sdota(int fd) {
    HsSdOtaMeta meta;
    memset(&meta, 0, sizeof(meta));
    uint32_t status = 0u;
    int locked = hs_lock_acquire();
    if (locked <= 0) {
        if (locked < 0) g_hs.fs_dead = 1u;
        status = 1u;
        (void)hs_sock_send_all(fd, &status, sizeof(status));
        hs_log_event(0xB9u, status, 0u, 0u, 0u);
        hs_log_flush();
        return;
    }
    if (!hs_drive_ok('A')) {
        status = 2u;
        goto finish;
    }
    if (!hs_sock_recv_all(fd, &meta, sizeof(meta))) {
        status = 3u;
        goto finish;
    }
    if (meta.magic != HS_SDOTA_MAGIC ||
        meta.ffboot_length < 0x4800u ||
        meta.ffboot_length > HS_SDOTA_MAX_FFBOOT_BYTES ||
        meta.ffinit_length < 0x4800u ||
        meta.ffinit_length > HS_SDOTA_MAX_FFINIT_BYTES ||
        meta.flags != 0u) {
        status = 4u;
        goto finish;
    }
    g_hs_sdota_tag = 1u;
    status = (uint32_t)hs_sdota_write_file(
        HS_SDOTA_FFBOOT_PATH, meta.ffboot_length, meta.ffboot_crc32, fd);
    if (status == 0u) {
        g_hs_sdota_tag = 2u;
        status = (uint32_t)hs_sdota_write_file(
            HS_SDOTA_FFINIT_PATH, meta.ffinit_length, meta.ffinit_crc32, fd);
    }
finish:
    gfx_card_lock_release();
    (void)hs_sock_send_all(fd, &status, sizeof(status));
    hs_log_event(0xB9u, status, meta.ffboot_length, meta.ffinit_length, 0u);
    hs_log_flush();
}

static void hs_net_poll_once(void) {
    g_hs.net_last_err = 0u;
    if (!hs_wlan_up()) {
        g_hs.net_last_err = 1u;
        hs_net_diag(1u, *(volatile uint32_t *)(uintptr_t)XT4_WLAN_HANDLE_ADDR,
                    g_hs.polls, g_hs.net_configured, g_hs.net_last_err);
        return;
    }
    g_hs.net_attempts++;
    int fd = hs_sock_connect();
    if (fd < 0) {
        g_hs.net_fail++;
        g_hs.net_last_err = 2u;
        hs_net_diag(2u, g_hs.net_attempts, g_hs.net_fail,
                    g_hs.active_slot, g_hs.last_header_crc32);
        return;
    }
    g_hs.net_connects++;

    int ok = 1;
    int got_file = 0;
    int duplicate = 0;
    int commit = 0;
    uint32_t target = 0u;
    HsNetRequest request;
    request.magic = HS_NET_REQ_MAGIC;
    request.active_slot = g_hs.active_slot;
    request.last_header_crc32 = g_hs.last_header_crc32;
    request.abi_version = GFX_HOTSWAP_ABI_VERSION;
    HsNetResponse response;
    memset(&response, 0, sizeof(response));
    if (!hs_sock_send_all(fd, &request, sizeof(request)) ||
        !hs_sock_recv_all(fd, &response, sizeof(response))) ok = 0;
    if (ok && response.magic != HS_NET_RESP_MAGIC) ok = 0;
    if (ok && response.cmd == HS_NET_CMD_SENDLOG) {
        hs_net_upload_log(fd);
        (void)XT4_SOCK_CLOSE(fd);
        g_hs.net_last_err = 0u;
        return;
    }
    if (ok && response.cmd == HS_NET_CMD_DELTA) {
        if (response.length != 0u) {
            ok = 0;
        } else {
            hs_net_delta(fd);
            (void)XT4_SOCK_CLOSE(fd);
            g_hs.net_last_err = 0u;
            return;
        }
    }
    if (ok && response.cmd == HS_NET_CMD_SDOTA) {
        if (response.length != 0u) {
            ok = 0;
        } else {
            hs_net_sdota(fd);
            (void)XT4_SOCK_CLOSE(fd);
            g_hs.net_last_err = 0u;
            return;
        }
    }
    if (ok && response.cmd == HS_NET_CMD_HOTSWAP) {
        if (response.length == 0u ||
            response.length < GFX_HOTSWAP_HEADER_SIZE ||
            response.length > HS_MAX_FILE_BYTES + GFX_HOTSWAP_HEADER_SIZE) {
            ok = 0;
        } else {
            got_file = 1;
        }
    } else if (ok && response.cmd == HS_NET_CMD_NONE) {
        if (response.length != 0u) ok = 0;
    } else if (ok) {
        ok = 0;
    }
    if (ok && got_file) {
        g_hs.net_bytes += response.length;
        hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
        if (!hs_sock_recv_all(fd, g_hs_chunk, GFX_HOTSWAP_HEADER_SIZE)) ok = 0;
        if (ok) hs_dcache_clean_inv(g_hs_chunk, sizeof(g_hs_chunk));
        if (ok) {
            memcpy(&g_hs_header, g_hs_chunk, sizeof(g_hs_header));
            uint32_t selected = hs_validate_header();
            if (!selected || g_hs_header.total_size != response.length) {
                ok = 0;
                g_hs.last_error = HS_ERR_HEADER;
            } else {
                target = selected - 1u;
                if (g_hs.last_header_crc32 != 0u &&
                    g_hs.last_header_crc32 == g_hs_header.header_crc32) {
                    duplicate = 1;
                    ok = 0;
                    g_hs.last_error = HS_ERR_NONE;
                }
            }
        }
        if (ok) {
            for (uint32_t s = 0u; s < GFX_HOTSWAP_SLOT_COUNT && ok; ++s) {
                HsSlot *slot = &g_hs_header.slot[s];
                for (uint32_t j = 0u; j < slot->segment_count; ++j) {
                    HsSegment *seg = &slot->segment[j];
                    if (s == target) {
                        if (!hs_sock_recv_all(fd, (void *)(uintptr_t)seg->address,
                                              seg->length)) {
                            ok = 0;
                            g_hs.last_error = HS_ERR_READ;
                        } else {
                            hs_dcache_clean_inv((void *)(uintptr_t)seg->address,
                                                seg->length);
                            if (hs_crc32((const void *)(uintptr_t)seg->address,
                                         seg->length) != seg->crc32) {
                                ok = 0;
                                g_hs.last_error = HS_ERR_CRC;
                            }
                        }
                    } else {
                        uint32_t left = seg->length;
                        while (left > 0u) {
                            uint32_t chunk = left > sizeof(g_hs_chunk)
                                ? (uint32_t)sizeof(g_hs_chunk) : left;
                            if (!hs_sock_recv_all(fd, g_hs_chunk, chunk)) {
                                ok = 0;
                                g_hs.last_error = HS_ERR_READ;
                                break;
                            }
                            left -= chunk;
                        }
                    }
                    if (!ok) break;
                }
            }
        }
        if (ok) {
            HsSlot *slot = &g_hs_header.slot[target];
            uint32_t crc = 0xFFFFFFFFu;
            for (uint32_t j = 0u; j < slot->segment_count; ++j) {
                HsSegment *seg = &slot->segment[j];
                crc = hs_crc32_update(crc, (const void *)(uintptr_t)seg->address,
                                      seg->length);
            }
            crc = ~crc;
            if (crc != slot->payload_crc32) {
                ok = 0;
                g_hs.last_error = HS_ERR_CRC;
            } else {
                commit = 1;
            }
        }
    }
    (void)XT4_SOCK_CLOSE(fd);

    if (duplicate) {
        g_hs.net_duplicates++;
        g_hs.net_last_err = 5u;
        hs_net_diag(0u, g_hs.generation, g_hs.last_header_crc32,
                    g_hs.active_slot, 5u);
        return;
    }
    if (!ok) {
        g_hs.net_fail++;
        g_hs.net_last_err =
            (g_hs.last_error == HS_ERR_HEADER || g_hs.last_error == HS_ERR_CRC)
                ? 4u : 3u;
        hs_net_diag(3u, g_hs.last_error, g_hs.net_fail,
                    g_hs.net_attempts, g_hs.net_connects);
        return;
    }
    if (commit) {
        if (!hs_commit(target, g_hs_header.generation, g_hs_header.header_crc32)) {
            g_hs.net_fail++;
            g_hs.last_error = HS_ERR_LAYOUT;
            hs_net_diag(3u, g_hs.last_error, g_hs.net_fail,
                        g_hs.net_attempts, g_hs.net_connects);
            return;
        }
        g_hs.net_commits++;
        g_hs.last_error = HS_ERR_NONE;
        hs_write_status(target, g_hs_header.generation, g_hs_header.header_crc32);
        hs_log_event(0xB4u, target, g_hs.generation,
                     g_hs_header.header_crc32, g_hs.net_attempts);
        hs_log_flush();
        g_hs.diag_state = 0u;
        g_hs.diag_at = g_hs.net_attempts;
    }
    g_hs.net_last_err = 0u;
    hs_net_diag(0u, g_hs.generation, g_hs.last_header_crc32,
                g_hs.active_slot, 0u);
}

static void hs_task(uint32_t unused) {
    (void)unused;
    (void)XT4_SLEEP_MS(2000u);
    hs_read_net_config();
    hs_log_event(0xBDu, HS_BUILD_MARKER, GFX_HOTSWAP_ABI_VERSION, 0u, 0u);
    hs_log_flush();
    for (;;) {
        {
            extern void gfx_lut_menu_task(void);
            gfx_lut_menu_task();
        }
        if (g_hs.net_configured) {
            hs_net_poll_once();
        } else {
            hs_poll_once();
            if ((g_hs.polls & 7u) == 0u) hs_read_net_config();
        }
        (void)XT4_SLEEP_MS(HS_POLL_MS);
    }
}

__attribute__((section(".text.hotswap_entry")))
void gfx_hotswap_init(void) {
    if (__atomic_exchange_n(&g_hs_started, 1u, __ATOMIC_ACQ_REL) != 0u) return;
    for (volatile uint8_t *p = __hotswap_bss_start; p < __hotswap_bss_end; ++p) *p = 0u;
    {
        extern void gfx_lut_menu_init(void);
        gfx_lut_menu_init();
    }
    g_hs.magic = HS_STATE_MAGIC;
    g_hs.started = 1u;
    uint32_t task[6] = {
        2u, 0u,
        (uint32_t)(uintptr_t)hs_task,
        HS_TASK_PRIORITY,
        (uint32_t)sizeof(g_hs_stack),
        (uint32_t)(uintptr_t)g_hs_stack,
    };
    int result = XT4_TASK_CREATE(HS_TASK_ID, task);
    g_hs.task_result = (uint32_t)result;
    if (result == 0) (void)XT4_TASK_NAME(HS_TASK_ID, "hs-swap");
}
