# X-T4 2.12 AF/眼搜索移植（SD 冷启动实验版）

本项目基于 `xlxsui/fuji-xp4-face`，将 XP4 人脸/人眼对焦增强移植到 **FUJIFILM X-T4 v2.12**。固件通过 **SD 卡冷启动**加载到 RAM，不写机内闪存；关机后重新从原厂固件启动。详细地址/钩子分析见 [PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md) 和 [M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)；模拟器复现见 [EMULATOR.md](docs/xt4/EMULATOR.md)。

> **当前状态（2026-12-29）**
>
> - **真机已验证**：SD 卡冷启动（Fn1 + 后拨轮）多次成功进入拍摄界面；AF/眼搜索钩子、日志写卡、眼模型日志和空候选补救已在真实 X-T4 2.12 上运行。
> - **v2 真机结果**：全量 v2（X-T4 本地第四窗状态）在真机上于第 26 个 AF accept 后卡死，镜头无法对焦；v2 包已移除，根因高度怀疑是 `try_fourth` 第一次真正执行后卡在内部眼搜索调用。
> - **0748 真机结果**：安全版初版在完成 92 个请求后、人脸框首次出现时卡死；根因是眼模型 ELF 仍调用旧日志入口 `0x8958A8`，而 RTOS 日志器入口为 `0x8958BC`。已用正确入口重建眼模型 ELF。
> - **当前代码/测试包**：已恢复到真机验证过的 v1 AF 逻辑，只保留原厂 100Hz tick 时间戳日志，并重建眼模型日志入口；当前修正版安全包为 `xt4-2.12-af-full-log-safe-experimental`，不启用 v2 的本地第四窗状态和 `0xA9`。
> - **0824 真机结果**：整体可用性较高；新问题是切 AFC、半按快门连续对焦并前后平移相机时，画面出现整个缩放的抽搐。日志显示稳定命中后仍有大量 local↔main 切换（来自场景重捕），AF-C 镜头因此来回找焦/对焦呼吸。已构建 `xt4-2.12-af-full-log-afc-stability-experimental`，在已有 SDK 人脸发布时抑制场景重捕对当前窗口的打断。
> - **尚未接入**：A/C 分类表门槛调整；原厂菜单里的“开启增强对焦”运行时开关。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

`artifacts/xt4-2.12-af-full-log-safe-experimental/`（及同名 `.zip`）是当前全量安全测试包：

- `ffboot.bin` SHA-256：`7487e14483e9828014a553ae3af390b7557a6856bc25fc48a92a6008d2dc3c39`
- `ffinit.bin` SHA-256：`fe3e39dcce5ea4f0c6355b9017eb7335622a7771c3fe5c8d6fa8237fd35b9a9a`
- ZIP SHA-256：`336995032abe3339211ab5315846f5ea6983db7c9881053aa0fa14307d213f77`

`artifacts/xt4-2.12-af-full-log-afc-stability-experimental/`（及同名 `.zip`）是当前 AFC 稳定实验包：

- `ffboot.bin` SHA-256：`9a85f8b79f1fac24f73f6567344c6c05c02f95c16c0d1a8ebc7edefa7dc7a24f`
- `ffinit.bin` SHA-256：`4cc617c0857aa354af9e827b2f834985cd8e0a244cb3c830ad366e6ac64b179a`
- ZIP SHA-256：`8b190fd2ad61182e96ef1d043e36839ff2afd8fdba0619aace2027c45565d3b8`

全量 v2（`xt4-2.12-af-full-log-v2-experimental`）在真机上卡死，已从 `artifacts/` 移除，不应再使用。全量 v1（真机已测）保留在 `artifacts/xt4-2.12-af-full-log-experimental/`，用于行为对照；安全版在 v1 基础上只加入了原厂 tick 时间戳日志。

## 当前版本能力

### AF/眼搜索增强

- 190 主链、AF 区域几何、三窗局部搜索、trust/recovery 和坐标回映。
- 快速眼重采样、36 窗缺眼补搜和缺失眼重试。
- GFX100S 眼排序模型：12 棵树、`accept=7000`、`margin=0`，只读数据在 `0x0089A000`，代码在 `0x00899000`；已用当前 RTOS 日志器入口 `0x008958BC` 重建。
- 空候选补救：原厂候选池为空时，从原厂原始候选中选择满足 `threshold + 1/8 threshold` 余量的最高分候选，写回一个种子；事件 `0xA8`。
- 第四窗：当前全量安全版使用 v1 逻辑；第四窗钩子存在并负责原厂候选池读取和空候选补救，但 v1 真机日志中 `0xA5–0xA7` 均为 0，不能视为第四窗已实际工作。v2 的 X-T4 本地第四窗状态/`0xA9` 已证实会导致真机卡死，暂不启用。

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
| `0xA5` | 第四窗眼搜索尝试 | a=请求 ID，b=k/stage/cx/cy/guided/interrupted，c/d=眼点坐标 |
| `0xA6` | 第四窗候选写入池 | a=第四窗 ID，b=脸中心，c=窗口宽，d=stage/保持状态 |
| `0xA7` | 第四窗公开匹配 | a=第四窗 ID，b=当前请求 ID，c/d=匹配脸中心/尺寸 |
| `0xAA` | 眼排序模型评估 | a=eye/mode/changed，b=count/best+1，c=score，d=原眼点 |
| `0xAB` | 眼排序模型改选 | a/b=新眼点，c=second score，d=best/count |

`0xA5/0xA6/0xA7` 只有在第四窗真正被进入并成功写出/匹配时才会出现；当前安全版真机日志中未出现。`0xA9` 是 v2 新增过的第四窗门控事件，已随 v2 代码回退移除。

### 构建与钩子

全量构建安装：

- 10 个 trampoline；
- 9 个直接 BL（init、box、timer_create、3 个 timer_cancel、eye_resample、eye_select、fourth）；
- 1 个固定补丁（眼工作窗 40→36）。

布局（全量安全版，等同 v1 AF 布局 + 新日志器）：

- AF `.text @ 0x890000`，大小 `0x4bd4`；AF `.eye4 @ 0x897200`，大小 `0xcf0`；AF `.bss @ 0x04340000`，大小 `0x18f4d1`，在 ffboot 之外并由 `gfx_af3_native_init()` 清零；`.zerobss` 精确声明该范围。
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
- v1 的第四窗事件为 0：当时读取 GFX100S 高位地址，在 X-T4 上无效。v2 改为 X-T4 本地状态后，Unicorn 定向测试已能产生 `0xA9` 和 `0xA5`（stage=3），但该路径未通过真机验证。
- v1 日志时间戳全为 0（CP15 通用定时器在真机上无效）；安全版改用原厂 tick，模拟器已确认时间字段非 0。
- 眼模型在 v1 中多数改选是“补齐缺失眼点”；未出现大量眼点乱跳。

### 全量 v2 真机卡死日志

`AF000001-0722.LOG`（v2 全量包）有 78 条事件，序列连续、无 `#DROP`：

- 启动和日志头正常：`AFLOG` 格式 `41464435`、频率 100Hz；`0xA3` 初始化 BSS 地址 `0x04340000`、结构大小 `0x18ec10`。
- 完成 25 个 AF 请求：`0xA0` 26 条、`0xA2` 25 条、`0xA1` 25 条；前 20 个为主链，随后 3 个局部窗口（请求 21/23/25）。
- 最后一条是请求 26 的 accept：`a=26`, `b=0x300`（`local=0, index=3`），时间戳 282 tick，之后没有更多落盘事件。用户表现为相机卡死、镜头无法驱动对焦。
- 请求 26 正好是三轮局部窗口结束、第一次回到 `index=3` 的主链请求，也是第四窗门控条件（`roi_index>=3` 且 `recovery.empty>=7`）第一次可能满足的位置。
- v2 把第四窗 epoch 从 GFX 高位地址换成零初始化的本地 BSS，`try_fourth` 不再被 epoch 检查挡住；高度怀疑它在请求 26 的 completion 中第一次执行内部眼搜索调用（`0x024C4C0C`/`0x024C89F0`）时卡死。
- 日志停在 accept 26 也可能只是恰好到达 16 条事件的写卡批次边界，后续事件仍在 RAM 环中、未刷盘；要最终确认卡点，需要给第四窗内部加 `gfx_sd_log_request_flush()` 或更细粒度事件后重测。

### 安全版已完成的验证

- 0748 安全版初版真机日志：92 个请求完成（`0xA0` 93、`0xA2` 93、`0xA1` 92），共 280 条事件，`SDK=0`；最后请求 93 只到 prepare。用户观察人脸框一出现就卡死。根因是眼模型 ELF 仍链接旧日志入口 `0x008958A8`（原 CP15 日志器），而 RTOS 日志器的 `gfx_sd_log_emit` 在 `0x008958BC`；人脸框出现后 `gfx_eye_select` 第一次写 `0xAA` 时跳入错误地址。已重建并验证修正版。
- `sh tools/run_checks.sh`：默认构建、ELF 扫描、几何测试、钩子包装器测试和 logger 事件环/RTOS 时间戳测试全部 PASS。
- `GFX_AF3_FULL=1 sh build_arm.sh`：全量安全版构建通过；`verify_xt4_hooks.py` 确认 10 个 trampoline、9 个直接 BL、0 个跳过可选钩子；AF `.text`/`.eye4`/`.bss` 恢复到 v1 大小。
- 修正版安全包构建成功并打包：`ffboot.bin` SHA-256 `7487e14483e9828014a553ae3af390b7557a6856bc25fc48a92a6008d2dc3c39`，`ffinit.bin` SHA-256 `fe3e39dcce5ea4f0c6355b9017eb7335622a7771c3fe5c8d6fa8237fd35b9a9a`。
- 眼模型 ELF 用 `-Os` 重建后，`.text` 大小仍为 `0x588`，`.eye_model` 大小仍为 `0x898`；与原 ELF 相比只有构造日志函数地址的 2 个字节从 `0xA8` 变为 `0xBC`，代码和模型数据一致。
- 修正版镜像在模拟器中启动到拍摄界面，无 failure；开启人脸检测并用 S1 动作后正常执行，日志环产生 571 条事件，包含 `0xA0/0xA2/0xA1`、`0xAA` 眼模型评估和 `0xA5`（模拟器高地址为 0 时会进入 v1 第四窗路径），没有 unaligned abort。
- v2 的 Unicorn 定向测试曾验证 `gfx_af3_native_fourth` 能发出 `0xA9/0xA5`（stage=3），但这只证明逻辑可执行，不代表真机安全；该路径已被回退。

### 0824 真机日志（AFC 平移时缩放抽搐）

- 共 16,804 条事件，序列连续；5,277 个完成请求里 SDK 命中 1,956 次（37.1%）。
- 事件类型：`0xA0` 5,330、`0xA2` 5,317、`0xA1` 5,277、`0xAA` 733、`0xAB` 143、`0xA8` 2；没有 `0xA5–0xA7` 或 `0xA9`（第四窗本地状态未启用）。
- 143 次眼模型改选全部是 `same` 或 `zero->new`，没有 `nonzero->diff`；眼模型没有把已有眼点改到另一个位置，因此不是这次抽搐的来源。
- 在已经连续 SDK 命中的阶段，仍有大量 `local↔main` 切换：37 次 `local→main` 和 46 次 `main→local` 发生在上一帧 `SDK>0` 之后。正常三窗反馈在 `sdk>0` 时不会这样切换；这些切换来自 `scene_plan`（换人重捕）把相机前后平移产生的画面变化当成场景切换，强制切回全图或 508 探测窗口。
- 取景显示本身没有被我们的代码缩放；切换检测输入窗口会改变人脸框/眼点的检测稳定性，AF-C 连续对焦时镜头来回找焦产生对焦呼吸，表现为整个画面缩放抽搐。
- 修复方向：`scene_change` 在当前 `s->sdk>0` 时只更新亮度网格，不激活场景切换；`scene_plan` 在 `s->sdk>0` 时清除 active/probe 状态并保持原三窗窗口。该修改已编入 AFC 稳定实验包，其余 AF/眼模型/日志不变。

### 仍然需要真机确认

- 安全版是否恢复开机稳定，镜头对焦是否正常；
- 安全版的真实 tick 时间戳在长时间运行和写卡后的表现；
- v2 卡死的精确位置（需要带强制 flush 的第四窗诊断版本）；
- 长时间、AF-S/AF-C 切换、低光、连拍、录像、误检、写卡卡故障等。

## 未完成

- **A/C 分类表门槛调整**：上游只在离线 Rust 检测模型 `prepare_model.py --profile ac48` 中把 A/C 组门槛减 48；X-T4 的运行期分类表地址/加载副本尚未定位，GFX 的 `0x0287xxxx` 表地址和 `0x0491xxxx` 缓冲不能直接当作 X-T4 地址写入，因此当前版本没有改动 X-T4 分类表。
- **原厂菜单开关“开启增强对焦”**：尚未实现。新增原厂菜单项需要设置注册表、菜单布局、文本/图标、设置存储和 AF 运行时旁路；当前增强逻辑是按编译时开关接入多个钩子的，简单加一个 UI 项并不等于能可靠还原原厂行为。
- **完整菜单 UI 验证**：openfugaku-tools 的 X100V 65:24 研究给出了在 XP4 SD 卡上新增原生菜单行/文本/图标/保存链的参考，但 X-T4 的菜单资源、可用性数组和设置 RAM 还没有按该流程逐层验证。
- **第四窗安全启用**：v2 的本地第四窗路径在真机卡死，当前已回退；后续需要在明确卡点、增加 flush 诊断并修复内部眼搜索调用后再单独启用。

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

当前全量安全构建在 `GFX_AF3_REARM` 之外定义 `GFX_AF3_FOURTH`、`GFX_AF3_EMPTY_RESCUE` 以及 v1 使用的 5 个 GFX 高位地址宏（让 v1 第四窗保持真机已验证的“不活跃”行为），并链接 `firmware/native_xp4_empty_rescue.c`；链接脚本为 `configs/xt4-2.12-full.ld`。v2 本地第四窗代码仍在 git 历史 `a9e9514` 中，不要把该提交的 AF ELF 当作当前安全版。

当前眼排序模型 ELF（accept=7000）是通过 `configs/eye-ranker.json` 生成并注入 `accept` 的实验变体，尚未固化为 `build_arm.sh` 的自动步骤；测试包里的实际文件和哈希以包内 `README.txt` / `SHA256SUMS` 为准。重建眼模型 ELF 时必须使用当前 `logger.elf` 的 `gfx_sd_log_emit` 地址（当前为 `0x008958BC`，旧值为 `0x008958A8`）：

```sh
clang --target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft \
  -ffreestanding -fno-builtin -fno-stack-protector \
  -DGFX_EYE_LOG_EMIT=0x008958bcu -Os -c native_eye_flow.c -o eye_flow_model_log.o
clang --target=armv7-none-eabi -mcpu=cortex-a7 -marm -mfloat-abi=soft \
  -nostdlib -fuse-ld=lld -Wl,-T,eye_flow_model.ld -Wl,-e,gfx_eye_resample \
  eye_flow_model_log.o -o eye_flow_model_log.elf
```

旧的 `0x8958A8` 眼模型 ELF 不能与 RTOS 日志器混用；否则人脸框出现后第一次眼选择日志（`0xAA`）就会跳到错误地址卡死。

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
- `crates/recovery/examples/xp4_fast_sd_card.rs` 可以从官方 X-T4 2.12 `FWUP0024.DAT` 生成 base 对（需在干净的 openfugaku checkout 中编译，本机约 2 分 20 秒）。已实测生成 `ffboot.bin`/`ffinit.bin`，并用本项目 `tools/build_xt4_image.py` 成功在其上构建全量镜像且在模拟器中启动到拍摄界面。该 base 与当前测试包使用的 base 不相同，不能混用；如果把后续测试包切到这个 base，应先单独做一次真机启动验证。
- `research/x100v-65-24/` 是 X-Processor 4 上通过 SD 卡扩展原生菜单的完整开源先例：包含新增菜单行、Q/主菜单标签、图标、设置保存和启动后资源重载的注意事项。它与 X-T4 的“开启增强对焦”菜单目标最接近，可作为下一阶段菜单方案的蓝本；但它不是 X-T4 的可直接运行补丁，X-T4 的菜单地址和设置存储仍需单独验证。
- `catalog/firmware/xt4/2.12/` 的 `control-ids`、`memory-reservations`、`state` 等资料可帮助确认控制输入路径、保留内存区和可安全放置的地址；之前已用其 timer/interval-timer 资料辅助确认 X-T4 日志时钟候选。
- 它不包含 X-T4 的人脸检测/分类表模型，也不能直接给出 A/C 分类表的运行期地址；A/C 门槛仍需从 X-T4 固件/DAT/RAM 另行定位。

## 许可与来源

派生自 GPL-2.0-only 的 `fuji-xp4-face`（见 `LICENSE`、`UPSTREAM.md`）和 GPL-2.0-only 的 `gfx100s-firmware`（SD 日志器源码）。致谢与参考仓库列表见根目录 [README.md](README.md)。X-T4 移植改动：2026-12-28。
