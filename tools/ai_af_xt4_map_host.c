#include <stdio.h>
#include <string.h>
#include "ai_af_xt4_map.h"

int main(void) {
    AiDetV4 det[2];
    AiEyeHeadRes eye;
    Xt4AiAfMap m;
    memset(det, 0, sizeof(det));
    memset(&eye, 0, sizeof(eye));
    det[0].cx = 100; det[0].cy = 80; det[0].h = 60;
    det[0].face_q8 = 250; det[0].head_q8 = 10;
    eye.e0x = 110; eye.e0y = 75; eye.e1x = 90; eye.e1y = 76;
    eye.vis0_q8 = 200; eye.vis1_q8 = 180;
    gfx_ai_af_to_xt4(det, 1, &eye, &m);
    if (!m.has_face || m.x != 70 || m.y != 50 || m.w != 60 || m.h != 60 ||
        m.eye_valid != 3 || m.eye[0] != 110 || m.eye[1] != 75 ||
        m.eye[2] != 90 || m.eye[3] != 76 || m.face_q8 != 250) return 1;

    /* Edge clamp: a box near (0,0) remains a valid positive rectangle. */
    det[0].cx = 5; det[0].cy = 5; det[0].h = 60;
    eye.vis0_q8 = 5; eye.vis1_q8 = 5; eye.e0x = -1; eye.e1y = 500;
    gfx_ai_af_to_xt4(det, 1, &eye, &m);
    if (!m.has_face || m.x || m.y || m.w != 35 || m.h != 35 ||
        m.eye_valid != 0 || m.eye[0] || m.eye[2]) return 2;

    /* No detections clears the complete output. */
    gfx_ai_af_to_xt4(det, 0, &eye, &m);
    for (size_t i = 0; i < sizeof(m); ++i)
        if (((u8 *)&m)[i]) return 3;

    puts("AI -> X-T4 coordinate mapping tests OK");
    return 0;
}
