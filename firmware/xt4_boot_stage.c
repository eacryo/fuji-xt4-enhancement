/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 XP4 ffinit compressed-RAM-image stage.
 *
 * This code is linked into the unused ffinit gap at 0xFFF13438 and called
 * from the fast-read RAM-entry hook with I-cache enabled.  The unchanged
 * fast-read program first copies the compact XT4Z file to COMPRESSED_BASE and
 * verifies its file CRC32.  This stage validates the XT4Z header, zero-fills
 * skipped image regions, and decompresses each raw LZ4 block directly to its
 * final RAM address before returning to the hook (which then disables I-cache
 * and enters address 0).  The per-run/header CRC32 fields remain in the format
 * for offline validation but are not recomputed here: the unchanged fast-read
 * path has already authenticated the complete compressed payload, and every
 * decode is bounds-checked to its exact output length.  After a successful
 * decode the temporary compressed buffer is cleared so the application sees
 * the same post-image DRAM state as with the raw boot path.
 *
 * Addresses are X-T4 2.12 boot facts, not relocatable runtime allocations.
 */
#include <stdint.h>
#include "boot_timing.h"

#define COMPRESSED_BASE 0x05000000u
#define IMAGE_BASE      0x00000000u
#define HEADER_BYTES    0x1000u
#define PAGE_SIZE       0x1000u
#define MAX_RUNS        64u
#define EXPECTED_MAGIC  0x5A345458u /* "XT4Z" little-endian */

static inline uint32_t load32(uint32_t address) {
    return *(const volatile uint32_t *)(uintptr_t)address;
}

static inline uint32_t pmu_read_cycles(void) {
    uint32_t value;
    __asm__ volatile("mrc p15, 0, %0, c9, c13, 0" : "=r"(value));
    return value;
}

static inline uint32_t pmu_read_control(void) {
    uint32_t value;
    __asm__ volatile("mrc p15, 0, %0, c9, c12, 0" : "=r"(value));
    return value;
}

static inline uint32_t load32_aligned(const void *p) {
    uint32_t value;
    __asm__ volatile("ldr %0, [%1]" : "=r"(value) : "r"(p) : "memory");
    return value;
}

static inline void store32_aligned(void *p, uint32_t value) {
    __asm__ volatile("str %0, [%1]" :: "r"(value), "r"(p) : "memory");
}

/* Safe for arbitrary source alignment; loads only aligned 32-bit words and
 * extracts the requested four bytes.  Callers guarantee four readable bytes
 * at p (compressed/image buffers have room past the logical decode point). */
static inline uint32_t load32_unaligned_safe(const uint8_t *p) {
    uintptr_t address = (uintptr_t)p;
    uint32_t shift = (uint32_t)(address & 3u) * 8u;
    uint32_t lo = load32_aligned((const void *)(address & ~(uintptr_t)3u));
    if (shift == 0u)
        return lo;
    uint32_t hi = load32_aligned((const void *)((address & ~(uintptr_t)3u) + 4u));
    return (lo >> shift) | (hi << (32u - shift));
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
        uint32_t word = load32_unaligned_safe(src);
        store32_aligned(dst, word);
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
            store32_aligned(dst, pattern);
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

__attribute__((naked, section(".text.timing"), used, noinline))
void xt4_boot_timing_entry(void) {
    __asm__ volatile(
        "push {r0-r3, r12, lr}\n"
        "mov r0, #15\n"                       /* PMCR: E|P|C|D (/64) */
        "mcr p15, 0, r0, c9, c12, 0\n"
        "mov r0, #0x80000000\n"               /* enable cycle counter */
        "mcr p15, 0, r0, c9, c12, 1\n"
        "ldr r1, =0x0455b000\n"
        "mrc p15, 0, r0, c9, c12, 0\n"        /* PMCR readback */
        "str r0, [r1, #32]\n"                 /* timing[8] */
        "mrc p15, 0, r0, c9, c12, 1\n"        /* PMCNTENSET readback */
        "str r0, [r1, #36]\n"                 /* timing[9] */
        "mrc p15, 0, r0, c9, c13, 0\n"        /* PMCCNTR at entry */
        "str r0, [r1, #8]\n"                  /* timing[2] = boot cycles */
        "ldr r0, =0x504d5531\n"
        "str r0, [r1, #4]\n"                  /* timing[1] = PMU marker */
        "ldr r0, =0x42544d31\n"
        "dsb sy\n"
        "str r0, [r1, #0]\n"                  /* publish magic last */
        "dsb sy\n"
        "pop {r0-r3, r12, lr}\n"
        "ldr pc, 9990f\n"
        ".ltorg\n"
        "9990: .word 0xfff14198\n"
    );
}

__attribute__((section(".text.decomp"), used, noinline))
void xt4_boot_decompress_stage(void) {
    volatile uint32_t *timing =
        (volatile uint32_t *)(uintptr_t)XT4_BOOT_TIMING_ADDR;
    timing[6] = pmu_read_control();
    if ((timing[6] & 1u) == 0u) {
        /* The fast-read/FileX path may leave the PMU disabled.  Re-enable the
         * counter (E=1, D=1 /64, no counter reset) so the decompression phase
         * is measured even if the read phase counter stopped earlier. */
        __asm__ volatile(
            "mov r0, #9\n"
            "mcr p15, 0, r0, c9, c12, 0\n"
            "mov r0, #0x80000000\n"
            "mcr p15, 0, r0, c9, c12, 1\n"
            ::: "r0", "memory"
        );
    }
    uint32_t t_enter = pmu_read_cycles();
    timing[3] = t_enter;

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
    zero_words(COMPRESSED_BASE, COMPRESSED_BASE + file_bytes);
    uint32_t t_end = pmu_read_cycles();
    timing[4] = t_end;
    timing[7] = pmu_read_control();
    timing[10] = load32(0x0005BB64u);
    timing[5] = XT4_BOOT_TIMING_VERSION;
    __asm__ volatile("dsb sy" ::: "memory");
}
