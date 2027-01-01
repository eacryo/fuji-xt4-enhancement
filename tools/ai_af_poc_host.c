/* Host-side reference driver for firmware/ai_af/ai_af_poc_harness.c. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ai_models.h"

extern int g_ai_poc_face_count;
extern AiDetV4 g_ai_poc_dets[AI_MAX_DETS];
extern AiEyeHeadRes g_ai_poc_eye;
void ai_poc_run(const u8 *yyuv, int cx, int cy, int h);

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s yyuv.bin out.bin\n", argv[0]);
        return 2;
    }
    FILE *in = fopen(argv[1], "rb");
    if (!in) return 3;
    static u8 image[640 * 480 * 2];
    if (fread(image, 1, sizeof(image), in) != sizeof(image)) {
        fclose(in);
        return 4;
    }
    fclose(in);
    ai_poc_run(image, 320, 240, 120);
    FILE *out = fopen(argv[2], "wb");
    if (!out) return 5;
    fwrite(&g_ai_poc_face_count, sizeof(g_ai_poc_face_count), 1, out);
    fwrite(g_ai_poc_dets, sizeof(g_ai_poc_dets), 1, out);
    fwrite(&g_ai_poc_eye, sizeof(g_ai_poc_eye), 1, out);
    fwrite(&g_ws_c1, sizeof(g_ws_c1), 1, out);
    fwrite(&g_ws_c3, sizeof(g_ws_c3), 1, out);
    fclose(out);
    return 0;
}
