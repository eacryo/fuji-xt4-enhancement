# X-T4 2.12 AF/眼搜索移植（SD 冷启动实验版）

本项目基于 `xlxsui/fuji-xp4-face`，将 XP4 人脸/人眼对焦增强移植到 **FUJIFILM X-T4 v2.12**。固件通过 **SD 卡冷启动**加载到 RAM，不写机内闪存；关机后重新从原厂固件启动。详细地址/钩子分析见 [PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md) 和 [M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)；模拟器复现见 [EMULATOR.md](docs/xt4/EMULATOR.md)。

> **当前状态（2026-12-29）**
>
> - **真机已验证**：SD 卡冷启动（Fn1 + 后拨轮）多次成功进入拍摄界面；AF/眼搜索钩子、日志写卡、眼模型日志和空候选补救已在真实 X-T4 2.12 上运行。
> - **v2 真机结果**：全量 v2（X-T4 本地第四窗状态）在真机上于第 26 个 AF accept 后卡死，镜头无法对焦；v2 包已移除，根因高度怀疑是 `try_fourth` 第一次真正执行后卡在内部眼搜索调用。
> - **0748 真机结果**：安全版初版在完成 92 个请求后、人脸框首次出现时卡死；根因是眼模型 ELF 仍调用旧日志入口 `0x8958A8`，而 RTOS 日志器入口为 `0x8958BC`。已用正确入口重建眼模型 ELF。
> - **2026-12-29 独立审查**：`gpt-6.3-astra` 在 `6fed2a0` 上报告 2 个 BLOCKER、6 个 HIGH、7 个 MEDIUM、2 个 LOW，结论是当时版本不建议作为安全版本发布。完整报告见 [docs/xt4/reviews/2026-12-29-gpt-6.3-astra.md](docs/xt4/reviews/2026-12-29-gpt-6.3-astra.md)。
> - **P0 修复（当前代码）**：安全 FULL 构建已彻底移除主动第四窗搜索和 5 个 GFX100S 高地址宏，只保留原厂眼结果调用 + 独立空候选补救；所有注入模块增加 `.modulemeta` 版本元数据，眼模型由 `tools/build_eye_model.py` 从当前 `logger.elf` 自动生成并校验 `.logdeps`；构建器拒绝旧版/无版本眼模型、错误日志地址和 AF/眼模型日志混配。当前安全测试包为 `xt4-2.12-af-full-log-safe-p0-experimental`。
> - **0824 真机结果**：整体可用性较高；切 AFC、半按快门连续对焦并前后平移相机时，画面出现整个缩放的抽搐。日志有大量稳定命中后的 local↔main 切换，但审查指出正常三窗反馈本身也能在 `sdk>0` 后双向切窗，日志又没有切窗原因事件，**不能把抽搐全部归因于场景重捕**。P0 安全包不含场景策略和主动第四窗，不能当作抽搐修复版；AFC 抽搐仍需后续单独验证。
> - **尚未接入**：A/C 分类表门槛调整；原厂菜单里的“开启增强对焦”运行时开关。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

`artifacts/xt4-2.12-af-full-log-safe-p0-experimental/`（及同名 `.zip`）是当前推荐的安全测试包：

- `ffboot.bin` SHA-256：`e6a7031324f98bb5cd41ee3c8cb21e7925cfc63c9634c2749695a40f43685ee7`
- `ffinit.bin` SHA-256：`b8289786157b9a7ed6b6002d8ed6eafc10b38fbda28f12d3f93946bdca77d2a6`
- ZIP SHA-256：`0a8199fe50ade4e5a434f646c62a3bd08622681f731a8aaf1c55a877684442d7`

该包只包含安全 FULL 功能（原厂眼结果 + 空候选补救），不包含主动第四窗、5 个高地址或场景重捕保护；它用于验证 P0 修复和开机/AF 稳定性，**不是 AFC 抽搐修复版**。

以下两个包是 P0 修复前版本，仍含审查指出的 BLOCKER-01 路径，**不建议继续使用**：

- `artifacts/xt4-2.12-af-full-log-safe-experimental/`（旧修正版安全包，`ffboot.bin` `7487e144...`）
- `artifacts/xt4-2.12-af-full-log-afc-stability-experimental/`（旧 AFC 稳定实验包，`ffboot.bin` `9a85f8b7...`）

全量 v2（`xt4-2.12-af-full-log-v2-experimental`）在真机上卡死，已从 `artifacts/` 移除，不应再使用。全量 v1（真机已测）保留在 `artifacts/xt4-2.12-af-full-log-experimental/`，用于行为对照。

## 当前版本能力

### AF/眼搜索增强

- 190 主链、AF 区域几何、三窗局部搜索、trust/recovery 和坐标回映。
- 快速眼重采样、36 窗缺眼补搜和缺失眼重试。
- GFX100S 眼排序模型：12 棵树、`accept=7000`、`margin=0`，只读数据在 `0x0089A000`，代码在 `0x00899000`；由 `tools/build_eye_model.py` 从 `configs/eye-ranker.json` 和当前 `logger.elf` 自动构建，不再手工改地址。
- 空候选补救：原厂候选池为空时，从原厂原始候选中选择满足 `threshold + 1/8 threshold` 余量的最高分候选，写回一个种子；事件 `0xA8`。
- 第四窗：安全 FULL 已彻底不编译主动第四窗搜索及 5 个高地址宏；原厂眼结果调用点现在由 `gfx_af3_native_eye_result` 接管，只执行原厂调用和空候选补救。主动第四窗只能在显式实验开关 `GFX_AF3_EXPERIMENTAL_FOURTH=1` 下构建，未通过真机安全验证。v2 的 X-T4 本地第四窗状态/`0xA9` 已证实会导致真机卡死，不启用。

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

`0xA5/0xA6/0xA7` 只有在第四窗真正被进入并成功写出/匹配时才会出现；P0 安全构建已不编译第四窗，日志中应为 0（P0 尚待真机验证；此前真机记录属于旧版本）。`0xA9` 是 v2 新增过的第四窗门控事件，已随 v2 代码回退移除。

### 构建与钩子

全量构建安装：

- 10 个 trampoline；
- 9 个直接 BL（init、box、timer_create、3 个 timer_cancel、eye_resample、eye_select、eye_result）；
- 1 个固定补丁（眼工作窗 40→36）。

布局（P0 安全 FULL，无 `.eye4` 段）：

- AF `.text @ 0x890000`，大小 `0x4130`；AF `.bss @ 0x04340000`，大小 `0x18f195`，在 ffboot 之外并由 `gfx_af3_native_init()` 清零；`.zerobss` 精确声明该范围；`.af3features` 在 `0x89A930`。
- 眼模型 `.text @ 0x899000`（`0x588`），`.eye_model @ 0x89A000`（`0x898`），`.modulemeta/.logdeps @ 0x89A8A0/0x89A8B0`；眼缺眼补搜 `.text @ 0x898000`，`.modulemeta @ 0x89A8C0`。
- 日志器 `.text @ 0x895000`（`0xc28`），`.zerobss @ 0x895C28`（`0x10`），首个装载段到 `0x895C38`；`.modulemeta @ 0x895C40`，外部 BSS `0x044D0000..0x044D8890`，guard 在 `0x0089C000`。
- AF 元数据 `0x89A900/0x89A910/0x89A920/0x89A930`，避开第一个 trampoline 槽 `0x894C00`。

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
- P0 修复后 `sh tools/run_checks.sh`：默认构建、安全 FULL 构建、全部 ELF 扫描、几何测试、钩子包装器测试、logger 事件环/RTOS 时间戳测试和新增负向 ABI 测试全部 PASS。
- `run_checks.sh` 还会构建真实的实验第四窗（flags `0x7`），分别验证未带 `--allow-experimental-fourth` 时被 `verify_elf.py`/`verify_xt4_hooks.py`/`verify_abi_negative.py` 拒绝、显式允许时通过；同时运行 legacy `tools/build_native.py --target arm` 编译回归和单次快照读取回归。
- 安全 FULL 的 AF 特征元数据为 `flags=0x5`（REARM + EMPTY_RESCUE），无 `.eye4` 段、无 `gfx_af3_native_fourth` 符号；`verify_elf.py` 对 5 个 GFX100S 高地址常量/分支/字面量扫描结果为 none；`verify_xt4_hooks.py` 确认 10 个 trampoline、9 个直接 BL、0 个跳过可选钩子，直接 BL 目标为 `gfx_af3_native_eye_result`。
- 眼模型由 `build_eye_model.py` 自动构建；`.text` 大小 `0x588`、`.eye_model` 大小 `0x898`，两者与真机验证过的旧眼模型逐字节一致，差异仅在新增的 `.modulemeta` 和 `.logdeps` 元数据。`.logdeps` 中的 `gfx_sd_log_init/gfx_sd_log_emit` 为当前 logger 的 `0x895010/0x8958BC`。
- 构建器负向测试确认拒绝：旧版无 `.modulemeta` 眼模型、旧眼模型日志地址 `0x8958A8`、日志眼模型缺 logger、日志眼模型配无日志 AF、AF 无 `.af3features`、安全 AF 夹带 `.eye4`/第四窗符号等错误组合。
- P0 安全包构建成功并打包：`ffboot.bin` SHA-256 `e6a7031324f98bb5cd41ee3c8cb21e7925cfc63c9634c2749695a40f43685ee7`，`ffinit.bin` SHA-256 `b8289786157b9a7ed6b6002d8ed6eafc10b38fbda28f12d3f93946bdca77d2a6`。
- P0 安全镜像在模拟器中启动到拍摄界面，无 failure；执行人脸检测 + S1 动作后日志环只有 AF `0xA0/0xA2/0xA1` 事件，未出现 `0xA5–0xA7/0xA9`（旧 v1 镜像在同样模拟器高地址为 0 时会产生 `0xA5`），说明主动第四窗路径已从安全构建移除。
- v2 的 Unicorn 定向测试曾验证 `gfx_af3_native_fourth` 能发出 `0xA9/0xA5`（stage=3），但这只证明逻辑可执行，不代表真机安全；该路径已被回退。

### 0824 真机日志（AFC 平移时缩放抽搐）

- 共 16,804 条事件，序列连续；5,277 个完成请求里 SDK 命中 1,956 次（37.1%）。
- 事件类型：`0xA0` 5,330、`0xA2` 5,317、`0xA1` 5,277、`0xAA` 733、`0xAB` 143、`0xA8` 2；没有 `0xA5–0xA7` 或 `0xA9`（第四窗本地状态未启用）。
- 143 次眼模型改选全部是 `same` 或 `zero->new`，没有 `nonzero->diff`；眼模型没有把已有眼点改到另一个位置，因此不是这次抽搐的来源。
- 在已经连续 SDK 命中的阶段，仍有大量 `local↔main` 切换：37 次 `local→main` 和 46 次 `main→local` 发生在上一帧 `SDK>0` 之后。先前曾把全部切换归因于 `scene_plan`（换人重捕），但独立审查指出：正常三窗反馈在连续 `raw=0,sdk>0` 时也能双向切窗，日志又没有记录切窗原因，因此**抽搐根因尚未证实**，不能认定 `scene_plan` 是唯一来源。
- 取景显示本身没有被我们的代码缩放；切换检测输入窗口可能改变人脸框/眼点的稳定性，AF-C 连续对焦时镜头来回找焦可能产生对焦呼吸，表现为整个画面缩放抽搐，但这一因果链仍需同场景 A/B 验证。
- 上一轮基于场景重捕推测构建的 `xt4-2.12-af-full-log-afc-stability-experimental` 属于 P0 前版本，既未证明能消除抽搐，又保留了 BLOCKER-01 的第四窗路径，不建议继续使用。P0 安全包把场景策略和主动第四窗一起编译掉，只用于安全与回归验证；AFC 抽搐修复需要后续单独加切窗原因日志、修正三窗/探测窗状态机并做 A/B。

### 仍然需要真机确认

- P0 安全包是否恢复正常开机，镜头对焦和多场景下是否稳定；
- 安全版的真实 tick 时间戳在长时间运行和写卡后的表现；
- v2 卡死的精确位置（需要带强制 flush 的第四窗诊断版本）；
- 长时间、AF-S/AF-C 切换、低光、连拍、录像、误检、写卡卡故障等。

## 未完成

- **A/C 分类表门槛调整**：上游只在离线 Rust 检测模型 `prepare_model.py --profile ac48` 中把 A/C 组门槛减 48；X-T4 的运行期分类表地址/加载副本尚未定位，GFX 的 `0x0287xxxx` 表地址和 `0x0491xxxx` 缓冲不能直接当作 X-T4 地址写入，因此当前版本没有改动 X-T4 分类表。
- **原厂菜单开关“开启增强对焦”**：尚未实现。新增原厂菜单项需要设置注册表、菜单布局、文本/图标、设置存储和 AF 运行时旁路；当前增强逻辑是按编译时开关接入多个钩子的，简单加一个 UI 项并不等于能可靠还原原厂行为。
- **完整菜单 UI 验证**：openfugaku-tools 的 X100V 65:24 研究给出了在 XP4 SD 卡上新增原生菜单行/文本/图标/保存链的参考，但 X-T4 的菜单资源、可用性数组和设置 RAM 还没有按该流程逐层验证。
- **第四窗安全启用**：v2 的本地第四窗路径在真机卡死，当前已回退；后续需要在明确卡点、增加 flush 诊断并修复内部眼搜索调用后再单独启用。
- **AFC 抽搐与审查遗留 P1**：切窗原因日志、场景/508 探测状态机、`s->sdk` 可信判断、上下文锁覆盖、定时器句柄生命周期、输入尺寸校验、DMA cache line 清理、日志尾批/丢失统计等 HIGH/MEDIUM 问题尚未修复；在完成同场景 A/B 前，P0 安全包不能视为 AFC 抽搐修复版。

## 构建与检查

```sh
sh tools/run_checks.sh
```

默认构建输出：

- `build/af3.elf`：不含日志的默认对照。
- `build/af3-log.elf`：日志 AF 变体（调用 `gfx_sd_log_init`，trace 写入 `gfx_sd_log_emit`）。
- `build/logger.elf`：独立日志器和事件环；已启用 `GFX_SD_LOG_RTOS_CLOCK`。
- `build/eye_flow.elf`、`build/eye_window36.elf`：眼模块（基线眼模型为空，默认用于对照）。
- `build/eye_flow_model.elf`、`build/eye_flow_model_log.elf`：可复现眼排序模型 accept=7000；后者从当前 `logger.elf` 自动取日志入口并带 `.logdeps`。

全量构建：

```sh
GFX_AF3_FULL=1 OUT=/tmp/xt4-full-build sh build_arm.sh
```

安全全量构建（默认的 `GFX_AF3_FULL=1`）只定义 `GFX_AF3_REARM` 和 `GFX_AF3_EMPTY_RESCUE`，链接 `firmware/native_xp4_empty_rescue.c`；它不定义 `GFX_AF3_FOURTH` 和任何 GFX 高位地址，AF ELF 中也没有 `.eye4` 段。链接脚本为 `configs/xt4-2.12-full.ld`。

主动第四窗是显式实验开关，不参与安全构建：

```sh
GFX_AF3_EXPERIMENTAL_FOURTH=1 OUT=/tmp/xt4-fourth-build sh build_arm.sh
```

该命令会定义 `GFX_AF3_FOURTH` 和 5 个未验证高地址，并打印警告；对应的 AF 特征 flags 为 `0x7`。实验第四窗镜像的打包和验证都必须额外显式传入 `--allow-experimental-fourth`（`build_xt4_image.py`、`verify_elf.py`、`verify_xt4_hooks.py`）；默认安全检查会拒绝它。不要把实验第四窗构建当成安全版，v2 本地第四窗状态仍在 git 历史 `a9e9514` 中。

眼排序模型现在由 `build_arm.sh` 自动构建，配置在 `configs/xt4-2.12-eye-model.json`（基础模型 `configs/eye-ranker.json`，`accept=7000`、`margin=0`）。日志变体调用 `tools/build_eye_model.py --logger-elf build/logger.elf`，从同一次构建的 `logger.elf` 自动提取 `gfx_sd_log_init/gfx_sd_log_emit` 写入 `.logdeps`；旧日志地址 `0x8958A8` 不会再被手工带入。单独重建可用：

```sh
python3 tools/build_eye_model.py --logger-elf build/logger.elf --output build/eye_flow_model_log.elf
```

所有注入模块（AF、眼模型、眼缺眼补搜、logger）都带 `.modulemeta`。`build_xt4_image.py` 会逐模块校验版本、日志开关和 `.logdeps` 地址，并拒绝旧版/无版本眼模型、日志眼模型缺 logger、日志眼模型配无日志 AF 或 AF 缺 `.af3features` 等组合。

生成镜像（需要自备 X-T4-SDboot v1.0 格式的 base 对）：

```sh
python3 tools/build_xt4_image.py \
  --ffboot /path/to/base/ffboot.bin --ffinit /path/to/base/ffinit.bin \
  --elf /tmp/xt4-full-build/af3-log.elf --logger-elf /tmp/xt4-full-build/logger.elf \
  --eye-flow-elf /tmp/xt4-full-build/eye_flow_model_log.elf \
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
