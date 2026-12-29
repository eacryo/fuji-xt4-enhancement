# M2 发现：X-T4 SD 启动镜像与 AF/眼搜索钩子层（2026-12-28）

状态：仅离线分析与构建；没有把任何产物放进相机或写入机内闪存。

> **2026-12-29 P0 更新**：安全 FULL 已不再定义 `GFX_AF3_FOURTH` 和 5 个 GFX100S 高地址，原厂眼结果调用点改由 `gfx_af3_native_eye_result` 接管（原厂调用 + 空候选补救）；主动第四窗只在 `GFX_AF3_EXPERIMENTAL_FOURTH=1` 实验构建中启用。所有注入模块带 `.modulemeta`，眼模型由 `build_eye_model.py` 自动生成并校验 `.logdeps`。下文部分构建/钩子启用状态描述的是 P0 前版本，最新状态以 `README-XT4.md` 和 `build-report.json` 为准。

## 1. X-T4-SDboot v1.0（Kailujiang）镜像格式

检查的是公开 release 资产（本仓库不附带固件二进制）：

- `ffinit.bin`：43,112 字节（`0xA868`），SHA-256 `437e7555...098989b`
- `ffboot.bin`：70,504,448 字节（`0x433D000`），SHA-256 `9d1ef1e8...5203163`
- fastboot 版只改 `ffinit.bin` 的 `0x42C8..0x42CB`（normal 是校验 CRC 的 `BL`，fastboot 跳过）；两个版本的 `ffboot.bin` 相同。

`ffboot.bin` 是从 `0x00000000` 开始寻址的原始 RAM 镜像。X-T4 2.12 官方固件的 4 个 FFLZ 段在各自加载地址逐字节吻合：

| 段 | 加载地址 | ffboot 中匹配 |
|---|---:|---|
| sec0 | `0x01021000` | 精确匹配 |
| sec1 | `0x01E0F000` | 精确匹配 |
| sec2 | `0x03979000` | 精确匹配 |
| sec3 | `0x001E0000` | 精确匹配 |

`ffinit.bin` 的 little-endian u32 字段：

| ffinit 偏移 | v1.0 值 | 含义 |
|---:|---:|---|
| `0x4784` | `0x0433D000` | ffboot 字节长度 |
| `0x4788` | `0xA67E3D98` | ffboot 的 CRC32（与 `zlib.crc32` 一致） |
| `0x478C` | `0x04340000` | ffboot 长度按 64 KiB 对齐 |

normal loader 会校验 ffboot CRC；fastboot 版跳过该校验调用。修改 ffboot 后，使用 normal loader 必须更新 `+0x4788`。

### 1.1 离线镜像工具

- `tools/patch_ffboot.py`：低层工具，只把 ELF 的 PT_LOAD 文件段写入调用者提供的 base ffboot，并更新 `ffinit+0x4788`；会拒绝 base 头不匹配、非 ELF 和覆盖非零字节。
- `tools/build_xt4_image.py`：当前构建器。加载 AF、眼模型、眼缺眼补搜和可选 logger 模块；校验 ARM ET_EXEC、PT_LOAD 边界/地址、全局函数符号和可执行区、所有模块的 `.modulemeta` 版本/日志开关、AF `.af3features`（安全构建不得含 `.eye4`/第四窗符号）、必需钩子清单与只允许 `eye_result` 可选、base 原厂字节、stub 空槽、完整内存/BSS 区间重叠和逐模块 `.logdeps` 与当前 logger 的地址配对，并拒绝任何“文件字节非空且可写”的模块段。`ffboot` 外的 BSS 只允许带 `.zerobss` 元数据的模块，且元数据必须精确匹配该 BSS 范围（模块负责初始化清零）。然后安装功能钩子、更新 CRC，并写出 `ffboot.bin`、`ffinit.bin`、`rollback.json`、`build-report.json`。`--force` 只允许覆盖模块放置范围内的非零字节，不能绕过钩子站点/槽位检查；输出路径不允许别名覆盖输入，且输出目录必须尚不存在；先在临时目录写完再整体改名发布。
- `tools/verify_xt4_hooks.py`：合成 stock 镜像自检：验证每个 trampoline/直接 `BL`/固定补丁的编码和原指令；用 Unicorn 执行每个 trampoline 包装器、重定位后的尾部到返回地址，并核验原厂 `BL` 目的地在移动后仍被到达。还测试清单/日志依赖/混合段负例。对无日志和日志变体都运行。
- `tools/verify_sd_logger.py`：Unicorn 日志事件环烟测（单事件发布 + 并发忙时丢弃/计数；生产者和消费者共用原子槽位锁）；不运行任务创建或 SD 文件 I/O。

### 1.2 模块落点与 BSS（模拟器验证后已迁移）

- AF 模块 `.text @ 0x890000`，大小 `0x3e5c`；功能 trampoline 槽位在 `0x894C00..0x894E80`。
- 眼缺失重试函数 `gfx_native_eye_missing_retry @ 0x898000`（大小 `0x1aa`），其 hook stub 在 `0x898400`（0x80 槽位）。
- 眼重采样/选择模块 `gfx_eye_resample @ 0x899000`（大小 `0x65c`，`gfx_eye_select` 实际地址 `0x899364`）。
- AF `.bss @ 0x004340000..0x044CF195`（`0x18f195` 字节），在 ffboot 之外；`gfx_af3_native_init()` 入口首先清零整段，`.zerobss` 元数据声明同一范围。
- 眼模块 `.bss @ 0x0089B000..0x0089B898`（`0x898` 字节），在 ffboot 内；`0x89A000..0x8A0000` 在模拟器 40 秒运行中保持为零。
- 默认 AF ELF 的 `.modulemeta @ 0x893E5C`（`0x10` 字节）声明日志关闭，`.zerobss @ 0x893E6C`；日志 AF ELF 的 `.modulemeta @ 0x893F6C`（`0x10` 字节）声明日志开启，`.logdeps @ 0x893F7C`（`0x10` 字节）保存日志入口地址和 magic/version，`.zerobss @ 0x893F8C`。
- 可选日志器（历史 P0 前布局）：`gfx_sd_log_init @ 0x895010`、`gfx_sd_log_emit @ 0x8958A8`（**已废弃**；当前 P0 RTOS 日志器的 emit 为 `0x8958BC`），`.text @ 0x895000`（`0xbb0` 字节）；外部 `.bss @ 0x0044D0000..0x044D8890`（`0x8890` 字节），`.bss.guard @ 0x0089C000..0x0089C008`（`started`/`active`）。没有可写 `.data`：路径模板只读，运行期路径缓冲在 BSS 并由 `gfx_sd_log_init()` 复制；初始化先清外部 BSS。

**模拟器发现的落点冲突（2026-12-28）**：原 AF BSS `0x00B00000..0x00C8F195`、眼 BSS `0x00C90000` 和日志 BSS `0x00C91000` 在 FujiMod X-T4 2.12 模拟器的应用启动运行中全部被原厂运行期数据覆盖。原厂基线与未修复补丁运行在同一时刻的 `0x00B00000..0x00C8F195` 逐字节相同，其中 1,602,631/1,634,709 字节非零；眼/日志 BSS 区域为 `0xFF` 填充。openfugaku `catalog/recovery/recipes.generated.json` 的 X-T4 `plan.bss` 也列出 kernel0 `0x5B0C0..0x834C0`、module3 `0xE44460..0xE82DA0`、module4 `0xF44460..0xF82DA0`、section5 `0x17349F8..0x1E0E3F8`、section6 `0x270F000..0x3979000`。因此镜像内所有零间隙都不能仅凭“基镜像为 0”或静态无引用当成空闲区。

新位置依据的是模拟器原厂运行内存图：`0x433D000..0x45E0000` 在 8、20、40 个 guest 秒的原厂基线运行中保持全零；`0x89A000..0x8A0000` 同样保持为零。由于 loader 不自动清零 ffboot 之外的 RAM，AF 和日志模块显式清零。`0x4340000` 之后是否在所有相机模式/更长时间下都空闲仍是待硬体验证的风险。

## 2. GFX100S v34 钩子层与 GFX 2.12 基线更正

最终 GFX100S v34 发行镜像使用 **GFX100S 2.12 应用层**（配合 2.13 启动区）。因此功能钩子站点必须从 GFX100S 2.12 stock（`GXUP0004-212.DAT`，SHA-256 `d3919849a5615fb349715c4f0570673eaa8b502d270cb24eabdaf1d9155da58b`）重新映射，不能使用此前基于 2.13 的地址。

此前的 `eye.json` 诊断钩子表和部分功能钩子表基于 GFX2.13，已从 `docs/xt4/mappings.json` 移除；旧的 GFX2.13 站点和 X-T4 目标地址作废。实际 v34 中 3 个眼搜索逻辑补丁位于 GFX2.12 的 `0x025A779C`、`0x025A7858`、`0x025A796C`（不是 2.13 的 `0x025A78C0/...`）。`eye.json` 中其余事件/日志包装器属于诊断层，本实验版未安装；默认 `af3.elf` 的 `GFX_AF3_LOG_EMIT` 仍关闭，但新增了可选 `af3-log.elf` 日志变体。

### 2.1 Trampoline 钩子（GFX2.12 stock → X-T4）

每个站点用 8 字节 `ldr pc,[pc,#-4]` + 字面量跳到 X-T4 stub。stub 保存 r0-r12/lr 和 APSR，调用目标，恢复状态，执行被覆盖的两条原厂指令，再跳回站点 `+8`。stub 的目标符号地址从**本次 X-T4 构建的 ELF** 解析，原指令字节取自 base ffboot；其中 filter/accept/prepare 的相对 `BL` 会按**原指令地址**解出目的地址并在 stub 新地址重新编码（不能原样复制相对立即数）。其他未支持的 PC 相对指令会被构建器拒绝。

| 钩子 | GFX2.12 stock | X-T4 stock | X-T4 stub | 目标符号 | 参数/模板 |
|---|---:|---:|---:|---|---|
| phase | `0x025A9D54` | `0x024CAE1C` | `0x00894CC0` | `gfx_af3_native_phase` | - |
| observe | `0x025B3B1C` | `0x024D467C` | `0x00894DC0` | `gfx_af3_native_observe` | - |
| filter | `0x025B3CFC` | `0x024D485C` | `0x00894C00` | `gfx_af3_native_filter` | `r7→r0` |
| map_eye_descriptor | `0x025B3D64` | `0x024D48C4` | `0x00894E00` | `gfx_af3_native_map_eye_descriptor` | `r4→r0` |
| map_face | `0x025B3F1C` | `0x024D4A7C` | `0x00894D40` | `gfx_af3_native_map_face` | `r4→r0` |
| cancelled | `0x025B48AC` | `0x024D540C` | `0x00894D80` | `gfx_af3_native_cancelled` | - |
| complete | `0x025B4C14` | `0x024D5774` | `0x00894D00` | `gfx_af3_native_complete` | - |
| accept | `0x025B4F48` | `0x024D5AB0` | `0x00894C40` | `gfx_af3_native_accept` | `r5→r0` |
| prepare | `0x025B4FC8` | `0x024D5B30` | `0x00894C80` | `gfx_af3_native_prepare` | `r4→r0` |
| eye_missing_retry | `0x025A7A10` | `0x024C8AD8` | `0x00898400` | `gfx_native_eye_missing_retry` | 6 参数自定义模板 |

`eye_missing_retry` 的 stub 与 GFX v34 一致：保存现场后把 `r6/r8/r5/r7/r4` 和保存的原 `r3` 组装成 6 个参数调用，再恢复现场执行原指令。

### 2.2 直接 `BL` 钩子（不是 trampoline）

这些站点把原厂函数调用直接改成对模块函数的 `BL`：

| 钩子 | GFX2.12 stock | X-T4 stock | 目标符号 | 说明 |
|---|---:|---:|---|---|
| init | `0x025B4D64` | `0x024D58C4` | `gfx_af3_native_init` | `init` 内部再调用被替换的原厂 init `0x024CB33C` |
| box | `0x025B0604` | `0x024D19BC` | `gfx_af3_native_box` | |
| timer_create | `0x025B4C88` | `0x024D57E8` | `gfx_af3_native_timer_create` | |
| timer_cancel_a | `0x025B4850` | `0x024D53B0` | `gfx_af3_native_timer_cancel` | |
| timer_cancel_b | `0x025B4910` | `0x024D5470` | `gfx_af3_native_timer_cancel` | |
| timer_cancel_c | `0x025B4CB4` | `0x024D5814` | `gfx_af3_native_timer_cancel` | |
| eye_resample | `0x025A779C` | `0x024C8864` | `gfx_eye_resample` | |
| eye_select | `0x025A7858` | `0x024C8920` | `gfx_eye_select` | 眼排序模型 accept=7000 |
| eye_result（可选） | `0x025B4AE4` | `0x024D5644` | `gfx_af3_native_eye_result` | 默认构建跳过；安全 FULL 安装原厂眼结果 + 空候选补救；主动第四窗仅实验开关 |

### 2.3 固定字节补丁

| 名称 | GFX2.12 stock | X-T4 stock | 修改 |
|---|---:|---:|---|
| eye_window_count | `0x025A796C` | `0x024C8A34` | `mov r3,#0x28` → `mov r3,#0x24`（40→36 个工作窗） |

眼搜索相关状态：`gfx_eye_resample`、`gfx_eye_select`、36 窗 + 缺眼重试已安装；`gfx_eye_rank_model` 当前是零初始化的空模型（`gfx_eye_select` 因此退化为调用原厂选择逻辑），X-T4 的模型/阈值尚未标定。

### 2.4 可选 SD 日志变体

- `build_arm.sh` 默认仍生成无日志 `af3.elf`；另生成 `af3-log.elf`（`GFX_AF3_SD_LOG`，init 末尾调用 `gfx_sd_log_init`，`trace()` 指向 `gfx_sd_log_emit`）和独立 `logger.elf`。
- 日志器放置（历史 P0 前布局，当前 P0 增加了 `.modulemeta`，且 emit 为 `0x8958BC`）：`.text @ 0x895000`（`0xbb0`）、外部 `.bss @ 0x0044D0000..0x044D8890`（`0x8890`）、镜像内 `.bss.guard @ 0x0089C000`（8 字节）。没有可写 `.data`；`gfx_sdlog_path` 位于 BSS，`gfx_sd_log_init()` 先清外部 BSS 再从只读模板复制路径。默认和日志 AF ELF 都含 `.modulemeta`（magic `MDOM`、版本 1、日志开关/接口版本）；日志 AF 的 `.logdeps` 再记录所需日志入口地址。构建器会拒绝缺少元数据的旧 ELF、缺少日志器、日志器地址不匹配或默认无日志 AF 误带日志器。
- 日志事件环发布已用 Unicorn 验证：写入 `sequence/event/a/b/c/d` 正确，`next` 递增，`wake_pending` 保持；并发忙时丢弃会递增计数且不修改 ring。生产者和消费者通过同一原子槽位锁串行访问槽位，避免消费者复制期间被绕环生产者覆盖。**模拟器应用启动**中任务创建返回 `0`，`gfx_sdlog_active=1`，虚拟卡上出现 `AF000001.LOG`（1024 字节，FAT32 目录项大小字段也为 1024），文件内容含会话头和一条 `AFD4` 事件。
- 未映射的 `GFX_AF3_REQUEST_ID` 不读取任何高地址，日志中记录为 `0`；`GFX_AF3_DATA_ADDRESS` 记录 `0x04340000`。
- 日志镜像独立校验：所有 ffboot 改动都在声明的模块/钩子/stub/日志范围内，`ffinit` 只有 CRC 字段变化；详见 `docs/xt4/evidence/m2-logging-image.txt`。
- 构建器现在只允许带匹配 `.zerobss` 元数据的自清零 BSS 落在 ffboot 外；仍拒绝无元数据的外部 BSS、混合 PT_LOAD 的未检查尾部、模块/钩子/stub 重叠、输出路径别名输入、已存在的输出目录以及缺失必需钩子的清单；输出先在临时目录生成，成功后整体改名发布。低层 `patch_ffboot.py` 也检查混合段零尾零值/重叠并拒绝已存在的输出目录。

## 3. 当前离线验证

`sh tools/run_checks.sh`（LLVM ARM 链接 + Capstone/Unicorn）当前结果：

- module 构建通过；
- `verify_elf.py`：PASS（在已扫描的 `movw/movt` 常量、PC 相对字面量、所有条件/无条件直接分支目标及跳过数据中的 32 位字中未发现旧 GFX 地址；分别报告成功解码、跳过数据和尾部残余字节；不是对所有字节的绝对证明）；
- `emulate_geometry.py`：PASS（几何描述符与 `area` 输出一致）；
- `verify_xt4_hooks.py`：默认变体安装 10 个 trampoline、8 个直接 `BL`、1 个固定补丁（可选 `eye_result` 跳过）；安全 FULL 变体安装 10 个 trampoline、9 个直接 `BL`、1 个固定补丁。10 个 trampoline 包装器的 Unicorn 参数/寄存器/APSR 恢复、重定位尾部到 continuation、原厂 `BL` 目的地到达测试全部 PASS；并含清单、`.modulemeta`/`.logdeps`、旧眼模型、错误日志地址和安全特征负例。
- `verify_elf.py` 还检查 `eye_flow.elf`、`eye_window36.elf`、`logger.elf`，均 PASS（扫描范围同上）。
- `verify_sd_logger.py`：RAM 事件环发布 + 忙时丢弃测试 PASS（生产者/消费者槽位锁）；脚本本身不运行任务创建和 SD 文件 I/O。

用 Kailujiang v1.0 base 生成的无日志和日志实验镜像在最新构建中的身份分别记录在 `docs/xt4/evidence/m2-hooks-image.txt` 和 `docs/xt4/evidence/m2-logging-image.txt`；构建器同时写出 `rollback.json` 和 `build-report.json`（rollback 逐字节还原已独立验证）。**FujiMod 模拟器应用启动验证**记录在 `docs/xt4/evidence/m2-emulator.txt`：无日志版和日志版均启动到拍摄界面；无日志版 AF 初始化的 39 个非零字节在 12 秒和 40 秒转储中完全相同；日志版已创建并写入虚拟 SD 文件。仍不是完整 ROM SD 冷启动或真机验证，产物不能放进相机。

## 4. 距离“可用固件包”还缺什么

1. **剩余运行时验证**：模拟器已确认代码区在 40 秒内未被覆盖、AF 初始化只执行一次且初始化状态保持、日志任务可写虚拟卡；仍需在真机上确认新的 `0x04340000`/`0x044D0000` BSS 不被堆/DMA/缓存占用，并在支持 X-T4 输入/对焦操作的模拟器或真机上触发 phase/observe/filter/accept、眼重采样/选择等实际 AF 调度、取消、超时和连拍路径。
2. **检测模型/阈值/YYUV 标定**：fuji-xp4-face 的检测复刻和阈值来自 GFX100S；X-T4 需要用自己的固件提取模型、标定输入尺寸/YYUV 布局/阈值；`gfx_eye_rank_model` 当前为空。
3. **第四窗与诊断包装器**：`GFX_AF3_FOURTH` 关闭（依赖的高地址环/请求状态未验证）；`eye.json` 诊断/事件包装器未接入。可选 SD 日志变体已链接并在模拟器 init 中启动，任务 ID 201、任务创建、写卡任务和文件 API 已运行；真实硬件和 `gfx_sd_log_heap()` 仍未验证。
4. **硬件测试边界**：只允许 SD 卡冷启动（`Fn1 + 后拨轮`）测试；绝不刷机内闪存。任何失败先拔电池、拔卡恢复原厂；在完成完整 ROM SD 冷启动和更充分模拟器/可恢复验证之前不要上真机。

## 5. 证据与机器可读文件

- `docs/xt4/mappings.json`：函数/数据/钩子的机器可读映射（已按 GFX2.12 钩子基线更正）。
- `configs/xt4-2.12-hooks.json`：构建器使用的完整钩子清单、原厂字节和参数。
- `docs/xt4/evidence/m2-ffboot-patch.txt`：早期 `patch_ffboot.py` 离线测试。
- `docs/xt4/evidence/m2-hooks-image.txt`：当前构建器 + 三个模块 + 全部钩子的离线测试记录和输出身份。
- `docs/xt4/evidence/m2-logging-image.txt`：可选日志变体构建、日志器放置、差异范围核对和输出身份。
- `docs/xt4/evidence/m2-checks.log`：`run_checks.sh` 的当前输出。
- `docs/xt4/evidence/m2-bss-placement.txt`：迁移后的 BSS 落点、模拟器内存冲突/未占用证据和静态扫描摘要。
- `docs/xt4/evidence/m2-emulator.txt`：FujiMod 模拟器的 X-T4 2.12 应用启动运行：原 BSS 覆盖证据、迁移后 40 秒状态保持、日志任务与虚拟 SD 文件内容。
- `docs/xt4/evidence/review-fixes.txt`：独立 Codex 审查发现（含 BLOCKER）及对应修复和负例验证摘要。
- `docs/xt4/XT3-LESSONS.md` 与 `docs/xt4/evidence/xt3-lessons.txt`：X-T3 移植笔记中可借鉴的风险/方法、已落实修正（日志器去 `.data`、`rollback.json`、可写初始化段拒绝）以及仍需运行期验证的项。
