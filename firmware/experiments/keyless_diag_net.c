/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only Slot B diagnostic payload with a direct TCP result channel.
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

    uint32_t packet[24];
    packet[0] = DIAG_MAGIC;
    packet[1] = 20u;      /* following diagnostic words (server count) */
    packet[2] = 1u;       /* version */
    packet[3] = 0u;
    packet[4] = rd32(0x00082C1Cu);
    packet[5] = rd32(0x00082C20u);
    packet[6] = rd32(0x00082C24u);
    packet[7] = rd32(0x00082C28u);
    packet[8] = rd32(0x019828C0u);
    packet[9] = rd32(0x019828C4u);
    packet[10] = rd32(0x019828C8u);
    packet[11] = rd32(0x019828CCu);
    packet[12] = rd32(0x017893B0u);
    packet[13] = rd32(0x017893C4u);
    packet[14] = rd32(0x017893D8u);
    packet[15] = rd32(0x017893ECu);
    packet[16] = rd32(0x02D1620Cu);
    packet[17] = rd32(0x02D16210u);
    packet[18] = rd32(0x0005B088u);
    packet[19] = rd32(0x01A230A4u);

    uint32_t ttbr0 = 0u, ttbcr = 0u;
    __asm__ volatile("mrc p15, 0, %0, c2, c0, 0" : "=r"(ttbr0));
    __asm__ volatile("mrc p15, 0, %0, c2, c0, 2" : "=r"(ttbcr));
    packet[20] = ttbr0;
    packet[21] = ttbcr;
    uint32_t l1 = ttbr0 & 0xFFFFC000u;
    if (l1 == 0x0011C000u && (ttbcr & 0x80000007u) == 0u) {
        packet[22] = rd32(l1 + 0xFFFu * 4u);
        packet[23] = rd32(l1 + 0x045u * 4u);
    } else {
        packet[22] = 0u;
        packet[23] = 0u;
    }

    (void)XT4_SOCK_SEND_ALL(fd, packet, sizeof(packet));
    (void)XT4_SOCK_CLOSE(fd);
    return 0xB00700DDu;
}
