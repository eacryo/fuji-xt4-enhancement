/* SPDX-License-Identifier: GPL-2.0-only
 * Slot B experimental XT4W receiver: write A:\LUT.CUB over a second TCP
 * connection.  It does not reboot or touch low RAM; the caller still needs
 * Fn1 + rear dial cold boot so the LUT loader reads the new file.
 */
#include <stdint.h>

typedef uint32_t (*sock_socket_fn)(int, int, int);
typedef int (*sock_set_blocking_fn)(int, int);
typedef int (*sock_connect_fn)(int, const void *, int);
typedef int (*sock_get_err_fn)(int);
typedef int (*sock_close_fn)(int);
typedef uint32_t (*sync_open_fn)(const char *, uint32_t);
typedef int (*sync_close_fn)(uint32_t, uint32_t, uint32_t);
typedef int (*sync_write_fn)(uint32_t, uint32_t, const void *);
typedef int (*sync_seek_fn)(uint32_t, unsigned long long, uint32_t);

#define XT4_SOCK_SOCKET       ((sock_socket_fn)0x041B5DDCu)
#define XT4_SOCK_SET_BLOCKING ((sock_set_blocking_fn)0x041B2F8Cu)
#define XT4_SOCK_CONNECT      ((sock_connect_fn)0x041B3214u)
#define XT4_SOCK_GET_ERR      ((sock_get_err_fn)0x041B34E0u)
#define XT4_SOCK_CLOSE        ((sock_close_fn)0x041B3070u)
#define XT4_SOCK_WAIT         ((int (*)(int, int, uint32_t))0x0089E79Cu)
#define XT4_SOCK_SEND_ALL     ((int (*)(int, const void *, uint32_t))0x0089DD28u)
#define XT4_SOCK_RECV_ALL     ((int (*)(int, void *, uint32_t))0x0089DDD4u)
#define XT4_SYNC_OPEN         ((sync_open_fn)0x0127A55Cu)
#define XT4_SYNC_CLOSE        ((sync_close_fn)0x0127A658u)
#define XT4_SYNC_WRITE        ((sync_write_fn)0x0127A728u)
#define XT4_SYNC_SEEK         ((sync_seek_fn)0x0127A78Cu)
#define XT4_SLEEP_MS          ((int (*)(uint32_t))0x0004DDECu)
#define XT4_WLAN_HANDLE_ADDR  0x0394AD84u
#define XT4_GS_ADDR           0x044E0000u
#define XT4_CARD_LOCK_ADDR    0x00897F78u
#define LUT_MAGIC             0x57345458u /* 'XT4W' */
#define LUT_MAX_BYTES         0x00100000u

typedef struct {
    uint8_t len;
    uint8_t family;
    uint16_t port;
    uint32_t address;
    uint8_t zero[8];
} LutSockAddr;

static inline uint32_t rd32(uint32_t address) {
    return *(volatile const uint32_t *)(uintptr_t)address;
}
static inline uint16_t swap16(uint16_t v) { return (uint16_t)((v >> 8u) | (v << 8u)); }

static uint32_t crc32_update(uint32_t crc, const uint8_t *p, uint32_t len) {
    while (len-- != 0u) {
        crc ^= *p++;
        for (uint32_t i = 0u; i < 8u; ++i)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc;
}

static int lock_try(void) {
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)XT4_CARD_LOCK_ADDR;
    for (uint32_t i = 0u; i < 1000u; ++i) {
        uint32_t expected = 0u;
        if (__atomic_compare_exchange_n(lock, &expected, 1u, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return 1;
        if (__atomic_load_n(lock, __ATOMIC_ACQUIRE) == 2u) return 0;
        (void)XT4_SLEEP_MS(1u);
    }
    return 0;
}
static void lock_release(void) {
    __atomic_store_n((volatile uint32_t *)(uintptr_t)XT4_CARD_LOCK_ADDR, 0u,
                     __ATOMIC_RELEASE);
}

static void send_status(int fd, uint32_t status) {
    (void)XT4_SOCK_SEND_ALL(fd, &status, 4u);
}

__attribute__((noinline)) uint32_t keyless_diag_payload(void) {
    if (rd32(XT4_WLAN_HANDLE_ADDR) == 0u) return 0xB00700F1u;
    uint32_t ip = rd32(XT4_GS_ADDR + 29u * 4u);
    uint32_t port = rd32(XT4_GS_ADDR + 30u * 4u);
    int fd = XT4_SOCK_SOCKET(2, 1, 0);
    if (fd < 0) return 0xB00700F2u;
    (void)XT4_SOCK_SET_BLOCKING(fd, 0);
    LutSockAddr sa;
    sa.len = 16u; sa.family = 2u; sa.port = swap16((uint16_t)port); sa.address = ip;
    for (uint32_t i = 0u; i < 8u; ++i) sa.zero[i] = 0u;
    int rc = XT4_SOCK_CONNECT(fd, &sa, 16);
    if (rc < 0) {
        int err = XT4_SOCK_GET_ERR(fd);
        if ((err != 235 && err != 236) || !XT4_SOCK_WAIT(fd, 1, 100u)) {
            (void)XT4_SOCK_CLOSE(fd); return 0xB00700F3u;
        }
    }
    volatile uint32_t req[4];
    req[0] = LUT_MAGIC; req[1] = 0u; req[2] = 0u; req[3] = 1u;
    if (!XT4_SOCK_SEND_ALL(fd, (const void *)req, sizeof(req))) {
        (void)XT4_SOCK_CLOSE(fd); return 0xB00700F4u;
    }
    volatile uint32_t rsp[4];
    if (!XT4_SOCK_RECV_ALL(fd, (void *)rsp, sizeof(rsp)) ||
        rsp[0] != LUT_MAGIC || rsp[3] != 1u ||
        rsp[1] < 4096u || rsp[1] > LUT_MAX_BYTES) {
        (void)XT4_SOCK_CLOSE(fd); return 0xB00700F5u;
    }
    uint32_t length = rsp[1];
    uint32_t expected_crc = rsp[2];
    if (!lock_try()) {
        send_status(fd, 1u); (void)XT4_SOCK_CLOSE(fd); return 0xB00700F6u;
    }
    volatile char path[11];
    path[0] = 'A'; path[1] = ':'; path[2] = '\\'; path[3] = 'L';
    path[4] = 'U'; path[5] = 'T'; path[6] = '.'; path[7] = 'C';
    path[8] = 'U'; path[9] = 'B'; path[10] = '\0';
    uint32_t handle = XT4_SYNC_OPEN((const char *)path, 1u);
    if (handle == 0u) {
        /* Mode 1 may refuse an existing file on some stock builds.  Probe
         * existence, close it, then reopen the existing file for overwrite. */
        uint32_t probe = XT4_SYNC_OPEN((const char *)path, 0u);
        if (probe == 0u) {
            lock_release(); send_status(fd, 2u); (void)XT4_SOCK_CLOSE(fd);
            return 0xB00700F7u;
        }
        if (XT4_SYNC_CLOSE(probe, 0u, 0u) != 0) {
            lock_release(); send_status(fd, 6u); (void)XT4_SOCK_CLOSE(fd);
            return 0xB00700F7u;
        }
        handle = XT4_SYNC_OPEN((const char *)path, 2u);
    }
    if (handle == 0u) {
        lock_release(); send_status(fd, 2u); (void)XT4_SOCK_CLOSE(fd); return 0xB00700F7u;
    }
    if (XT4_SYNC_SEEK(handle, 0ULL, 0u) != 0) {
        (void)XT4_SYNC_CLOSE(handle, 0u, 0u); lock_release(); send_status(fd, 3u);
        (void)XT4_SOCK_CLOSE(fd); return 0xB00700F8u;
    }
    uint8_t buf[512];
    uint32_t crc = 0xFFFFFFFFu, remaining = length, status = 0u;
    while (remaining > 0u) {
        uint32_t chunk = remaining > (uint32_t)sizeof(buf) ? (uint32_t)sizeof(buf) : remaining;
        if (!XT4_SOCK_RECV_ALL(fd, buf, chunk)) { status = 4u; break; }
        uint32_t off = 0u;
        while (off < chunk) {
            int n = XT4_SYNC_WRITE(handle, chunk - off, buf + off);
            if (n <= 0) { status = 5u; break; }
            off += (uint32_t)n;
        }
        if (status != 0u) break;
        crc = crc32_update(crc, buf, chunk);
        remaining -= chunk;
    }
    int closed = XT4_SYNC_CLOSE(handle, 0u, 0u);
    if (status == 0u && closed != 0) status = 6u;
    if (status == 0u && (~crc) != expected_crc) status = 7u;
    lock_release();
    send_status(fd, status);
    (void)XT4_SOCK_CLOSE(fd);
    return status == 0u ? 0xB00700F0u : (0xB00700F0u + status);
}
