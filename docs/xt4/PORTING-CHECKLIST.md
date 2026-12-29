# X-T4 人脸/人眼搜索增强移植清单（M0 桌面分析结果）

- 分析日期：2026-12-28
- 输入固件：`/Users/ceres/Downloads/FWUP0024.DAT`
- SHA-256：`853d273b5603d3a2b93493f0ebd6a762b0b4b6bdc70317777775ae5f8ed93bc5`（与官方 X-T4 v2.12 一致）
- 对照固件：GFX100S v2.13 官方 `GXUP0004.DAT`，SHA-256 `ea997915ac5accc79699392b47909bb29506f66ec8d571e5804dd1fb0408fd12`
- 目标：评估基于 `xlxsui/fuji-xp4-face` 与 `XT4-research/xt4-212-patcher` 制作 X-T4 改版固件的可行性，并给出地址级移植映射。
- 本文只覆盖 **X-T4 人脸/人眼搜索增强**（类似 GFX100S `gfx100s-firmware` v34 的思路）。不包含动物/鸟/车模型。

## 1. 结论

**可行，而且比最初估计容易得多。** GFX100S 2.13 与 X-T4 2.12 的 fdet / 人脸眼搜索模块在这批被注入代码调用到的函数上，反汇编归一化后是**指令级一致**的（逐函数匹配数百到数千条指令，只有绝对地址、字面量和少量常量不同）。因此：

- 17 个被调用/被引用的函数全部在 X-T4 中找到对应实现；
- fdet 运行状态（BSS）布局在两组地址区间内**相对偏移完全一致**，可直接按固定差值换算；
- 27 个 GFX100S 代码钩子点全部映射到了 X-T4（见第 6 节）；
- 需要特别处理的差异已经定位：AF 几何输入结构字段偏移不同、互斥量 ID 偏移不同、X-T4 若干函数寄存器分配和常量不同。

还没解决的是工程落地部分（不是“能不能”）：运行期高地址缓冲验证、注入代码/数据在 X-T4 中的落点、输入阈值标定、X-T4 重打包/SD 启动构建、真机验证。详见第 7–8 节。

## 2. X-T4 2.12 解码与加载地址

使用 `fuji-xt4-firmware-reverse/tools/decode_any.py` 解码，4 个 FFLZ 段全部成功还原。加载地址取自 Fujimod 目录 `catalog/firmware/xt4/2.12/application-startup.generated.json`：

| 段 | 文件偏移 | 加载地址 | 解压大小 |
|---|---:|---:|---:|
| sec0（主应用） | 0x260274 | 0x01021000 | 7,420,408 |
| sec1（含 fdet 模块） | 0x5C0274 | 0x01E0F000 | 9,437,184 |
| sec2 | 0xAE0274 | 0x03979000 | 10,240,000 |
| sec3 | 0x1A00274 | 0x001E0000 | 6,446,348 |

## 3. 核心发现

1. **同源模块**：GFX100S 的 fdet/眼搜索函数（GFX100S 地址 `0x025Axxxx`–`0x025Bxxxx`，位于其 0x1F28000 区域）与 X-T4 的 sec1 内 `0x024Cxxxx`–`0x024Dxxxx` 区域，归一化指令序列完全一致。例如：
   - `0x025A1278`（sin）↔ `0x024C221C`：前 876 条指令归一化一致；
   - `0x025A5EF0`（眼候选选择）↔ `0x024C6E94`：前 2138 条一致；
   - `0x025B3C3C`（SDK 记录读取）↔ `0x024D467C`：461 条一致。
2. **状态布局一致**：fdet 的 13 段上下文/状态区（`0x028ED84F..0x03ADEEF0`）在 X-T4 中由两个固定位移映射：
   - 低段：`X-T4 = GFX - 0x1E0234`
   - 高段：`X-T4 = GFX - 0x27A250`
   每段长度和段间相对偏移逐一核对一致（例如 `0x03AB8B64..0x03AB8CBC` 间距 0x158 在 X-T4 为 `0x0383F114..0x0383F26C`，一致）。
3. **多处引用交叉验证一致**：同一个 GFX 地址在多个函数中被引用，映射出的 X-T4 地址全部相同；钩子点映射还呈现连续的固定 delta（0xDF05C / 0xDF5C0 / 0xDF5B8 等），不是偶发单点命中。
4. **X-T4 固件本身具备被注入代码修改的先例**：`nice-winter/fuji-xt4-firmware-reverse` 公开笔记记录了在 X-T4 可执行 padding 里加入 36 B / 468 B helper 并插入调用点、部分经真机测试；`XT4-research/xt4-212-patcher` 已验证改版 v2.12 可通过 SD 更新流程刷入（功能为胶片模拟/F-Log2/画幅/2 小时录像）。但这些现成改版不包含 AF 增强。

## 4. 函数地址映射（GFX100S 2.13 → X-T4 2.12）

| 用途 | GFX100S | X-T4 |
|---|---:|---:|
| 标量/相位下发接口（运行时以 `&scalar` 调用） | 0x011FF9D8 | 0x011C83A8 |
| 创建定时器（timer create） | 0x01296C04 | 0x0125C690 |
| 删除定时器（timer delete） | 0x01296E74 | 0x0125C900 |
| 互斥量获取（mutex get） | 0x012B6834 | 0x0127E350 |
| 互斥量释放（mutex put） | 0x012B6884 | 0x0127E3A0 |
| AF 区域几何换算 helper | 0x012E3F14 | 0x012AA320 |
| sin（角度表） | 0x025A1278 | 0x024C221C |
| cos（角度表） | 0x025A12EC | 0x024C2290 |
| 眼任务初始化/种子 | 0x025A3C68 | 0x024C4C0C |
| 眼候选选择 | 0x025A5EF0 | 0x024C6E94 |
| 眼局部搜索核 | 0x025A7840 | 0x024C87E4 |
| 眼/脸检测任务提交 | 0x025A7A4C | 0x024C89F0 |
| fdet 初始化 | 0x025AA398 | 0x024CB33C |
| 候选池读取 | 0x025AB9B0 | 0x024CC948 |
| SDK 转换 | 0x025B0464 | 0x024D16FC |
| SDK 记录读取 | 0x025B3C3C | 0x024D467C |
| 定时器关闭/状态收尾 | 0x025B495C | 0x024D539C |

对应 `docs/xt4/mappings.json` 里的 `functions_gfx100s_to_xt4`。

## 5. 数据地址、结构与常量

### 5.1 数据/状态地址

| GFX100S | X-T4 | 说明 |
|---:|---:|---|
| 0x01C97EB8 | 0x01AF2808 | AF/拍摄大结构基址（输入状态） |
| 0x01C982B7 | 0x01AF2C13 | 原 GFX 基址 +0x3FF 的开关标志（X-T4 基址 +0x40B） |
| 0x01C982B9 | 0x01AF2C16 | 原 GFX 基址 +0x401 的标志（X-T4 基址 +0x40E） |
| 0x025B6988 | 0x024D6A8C | 28 字节 AF 几何描述默认表（两机 7 个 u32 值完全相同：0xff, 0xff, 0xffffffff, 0x8181, 1, 1, 0） |
| 0x028ED7D0 | 0x0270E59C | 滚转角表（u16 数组） |
| 0x0290B4CC | 0x0277364C | fdet 驱动/状态结构 |
| 0x03ADB9C0 | 0x03861F70 | 眼搜索取消标志 |
| 0x03ADDFE0 | 0x03864590 | REQUEST 结构 |
| 0x03AD6DB0 | 0x0385D360 | 阶段位置（原基址 +0xA0） |
| 0x03ADEC27 | 0x038651D7 | dwell 数组（原 0x03ADE070 段内 +0xBB7） |
| 0xFFF7C33C / 0xFFF7C340 | 不变 | X-T4 在 0x011C91DC/0x011C91E8 构造同样常量 |

### 5.2 13 段上下文状态区（用于 `context_copy` 的快照/恢复）

| GFX100S 起始 | X-T4 起始 | 长度 |
|---:|---:|---:|
| 0x028ED84F | 0x0270E61B | 0x1 |
| 0x03AB8B64 | 0x0383F114 | 0x104 |
| 0x03AB8CBC | 0x0383F26C | 0x988 |
| 0x03ABA414 | 0x038409C4 | 0x10 |
| 0x03ABA4BC | 0x03840A6C | 0x1C854 |
| 0x03AD6D10 | 0x0385D2C0 | 0xB4 |
| 0x03AD7ABC | 0x0385E06C | 0x4A8 |
| 0x03AD9D84 | 0x03860334 | 0x48 |
| 0x03ADA5FC | 0x03860BAC | 0x1334 |
| 0x03ADB930 | 0x03861EE0 | 0x48 |
| 0x03ADDFC8 | 0x03864578 | 0x18 |
| 0x03ADE070 | 0x03864620 | 0x988 |
| 0x03ADEEC0 | 0x03865470 | 0x130 |

（`0x03ABA4C0` → `0x03840A70`；这些偏移内地址按相同基址差值平移。）

### 5.3 AF 几何函数的字段偏移不同（必须修改）

`fuji-xp4-face/firmware/native_xp4_af3_geometry.c` 里的 `gfx_af3_native_area()` 按 GFX100S 的字段偏移读取输入结构。X-T4 的几何函数（`0x01FCC07C`，对应 GFX `0x020D478C`）使用**不同偏移**：

| 语义 | GFX100S 偏移 | X-T4 偏移 |
|---|---:|---:|
| 某开关标志（==1 则取 1，否则取 0x70 字节） | 0x58D | 0x59C |
| 姿态/参数 0x70 | 0x70 | 0x70 |
| 字段 0x6A | 0x6A | 0x6A |
| 字段 0x92 | 0x92 | 0x9F |
| 字段 0xA1 | 0xA1 | 0xAD |
| 字段 0x8E | 0x8E | 0x9B |
| 字段 0x8F | 0x8F | 0x9C |
| 字段 0x90 | 0x90 | 0x9D |
| 字段 0x91 | 0x91 | 0x9E |

移植时 `gfx_af3_native_area` 必须在 X-T4 的 `0x01AF2808` 结构上按上表读取；否则得到错误选区。默认表地址换成 `0x024D6A8C`；几何 helper 地址换成 `0x012AA320`。X-T4 原函数默认宽高为 0x384×0x258，但注入版本仍应像 GFX 版那样把 `descriptor[0]=640`、`descriptor[1]=480`（检测图坐标系），再交给 X-T4 helper。

### 5.4 互斥量 ID 不同

对齐代码中出现的 ID 映射：`0x91→0x8C`、`0x97→0x8F`（同批还有 `0x90→0x8B`、`0x95→0x8D`、`0x96→0x8E`、`0x9A→0x94`、`0x9E→0x95`）。所以 `context_lock`/`context_unlock` 中不能继续用 0x91/0x97，需用 X-T4 对应的 0x8C/0x8F。

## 6. 代码钩子点映射（GFX100S 2.12 基线 → X-T4）

> **更正：** 最终 GFX100S v34 使用 **GFX100S 2.12 应用层 + 2.13 启动区**。此前基于 GFX2.13 `eye.json` 的站点表（包括 0x025A78C0/0x025A797C/0x025A7A90 等 GFX 站点和由它们得到的部分 X-T4 地址）已作废并从映射文件中删除。下面只列当前已实现、且经过 GFX2.12 stock 对照的功能接点。

完整的机器可读版本在 `docs/xt4/mappings.json` 的 `hook_sites_gfx100s_to_xt4`；构建器读取的字节级清单在 `configs/xt4-2.12-hooks.json`。

### 6.1 Trampoline 钩子（10 个）

| 钩子 | GFX2.12 stock | X-T4 stock | X-T4 stub | 目标 | 参数 |
|---|---:|---:|---:|---|---|
| phase | 0x025A9D54 | 0x024CAE1C | 0x00894CC0 | `gfx_af3_native_phase` | - |
| observe | 0x025B3B1C | 0x024D467C | 0x00894DC0 | `gfx_af3_native_observe` | - |
| filter | 0x025B3CFC | 0x024D485C | 0x00894C00 | `gfx_af3_native_filter` | r7→r0 |
| map_eye_descriptor | 0x025B3D64 | 0x024D48C4 | 0x00894E00 | `gfx_af3_native_map_eye_descriptor` | r4→r0 |
| map_face | 0x025B3F1C | 0x024D4A7C | 0x00894D40 | `gfx_af3_native_map_face` | r4→r0 |
| cancelled | 0x025B48AC | 0x024D540C | 0x00894D80 | `gfx_af3_native_cancelled` | - |
| complete | 0x025B4C14 | 0x024D5774 | 0x00894D00 | `gfx_af3_native_complete` | - |
| accept | 0x025B4F48 | 0x024D5AB0 | 0x00894C40 | `gfx_af3_native_accept` | r5→r0 |
| prepare | 0x025B4FC8 | 0x024D5B30 | 0x00894C80 | `gfx_af3_native_prepare` | r4→r0 |
| eye_missing_retry | 0x025A7A10 | 0x024C8AD8 | 0x00898400 | `gfx_native_eye_missing_retry` | 6 参数自定义模板 |

### 6.2 直接 `BL` 钩子（9 个，`eye_result` 可选）

| 钩子 | GFX2.12 stock | X-T4 stock | 目标 | 说明 |
|---|---:|---:|---|---|
| init | 0x025B4D64 | 0x024D58C4 | `gfx_af3_native_init` | 内部再调用原厂 init 0x024CB33C |
| box | 0x025B0604 | 0x024D19BC | `gfx_af3_native_box` | |
| timer_create | 0x025B4C88 | 0x024D57E8 | `gfx_af3_native_timer_create` | |
| timer_cancel_a | 0x025B4850 | 0x024D53B0 | `gfx_af3_native_timer_cancel` | |
| timer_cancel_b | 0x025B4910 | 0x024D5470 | `gfx_af3_native_timer_cancel` | |
| timer_cancel_c | 0x025B4CB4 | 0x024D5814 | `gfx_af3_native_timer_cancel` | |
| eye_resample | 0x025A779C | 0x024C8864 | `gfx_eye_resample` | |
| eye_select | 0x025A7858 | 0x024C8920 | `gfx_eye_select` | 使用可复现眼排序模型 accept=7000；无模型时退化到原厂选择 |
| eye_result | 0x025B4AE4 | 0x024D5644 | `gfx_af3_native_eye_result` | 安全 FULL：原厂眼结果 + 空候选补救；默认构建无符号时跳过；主动第四窗仅实验开关 |

### 6.3 固定补丁（1 个）

| 名称 | GFX2.12 stock | X-T4 stock | 修改 |
|---|---:|---:|---|
| eye_window_count | 0x025A796C | 0x024C8A34 | `mov r3,#0x28` → `mov r3,#0x24`（40→36 窗） |

`eye.json` 中其余事件/诊断包装器（0x896xxx/0x897xxx + 事件分发器 0x88AFE0）未移植；日志路径缓冲不再使用 `0x04905000`。默认 `af3.elf` 仍关闭 `GFX_AF3_LOG_EMIT`，另有可选 `af3-log.elf` 日志变体。

## 7. 尚未确定 / 下一步验证项

### 7.1 运行期高地址（不在静态镜像里，无法从本固件直接确认）

`fuji-xp4-face` 还依赖以下运行期地址（GFX100S 的“眼事件环/同步标志/日志缓冲”）。它们只在注入代码中出现，GFX100S 原厂镜像里没有直接常量引用；X-T4 是否同地址尚未证实：

- `0x0490705C` GFX_EYE_RING
- `0x04907058` GFX_EYE_CURSOR
- `0x0490F944` GFX_EYE_BEGIN
- `0x0490F948` GFX_EYE_END
- `0x0490F938` GFX_AF3_REQUEST_ID
- `0x04905000`（日志路径缓冲）

线索：GFX100S 与 X-T4 都引用了同一高地址 `0x049109E6`（GFX `0x17FA754`、X-T4 `0x1723E2C` 的 ldr 字面量），说明 XP4 的高地址共享内存布局可能一致——但这不足以证明上述 6 个地址可直接复用。

**风险策略**：安全 FULL（`GFX_AF3_FULL=1`）只定义 `GFX_AF3_REARM` 和 `GFX_AF3_EMPTY_RESCUE`，完全不编译 `GFX_AF3_FOURTH`，也不定义这 5 个高地址；AF `.af3features`、`verify_elf.py` 和构建器共同阻止安全配置夹带 `.eye4`、高地址或第四窗符号。主动第四窗只在显式 `GFX_AF3_EXPERIMENTAL_FOURTH=1` 下构建，未通过真机安全验证。`GFX_AF3_DATA_ADDRESS` 的 GFX 值不再用于 X-T4 BSS。

### 7.2 注入代码与数据落点

GFX 的 `.text @ 0x890000`、`.eye4 @ 0x897200`、`.bss @ 0x4930000` 是 GFX 构建者的选择，不能直接照搬。X-T4 模拟器验证后的落点：

- AF `.text @ 0x890000`，AF/眼搜索 trampoline 槽位 `0x894C00..0x894E80`；
- `gfx_native_eye_missing_retry @ 0x898000`，hook stub `@ 0x898400`；
- `gfx_eye_flow @ 0x899000`；
- AF `.bss @ 0x004340000..0x044CF195`（ffboot 之外，初始化显式清零，`.zerobss` 元数据声明该范围）；
- 眼模块 `.bss @ 0x0089B000..0x0089B898`（ffboot 内，基础字节为零）；
- 可选日志器 `.bss @ 0x0044D0000..0x044D8890`（ffboot 之外，`gfx_sd_log_init()` 清零），`.bss.guard @ 0x0089C000..0x0089C008`。

**模拟器结论**：原候选 `0x00B00000..0x00C8F195` 和 `0x00C90000..0x00C91000` 在 FujiMod X-T4 2.12 应用启动运行中被原厂运行期数据覆盖（原厂基线与补丁版在同一时刻的转储逐字节相同，1,602,631/1,634,709 字节非零）。openfugaku recovery recipe 的 `plan.bss` 还列出 kernel0/module3/module4/section5/section6 的 BSS；因此镜像内零间隙不能靠静态零字节判定空闲。迁移后 `0x433D000..0x45E0000` 和 `0x89A000..0x8A0000` 在原厂 40 秒运行中保持全零；补丁版 AF 初始化状态在 12 秒和 40 秒转储中保持一致（39 个非零字节，逐字节相同）。真实硬件和更多相机模式仍未验证。

### 7.3 构建与打包链路

- `xt4-212-patcher` 只有固定成品 delta；本分支已实现基于 Kailujiang v1.0 `ffinit.bin`/`ffboot.bin` 原始 RAM 镜像的离线构建链路。
- `X-T4-SDboot` 没有构建源码；当前使用其 release 的 base 对，构建器为 `tools/build_xt4_image.py`（低层工具 `tools/patch_ffboot.py`），会生成 `ffboot.bin`/`ffinit.bin` 和 `build-report.json`。
- 功能钩子已由构建器按 X-T4 原厂字节重新生成：10 个 trampoline、8 个必需直接 `BL`、1 个固定补丁；可选 `eye_result` 在 `GFX_AF3_EMPTY_RESCUE` 或 `GFX_AF3_FOURTH` 开启并存在符号时才安装。

M2 补充：`ffboot.bin`（70,504,448 B）是从地址 0 开始的原始 RAM 镜像，四个 X-T4 2.12 解码段在各自加载地址逐字节吻合；`ffinit.bin` 的 `+0x4784/+0x4788/+0x478C` 分别存 ffboot 长度、CRC32 和 64 KiB 对齐跨度（normal 版校验 CRC，fastboot 版跳过校验调用）。AF 大块 BSS 位于 ffboot 之外，loader 不清零，`gfx_af3_native_init()` 在入口先清零整段；眼模块 BSS 位于镜像内零间隙，由加载的零字节提供。`0x00B00000` 候选已被模拟器证明会被踩，不再使用。

### 7.4 参数标定

- fuji-xp4-face 的 Rust 检测复刻与阈值（`configs/gfx100s-2.13.json` 等）是从 **GFX100S 2.13 DAT 的检测模型/几何**提取的；X-T4 需要用 X-T4 自己的固件提取模型并重新标定阈值、输入尺寸、YYUV 布局与几何。
- X-T4 是否同样以 640×480 作为检测平面、YYUV 像素布局与步长是否一致，需要用 X-T4 固件/模拟器验证；即使同源代码，输入平面与标定不能默认照搬。
- 需要真机 A/B 测试：AF-S/AF-C、人脸/人眼、各 AF 区域、低光、连拍、录像、误检、耗电/发热。

### 7.5 SD 日志桥接（可行）

现有 X-T4 第三方固件（`xt4-212-patcher`、`X-T4-SDboot`）只改了胶片模拟/F-Log2/画幅/录像等功能，**没有任何 AF 日志或写卡日志代码**。带日志的是 GFX100S 的 `gfx100s-firmware`。不过 GFX100S SD 日志器所依赖的原厂接口在 X-T4 中基本都有对应实现，已初步定位：

| 用途 | GFX100S | X-T4 | 依据 |
|---|---:|---:|---|
| 文件打开 | 0x012B38B8 | 0x0127A55C | 同为 vtable +0xB0 的包装 |
| 文件关闭 | 0x012B39B4 | 0x0127A658 | 同为 vtable +0xB4 |
| 文件写入 | 0x012B3B08 | 0x0127A728 | 同为 vtable +0xBC |
| 文件 seek | 0x012B3BF0 | 0x0127A78C | 同为 vtable +0xC0 |
| 取当前卷/盘符 | 0x012B2DA8 | 0x01279C00 | 指令窗口匹配 |
| 取 tick | 0x012B7148 | 0x0127EC30 | 指令窗口匹配 |
| 互斥量 get/put | 0x012B6834 / 0x012B6884 | 0x0127E350 / 0x0127E3A0 | 与 AF 侧一致 |
| 任务创建 | 0x0004C270 | 0x0004C1E0 | raw 0x40000 区匹配 |
| 任务命名 | 0x00059578 | 0x00058FD8 | 同上 |
| 任务通知/唤醒 | 0x000561F4 | 0x00056164 | 同上 |
| 休眠/延时 | 0x00051A2C | 0x0005199C | 同上 |

因此可以走“**移植独立 SD 日志器 + 桥接 X-T4 原厂文件 API**”的路线：把 `native_sd_diagnostic.c` 的硬编码地址换成上表 X-T4 地址，`GFX_AF3_LOG_EMIT` 指向新的日志 emit 函数，`gfx_sd_log_init()` 在模块启动时调用；检测线程只写 RAM 事件环，后台 `sd-aflog` 任务负责写卡。日志格式可沿用 GFX100S，现有的日志分析工具也能继续用。

仍需注意：`GFX_LOG_TASK=201` 在 X-T4 上是否空闲、盘符/卷号返回值、文件句柄与写卡返回码、tick 来源、任务栈/事件环放在哪块 X-T4 RAM，都需要模拟器或真机验证。日志路径缓冲不再是固定的 `0x04905000`，而是我们注入模块自己的数据段地址。

**M2 后续（可选日志变体）：** `build_arm.sh` 已额外生成 `af3-log.elf` + `logger.elf`：`af3-log.elf` 在 `gfx_af3_native_init` 末尾调用 `gfx_sd_log_init()`，`trace()` 通过 `gfx_sd_log_emit` 写 RAM 事件环；默认和日志 AF ELF 的 `.modulemeta` 声明日志开关，日志版的 `.logdeps` 区声明日志入口地址，构建器要求与 `--logger-elf` 配对并拒绝旧的无元数据 ELF。`logger.elf` 放在 `0x895000`（text `0xc28`，`.zerobss` 到 `0x00895c38`，`.modulemeta @ 0x00895c40`）、`0x0044D0000..0x044D8890`（外部 BSS）和 `0x0089C000..0x0089C008`（guard）；没有可写 `.data`，日志路径缓冲在 BSS 并由 `gfx_sd_log_init()` 初始化。日志器用原子槽位锁保护生产者和消费者，忙时丢弃并计数。默认 `af3.elf` 仍无日志。Unicorn 已通过事件环发布/忙时丢弃测试；**模拟器应用启动**已实际执行任务创建（返回 0）、打开/定位/写入/关闭，并在虚拟 SD 卡生成 `AF000001.LOG`（1024 字节，含会话头 `#AFLOG,00000001,00000000,41464434,03B9ACA0` 和一条事件）；真实硬件、卡故障和 `gfx_sd_log_heap()` 仍未验证。未映射的 `GFX_AF3_REQUEST_ID` 在日志中记录为 0。

X-T4 原厂固件自身也含有日志设施线索：ThreadX 内核段带 `syslog Ver 2.3`，sec0/sec1 里有 `XLOG_LOG_WRITE_START/COMPLETE`、`BLOG_WRITE_CARD`、`BLOG_SMALL_WRITE_CARD`、`TSK_LOG`、`UI_LOG_RECORD_*`、`UILIB_SUB_SCR_CAMERA_LOG_TRANSFER` 等相机日志/传输相关字符串。但这些属于原厂内部日志系统，没有公开的接口和格式；要把我们的 AF 事件接进去需要额外逆向其 ABI 与落盘/传输流程，成本高于直接移植已开源的 SD 日志器。现有第三方 X-T4 固件也没有利用它们。

## 8. 下一步（先离线/模拟器，仍不碰机内闪存）

1. 继续用 X-T4 模拟器完成完整 ROM 复位 → `ffinit`/`ffboot` SD 冷启动链，并在支持输入/对焦动作的环境触发所有 AF/眼搜索钩子；目前只验证了应用启动路径、AF 初始化和日志任务/虚拟 SD I/O。硬件测试前仍需真机/更多模式的 BSS 安全验证。
2. 标定 X-T4 的检测模型/阈值/YYUV 布局，并训练/嵌入 `gfx_eye_rank_model`；当前眼排序模型为空，`gfx_eye_select` 只走原厂选择逻辑。
3. 可选 SD 日志变体已在模拟器验证任务创建和虚拟写卡；还需真实硬件/卡故障验证。安全构建不编译 `GFX_AF3_FOURTH`；实验开关未通过真机验证，`eye.json` 诊断包装器仍未接入。
4. 在模拟器通过后，才用可牺牲 SD 卡做冷启动测试（`Fn1 + 后拨轮`），只走 SD cold boot，不写机内 flash；做 AF-S/AF-C、人脸/人眼、低光、连拍、录像、误检、发热等对比。

## 9. 风险与许可提醒

- 富士官方已警告第三方改版固件可能导致照片/视频损坏、故障、永久损坏并影响保修；刷机前需准备恢复路径（SD 卡冷启动优先）。
- `fuji-xp4-face`、`gfx100s-firmware` 是 GPL-2.0-only；`xt4-212-patcher` 无 LICENSE（默认保留所有权利）；`X-T4-SDboot` 是 MIT。公开分发衍生固件/工具需分别处理许可与授权。
- 本文的映射结果来自静态分析、离线对照和 FujiMod X-T4 2.12 模拟器应用启动验证；完整 ROM SD 冷启动、实际 AF 搜索调度和真机仍未验证，新的 ffboot 外 BSS 也需真机确认。不要将其当作可刷成品。

## 10. 证据文件

- `docs/xt4/mappings.json`：本清单所有地址/偏移映射的机器可读版本。
- `docs/xt4/evidence/decode.log`：X-T4 2.12 解码记录。
- `docs/xt4/evidence/alignment_report.txt`：GFX100S ↔ X-T4 反汇编对齐导出的地址/字面量/常量差异（部分）。
- `configs/xt4-2.12-hooks.json`：当前已实现钩子的字节级清单。
- `docs/xt4/evidence/m2-hooks-image.txt`：当前构建器、模块和全部钩子的离线测试记录。
- `docs/xt4/evidence/m2-checks.log`：`tools/run_checks.sh` 完整输出。
- `docs/xt4/evidence/m2-bss-placement.txt`：BSS 落点、模拟器内存证据和静态扫描结果。
- `docs/xt4/evidence/m2-emulator.txt`：FujiMod 模拟器应用启动运行、AF 初始化状态保持和日志虚拟 SD 写卡证据。
- `docs/xt4/evidence/map_refs_out.txt`：数据地址引用映射与交叉验证输出。
- 本地分析工作目录（临时）：`/tmp/xt4-analysis`（含解码产物、GFX100S RAM 视图和映射脚本）。

## 11. M1 离线编译结果（2026-12-28）

已完成 M1 的桌面部分（无相机参与）：

- 工作分支：本仓库的 `xt4-2.12-port` 分支（说明见根目录 `README-XT4.md`）。
- 按第 4–5 节替换了所有函数/数据/上下文范围地址、AF 几何字段偏移和互斥量 ID；第一版未定义 `GFX_AF3_FOURTH`，未定义 `GFX_AF3_LOG_EMIT`（`trace` 在无日志时是编译期空操作，不读取未验证的高地址）。
- LLVM 23.1.8 + `ld.lld` 离线编译成功。`build/af3.elf`：
  - `.text` @ `0x890000`，大小 `0x3e30`（15,920 B），入口 `gfx_af3_native_init` @ `0x891928`；
  - `.bss` @ `0x004340000`，大小 `0x18f195`（1,634,709 B）；这是模拟器验证后迁移的位置，初始化时显式清零；
  - 无未定义符号；地址/尺寸在 `docs/xt4/evidence/m1-build-size.txt`。
  - 注意：`0x890000` 代码区已通过模拟器 40 秒原厂运行未被覆盖的检查；`0x004340000` BSS 的模拟器运行已验证，真机尚未验证。
- `tools/verify_elf.py`：编译产物中没有残留任何 GFX100S 映射地址，新映射函数/数据地址存在 → PASS。
- `tools/emulate_geometry.py`：用 Unicorn 构造 X-T4 输入结构（`0x01AF2808`）、默认表（`0x024D6A8C`）和几何 helper 桩，执行编译后的 `gfx_af3_native_area()`；捕获的 28 字节描述符与 X-T4 字段偏移（`0x59C/0x70/0x6A/0x9F/0xAD/0x9B/0x9C/0x9D/0x9E`）逐字节一致，结果回传也正确 → PASS。日志在 `docs/xt4/evidence/m1-checks.log`。
- 眼搜索模块 `native_eye_flow.c` / `native_eye_window36.c` 已按映射编译并链接（`build/eye_flow.elf @ 0x899000`、`build/eye_window36.elf @ 0x898000`），M2 已安装对应钩子。
- SD 日志器 `native_sd_diagnostic.c` 已按第 7.5 节的 X-T4 文件 API / 任务 API 映射，并链接为可选 `build/logger.elf`（`.text` 0xc28、`.bss` 0x8890；无可写 `.data`）+ `build/af3-log.elf`；默认 `af3.elf` 仍无日志。`gfx_sd_log_heap()` 暂为空实现（X-T4 堆头与锁号未映射）。Unicorn 事件环发布/忙时丢弃测试通过；模拟器应用启动已确认任务创建和虚拟 SD 写卡，真实硬件未验证。
- 一键复现：`tools/run_checks.sh`（构建 + ELF 地址检查 + 几何模拟器测试）。

M2 之后仍未完成的关键项：

1. X-T4 的 `.text`/`.bss` 运行时安全性：模拟器已验证 `0x890000` 代码区在 40 秒原厂运行中保持为零、AF 初始化状态保持、日志任务可写虚拟卡；新的 ffboot 外 BSS 仍需真机确认不被堆/DMA/缓存占用。
2. 钩子运行期验证：10 个 trampoline、8 个必需直接 `BL`、1 个固定补丁已由 `tools/build_xt4_image.py` 生成并通过 Unicorn 包装器自检；安全 FULL 另安装 `eye_result`（原始 `BL` 数 9），但尚未在真实 AF 调度路径验证；诊断包装器尚未接入，日志初始化任务和虚拟 SD 写卡已在模拟器执行，真实硬件仍未验证。
3. 运行期高地址（EYE_RING/CURSOR/BEGIN/END、REQUEST_ID）——决定第四窗能否启用。
4. 检测模型/阈值/YYUV 输入平面按 X-T4 重新标定（当前算法参数仍继承 GFX100S 适配；`gfx100s-2.13.json` 等配置不能直接用于 X-T4）。
5. SD 日志器运行时验证：任务 ID 201 是否空闲、X-T4 的 SD 卷号/盘符、文件写/seek 返回码、写卡任务栈和事件环的 RAM 落点，以及 `gfx_sd_log_init()` 的调用点。
6. 完整 SD 冷启动链：需要 X-T4 boot ROM（目录事实中的 SHA-256 `2a8b...`）或可用的 ROM 启动模拟路径，验证 ROM → `ffinit.bin` → SD → `ffboot.bin`；当前 `ffinit` 只做了 CRC/跨度静态检查。
7. 真机验证：严格使用 SD 卡冷启动镜像，不刷写机内闪存；真机前需准备恢复卡。
