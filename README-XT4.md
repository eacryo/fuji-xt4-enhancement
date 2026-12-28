# X-T4 2.12 AF/眼搜索移植（SD 冷启动实验版）

本项目基于 `xlxsui/fuji-xp4-face`，将 XP4 人脸/人眼对焦增强移植到 **FUJIFILM X-T4 v2.12**。固件通过 **SD 卡冷启动**加载到 RAM，不写机内闪存；关机后重新从原厂固件启动。详细地址/钩子分析见 [PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md) 和 [M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)；模拟器复现见 [EMULATOR.md](docs/xt4/EMULATOR.md)。

> **当前状态（2026-12-28）**
>
> - **真机已验证**：SD 卡冷启动（Fn1 + 后拨轮）多次成功进入拍摄界面；AF/眼搜索钩子、日志写卡、眼模型日志和空候选补救已在真实 X-T4 2.12 上运行。
> - **最新代码状态**：`main` / `xt4-2.12-port` 当前包含全量 v2 改动：X-T4 原厂 100Hz tick 时间戳、X-T4 本地第四窗状态、`0xA9/0xA5–0xA7` 日志、`0xA8` 空候选补救、GFX100S 眼排序模型 `accept=7000`。
> - **v2 尚未上真机**：v2 已通过构建、ELF/钩子检查、Unicorn 第四窗定向测试和模拟器启动；需要真机日志确认第四窗实际触发和真实时间戳。
> - **尚未接入**：A/C 分类表门槛调整；原厂菜单里的“开启增强对焦”运行时开关。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

`artifacts/xt4-2.12-af-full-log-v2-experimental/`（及同名 `.zip`）是当前全量实验包：

- `ffboot.bin` SHA-256：`44e31dc9810f6cdcb9ac16d9efb7e42c4af1f05a40e17f2bc72d358893b64542`
- `ffinit.bin` SHA-256：`c334e70e4a12f506f3621e831f176e347a95f934dd055eb31fb5dbd55212d8a7`
- ZIP SHA-256：`523f28306ad1c65ef6a6e648946b5709e864fce7b01c244130fc35bd1203a305`

上一版全量 v1（真机已测）保留在 `artifacts/xt4-2.12-af-full-log-experimental/`，用于行为对照；它没有 v2 的 tick 时间戳，且第四窗读取的 GFX 高位地址在 X-T4 上无效。

## 当前版本能力

### AF/眼搜索增强

- 190 主链、AF 区域几何、三窗局部搜索、trust/recovery 和坐标回映。
- 快速眼重采样、36 窗缺眼补搜和缺失眼重试。
- GFX100S 眼排序模型：12 棵树、`accept=7000`、`margin=0`，只读数据在 `0x0089A000`，代码在 `0x00899000`。
- 空候选补救：原厂候选池为空时，从原厂原始候选中选择满足 `threshold + 1/8 threshold` 余量的最高分候选，写回一个种子；事件 `0xA8`。
- 第四窗：全量构建启用，使用 X-T4 拥有的 AF BSS 占位状态，不读取 GFX100S 的 `0x0490xxxx` 高位地址。由于外部眼事件环生产者尚未移植，`stock_pair` 快速路径安全跳过，track/hold 时由第四窗自己的眼搜索路径完成复核。

### 日志

测试包默认带日志。日志器使用 X-T4 原厂 `0x0127EC30` 100Hz tick；`0x0127ED08` 会把 tick 差乘 10 得到毫秒。日志头格式为 `AFD5`，频率字段 `00000064`。每条事件里的 `time_lo/time_hi` 是 64 位 tick（低位在前），**不是毫秒**：

```
秒数 = (time_hi << 32 | time_lo) / 100
毫秒 = tick 差 * 10
```

事件列表：

| 事件 | 含义 | 关键字段 |
|---|---|---|
| `0xA0` | AF accept | a=accept 请求 ID（`s->requests+1`），b=local/index，c/d=窗口坐标和尺寸 |
| `0xA2` | AF prepare | a=请求 ID，b=scalar/主链 tone，c=输入地址，d=预算 |
| `0xA1` | AF complete | a=请求 ID，b=raw/sdk/lane，c=预算，d=miss 计数 |
| `0xA3` | 初始化上下文 | BSS 地址/大小 |
| `0xA4` | 取消且人脸检测关闭 | 请求计数 |
| `0xA8` | 空候选补救成功 | a=候选索引+1，b=scale，c=pose，d=score |
| `0xA9` | 进入第四窗尝试 | a=请求 ID，b=roi_index/recovery.empty/scene.active/scene.age，c=track/hold/reported/miss/stock，d=预算 |
| `0xA5` | 第四窗眼搜索尝试 | a=请求 ID，b=k/stage/cx/cy/guided/interrupted，c/d=眼点坐标 |
| `0xA6` | 第四窗候选写入池 | a=第四窗 ID，b=脸中心，c=窗口宽，d=stage/保持状态 |
| `0xA7` | 第四窗公开匹配 | a=第四窗 ID，b=当前请求 ID，c/d=匹配脸中心/尺寸 |
| `0xAA` | 眼排序模型评估 | a=eye/mode/changed，b=count/best+1，c=score，d=原眼点 |
| `0xAB` | 眼排序模型改选 | a/b=新眼点，c=second score，d=best/count |

`0xA5/0xA6/0xA7` 只有在第四窗真正被进入并成功写出/匹配时才会出现；`0xA9` 是它的门控入口事件。

### 构建与钩子

全量构建安装：

- 10 个 trampoline；
- 9 个直接 BL（init、box、timer_create、3 个 timer_cancel、eye_resample、eye_select、fourth）；
- 1 个固定补丁（眼工作窗 40→36）。

布局（全量 v2）：

- AF `.text @ 0x890000`，大小 `0x4bcc`；AF `.eye4 @ 0x897200`，大小 `0xd84`；AF `.bss @ 0x04340000`，大小 `0x18f500`，在 ffboot 之外并由 `gfx_af3_native_init()` 清零；`.zerobss` 精确声明该范围。
- 眼模块 `.text @ 0x899000`，模型 `.eye_model @ 0x89A000`；眼缺眼补搜 `.text @ 0x898000`。
- 日志器 `.text @ 0x895000`（`0xc38`），外部 BSS `0x044D0000..0x044D8890`，guard 在 `0x0089C000`。
- 元数据 `0x89A900/0x89A910/0x89A920`，避开第一个 trampoline 槽 `0x894C00`。

## 真机测试结果

### 全量 v1 真机日志

全量 v1（`xt4-2.12-af-full-log-experimental`，第四窗 + 空候选补救 + 眼模型 accept=7000）在真机上产生日志：

| 日志 | 场景 | 完成请求 | SDK 命中 | 命中率 | 最长连续命中 | 眼模型评估 | 眼模型改选 | 空候选补救 `0xA8` | 第四窗 `0xA5–0xA7` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `AF000001-5.LOG` | 屏幕 | 8,020 | 3,795 | 47.3% | 653 | 1,620 | 332 | 5 | 0 |
| `AF000001-6.LOG` | 真人 | 2,055 | 1,210 | 58.9% | 738 | 1,519 | 150 | 2 | 0 |

- 用户体感：v1 拍屏幕的成功率远好于前几版；拍真人已经和原厂一样准确。
- v1 的第四窗事件为 0：当时读取 GFX100S 高位地址，在 X-T4 上无效。v2 改为 X-T4 本地状态后，Unicorn 定向测试已能产生 `0xA9` 和 `0xA5`（stage=3）。
- v1 日志时间戳全为 0（CP15 通用定时器在真机上无效）；v2 改用原厂 tick，模拟器已确认时间字段非 0。
- 眼模型在 v1 中多数改选是“补齐缺失眼点”；未出现大量眼点乱跳。

### v2 已完成的验证

- `sh tools/run_checks.sh`：默认构建、ELF 扫描、几何测试、钩子包装器测试和 logger 事件环/RTOS 时间戳测试全部 PASS。
- `GFX_AF3_FULL=1 sh build_arm.sh`：全量构建通过；`verify_xt4_hooks.py` 确认 10 个 trampoline、9 个直接 BL、0 个跳过可选钩子。
- Unicorn 直接调用 `gfx_af3_native_fourth`：在空候选池、`recovery.empty=7` 条件下发出 `0xA9` 和 `0xA5`（stage=3）。
- 模拟器启动到拍摄界面，无 failure；SD 卡上出现日志头 `#AFLOG,00000001,00000000,41464435,00000064`，首条事件 `time_lo=157`。

### 仍然需要真机确认

- v2 的第四窗 `0xA9/0xA5–0xA7` 在真实 X-T4 上是否出现、stage 如何推进；
- v2 的真实 tick 时间戳在长时间运行和写卡后的表现；
- 第四窗每次重复复核都走自己的眼搜索路径，CPU 占用和总体验证；
- 长时间、AF-S/AF-C 切换、低光、连拍、录像、误检、写卡卡故障等。

## 未完成

- **A/C 分类表门槛调整**：上游只在离线 Rust 检测模型 `prepare_model.py --profile ac48` 中把 A/C 组门槛减 48；X-T4 的运行期分类表地址/加载副本尚未定位，GFX 的 `0x0287xxxx` 表地址和 `0x0491xxxx` 缓冲不能直接当作 X-T4 地址写入，因此 v2 没有改动 X-T4 分类表。
- **原厂菜单开关“开启增强对焦”**：尚未实现。新增原厂菜单项需要设置注册表、菜单布局、文本/图标、设置存储和 AF 运行时旁路；当前增强逻辑是按编译时开关接入多个钩子的，简单加一个 UI 项并不等于能可靠还原原厂行为。
- **完整菜单 UI 验证**：openfugaku-tools 的 X100V 65:24 研究给出了在 XP4 SD 卡上新增原生菜单行/文本/图标/保存链的参考，但 X-T4 的菜单资源、可用性数组和设置 RAM 还没有按该流程逐层验证。

## 构建与检查

```sh
sh tools/run_checks.sh
```

默认构建输出：

- `build/af3.elf`：不含日志的默认对照。
- `build/af3-log.elf`：日志 AF 变体（调用 `gfx_sd_log_init`，trace 写入 `gfx_sd_log_emit`）。
- `build/logger.elf`：独立日志器和事件环；已启用 `GFX_SD_LOG_RTOS_CLOCK`。
- `build/eye_flow.elf`、`build/eye_window36.elf`：眼模块。

全量构建：

```sh
GFX_AF3_FULL=1 OUT=/tmp/xt4-full-build sh build_arm.sh
```

全量构建在 `GFX_AF3_REARM` 之外定义 `GFX_AF3_FOURTH` 和 `GFX_AF3_EMPTY_RESCUE`，并链接 `firmware/native_xp4_empty_rescue.c`；链接脚本为 `configs/xt4-2.12-full.ld`。

当前眼排序模型 ELF（accept=7000）是通过 `configs/eye-ranker.json` 生成并注入 `accept` 的实验变体，尚未固化为 `build_arm.sh` 的自动步骤；测试包里的实际文件和哈希以包内 `README.txt` / `SHA256SUMS` 为准。

生成镜像（需要自备 X-T4-SDboot v1.0 格式的 base 对）：

```sh
python3 tools/build_xt4_image.py \
  --ffboot /path/to/base/ffboot.bin --ffinit /path/to/base/ffinit.bin \
  --elf /tmp/xt4-full-build/af3-log.elf --logger-elf /tmp/xt4-full-build/logger.elf \
  --eye-flow-elf /path/to/eye_flow_model_log.elf \
  --eye-window36-elf /tmp/xt4-full-build/eye_window36.elf \
  --output /tmp/xt4-image-full
```

`build_xt4_image.py` 要求输出目录尚不存在；成功后会写出 `ffboot.bin`、`ffinit.bin`、`rollback.json`、`build-report.json`，并把所有改动限定在模块/钩子/日志声明范围内。仓库不附带固件二进制，构建依赖用户自己的 X-T4 2.12 base 对。

## 安全边界与恢复

- 只使用 **SD 卡冷启动**：按住 Fn1 + 后拨轮开机；启动约 65 秒。
- 不刷写机内闪存，不生成机内更新文件。
- 如果黑屏、死机或异常重启：先拔电池，再拔 SD 卡，正常开机回到原厂；确认稳定后再重试。
- 该版本仍是实验性版本，可能因实验钩子、眼模型或第四窗路径产生未预期行为；不要用于重要拍摄。

## openfugaku-tools 对本项目的参考价值

- `catalog/bodies/xt4/controls.json` 与 `catalog/firmware/xt4/2.12/control-ids.generated.json` 提供 X-T4 的完整物理按键/拨盘/开关定义和固件输入行（34 个控件，包括 Fn1、后拨轮、AF-ON、对焦模式 S/C/M、MENU/OK 等）。
- **已在当前预编译模拟器中实测**：动作文件里的 `control` 字段要使用 X-T4 固件的调试键名，而不是 `catalog/bodies/xt4/controls.json` 的控件 id（例如应写 `EXE_M`、`UP`、`DOWN`、`LEFT`、`RIGHT`、`DISP_B`、`S1`、`S2`、`FUNCTION`；写 `menu_ok_button` 或 `af_on_button` 会被拒绝）。用 `EXE_M` 已能打开原厂菜单，并用 `LEFT/DOWN/RIGHT/DOWN...` 导航到 `AF/MF SETTING` 第 2 页、进入 `FACE/EYE DETECTION SETTING` 子菜单（截图确认 `FACE DETECTION ON` / `OFF` 选项）。这使“开启增强对焦”菜单项的自动化截图验证成为可能，不必每次都上真机。
- **当前模拟器限制**：`AF-ON` 没有可用调试键名，`af_on_button`/`menu_ok_button` 作为动作名会被拒绝；`AF-ON` 按钮只能走物理 GPIO/扫描行，而 application-profile 的定时 GPIO 动作不被支持，因此暂时无法通过动作文件按 AF-ON。`S1` 半按动作可被接受，但快速测试没有在日志里产生 AF 请求；在菜单里打开 `FACE DETECTION ON` 后，**未改动的原厂 ffboot 可以正常运行**，而带我们 AF 模块的镜像在模拟器 CPU1 上报告 `Unaligned ARM data-abort diagnosis is unsupported`。因此在解决该模拟器/未对齐访存问题前，openfugaku 还不能替代真机验证我们的 AF 搜索钩子；菜单 UI 验证则已经可用。
- `crates/recovery/examples/xp4_fast_sd_card.rs` 可以从官方 X-T4 2.12 `FWUP0024.DAT` 生成 base 对（需在干净的 openfugaku checkout 中编译，本机约 2 分 20 秒）。已实测生成 `ffboot.bin`/`ffinit.bin`，并用本项目 `tools/build_xt4_image.py` 成功在其上构建 v2 镜像且在模拟器中启动到拍摄界面。该 base 与当前测试包使用的 base 不相同，不能混用；如果把后续测试包切到这个 base，应先单独做一次真机启动验证。
- `research/x100v-65-24/` 是 X-Processor 4 上通过 SD 卡扩展原生菜单的完整开源先例：包含新增菜单行、Q/主菜单标签、图标、设置保存和启动后资源重载的注意事项。它与 X-T4 的“开启增强对焦”菜单目标最接近，可作为下一阶段菜单方案的蓝本；但它不是 X-T4 的可直接运行补丁，X-T4 的菜单地址和设置存储仍需单独验证。
- `catalog/firmware/xt4/2.12/` 的 `control-ids`、`memory-reservations`、`state` 等资料可帮助确认控制输入路径、保留内存区和可安全放置的地址；之前已用其 timer/interval-timer 资料辅助确认 X-T4 日志时钟候选。
- 它不包含 X-T4 的人脸检测/分类表模型，也不能直接给出 A/C 分类表的运行期地址；A/C 门槛仍需从 X-T4 固件/DAT/RAM 另行定位。

## 许可与来源

派生自 GPL-2.0-only 的 `fuji-xp4-face`（见 `LICENSE`、`UPSTREAM.md`）和 GPL-2.0-only 的 `gfx100s-firmware`（SD 日志器源码）。致谢与参考仓库列表见根目录 [README.md](README.md)。X-T4 移植改动：2026-12-28。
