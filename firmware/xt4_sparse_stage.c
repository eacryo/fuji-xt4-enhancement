/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 XP4 ffinit XTS1 sparse-RAM-image stage.
 *
 * This code is linked into the unused ffinit gap at 0xFFF13438 and called
 * from the fast-read RAM-entry hook (the BL at file offset 0x3388) with
 * I-cache enabled.  The unchanged fast-read program first copies the compact
 * XTS1 file to COMPRESSED_BASE (0x05000000), checks that the on-card file
 * length equals the ffinit config length, and verifies the CRC32 of the whole
 * compact file.  This stage then authenticates the 4 KiB XTS1 header (header
 * CRC32 and structural fields), copies each recorded nonzero run from the
 * compact payload to its final RAM page, zeroes every skipped image page
 * (including the tail), and optionally clears the temporary payload buffer
 * before returning to the hook (which disables I-cache and enters address 0).
 *
 * The per-run CRC32 values remain in the format for offline validation but
 * are not recomputed here: the fast-read path has already authenticated the
 * complete compact file, and every copy is bounds-checked to its exact page
 * length.  Any inconsistency halts in WFI (fail-closed).
 *
 * Addresses are X-T4 2.12 boot facts, not relocatable runtime allocations.
 */
#include <stdint.h>

#define COMPRESSED_BASE      0x05000000u
#define IMAGE_BASE           0x00000000u
#define HEADER_BYTES         0x1000u
#define PAGE_SIZE            0x1000u
#define IMAGE_BYTES          0x0433D000u
#define PAGE_COUNT           (IMAGE_BYTES / PAGE_SIZE)
#define MAX_RUNS             ((HEADER_BYTES - 44u) / 16u)
#define RECORD_OFFSET        44u
#define RECORD_SIZE          16u
#define HEADER_CRC_OFFSET    40u
#define EXPECTED_MAGIC       0x31535458u /* "XTS1" little-endian */
#define EXPECTED_VERSION     1u

/* Patched ffinit_load config words: payload address, payload length.  The
 * build script writes these at file offset 0x4780; checking them here makes
 * sure the XTS1 header describes exactly the bytes fast-read was told to load
 * and CRC-verify. */
#define FFINIT_CONFIG_BASE   0xFFF14780u
#define FFINIT_CONFIG_LENGTH (FFINIT_CONFIG_BASE + 4u)

/* Set to 0 to measure the scratch-clear cost; production builds clear. */
#ifndef XTS1_CLEAR_SCRATCH
#define XTS1_CLEAR_SCRATCH   1
#endif

static inline uint32_t load32(uint32_t address) {
    return *(const volatile uint32_t *)(uintptr_t)address;
}

static inline uint8_t load8(uint32_t address) {
    return *(const volatile uint8_t *)(uintptr_t)address;
}

__attribute__((noreturn)) static void halt_boot(void) {
    for (;;)
        __asm__ volatile("wfi" ::: "memory");
}

static void zero_words(uint32_t start, uint32_t end) {
    volatile uint32_t *p = (volatile uint32_t *)(uintptr_t)start;
    uint32_t words = (end - start) >> 2;
    while (words != 0u) {
        *p++ = 0u;
        words--;
    }
}

/* Both addresses and the length are 4 KiB aligned by the caller. */
static void copy_words(uint32_t dst, uint32_t src, uint32_t bytes) {
    volatile uint32_t *d = (volatile uint32_t *)(uintptr_t)dst;
    const volatile uint32_t *s = (const volatile uint32_t *)(uintptr_t)src;
    uint32_t words = bytes >> 2;
    do {
        *d++ = *s++;
    } while (--words != 0u);
}

/* Standard CRC-32 (reflected 0xEDB88320, init/xorout 0xFFFFFFFF) over the
 * 4 KiB header with the stored header_crc32 field treated as zero. */
static uint32_t crc32_header(uint32_t base) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < HEADER_BYTES; ++i) {
        uint32_t byte = 0u;
        if (i < HEADER_CRC_OFFSET || i >= HEADER_CRC_OFFSET + 4u)
            byte = load8(base + i);
        crc ^= byte;
        for (uint32_t bit = 0u; bit < 8u; ++bit)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

__attribute__((section(".text.entry"), used, noinline))
void xt4_sparse_entry(void) {
    if (load32(COMPRESSED_BASE + 0u) != EXPECTED_MAGIC)
        halt_boot();
    if (crc32_header(COMPRESSED_BASE) !=
        load32(COMPRESSED_BASE + HEADER_CRC_OFFSET))
        halt_boot();

    uint32_t version = load32(COMPRESSED_BASE + 4u);
    uint32_t header_bytes = load32(COMPRESSED_BASE + 8u);
    uint32_t image_bytes = load32(COMPRESSED_BASE + 12u);
    uint32_t page_size = load32(COMPRESSED_BASE + 16u);
    uint32_t page_count = load32(COMPRESSED_BASE + 20u);
    uint32_t run_count = load32(COMPRESSED_BASE + 24u);
    uint32_t payload_bytes = load32(COMPRESSED_BASE + 28u);

    if (version != EXPECTED_VERSION || header_bytes != HEADER_BYTES ||
        page_size != PAGE_SIZE || image_bytes != IMAGE_BYTES ||
        page_count != PAGE_COUNT || run_count == 0u ||
        run_count > MAX_RUNS || payload_bytes > IMAGE_BYTES)
        halt_boot();

    uint32_t file_bytes = HEADER_BYTES + payload_bytes;
    if (load32(FFINIT_CONFIG_BASE) != COMPRESSED_BASE ||
        load32(FFINIT_CONFIG_LENGTH) != file_bytes)
        halt_boot();

    uint32_t cursor_page = 0u;
    uint32_t cursor_src = HEADER_BYTES;
    for (uint32_t index = 0u; index < run_count; ++index) {
        uint32_t record = COMPRESSED_BASE + RECORD_OFFSET +
                          index * RECORD_SIZE;
        uint32_t dst_page = load32(record + 0u);
        uint32_t src_offset = load32(record + 4u);
        uint32_t pages = load32(record + 8u);
        /* record + 12 is the per-run CRC32, validated offline only. */

        if (pages == 0u || dst_page < cursor_page ||
            dst_page >= PAGE_COUNT || pages > PAGE_COUNT - dst_page ||
            src_offset != cursor_src || src_offset > file_bytes)
            halt_boot();

        uint32_t run_bytes = pages * PAGE_SIZE;
        if (run_bytes > file_bytes - src_offset)
            halt_boot();

        uint32_t dst_addr = IMAGE_BASE + dst_page * PAGE_SIZE;
        zero_words(cursor_page * PAGE_SIZE, dst_addr);
        copy_words(dst_addr, COMPRESSED_BASE + src_offset, run_bytes);
        cursor_page = dst_page + pages;
        cursor_src = src_offset + run_bytes;
    }
    if (cursor_src != file_bytes)
        halt_boot();
    zero_words(cursor_page * PAGE_SIZE, IMAGE_BYTES);

#if XTS1_CLEAR_SCRATCH
    zero_words(COMPRESSED_BASE, COMPRESSED_BASE + file_bytes);
#endif
    __asm__ volatile("dsb sy" ::: "memory");
}
