/* X-T4 AI AF PoC harness: calls the pure inference layer with a caller-owned
 * 640x480 YYUV frame.  This is deliberately independent of any camera address.
 * The same harness is compiled for ARM32/Unicorn and for the host C reference. */
#include "ai_models.h"

int g_ai_poc_face_count;
AiDetV4 g_ai_poc_dets[AI_MAX_DETS];
AiEyeHeadRes g_ai_poc_eye;

void ai_poc_run(const u8 *yyuv, int cx, int cy, int h) {
    g_ai_poc_face_count = ai_run_faceheaddet_v4(
        yyuv, g_ai_poc_dets, AI_MAX_DETS);
    ai_run_eyehead_v4(yyuv, cx, cy, h, &g_ai_poc_eye, &g_ws_c3);
}
