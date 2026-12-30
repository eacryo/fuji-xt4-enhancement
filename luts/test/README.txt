X-T4 测试 LUT 包（16^3 .CUB）
=============================

把本目录的 .CUB 放到相机 SD 卡的 A:\LT2\ 下即可（不要多套子目录）。
在 IMAGE QUALITY 菜单选择：
  CUSTOM 3D LUT = STILLS + DISPLAY   （取景和静帧 JPEG 都使用）
  LUT FOLDER    = LT2
  LUT FILE      = 选择下面任意文件
OFF = 原厂；DISPLAY ONLY = 只改变取景/显示，静帧 JPEG 保持原厂。
每次更换 LUT 无需重启，菜单选择只保存在 RAM，冷启动后恢复默认 OFF。

文件（按相机菜单中的名字排序）      预期效果
----------------------------------    ------------------------------------
BWHIGH.CUB                            高反差黑白（Rec.709 亮度 + 强对比）
COOL.CUB                              冷色调，蓝/青增加、红略降
CROSS.CUB                             交叉冲洗感：青绿阴影 + 暖黄高光
FADE.CUB                              褪色哑光：抬黑位、低饱和、略暖
FLAT.CUB                              低对比低饱和平片（近 log 感）
GOLD.CUB                              金黄色调，暖高光、低蓝
HIGH.CUB                              高对比，阴影更深、高光更亮
INVERT.CUB                            全彩负片（RGB 反转，最易确认生效）
NIGHT.CUB                             夜视绿单色
SWAPRB.CUB                            红/蓝通道互换（诊断）
TEAL.CUB                              青橙：青绿阴影 + 橙色高光
VIVID.CUB                             高饱和 + 中等对比
WARM.CUB                              暖色人像，红黄偏暖、蓝略降

这些文件共用 unit domain (0..1)，文件 110 KB 左右，远低于 8 MiB 限制。
每个 .CUB 是 16x16x16，Red 为最内层（标准 .cube 顺序）。

快速测试建议
------------
1. 取景器里选择 INVERT.CUB：画面应明显变负片，确认菜单、读卡和 LUT 路由正常。
2. 选 STILLS + DISPLAY，拍一张 JPG 和一张 RAW+JPG：对比卡里的 JPG 与 RAW；
   看 JPG 是否带反转效果，并检查 RAW 在电脑上是否仍是原始数据。
3. 细分测试：用 WARM/GOLD/TEAL/VIVID/FLAT 对比同一场景，检查高光、阴影、
   肤色和天空的差异。
4. 切到 DISPLAY ONLY 再拍照：取景应仍带 LUT，但 JPG 应回到原厂（OFF 基线）。
5. 改 OFF：取景和 JPG 都应回到原厂。
6. 若要测试视频：分别用 OFF 和 STILLS + DISPLAY 录一小段，确认成片是否受影响
   （当前 X-T4 版尚未对视频成片做验证，不保证生效）。
7. 重启/冷启动后菜单回到默认 OFF，需要在相机里重新选择模式/文件夹/文件。

LUT 不会修改相机内闪存；它只通过内存里的表影响相机的 LUT 处理路径。
