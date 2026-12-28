/* SPDX-License-Identifier: GPL-2.0-only */
/* 中文类说明：复用原厂普通AF框几何换算，供检测输入裁切读取真实选区。 */
#include "native_xp4_af3_live.h"

/* 方法说明：按 X-T4 对应原厂几何函数的字段偏移构造28字节描述，输出平面改为检测图640×480。 */
void gfx_af3_native_area(GfxAf3Area *area) {
    af3_u32 descriptor[7],result[22];
    const volatile af3_u8 *input=(const volatile af3_u8 *)0x01AF2808;
    const af3_u32 *defaults=(const af3_u32 *)0x024D6A8C;
    for (af3_u32 i=0;i<7;++i) descriptor[i]=defaults[i];
    descriptor[0]=640;descriptor[1]=480;
    af3_u8 *fields=(af3_u8 *)descriptor;
    fields[8]=input[0x59C]==1 ? 1 : input[0x70];
    fields[9]=input[0x6A];fields[10]=input[0x9F];fields[11]=input[0xAD];
    fields[12]=input[0x9B];fields[13]=input[0x9C];
    descriptor[4]=input[0x9D];descriptor[5]=input[0x9E];
    ((void (*)(const af3_u32 *,af3_u32 *))0x012AA320)(descriptor,result);
    af3_u32 *target=(af3_u32 *)area;
    for (af3_u32 i=0;i<6;++i) target[i]=result[i];
}
