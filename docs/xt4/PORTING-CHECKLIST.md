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

## 6. 代码钩子点映射（GFX100S eye 模块 → X-T4）

GFX100S 的 eye 模块（`assets/modules/eye.json`）在这些地址写跳板/补丁。对应 X-T4 地址：

| GFX100S | X-T4 | 备注 |
|---:|---:|---|
| 0x012019EC | 0x011CA3BC | app 区 |
| 0x0254A600 | 0x02460F44 | fdet 区，trampoline 8B |
| 0x025A1754 | 0x024C26F8 | |
| 0x025A180C | 0x024C27B0 | |
| 0x025A202C | 0x024C2FD0 | 经对齐调用点确认 |
| 0x025A78C0 | 0x024C8864 | 3 字节补丁 |
| 0x025A797C | 0x024C8920 | 3 字节补丁 |
| 0x025A7A4C | 0x024C89F0 | 同时是函数入口 |
| 0x025A7A90 | 0x024C8A34 | 1 字节补丁 |
| 0x025A7B34 | 0x024C8AD8 | |
| 0x025A7B98 | 0x024C8B3C | |
| 0x025A7C90 | 0x024C8C34 | |
| 0x025A8C30 | 0x024C9BD4 | |
| 0x025A8E3C | 0x024C9DE0 | |
| 0x025A8E94 | 0x024C9E38 | |
| 0x025A9098 | 0x024CA03C | |
| 0x025A9E54 | 0x024CADF8 | |
| 0x025A9F0C | 0x024CAEB0 | |
| 0x025A9F7C | 0x024CAF20 | |
| 0x025AB959 | 0x024CC8ED | GFX 侧函数起点 0x25AB958，首字节 0x04 已匹配，记录从 +1 写 7 字节；X-T4 函数起点 0x24CC8EC，同样从 +1 写 |
| 0x025B3CA4 | 0x024D46E4 | |
| 0x025B3DC0 | 0x024D4800 | |
| 0x025B4594 | 0x024D4FD4 | |
| 0x025B4E8C | 0x024D58CC | 注意 X-T4 改写 `mov r5,#1; strb r5,[r4,#0xd]`，GFX 是 r3；跳板返回代码不能照搬寄存器 |
| 0x025B5004 | 0x024D5A4C | |
| 0x025B5060 | 0x024D5AA8 | |
| 0x025B5118 | 0x024D5B60 | |

> **M2 更正/补充：** 上表来自 GFX100S `eye.json` 的 26 个 site。进一步分析（见 `docs/xt4/M2-FINDINGS.md`）表明其中 **23 个 8 字节跳板是诊断/日志包装器**（跳到 0x896xxx/0x897xxx 的事件桩，再调用 0x88AFE0 事件分发器），不是 AF 逻辑钩子；只有 3 个小补丁是眼搜索逻辑（`0x025A78C0` BL→`gfx_eye_resample`、`0x025A797C` BL→`gfx_eye_select`、`0x025A7A90` 把窗口数 0x28 改为 0x24）。真正的功能钩子（调用 `gfx_af3_native_*`、执行被覆盖的原指令并返回）位于 GFX100S 的 v25 `baseline-edits.json.gz` 和 v34 `layout.json` edits 中（桩在 0x894xxx 一带），尚未移植到 X-T4。所以上表的 26 个映射只覆盖完整钩子层的一部分。

未被映射的 GFX 记录 `0x04905000`（24 B，写入 `"C:\\AF000001.LOG"`）是 GFX 扩展自己的日志路径缓冲，不是函数钩子；X-T4 需要另行处理（或第一版关闭 SD 日志）。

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

**降低风险的策略**：第一版先关闭 `GFX_AF3_FOURTH`（第四窗需要 EYE_RING/CURSOR/BEGIN/END 和 REQUEST_ID）并把 `GFX_AF3_LOG_EMIT` 做成空桩/替换为 X-T4 自己的日志；这样核心的 AF 三窗补搜、眼搜索提速/缺眼补搜不依赖这些高地址。第四窗与日志等功能等验证后再加。`GFX_AF3_DATA_ADDRESS`（`0x04930000`）只是 GFX 构建时给 `.bss` 选的位置，也要为 X-T4 重新选并确认空闲（GFX 用了 2 MB）。

### 7.2 注入代码与数据落点

GFX 扩展的布局是 `.text` @ `0x890000`、`.eye4` @ `0x897200`、`.bss` @ `0x4930000`。这些是 GFX 构建者的选择，不是原厂地址，不能默认 X-T4 可用。X-T4 的等价代码/数据落点需在模拟器（Fujimod 的 X-T4 模拟支持仍在进行）或通过内存图确认。`0x890000..0x8E0000` 和 `0x4930000..` 在 X-T4 静态镜像中没有直接引用，但运行期是否被堆/缓存/DSP 占用未知。

### 7.3 构建与打包链路

- `xt4-212-patcher` 只有固定成品 delta，不提供通用“改代码 → 重压缩 FFLZ → 7 段校验 → 生成镜像”的工具；需要基于 `gfx100s-firmware` 的 `gfx_sd` 思路为 X-T4 编写构建器/重压缩器，或取得上游的 X-T4 构建工具。
- `X-T4-SDboot` 只有 README + 发行包，没有构建源码；A 方案是联系作者/上游取得 SD 打包工具；B 方案是从 `xt4-212-patcher` 的镜像出发先做刷机实验（风险高，不推荐）、或自己补 SD cold boot 布局。
- 26 个钩子点的原指令、跳板、返回代码都要按 X-T4 重新生成；目前只确认了地址和钩子类型，尚未生成补丁字节。

M2 补充：已分析 X-T4-SDboot v1.0 的 `ffinit.bin`/`ffboot.bin`。`ffboot.bin`（70,504,448 B）是从地址 0 开始的原始 RAM 镜像，四个 X-T4 2.12 解码段在各自加载地址逐字节吻合；`ffinit.bin` 的 `+0x4784/+0x4788/+0x478C` 分别存 ffboot 长度、CRC32 和 64 KiB 对齐跨度（normal 版会校验 CRC，fastboot 版跳过校验调用）。`tools/patch_ffboot.py` 可把 ELF 的 PT_LOAD 内容写入用户提供的 ffboot 并重算 ffinit CRC；但当前模块 `.bss`（0x4930000..0x4ABF195）**在 ffboot 镜像范围（0..0x433D000）之外**，loader 不会清零它，仍是未解决的风险。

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

X-T4 原厂固件自身也含有日志设施线索：ThreadX 内核段带 `syslog Ver 2.3`，sec0/sec1 里有 `XLOG_LOG_WRITE_START/COMPLETE`、`BLOG_WRITE_CARD`、`BLOG_SMALL_WRITE_CARD`、`TSK_LOG`、`UI_LOG_RECORD_*`、`UILIB_SUB_SCR_CAMERA_LOG_TRANSFER` 等相机日志/传输相关字符串。但这些属于原厂内部日志系统，没有公开的接口和格式；要把我们的 AF 事件接进去需要额外逆向其 ABI 与落盘/传输流程，成本高于直接移植已开源的 SD 日志器。现有第三方 X-T4 固件也没有利用它们。

## 8. 建议的下一步（M1，仍不碰相机）

1. 复制 `fuji-xp4-face` 源码到 X-T4 分支，建立 `configs/xt4-2.12-runtime.json`（按第 4–5 节替换地址/常量/互斥量 ID；先不定义 `GFX_AF3_FOURTH`）。
2. 改写 `gfx_af3_native_area()` 的字段偏移与默认表地址；将 trace 改为空实现或 X-T4 适配版本。
3. 选择并验证 X-T4 的 `.text`/`.bss` 落点；把 26 个钩子点生成 X-T4 原字节校验与跳板计划。
4. 用 QEMU/Unicorn 或本地模拟器跑离线函数级测试（先验证地址映射后的函数调用、几何计算、眼搜索的 ARM 代码）。
5. 构建 X-T4 改版镜像，先用 SD 冷启动/双启动路径验证，不动机内 flash；确认可恢复后再做单模块真机测试。

## 9. 风险与许可提醒

- 富士官方已警告第三方改版固件可能导致照片/视频损坏、故障、永久损坏并影响保修；刷机前需准备恢复路径（SD 卡冷启动优先）。
- `fuji-xp4-face`、`gfx100s-firmware` 是 GPL-2.0-only；`xt4-212-patcher` 无 LICENSE（默认保留所有权利）；`X-T4-SDboot` 是 MIT。公开分发衍生固件/工具需分别处理许可与授权。
- 本文的映射结果来自静态分析与离线对照，**尚未在 X-T4 真机上运行**；在真机验证前不要将其当作可刷成品。

## 10. 证据文件

- `docs/xt4/mappings.json`：本清单所有地址/偏移映射的机器可读版本。
- `docs/xt4/evidence/decode.log`：X-T4 2.12 解码记录。
- `docs/xt4/evidence/alignment_report.txt`：GFX100S ↔ X-T4 反汇编对齐导出的地址/字面量/常量差异（部分）。
- `docs/xt4/evidence/map_refs_out.txt`：数据地址引用映射与交叉验证输出。
- `docs/xt4/evidence/hook_map.json`：GFX100S eye 模块钩子地址到 X-T4 的自动映射结果（含 3 个未自动命中的手工修正说明见正文）。
- 本地分析工作目录（临时）：`/tmp/xt4-analysis`（含解码产物、GFX100S RAM 视图和映射脚本）。

## 11. M1 离线编译结果（2026-12-28）

已完成 M1 的桌面部分（无相机参与）：

- 工作分支：本仓库的 `xt4-2.12-port` 分支（说明见根目录 `README-XT4.md`）。
- 按第 4–5 节替换了所有函数/数据/上下文范围地址、AF 几何字段偏移和互斥量 ID；第一版未定义 `GFX_AF3_FOURTH`，未定义 `GFX_AF3_LOG_EMIT`（`trace` 在无日志时是编译期空操作，不读取未验证的高地址）。
- LLVM 23.1.8 + `ld.lld` 离线编译成功。`build/af3.elf`：
  - `.text` @ `0x890000`，大小 `0x3e30`（15,920 B），入口 `gfx_af3_native_init` @ `0x891928`；
  - `.bss` @ `0x4930000`，大小 `0x18f195`（1,634,709 B）；
  - 无未定义符号；地址/尺寸在 `docs/xt4/evidence/m1-build-size.txt`。
  - 注意：`0x890000` / `0x4930000` 仍是暂定落点，尚未在 X-T4 上验证。
- `tools/verify_elf.py`：编译产物中没有残留任何 GFX100S 映射地址，新映射函数/数据地址存在 → PASS。
- `tools/emulate_geometry.py`：用 Unicorn 构造 X-T4 输入结构（`0x01AF2808`）、默认表（`0x024D6A8C`）和几何 helper 桩，执行编译后的 `gfx_af3_native_area()`；捕获的 28 字节描述符与 X-T4 字段偏移（`0x59C/0x70/0x6A/0x9F/0xAD/0x9B/0x9C/0x9D/0x9E`）逐字节一致，结果回传也正确 → PASS。日志在 `docs/xt4/evidence/m1-checks.log`。
- 眼搜索模块 `native_eye_flow.c` / `native_eye_window36.c` 也已按映射编译成 ARM 目标文件（`build/native_eye_flow.o`、`build/native_eye_window36.o`），地址检查通过。
- SD 日志器 `native_sd_diagnostic.c` 已按第 7.5 节的 X-T4 文件 API / 任务 API 映射并单独编译成 `build/native_sd_diagnostic.o`（`.text` 2,769 B、`.bss` 34,960 B）。`gfx_sd_log_heap()` 暂为空实现（X-T4 堆头与锁号未映射）。日志器尚未链接、尚未接入初始化/写卡流程。
- 一键复现：`tools/run_checks.sh`（构建 + ELF 地址检查 + 几何模拟器测试）。

M1 之后仍未完成的关键项：

1. X-T4 的 `.text`/`.bss` 安全落点（`0x890000`/`0x4930000` 仅为候选，需用模拟器或真机内存图确认）。
2. 26 个钩子点的 X-T4 跳板/被覆盖原指令/返回路径，以及 X-T4 的 FFLZ 重压缩和 SD 冷启动镜像打包工具（`xt4-212-patcher` 只有固定 delta；`X-T4-SDboot` 没有公开构建源码）。
3. 运行期高地址（EYE_RING/CURSOR/BEGIN/END、REQUEST_ID）——决定第四窗能否启用。
4. 检测模型/阈值/YYUV 输入平面按 X-T4 重新标定（当前算法参数仍继承 GFX100S 适配；`gfx100s-2.13.json` 等配置不能直接用于 X-T4）。
5. SD 日志器运行时验证：任务 ID 201 是否空闲、X-T4 的 SD 卷号/盘符、文件写/seek 返回码、写卡任务栈和事件环的 RAM 落点，以及 `gfx_sd_log_init()` 的调用点。
6. 真机验证：严格使用 SD 卡冷启动镜像，不刷写机内闪存；真机前需准备恢复卡。
