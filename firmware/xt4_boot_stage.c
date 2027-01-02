/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 XP4 ffinit compressed-RAM-image stage.
 *
 * This code is linked into the unused ffinit gap at 0xFFF13438 and called
 * from the fast-read RAM-entry hook with I-cache enabled.  The unchanged
 * fast-read program first copies the compact XT4Z file to COMPRESSED_BASE and
 * verifies its file CRC32.  This stage validates the XT4Z header, zero-fills
 * skipped image regions, and decompresses each raw LZ4 block directly to its
 * final RAM address before returning to the hook (which then disables I-cache
 * and enters address 0).  The per-run CRC32 fields remain in the format for
 * offline validation but are not recomputed here: the unchanged fast-read
 * path has already authenticated the complete compressed payload, and every
 * decode is bounds-checked to its exact output length.
 *
 * Addresses are X-T4 2.12 boot facts, not relocatable runtime allocations.
 */
#include <stdint.h>

#define COMPRESSED_BASE 0x05000000u
#define IMAGE_BASE      0x00000000u
#define HEADER_BYTES    0x1000u
#define PAGE_SIZE       0x1000u
#define MAX_RUNS        64u
#define EXPECTED_MAGIC  0x5A345458u /* "XT4Z" little-endian */

/* The ffinit template's table-driven CRC32 routine at 0xFFF14160. */
typedef uint32_t (*Crc32Fn)(const void *, uint32_t);
static const Crc32Fn crc32_bytes =
    (Crc32Fn)(uintptr_t)0xFFF14160u;

static inline uint32_t load32(uint32_t address) {
    return *(const volatile uint32_t *)(uintptr_t)address;
}

__attribute__((noreturn)) static void halt_boot(void) {
    for (;;)
        __asm__ volatile("wfi" ::: "memory");
}

static void zero_words(uint32_t start, uint32_t end) {
    volatile uint32_t *p = (volatile uint32_t *)(uintptr_t)start;
    while (start < end) {
        *p++ = 0u;
        start += 4u;
    }
}

static inline void copy_forward(uint8_t *dst, const uint8_t *src, uint32_t len) {
    while (len != 0u && (((uintptr_t)dst & 3u) != 0u)) {
        *dst++ = *src++;
        len--;
    }
    while (len >= 4u) {
        uint32_t word;
        __builtin_memcpy(&word, src, 4u);
        __builtin_memcpy(dst, &word, 4u);
        src += 4u;
        dst += 4u;
        len -= 4u;
    }
    while (len-- != 0u)
        *dst++ = *src++;
}

static inline void copy_match(uint8_t *dst, uint32_t offset, uint32_t len) {
    const uint8_t *match = dst - offset;
    if (offset == 1u) {
        const uint32_t pattern = (uint32_t)match[0] * 0x01010101u;
        while (len != 0u && (((uintptr_t)dst & 3u) != 0u)) {
            *dst++ = (uint8_t)pattern;
            len--;
        }
        while (len >= 4u) {
            __builtin_memcpy(dst, &pattern, 4u);
            dst += 4u;
            len -= 4u;
        }
        while (len-- != 0u)
            *dst++ = (uint8_t)pattern;
        return;
    }
    if (offset >= 4u) {
        copy_forward(dst, match, len);
        return;
    }
    while (len-- != 0u)
        *dst++ = *match++;
}

static int lz4_block_to(uint32_t src_addr, uint32_t src_size,
                        uint32_t dst_addr, uint32_t dst_size) {
    const uint8_t *src = (const uint8_t *)(uintptr_t)src_addr;
    const uint8_t *src_end = src + src_size;
    uint8_t *dst = (uint8_t *)(uintptr_t)dst_addr;
    const uint8_t *dst_start = dst;
    uint8_t *dst_end = dst + dst_size;

    while (src < src_end) {
        uint32_t token = *src++;
        uint32_t literals = token >> 4;
        if (literals == 15u) {
            uint32_t extra;
            do {
                if (src >= src_end)
                    return -1;
                extra = *src++;
                literals += extra;
            } while (extra == 255u);
        }
        if ((uint32_t)(src_end - src) < literals ||
            (uint32_t)(dst_end - dst) < literals)
            return -1;
        if (literals >= 8u)
            copy_forward(dst, src, literals);
        else
            for (uint32_t i = 0u; i < literals; ++i)
                dst[i] = src[i];
        src += literals;
        dst += literals;

        if (src == src_end)
            break;
        if ((uint32_t)(src_end - src) < 2u)
            return -1;
        uint32_t offset = (uint32_t)src[0] | ((uint32_t)src[1] << 8);
        src += 2u;
        if (offset == 0u || offset > (uint32_t)(dst - dst_start))
            return -1;

        uint32_t match = token & 15u;
        if (match == 15u) {
            uint32_t extra;
            do {
                if (src >= src_end)
                    return -1;
                extra = *src++;
                match += extra;
            } while (extra == 255u);
        }
        match += 4u;
        if ((uint32_t)(dst_end - dst) < match)
            return -1;
        copy_match(dst, offset, match);
        dst += match;
    }
    return dst == dst_end ? 0 : -1;
}

__attribute__((section(".text.entry"), used, noinline))
void xt4_boot_decompress_stage(void) {
    uint32_t magic = load32(COMPRESSED_BASE + 0u);
    uint32_t version = load32(COMPRESSED_BASE + 4u);
    uint32_t header_bytes = load32(COMPRESSED_BASE + 8u);
    uint32_t image_bytes = load32(COMPRESSED_BASE + 12u);
    uint32_t page_size = load32(COMPRESSED_BASE + 16u);
    uint32_t page_count = load32(COMPRESSED_BASE + 20u);
    uint32_t run_count = load32(COMPRESSED_BASE + 24u);
    uint32_t payload_bytes = load32(COMPRESSED_BASE + 28u);

    if (magic != EXPECTED_MAGIC || version != 1u ||
        header_bytes != HEADER_BYTES || page_size != PAGE_SIZE ||
        image_bytes != page_count * PAGE_SIZE ||
        run_count == 0u || run_count > MAX_RUNS)
        halt_boot();

    volatile uint32_t *header = (volatile uint32_t *)(uintptr_t)COMPRESSED_BASE;
    uint32_t stored_header_crc = header[10];
    header[10] = 0u;
    __asm__ volatile("dsb sy" ::: "memory");
    uint32_t header_crc = crc32_bytes((const void *)(uintptr_t)COMPRESSED_BASE,
                                     HEADER_BYTES);
    header[10] = stored_header_crc;
    __asm__ volatile("dsb sy" ::: "memory");
    if (header_crc != stored_header_crc)
        halt_boot();

    uint32_t table_bytes = run_count * 20u;
    if (table_bytes > HEADER_BYTES - 44u)
        halt_boot();
    uint32_t file_bytes = HEADER_BYTES + payload_bytes;
    uint32_t cursor_page = 0u;

    for (uint32_t index = 0u; index < run_count; ++index) {
        uint32_t record = COMPRESSED_BASE + 44u + index * 20u;
        uint32_t dst_page = load32(record + 0u);
        uint32_t src_offset = load32(record + 4u);
        uint32_t pages = load32(record + 8u);
        uint32_t compressed_size = load32(record + 12u);

        if (pages == 0u || dst_page < cursor_page ||
            dst_page > page_count || pages > page_count - dst_page ||
            src_offset < HEADER_BYTES || src_offset > file_bytes ||
            compressed_size == 0u ||
            compressed_size > file_bytes - src_offset)
            halt_boot();

        uint32_t dst_addr = dst_page * PAGE_SIZE;
        uint32_t raw_size = pages * PAGE_SIZE;
        zero_words(cursor_page * PAGE_SIZE, dst_addr);
        if (lz4_block_to(COMPRESSED_BASE + src_offset, compressed_size,
                         dst_addr, raw_size) != 0)
            halt_boot();
        cursor_page = dst_page + pages;
    }
    zero_words(cursor_page * PAGE_SIZE, image_bytes);
    __asm__ volatile("dsb sy" ::: "memory");
}
