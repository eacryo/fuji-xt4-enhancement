/* SPDX-License-Identifier: GPL-2.0-only
 * Pure coordinate conversion from the imported AI result to the X-T4 AF
 * public record / eye-result conventions.  No firmware hook calls this yet.
 */
#ifndef XT4_AI_AF_XT4_MAP_H
#define XT4_AI_AF_XT4_MAP_H
#include "ai_models.h"

typedef struct {
    u8 has_face;
    u8 eye_valid;       /* bit0=e0 pair valid, bit1=e1 pair valid */
    u16 face_q8;
    u16 head_q8;
    /* X-T4 public face record convention: top-left pixels in 640x480. */
    u16 x, y, w, h;
    /* X-T4 eye result convention: four full-frame pixel coordinates.
     * [0,1]=e0 image-right eye, [2,3]=e1 image-left eye. */
    u16 eye[4];
} Xt4AiAfMap;

static inline int xt4_ai_clamp_i(int v, int lo, int hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

static inline void gfx_ai_af_to_xt4(const AiDetV4 *det, int count,
                                    const AiEyeHeadRes *eye,
                                    Xt4AiAfMap *out) {
    int i;
    for (i = 0; i < (int)sizeof(*out); ++i) ((u8 *)out)[i] = 0;
    if (!det || count <= 0) return;

    int cx = xt4_ai_clamp_i((int)det[0].cx, 0, 639);
    int cy = xt4_ai_clamp_i((int)det[0].cy, 0, 479);
    int side = xt4_ai_clamp_i((int)det[0].h, 1, 430);
    int x0 = xt4_ai_clamp_i(cx - side / 2, 0, 639);
    int y0 = xt4_ai_clamp_i(cy - side / 2, 0, 479);
    int x1 = xt4_ai_clamp_i(cx + side / 2, x0 + 1, 640);
    int y1 = xt4_ai_clamp_i(cy + side / 2, y0 + 1, 480);

    out->has_face = 1u;
    out->face_q8 = det[0].face_q8;
    out->head_q8 = det[0].head_q8;
    out->x = (u16)x0;
    out->y = (u16)y0;
    out->w = (u16)(x1 - x0);
    out->h = (u16)(y1 - y0);

    if (!eye) return;
    if (eye->vis0_q8 >= 24u &&
        eye->e0x >= 0 && eye->e0x < 640 &&
        eye->e0y >= 0 && eye->e0y < 480) {
        out->eye_valid |= 1u;
        out->eye[0] = (u16)eye->e0x;
        out->eye[1] = (u16)eye->e0y;
    }
    if (eye->vis1_q8 >= 24u &&
        eye->e1x >= 0 && eye->e1x < 640 &&
        eye->e1y >= 0 && eye->e1y < 480) {
        out->eye_valid |= 2u;
        out->eye[2] = (u16)eye->e1x;
        out->eye[3] = (u16)eye->e1y;
    }
}

#endif
