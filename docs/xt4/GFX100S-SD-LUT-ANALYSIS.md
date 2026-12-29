# GFX100S-3000LUT 的 SD 卡 LUT 加载机制与 X-T4 移植评估

> 调研对象：[kevin-hoomes/GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)（当前 Exp10，GFX100S 2.13，GPL-2.0-only）。
> 本项目的对应关系：X-T4 2.12，SD 卡冷启动（X-T4-SDboot v1.0），不写机内闪存。
>
> **一句话结论：可以移植，但不是整包拷贝。** CUB 解析/重采样是纯 C、可原样复用；真正的工作量在
> X-T4 原厂文件系统接口（读/目录枚举/挂载检查）的重新映射或重写，以及 LUT 路由触发。X-T4 原厂没有
> `CUSTOM 3D LUT / LUT FOLDER / LUT FILE` 菜单，菜单要么移植 GFX 菜单框架（工作量大），要么先用
> “固定路径自动加载”的最小原型绕开。X-T4 固件里确实存在同一套 3D LUT 表与路由代码（静态核对见第 3 节）。
>
> **进展更新（2026-12-29）：** Phase 0（地址定位）与 Phase 1（无菜单、固定 `A:\LUT.CUB` 自动加载的
> 最小原型）已实现，并在 FujiMod application-start 模拟器里验证了读卡/解析/原厂 LUT 查询路径。
> 实现细节、地址表与模拟器结果见 [SD-LUT-PHASE1.md](SD-LUT-PHASE1.md)。**真机尚未验证。**

## 1. 3000LUT 项目从 SD 卡加载 LUT 的完整链路

### 1.1 不自己实现 FAT：调用原厂异步文件系统

项目没有移植 FatFs/exFAT，而是直接调用 GFX100S 2.13 原厂固件的文件系统函数
（`payload/src/pro_card_load.c` 顶部宏定义）：

| 用途 | GFX100S 2.13 地址 | 调用形式 |
|---|---:|---|
| 挂载状态 | `0x012B2664` | `FS_MOUNTED(drive)`，返回 4 表示已挂载 |
| 打开 | `0x012B30B4` | `FS_OPEN(callback, path, mode)`，**异步**；立即返回句柄（0=无空闲句柄） |
| 读 | `0x012B3190` | `FS_READ(callback, file, len, buf)`，异步 |
| 关闭 | `0x012B3320` | `FS_CLOSE(callback, file, 0, 0)`，异步 |
| seek | `0x012B33D8` | `FS_SEEK(callback, file, offset64, 0)`，异步 |
| 找第一个 | `0x012B36E0` | `FS_FIND_FIRST(drive, callback, entry_buf, "A:\\LT1", "*.CUB")` |
| 找下一个 | `0x012B373C` | `FS_FIND_NEXT(drive, callback, entry_buf)` |
| 消息发送/接收 | `0x012B6C9C` / `0x012B6EE8` | 给任务 146 的队列 |

要点：

- 盘符为 `A:`、`B:`（两张卡），路径形如 `A:\LT1\NAME.CUB`；先 A 后 B，**第一张有合格文件的卡生效**。
- 每次调用前都做 `ready(drive) = FS_MOUNTED(drive)==4 && pro_sd_mapped(drive)` 检查。注释明确说明原厂
  在卡不在时可能挂死或跳到非法地址，所以不能只信一次挂载结果。`pro_sd_mapped()` 读原厂驱动槽位表
  `0x019D6F9C`/`0x019D7270`（`pro_sd_ready.h`），同样需要映射到 X-T4。
- 原厂只管 8.3 文件名风格；目录枚举时 `entry[0x30] & 0x10` 判断“文件夹”并跳过；文件名取目录项
  的叶名（去掉路径前缀）。叶名规则：非空、不以 `._` 开头、ASCII 0x20–0x7E、不含 `\ / :`、
  含扩展名最长 47 字符；扩展名大小写不敏感必须是 `.cub`；同目录内大小写不敏感去重；按
  **不区分大小写的字典序**插入排序；每目录最多 64 个、最多扫 128 个目录项。

### 1.2 运行在“原厂空闲任务”上的异步状态机

- 借用原厂每次启动都会创建、但从不派活的任务 **146**（优先级 13、栈 3072）：把它的消息接收入口
  `0x012E4330` 处 `BL MSG_RECEIVE` 钩成 `gfx_pro_card_receive()`；每次原厂来收消息前先跑 `work()`，
  自己的唤醒消息 id 为 `0x18F7`。
- **菜单/UI 任务从不阻塞**：菜单侧把请求写进共享 `Ask`（seq/want/path/group/value）并唤醒任务 146；
  后台任务读卡、回填 `done/rc`；UI 任务在下一次原厂“取菜单值”时通过 `pro_card_apply()` 应用结果，
  再用原厂 `UI_COMMIT`（`0x0215DEBC`）提交选择、必要时 `UI_TAKE_ALL`（`0x01195BA0`）。读新文件时旧
  LUT 保持生效，只有新表完整写好后才原子发布。
- **一次只开一个文件、每个文件只开 8 KiB 窗口**：每次 `OPEN(→SEEK)→READ→CLOSE`，不长期持有句柄
  （原厂挂载后句柄会重新编号）。原因注释写得很清楚：原厂每张卡只允许 2 个打开文件，拍照存盘需要
  其中一个；所以 `CARD_TAKE/GIVE` 互斥保证“我们的文件最多占 1 个”，`CARD_FREE` 还检查原厂
  “没有拍照/存盘”（`0x0210098C`）与卡灯状态（`0x0290CF58`）。
- 超时与故障：单次应答 4 s（`IO_MS`）、单任务 60 s（`JOB_MS`）、菜单 70 s 后报 BUSY；没等到应答时
  保持 `s_io.busy`（迟到的回调仍可能写内存），若句柄可能泄漏（关闭报错/无应答）则置
  `g_pro_card_stuck` 直到重启，**不再碰卡**，把句柄让给拍照。卡被拔/换卡则立即放弃本次读取。
- 状态约束：`allowed()` 只在拍摄/菜单等状态读卡，不在回放、切回放途中、关机、片段录制中读；
  `where()` 记录拨盘/电影开关，读完发现用户已改选择就丢弃结果。
- 读取 LUT：首块 8 KiB 已经在 `s_piece`，按 2 KiB 切片喂解析器；文件大于 8 KiB 时再循环
  `read_piece(drive, total, 8192)`（每次重新 open+seek）。上限 `PRO_HWLUT_SD_MAX_CUBE_BYTES = 8 MiB`。
  `s_piece` 是 CPU 可能拿过的缓存区，读前/读后做 D-cache clean+invalidate；写完 32 KiB 目标表也做 clean，
  保证 ISP 的 DMA 看到新数据。

### 1.3 CUB 解析与重采样：流式、常量内存

实现在 `pro_hw_lut_rawconv.c` 的 `pro_cube_stream_init/feed/finish`：

- 逐字节流式扫描，行缓冲；跳过 UTF-8 BOM；支持注释/`TITLE`/`LUT_3D_SIZE` 等；遇到不认识的
  关键字、`LUT_1D_SIZE`、非 0–1 的 `DOMAIN_MIN/MAX` 或 `LUT_3D_INPUT_RANGE` 直接拒绝。
- `LUT_3D_SIZE` 必须在 **16..65**（`pro_cube_stream` 明确拒绝小于 16 或大于 65）；节点必须正好
  `dim^3` 个，少了报 TRUNCATED，多了报 OVERFLOW；单个文件 ≤ 8 MiB。
- 目标表是硬件用的 **16×16×16、每节点 12-bit RGB + 1 个保留 halfword（8 字节/节点，共 32 KiB）**，
  格式 `uint16_t[4096][4]`。解析时不存储源表，而是把每个源节点按三线性权重累加进目标 16³ 格子；
  每轴最多命中 2 个目标格（`find_axis_hits`），权重 /512，累加在 21-bit 打包整数里；`finish()` 时
  四舍五入、钳到 4095、清缓存。65³ 时大部分源节点不命中任何目标格，代码会跳过浮点解析（注释称省约 90%）。
- 双缓冲：`s_lut_a` 与 `s_lut_b`（后者放 `PRO_ROOM_BSS`），`spare_lut()` 选当前没有被发布的那个；
  写完才 `gfx_pro_hwlut_set_card_lut()`（release 原子发布指针）。相机内存里同时只有 1 个 LUT。

### 1.4 让 LUT 真正生效（GFX100S 硬件 3D LUT 路由）

- 原厂本身就是用同一套 32 KiB 3D LUT 表跑胶片模拟：`stock_get_3d_lut_count` = `0x011D5E14`、
  `stock_get_3d_lut_ptr` = `0x011D5DD0`，原厂表基址 `0x017F1C8C`、数量 `0x01811C8C`（=4），
  槽位步长 `0x8000`；`stock_film_sim_to_lut` = `0x0219907C`；`stock_lut_enabled` = `0x02199994`；
  查表/拷贝调用方在 `0x02199404`（`bypass==0` 时把 32 KiB 表拷到录制/实时取景两套目标）。
- 项目的四个钩子（`features.py` 的 `hwlut_*`）：
  - `get_count`：在原厂 4 个之外，为自定义 LUT 暴露 id 4/5；
  - `get_ptr`：当模式是 `PRO_FSIM_USER_CUBE_MODE` 时返回 `gfx_pro_hwlut_card_lut()`（卡上 LUT 指针）；
  - `film_sim_to_lut`：`CUSTOM 3D LUT` 非 OFF 时返回自定义模式 id（1=仅显示，2=照片+显示）；
  - `lut_enabled`：有表时强制开启该 stage。
- `CUSTOM 3D LUT` 菜单关掉时只换列表不加载；开机默认 `LT1` 且加载按名字排序的第一个 `.CUB`；
  菜单选择只存内存，重启回到默认。
- 卡上只有 LT1..LT64 共 64 个目录、每目录最多 64 个 `.CUB`（合计 4096 个）；扩展名 `.CUBE` 必须改成
  `.CUB`，中文/非 ASCII、`._` 前缀会被跳过/拒绝；硬件最终只用 16³ 12-bit 表，33/65 是读入时重采样。
- `RECC (0xFFF90000)` / `LiveView (0xFFF60000)` MMIO、tone 寄存器等属于该项目额外自定义胶片/色调的
  路径；只做“卡上 LUT 走原厂 32 KiB 拷贝路径”并不需要直接写这些 MMIO。

### 1.5 菜单部分

`pro_native_menus.c`（约 4000 行）在 GFX100S 菜单表里新增/改写行：`CUSTOM 3D LUT`（菜单 id 4：
0 关 / 1 仅显示 / 2 照片+显示）、`LUT FILE`（id 56，显示目录内文件名）、`LUT FOLDER`（id 57，
LT1..LT64），并调用 `pro_card_lut_scan / set_folder / use`；行状态由 `pro_card_row()` 给出
`LOADING / NO FILE / BAD FILE / BAD SIZE / BUSY / IO ERROR`，开机由 `boot_lut()` 加载 LT1 第一个文件。

## 2. 我们项目（X-T4）现状与差距

现有基础（见 `docs/xt4/PORTING-CHECKLIST.md` 7.5 与 `firmware/native_sd_diagnostic.c`）：

- 已通：SD 冷启动、AF/眼模型钩子、日志写卡（真机已验证）。
- 已映射的 X-T4 文件/任务相关接口（**同步** 包装层）：
  open `0x0127A55C`、close `0x0127A658`、write `0x0127A728`、seek `0x0127A78C`、
  卷号 `0x01279C00`、tick `0x0127EC30`、mutex get/put `0x0127E350/0x0127E3A0`、
  任务创建 `0x0004C1E0`、任务命名 `0x00058FD8`、通知 `0x00056164`、休眠 `0x0005199C`。
- Phase 0 之后已静态定位（见 SD-LUT-PHASE1.md 第 2 节）：异步 open `0x01279E40`、read `0x01279F1C`、
  close `0x01279FC4`、seek `0x0127A07C`、find_first `0x0127A384`、find_next `0x0127A3E0`、
  挂载状态 `0x01279528`、盘符→槽位 `0x018EAA2C`、槽位→驱动 `0x018EACD8`。
  仍未做：read/find 的 emulator 目录枚举用例（find entry 布局未验证）、菜单注入、`lamp/UI_FREE`
  等存图互斥状态地址。
- 注意：GFX 日志器用的同步 open（`0x012B38B8`）和 3000LUT 读取器用的异步 open（`0x012B30B4`）
  是**两个不同的包装层**。X-T4 上同步层用于现有日志器；Phase 1 LUT 模块改用上面定位的异步层。

## 3. X-T4 2.12 侧静态核对（重要结论）

方法：用本机已在 `/tmp/xt4-analysis` 解码的 X-T4 2.12 各段（`/tmp/xt4-analysis/sections/sec*.bin`，
基址见 `xmap.py`）与 GFX100S 2.13 RAM 镜像（`/tmp/xt4-analysis/gfx100s/gfx100s-2.13-ram.bin`）做
按指令字节块的精确匹配，再人工反汇编比对。**以下均为静态分析结果，未在 FujiMod 模拟器或真机验证。**

| 用途 | GFX100S 2.13 | X-T4 2.12（候选） | 依据 |
|---|---:|---:|---|
| 3D LUT 数量 getter | `0x011D5E14` | `0x0119E1AC` | 指令结构一致；`ldr` 自 `0x0172B364` |
| 3D LUT 指针 getter | `0x011D5DD0` | `0x0119E168` | 指令结构一致；表基址 `0x0171B364`、步长 `0x8000`、上限 `0x0172B364` |
| LUT 查表/拷贝调用方 | `0x02199404` | `0x0208ACF0` | 同结构：调 getter、按 `bypass` 走 32 KiB 拷贝；目标 `0x0277539C + view*0x8000`，scratch `0x0278539C` |
| LUT 启用判定 | `0x02199994` | `0x0208B288`（较可能） | 同 “参数 + helper” 形态；X-T4 读参数 `0x1fc19/0x1fc1a`（GFX 为 `0x22034/0x22035`），结构已演化，需验证 |
| 胶片模式→LUT id | `0x0219907C` | 无独立同构函数 | X-T4 把 id 选择折进 `0x0208ACF0`：参数 `0x1fc1b` + helper `0x0208A9A4`（≈GFX `0x02198F60`） |
| 原厂 LUT 表数据 | 基址 `0x017F1C8C`，数量 `0x01811C8C`=4 | 基址 `0x0171B364`，数量 `0x0172B364`：官方 2.12 静态值=2；项目用 X-T4-SDboot base 为 4 | 表内容开头同为 16³ 12-bit 恒等梯度（每节点 4 halfword），格式相同 |

另外：

- 项目当前使用的 **X-T4-SDboot base 是 xt4-212-patcher 改版**（官方 2.12 + NOSTALGIC Neg. / REALA ACE
  胶片模拟、2 小时录像、F-Log2、多画幅）：它在 LUT 代码里有自己的改动，例如 `0x0208AD14`
  被替换为跳转到 `0x01090898`（按 `ctx[0x75]` 把 LUT id 改写成 2/3），`0x0208B380` 等位置也有跳转，
  并把 LUT 数量增到 4。Phase 1 模块因此按**运行时** `0x0172B364` 取值，再增加一个自定义 id，
  对这些 base 自带胶片模拟保持“它们用自己的 LUT 2/3”，标准胶片模拟用我们的表。
- X-T4 2.12 代码里确实出现 `0xFFF90000`（RECC LUT）、`0xFFF60000`（LV LUT）、`0xFFF68B00`、
  `0xFFF68300`、`0xFFF68400`、`0xFFF86200`、`0xFFF98000` 等常量，说明同一 XP4 ISP 硬件窗口在 X-T4 固件中
  也被使用；“X-T4 没有这套硬件 LUT 路径”的担心可以排除，但**固件的 LUT 表数量可能是运行时决定的
  （静态值 2，GFX 为 4）**，需要模拟器/真机确认。
- X-T4 固件字符串里**没有** `CUSTOM 3D LUT / LUT FOLDER / LUT FILE / USER .CUBE`（只有 HDR_LUT 等）。
  即：**原厂有 3D LUT 存储和胶片模拟走表代码，但没有自定义 LUT 菜单/UI**。自定义 LUT 入口需要我们自己加。
- X-T4 的 LUT 路由代码（`0x0208ACF0` 等）与 GFX100S 2.13 结构高度一致但**并非逐字节相同**（例如 LUT 数量、
  id 选择方式、参数编号都变了），GFX 的 `film_sim_to_lut` 单函数钩子在 X-T4 没有直接对应物，需要改钩
  `0x0208ACF0` 内部的 id 计算或用其他触发方式。

## 4. 可行性、工作量与风险

| 模块 | 复用方式 | 工作量/风险 |
|---|---|---|
| `pro_cube_stream_*` 解析/重采样 | 纯 C、无 libc/浮点/动态内存，**可基本原样搬**；同 GPL-2.0-only | 低（约 600 行） |
| `pro_card_load.c` 状态机 | 逻辑可搬，但 FS API/任务/状态检查全部换成 X-T4 | 中高（约 700 行，需定位 read/find/mounted 与回调层，或改写成同步 API + 自建任务） |
| 硬件 LUT 路由（count/ptr/触发/enabled） | 地址已静态定位（第 3 节）；X-T4 的 id 选择被内联，要重设计钩点 | 中（需模拟器/真机验证 count 语义、触发条件和显示效果） |
| 菜单（LUT FOLDER/FILE/CUSTOM 3D LUT） | GFX 菜单框架 4000 行、大量 2.13 菜单钩子/表格式；X-T4 无现成行 | **高**（本项目最大不确定项；建议先不做） |
| 内存/构建 | 双 32 KiB 表 + 3 KiB 文件名表 + 8 KiB 读块 + 3 KiB 任务栈 + 解析器状态 ≈ 75 KiB BSS；项目构建器要求 `.zerobss` 元数据、无“非空可写段”，且 BSS 落点需验证 | 中 |
| 并发/安全 | 必须与现有 SD 日志器共用“同一时刻最多一个我们的文件打开”约束；原厂仅 2 句柄，存图优先 | 中 |
| 模拟器/真机验证 | 现有模拟器只验证过写卡；需要虚拟 SD 目录枚举/读文件用例；真机只能 SD 冷启动、不刷闪存 | 中 |

**结论：可行，建议分期。** 解析重采样和读取状态机是现成资产；真正的成本在 X-T4 原厂读/枚举 API 的
定位，以及“用什么触发 LUT”的取舍。不要一开始就移植 3000LUT 的整套菜单。

## 5. 建议的移植路线

**Phase 0（离线/模拟器，不改真机）— 已完成地址定位（模拟器读卡用例见 SD-LUT-PHASE1.md）**
- 从 GFX 异步函数（`0x012B2664 / 0x012B30B4 / 0x012B3190 / 0x012B33D8 / 0x012B36E0 / 0x012B373C`）
  出发，在 X-T4 2.12 镜像里按指令结构/调用点定位对应异步 FS 包装；同时确认 X-T4 的 read 函数、
  目录项结构（GFX 是 `entry[0x30]&0x10` 文件夹标记）、`FS_MOUNTED` 返回值、消息队列 API。
- 找 X-T4 的 `slots/drivers/lamp/UI_FREE` 等价物（GFX `0x019D6F9C/0x019D7270/0x0290CF58/0x0210098C`）。
- 在 FujiMod 模拟器里加一个虚拟 SD 目录 `LT1` + 小 `.cube` 的“列出+读取”用例，先只验证文件 API，
  不接 LUT。

**Phase 1（最小原型：无菜单、固定路径自动加载）— 已实现（模拟器验证，真机待验证）**
- 沿用现有日志器的自建任务方案（`task_create 0x0004C1E0` + 静态栈），低优先级；开机/AF init 后或首次进入
  拍摄画面时读固定路径（例如 `A:\LUT.CUB`，或 `A:\LT1` 下第一个 `*.CUB`），状态机与解析器直接搬
  GFX 实现；用一个 `card_busy` 与日志器互斥，绝不在存图时读。
- 钩 X-T4 `get_count 0x0119E1AC` / `get_ptr 0x0119E168` 之外，需在 `0x0208ACF0`（LUT 查表）里让
  “自定义模式”返回我们的 id / 让 id 计算返回我们新增的槽位；先用“仅显示”范围验证实时取景颜色。
- 全程只读卡；保留旧表直到新表完整；不碰机内闪存；失败回退原厂行为。
- 在模拟器确认注册/拷贝路径被走到，再上真机 SD 冷启动（Fn1 + 后拨轮），A/B 与原厂对比。

**Phase 2（可选：换 LUT 的方式）**
- 最省事：卡上放一个配置文件（如 `LUT.INI`/`LUT.TXT`），开机读一次决定目录/文件名/模式；改配置需重启。
- 若确实要机内菜单，再评估移植 `pro_native_menus.c` 的相关子集（先只做这三行），不要整包搬。

**Phase 3（可选）**：多目录列表、`STILLS + DISPLAY`（照片 RECC 路径）等，逐项验证后再开。

## 6. 许可与风险提示

- 3000LUT 仓库为 **GPL-2.0-only**，本项目同样 GPL-2.0-only，源码层面兼容；移植需保留版权/许可声明。
  其 `SD/` 下的 `ffinit.bin/ffboot.bin` 是给 GFX100S 的个人非商业测试构建，**不能**混入本项目产物，
  只参考/移植源码。
- 本项目一直坚持 SD 冷启动、不写机内闪存；任何真机测试前先在模拟器验证，失败恢复路径保持可用。
- 本文 X-T4 地址全部来自本地静态镜像核对（`/tmp/xt4-analysis`，GFX100S 2.13 RAM 对照），
  未在模拟器/真机执行；实施时每个地址都应先有模拟器证据再上真机。

## 7. 参考

- 3000LUT：`payload/src/pro_card_load.c`（728 行，文件选择/异步状态机）、`pro_card_load.h`、
  `pro_hw_lut_rawconv.c/.h`（`pro_cube_stream_*`、`gfx_pro_hwlut_*`）、`pro_sd_ready.h`、
  `payload/src/pro_native_menus.c`（LUT 菜单行）、`features.py`（`hwlut_*`、`card_loader` 钩子表）、
  `docs/LUTS.md`、`docs/ISP.md`（GFX LUT 硬件路径说明）。
- 本项目：`docs/xt4/PORTING-CHECKLIST.md` 7.5、`firmware/native_sd_diagnostic.c`、
  `docs/xt4/mappings.json`（`logging_dependencies_gfx100s_to_xt4`）。
