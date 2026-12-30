/* SPDX-License-Identifier: GPL-2.0-only
 * X-T4 2.12 Phase 2a: SD-card 3D LUT loader with explicit card configuration.
 *
 * Ported from kevin-hoomes/GFX100S-3000LUT payload/src/pro_card_load.c and the
 * streaming .cube parser in pro_hw_lut_rawconv.c (GPL-2.0-only).  The FAT/FS
 * access uses X-T4 2.12 stock firmware entry points instead of the GFX100S
 * ones.  All X-T4 addresses below were located by static comparison of the
 * decoded 2.12 firmware with GFX100S 2.13 and the project's SDboot base, and
 * were exercised in the FujiMod application-start emulator; they are not yet
 * verified on a real camera.  Nothing here writes to the card or to internal
 * flash.
 *
 * Modified for the X-T4 port by the fuji-xt4-face project, 2026-12-29:
 *   - X-T4 synchronous FileX wrappers (open/read/close) and LUT routing
 *     addresses instead of GFX100S addresses;
 *   - single-open sequential read, mounted/driver checks before every stage;
 *   - finite ThreadX sleep (0x0004DDEC) for transient retries, no waiting
 *     inside stock hooks, and card-lock poisoning when a close cannot be
 *     confirmed;
 *   - per-task lookup route snapshot, stricter .cube syntax checks;
 *   - shared one-file gate with the SD logger (firmware/card_lock.h).
 *
 * Phase 2a scope:
 *   - no stock film simulation is changed unless A:\LUT.CFG enables a LUT;
 *   - A:\LUT.CFG selects FOLDER=LT1..LT64 and FILE=name.CUB, matching the
 *     GFX100S-3000LUT card layout (LTn folders, .CUB files).  The config is
 *     a temporary headless selector until the X-T4 menu UI exists;
 *   - one low-priority ThreadX task reads the selected file sequentially in
 *     8 KiB pieces (one open, reads, one close);
 *   - a streaming integer .cube parser resamples into the 16x16x16 12-bit
 *     hardware table (4096 x 4 x u16 = 32 KiB);
 *   - the table is published atomically and exposed through the X-T4 3D LUT
 *     count/pointer hooks as one extra LUT id (stock_count) only when the
 *     configured file loaded successfully;
 *   - the LUT id / bypass / enable call sites inside the stock X-T4 LUT
 *     lookup and enable functions are redirected to our wrappers only while
 *     the table is ready; before that every wrapper calls the stock code.
 *
 * The look applies to the stock LUT pipeline (live view and stills) only in
 * the explicit configured-custom mode.  Without LUT.CFG or with ENABLE=0 all
 * hooks pass through and standard film simulations keep their stock LUTs.
 * The SDBoot base firmware is xt4-212-patcher based and remaps
 * LUT ids 2/3 for its added NOSTALGIC Neg. / REALA ACE film modes; those two
 * keep their own tables.
 */
#include <stdint.h>
#include <stddef.h>
#include "module_meta.h"
#include "card_lock.h"

/* ------------------------------------------------------------------------- */
/* X-T4 2.12 stock entry points (static-analysis candidates)                 */
/* ------------------------------------------------------------------------- */
#define XT4_TASK_CREATE     ((int (*)(uint32_t, const void *))0x0004C1E0u)
#define XT4_TASK_NAME       ((int (*)(uint32_t, const char *))0x00058FD8u)
/* 0x0004DDEC is the finite ThreadX sleep: it sets the thread timer from the
 * argument and suspends; unlike 0x0005199C (wait for wake with timeout
 * 0xFFFFFFFF) it returns on its own.  Argument unit: the wrapper divides by 10
 * and adds one, so a few milliseconds is a safe lower bound for a tick. */
#define XT4_SLEEP_MS        ((int (*)(uint32_t))0x0004DDECu)
#define XT4_TICK            ((void (*)(uint32_t *, uint32_t))0x0127EC30u)
#define XT4_FS_MOUNTED      ((uint32_t (*)(uint32_t))0x01279528u)
#define XT4_SYNC_OPEN       ((uint32_t (*)(const char *, uint32_t))0x0127A55Cu)
/* Found by disassembling the stock sync wrapper region: read(handle, len, buf)
 * returns the byte count (0 at EOF, negative on error). */
#define XT4_SYNC_READ       ((int (*)(uint32_t, uint32_t, void *))0x0127A6C4u)
#define XT4_SYNC_CLOSE      ((int (*)(uint32_t, uint32_t, uint32_t))0x0127A658u)
#define XT4_PARAM_GET       ((uint32_t (*)(uint32_t))0x01263954u)
#define XT4_LUT_GET_COUNT   ((uint32_t (*)(void))0x0119E1ACu)
#define XT4_LUT_GET_PTR     ((uint32_t (*)(void **, uint32_t))0x0119E168u)
#define XT4_LUT_HELPER      ((int32_t (*)(const void *))0x0208A9A4u)
#define XT4_LUT_DRIVE_SLOTS ((volatile uint32_t *)0x018EAA2Cu) /* drive-'A' -> slot */
#define XT4_LUT_DRIVERS     ((volatile uint32_t *)0x018EACD8u) /* slot -> driver vtable */

#define XT4_LUT_PARAM_ID      0x1FC1Bu

enum {
    PIECE = 8192,
    SLICE = 2048,
    MAX_CUBE_BYTES = 8u * 1024u * 1024u,
    NODE_COUNT = 4096u,
    TABLE_WORDS = NODE_COUNT * 4u,
    LUT_TASK_ID = 202u,
    LUT_TASK_PRIORITY = 13u,
    LUT_ATTEMPTS = 30u,
    CARD_LOCK_WAIT_ITERATIONS = 1000u,
    LUT_CONFIG_BYTES = 64u
};

enum {
    CUBE_OK = 0,
    CUBE_ERR_ARG = -1,
    CUBE_ERR_UNSUPPORTED_DIM = -2,
    CUBE_ERR_SYNTAX = -3,
    CUBE_ERR_TRUNCATED = -4,
    CUBE_ERR_OVERFLOW = -5
};

/* Non-parser failures.  Kept away from CUBE_ERR_* so logs cannot confuse a
 * timeout with an unsupported LUT size. */
enum {
    LUT_ERR_FS_TIMEOUT = -20,
    LUT_ERR_NO_DRIVE = -21,
    LUT_ERR_LOCK = -22,
    LUT_ERR_OPEN = -23,
    LUT_ERR_READ = -24,
    LUT_ERR_CARD_LOST = -25,
    LUT_ERR_DEAD = -26,
    LUT_ERR_CLOSE = -27,
    LUT_CFG_MISSING = -40,
    LUT_CFG_DISABLED = -41
};

enum {
    DBG_ATTEMPTS, DBG_DRIVE_OK, DBG_OPEN_OK, DBG_READ_OK, DBG_BYTES,
    DBG_PARSE_RC, DBG_HITS_ENABLE, DBG_HITS_PARAM, DBG_HITS_HELPER,
    DBG_HITS_COUNT, DBG_HITS_PTR, DBG_HITS_CUSTOM, DBG_HITS_CLOSE_FAIL,
    DBG_TASK_CREATED, DBG_TABLE_PTR, DBG_READY, DBG_MAX
};

/* ------------------------------------------------------------------------- */
/* Metadata and zero-init declarations                                       */
/* ------------------------------------------------------------------------- */
extern unsigned char __lut_bss_start[];
extern unsigned char __lut_bss_end[];

__attribute__((used, section(".zerobss")))
static const uint32_t g_lut_zero_bss[4] = {
    0x5A45524Fu, 1u,
    (uint32_t)(unsigned long)__lut_bss_start,
    (uint32_t)(unsigned long)__lut_bss_end
};
__attribute__((used, section(".modulemeta")))
static const uint32_t g_lut_module_meta[4] = {
    GFX_MODULE_META_MAGIC, GFX_MODULE_ABI_VERSION, 0u, 0u
};

/* Small zero-initialized guard words inside the ffboot image. */
static volatile uint32_t g_lut_start_lock __attribute__((section(".bss.guard")));
static volatile uint32_t g_lut_started __attribute__((section(".bss.guard")));
static volatile uint32_t g_lut_ready __attribute__((section(".bss.guard")));
static volatile uint32_t g_lut_dbg[DBG_MAX] __attribute__((section(".bss.guard")));

/* ------------------------------------------------------------------------- */
/* Tiny freestanding helpers / cache maintenance                             */
/* ------------------------------------------------------------------------- */
#define FENCE() __asm__ volatile("dmb sy" ::: "memory")

static void mem_zero(void *dst, uint32_t len) {
    uint8_t *p = (uint8_t *)dst;
    while (len--) *p++ = 0u;
}

static uint32_t tick_now(void) {
    uint32_t t = 0u;
    XT4_TICK(&t, 0u);
    return t;
}

static void sleep_ticks(uint32_t ticks) {
    uint32_t start = tick_now();
    while ((uint32_t)(tick_now() - start) < ticks) {
        (void)XT4_SLEEP_MS(1u);
    }
}

static void dcache_clean_range(void *addr, uint32_t len) {
    uintptr_t start = (uintptr_t)addr;
    uintptr_t last = start + (uintptr_t)(len - 1u);
    uintptr_t line = start & ~(uintptr_t)63u;
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"((uint32_t)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Clean+invalidate for CPU-owned buffers that the stock FS layer may also
 * touch.  Our buffers are 64-byte aligned and full lines, so this is safe. */
static void dcache_clean_inv_range(void *addr, uint32_t len) {
    uintptr_t start = (uintptr_t)addr;
    uintptr_t last = start + (uintptr_t)(len - 1u);
    uintptr_t line = start & ~(uintptr_t)63u;
    __asm__ volatile("dsb sy" ::: "memory");
    for (; line <= last; line += 64u)
        __asm__ volatile("mcr p15, 0, %0, c7, c14, 1" :: "r"((uint32_t)line) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

/* ------------------------------------------------------------------------- */
/* Streaming .cube parser (ported from GFX100S-3000LUT, GPL-2.0-only)        */
/* ------------------------------------------------------------------------- */
typedef struct {
    uint16_t *dst_lut;
    uint32_t src_dim, total_nodes, parsed_nodes;
    uint32_t r_idx, g_idx, b_idx;
    int32_t dom_min_q16[3], dom_max_q16[3], dom_inv_span_q16[3];
    char title[32];
    uint32_t any_line;
    char line_buf[96];
    uint32_t line_len;
    uint8_t line_overflow, has_size, dom_ready, finished, error_code;
    uint8_t reserved[3];
} CubeStream;

static int is_space(char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

static char to_upper_ascii(char c) {
    return (c >= 'a' && c <= 'z') ? (char)(c - ('a' - 'A')) : c;
}

static int starts_with_kw(const char *s, const char *kw) {
    while (*kw) {
        if (to_upper_ascii(*s) != *kw) return 0;
        s++; kw++;
    }
    return *s == '\0' || is_space(*s);
}

static int parse_cube_q16(const char **pp, int32_t *out_q16) {
    /* Decimal parsing with explicit significant digits and a decimal exponent:
     * value = mant * 10^exp10.  At most 6 significant digits are kept (below
     * Q16 resolution); extra integer digits raise exp10, extra fractional
     * digits are dropped.  This handles 50e-2, 50000e-5 and 0.000001e6
     * without falling into libgcc 64-bit division. */
    const char *p = *pp;
    int neg = 0, has_digit = 0, seen_nonzero = 0;
    uint32_t mant = 0u, sig = 0u;
    int32_t exp10 = 0;
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '-') { neg = 1; p++; }
    else if (*p == '+') p++;
    while (*p >= '0' && *p <= '9') {
        has_digit = 1;
        uint32_t d = (uint32_t)(*p - '0');
        if (mant == 0u && d == 0u) {
            /* leading integer zero */
        } else if (sig < 6u) {
            mant = mant * 10u + d;
            sig++;
            seen_nonzero = 1;
        } else {
            exp10++;
        }
        p++;
    }
    if (*p == '.') {
        p++;
        while (*p >= '0' && *p <= '9') {
            has_digit = 1;
            uint32_t d = (uint32_t)(*p - '0');
            if (!seen_nonzero && d == 0u) {
                exp10--;
            } else if (sig < 6u) {
                mant = mant * 10u + d;
                sig++;
                seen_nonzero = 1;
                exp10--;
            }
            /* further fractional digits are below the 6-digit precision */
            p++;
        }
    }
    if (!has_digit) return 0;
    if (*p == 'e' || *p == 'E') {
        int eneg = 0;
        int32_t eval = 0;
        p++;
        if (*p == '-') { eneg = 1; p++; }
        else if (*p == '+') p++;
        if (*p < '0' || *p > '9') return 0;
        while (*p >= '0' && *p <= '9') {
            if (eval < 60) eval = eval * 10 + (*p - '0');
            p++;
        }
        exp10 += eneg ? -eval : eval;
    }
    uint32_t mag;
    if (mant == 0u) {
        mag = 0u;
    } else if (exp10 >= 0) {
        while (exp10 > 0) {
            if (mant > 16u) { mant = 16u; break; }
            mant *= 10u;
            exp10--;
        }
        if (mant > 16u) mant = 16u;
        mag = mant << 16;
    } else {
        int32_t k = -exp10;
        if (k > 12) {
            mag = 0u;
        } else {
            uint32_t q = 0u;
            if (k >= 10) {
                /* mant/10^4 loses < 1e-6 of the value here: below Q16 rounding. */
                uint32_t m2 = mant / 10000u;
                uint32_t denom = 1u;
                for (int32_t i = 0; i < k - 4; i++) denom *= 10u;
                q = (m2 * 65536u + denom / 2u) / denom;
            } else {
                uint32_t div = 1u;
                for (int32_t i = 0; i < k; i++) div *= 10u;
                if (k <= 4 && mant >= 16u * div) {
                    q = 16u << 16;
                } else {
                    /* floor((mant<<16)/div) and remainder with 32-bit arithmetic.
                     * (mant<<16) has at most 36 bits; r stays < div <= 1e9. */
                    uint32_t r = 0u;
                    for (int i = 35; i >= 0; i--) {
                        uint32_t bit = i >= 16 ? ((mant >> (i - 16)) & 1u) : 0u;
                        r = (r << 1) | bit;
                        if (r >= div) { r -= div; q = (q << 1) | 1u; }
                        else q <<= 1;
                    }
                    if (r >= (div + 1u) / 2u) q++;
                    if (q > (16u << 16)) q = 16u << 16;
                }
            }
            mag = q;
        }
    }
    *out_q16 = neg ? -(int32_t)mag : (int32_t)mag;
    *pp = p;
    return 1;
}

static int parse_u32_tok(const char **pp, uint32_t *out_val) {
    const char *p = *pp;
    uint32_t v = 0u;
    int has = 0;
    while (*p == ' ' || *p == '\t') p++;
    while (*p >= '0' && *p <= '9') {
        has = 1;
        if (v < 1000000u) v = v * 10u + (uint32_t)(*p - '0');
        p++;
    }
    if (!has) return 0;
    *out_val = v;
    *pp = p;
    return 1;
}

/* The .cube tokens must be separated by horizontal whitespace; "0.1-0.2+0.3"
 * is not three numbers. */
static int require_space(const char **pp) {
    const char *p = *pp;
    if (*p != ' ' && *p != '\t') return 0;
    while (*p == ' ' || *p == '\t') p++;
    *pp = p;
    return 1;
}

static int only_space_or_comment(const char *p) {
    while (*p == ' ' || *p == '\t') p++;
    return *p == '\0' || *p == '#';
}

static uint32_t cube_corner_weight512(uint32_t rr, uint32_t rg, uint32_t rb,
                                      uint32_t cr, uint32_t cg, uint32_t cb) {
    if (rr == 0u && rg == 0u && rb == 0u)
        return (cr == 0u && cg == 0u && cb == 0u) ? 512u : 0u;
    uint32_t wr[2] = {15u - rr, rr};
    uint32_t wg[2] = {15u - rg, rg};
    uint32_t wb[2] = {15u - rb, rb};
    uint32_t w[8], sum = 0u, max_i = 0u, max_w = 0u, k;
    for (k = 0u; k < 8u; k++) {
        uint32_t p = wr[k & 1u] * wg[(k >> 1) & 1u] * wb[(k >> 2) & 1u];
        uint32_t wk = (p * 512u + 1687u) / 3375u;
        w[k] = wk; sum += wk;
        if (wk >= max_w) { max_w = wk; max_i = k; }
    }
    if (sum < 512u) w[max_i] += 512u - sum;
    else if (sum > 512u) w[max_i] -= sum - 512u;
    return w[(cb << 2) | (cg << 1) | cr];
}

static uint32_t find_axis_hits(uint32_t s, uint32_t n_minus_1,
                               uint8_t out_t[2], uint8_t out_c[2], uint8_t out_rem[2]) {
    uint32_t cnt = 0u;
    uint32_t approx = (s * 15u) / n_minus_1;
    uint32_t t_lo = approx > 0u ? approx - 1u : 0u;
    uint32_t t_hi = approx + 1u <= 15u ? approx + 1u : 15u;
    for (uint32_t t = t_lo; t <= t_hi; t++) {
        uint32_t num = t * n_minus_1;
        uint32_t i0 = num / 15u;
        uint32_t rem = num % 15u;
        if (s == i0) {
            out_t[cnt] = (uint8_t)t; out_c[cnt] = 0u; out_rem[cnt] = (uint8_t)rem;
            if (++cnt == 2u) break;
        } else if (rem != 0u && s == i0 + 1u) {
            out_t[cnt] = (uint8_t)t; out_c[cnt] = 1u; out_rem[cnt] = (uint8_t)rem;
            if (++cnt == 2u) break;
        }
    }
    return cnt;
}

static void accum_packed21(uint16_t *dst, uint32_t node, uint32_t w,
                           uint32_t r12, uint32_t g12, uint32_t b12) {
    uint32_t *slot = (uint32_t *)(void *)(dst + (node << 2));
    uint64_t pack = (uint64_t)slot[0] | ((uint64_t)slot[1] << 32);
    uint32_t ar = (uint32_t)(pack & 0x1FFFFFu) + w * r12;
    uint32_t ag = (uint32_t)((pack >> 21) & 0x1FFFFFu) + w * g12;
    uint32_t ab = (uint32_t)((pack >> 42) & 0x1FFFFFu) + w * b12;
    uint64_t out = (uint64_t)(ar & 0x1FFFFFu) |
                   ((uint64_t)(ag & 0x1FFFFFu) << 21) |
                   ((uint64_t)(ab & 0x1FFFFFu) << 42);
    slot[0] = (uint32_t)out;
    slot[1] = (uint32_t)(out >> 32);
}

static uint32_t q16_to_u12(int32_t val, int32_t min, int32_t inv_span) {
    int64_t diff = (int64_t)val - (int64_t)min;
    int64_t norm = (diff * (int64_t)inv_span) >> 16;
    if (norm <= 0) return 0u;
    if (norm >= 65536) return 4095u;
    uint32_t u = (uint32_t)((norm * 4095 + 32768) >> 16);
    return u > 4095u ? 4095u : u;
}

static int32_t cube_process_line(CubeStream *st, const char *line) {
    const char *p = line;
    while (*p == ' ' || *p == '\t') p++;
    if (*p == '\0' || *p == '#') return CUBE_OK;

    if (starts_with_kw(p, "TITLE")) {
        p += 5;
        while (*p == ' ' || *p == '\t') p++;
        if (*p == '"') p++;
        uint32_t k = 0u;
        while (*p && *p != '"' && *p != '\r' && *p != '\n' && k + 1u < sizeof(st->title))
            st->title[k++] = *p++;
        st->title[k] = '\0';
        return CUBE_OK;
    }
    if (starts_with_kw(p, "LUT_3D_SIZE")) {
        uint32_t dim = 0u;
        if (st->has_size) return CUBE_ERR_SYNTAX;
        p += 11;
        if (!parse_u32_tok(&p, &dim)) return CUBE_ERR_SYNTAX;
        if (!only_space_or_comment(p)) return CUBE_ERR_SYNTAX;
        if (dim < 16u || dim > 65u) return CUBE_ERR_UNSUPPORTED_DIM;
        st->src_dim = dim;
        st->total_nodes = dim * dim * dim;
        st->has_size = 1u;
        return CUBE_OK;
    }
    if (starts_with_kw(p, "LUT_1D_SIZE") || starts_with_kw(p, "LUT_1D_INPUT_RANGE"))
        return CUBE_ERR_UNSUPPORTED_DIM;
    if (starts_with_kw(p, "DOMAIN_MIN")) {
        int32_t v[3];
        if (st->parsed_nodes > 0u) return CUBE_ERR_SYNTAX;
        p += 10;
        if (!parse_cube_q16(&p, &v[0]) || !require_space(&p) ||
            !parse_cube_q16(&p, &v[1]) || !require_space(&p) ||
            !parse_cube_q16(&p, &v[2]) || !only_space_or_comment(p))
            return CUBE_ERR_SYNTAX;
        for (int i = 0; i < 3; i++) st->dom_min_q16[i] = v[i];
        st->dom_ready = 0u;
        return CUBE_OK;
    }
    if (starts_with_kw(p, "DOMAIN_MAX")) {
        int32_t v[3];
        if (st->parsed_nodes > 0u) return CUBE_ERR_SYNTAX;
        p += 10;
        if (!parse_cube_q16(&p, &v[0]) || !require_space(&p) ||
            !parse_cube_q16(&p, &v[1]) || !require_space(&p) ||
            !parse_cube_q16(&p, &v[2]) || !only_space_or_comment(p))
            return CUBE_ERR_SYNTAX;
        for (int i = 0; i < 3; i++) st->dom_max_q16[i] = v[i];
        st->dom_ready = 0u;
        return CUBE_OK;
    }
    if (starts_with_kw(p, "LUT_3D_INPUT_RANGE")) {
        int32_t lo, hi;
        p += 18;
        if (!parse_cube_q16(&p, &lo) || !require_space(&p) ||
            !parse_cube_q16(&p, &hi) || lo != 0 || hi != 65536 ||
            !only_space_or_comment(p))
            return CUBE_ERR_SYNTAX;
        return CUBE_OK;
    }
    if ((*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z')) return CUBE_ERR_SYNTAX;
    if (!st->has_size) return CUBE_ERR_SYNTAX;
    if (st->parsed_nodes >= st->total_nodes) return CUBE_ERR_OVERFLOW;
    if (!st->dom_ready) {
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            if (st->dom_min_q16[ch] != 0 || st->dom_max_q16[ch] != 65536)
                return CUBE_ERR_SYNTAX;
            st->dom_inv_span_q16[ch] = 65536;
        }
        st->dom_ready = 1u;
    }
    uint32_t r = st->r_idx, g = st->g_idx, b = st->b_idx, dim = st->src_dim;
    uint8_t bt[2], bc[2], br[2], gt[2], gc[2], gr[2], rt[2], rc[2], rr[2];
    uint32_t nb = dim == 16u ? 1u : find_axis_hits(b, dim - 1u, bt, bc, br);
    uint32_t ng = 0u, nr = 0u;
    if (dim == 16u) {
        bt[0] = (uint8_t)b; bc[0] = 0u; br[0] = 0u;
        gt[0] = (uint8_t)g; gc[0] = 0u; gr[0] = 0u; ng = 1u;
        rt[0] = (uint8_t)r; rc[0] = 0u; rr[0] = 0u; nr = 1u;
    } else if (nb > 0u) {
        ng = find_axis_hits(g, dim - 1u, gt, gc, gr);
        if (ng > 0u) nr = find_axis_hits(r, dim - 1u, rt, rc, rr);
    }
    int32_t rv, gv, bv;
    if (!parse_cube_q16(&p, &rv) || !require_space(&p) ||
        !parse_cube_q16(&p, &gv) || !require_space(&p) ||
        !parse_cube_q16(&p, &bv))
        return CUBE_ERR_SYNTAX;
    while (*p == ' ' || *p == '\t') p++;
    if (*p && *p != '#') return CUBE_ERR_SYNTAX;
    if (nb > 0u && ng > 0u && nr > 0u) {
        uint32_t r12 = q16_to_u12(rv, st->dom_min_q16[0], st->dom_inv_span_q16[0]);
        uint32_t g12 = q16_to_u12(gv, st->dom_min_q16[1], st->dom_inv_span_q16[1]);
        uint32_t b12 = q16_to_u12(bv, st->dom_min_q16[2], st->dom_inv_span_q16[2]);
        if (dim == 16u) {
            accum_packed21(st->dst_lut, r + (g << 4) + (b << 8), 512u, r12, g12, b12);
        } else {
            for (uint32_t ib = 0u; ib < nb; ib++) {
                for (uint32_t ig = 0u; ig < ng; ig++) {
                    for (uint32_t ir = 0u; ir < nr; ir++) {
                        uint32_t w = cube_corner_weight512(rr[ir], gr[ig], br[ib],
                                                           rc[ir], gc[ig], bc[ib]);
                        if (w > 0u) {
                            uint32_t node = (uint32_t)rt[ir] +
                                            ((uint32_t)gt[ig] << 4) +
                                            ((uint32_t)bt[ib] << 8);
                            accum_packed21(st->dst_lut, node, w, r12, g12, b12);
                        }
                    }
                }
            }
        }
    }
    st->parsed_nodes++;
    if (++r >= dim) { r = 0u; if (++g >= dim) { g = 0u; b++; } }
    st->r_idx = r; st->g_idx = g; st->b_idx = b;
    return CUBE_OK;
}

static int32_t cube_init(CubeStream *st, uint16_t *dst) {
    if (!st || !dst || (((uintptr_t)dst & 3u) != 0u)) return CUBE_ERR_ARG;
    mem_zero(st, (uint32_t)sizeof(*st));
    mem_zero(dst, TABLE_WORDS * 2u);
    st->dst_lut = dst;
    for (int i = 0; i < 3; i++) {
        st->dom_max_q16[i] = 65536;
        st->dom_inv_span_q16[i] = 65536;
    }
    return CUBE_OK;
}

static int32_t cube_feed(CubeStream *st, const char *chunk, uint32_t len) {
    if (!st || (!chunk && len) || st->finished) return CUBE_ERR_ARG;
    if (st->error_code) return -(int32_t)st->error_code;
    for (uint32_t i = 0u; i < len; i++) {
        char c = chunk[i];
        if (c == '\0') {
            /* An embedded NUL would silently truncate the C-string line. */
            st->error_code = (uint8_t)(-CUBE_ERR_SYNTAX);
            return CUBE_ERR_SYNTAX;
        }
        if (c == '\n' || c == '\r') {
            if (st->line_len > 0u) {
                if (st->line_overflow) {
                    st->error_code = (uint8_t)(-CUBE_ERR_OVERFLOW);
                    return CUBE_ERR_OVERFLOW;
                }
                st->line_buf[st->line_len] = '\0';
                const char *line = st->line_buf;
                if (!st->any_line && line[0] == '\xEF' && line[1] == '\xBB' && line[2] == '\xBF')
                    line += 3;
                st->any_line = 1u;
                int32_t rc = cube_process_line(st, line);
                if (rc != CUBE_OK) {
                    st->error_code = (uint8_t)(-rc);
                    return rc;
                }
                st->line_len = 0u;
                st->line_overflow = 0u;
            }
        } else if (st->line_len + 1u < (uint32_t)sizeof(st->line_buf)) {
            st->line_buf[st->line_len++] = c;
        } else {
            uint32_t s = 0u;
            st->line_buf[st->line_len] = '\0';
            while (s < st->line_len && is_space(st->line_buf[s])) s++;
            if (s == st->line_len ||
                (st->line_buf[s] != '#' && !starts_with_kw(&st->line_buf[s], "TITLE"))) {
                st->line_overflow = 1u;
                st->error_code = (uint8_t)(-CUBE_ERR_OVERFLOW);
                return CUBE_ERR_OVERFLOW;
            }
        }
    }
    return CUBE_OK;
}

static int32_t cube_finish(CubeStream *st) {
    if (!st || !st->dst_lut) return CUBE_ERR_ARG;
    if (st->error_code) return -(int32_t)st->error_code;
    if (st->finished) return CUBE_OK;
    if (st->line_len > 0u) {
        if (st->line_overflow) return CUBE_ERR_OVERFLOW;
        st->line_buf[st->line_len] = '\0';
        int32_t rc = cube_process_line(st, st->line_buf);
        if (rc != CUBE_OK) return rc;
        st->line_len = 0u;
    }
    if (!st->has_size || st->parsed_nodes != st->total_nodes) return CUBE_ERR_TRUNCATED;
    for (uint32_t idx = 0u; idx < NODE_COUNT; idx++) {
        uint32_t *slot = (uint32_t *)(void *)(st->dst_lut + (idx << 2));
        uint64_t pack = (uint64_t)slot[0] | ((uint64_t)slot[1] << 32);
        uint32_t r12 = ((uint32_t)(pack & 0x1FFFFFu) + 256u) >> 9;
        uint32_t g12 = ((uint32_t)((pack >> 21) & 0x1FFFFFu) + 256u) >> 9;
        uint32_t b12 = ((uint32_t)((pack >> 42) & 0x1FFFFFu) + 256u) >> 9;
        if (r12 > 4095u) r12 = 4095u;
        if (g12 > 4095u) g12 = 4095u;
        if (b12 > 4095u) b12 = 4095u;
        st->dst_lut[(idx << 2) + 0u] = (uint16_t)r12;
        st->dst_lut[(idx << 2) + 1u] = (uint16_t)g12;
        st->dst_lut[(idx << 2) + 2u] = (uint16_t)b12;
        st->dst_lut[(idx << 2) + 3u] = 0u;
    }
    dcache_clean_range(st->dst_lut, NODE_COUNT * 8u);
    st->finished = 1u;
    return CUBE_OK;
}

/* ------------------------------------------------------------------------- */
/* BSS state                                                                 */
/* ------------------------------------------------------------------------- */
static uint16_t g_lut_table[TABLE_WORDS] __attribute__((aligned(64)));
static uint8_t g_lut_piece[PIECE] __attribute__((aligned(64)));
static uint8_t g_lut_stack[8192] __attribute__((aligned(16)));
static CubeStream g_lut_cube;
static char g_lut_path[64];
static char g_lut_cfg_buf[LUT_CONFIG_BYTES] __attribute__((aligned(64)));
static volatile uint32_t g_lut_fs_dead;
/* 4-byte placeholder that makes the ELF declare the shared card-lock word in
 * the guard segment (the builder then checks zero base bytes and overlap).
 * The lock itself is accessed by absolute address in card_lock.h. */
__attribute__((used, section(".bss.cardlock")))
static volatile uint32_t g_lut_cardlock_word;

static int drive_ready(char drive) {
    if (drive < 'A' || drive > 'B') return 0;
    uint32_t slot = XT4_LUT_DRIVE_SLOTS[drive - 'A'];
    if (slot >= 2u || slot == 0xFFFFFFFFu) return 0;
    return XT4_LUT_DRIVERS[slot] != 0u;
}

/* The stock 0x01279528 wrapper is the X-T4 counterpart of the GFX
 * FS_MOUNTED check: drive -> slot -> mount state (4 = mounted). */
static int drive_ok(char drive) {
    if (!drive_ready(drive)) return 0;
    uint32_t m = XT4_FS_MOUNTED((uint32_t)drive);
    __atomic_store_n(&g_lut_dbg[DBG_DRIVE_OK], m, __ATOMIC_RELAXED);
    return m == 4u;
}

/* 1 acquired, 0 busy/timeout, -1 poisoned by an unconfirmed close. */
static int card_lock_acquire(void) {
    for (uint32_t i = 0u; i < CARD_LOCK_WAIT_ITERATIONS; i++) {
        int r = gfx_card_lock_try();
        if (r > 0) return 1;
        if (r < 0) return -1;
        (void)XT4_SLEEP_MS(1u);
    }
    return 0;
}

/* ------------------------------------------------------------------------- */
/* Phase 2a headless selector: A:\LUT.CFG                                    */
/* One line: LT1\NAME.CUB ... LT64\NAME.CUB, or OFF / empty for stock LUTs.  */
/* ------------------------------------------------------------------------- */
static int32_t lut_cfg_parse(void) {
    char *p = g_lut_cfg_buf;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    uint32_t n = 0u;
    while (p[n] != '\0' && p[n] != '\r' && p[n] != '\n') n++;
    while (n > 0u && (p[n - 1u] == ' ' || p[n - 1u] == '\t')) n--;
    if (n == 0u) return LUT_CFG_DISABLED;
    if (n == 3u && (p[0] | 0x20) == 'o' &&
        (p[1] | 0x20) == 'f' && (p[2] | 0x20) == 'f')
        return LUT_CFG_DISABLED;
    if (n < 8u || p[0] != 'L' || p[1] != 'T' || p[2] < '1' || p[2] > '9')
        return -1;
    uint32_t flen;
    if (p[3] == '\\') {
        flen = 3u;
    } else if (p[3] >= '0' && p[3] <= '9' && p[4] == '\\') {
        uint32_t num = (uint32_t)(p[2] - '0') * 10u + (uint32_t)(p[3] - '0');
        if (num > 64u) return -1;
        flen = 4u;
    } else {
        return -1;
    }
    uint32_t fname = flen + 1u;
    uint32_t fnlen = n - fname;
    if (fnlen < 5u || fnlen > 47u || p[fname] == '.' ||
        p[n - 4u] != '.' ||
        (p[n - 3u] | 0x20) != 'c' ||
        (p[n - 2u] | 0x20) != 'u' ||
        (p[n - 1u] | 0x20) != 'b')
        return -1;
    for (uint32_t i = 0u; i < n; ++i) {
        unsigned char c = (unsigned char)p[i];
        if (c < 0x21u || c > 0x7Eu) return -1;
        if (c == '/' || c == ':' || c == '*' || c == '?' || c == '"' ||
            c == '<' || c == '>' || c == '|') return -1;
        if (c == '.' && i + 1u < n && p[i + 1u] == '.') return -1;
    }
    uint32_t k = 0u;
    g_lut_path[k++] = 'A'; g_lut_path[k++] = ':'; g_lut_path[k++] = '\\';
    for (uint32_t i = 0u; i < n; ++i) g_lut_path[k++] = p[i];
    g_lut_path[k] = '\0';
    return 0;
}

static int32_t lut_cfg_read(void) {
    if (__atomic_load_n(&g_lut_fs_dead, __ATOMIC_ACQUIRE)) return LUT_ERR_DEAD;
    if (!drive_ok('A')) return LUT_ERR_NO_DRIVE;
    int lr = card_lock_acquire();
    if (lr < 0) {
        __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
        return LUT_ERR_DEAD;
    }
    if (lr == 0) return LUT_ERR_LOCK;
    uint32_t h = XT4_SYNC_OPEN("A:\\LUT.CFG", 0u);
    if (h == 0u) {
        gfx_card_lock_release();
        return LUT_CFG_MISSING;
    }
    int n = -1;
    if (drive_ok('A')) {
        for (uint32_t i = 0u; i < LUT_CONFIG_BYTES; i++) g_lut_cfg_buf[i] = '\0';
        dcache_clean_inv_range(g_lut_cfg_buf, LUT_CONFIG_BYTES);
        n = XT4_SYNC_READ(h, LUT_CONFIG_BYTES - 1u, g_lut_cfg_buf);
        if (n >= 0 && n < (int)(LUT_CONFIG_BYTES - 1u)) {
            g_lut_cfg_buf[n] = '\0';
            dcache_clean_inv_range(g_lut_cfg_buf, LUT_CONFIG_BYTES);
        } else {
            n = -1;
        }
    }
    if (!drive_ok('A')) {
        __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
        gfx_card_lock_poison();
        return LUT_ERR_CARD_LOST;
    }
    int closed = XT4_SYNC_CLOSE(h, 0u, 0u);
    if (closed != 0) {
        __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
        gfx_card_lock_poison();
        return LUT_ERR_CLOSE;
    }
    gfx_card_lock_release();
    if (n < 0) return LUT_ERR_READ;
    return n;
}

static int lut_cfg_boot(void) {
    for (uint32_t attempt = 0u; attempt < LUT_ATTEMPTS; attempt++) {
        int32_t n = lut_cfg_read();
        if (n == LUT_ERR_NO_DRIVE || n == LUT_ERR_LOCK) {
            sleep_ticks(100u);
            continue;
        }
        if (n <= 0) {
            __atomic_store_n(&g_lut_dbg[DBG_PARSE_RC], (uint32_t)LUT_CFG_DISABLED,
                             __ATOMIC_RELAXED);
            return 0;
        }
        int32_t prc = lut_cfg_parse();
        if (prc != 0) {
            __atomic_store_n(&g_lut_dbg[DBG_PARSE_RC], (uint32_t)prc, __ATOMIC_RELAXED);
            return 0;
        }
        return 1;
    }
    __atomic_store_n(&g_lut_dbg[DBG_PARSE_RC], (uint32_t)LUT_CFG_DISABLED,
                     __ATOMIC_RELAXED);
    return 0;
}

/* Reads A:\LUT.CUB with one open: open -> read (8 KiB pieces until EOF) ->
 * close.  Losing the drive/mount while a handle is open, any unanswered
 * request, or any failed close abandons the handle and poisons the shared lock
 * so neither we nor the logger open another file until reboot. */
static int32_t lut_load_once(void) {
    const char drive = 'A';
    uint32_t h = 0u, total = 0u;
    int32_t rc, lr;
    if (__atomic_load_n(&g_lut_fs_dead, __ATOMIC_ACQUIRE)) return LUT_ERR_DEAD;
    if (!drive_ok(drive)) return LUT_ERR_NO_DRIVE;
    lr = card_lock_acquire();
    if (lr < 0) {
        __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
        return LUT_ERR_DEAD;
    }
    if (lr == 0) return LUT_ERR_LOCK;
    rc = cube_init(&g_lut_cube, g_lut_table);
    if (rc == CUBE_OK) {
        if (!drive_ok(drive)) {
            rc = LUT_ERR_NO_DRIVE;
        } else {
            __atomic_fetch_add(&g_lut_dbg[DBG_OPEN_OK], 1u, __ATOMIC_RELAXED);
            h = XT4_SYNC_OPEN(g_lut_path, 0u);
            if (h == 0u) rc = LUT_ERR_OPEN;
        }
    }
    while (rc == CUBE_OK && h != 0u) {
        if (!drive_ok(drive)) {
            /* The handle belongs to the old mount.  Never close it later even
             * if a new card mounts: abandon it and stop using the card. */
            __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
            rc = LUT_ERR_CARD_LOST;
            break;
        }
        dcache_clean_inv_range(g_lut_piece, PIECE);
        int nread = XT4_SYNC_READ(h, PIECE, g_lut_piece);
        __atomic_fetch_add(&g_lut_dbg[DBG_READ_OK], 1u, __ATOMIC_RELAXED);
        if (nread < 0) { rc = LUT_ERR_READ; break; }
        uint32_t got = (uint32_t)nread;
        if (got == 0u) break;
        if (got > PIECE) { rc = LUT_ERR_READ; break; }
        if (total + got > MAX_CUBE_BYTES) { rc = CUBE_ERR_UNSUPPORTED_DIM; break; }
        dcache_clean_inv_range(g_lut_piece, PIECE);
        total += got;
        __atomic_store_n(&g_lut_dbg[DBG_BYTES], total, __ATOMIC_RELAXED);
        for (uint32_t at = 0u; at < got && rc == CUBE_OK; at += SLICE) {
            uint32_t n = got - at;
            if (n > SLICE) n = SLICE;
            rc = cube_feed(&g_lut_cube, (const char *)g_lut_piece + at, n);
        }
    }
    if (h != 0u) {
        if (__atomic_load_n(&g_lut_fs_dead, __ATOMIC_ACQUIRE)) {
            /* an earlier stage already abandoned this handle */
        } else if (!drive_ok(drive)) {
            __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
            if (rc == CUBE_OK) rc = LUT_ERR_CARD_LOST;
        } else {
            int closed = XT4_SYNC_CLOSE(h, 0u, 0u);
            if (closed != 0) {
                __atomic_fetch_add(&g_lut_dbg[DBG_HITS_CLOSE_FAIL], 1u, __ATOMIC_RELAXED);
                __atomic_store_n(&g_lut_fs_dead, 1u, __ATOMIC_RELEASE);
                if (rc == CUBE_OK) rc = LUT_ERR_CLOSE;
            }
        }
    }
    if (rc == CUBE_OK) rc = cube_finish(&g_lut_cube);
    if (__atomic_load_n(&g_lut_fs_dead, __ATOMIC_ACQUIRE))
        gfx_card_lock_poison();   /* handle state unknown: stop both modules */
    else
        gfx_card_lock_release();
    __atomic_store_n(&g_lut_dbg[DBG_PARSE_RC], (uint32_t)rc, __ATOMIC_RELAXED);
    if (rc != CUBE_OK) return rc;
    __atomic_store_n(&g_lut_dbg[DBG_TABLE_PTR], (uint32_t)(uintptr_t)g_lut_table, __ATOMIC_RELAXED);
    __atomic_store_n(&g_lut_dbg[DBG_READY], 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_lut_ready, 1u, __ATOMIC_RELEASE);
    return 0;
}


static void lut_task(uint32_t unused) {
    (void)unused;
    if (!lut_cfg_boot()) return;
    for (uint32_t attempt = 0u; attempt < LUT_ATTEMPTS; attempt++) {
        __atomic_store_n(&g_lut_dbg[DBG_ATTEMPTS], attempt + 1u, __ATOMIC_RELAXED);
        int32_t rc = lut_load_once();
        if (rc == 0) return;
        if (__atomic_load_n(&g_lut_fs_dead, __ATOMIC_ACQUIRE)) return;
        /* Deterministic format/size errors will not change by rereading the
         * same file; only transient drive/open/read/lock failures retry. */
        if (!(rc == LUT_ERR_NO_DRIVE || rc == LUT_ERR_LOCK ||
              rc == LUT_ERR_OPEN || rc == LUT_ERR_READ))
            return;
        sleep_ticks(100u);
    }
}

/* Returns 1 when the module is initialized (ready or not), 0 when another
 * caller currently owns the one-time initialization.  Never waits. */
static int lut_ensure_started(void) {
    if (__atomic_load_n(&g_lut_started, __ATOMIC_ACQUIRE)) return 1;
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&g_lut_start_lock, &expected, 1u, 0,
                                     __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return 0;
    if (__atomic_load_n(&g_lut_started, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&g_lut_start_lock, 0u, __ATOMIC_RELEASE);
        return 1;
    }
    for (volatile uint8_t *p = __lut_bss_start; p < __lut_bss_end; ++p) *p = 0u;
    uint32_t task[6];
    for (int i = 0; i < 6; i++) task[i] = 0u;
    task[0] = 2u; task[1] = 0u; task[2] = (uint32_t)(uintptr_t)lut_task;
    task[3] = LUT_TASK_PRIORITY; task[4] = sizeof(g_lut_stack);
    task[5] = (uint32_t)(uintptr_t)g_lut_stack;
    int trc = XT4_TASK_CREATE(LUT_TASK_ID, task);
    __atomic_store_n(&g_lut_dbg[DBG_TASK_CREATED], trc == 0 ? 1u : 0xFFFFFFFFu, __ATOMIC_RELAXED);
    if (trc == 0) (void)XT4_TASK_NAME(LUT_TASK_ID, "lut-read");
    __atomic_store_n(&g_lut_started, 1u, __ATOMIC_RELEASE);
    __atomic_store_n(&g_lut_start_lock, 0u, __ATOMIC_RELEASE);
    return 1;
}

/* ------------------------------------------------------------------------- */
/* Hook entry points (installed by tools/build_xt4_image.py)                  */
/* ------------------------------------------------------------------------- */
/* The extra LUT id is advertised only once the table is ready: before that
 * get_count and the param wrapper return the stock values, so stock's
 * out-of-range id clamp is unchanged.  Each hook is stateless, so a ready
 * transition between two calls cannot mix
 * routes: the param wrapper only returns the custom id when the stock bypass
 * helper (called with the same ctx) says "direct LUT copy", and ready can only
 * go 0 -> 1, so all later hooks in that lookup see the table. */
uint32_t gfx_lut_get_count(void) {
    uint32_t n = XT4_LUT_GET_COUNT();
    if (lut_ensure_started())
        __atomic_fetch_add(&g_lut_dbg[DBG_HITS_COUNT], 1u, __ATOMIC_RELAXED);
    /* Before the table is published the stock count (and therefore stock's
     * out-of-range id clamp) is kept unchanged. */
    return __atomic_load_n(&g_lut_ready, __ATOMIC_ACQUIRE) ? n + 1u : n;
}

uint32_t gfx_lut_get_ptr(void **out, uint32_t id) {
    uint32_t n = XT4_LUT_GET_COUNT();
    if (out && lut_ensure_started()) {
        __atomic_fetch_add(&g_lut_dbg[DBG_HITS_PTR], 1u, __ATOMIC_RELAXED);
        if (__atomic_load_n(&g_lut_ready, __ATOMIC_ACQUIRE) && id == n) {
            *out = (void *)g_lut_table;
            __atomic_fetch_add(&g_lut_dbg[DBG_HITS_CUSTOM], 1u, __ATOMIC_RELAXED);
            return 1u;
        }
    }
    return XT4_LUT_GET_PTR(out, id);
}

/* Called through the 0x0208AD10 BL site where r4 is the stock lookup's ctx.
 * Keep r1=ctx across the C call (AAPCS) and return the stock param result or
 * our custom id. */
__attribute__((naked)) uint32_t gfx_lut_param(void) {
    __asm__ volatile(
        "mov r1, r4\n\t"
        "push {r4, lr}\n\t"
        "bl gfx_lut_param_impl\n\t"
        "pop {r4, pc}\n\t"
    );
}

uint32_t gfx_lut_param_impl(uint32_t param, const void *ctx) {
    uint32_t stock = XT4_PARAM_GET(param);
    if (param == XT4_LUT_PARAM_ID && ctx && lut_ensure_started()) {
        __atomic_fetch_add(&g_lut_dbg[DBG_HITS_PARAM], 1u, __ATOMIC_RELAXED);
        if (__atomic_load_n(&g_lut_ready, __ATOMIC_ACQUIRE) &&
            XT4_LUT_HELPER(ctx) == 0)
            return XT4_LUT_GET_COUNT();
    }
    return stock;
}

uint32_t gfx_lut_enabled(const void *ctx, uint32_t is_liveview) {
    uint32_t stock = ((uint32_t (*)(const void *, uint32_t))0x0208B288u)(ctx, is_liveview);
    if (lut_ensure_started()) {
        __atomic_fetch_add(&g_lut_dbg[DBG_HITS_ENABLE], 1u, __ATOMIC_RELAXED);
        if (stock) return stock;  /* never turn a stock "enabled" result into 0 */
        if (ctx && __atomic_load_n(&g_lut_ready, __ATOMIC_ACQUIRE) &&
            ((const uint8_t *)ctx)[0x148] != 7u && XT4_LUT_HELPER(ctx) == 0)
            return 1u;            /* only the direct-LUT-copy modes get forced on */
    }
    return stock;
}
