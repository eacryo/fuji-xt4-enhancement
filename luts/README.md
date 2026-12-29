# 测试用 3D LUT

- `BW.CUB`：33×33×33 黑白测试 LUT，输入 (R,G,B) 按 Rec.709 亮度系数
  `Y = 0.2126R + 0.7152G + 0.0722B` 输出中性灰 `(Y,Y,Y)`。文本 `.cube` 格式，
  `LUT_3D_SIZE 33`，输入域 0..1，970,388 字节。由 `tools/gen_bw_lut.py` 生成：
  `python3 tools/gen_bw_lut.py --size 33 --coeff rec709 --out luts/BW.CUB`。
- Phase 1 固件固定读取卡根目录 `A:\LUT.CUB`，因此测试时把 `BW.CUB` 复制/改名为卡根目录的
  `LUT.CUB`；`artifacts/xt4-2.12-lut-phase1-experimental/` 里的 `LUT.CUB` 就是同内容副本。
- 其他常见尺寸/系数：`--size 17` 或 `--size 65`，`--coeff rec601`（0.299/0.587/0.114）。
- 模拟器已验证：970,388 字节的文件按 8 KiB 分块读入，重采样后的 16³ 12-bit 表 4096 个节点
  全部 R=G=B，端点 0/4095，纯红/绿/蓝节点分别为 871/2929/296，原厂目标缓冲区与表逐字节相同。
  真机 ISP 最终画面效果未验证。
