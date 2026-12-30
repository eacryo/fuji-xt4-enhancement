/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only Slot B memory-pool bitmap snapshot with a direct TCP result channel.
 *
 * This is built against the current package controller (hotswap.elf from
 * 210a3d7c): hs_sock_send_all() and hs_sock_wait() are called at their fixed
 * addresses below.  It opens a second KASAGO TCP connection to the configured
 * hot-swap server (port 18765), sends a 16-byte header plus diagnostic words,
 * closes the helper socket and returns a rejecting marker.  It does not write
 * SD, touch MMIO, send SGIs or modify MMU state.
 */
#include <stdint.h>

typedef uint32_t (*sock_socket_fn)(int, int, int);
typedef int (*sock_set_blocking_fn)(int, int);
typedef int (*sock_connect_fn)(int, const void *, int);
typedef int (*sock_get_err_fn)(int);
typedef int (*sock_close_fn)(int);

#define XT4_SOCK_SOCKET       ((sock_socket_fn)0x041B5DDCu)
#define XT4_SOCK_SET_BLOCKING ((sock_set_blocking_fn)0x041B2F8Cu)
#define XT4_SOCK_CONNECT      ((sock_connect_fn)0x041B3214u)
#define XT4_SOCK_GET_ERR      ((sock_get_err_fn)0x041B34E0u)
#define XT4_SOCK_CLOSE        ((sock_close_fn)0x041B3070u)
#define XT4_SOCK_WAIT         ((int (*)(int, int, uint32_t))0x0089E79Cu)
#define XT4_SOCK_SEND_ALL     ((int (*)(int, const void *, uint32_t))0x0089DD28u)
#define XT4_WLAN_HANDLE_ADDR  0x0394AD84u
#define XT4_GS_ADDR           0x044E0000u
#define DIAG_MAGIC            0x44345458u /* 'XT4D' little-endian */

typedef struct {
    uint8_t len;
    uint8_t family;
    uint16_t port;
    uint32_t address;
    uint8_t zero[8];
} DiagSockAddr;

static inline uint32_t rd32(uint32_t address) {
    return *(volatile const uint32_t *)(uintptr_t)address;
}

static inline uint16_t swap16(uint16_t value) {
    return (uint16_t)((value >> 8u) | (value << 8u));
}

__attribute__((noinline)) uint32_t keyless_diag_payload(void) {
    if (rd32(XT4_WLAN_HANDLE_ADDR) == 0u) return 0xB00700D0u;

    uint32_t ip = rd32(XT4_GS_ADDR + 29u * 4u);
    uint32_t port = rd32(XT4_GS_ADDR + 30u * 4u);
    int fd = XT4_SOCK_SOCKET(2, 1, 0);
    if (fd < 0) return 0xB00700D1u;
    (void)XT4_SOCK_SET_BLOCKING(fd, 0);

    DiagSockAddr sa;
    sa.len = 16u;
    sa.family = 2u;
    sa.port = swap16((uint16_t)port);
    sa.address = ip;
    for (uint32_t i = 0u; i < 8u; ++i) sa.zero[i] = 0u;

    int rc = XT4_SOCK_CONNECT(fd, &sa, 16);
    if (rc < 0) {
        int err = XT4_SOCK_GET_ERR(fd);
        if ((err != 235 && err != 236) || !XT4_SOCK_WAIT(fd, 1, 100u)) {
            (void)XT4_SOCK_CLOSE(fd);
            return 0xB00700D2u;
        }
    }

    uint32_t packet[85];
    packet[0] = DIAG_MAGIC;
    packet[1] = 81u;      /* mode + 16 + 16 + first 48 words of resource table */
    packet[2] = 1u;
    packet[3] = 0u;
    packet[4] = rd32(0x0372D4E0u); /* active memory layout mode */
    for (uint32_t i = 0u; i < 16u; ++i)
        packet[5u + i] = rd32(0x0372E9F4u + i * 4u); /* 0x53 bitmap, aligned */
    for (uint32_t i = 0u; i < 16u; ++i) {
        uint32_t word = 0u;
        for (uint32_t j = 0u; j < 4u; ++j)
            word |= (uint32_t)(*(volatile const uint8_t *)(uintptr_t)
                               (0x0372E9B3u + i * 4u + j)) << (j * 8u);
        packet[21u + i] = word; /* 0x52 bitmap, byte-wise read (odd base) */
    }
    for (uint32_t i = 0u; i < 48u; ++i)
        packet[37u + i] = rd32(0x037311D8u + i * 4u);

    (void)XT4_SOCK_SEND_ALL(fd, packet, sizeof(packet));
    (void)XT4_SOCK_CLOSE(fd);
    return 0xB00700DDu;
}
