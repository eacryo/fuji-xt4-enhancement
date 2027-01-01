# X-T4 AI AF 移植 PoC（纯推理层）

来源：<https://github.com/joker08267/gfx100s-autonomous-ai-af>，初始提交
`120946f`，稳定性修复来自 V4.6.3 提交 `8154cd8`。原项目按 GPL-2.0-only 发布；本目录保留其纯计算代码，后续 X-T4
适配代码也按 GPL-2.0-only 发布。

当前只导入并适配了不依赖 GFX100S 固定地址的计算层：

- `ai_nn.c/.h`、`ai_smlad.S`：INT8 推理和 SMLAD 汇编内核
- `ai_models.c/.h`、`ai_weights_*_v4.h`：FaceHeadDet-V4 / EyeHead-V4 与权重
- `ai_tracker_v4.c`：Core1/Core3 追踪状态机
- `ai_af_poc_harness.c`：调用公开推理函数、导出输出的只读测试夹具

已移除的 GFX100S 固定地址：

- 猫狗模式标志原为 `*(u8*)0x0491FF00`，现改为模块内
  `g_ai_af_mode`：0=人类、1=猫狗、2=关闭。X-T4 的 `AF/MF SETTING → AI AF MODE`
  （菜单第一项，在 `FOCUS AREA` 之前）可直接选择三态；Fn「仅白平衡锁定」handler 仍可通过固定 ARM bridge
  运行期循环这三个状态，并按 `KEY_DOWN` 锁存。菜单与 Fn 共用同一状态。
- 追踪器中的 `dmb ish` 仅在 ARM 编译启用；主机参考实现编译为空操作。
- 主机编译时取消 `.ws_c1/.ws_c3` 的 ARM section 属性。

目前已有只读接入原型与显式可选的注入实验：

- `.ai_text` 放在镜像未使用区 `0x00860000`，包含代码和人类+猫狗权重；
- `.ai_bss/.ws_c1/.ws_c3` 放在 `0x04530000..0x0455a4b8`，初始化时清零；
  AI 菜单三选项子表固定在 `0x045df000..0x045df100`，AF/MF 扩展数组固定在
  `0x045df100..0x045df1a0`（entries）和 `0x045df1a0..0x045df560`（props）。
  初始化时由 `gfx_lut_menu_init()` 调用 `gfx_ai_af_menu_install()` 填写，
  不随 `.ai_bss` 清零。AI 构建会把原厂 AF/MF 的 18 行整体后移，把
  `AI AF MODE` 放在第一项；非 AI 构建不定义扩展符号，菜单保持原样。
- `gfx_af3_native_prepare(request)` 在 `request+136` 读取输入地址后调用只读
  adapter，不修改任何请求、脸池、眼描述符或镜头状态；
- `GFX_AI_AF_PERIOD` 控制推理周期（默认 32；当前真机实验用 1），
  `GFX_AI_AF_TRACE_DIV` 控制高频日志抽样（当前长测镜像用 8）。

该原型必须显式使用 `GFX_AI_READONLY=1`，且仅在该变量同时配合
`GFX_HOTSWAP=1` 与 `GFX_AF3_FULL=1` 时编译；普通完整构建仍与 v47
字节级一致。`af3.elf` 不引用 AI 代码；Slot B 通过固定地址调用冷启动镜像里的
AI 入口，A/B 热切换后 AI 仍保持工作。该实验镜像已经在真机
受控测试，读取真实 X-T4 YYUV 帧并产生 E0/E1 日志（2027-01-01）：约
114 秒内 79 次推理，检测到 0–3 张脸，78 次眼部结果全部在帧内。真实相机
上的正式内存所有权、完整耗时和不同模式影响仍待验证。`ai_hooks_v4.c`、
LiveCrop、SoftSleep 等 GFX100S 专用胶水仍未导入；Fn 模式循环、AI AF MODE
菜单和 V4.6.3 稳定性修复已移植，可见 OSD 状态提示仍未接入。

AI 菜单必须在构建时显式加 `GFX_AI_AF_MENU=1`（同时要求
`GFX_AI_READONLY=1`）。菜单控制器只通过构建期从 `af3-log.elf` 解析出的固定
Thumb 地址调用 `gfx_ai_af_set_mode` /
`gfx_ai_af_menu_install` / `gfx_ai_af_menu_get_hook`；非 AI 构建不引用这些
地址，仍与 v47 固件字节级一致。

另有 `ai_af_xt4_map.h` 纯转换函数，将首个 AI 检测和双眼结果转换为
X-T4 的 640×480 像素框和四像素眼位（置信度/边界为暂定门限）。该函数
尚未被固件调用，未注入任何输出；主机测试为
`python3 tools/test_ai_af_xt4_map.py`。

另有一个**严格可选**的池注入与眼位覆盖实现，
`GFX_AI_AF_INJECT_POOL=1`（必须同时 `GFX_AI_READONLY=1`）：

- 非 tracker 模式仅在 `pool[0] == 0` 且当前请求 AI 脸置信度 ≥96 时补空池；
  tracker 模式在有效采样请求上完全由 AI 接管：锁定时覆盖原厂候选并让 stock
  重新计算派生字段，未锁定时清空原厂候选并跳过空池补救；AI 关闭或未激活时
  仍回退原厂。
- 原厂眼搜索、PDAF 和镜头控制继续照常运行，没有直接写眼位输出。
- 每次成功补入记录 `E2`：seq、请求号、尺度/尺寸、x/y。默认关闭；普通构建
  与 v47 字节级一致。
- tracker 模式对注入候选尺寸使用 ±8 px 迟滞：同一目标中心下，只有脸高
  越过相邻尺寸档边界至少 8 px 才换档；目标中心跳变 >24 px、模式切换或样本
  失效时重置。这用于抑制 Human 模式下 102/128 px 档位在 115 px 边界附近
  的逐帧抖动（原因与日志统计见
  `docs/xt4/evidence/ai-af-afmf-menu-jitter-tr10-20270101.txt`）。
- 2027-01-01 真机试验中，26 次推理有 22 次高置信帧全部产生 E2；其余 4 次
  阈值不足。相机保持在线，22 个注入请求随后均被原厂完成事件记录到
  `raw=1`。这验证了候选进入原厂池，但仍未直接证明马达实际移动或对焦改善。

证据见
[`docs/xt4/evidence/ai-af-pool-injection-real-camera-20270101.txt`](../../docs/xt4/evidence/ai-af-pool-injection-real-camera-20270101.txt)。

另有已上真机验证的眼位输出注入原型，严格由
`GFX_AI_AF_INJECT_EYE=1` 与 `GFX_AI_READONLY=1` 启用；采样周期可用
`GFX_AI_AF_PERIOD=N` 设置（默认 32，1 表示每个 prepare）。

- 在该请求的 AI 检测满足脸置信度 ≥114、双眼可见度均 ≥88、几何和边界有效，
  且原厂 descriptor 中心仍匹配同一张脸时，把四个 `output u16` 写成 AI
  双眼坐标，并记录 `E8`；否则保持原厂输出/补搜不变。descriptor 不匹配
  记录 `E9`。成功注入为一次性，下一 prepare 请求会使旧样本失效。
- 原厂眼搜索入口 `gfx_native_eye_missing_retry` 已被真机半按验证：80 次进入，
  4 次缺眼补搜全部填回；但 32 帧周期下只有 3 次遇到新 AI 样本，缺失眼的
  4 个请求都没有 AI 新样本。因此下一实验采用 period=4，之后视耗时再调。
- 链接后 Unicorn 测试已验证 E8、过期请求拒绝、status=0 拒绝、descriptor
  不匹配 E9 与一次性；默认构建仍与 v47 字节级一致。
- 2027-01-01 修复跨模块 Thumb 位后真机测试：period=4 下 74 次 E8 全部与
  同请求 AI E1 的双眼坐标及置信度一致；其中 26 次也触发 E2，48 次原厂池
  已有候选仍成功覆盖眼位。1 次 E9 因 descriptor 中心偏差约 120 px 被拒绝；
  相机保持在线，无卡死。证据见
  [`docs/xt4/evidence/ai-af-eye-output-injection-real-camera-20270101.txt`](../../docs/xt4/evidence/ai-af-eye-output-injection-real-camera-20270101.txt)。

- 2027-01-01 移植上游 V4.6.3（commit `8154cd8`）稳定性修复：
  `AiDetV4 raw[24]/dets[8]` 移入 `g_ws_c1` 静态工作区；
  `ai_conv3x3_s2_in3` 的 patch 从 `16*28` 缩为 `4*28`（栈减少 336 B）；
  tracker 眼位入口增加 Core 1 并发护栏，Core 1 不再触碰 `g_ws_c3/g_c3/g_c3_to_c1`，
  只允许在 descriptor 匹配时拷贝 C1 handoff 眼位。与此同时移除了 Core2
  迁移开关，避免与原厂 TSK_CHASE 抢占 Core 2。详见
  [`docs/xt4/evidence/ai-af-v463-port-20270101.txt`](../../docs/xt4/evidence/ai-af-v463-port-20270101.txt)。

显式实验构建示例：

```sh
GFX_AI_READONLY=1 GFX_HOTSWAP=1 GFX_AF3_FULL=1 \
  HS_BUILD_MARKER=0x00111602u OUT=/tmp/xt4-hs-build-ai sh build_arm.sh
```

只读 adapter 的链接后 Unicorn 验证：

```sh
/tmp/xt4-venv/bin/python tools/test_ai_af_readonly_adapter.py \
  --elf /tmp/xt4-hs-build-ai/af3-log.elf
```

## 离线验证

需要 `unicorn`、`pyelftools` 和 Homebrew clang（ARM 目标）以及系统 clang
（主机参考）：

```sh
/tmp/xt4-venv/bin/python tools/test_ai_af_poc.py \
  --work /tmp/xt4-ai-af-poc
```

脚本会：

1. 用 `-DAI_HOST_C` 编译 x86 参考实现；
2. 用 `--target=armv7-none-eabi -mcpu=cortex-a7` 编译 ARM/Thumb-2 ELF；
3. 对确定性 640×480 YYUV 输入运行 FaceHeadDet-V4 与 EyeHead-V4；
4. 比较检测计数、8 个检测结果、眼部结果和两个完整工作区。

当前结果见
[`docs/xt4/evidence/ai-af-poc-20270101.txt`](../../docs/xt4/evidence/ai-af-poc-20270101.txt)。
真机只读验证见
[`docs/xt4/evidence/ai-af-readonly-real-camera-20270101.txt`](../../docs/xt4/evidence/ai-af-readonly-real-camera-20270101.txt)
及同目录原始日志（可用 `tools/parse_ai_af_log.py` 重现解析统计）。

## X-T4 接入时的下一步

X-T4 现有 `gfx_af3_native_prepare(af3_u8 *request)` 在 `request+136` 处取得
当前 640×480 YYUV 输入地址（见 `firmware/native_xp4_af3_runtime.c`）。第一版
当前只读集成已按此读取该帧并写 AF 日志，池补救注入与 eye output 覆盖
都已真机触发。period=4 下 E8 74 次全部与 AI E1 一致，E9 正确拒绝中心不匹配
的 descriptor。正式内存所有权、全模式耗时和马达实际响应仍未验证，因此
保持所有开关默认关闭与一键回退。
