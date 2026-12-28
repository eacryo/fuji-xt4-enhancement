# X-T4 2.12 AF/眼搜索移植（离线实验版）

本项目基于 `xlxsui/fuji-xp4-face`，将其 XP4 人脸/人眼对焦增强移植到 **FUJIFILM X-T4 v2.12**，目标是产出可通过 SD 卡冷启动使用的增强固件包（不写机内闪存）。技术细节见 [M2 发现文件](docs/xt4/M2-FINDINGS.md) 和 [移植清单](docs/xt4/PORTING-CHECKLIST.md)。

> **状态：实验性、离线阶段。** 尚未在 X-T4 模拟器或真机验证，当前产物不是可直接放进相机的固件包。不要刷机内闪存，也不要把实验镜像放进相机。

## 已实现

### M1：AF 模块 X-T4 适配（离线可构建）

- 用 X-T4 2.12 地址替换 GFX100S 的函数/数据引用：timer、mutex、fdet init、眼 sin/cos/select/search、任务、内存池、SDK 转换/读取、几何辅助等。
- 14 处几何字段偏移改为 X-T4 的 `0x59C / 0x70 / 0x6A / 0x9F / 0xAD / 0x9B / 0x9C / 0x9D / 0x9E`；默认表改为 X-T4 `0x024D6A8C`，几何辅助改为 `0x012AA320`。
- 互斥量 ID 改为 X-T4 的 `0x8C / 0x8F`。
- 默认 `af3.elf` 未定义 `GFX_AF3_LOG_EMIT` 时 `trace()` 是空操作，避免读取未验证的 GFX 高地址日志区。
- X-T4 SD 日志器源码（`firmware/native_sd_diagnostic.c/.h`）已可构建；默认 `af3.elf` 仍不含日志，另提供可选的 `af3-log.elf` + `logger.elf` 离线变体（见下文）。
- `configs/xt4-2.12-runtime.json` 默认只开启 `GFX_AF3_REARM`；`GFX_AF3_FOURTH` 关闭，日志由构建脚本的可选变体开启。

### M2：SD 启动镜像与功能钩子

- 已确认 Kailujiang/X-T4-SDboot v1.0 的 `ffinit.bin`/`ffboot.bin` 格式：ffboot 是从地址 0 开始的 70,504,448 字节原始 RAM 镜像；ffinit 的 `+0x4784/+0x4788/+0x478C` 分别存 ffboot 长度、CRC32、64 KiB 对齐跨度；normal 版校验 CRC，fastboot 版跳过。
- `tools/patch_ffboot.py`：低层离线 patcher，写入 ELF PT_LOAD 段并更新 ffinit CRC32；不解决钩子或运行时落点。
- `tools/build_xt4_image.py`：当前构建器，加载 `build/af3.elf`、`build/eye_flow.elf`、`build/eye_window36.elf`，可选加载日志变体 `build/af3-log.elf` + `build/logger.elf`；校验 ELF 类型/段/符号所在可执行区、`.modulemeta` 版本与日志开关、必需钩子清单、原厂站点字节、stub 空槽、BSS/内存区重叠和日志依赖，并拒绝任何模块带可写初始化段；安装功能钩子并写出 `ffboot.bin`、`ffinit.bin`、`rollback.json`、`build-report.json`。输出目录必须尚不存在，成功后在临时目录写完再整体改名发布。
- `configs/xt4-2.12-hooks.json`：GFX100S 2.12 stock → X-T4 的功能钩子字节级清单（构建器唯一数据源）。
- 已安装：
  - **10 个 trampoline**：AF3 phase / observe / filter / map_eye_descriptor / map_face / cancelled / complete / accept / prepare，以及眼缺失重试（`gfx_native_eye_missing_retry`，6 参数自定义模板）。
  - 被覆盖的两条原厂指令若含相对 `BL`（filter / accept / prepare），stub 中按原目标重新编码；其他未支持的 PC 相对指令会被构建器拒绝。
  - **8 个必需直接 `BL`**：init、box、timer_create、3 处 timer_cancel、eye_resample、eye_select。
  - **1 个固定补丁**：眼工作窗 `0x28→0x24`（40→36）。
  - 可选 `fourth` 钩子在 `GFX_AF3_FOURTH` 打开且存在 `gfx_af3_native_fourth` 符号时才安装；当前构建跳过。
- 眼搜索模块：
  - `build/eye_flow.elf` 放在 `0x899000`（`gfx_eye_resample`、`gfx_eye_select` 等）；当前 `gfx_eye_rank_model` 是零初始化空模型，`gfx_eye_select` 因此只执行原厂选择逻辑。
  - `build/eye_window36.elf` 放在 `0x898000`，stub 在 `0x898400`。
- 钩子站点从 **GFX100S 2.12 stock**（`GXUP0004-212.DAT`）重新映射，而不是此前误用的 GFX2.13 应用层；旧 GFX2.13 `eye.json` 诊断站点表和对应 X-T4 地址已从映射文件中删除。诊断/事件包装器未移植；SD 日志器作为可选离线变体接入，日志路径在模块自己的数据段。
- 落点候选：
  - 代码：AF `.text @ 0x890000`，stub 槽位 `0x894C00..0x894E80`；眼缺失重试 `0x898000`；眼 flow `0x899000`。
  - BSS：AF `.bss @ 0x00B00000..0x00C8F195`，眼模块 `.bss @ 0x00C90000..0x00C90898`。两段都在 ffboot 镜像内，base 字节全 0，且避开 FujiMod/openfugaku-tools 的 X-T4 固定预留（语言/字体资源 `0x008A0000..0x00B00000`）。运行期是否会被原厂堆/DMA 动态占用仍未验证。
  - 可选日志器：`.text @ 0x895000`（`0xb80`），`.bss @ 0x00C91000..0x00C99890`（0x8890 字节）；`gfx_sd_log_init @ 0x895010`，`gfx_sd_log_emit @ 0x89587C`。日志器没有可写初始化 `.data`：路径模板是只读常量，运行期路径缓冲在 BSS，由 `gfx_sd_log_init()` 复制。日志 AF ELF 另含 `.logdeps @ 0x893F4C`（16 字节）声明所需日志入口。均位于 ffboot 镜像内、基础字节为 0 或未使用空区。

### 可选 SD 日志变体（离线）

- 默认构建保持无日志；`sh build_arm.sh` 同时生成：
  - `build/af3-log.elf`：`gfx_af3_native_init` 末尾调用 `gfx_sd_log_init()`，`trace()` 通过 `gfx_sd_log_emit` 写 RAM 事件环；
  - `build/logger.elf`：独立的低优先级写卡任务 + 事件环（不依赖 AF 模块的代码区/BSS）。
- 未映射的 `GFX_AF3_REQUEST_ID` 在日志中固定记录为 `0`，避免读取未验证的 X-T4 高地址；`GFX_AF3_DATA_ADDRESS` 记录当前 AF BSS 基址 `0x00B00000`。
- 默认 `af3.elf` 与日志 `af3-log.elf` 都含 `.modulemeta`（magic `MDOM`、版本 1、日志开关、日志接口版本）；缺少元数据的旧 ELF 会被构建器拒绝并要求重新构建。`af3-log.elf` 的 `.logdeps` 区再校验日志器是否配对：缺少 `--logger-elf`、日志器地址不匹配、或给默认无日志 AF ELF 误带日志器时构建器都会拒绝。
- 日志器用原子槽位锁同时保护生产者和消费者：生产者竞争时丢弃并计数；消费者复制单条事件期间生产者不会覆盖该槽，复制完成后再格式化/写卡。
- 构建器拒绝所有“文件字节非空且可写”的模块段：可变状态只能放 BSS，避免重演 X-T3 笔记里可写 `.data` 撞运行期校验区的风险。
- 生成本地日志实验镜像：

  ```sh
  python3 tools/build_xt4_image.py \
    --ffboot /path/to/base/ffboot.bin --ffinit /path/to/base/ffinit.bin \
    --elf build/af3-log.elf --logger-elf build/logger.elf \
    --output /tmp/xt4-image-log
  ```

- 已验证：日志 ELF 的扫描范围无旧 GFX 地址；日志器事件环发布/忙时丢弃在 Unicorn 中通过；日志镜像与 base 的差异全部落在声明的模块/钩子/stub/日志范围内；`ffinit` 仅 CRC 字段变化。
- 每个镜像同时输出 `rollback.json`（记录所有变更区间的原始/新字节）；按 `orig` 写回 ffboot/ffinit 已验证可逐字节还原到 base。
- **未验证**：`GFX_LOG_TASK=201` 是否空闲、`gfx_sd_log_init()` 的任务创建、`sd-aflog` 写卡任务、文件 API 返回值、日志路径/卷号、`gfx_sd_log_heap()` 堆统计。不要把带日志镜像当作已在 X-T4 上安全的运行时版本。

## 构建与检查（离线）

需要带 ARM target 的 LLVM 和 `ld.lld`（macOS：`brew install llvm lld`）；`tools/run_checks.sh` 还需要 Capstone 与 Unicorn（默认优先使用 `/tmp/xt4-venv/bin/python`）。

```sh
sh build_arm.sh
sh tools/run_checks.sh
```

`run_checks.sh` 支持 `OUT=/path` 指定统一产物目录和 `PY=/path/to/python` 指定解释器；不设置时使用 `/tmp/xt4-venv/bin/python`（若存在）或 `PATH` 中的 `python3`。

当前（LLVM 23.1.8，Apple Silicon host）检查结果：

- `build/af3.elf`：`.text @ 0x890000` 大小 `0x3e30`，entry `gfx_af3_native_init @ 0x891928`；`.modulemeta @ 0x893e30` 大小 `0x10`；`.bss @ 0x00B00000` 大小 `0x18f195`；无未定义符号。
- `build/af3-log.elf`：`.text @ 0x890000` 大小 `0x3f3c`（含日志调用），`.modulemeta @ 0x893f3c` 大小 `0x10`，`.logdeps @ 0x893f4c` 大小 `0x10`；`.bss @ 0x00B00000` 仍为 `0x18f195`。
- `build/logger.elf`：`.text @ 0x895000` 大小 `0xb80`；`.bss @ 0x00C91000` 大小 `0x8890`；**无可写 `.data`**。
- `build/eye_flow.elf`：`.text @ 0x899000` 大小 `0x65c`，`.bss @ 0x00C90000` 大小 `0x898`。
- `build/eye_window36.elf`：`.text @ 0x898000` 大小 `0x1aa`。
- `verify_elf.py`：对 `af3.elf`、`af3-log.elf`、`eye_flow.elf`、`eye_window36.elf`、`logger.elf` 均 PASS；结论限于已扫描的 `movw/movt` 常量、PC 相对字面量、所有条件/无条件直接分支目标及跳过数据中的 32 位字，并分别报告成功解码、跳过数据和尾部残余字节。
- `emulate_geometry.py`：PASS（几何描述符/area 输出一致）。
- `verify_xt4_hooks.py`：对 `af3.elf` 和 `af3-log.elf` 两个变体均 PASS（10 个 trampoline、8 个必需直接 `BL`、1 个固定补丁；可选 `fourth` 跳过；每个 trampoline 的 Unicorn 参数/寄存器/APSR 恢复、重定位尾部执行和 BL 原目标到达检查均 PASS；并含日志依赖/清单/混合段负例测试）。
- `verify_sd_logger.py`：PASS（RAM 事件环发布 + 并发忙时丢弃测试；任务创建和 SD 文件 I/O 明确标记为 NOT RUN）。
- 完整日志见 [docs/xt4/evidence/m2-checks.log](docs/xt4/evidence/m2-checks.log)。

## 生成实验镜像（需要自备 base 对）

仓库不附带 Kailujiang/X-T4-SDboot v1.0 的 `ffinit.bin`/`ffboot.bin`。从该 release 取得 base 对后：

```sh
python3 tools/build_xt4_image.py \
  --ffboot /path/to/base/ffboot.bin \
  --ffinit /path/to/base/ffinit.bin \
  --elf build/af3.elf \
  --output /tmp/xt4-image
```

输出目录包含 `ffboot.bin`、`ffinit.bin`、`rollback.json` 和 `build-report.json`。当前构建的离线测试记录见 [docs/xt4/evidence/m2-hooks-image.txt](docs/xt4/evidence/m2-hooks-image.txt)。输出仍明确标记为 experimental。

构建器现在要求 `--output` 目录**尚不存在**（避免覆盖已有镜像造成不匹配）；重复构建请使用新目录或先移除旧目录。

日志变体的离线构建记录见 [docs/xt4/evidence/m2-logging-image.txt](docs/xt4/evidence/m2-logging-image.txt)；请先确认其“未验证”项，再考虑模拟器/真机测试。

X-T3 移植笔记里对 X-T4 有效的教训、已修正项和仍需运行期验证的部分见 [docs/xt4/XT3-LESSONS.md](docs/xt4/XT3-LESSONS.md) 与 [docs/xt4/evidence/xt3-lessons.txt](docs/xt4/evidence/xt3-lessons.txt)。

## 尚未完成 / 不能声称可用

- **运行时验证**：代码区、BSS 候选区、所有钩子在真实 X-T4 调度/取消/超时/连拍路径中的行为未验证；BSS 区有被原厂堆或 DMA 占用的可能。需要先在模拟器或可恢复测试环境验证。
- **参数标定**：检测模型、阈值、640×480 YYUV 输入布局与几何仍来自 GFX100S 适配，需要按 X-T4 固件提取/重新标定。
- **眼排序模型**：`gfx_eye_rank_model` 目前为空（`gfx_eye_select` 退化为原厂选择逻辑）；重采样/36 窗/缺眼重试已移植。
- **第四窗与诊断包装器**：`GFX_AF3_FOURTH` 关闭；需要验证的 `0x0490xxxx` 高地址未确认；`eye.json` 诊断/事件包装器未移植。
- **SD 日志器运行时**：可选日志变体已链接并在 init 中启动日志器，但 `GFX_LOG_TASK=201` 是否空闲、任务创建、`sd-aflog` 写卡任务、文件/卷 API 返回值、`gfx_sd_log_heap()` 堆统计以及 X-T4 实际写卡行为都未验证；`GFX_AF3_REQUEST_ID` 目前记录为 0。运行时可能崩溃/冻屏（RAM-only，重启可恢复），在模拟器或可恢复测试前不要上机。
- **没有真机测试**。如果后续上真机，只走 SD 卡冷启动，绝不写机内闪存；失败先拔电池/拔卡恢复原厂。

## 许可与来源

派生自 GPL-2.0-only 的 `fuji-xp4-face`（见 `LICENSE`、`UPSTREAM.md`）和 GPL-2.0-only 的 `gfx100s-firmware`（SD 日志器源码）。致谢与参考仓库列表见根目录 [README.md](README.md)。X-T4 移植改动：2026-12-28。
