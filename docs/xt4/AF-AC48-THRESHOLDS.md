# X-T4 2.12 A/C 分类器阈值 -48（AC48）

状态（2026-12-30）：**已定位 X-T4 的 A/C 分类器描述符与门槛数组，并实现可选
`GFX_AF3_AC48=1` 运行时补丁；Unicorn 回归和 X-T4 模拟器启动验证通过，尚未做真机
人脸检出率/误框 A/B。** 默认构建/当前 v17 不启用该选项，行为不变。

上游 `tools/prepare_model.py --profile ac48` 对离线检测模型的 A、C 组分类阈值各减
48（下限 -2048），P、B 组不变。本次把这个调整移植到 X-T4 2.12 运行期检测器。

## 1. X-T4 模型表定位证据

X-T4 2.12 官方固件在 70.5 MB ffboot 镜像中保留了 P/A/B/C 分类器描述符，运行期
其指针指向已加载到低 RAM 的模型数据。使用 X-T4 官方固件在 FujiMod 模拟器中的
完整运行期 RAM 快照（`/tmp/xt4-emu-run/stock-fulldump-out/dump-*.bin` 重建为
70,504,448 字节）核对：

| Bank | X-T4 描述符地址 | 组数 | sizes | 门槛指针（descriptor 组 2） |
|---|---:|---:|---|---|
| P | `0x026a3b14` | 1 | `50` | `0xb01a90` |
| A | `0x026a3a00` | 4 | `1056, 376, 1112, 387` | `0xb63020, 0xb64110, 0xb63860, 0xb64400` |
| B | `0x026a3aa0` | 6 | `1219, 400, 1235, 400, 1224, 400` | `0xc72fb0, 0xc742f0, 0xc73940, 0xc74610, 0xc74c50, 0xc74930` |
| C | `0x026a3a40` | 6 | `690, 379, 700, 373, 692, 388` | `0xbcf6d0, 0xbd01c0, 0xbcfc40, 0xbd04c0, 0xbd0ac0, 0xbd07b0` |

核对结果：

- X-T4 描述符的 sizes、三组指针以及数据内容与 GFX100S 2.13 的 P/A/B/C 模型表完全一致
  （GFX 原始 DAT 使用 `classifier_dat_bias = 0xc60274` 解码；X-T4 低 RAM dump 中
  `0xb00000` 起的两张 tone/gain 及 P/A/B/C 坐标、查找表、门槛逐字节比较均相同）。
- X-T4 2.12 检测器初始化路径实际引用这些描述符：
  - `0x024caa18` 是分类器初始化函数；
  - `0x024cab8c/0x024cab90` 构造 `0x026a3b14`（P），调用 `0x11c9490`；
  - `0x024cab9c/0x024caba0` 构造 `0x026a3a00`（A），调用 `0x11c9540`；
  - `0x024cabb0/0x024cabb4` 构造 `0x026a3aa0`（B），调用 `0x11c9810`；
  - `0x024cabc0/0x024cabc4` 构造 `0x026a3a40`（C），调用 `0x11c9c40`。
  - 这些初始化函数读取描述符的 sizes 和指针数组，把它们注册进检测硬件描述符；
    运行时硬件按指针读取 A/C 门槛数组。
- 门槛编码为有符号 12 位库存值：`u16 & 0x800` 为负号，`value >= 0x800` 时实际值
  为 `value - 4096`，否则为 `value`；A 组首值依次为 `-77,-116,-94,-111`，C 组首值
  为 `-86,-107,-91,-114,-112,-112`（从官方运行期快照读出）。

反汇编与快照的证据详见
[evidence/af-ac48-emulator-20261230.txt](evidence/af-ac48-emulator-20261230.txt)。

## 2. 实现

`firmware/native_xp4_af3_runtime.c` 在 `GFX_AF3_AC48` 定义时：

1. 在 `gfx_af3_native_init()` 调用被替换的原厂初始化 `0x024CB33C` 之后执行
   `gfx_af3_apply_ac48()`。
2. 读取 A（`0x026a3a00`，4 组）和 C（`0x026a3a40`，6 组）描述符的 sizes 与
   门槛指针，只处理这 10 个数组；P/B 以及坐标/查找表不动。
3. 先核对 10 个组首门槛是否等于官方原值或已经减去 48：
   - 全为原值：逐项 `value = max(-2048, value - 48)`，重新编码成 12 位并写回；
     对每个数组做 D-Cache clean+invalidate（使用 CTR 缓存行大小）。
   - 全为原值减 48：视为已应用（幂等），不改写。
   - 其他：模型不匹配，返回状态 2，一个门槛也不写。
4. 有日志时记录事件 `0xAE`：`a=state`（0 已应用、1 已应用过、2 模型不匹配）、
   `b=10`（检查的组数）、c/d=0。

说明：虽然 `0x024caa18` 使用参数索引描述符，官方正常人脸路径的默认索引下解析出的
就是上表的四组地址；当前补丁只对已确认的这组 A/C 数据生效，发现模型不符会拒绝写入。

## 3. 构建

默认构建不变；要生成 AC48 候选：

```sh
GFX_AF3_FULL=1 GFX_HOTSWAP=1 GFX_AF3_AC48=1 HS_BUILD_MARKER=0x00121701 \
  OUT=/tmp/xt4-hs-build-ac48 sh build_arm.sh

python3 tools/build_xt4_image.py \
  --ffboot /tmp/xt4-sdboot/normal/ffboot.bin \
  --ffinit /tmp/xt4-readme-fast/ffinit.bin \
  --elf /tmp/xt4-hs-build-ac48/af3-log.elf \
  --logger-elf /tmp/xt4-hs-build-ac48/logger.elf \
  --eye-flow-elf /tmp/xt4-hs-build-ac48/eye_flow_model_log.elf \
  --eye-window36-elf /tmp/xt4-hs-build-ac48/eye_window36.elf \
  --lut-elf /tmp/xt4-hs-build-ac48/lut.elf \
  --hotswap-elf /tmp/xt4-hs-build-ac48/hotswap.elf \
  --hotswap-container /tmp/xt4-hs-build-ac48/HOTSWAP.BIN \
  --output /tmp/xt4-hs-image-ac48
```

`HS_BUILD_MARKER` 只用于区分候选构建日志，不改变默认 v17 标记。

## 4. 验证结果

- Unicorn：`tools/test_af3_ac48.py --af3-elf /tmp/xt4-ac48-build/af3.elf` 通过：
  - 首次 init 后 A/C 所有项按 `max(-2048, value-48)` 改变；
  - 第二次 init 为幂等，不再改变；
  - P/B 假标记区域不动；
  - 首门槛不是官方原值/已应用值时拒绝修改。
- X-T4 模拟器（AC48 候选，source 基座 xt4-212 + fast ffinit）：
  - `failure=null`、`unmodeled_system=[]`；bank1 有 5 帧输出（900×600，非黑）；
  - dump 中 A/C 共 **6,153** 个门槛全部等于预期值（改变 6,153，mismatch 0）；
  - 描述符 dump 与 ffboot 原区域逐字节一致；
  - 日志环记录 `0xAE a=0 b=0xA`，启动标记 `0xBD a=0x00121701 b=2`。
- 默认 `GFX_AF3_AC48` 未定义的构建产物仍与已验证 v17 逐字节相同。

## 5. 候选产物

目录：`artifacts/xt4-2.12-hotswap-ac48-candidate/`

- `ffboot.bin` SHA-256：`e0938800c49dd0f9e0358754c664879f8704624c1095d8cca69c13320d1855cd`
- `ffinit.bin` SHA-256：`4b77ad1c4c4fee55b8148ab47a4fab108692bb05503531d949d03c5e2220dc6b`
- `HOTSWAP.BIN` SHA-256：`d0990817e7fbaa8579d0f778646f23beea0cdff02d5b1b9ef221c32f954a4669`
- v17→AC48 页差分 `sdota-delta-v17-ac48.bin`：32,960 字节、8 页（ffboot 7、ffinit 1），
  SHA-256 `61a55e053d9cd89beb9638d601f51b102d45785727cf2ee69b9470dd2882dbe9`。
  该差分只适用于 v17 基底；写入后必须关机、Fn1+后拨轮冷启动，启动日志应为
  `0xBD a=0x00121701`、`0xAE a=0x00 b=10`。
  注意：页差分只更新 FFBOOT.BIN/FFINIT.BIN，不更新卡上的 HOTSWAP.BIN。
  v17 的旧 HOTSWAP.BIN 其 Slot B 不含 AC48；测试前请把候选 HOTSWAP.BIN 放上卡，
  或通过网络触发一次候选容器（cmd=1），否则无 HS_NET.TXT 的 SD 兜底模式可能
  自动热换回非 AC48 槽位。

## 6. 风险与待真机验证

- AC48 只降低 A/C 分类器内部逐项门槛，**不是**降低整帧总门槛，也不是空候选补救；
  它可能提高困难姿态/倾角人脸的检出机会，也可能增加误框。
- 模拟器验证了描述符绑定、内存表修改和启动显示，但没有真实人脸输入数据，不能证明
  检出率/误框改善；需真机 A/B（照片/视频、正常/侧脸/低光、误框计数）。
- 这是独立候选；当前已发布 v17 仍为默认安全版，不自动启用 AC48。
