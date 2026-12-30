# X-T4 Phase 1：SD 卡 LUT 自动加载（无菜单原型，已由 Phase 2a 取代）

> 2026-12-30：Phase 1 的固定根目录 `A:\LUT.CUB` 自动覆盖行为已被
> [Phase 2a](SD-LUT-PHASE2A.md) 取代：现在只有 `A:\LUT.CFG` 明确选择
> `LT1..LT64` 中的文件时才启用自定义 LUT；无配置/OFF 时原厂胶片模拟不变。
> 下面的 Phase 1 设计记录保留作历史参考。

> 状态（2026-12-29）：**已实现并在 FujiMod X-T4 2.12 application-start 模拟器中验证**了
> “读卡 → 流式解析/重采样 → 发布 32 KiB 表 → 原厂 LUT 查询拿到我们的表”的完整代码路径。
> **未在真机验证**；不要把这个包用于重要拍摄。只走 SD 冷启动，不写机内闪存。
>
> 目标文件：卡根目录固定文件 **`A:\LUT.CUB`**（`.cube` 重命名为 `.CUB`）。没有菜单：
> 文件存在就自动应用，文件不存在/不合法则保持原厂行为。

## 1. 实现内容

### 1.1 新增模块 `firmware/native_lut.c`（构建为 `build/lut.elf`）

- 占位（`configs/xt4-2.12-lut.ld`）：
  - 代码 `0x00896000..0x00897F00`（实测 `0x1C6F` 字节，即 7279 B）；
  - `.modulemeta @ 0x00897F00`、`.zerobss @ 0x00897F10`；
  - `.bss.cardlock @ 0x00897F78`（4 字节共享卡锁，ELF NOLOAD 段，构建器检查原厂零字节与重叠）；
  - `.bss.guard @ 0x00897F80..0x00897FCC`：启动锁、ready/started 标志和 16 个调试计数器；
  - 外部 BSS `0x04500000..0x0450C120`（`0xC120` = 49,440 B，含 32 KiB LUT 表、
    8 KiB 读块、8 KiB 任务栈、解析器状态），首次使用时由 `gfx_lut_ensure_started()` 清零。
- 32 KiB 目标表 `uint16_t[4096][4]`（16×16×16、12-bit RGB + 保留 halfword），与 X-T4 原厂
  3D LUT 表格式一致。
- 流式 `.cube` 解析/重采样从 GFX100S-3000LUT 的 `pro_cube_stream_*`（GPL-2.0-only）移植：
  `LUT_3D_SIZE` 16..65、单位输入域（`DOMAIN_*` 非 0–1 或 `LUT_1D_*` 会拒绝）、文件 ≤ 8 MiB、
  缺行/多行/语法错误分别返回错误码；65³ 时跳过不命中目标格的源节点。解析不分配内存。

### 1.2 读卡方式（X-T4 原厂异步 FS API）

模块不实现 FAT，也不修改原厂文件系统，使用静态定位到的 X-T4 2.12 异步接口
（详见第 2 节）：

- 读卡任务：自建 ThreadX 任务 **202 `"lut-read"`**，优先级 13，静态 8 KiB 栈；在
  第一次原厂 LUT 查询时惰性创建（`task_create 0x0004C1E0`）。初始化用一次性 CAS 锁，
  拿不到锁或已经初始化的**调用线程直接透传原厂，不等待、不挂起**；拿到锁后再检查一次
  `started`，杜绝重复清零/重复创建任务。任务创建失败时保持 ready=0，所有钩子透传原厂。
- **一次 open → 循环 read（每次 8 KiB，顺序读，不 seek）→ 一次 close**；短读不再当作
  EOF，下一次 read 继续确认；文件可以恰好 8 MiB，超过则拒绝。
- 每个异步阶段（open、每次 read、close）之前都检查 `0x018EAA2C` 盘符→槽位、
  `0x018EACD8` 槽位→驱动和原厂挂载封装 `0x01279528`（返回 4 表示已挂载，模拟器实测为 4）。
  拔卡/驱动消失会中止本次读取且不再对该句柄发任何调用（依赖下次挂载清理句柄），
  避免在失效盘/失效句柄上继续操作。
- 回调只记 `status/value` 并置完成标志；等待用 **有限时 ThreadX 休眠 `0x0004DDEC`**
  （传入 1，原厂按自己的规则换算成有限 tick 后额外加一；它不是 `0x0005199C`——后者是
  timeout 0xFFFFFFFF 的“等唤醒”，不能当 yield），并用 X-T4 100 Hz tick 做 4 s 超时。
  **任何请求超时都置 `g_lut_fs_dead`、把共享锁置为 poisoned 并放弃后续所有卡操作**
  （迟到的回调不会再被当成下一笔请求的答案）；close 失败/超时同样使本次加载失败、
  poison 共享锁且不再碰卡。正常错误（缺文件、读错）仍会尝试关闭并允许稍后重试。
- 读块前后做 D-cache clean+invalidate；发布前对 32 KiB 表做 clean。
- **与 SD 日志器共用三态单文件门锁**（`firmware/card_lock.h`，位于 ffboot 零间隙
  `0x00897F78`，LUT ELF 的 `.bss.cardlock` 段让构建器检查零字节/重叠）：0=空闲、1=持有、
  2=poisoned。我们两个模块同时最多只有一方打开文件，给原厂存图保留它需要的第二个句柄；
  锁忙时日志器跳过本批（事件留在环里，下次唤醒重试），LUT 任务睡眠后重试。
  **任何无法确认关闭的情况（超时、close 失败、拔卡丢句柄、日志器探测旧文件 close 失败）
  都会毒化锁**：两个模块都不再打开新文件直到重启，避免在未知仍打开句柄上叠加新句柄。
- 固定路径 `A:\LUT.CUB`（只读卡槽 1）；不调用卷字母查询。只有暂态错误（驱动未就绪、
  锁忙、open 失败、read 错误）重试，最多 30 次（间隔 1 s）；**确定性格式/尺寸错误只读一次
  就停手**；`fs_dead`/锁 poisoned/拔卡丢句柄时不重试，重启后才会再试。不枚举 `LT1..LT64`
  （`find_first/find_next` 地址已定位并可调用，见第 2 节与 3.1.1，留到 Phase 2）。
- 解析器在 GFX100S 版本上加固：数值之间必须有空格/制表符分隔、`LUT_3D_SIZE`/`DOMAIN_*`/
  `LUT_3D_INPUT_RANGE` 行尾只允许空白或注释、拒绝嵌入 NUL、科学计数法在应用指数后才钳制
  （`50e-2` 正确得到 0.5）。

### 1.3 原厂 LUT 路由接线（7 个直接 BL 钩子，无查询级状态）

X-T4 原厂 LUT 查询函数 `0x0208ACF0` 的各调用点已在静态分析中确认（见第 2 节）。
模块在 `configs/xt4-2.12-hooks.json` 新增 7 个 `direct_bl_hooks`：

| 原厂调用点 | 钩子 | 行为 |
|---|---|---|
| `0x0208AD2C`、`0x0208AEB8`（`get_3d_lut_count`） | `gfx_lut_get_count` | 表 ready 后返回 `stock_count + 1`，未 ready 时返回原厂 count（保持原厂的越界 id 回退语义） |
| `0x0208AD5C`、`0x0208B13C`（`get_3d_lut_ptr`） | `gfx_lut_get_ptr` | 仅当 `ready && id == stock_count` 时返回本模块 32 KiB 表并返回 1，否则调原厂 |
| `0x0208AD10`（参数 `0x1FC1B` 读取） | `gfx_lut_param`（naked 包装器，把 r4 中的 ctx 传给实现） | 先读原厂参数；若 `ready && 原厂 helper(ctx) == 0`（原厂会走直接 LUT 拷贝路径）则返回 `stock_count` 作为自定义 id，否则返回原厂参数值 |
| `0x0208A980`、`0x0208B3DC`（原厂 LUT enable `0x0208B288` 的两个调用点） | `gfx_lut_enabled` | 先调用原厂 enable；原厂返回非零则保留。仅当原厂返回 0、表 ready、`ctx[0x148] != 7` 且原厂 helper(ctx)==0 时返回 1 以开启直接 LUT 路径；helper=1/日志/变换类场景完全返回原厂 enable 结果 |

**不钩 bypass helper `0x0208A9A4`**：参数钩子用原厂 helper(ctx) 判断“本次查询是否走直接 LUT 拷贝”，只有 helper 返回 0 时才给自定义 id；helper 本身保持原厂，helper 返回 1 的变换/日志类场景完全走原厂路径。每个钩子都不读/写共享路由状态，因此 ready 在两次钩子之间由 0→1 时：参数若已返回原厂 id，后续仍拿原厂表；参数若返回自定义 id，因为 ready 单调递增，后续 count/ptr 一定看到 ready=1 和同一自定义 id。不存在混合路径，也没有并发共享表/栈页键的竞争或槽位耗尽问题。

`stock_count` 在运行时从 `0x0172B364` 读取（`get_3d_lut_count` 函数就是读它），所以：

- 官方 X-T4 2.12 镜像静态值为 2 → 自定义 id 为 2；
- 当前项目使用的 **X-T4-SDboot base 是 xt4-212-patcher 改版**（官方 2.12 + NOSTALGIC Neg. /
  REALA ACE 两个新胶片模拟，增加了 LUT[2]/LUT[3]），运行时 count 为 4 → 自定义 id 为 4；
  另外该 base 在 `0x0208AD14` 有一处自己的跳转（→ `0x01090898`），当上下文
  `ctx[0x75]` 为 1/2 时会把 LUT id 改成 2/3。因此在该 base 上：
  - 原厂胶片模拟（`ctx[0x75] == 0`）使用我们的自定义 LUT；
  - NOSTALGIC Neg. / REALA ACE（`ctx[0x75]` 为 1/2）仍使用它们自己的 LUT；
  - 换用没有这些改动的官方 2.12 base 时 `0x0208AD14` 仍是 `mov r5, r0`，自定义 id 正常生效。

### 1.4 行为/限制（Phase 1 原型）

- 无菜单、无 `LUT FOLDER/LUT FILE/CUSTOM 3D LUT` 选项：固定 `A:\LUT.CUB`，自动加载。
- 生效范围是原厂 LUT stage（实时取景 + 照片）里 helper(ctx)==0 的直接拷贝路径（标准胶片模拟）；
  原型没有区分“仅显示 / 照片+显示”，也不针对 F-Log/HLG 做特殊处理（这些场景 helper 返回 1，完全走原厂变换路径）。
- 不枚举目录、不扫描 `LT1..LT64`，一次只加载一个文件；文件缺失或非法则保持原厂 LUT。
- 卡上文件要求同 GFX100S-3000LUT 的 `.CUB` 规则：文本 3D LUT，`LUT_3D_SIZE` 16..65，
  输入域 0..1，≤ 8 MiB，扩展名 `.CUB`（根目录 `LUT.CUB`）。
- 已知残余风险：只与日志器互斥，不直接感知原厂存图（锁被 poison 后两个模块都停手，但
  原厂存图本身不在锁内）；依赖“最多占用一个句柄、原厂存图用第二个句柄”这一 GFX100S
  经验（模拟器已见 `OPEN_OK=1`，真机句柄容量仍需确认）。故障注入类路径（超时/迟到回调/
  close 失败/拔卡）在模拟器中无法注入，只做了代码级处理，尚无运行证据。

## 2. Phase 0：X-T4 2.12 地址定位结果

方法：`/tmp/xt4-analysis` 中解码的官方 X-T4 2.12 各段（sec0 @ `0x01021000`、sec1 @
`0x01E0F000`、sec2 @ `0x03979000`、sec3 @ `0x001E0000`）与 GFX100S 2.13 RAM 镜像做
指令块精确匹配 + 反汇编人工比对；并用项目实际使用的 `/tmp/xt4-sdboot/normal/ffboot.bin`
校验每个钩子点的原厂字节。**全部为静态/模拟器结果，未在真机验证。**

| 用途 | GFX100S 2.13 | X-T4 2.12 | 说明 |
|---|---:|---:|---|
| 异步 open（cb,path,mode） | `0x012B30B4` | `0x01279E40` | 调驱动 vtable `+0x64` |
| 异步 read（cb,handle,len,buf） | `0x012B3190` | `0x01279F1C` | 调 vtable `+0x68`；回调 `(status,value)` |
| 异步 close（cb,handle,..） | `0x012B3320` | `0x01279FC4` | 调 vtable `+0x70` |
| 异步 seek（cb,handle,u64,whence） | `0x012B33D8` | `0x0127A07C` | 调 vtable `+0x78` |
| 异步 find_first（drive,cb,entry,dir,pattern） | `0x012B36E0` | `0x0127A384` | 调 vtable `+0x9C`；entry 布局未验证 |
| 异步 find_next（drive,cb,entry） | `0x012B373C` | `0x0127A3E0` | 调 vtable `+0xA0`；entry 布局未验证 |
| 挂载状态（drive 字符） | `0x012B2664` | `0x01279528` | 同结构：盘符→槽位→`0x0127B5F0`；GFX 判 `==4`，模拟器实测返回 4 |
| 有限时线程休眠 | 0x00051A2C 是等唤醒封装 | **`0x0004DDEC`**（`0x0005199C` 是等唤醒，timeout=0xFFFFFFFF） | 0x4DDEC 按参数设置线程定时器并挂起，会自行返回；LUT/日志器传入 1 做有限等待/轮询（原厂换算为有限 tick 后额外加一，不是精确毫秒） |
| 日志器/LUT 单文件锁 | 参考实现用 CARD_TAKE/GIVE | `0x00897F78`（`firmware/card_lock.h`） | ffboot 零间隙的一字 CAS 锁；日志器与 LUT 共用，最多一个我们的文件打开 |
| 同步 open / close / write / seek | 0x012B38B8 / 39B4 / 3B08 / 3BF0 | 0x0127A55C / A658 / A728 / A78C | 已有日志器使用（同步层） |
| 当前卷字母 | `0x012B2DA8` | `0x01279C00` | 日志器已有使用 |
| 盘符→槽位表 / 槽位→驱动表 | `0x019D6F9C` / `0x019D7270` | `0x018EAA2C` / `0x018EACD8` | 打开前映射检查 |
| 3D LUT 数量 getter | `0x011D5E14` | `0x0119E1AC` | 读 `0x0172B364` |
| 3D LUT 指针 getter | `0x011D5DD0` | `0x0119E168` | 表基址 `0x0171B364`、步长 `0x8000` |
| LUT 查表/拷贝调用方 | `0x02199404` | `0x0208ACF0` | 内部调 getter/helper，拷贝到 `0x0277539C + view*0x8000` |
| LUT enable | `0x02199994` | `0x0208B288` | 调用点 `0x0208A980`/`0x0208B3DC`（wrapper `0x0208A974`/`0x0208B3D0`） |
| bypass helper | `0x02198F60` | `0x0208A9A4` | 4 个调用点：`0x0208AD1C/AD74`、`0x0208B22C/B46C` |
| LUT 表数量静态值 | 4（GFX 2.13） | 官方 2.12=2；SDBoot base=4 | 运行时读 `0x0172B364` |

依据/复现数据：`docs/xt4/mappings.json` 的 `sd_lut_phase1_xt4` 条目；GFX100S LUT 硬件路径
见 3000LUT 仓库 `docs/ISP.md`。

## 3. 构建与验证

```sh
sh build_arm.sh
# 生成镜像（需要 base 对；示例输出目录必须不存在）
python3 tools/build_xt4_image.py \
  --ffboot /path/to/base/ffboot.bin --ffinit /path/to/base/ffinit.bin \
  --elf build/af3.elf --eye-flow-elf build/eye_flow_model.elf \
  --eye-window36-elf build/eye_window36.elf --lut-elf build/lut.elf \
  --output /tmp/xt4-lut-image
# 可选日志变体：--elf build/af3-log.elf --logger-elf build/logger.elf \
#   --eye-flow-elf build/eye_flow_model_log.elf --lut-elf build/lut.elf
sh tools/run_checks.sh     # ELF/ABI 校验；10 个 trampoline 做 Unicorn 自检；16 个 direct BL
                           # 做指令编码/目标地址静态校验（不是逐个 Unicorn 执行）
```

`tools/verify_xt4_hooks.py` 新增 `--lut-elf`（默认 `build/lut.elf`），会加载 LUT 模块并校验
全部钩子目标符号在可执行段。`tools/build_xt4_image.py` 新增 `--lut-elf`（默认 `build/lut.elf`）
并把它作为 `lut` 模块加入报告；7 个 LUT 钩子已列入**必需**清单，且要求目标函数位于 `lut`
模块（删掉/改错其中任意一个会被构建器与验证器拒绝，负向用例见 verify_xt4_hooks.py）。
`run_checks.sh` 对默认、FULL、FOURTH 三个 OUT 都显式传入各自目录的 `--lut-elf`。

### 3.1 模拟器读卡 + 完整 LUT 路径测试

`tools/test_lut_emulator.py` 自动生成一个 17³ “暖色”测试 `.cube`（132,735 B，`R*1.05+0.02, G, B*0.95`），
作为虚拟 SD 卡根目录 `LUT.CUB` 注入；使用 `official-setup-nor.bin` + handoff 的
application-start 计划运行 14 guest 秒，并在 7–12 s 用 `EXE_M` 菜单按键触发一次
descriptor 重建，最后校验：

- 模块状态（guard 区 `0x00897F80..`，符号地址从 LUT ELF 读取；`DBG_*` 顺序见
  `firmware/native_lut.c`）：`ATTEMPTS=1, DRIVE_OK=4, OPEN_OK=1, READ_OK=18, BYTES=132735,
  PARSE_RC=0, TASK_CREATED=1, READY=1, TABLE_PTR=0x04500000`；
- 32 KiB 表首节点：节点 `r=8,g=0,b=0` 为 `(2375,0,0)`（17³→16³ 重采样后 `(8/15*1.05+0.02)*4095≈2375`）；
- 钩子命中：`ENABLE=74, PARAM=3, COUNT=3, PTR=3, CUSTOM=3`（HELPER 不钩，HITS_HELPER=0）
  （开菜单/改参数触发重建后，原厂 LUT 查询确实取用了我们的自定义表 3 次）；
- **原厂目标缓冲区**：转储 `0x0277539C..+0x10000` 后，第二块（`+0x8000`，view=1）与我们的
  32 KiB 表**逐字节相同**，证明原厂复制路径已经把自定义表搬进它的工作缓冲区；
- 黑白测试 LUT：`luts/BW.CUB`（33³、Rec.709 luma、970,388 B，由 `tools/gen_bw_lut.py` 生成）
  用同一镜像/同一用例加载（`--lut-file luts/BW.CUB --bw`）：`OPEN_OK=1, READ_OK=120, BYTES=970388,
  PARSE_RC=0, READY=1, CUSTOM=3`，原厂目标缓冲区同样匹配；重采样后的 16³ 表 4096 个节点
  全部 R=G=B，端点 0/4095，纯红/纯绿/纯蓝节点分别为 871/2929/296（对应
  0.2126/0.7152/0.0722 × 4095），1846 个不同灰阶；
- 新的 FULL+日志+LUT 测试包（修复后重建）也通过同一用例，计数与上表一致；具体哈希见
  `artifacts/xt4-2.12-lut-phase1-experimental/` 与 evidence 文件。

说明：无 `EXE_M` 动作的空闲运行中，启动时原厂已用 `enable=0` 建好 descriptor，异步 LUT
加载完成之后没有重建，因此可能只看到 `ENABLE` 命中而 `COUNT/PTR/PARAM=0`——这是时序，
不是钩子失败；重建后即出现上表的命中。应用 LUT 需要开机后至少一次原厂 descriptor 重建
（EXE_M 开关菜单或半按/全按快门 S1/S2 都会触发重建；仅静置不做任何操作时模拟器未观察到自动重建）。
模拟器只证明原厂函数/任务/文件模型被走到，
**不证明真机 ISP 画面颜色**（有无 LUT 两次运行的模拟器画面帧逐字节相同）。

复现（需要本机 `/tmp/xt4-emu-run` 的 `official-setup-nor.bin` 与 handoff）：
```sh
python3 tools/test_lut_emulator.py --ffboot /tmp/xt4-lut-image/ffboot.bin \
  --lut-elf build/lut.elf --work /tmp/xt4-lut-emu-test
```

### 3.1.1 Phase 0 目录枚举（诊断构建，不在成品中）

用 `-DGFX_LUT_DIAG_FIND` 单独编译诊断 ELF 并在同一模拟器里调用一次 X-T4 异步 find：
`find_first('A', cb, entry, "A:\\", "*.CUB")` 返回 status 0，目录项开头是完整路径字符串
`"A:\\LUT.CUB\0"`；随后 `find_next` 返回 status 6（无更多项，与 GFX 的 MISSING 相同）。
说明 X-T4 的 `0x0127A384/0x0127A3E0` 两个包装在模拟器里可用；目录项的属性/文件夹标记偏移
（GFX 用 `entry[0x30]&0x10`）未 dump/验证，Phase 2 再补。**该诊断代码在取得证据后已从
`firmware/native_lut.c` 移除**（它没有走共享锁/挂载/超时保护；成品模块只用固定 `A:\\LUT.CUB`）。

### 3.2 失败路径（修复后实测）

- 无 `LUT.CUB`：14 s 内重试 12 次，每次 `OPEN_OK` 递增且 `PARSE_RC=0xFFFFFFE9 (-23，LUT_ERR_OPEN)`、
  `READY=0`、`BYTES=0`、`HITS_CLOSE_FAIL=0`；钩子 COUNT/PARAM/PTR/CUSTOM 全为 0（透传原厂）。
  脚本断言重试进度、open 返回码、未发布。
- 非法尺寸（`LUT_3D_SIZE 10`）：只读一次（`ATTEMPTS=1, OPEN_OK=1, READ_OK=1, BYTES=6027`），
  `PARSE_RC=0xFFFFFFFE (-2)`、`READY=0`，不发布表且不再重试（确定性解析错误）。
- 语法错误（`LUT_3D_SIZE 16abc`）：只读一次（`ATTEMPTS=1, READ_OK=1, BYTES=36`），
  `PARSE_RC=0xFFFFFFFD (-3)`、`READY=0`，不发布表。
- 科学计数法（16³ identity，数值写成 `x.xxxxxxe±NN`）：加载成功，`PARSE_RC=0`、`READY=1`，
  重采样表仍是精确 identity；脚本逐节点校验全部 4096 个节点等于 `(r*273,g*273,b*273,0)`。
  解析器已改为十进制定点：保留 6 位有效数字并显式维护十进制指数，`50e-2`/`50000e-5`/
  `0.000001e6` 等写法都能得到正确值，只用 32 位运算（不引入 libgcc 64 位移位辅助函数）。
- 拔卡/超时/close 失败/迟到回调：代码路径已改为“未应答即 `fs_dead`、不再发任何卡调用”，
  但模拟器没有注入这些故障的手段，**未做故障注入验证**。
- 画面帧对比：同样 14 s + 同样菜单动作的“有 LUT”与“无 LUT”两次模拟器运行的
  `bank1-*.png` 逐字节相同。模拟器不建模最终 ISP 色彩输出，因此**不证明真机画面颜色**；
  本阶段已证明到“原厂把我们的表复制进目标缓冲区”这一层，真机 ISP 输出仍需上机验证。
- **最终包的补充模拟器通过（2026-12-29）**：用成品包逐个重跑 16–18 guest 秒，
  三组都 exit 0、`failure: null`、`unmodeled_system: []`、LUT 加载成功：
  ① 不做任何动作：LUT 已读入并 ready，但原厂未重建 descriptor，`PARAM/COUNT/PTR/CUSTOM=0`，
  目标缓冲区未更新；② 半按 1 s + 全按 150 ms + 开关菜单：`HITS_ENABLE=92, PARAM=13, COUNT=13,
  PTR=13, CUSTOM=13`，`view 0` 与 `view 1` 两个 32 KiB 目标缓冲区都与我们的表逐字节相同；
  ③ **只按快门、不碰菜单**（S1 半按 800 ms、S2 全按 150 ms）：`ENABLE=87, PARAM=10, COUNT=10,
  PTR=10, CUSTOM=10`，`view 0` 与 `view 1` **都**匹配——证明快门动作会触发重建并把表复制到
  拍照/录制（view 0）与监视/应用（view 1）两条原厂目标缓冲区，不需要菜单导航。详见 evidence
  “Final emulator pass on the shipped artifact”。

## 4. 文件清单

| 文件 | 变更 |
|---|---|
| `firmware/native_lut.c` | 新增：读卡任务、流式 CUB 解析/重采样、7 个钩子处理函数（有限时休眠、单次 open、挂载检查、fs_dead、三态卡锁毒化、无状态路由、严格解析、确定性错误不重试） |
| `firmware/card_lock.h` | 新增：日志器/LUT 共用的单文件 CAS 锁（`0x00897F78`） |
| `firmware/native_sd_diagnostic.c` | 日志器 `gfx_sdlog_flush` 接入共享锁；拿不到锁跳过本批 |
| `configs/xt4-2.12-lut.ld` | 新增：LUT 模块代码/元数据/guard/BSS 布局 |
| `configs/xt4-2.12-hooks.json` | 新增 7 个 `direct_bl_hooks`（`lut_*`），原有 10 trampoline/9 direct BL 不变 |
| `build_arm.sh` | 编译链接 `build/lut.elf` |
| `tools/build_xt4_image.py` | 新增 `--lut-elf`（默认 `build/lut.elf`），作为 `lut` 模块打包 |
| `tools/verify_xt4_hooks.py` | 新增 `--lut-elf` 并加载 LUT 模块校验钩子符号 |
| `tools/run_checks.sh` | 增加 `verify_elf.py build/lut.elf` |
| `tools/test_lut_emulator.py` | 新增：模拟器读卡/解析/LUT 钩子自动测试 |
| `docs/xt4/mappings.json` | 新增 `sd_lut_phase1_xt4` 地址表与验证记录 |
| `tools/gen_bw_lut.py`、`luts/BW.CUB` | 新增：33³ 黑白测试 LUT 与生成器 |

## 5. 下一步（Phase 2 建议）

1. **卡上选择**：至少支持一个配置文件（如 `LUT.TXT`）选择文件/是否仅显示；或通过
   `find_first/find_next`（`0x0127A384`/`0x0127A3E0`）列出 `A:\LT1\*.CUB` 第一个文件
   （需要先在模拟器里确认 X-T4 目录项结构，GFX 为 entry[0]=名字、entry[0x30]&0x10 文件夹）。
2. **显示范围**：`0x0208ACF0` 的第三个参数（`[fp,#-0x70]`）区分照片/取景路径；目前
   统一生效，可进一步做成“仅显示”。
3. **与原厂存图的互斥**：日志器/LUT 之间的三态单文件锁（无法确认关闭时毒化，双方停止再开文件）与挂载检查已加入；仍需在真机确认原厂句柄容量（2 个）以及存图期间读 LUT 是否影响拍照，必要时再加原厂“无存图”状态检查。
4. **真机验证**：仅在 SD 冷启动（Fn1+后拨轮）下测试；失败恢复方式仍是拔电池+拔卡。
   真机前先在模拟器覆盖无卡、坏文件、菜单重建、拍照（半按/全按）等路径。
