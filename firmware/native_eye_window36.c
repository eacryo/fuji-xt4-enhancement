/* SPDX-License-Identifier: GPL-2.0-only */
/* 中文模块说明：原厂36工作窗搜索后，仅对缺失眼执行一次原厂40窗35比例补搜。 */
#include "module_meta.h"

typedef unsigned short u16;
typedef unsigned char u8;
typedef unsigned int u32;

#ifdef GFX_AI_AF_EYE_DIAG
#ifndef GFX_AI_AF_LOG_EMIT
#error "GFX_AI_AF_EYE_DIAG requires GFX_AI_AF_LOG_EMIT"
#endif
#define eye_diag(event,a,b,c,d) \
    ((void (*)(u32,u32,u32,u32,u32))GFX_AI_AF_LOG_EMIT)(event,(u32)(a),(u32)(b),(u32)(c),(u32)(d))
static u32 pack_eye_u16(u16 a, u16 b) { return ((u32)a << 16) | (u32)b; }
static u32 read_eye_u32(const u8 *p, u32 off) { return *(const u32 *)(p + off); }
#else
#define eye_diag(event,a,b,c,d) ((void)0)
#endif

__attribute__((used, section(".modulemeta")))
static const u32 gfx_eye_window36_module_meta[4] = {
    GFX_MODULE_META_MAGIC, GFX_MODULE_ABI_VERSION, 0u, 0u
};

/* 方法说明：使用本次原始脸描述重新生成几何初值，已有眼点保留，沿用原厂滚转和单眼核。 */
void gfx_native_eye_missing_retry(const u8 *descriptor, const u8 *image, u32 width, u32 height,
                                  u16 *output, u32 original_status) {
#ifdef GFX_AI_AF_EYE_DIAG
    /* Read-only diagnostics: entry status/output and raw descriptor words. */
    eye_diag(0xE3u, original_status, (width << 16) | (height & 0xFFFFu),
             output ? pack_eye_u16(output[0], output[1]) : 0u,
             output ? pack_eye_u16(output[2], output[3]) : 0u);
    if (descriptor) {
        eye_diag(0xE4u, read_eye_u32(descriptor, 0), read_eye_u32(descriptor, 4),
                 read_eye_u32(descriptor, 8), read_eye_u32(descriptor, 12));
        eye_diag(0xE5u, read_eye_u32(descriptor, 16), read_eye_u32(descriptor, 20),
                 read_eye_u32(descriptor, 24), read_eye_u32(descriptor, 28));
        eye_diag(0xE6u, read_eye_u32(descriptor, 0xA8), read_eye_u32(descriptor, 0xAC),
                 read_eye_u32(descriptor, 0xB0), 0u);
    }
#endif
#ifdef GFX_AI_AF_EYE_HOOK
    if (((u32 (*)(const u8 *, const u8 *, u32, u32, u16 *, u32))GFX_AI_AF_EYE_HOOK)(
            descriptor, image, width, height, output, original_status))
        return;
#endif
    if (!original_status || ((output[0] || output[1]) && (output[2] || output[3]))) return;
    u16 seeds[4];
    ((int (*)(const void *, void *))0x024C4C0C)(descriptor, seeds);
    u16 parameters[5] = {160, 40, 40, 40, 40};
    u32 radius = *(const u16 *)(descriptor + 12) * 35u / 100u;
    u32 roll = ((const u16 *)0x0270E59C)[descriptor[0x13]];
    for (u32 eye = 0; eye < 2; ++eye) {
        if (output[eye * 2] || output[eye * 2 + 1]) continue;
        u16 point[2] = {seeds[eye * 2], seeds[eye * 2 + 1]};
        int found = ((int (*)(void *, const void *, u32, u32, u32, const void *, u32, u32))0x024C87E4)(
            point, image, width, height, radius, parameters, roll, 9 + eye);
        if (found && (point[0] || point[1])) {
            output[eye * 2] = point[0];
            output[eye * 2 + 1] = point[1];
        }
    }
#ifdef GFX_AI_AF_EYE_DIAG
    eye_diag(0xE7u, original_status,
             output ? pack_eye_u16(output[0], output[1]) : 0u,
             output ? pack_eye_u16(output[2], output[3]) : 0u,
             (width << 16) | (height & 0xFFFFu));
#endif
}
