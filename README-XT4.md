# X-T4 2.12 AF/眼搜索移植（SD 冷启动实验版）

本项目基于 `xlxsui/fuji-xp4-face`，将 XP4 人脸/人眼对焦增强移植到 **FUJIFILM X-T4 v2.12**。固件通过 **SD 卡冷启动**加载到 RAM，不写机内闪存；关机后重新从原厂固件启动。详细地址/钩子分析见 [PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md) 和 [M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)；模拟器复现见 [EMULATOR.md](docs/xt4/EMULATOR.md)。

项目仓库：[eacryo/fuji-xt4-enhancement](https://github.com/eacryo/fuji-xt4-enhancement)

## 快速使用

1. 备份 SD 卡照片，建议用相机格式化；关闭自动关机并充满电。
2. 本仓库不发布预构建固件包，也不在 Releases 上传打好的包；请自备 base 后在仓库根目录本地构建：

   ```sh
   python3 tools/build_firmware.py --base-dir /path/to/base
   ```

   输出在 `artifacts/xt4-ai-menu/`（需要自备 base；纯原厂 `FWUP0024.DAT` 的 fast base 生成见 [README.md 第三节](README.md#三自行从原厂固件构建开发者)）。
3. 删除卡根目录旧的 `ffboot.bin`/`ffinit.bin`，将 `ffboot.bin` 复制为 **`FFBOOT.BIN`**、`ffinit.bin` 复制为 **`FFINIT.BIN`**（必须大写）；`HOTSWAP.BIN` 可选复制到根目录。
4. 卡插入卡槽 1；相机**关机状态下按住 `Fn1 + 后拨轮` 同时开机**，直到进入取景画面。普通开机仍为原厂固件。
5. 生效后可在 `AF/MF SETTING` 看到 `AI AF MODE`，在 `IMAGE QUALITY` 看到 LUT 菜单，在 Fn/Q 菜单看到 `AI AF MODE`、`LUT SELECT`。
6. 正常关机、拔卡或普通开机即可回到原厂；修改版不写机内闪存。

> **远程写卡（Wi‑Fi）**：首次必须先用读卡器写入 `FFBOOT.BIN`、`FFINIT.BIN`、`HOTSWAP.BIN` 并按 Fn1 + 后拨轮启动修改版。之后在卡根目录放 `HS_NET.TXT`，内容写**运行服务端的电脑**局域网 `IP:端口`（如 `192.168.0.100:18765`，不是相机 IP）；相机连 2.4 GHz Wi‑Fi 并选“无线TETHER拍摄固定”，电脑运行 `tools/hotswap_server.py`，默认 DISARMED，需显式创建触发文件。在线容器热换只改 RAM；更新 base 推荐等长 4 KiB 页差分（成功后关机冷启动），旧整包 `sdota` 中断可能丢 `FFBOOT.BIN` 并损坏 exFAT。完整前提、命令、差分包生成和恢复步骤见 [README 的远程更新章节](README.md#二远程更新wifi)。

AI AF 的纯整型推理、FaceHeadDet-V4 / EyeHead-V4 权重、SMLAD 内核与追踪状态机来自
[joker08267/gfx100s-autonomous-ai-af](https://github.com/joker08267/gfx100s-autonomous-ai-af)
（GPL-2.0-only）；X-T4 适配与注入实现位于 [firmware/ai_af](firmware/ai_af/README.md)。

> **当前使用约定（2026-12-30）：只使用 Fn1 + 后拨轮冷启动。**
>
> - 卡上 base 实际文件名必须是 **`FFBOOT.BIN` / `FFINIT.BIN` 大写**。`FFBOOT.BIN`/`FFINIT.BIN` 更新（包括页差分或旧整包 SD_OTA 写卡成功之后）必须关机后按住 **Fn1 + 后拨轮**冷启动才生效。
> - 整包固件的免按键自动激活**未实现**：原厂 shutdown/wake 实测会回到原厂固件；RAM 重载器尚未实现和验证。
> - **胶片模拟全入口/实时取景刷新/专用图标/Display Only/BKT/RAW 与 MakerNote（实验 v37，仅模拟器/指令级验证；v32 真机已用，v37 待真机复测）**：在 v32 审查修复基础上，恢复 still/movie 原厂 mode 2/3 gate，使 synthetic PROVIA 提交进入 rec_setparam；扩展身份变化用一次性 pending 标记在 `0x0228AC98` 跳过一次基础值相等检查；still/movie IQ/Fn 用专用 36×36 主图标 `w4` 和选中态轮廓 `w6`（E8E..E90/E94..E96），Q 用 80×48 图标（E91..E93），RA/NN 取 donor 原始矢量资源，CUSTOM 为新建 LUT 胶卷框矢量。静态 IQ 与电影 IQ 保留 CUSTOM 3D LUT、LUT FOLDER、LUT FILE 三行。**未完成：C1–C7 扩展保存/调用、BKT 逐帧显影、RAW 私有 C000/DevelopPara/完整 RAW 输出、RAW 深度来源与 MakerNote 请求级绑定、真实 F-Log/HLG 录制与 HDMI 验证、BKT/RAW 专属图标及完整 35 语言本地化。** 详见 [胶片模拟扩展槽位](docs/xt4/FILM-SIM-EXTRA-SLOTS.md)。
> - **机内 LUT 菜单与实时装载（2026-12-30，模拟器验证；v17 已真机冷启动）**：IMAGE QUALITY 新增 `CUSTOM 3D LUT` / `LUT FOLDER` / `LUT FILE` 三行；`LUT FILE` 真实扫描 `A:\LTn\*.CUB`（按名字排序，最多 64 个），菜单状态经共享 RAM 驱动 LUT 装载器实时重载，无需重启。`OFF` 保持原厂、`DISPLAY ONLY` 只影响取景/显示、`STILLS + DISPLAY` 同时影响静帧；**2027-01-02 起仍侧默认 `STILLS + DISPLAY`（自动扫描 `LT1` 并加载首个 `.CUB`），电影侧保持独立默认 `OFF`**；不再读取 `LUT.CFG`。模拟器中已验证真实目录扫描、文件夹/文件切换重载和取景/静帧路由；当前 v17 已真机冷启动成功，菜单显示和实际出图仍建议手动确认。详见 [机内 LUT 菜单与实时装载](docs/xt4/SD-LUT-MENU-PROTOTYPE.md)。
> - **AI AF 菜单（2027-01-01，tr10）**：启用 AI 的镜像在 **`AF/MF SETTING` 菜单第一项**（`FOCUS AREA` 之前）新增 `AI AF MODE` 子菜单，选项为 `HUMAN`（人类）、`CAT & DOG`（猫狗）、`OFF`（关闭 AI，回退原厂 AF）；`IMAGE QUALITY` 保留原厂三行 LUT 扩展，不再有 AI 行。Fn「仅白平衡锁定 / AWB LOCK ONLY」快捷循环保留，并与菜单共用同一状态；每次冷启动恢复默认 `HUMAN`。tr10 加入候选框尺寸迟滞（±8 px），用于抑制 Human 模式下 102/128 px 种子档位在量化边界附近的来回跳变。该菜单已在 FujiMod 模拟器中完成真实导航/提交验证（`AI mode=2`、F3 日志），tr10 已下发，真机冷启动、目视确认和抖动复测待完成。**画面 OSD 仍未接入；这里的 `OFF` 是关闭 AI，不是关闭相机。**
> - **Fn/Q 快捷入口与启动优化（2027-01-02，tr11 q21 离线版）**：在 `SET UP → BUTTON/DIAL SETTING → FUNCTION (Fn) SETTING` 和 `EDIT/SAVE QUICK MENU`（拍照与视频各自的候选列表）的可选项目末尾新增 `AI AF MODE` 与 `LUT SELECT`。Fn 功能分配使用设置 ID `0x69/0x6A` 接入 X-T4 原有分发入口；Q 候选列表使用原厂范围内未占用的 `0x02/0x23`，经 Q 原生转换钩子映射到原厂有效配置字节 `0x10/0x1F`（原厂网格转换到 ID `0x84/0x117`）；两项排在“无”之前。`AI AF MODE` 在 Q 网格中循环 HUMAN/CAT&DOG/OFF；`LUT SELECT` 循环当前文件夹中已扫描的 LUT 文件（不改变 LUT OFF/DISPLAY/STILLS 模式），首次使用会触发目录扫描并记录 F6 日志。Q 网格标题精确显示 `AI AF MODE` / `LUT SELECT`，候选编辑列表同样显示精确英文名称（列表行无独立小图标，LUT tile 使用通用 LUT 图标）。两个自定义 Q 网格 ID 在父级 predicate 中单独放行，不再继承原厂无关拍摄模式限制；LUT Q 代理表固定 64 行并在扫描后同步实际文件状态。此前为避免启动 I/O 不在 LUT OFF 时预扫描；**默认仍侧 LUT 改为 `STILLS + DISPLAY` 后，启动时 LUT task 会按需自动扫描 `LT1` 并加载文件 0**，若用户切到 `OFF` 则停止读取。该 AI 离线构建使用热换容器 ABI 3，并在控制器中声明 AI 运行时/菜单兼容标记；q20 已通过 SD 页差分下发并完成真机复测，发现 Q 网格标题和拨轮问题；q21 的修复、模拟器与指令级验证见 tr11 证据文件，待真机冷启动复验。
> - **SD_OTA 根因已定位；远程更新推荐 4 KiB 页差分（2026-12-30，真机验证）**：原厂 FileX 在可写关闭时重算 exFAT NameHash 没有把文件名转大写，小写磁盘目录项 `ffboot.bin` 会被写坏并遭 fsck 删除；`mode 3 ('s')` 则会截断文件。修复为卡上实际目录项使用大写 **`FFBOOT.BIN` / `FFINIT.BIN`**、固件路径大写、mode 2 逐页写并校验旧/新 CRC 和回读。**v16→v17 差分只有 24,728 字节（6 页），status=0，冷启动事件 `0xBD a=0x00111601`，卡 `verifyVolume` OK，大写目录项和 v17 哈希正确。** 旧整包 70.5 MB SD_OTA（cmd=3）不再推荐。详见 [SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md) 与 [真机证据](docs/xt4/evidence/sd-delta-v16-v17-20261230.txt)。
> - 除已验证的 A/B 模块热换、无线日志拉取和常规 Fn1 + 后拨轮启动外，`firmware/experiments/`、`tools/hotswap_server.py --stage-blob`、XT4P/XT4R 暂存接收器、L2/MMIO 诊断探针及其余 `HOTSWAP.*DIAG*.BIN` 都是**仅离线验证或历史实验代码，禁止真机执行**；它们可能让热更任务或相机卡死。不要触发。
> - 当前可用的真机能力：A/B 模块在线热换、无线日志拉取、页差分更新 base 后 Fn1 + 后拨轮冷启动。服务端保持 DISARMED，不自动下发。

> **当前状态（2026-12-29）**
>
> - **真机已验证**：SD 卡冷启动（Fn1 + 后拨轮）多次成功进入拍摄界面；AF/眼搜索钩子、日志写卡、眼模型日志和空候选补救已在真实 X-T4 2.12 上运行。
> - **v2 真机结果**：全量 v2（X-T4 本地第四窗状态）在真机上于第 26 个 AF accept 后卡死，镜头无法对焦；v2 包已移除，根因高度怀疑是 `try_fourth` 第一次真正执行后卡在内部眼搜索调用。
> - **0748 真机结果**：安全版初版在完成 92 个请求后、人脸框首次出现时卡死；根因是眼模型 ELF 仍调用旧日志入口 `0x8958A8`，而 RTOS 日志器入口为 `0x8958BC`。已用正确入口重建眼模型 ELF。
> - **P0 修复（当前代码）**：安全 FULL 构建已彻底移除主动第四窗搜索和 5 个 GFX100S 高地址宏，只保留原厂眼结果调用 + 独立空候选补救；所有注入模块增加 `.modulemeta` 版本元数据，眼模型由 `tools/build_eye_model.py` 从当前 `logger.elf` 自动生成并校验 `.logdeps`；构建器拒绝旧版/无版本眼模型、错误日志地址和 AF/眼模型日志混配。当前综合测试包为 `xt4-2.12-hotswap-experimental`（在 P0 安全 FULL 基础上加入热更新/无线拉日志/SD_OTA，见下）。
> - **0824 真机结果**：整体可用性较高；切 AFC、半按快门连续对焦并前后平移相机时，画面出现整个缩放的抽搐。日志有大量稳定命中后的 local↔main 切换，但正常三窗反馈本身也能在 `sdk>0` 后双向切窗，日志又没有切窗原因事件，**不能把抽搐全部归因于场景重捕**。P0 安全包不含场景策略和主动第四窗，不能当作抽搐修复版；AFC 抽搐仍需后续单独验证。
> - **尚未进入默认构建**：A/C 分类器门槛调整已实现为可选 AC48 候选（`GFX_AF3_AC48=1`，模拟器验证通过、待真机 A/B）；原厂菜单里的“开启增强对焦”运行时开关仍未实现。
> - **快速启动实验版（2026-12-29，openfugaku Fast SD read）**：官方 stock 2.12 fast-read base（`ffinit` 偏移 `0x2000` 装 fast-read 程序，SD 主机 CMD18+SDMA 读 70.5 MB `ffboot`）已用于构建带安全 FULL AF/日志/LUT 的镜像；该包在模拟器 application-start 验证通过（warm、BW、只按快门；view 0/1 均匹配 LUT）。其 fast-read 路径已在此前官方 stock fast base 的热更新真机验证中完成冷启动，但**启动耗时未测量**；该 base 不含 xt4-212-patcher 附加功能。历史包：`artifacts/xt4-2.12-lut-fastboot-experimental/`，详见 [docs/xt4/SD-BOOT-SPEED.md](docs/xt4/SD-BOOT-SPEED.md)。
> - **启动加速方案评估（2027-01-02，q21 实测 + 离线容器原型）**：当前 q21 的 `ffinit` 已含 fast-read 程序；在 70.50 MB 原始全镜像上，零页跳过可降至 35.22 MB（50.05%），非零区间 LZ4-1 容器 16.14 MB（77.1%），相对官方 stock 2.12 的差异 overlay 原始页复制 1.43 MB / LZ4 XOR 0.45 MB（约 98–99%）。已给出 XTS1/XT4Z 格式原型和往返校验，但**尚未实现 XP4 新 loader，也未写入相机**；现有 XP4 zero-ranges 只在读完全镜像后清零，不会跳过 SD 读取。推荐先测真实冷启动吞吐，若读量仍是瓶颈，按“XTS1 稀疏验证装载框架 → XT4Z LZ4”推进；原厂 NOR+overlay 收益最大但需独立逆向 X-T4 loader。详见 [docs/xt4/BOOT-SPEED-REDUCTION.md](docs/xt4/BOOT-SPEED-REDUCTION.md) 与 [证据](docs/xt4/evidence/boot-speed-q21-20270102.txt)。
> - **压缩启动实现（2027-01-02，q22 XT4Z LZ4，已写卡待测时延）**：保留 XP4 fast-read，利用 `ffinit` 空隙加入 840 B LZ4 解压 stage；`ffboot` 卡上仍保持 70,504,448 B，但只读取前 16,142,907 B 压缩容器（较 70.50 MB 减少 77.1%）。Unicorn 已验证容器可逐字节重建 q21 raw 镜像；SD_OTA 写卡 `status=0`。硬件验证边界：真机启动时间尚未由用户复测；无内部 flash 写入。工具：`tools/build_fastboot_lz4.py`、`tools/test_xt4_boot_stage.py`、`firmware/xt4_boot_stage.c`；详情见 [q22 证据](docs/xt4/evidence/boot-speed-q22-xt4z-20270102.txt)。
> - **压缩启动对齐修复 q24（2027-01-02）**：q22 卡上文件与离线产物逐字节一致但真机未进入应用，无启动日志；反汇编发现 q22 解压阶段含未对齐 `LDRH`（Unicorn 不模拟硬件对齐异常）。q24 用 `-mno-unaligned-access` 编译、移除重复 CRC 例程，并在解压成功后清零 16 MB 压缩缓冲；同时包含 LUT FILE 紧凑选择页。q24 已直接写入已挂载 SD 卡并卸载：`FFBOOT.BIN` 16,142,962 B（`feb9b058…289d25f`）、`FFINIT.BIN` 43,112 B（`7b7ee6b0…5905d61e`），真机复测待插卡启动。详见 [q24 证据](docs/xt4/evidence/boot-speed-q24-alignment-fix-20270102.txt)。
> - **启动计时与安全字拷贝 q25（2027-01-02）**：q24 真机可启动但约 24 秒；现有 AF 日志从应用启动后才开始，无法拆分 ffinit 耗时。q25 在 ffinit 入口/解压阶段记录 ARM 通用计数器到 `0x045F0000`，由 AI 首帧通过现有日志入口写出 `FC` 事件（CNTFRQ、读卡+CRC、解压+清零、加载后到首帧四段）；同时把 `-mno-unaligned-access` 下退化为字节循环的 LZ4 拷贝改为显式对齐字读写（源地址任意对齐也只用对齐 LDR+移位）。网络 SD_OTA 中断导致卡位图损坏后已用 `diskutil repairVolume` 修复，并直接经读卡器写入 q25、卸载。q25 已含 LUT 选择页；待插卡冷启动后读取 `FC` 日志定位 24 秒耗时。证据见 [boot-timing-q25-20270102.txt](docs/xt4/evidence/boot-timing-q25-20270102.txt)。
> - **q26 启动计时交接修复（2027-01-02）**：q25 真机约 16 秒但日志没有 `FC`；计时记录在原地址被覆盖。q26 把交接区移到 AI 保留区 `0x0455B000`，并增加 `FD` 失败诊断事件（记录地址观察值/次字/第三字）。真机复测 `FC` 已出现（session `0x22`），说明交接成功；但 `a=CNTFRQ=0` 且四段数据全零，X-T4 的 ARM 通用计数器 CP15 c14 不可用（现日志器本身用 100 Hz RTOS tick）。离线构建与实测见 [q26 证据](docs/xt4/evidence/boot-timing-q26-20270102.txt)。
> - **q27 PMU 启动计时（2027-01-02）**：改用 ffinit 已内含的 Cortex-A7 PMU 周期计数（`PMCR=15`，÷64 计数避免 32 位回绕），`FC` 携带读卡+CRC/解压+清零/加载后到首帧三段周期数，后续帧再发 `FE`（周期增量、100 Hz tick 增量、PMCR）用于换算真实秒数，不假定 CPU 频率。q27 与 q26 等长重排后 `q26→q27` 仅 47 页/193,484 字节，远程页差分 `status=0`。真机日志（session `0x23`）显示 `FC` 标记正确但周期为 0，`FE` 读到 `PMCR=0x41072000`（E=0，PMU 已关闭）和 53 个 tick 增量，说明 PMU 在首帧前被关闭/重置，尚不能换算秒数。q28 增加 PMCR/PMCNTENSET 回读、RTOS tick 变量快照，并在解压入口和 AI 首帧重新开启 PMU；离线回归通过，待写卡冷启动读取 `FA/FB/FC/FE`。详见 [q27 证据](docs/xt4/evidence/boot-timing-q27-20270102.txt)。
> - **q28 PMU 诊断与 12 页等长差分（2027-01-02）**：q28 记录 version 4 增加 `timing[8]/[9]`（PMU 初始化后的 PMCR/PMCNTENSET 回读）和 `timing[10]`（解压结束时读取 stock RTOS tick 变量 `0x0005BB64`）；PMCR.E=0 时在解压入口以 `PMCR=9`（E=1、D=1，不复位周期计数）重开 PMU。AI 首帧发出 `FA/FB/FC/FE`：`FA`=入口/解压 PMCR 与首帧 PMCR，`FB`=stage-end tick/首帧 tick/周期值，`FC`=三段周期，`FE`=≥50 tick 后的周期校准。q28 与 q27 等长重排时复用 q27 的 LZ4 流并只修补变化字面量，q27→q28 仅 **10 个 ffboot 页 + 2 个 ffinit 页 = 12 页 / 49,424 字节**；离线容器重建、计时事件流与菜单/热换回归通过。相机报告卡死后检查卡上仍是完整 q27（文件系统 OK），q28 远程触发从未收到下一次轮询；随后已用读卡器直接写入完整 q28 的三个文件并校验哈希/文件系统/安全卸载。真机日志 session `0x24` 显示：入口 PMCR=0x41072009（E=1,D=1），但 fast-read/FileX 阶段把它清成 0x41072000；q28 在解压入口重开后解压结束 PMCR=0x41072009，而应用启动又在 AI 首帧前将其关闭。仅解压阶段有效：FE 校准 3,853,756 counts / 0.52 s，**解压+清零+清压缩缓冲约 10.96 s**（CPU 约 474 MHz）；读卡阶段和加载后到首帧因 PMU 被前置/应用阶段关闭而无效。**同内容 raw fast-read A/B：raw 约 14 s，XT4Z 压缩版约 17–20 s，raw 快 3–6 s；raw 日志 session `0x26` 只有预期内的 `FD`（0x0455B000 残留垃圾值）而无新的 `FA/FB/FC/FE`。结论：XT4Z 解压开销超过读卡节省，暂不采用，保留 raw fast-read；下一步可研究 xt3-cfw 式段表跳零（无解压，约 35.2 MB 读取量）。** 详见 [q28 证据](docs/xt4/evidence/boot-timing-q28-20270102.txt)。
> - **eye 路径长时冻结与 ai-menu-face 二分对照（2027-01-02）**：干净 pre-timing 稀疏镜像（无 PMU/计时探针）在 session `0x27` 稳定运行到 **1040.57 s（约 17.3 分钟）**后再次卡死；日志 103,485 条事件，最后一条是 request `0x2FF6` 的 `E8`（`gfx_ai_af_xt4_apply_eye` 成功返回前发出），前一条为 `E1`，之后无 `A0/A2/A1`。这与此前停在 `A0` 后不同，说明移除计时探针不足以根治；卡死点位于 eye 输出注入/tracker 路径或返回原厂 AF 后立即处理。已新增 `ai-menu-face` profile（保留 AI 人脸检测/池注入、AI 菜单与 LUT 修复；关闭 eye 注入与 tracker）作为二分对照，构建的 XTS1 稀疏镜像已写卡并校验卸载：`FFBOOT.BIN` sha `bd85fa1e…6be7f28`、`FFINIT.BIN` sha `4af42a2a…c09626`、`HOTSWAP.BIN` sha `b73820f5…e39cda9`；包含 LUT 父行文件名修复。若仍卡死，下一步关闭 `inject_pool`，再分离恢复 eye/tracker。详见 [冻结证据](docs/xt4/evidence/freeze-af-e8-20270102.txt)。
> - **同类固件快速启动调研（2027-01-02）**：已核实本项目使用的 5,176 B fast-read 即 FujiMod PR #264 / openfugaku XP4 `SdCardRead::Fast`（CMD18+SDMA、CMD6 高速、CRC 与读取重叠、I-cache、ROM 回退）；openfugaku XP4 没有现成 LZ4/零区间跳读装载器或 X-T4 HYB2。xt3-cfw 的段表跳零直读（X-T3，MIT）是主要可参考思路，但采样校验/模板不可直接照搬；X-T4-SDboot fastboot 只是跳过 70.5 MB CRC32（约 1–3 秒、未真机验证），不建议采用；openfugaku XP5 FCZ1 不能直接用于 XP4。完整对比、许可证与“先计时再优化”的优先级见 [PEER-FAST-BOOT.md](docs/xt4/PEER-FAST-BOOT.md)。
> - **运行时卡死定位与无探针 XTS1 稀疏直读（2027-01-02）**：卡上最终日志显示 session `0x26` 有 12,083 条事件、持续到 245.45 s，末条是 request `0xDF5` 的 `A0`，之后无 `A2/A1`；q27（session `0x23`，1325 s）和 q28 压缩（`0x24`，535 s）也在 `A0` 后停止，而 q26（`0x22`，868 s）长期稳定。q27/q28 的 AI 计时代码使 `gfx_ai_af_readonly_frame` 栈帧从 `0x0c` 增至 `0x2c`（+32 B/帧）并把 AI BSS 增大 12 B；raw 启动时 PMU 路径并未执行，因此不能直接归因于 PMU。已将 AI 运行时回退到 pre-timing 版本（commit `2e50659`，无计时/PMU 探针，`__ai_bss_end=0x0455A4C1`），并新增无解压的 XTS1 稀疏直读 loader：新 stage 652 B，35,217,408 B 紧凑容器（读量比 raw 70.5 MB 少 50.05%），离线重建、21 项 fail-closed 与完整 ffinit 流程测试通过；已用读卡器写入卡并校验/卸载。卡死修复假设仍需长时间运行验证；若仍卡死，重点测 AI/AF 栈余量并二分 tracker/eye 注入路径。详见 [稀疏直读与卡死证据](docs/xt4/evidence/boot-sparse-q29-20270102.txt)。
> - **LUT FILE 紧凑选择页（2027-01-02）**：静态/电影 `LUT FILE` 子表改为原厂 `menu_type=2` 胶片模拟式选择页：顶部 `LUT FILE` 标题、中央当前文件名、右侧 LUT 图标条，保留实时取景且不显示说明框，尽量少遮挡画面。选择移动时立即提交并重载 LUT；需将 `CUSTOM 3D LUT` 设为 `DISPLAY ONLY` 或 `STILLS + DISPLAY` 才应用预览，`OFF` 仍只改文件不应用。真机确认选择/预览正常后，补充父菜单 `IMAGE QUALITY → LUT FILE` 行右侧当前文件名显示：`menu_type=2` 文件行的 `w[1]` 设为当前文件名指针，与选择页中央的 `w[2]` 一致（stock 的 `w[1]` 是父行摘要字段；之前置 0 导致右侧空白）。模拟器已复现 `BW.CUB`/`PORTRA.CUB` 正确显示且选择页回归 PASS。AI、非 AI full-hotswap 和纯 stock-base 构建均通过链接；详见 [选择页证据](docs/xt4/evidence/lut-file-picker-ui-20270102.txt) 与 [父行摘要修复证据](docs/xt4/evidence/lut-file-parent-summary-20270102.txt)。
> - **CUSTOM 3D LUT 默认开启（2027-01-02）**：仍侧 `CUSTOM 3D LUT` 冷启动默认改为 `STILLS + DISPLAY`，`g_film_extension=CUSTOM`、`g_film_mode_still=2`、共享 `mode=2`；LUT task 会自动扫描 `LT1` 并加载首个 `.CUB`，并在加载完成后请求一次原厂胶片刷新，使默认表真正应用到取景和静帧。电影侧保持独立默认 `OFF`。模拟器 `idle_boot`（view1 命中自定义表）、`default_lut_capture`（按快门后 view0/view1 都命中）、`mode_to_custom`、`display_only`、选择原厂黑白自动关闭 LUT、以及紧凑 LUT 选择页回归全部 PASS；`HITS_CUSTOM` 在默认启动时非零。详见 [默认 LUT 开启证据](docs/xt4/evidence/lut-default-stills-display-20270102.txt)。
> - **面部框尺寸随占比更新修复（2027-01-02）**：用户报告面部识别框有时不随面部占比变大。session `0x28` 日志中 5,460 次有效 AI 检测只有 4,843 次产生 `E2` 注入，其中 167 次目标尺寸档位变大（如脸高 131–139 px 需要 128 px 档）却因原厂池非空被跳过；框保持在原厂旧的 102 px 候选上。修复非 tracker 的 `gfx_ai_af_xt4_inject_pool`：同档位原厂池继续保持，不同档位用当前 AI 候选覆盖，空池照常补入；并新增 `tools/test_ai_af_pool_size.py` 验证三种情况均通过。已生成并远程写入 `ai-menu-face`（含默认 LUT STILLS + DISPLAY）新版：`FFBOOT.BIN` `5cebd0c0…e5429`、`FFINIT.BIN` `1d4ea822…5972fb`，8 页/32,960 字节差分 `status=0`，冷启动后验证。详见 [面部框尺寸证据](docs/xt4/evidence/face-box-pool-size-20270102.txt)。
> - **面部框注入顺序修复与输出框 EE 诊断（2027-01-03）**：新日志确认为 session `0x29`（有效 AI 检测 131、`E2` 128、漏注入仅 3；旧 `0x28` 为 5,460/4,843/漏 617），卡上已是最新 pool-size 覆盖版。继续排查发现 face-only（非 tracker）路径在 `gfx_af3_native_eye_result` 中先调用原厂 `pool_read()`、再注入 AI 候选，而原厂在 `pool_read()` 内从池种子派生描述符与输出框几何（tracker 路径是先注入再 `pool_read()`），导致发布框可能仍保持原厂/旧尺寸。已把非 tracker 也改为“先注入、再由原厂 `pool_read()` 派生”，同档位判断只比较 `pool[4]` scale 字节；并为 face-only 构建加入每次请求的 `EE` 输出框日志（count、中心、宽高）供下一轮真机对照。`E0 h` 231–278 px 都落入 256 px 档、`h` 149–180 落入 161 px 档，框仍是 12 档量化；另低置信度帧（q<96）不注入会保持旧档。新增 `tools/test_ai_af_pool_order.py`（inject→pool_read 且原厂读到 AI 候选）PASS，`test_ai_af_pool_size.py`、菜单钩子、`verify_hotswap.py`、稀疏阶段测试均 PASS；已远程写入 9 页/37,076 字节差分 `status=0`（`FFBOOT a88adc84…30feb4`、`FFINIT cc09c7ac…412ab3a`、`HOTSWAP 7c75ffc0…e656`），待冷启动后查看 `EE` 与 `E2/h` 对照。详见 [注入顺序证据](docs/xt4/evidence/face-box-inject-order-20270103.txt)。
> - **SD 卡 LUT（2026-12-29，Phase 1 原型）**：新增独立 `lut.elf` 模块，固定从卡根目录 `A:\LUT.CUB` 自动加载 3D LUT，不新增菜单。已在 FujiMod X-T4 2.12 application-start 模拟器里验证读卡、流式解析/重采样、原厂 LUT 查询取用自定义表，以及**只按快门（S1 半按/S2 全按）不碰菜单**时拍照/录制目标（view 0）与监视/应用目标（view 1）两个 32 KiB 缓冲区都收到该表；静置不做动作时表已读入但不触发重建。**未在真机验证**。详见 [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)。
> - **A/B RAM 热更新（2026-12-29/30，真机验证通过）**：固定跳转表（`0x0089B000..0x0089B7FF`，256 项）和固定热更控制器（`.text @ 0x0089C008`，代码槽上限 `0x3FF8`；元数据/guard 在 `0x0089B800..0x0089B82F`，日志器 guard 仍在 `0x0089C000..0x0089C007`），配套 `HOTSWAP.BIN`（XTH1 容器；Slot A 现有固定地址 AF/眼模块，Slot B 在 `0x04510000` 重定位，128 KiB 槽；当前 Slot B 有 3 个段，含 `0x0452FF00` 的 8 字节探针段；包含两个槽和 dispatch 表）。**默认非 AI 构建的热更新 ABI 为 2**，与 ABI 1 的旧布局不兼容，旧相机应拒绝新容器；AI 菜单构建使用独立 ABI 3、AI 无菜单构建使用独立 ABI 4，二者都带 `gfx_hotswap_compat` 声明；旧 tr10（ABI 2）与 q14 菜单/无菜单 AI 容器不能交叉装载。AF/眼 17 个钩子入口全部经跳转表，LUT 钩子保持固定地址。控制器每约 2 秒轮询：卡根目录有 `A:\HS_NET.TXT` 时通过原厂 Wi-Fi/KASAGO 网络栈连接电脑 TCP 服务（“无线TETHER拍摄固定”连接模式、2.4 GHz AP；不自行初始化射频），否则退回轮询 `A:\HOTSWAP.BIN`。**真机验证通过**：2026-12-29 官方 stock 2.12 fast base（ABI 1 布局）提交后继续记录 14,267 条 AF 事件；2026-12-30 xt4-212 重定基包的 ABI 2 容器（新布局）记录 `B6`（`0x04516c16 → 0x04516c06`，清 XN）、`B7/B8`（Slot B 探针返回 `0x5A`）、`B4`（提交 Slot B），提交后继续记录 926 条 AF 事件，未再卡死。关键修复：清 XN 后必须对修改的 L1 页表项做 D-Cache clean；只清 XN 而不做 D-Cache clean 的版本仍会在 B4 后立即卡死。服务端默认 DISARMED（开机不自动下发），用回车或 `/tmp/xt4-hotswap.arm` 显式触发一次。新布局（跳转表/控制器地址、元数据/guard、Slot B 3 段含探针、ABI 2）已通过构建、离线校验、模拟器热更新回归和真机验证。日志事件 `B0`–`BA`、KASAGO 映射见 [evidence/wifi-symbol-map.txt](docs/xt4/evidence/wifi-symbol-map.txt)，验证记录见 [evidence/hotswap-success-20261229.txt](docs/xt4/evidence/hotswap-success-20261229.txt) 与 [evidence/hotswap-abi2-success-20261230.txt](docs/xt4/evidence/hotswap-abi2-success-20261230.txt)，完整说明见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。LUT.CUB 在本次热换验证中未放入，LUT 路径仍需单独验证。
> - **无线日志拉取（2026-12-29，真机验证通过）**：相机端 v2 轮询协议（`XT4V`/`XT4S`）新增 `cmd=2` SENDLOG；电脑端 `touch /tmp/xt4-hotswap.log`（或交互输入 `log`）触发，相机在下一次轮询时用 FileX 读取当前 AF 日志（构建时传入 logger 固定符号 `gfx_sdlog_active` / `gfx_sdlog_path` / `gfx_sdlog_file_index`，与日志器共用 `card_lock`），通过同一 TCP 连接上传 `XT4L` 头 + 长度前缀分块 + CRC-32；服务端校验后保存为 `artifacts/xt4-wifi-logs/AFxxxxxx-时间戳.LOG`（时间戳为上传时刻）。**真机成功**：保存 `AF000001-20261229-222717.LOG`，162,304 字节，CRC-32 `0xbd4c78e7`；服务端协议另有本地模拟测试。旧 `XT4Q`/`XT4R` 协议仍兼容。相机保持 Slot A，除非另行触发了容器下发。
> - **页差分更新 base（2026-12-30，真机验证通过）**：协议 v2 增加 `cmd=4`。服务端 `--delta-file` 指向差分包（默认 `/tmp/xt4-sdota-delta.bin`），`--delta-trigger-file` 默认 `/tmp/xt4-hotswap.delta`；`touch /tmp/xt4-hotswap.delta` 或输入 `delta`/`patch` 触发一次。相机逐页读旧页并校验 CRC（不匹配返回 status 9），接收并校验新页，用 mode 2 随机写、close 前 seek 回原 EOF，再用独立 mode 0 回读校验；进度以 `TXUP` 帧实时回传，结果记 `0xB9` 并回传状态。**v16→v17 真机验证：24,728 字节、6 页、status=0；关机后 Fn1 + 后拨轮冷启动 v17，日志 `0xBD a=0x00111601`；Mac `diskutil verifyVolume` 退出码 0，卡上大写 `FFBOOT.BIN`（`88c96fe2…43622b`）/`FFINIT.BIN`（`2e0c8f3c…49ba5a`）与目标一致。** 旧整包 SD_OTA（`cmd=3`，约 70.5 MB）仅保留历史验证；卡损坏的根因是 exFAT 小写 NameHash，而非单纯传输中断。
> - **最新 xt4-212 重定基构建（当前 v17，2026-12-30）**：在 xt4-212-patcher / X-T4-SDboot 2.12 base（保留 REALA ACE / NOSTALGIC Neg. 等附加胶片模拟）与 openfugaku fast-read `ffinit` 上，叠加安全 FULL AF/眼、日志、LUT 菜单、A/B 热更新、无线拉日志和页差分。**已真机冷启动运行；v16→v17 页差分 status=0，启动日志 `0xBD a=0x00111601`；卡文件系统 `verifyVolume` 退出码 0。新布局 ABI 2 A/B 热换此前已真机通过；真机胶片模拟菜单已确认出现 REALA ACE / NOSTALGIC Neg.**；LUT 与热更新同时使用仍待单独确认。

## 当前测试包

> 仓库不附带预构建固件包；下面列出的 `artifacts/` 只是本地历史实验产物，被 `.gitignore` 忽略、clone 后不存在。请用自己的构建产物；历史差分包只适用于其对应的旧 base，不能直接更新当前卡。

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

**当前推荐：`artifacts/xt4-2.12-hotswap-experimental/`**（**v17**：xt4-212 base + fast `ffinit` + 安全 FULL AF/眼 + logger + LUT 菜单 + 固定跳转表/热更控制器 + 局域网 TCP + 无线日志拉取 + 页差分）。包内包含 `ffboot.bin`、`ffinit.bin`（**拷到卡上时实际文件名必须是 `FFBOOT.BIN` / `FFINIT.BIN` 大写**）、`HOTSWAP.BIN`、`sdota-delta.bin`（v16→v17）、`HS_NET.TXT`、`HS_NET.TXT.example`、`LUT.CUB`、`README.txt`、`SHA256SUMS`、`build-report.json`、`rollback.json`：

- `ffboot.bin` SHA-256：`88c96fe26c182018364b7f7dc0675e1fce313fc52c707694412707e68243622b`（v17，构建标记 `0x00111601`）
- `ffinit.bin` SHA-256：`2e0c8f3c8dc19652eb8540ae6d4fe972729d808a1c17ab4ecac053404349ba5a`
- `HOTSWAP.BIN` SHA-256：`b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd`
- `sdota-delta.bin` SHA-256：`702faf7756824b3373c66c28b69ec6af412f6af2d98869ca446fb8ae73d3a7cd`（24,728 字节、6 页）

用法：卡根目录放 `FFBOOT.BIN`、`FFINIT.BIN` 和改好 IP 的 `HS_NET.TXT`（例如 `192.168.0.100:18765`，写运行服务端电脑的局域网 IP；可从 `HS_NET.TXT.example` 复制修改）；LUT 文件放在 `LTn/` 子目录（例如 `LT1/BW.CUB`），由 IMAGE QUALITY 菜单选择。相机用 Fn1 + 后拨轮 SD 冷启动，并先按原厂方式连接 2.4 GHz Wi-Fi、选“无线TETHER拍摄固定”。电脑运行：

```sh
PYTHONUNBUFFERED=1 python3 tools/hotswap_server.py \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN --port 18765 \
  --delta-file artifacts/xt4-2.12-hotswap-experimental/sdota-delta.bin \
  --delta-trigger-file /tmp/xt4-hotswap.delta
```

若后续重新构建，将 `--container` 指向新的 `HOTSWAP.BIN`（或用新文件覆盖当前路径）；服务端每次请求都会重新读取容器。

服务默认 DISARMED；按回车或 `touch /tmp/xt4-hotswap.arm` 下发一次容器，`touch /tmp/xt4-hotswap.log` 或输入 `log` 拉取一次日志（保存到 `artifacts/xt4-wifi-logs/`）。页差分单独触发：`touch /tmp/xt4-hotswap.delta` 或输入 `delta`/`patch`；默认 `--delta-file` 为 `/tmp/xt4-sdota-delta.bin`，本包验证时显式指向 `sdota-delta.bin`。差分包必须与卡上当前 base 完全匹配；**当前包内 `sdota-delta.bin` 只适用于 v16 基底 → v17 目标，不能直接用于已运行 v17 的卡**。用 `tools/make_sdota_delta.py` 生成新差分包。写入成功后相机仍运行旧 RAM 镜像，必须关机后 Fn1 + 后拨轮冷启动才加载新 base。旧整包 SD_OTA（`cmd=3`，`touch /tmp/xt4-hotswap.sdota`）保留历史验证，不再推荐。

- **验证状态**：v17 `sh build_arm.sh`、`verify_xt4_hooks.py`、`verify_hotswap.py`、`test_hotswap_sdota.py`（含页差分成功与 base 不匹配）、`test_hotswap_protocol.py`（含 cmd=4）均通过；真机 v16→v17 页差分 status=0，Fn1 + 后拨轮冷启动成功，启动标记 `0x00111601`，卡文件系统和大写文件哈希正确。A/B ABI 2 热换此前真机通过。证据见 [sd-delta-v16-v17-20261230.txt](docs/xt4/evidence/sd-delta-v16-v17-20261230.txt)；完整根因、协议和操作见 [SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md)。
- **注意**：网络传输是明文 TCP + CRC32，XTH1/TCP、页差分和 SD_OTA 都无认证/加密，仅限可信局域网。页差分只改 SD 卡上的 `FFBOOT.BIN`/`FFINIT.BIN` 中变化的页，不写机内闪存；多页更新仍非原子事务、无自动回滚，写入中断可能留下混合页，需关机后用读卡器恢复完整 base。在线热换只存在 RAM，重启回到 SD 卡版本。

**胶片全入口/实时取景刷新/专用图标/DISPLAY ONLY/BKT/RAW/元数据实验包（v37，仅模拟器/指令级验证；v32 真机已用，v37 待真机复测）**：`artifacts/xt4-2.12-film-allslots-experimental/`，包含默认 `ffboot.bin`/`ffinit.bin`、可选 X-M5 `ffboot-xm5.bin`/`ffinit-xm5.bin`、`HOTSWAP.BIN`、`LT1/BW.CUB`、README/SHA256SUMS、默认/变体 build-report 与 rollback。默认 `ffboot.bin` SHA-256 为 `e236431e36d6ef742bf124a0947db9466aec12c299df11540f9eaf72e129c254`，`ffinit.bin` 为 `b144349b0eb0517ed74f6e1848d12ee518e33e75f07a80ad1761866f6e7731eb`；X-M5 成对文件为 `7bf4527a517dad0eced624447b47e65807ade6141559977e4170c2299e649de6` / `4eb55245eefe26f304a9936ec54c52c8c8aeca84219a442f61d026c38861e6dc`。模拟器九场景与指令级验证边界、未完成项见 [FILM-SIM-EXTRA-SLOTS.md](docs/xt4/FILM-SIM-EXTRA-SLOTS.md)。旧 v18 包 `artifacts/xt4-2.12-film-slots-experimental/` 保留作历史对照。

旧的 P0 安全包 `artifacts/xt4-2.12-af-full-log-safe-p0-experimental/`（及同名 `.zip`）仍保留作纯安全 FULL 对照，不含热更新/LUT/无线日志拉取：

- `ffboot.bin` SHA-256：`e6a7031324f98bb5cd41ee3c8cb21e7925cfc63c9634c2749695a40f43685ee7`
- `ffinit.bin` SHA-256：`b8289786157b9a7ed6b6002d8ed6eafc10b38fbda28f12d3f93946bdca77d2a6`
- ZIP SHA-256：`0a8199fe50ade4e5a434f646c62a3bd08622681f731a8aaf1c55a877684442d7`

该包只包含安全 FULL 功能（原厂眼结果 + 空候选补救），不包含主动第四窗、5 个高地址或场景重捕保护；**不是 AFC 抽搐修复版**。

P0 前的旧实验包（旧修正版安全包、旧 AFC 稳定实验包、全量 v1、默认/日志/眼模型基线包、v2）及旧构建日志均已从 `artifacts/` 清理，不应再使用；如需对照可按对应 git 提交重建。当前 `artifacts/` 还保留早期快速启动/LUT 实验包、`xt4-emulator/` 模拟器证据、`xt4-card-logs-backup-20261229/` 真机卡日志备份和 `xt4-wifi-logs/` 无线拉取日志（均为本地忽略产物）。

早期快速启动实验包（openfugaku Fast SD read base + 安全 FULL + 日志 + `lut.elf`，该包本身为模拟器验证；基于官方 stock 2.12，不含 xt4-212 附加功能）：

- `artifacts/xt4-2.12-lut-fastboot-experimental/`（及同名 `.zip`，包内 `README.txt` 有完整用法/恢复说明）
- `ffboot.bin` SHA-256：`cc58c18d2e5da1a72a18f7eecfae328221b22451e660b837966ec1807f39e791`
- `ffinit.bin` SHA-256：`5b4e2f67de1383f17c4ccc5bfecfc5fa349c7ed2720506fe915f3347db9d73b2`
- 与 `xt4-2.12-lut-phase1-experimental` 的 `ffboot/ffinit` **不可混用**；详细原理与验证边界见
  [docs/xt4/SD-BOOT-SPEED.md](docs/xt4/SD-BOOT-SPEED.md) 与
  [docs/xt4/evidence/sd-fastboot-phase1.txt](docs/xt4/evidence/sd-fastboot-phase1.txt)。

LUT Phase 1 原型实验包（安全 FULL + 日志 + `lut.elf`，**模拟器验证、真机未验证**）：

- `artifacts/xt4-2.12-lut-phase1-experimental/`（及 `ffboot.bin`/`ffinit.bin`/`README.txt`/`SHA256SUMS`）
- 用法：同卡根目录放 `ffboot.bin`、`ffinit.bin` 和可选的 `LUT.CUB`；详见包内 `README.txt`
  与 [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)。

## 当前版本能力

### AF/眼搜索增强

- 190 主链、AF 区域几何、三窗局部搜索、trust/recovery 和坐标回映。
- 快速眼重采样、36 窗缺眼补搜和缺失眼重试。
- GFX100S 眼排序模型：12 棵树、`accept=7000`、`margin=0`，只读数据在 `0x0089A000`，代码在 `0x00899000`；由 `tools/build_eye_model.py` 从 `configs/eye-ranker.json` 和当前 `logger.elf` 自动构建，不再手工改地址。
- 空候选补救：原厂候选池为空时，从原厂原始候选中选择满足 `threshold + 1/8 threshold` 余量的最高分候选，写回一个种子；事件 `0xA8`。
- A/C 分类器阈值（可选候选）：已定位 X-T4 2.12 的 P/A/B/C 描述符为 `0x026a3b14/0x026a3a00/0x026a3aa0/0x026a3a40`（检测器初始化 `0x024caa18` 实际引用），低 RAM 模型数据与 GFX100S 2.13 的 A/C 表一致。`GFX_AF3_AC48=1` 时在 AF init 中只把 A/C 组门槛减 48（下限 -2048），P/B 不变，带模型签名校验/幂等保护，并记事件 `0xAE a=状态 b=10`（0 已应用、1 已应用过、2 模型不符不写）。默认 v17 不启用；模拟器已通过（6153 个门槛全部按预期变化、启动/显示正常），**尚未做真机检出率/误框 A/B**。详见 [docs/xt4/AF-AC48-THRESHOLDS.md](docs/xt4/AF-AC48-THRESHOLDS.md)。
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
| `0xAB` | 眼排序模型采用结果（坐标可与原厂相同） | a/b=模型眼点，c=second score，d=best/count |
| `0xAE` | AC48 分类器门槛状态（仅 `GFX_AF3_AC48=1`） | a=0 已应用 / 1 已应用过 / 2 模型不符未写，b=检查的组数（10），c/d=0 |

`0xA5/0xA6/0xA7` 只有在第四窗真正被进入并成功写出/匹配时才会出现；P0 安全构建已不编译第四窗，日志中应为 0。2026-12-29 热更新真机日志（`artifacts/xt4-card-logs-backup-20261229/run-3/AF000001.LOG`，共 16,302 条事件）中未出现 `0xA5–0xA7`/`0xA9`。`0xA9` 是 v2 新增过的第四窗门控事件，已随 v2 代码回退移除。

热更新/网络/日志拉取/页差分诊断事件 `0xB0`–`0xBA`、`0xBD` 也写入同一日志（`B6` 页表 XN 处理、`B7/B8` Slot B 探针、`B4` 提交；`0xB9` 为整包 SD_OTA 或页差分结果，a=状态、b/c=ffboot/ffinit 长度；`0xBA` 为 SD_OTA 写失败细节；`0xBD` 为启动构建标记，a=marker、b=ABI）。字段见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。

### A/B RAM 热更新、无线日志拉取与页差分

- 固定跳转表 `0x0089B000..0x0089B7FF`（256 项）、固定控制器 `.text @ 0x0089C008`（代码槽上限 `0x3FF8`，当前 `0x3BE4`）；控制器元数据/guard 在 `0x0089B800..0x0089B82F`，日志器 guard 保持 `0x0089C000..0x0089C007`。Slot A 为现有固定地址 AF/眼模块，Slot B 是同一份 AF/眼源码在 `0x04510000` 的 128 KiB 重定位；`HOTSWAP.BIN`（XTH1）包含两个槽和 256 项 dispatch 表，当前 Slot A 4 段、Slot B 3 段（含 `0x0452FF00` 的 8 字节探针段）。AF/眼 17 个入口经跳转表，LUT 钩子保持固定地址、不参与热换。共享 AF BSS 固定在 `0x04340000`，控制器 BSS 在 `0x044E0000..0x044E6C48`。
- 传输：`A:\HS_NET.TXT` 存在时，相机每约 2 秒经原厂 Wi-Fi/KASAGO 连接电脑 TCP 服务（“无线TETHER拍摄固定”、2.4 GHz AP；不自行初始化射频）；否则轮询 `A:\HOTSWAP.BIN`。`HS_NET.TXT` 存在时 SD 路径被禁用。协议 v2 为 `XT4V`/`XT4S`，`cmd=0/1/2/3/4` 分别表示无更新、容器、上传日志、整包 SD_OTA（历史）、页差分；旧 `XT4Q`/`XT4R` 仍兼容。
- 服务端 `tools/hotswap_server.py` 默认 DISARMED；`touch /tmp/xt4-hotswap.arm` 或回车触发一次容器下发，`touch /tmp/xt4-hotswap.log` 或输入 `log` 触发一次当前 AF 日志上传；`touch /tmp/xt4-hotswap.delta` 或输入 `delta`/`patch` 触发一次页差分。`--delta-file` 默认 `/tmp/xt4-sdota-delta.bin`，`--delta-trigger-file` 默认 `/tmp/xt4-hotswap.delta`；服务端发送 32 字节头与逐页记录，实时打印 `TXUP` 进度并等待最终状态。旧整包 SD_OTA 的 `touch /tmp/xt4-hotswap.sdota` 或输入 `sdota`/`ota`/`base` 保留作历史验证。每次请求重新读取容器/差分文件。成功提交后写 `HSxxxxxx.TXT`（`XTH1 OK slot=...`，`segs` 为目标槽段数，当前 Slot B 为 3）。
- 相机侧日志上传：FileX 读取当前 logger 文件（构建时传入 `gfx_sdlog_active` / `gfx_sdlog_path` / `gfx_sdlog_file_index`，与日志器共用 `card_lock`），上传 `XT4L` 头 + `[len][data]...` + 结束标记 + CRC-32；服务端保存到 `artifacts/xt4-wifi-logs/AFxxxxxx-<上传时间戳>.LOG`。日志拉取不会切换槽位。
- 页差分相机侧：收到 `cmd=4` 后读 32 字节头（magic `XTDL`、版本 1、两项长度与目标 CRC32、记录数、reserved=0），随后逐条读 20 字节记录头与 `length` 字节新页。每页用 mode 0 读旧页校验旧 CRC（不匹配 status 9）；接收后校验新页 CRC（不匹配 status 10）；用 mode 2 随机写、close 前 seek 回原 EOF；再用独立 mode 0 回读校验（不匹配 status 11）。`TXUP` 进度帧记录每阶段；结果记 `0xB9` 并回传 4 字节状态（0 OK、1 锁、2 盘、3 网络、4 头、5 打开、6 seek/read、7 写、8 close、9 旧页 CRC、10 新页 CRC、11 回读 CRC、12 记录非法）。**卡上的 `FFBOOT.BIN` / `FFINIT.BIN` 必须是大写目录项**；小写项会触发原厂 FileX 的 exFAT NameHash 写回 bug。旧整包 SD_OTA（`cmd=3`）仍为 mode 1 整文件覆盖、边收边 CRC、无整文件回读，不再推荐。
- 验证状态：热更新（`B6` 清 XN、`B7/B8` 探针、`B4` 提交）和无线日志拉取已在真机通过。当前 v17 的 `verify_xt4_hooks.py`（10 trampoline + 16 direct BL + 1 fixed patch）、`verify_hotswap.py`、`test_hotswap_sdota.py`（含 `hs_net_delta` 成功与 base 不匹配 status 9）和 `test_hotswap_protocol.py`（含 cmd=4）通过；**v16→v17 页差分真机 status=0，冷启动 `0xBD a=0x00111601`，卡 `verifyVolume` 退出码 0、大写目录项和哈希正确**。旧整包 SD_OTA 的 status=0 成功记录保留为历史，其多次失败现象由 exFAT NameHash bug 解释。完整布局/协议/风险见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md) 与 [docs/xt4/SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md)。

### SD 卡 LUT（Phase 1 原型）

- 新增 `firmware/native_lut.c`，构建为 `build/lut.elf`；不改变 AF/眼模块。
- 当前热更新包中的 `lut.elf` 仍通过固定地址钩子工作，LUT 钩子不参与热换；热更新真机验证时未放 `LUT.CUB`，与热更新同时使用的 LUT 路径尚待真机验证。
- 卡根目录放 **`LUT.CUB`**（把 `.cube` 改名为 `.CUB`）。文本 3D LUT，`LUT_3D_SIZE` 16..65、
  输入域 0..1、文件不超过 8 MiB；格式与 GFX100S-3000LUT 的 `.CUB` 规则相同。
- 开机后第一次原厂 LUT 查询时惰性创建任务 202（优先级 13，8 KiB 栈）；**一次 open、循环 read 8 KiB、
  一次 close**，流式重采样到 16×16×16、12-bit 硬件表（32 KiB）。每个异步阶段前检查驱动映射与
  原厂挂载状态（`0x01279528` 返回 4）；超时/close 失败/拔卡时放弃本次并停止再用卡。
- 与 SD 日志器共用 `firmware/card_lock.h` 的单文件互斥门（ffboot 零间隙 `0x00897F78`）：两者最多
  只有一方打开文件，给原厂存图保留第二个句柄；拿不到锁时日志跳过本批、LUT 稍后重试。
- 通过 7 个直接 BL 钩子把该表暴露成“原厂数量之外的一个自定义 LUT id”（运行时从
  `0x0172B364` 读原厂数量）。表就绪前全部透传原厂；就绪后原厂 LUT 查询会取用我们的表。
- **黑白测试 LUT**：仓库提供 [`luts/BW.CUB`](luts/BW.CUB)（33³、Rec.709 luma，R=G=B=Y，
  每个节点都去色），由 [`tools/gen_bw_lut.py`](tools/gen_bw_lut.py) 生成（`--size/--coeff/--out`）；
  Phase 1 实验包内也附带同内容 `LUT.CUB`。已在模拟器里验证：970,388 字节 33³ 文件可读入，
  重采样后的 16³ 表所有节点 R=G=B 且端点/纯红节点数值正确。
- LUT 机制的参考仓库是 [kevin-hoomes/GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)
  （GPL-2.0-only）：SD 卡读取状态机、流式 `.cube` 解析/重采样、`LT1..LT64` 命名规则与硬件 LUT 路由思路
  均来自它；本项目的移植详情见 [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)。
- 已知限制：无菜单/无目录枚举，不支持 `LT1..LT64` 多文件选择；不区分仅显示/照片+显示；
  不针对 F-Log/HLG 特殊处理；**未在真机验证**。
  在项目当前使用的 X-T4-SDboot（xt4-212-patcher 改版）base 上，新增的 NOSTALGIC Neg./REALA ACE
  仍使用它们自己的 LUT 2/3，标准胶片模拟使用 `LUT.CUB`。

### 构建与钩子

安全 FULL 默认构建安装：

- 10 个 trampoline；
- 9 个直接 BL（init、box、timer_create、3 个 timer_cancel、eye_resample、eye_select、eye_result）；
- 1 个固定补丁（眼工作窗 40→36）。
- 另有 7 个 LUT 直接 BL 钩子（`lut_*`，见 `configs/xt4-2.12-hooks.json` 与 `docs/xt4/SD-LUT-PHASE1.md`）；
  `eye_result` 在默认非 FULL 构建中按原逻辑可选跳过。
- 热更新构建（`GFX_HOTSWAP=1`）将 AF/眼 17 个钩子入口改为经固定跳转表（`0x0089B000`，256 项），控制器固定在 `0x0089C008`（代码槽上限 `0x3FF8`），并生成 `HOTSWAP.BIN`（同时编入整包 SD_OTA 与页差分接收路径）；LUT 钩子仍为固定地址。完整布局与钩子约束见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。

布局（P0 安全 FULL / 热更新构建，无 `.eye4` 段）：

- AF `.text @ 0x890000`，大小 `0x413c`；AF `.bss @ 0x04340000`，大小 `0x18f195`，在 ffboot 之外并由 `gfx_af3_native_init()` 清零；`.zerobss` 精确声明该范围；`.af3features` 在 `0x89A930`。
- 眼模型 `.text @ 0x899000`（`0x588`），`.eye_model @ 0x89A000`（`0x898`），`.modulemeta/.logdeps @ 0x89A8A0/0x89A8B0`；眼缺眼补搜 `.text @ 0x898000`，`.modulemeta @ 0x89A8C0`。
- 日志器 `.text @ 0x895000`（含 rodata/`.zerobss` 的首个装载段 `0xdf0`，到 `0x895DF0`；`gfx_sd_log_init @ 0x895010`、`gfx_sd_log_emit @ 0x895A58`）；`.modulemeta @ 0x895F40`，外部 BSS `0x044D0000..0x044D8890`，guard 在 `0x0089C000..0x0089C007`。日志器 I/O 与 LUT 共用 `0x00897F78` 的三态单文件锁。
- LUT 模块 `.text @ 0x896000`（`0x1C6F`），`.modulemeta @ 0x897F00`，`.zerobss @ 0x897F10`，
  `.bss.cardlock @ 0x897F78`（共享锁），guard `0x897F80..0x897FCC`；外部 BSS `0x04500000..0x0450C120`（32 KiB 表 + 8 KiB 堆栈/读块 + 解析状态），由 `gfx_lut_ensure_started()` 清零。
- AF 元数据 `0x89A900/0x89A910/0x89A920/0x89A930`，避开 AF 模块内第一个钩子桩 `0x894C00`。
- 热更新：跳转表 `0x0089B000..0x0089B7FF`，控制器元数据/guard `0x0089B800..0x0089B82F`（初始化 guard `0x0089B800`、`.modulemeta` `0x0089B810`、`.zerobss` `0x0089B820`），控制器 `.text @ 0x0089C008`（当前 `0x3BE4`，上限 `0x3FF8`），BSS `0x044E0000..0x044E6C48`；日志器 guard 仍在 `0x0089C000..0x0089C007`。`HOTSWAP.BIN` 含 Slot A 现有固定地址模块和 Slot B `0x04510000..0x0452FFFF` 重定位；当前 Slot B 有 3 段（含 `0x0452FF00` 探针段）。

## 真机测试结果

### 全量 v1 真机日志

全量 v1（旧包已清理；第四窗 + 空候选补救 + 眼模型 accept=7000）在真机上产生日志：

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
- 眼模型由 `build_eye_model.py` 自动构建；`.text` 大小 `0x588`、`.eye_model` 大小 `0x898`，两者与真机验证过的旧眼模型逐字节一致，差异仅在新增的 `.modulemeta` 和 `.logdeps` 元数据。`.logdeps` 中的 `gfx_sd_log_init/gfx_sd_log_emit` 由构建脚本从当前 `logger.elf` 自动写入（当前为 `0x895010/0x895A58`；加入共享卡锁后日志器代码变长，旧地址 `0x8958BC` 仅见上方历史真机记录）。
- 构建器负向测试确认拒绝：旧版无 `.modulemeta` 眼模型、旧眼模型日志地址 `0x8958A8`、日志眼模型缺 logger、日志眼模型配无日志 AF、AF 无 `.af3features`、安全 AF 夹带 `.eye4`/第四窗符号等错误组合。
- P0 安全包构建成功并打包：`ffboot.bin` SHA-256 `e6a7031324f98bb5cd41ee3c8cb21e7925cfc63c9634c2749695a40f43685ee7`，`ffinit.bin` SHA-256 `b8289786157b9a7ed6b6002d8ed6eafc10b38fbda28f12d3f93946bdca77d2a6`。
- P0 安全镜像在模拟器中启动到拍摄界面，无 failure；执行人脸检测 + S1 动作后日志环只有 AF `0xA0/0xA2/0xA1` 事件，未出现 `0xA5–0xA7/0xA9`（旧 v1 镜像在同样模拟器高地址为 0 时会产生 `0xA5`），说明主动第四窗路径已从安全构建移除。
- v2 的 Unicorn 定向测试曾验证 `gfx_af3_native_fourth` 能发出 `0xA9/0xA5`（stage=3），但这只证明逻辑可执行，不代表真机安全；该路径已被回退。

### 0824 真机日志（AFC 平移时缩放抽搐）

- 共 16,804 条事件，序列连续；5,277 个完成请求里 SDK 命中 1,956 次（37.1%）。
- 事件类型：`0xA0` 5,330、`0xA2` 5,317、`0xA1` 5,277、`0xAA` 733、`0xAB` 143、`0xA8` 2；没有 `0xA5–0xA7` 或 `0xA9`（第四窗本地状态未启用）。
- 143 次眼模型改选全部是 `same` 或 `zero->new`，没有 `nonzero->diff`；眼模型没有把已有眼点改到另一个位置，因此不是这次抽搐的来源。
- 在已经连续 SDK 命中的阶段，仍有大量 `local↔main` 切换：37 次 `local→main` 和 46 次 `main→local` 发生在上一帧 `SDK>0` 之后。先前曾把全部切换归因于 `scene_plan`（换人重捕），但正常三窗反馈在连续 `raw=0,sdk>0` 时也能双向切窗，日志又没有记录切窗原因，因此**抽搐根因尚未证实**，不能认定 `scene_plan` 是唯一来源。
- 取景显示本身没有被我们的代码缩放；切换检测输入窗口可能改变人脸框/眼点的稳定性，AF-C 连续对焦时镜头来回找焦可能产生对焦呼吸，表现为整个画面缩放抽搐，但这一因果链仍需同场景 A/B 验证。
- 上一轮基于场景重捕推测构建的 AFC 稳定实验包属于 P0 前版本，既未证明能消除抽搐，又保留了 BLOCKER-01 的第四窗路径，已清理。P0 安全包把场景策略和主动第四窗一起编译掉，只用于安全与回归验证；AFC 抽搐修复需要后续单独加切窗原因日志、修正三窗/探测窗状态机并做 A/B。

### A/B 热更新与无线日志拉取真机日志（2026-12-29，官方 stock fast base）

- 热更新：相机通过“无线TETHER拍摄固定”连接服务端，下载容器并提交 Slot B。日志记录 `B6`（L1 表项 `0x04516c16 → 0x04516c06`，清 XN）、`B7`（即将调用 Slot B 探针 `0x0452FF00`）、`B8`（探针返回 `0x5A`）和 `B4`（提交 Slot B）；提交后继续记录 14,267 条 AF 事件，未再卡死。`HS000001.TXT`：`XTH1 OK slot=1 segs=00000003 gen=B1B6904A crc=41368EF3`。
- 关键修复：修改 L1 页表项后必须先做 D-Cache clean，再执行 TLBIALLIS/TLBIALL；只清 XN 而不做 D-Cache clean 的版本在真机 B4 后立即卡死。若省略 XN 清除，Slot B 不可执行。
- 无线日志拉取：真机上传成功，保存 `artifacts/xt4-wifi-logs/AF000001-20261229-222717.LOG`（162,304 字节，CRC-32 `0xbd4c78e7`）；服务端协议另有本地模拟测试。
- 上述热更新的最早真机证据记录在 [docs/xt4/evidence/hotswap-success-20261229.txt](docs/xt4/evidence/hotswap-success-20261229.txt)（当时 `ffboot` SHA-256 `6741ebbd…`、`ffinit` `a1b8febc…`）；无线日志拉取随后在同一官方 stock 2.12 fast base 系列构建上通过。**当前 xt4-212 重定基包的新布局 ABI 2 热换另见 [docs/xt4/evidence/hotswap-abi2-success-20261230.txt](docs/xt4/evidence/hotswap-abi2-success-20261230.txt)：`B6/B7/B8/B4` 通过，提交后继续 926 条 AF 事件；旧整包 SD_OTA 写卡和 v16→v17 页差分也已在真机通过。**

### 仍然需要真机确认

- 当前新布局（跳转表 `0x0089B000`、控制器 `.text` `0x0089C008`、元数据/guard `0x0089B800..0x0089B82F`、Slot B 3 段含 `0x0452FF00` 探针）已真机验证冷启动、A/B 热换、`B6/B7/B8/B4`、探针/XN 和日志连续记录（926 条后续事件）；`HS*.TXT` 待取出卡核对；
- 页差分已真机验证：`FFBOOT.BIN`/`FFINIT.BIN`、6 页/24,728 字节、逐页旧/新 CRC 与回读、`0xB9 status 0`、冷启动 `0xBD a=0x00111601`、`verifyVolume` OK；仍需覆盖错误 base、断网/断电恢复、错误页 CRC 等失败路径；
- 页差分写入中断/掉电后的混合页恢复流程；整包 SD_OTA 不再作为日常更新路径；
- xt4-212 重定基包（xt4-212 `ffboot` + fast `ffinit`）的 AF/眼长时间稳定性、反复 A/B 热更新；
- fast `ffinit` 的实际冷启动耗时（官方 stock fast base 已冷启动成功，但未计时）；
- 热更新与 `LUT.CUB` 同时使用；LUT 在真机上的出图/缓存/句柄行为；
- 退出“无线TETHER拍摄固定”后继续拍摄、长时间运行、反复热更新、断线重连和坏容器拒绝；
- 安全版的真实 tick 时间戳在长时间运行和写卡后的表现；
- v2 卡死的精确位置（需要带强制 flush 的第四窗诊断版本）；
- 长时间、AF-S/AF-C 切换、低光、连拍、录像、误检、写卡故障等。

## 未完成

- **v17 与页差分验证**：v17 已真机冷启动运行；v16→v17 页差分（6 页、status 0）后重新冷启动成功，卡 `verifyVolume` OK、大写文件名与哈希正确。新布局 ABI 2 A/B 热换此前已通过。仍需验证 fast `ffinit` 实际启动耗时、LUT 菜单显示/出图与热更新同时使用、页差分失败/恢复路径和长时间稳定性。
- **A/C 分类表门槛调整**：已定位 X-T4 的表并实现可选 `GFX_AF3_AC48=1` 候选（模拟器验证、默认不启用）；仍需真机 A/B 判断检出率、侧脸与误框变化；未验证前不要把 AC48 当成默认安全版。见 [AF-AC48-THRESHOLDS.md](docs/xt4/AF-AC48-THRESHOLDS.md)。
- **原厂菜单开关“开启增强对焦”**：尚未实现。新增原厂菜单项需要设置注册表、菜单布局、文本/图标、设置存储和 AF 运行时旁路；当前增强逻辑是按编译时开关接入多个钩子的，简单加一个 UI 项并不等于能可靠还原原厂行为。
- **完整菜单 UI 验证**：openfugaku-tools 的 X100V 65:24 研究给出了在 XP4 SD 卡上新增原生菜单行/文本/图标/保存链的参考，但 X-T4 的菜单资源、可用性数组和设置 RAM 还没有按该流程逐层验证。
- **第四窗安全启用**：v2 的本地第四窗路径在真机卡死，当前已回退；后续需要在明确卡点、增加 flush 诊断并修复内部眼搜索调用后再单独启用。
- **AFC 抽搐与已知待修问题**：切窗原因日志、场景/508 探测状态机、`s->sdk` 可信判断、上下文锁覆盖、定时器句柄生命周期、输入尺寸校验、DMA cache line 清理、日志尾批/丢失统计等问题尚未修复；在完成同场景 A/B 前，P0 安全包不能视为 AFC 抽搐修复版。

## 构建与检查

仓库不提交/上传修改好的固件；请在本地使用跨平台一键命令构建（只需 Python 3 标准库 + LLVM `clang` 和 `ld.lld`，不依赖 `sh`/`awk`/Homebrew 固定路径）：

```sh
python3 tools/build_firmware.py --base-dir /path/to/base
```

Windows 使用 `py tools\build_firmware.py --base-dir C:\path\to\base`。`base` 目录需包含用户自备的 `ffboot.bin`/`ffinit.bin`（也识别大写 `FFBOOT.BIN`/`FFINIT.BIN`），也可用 `--base-ffboot`、`--base-ffinit`。默认 `ai-menu` profile 生成安全 FULL + A/B 热更新 + AI AF/菜单 + Fn/Q 快捷键 + LUT 延迟加载的本地镜像到 `artifacts/xt4-ai-menu/`，产物目录已被 `.gitignore` 忽略；另有 `ai-no-menu`、`full-hotswap`、`full`、`default` profile，详见 [README.md](README.md) 第三节。可加 `--output` 指定新目录、`--stock-ffboot` 恢复原厂胶片资源、`--clang` 指定 LLVM；输出目录已存在时不会覆盖。

`--stock-ffboot` 可选：不提供时保留 base 自身的胶片资源；要复现当前 AI 菜单实验包的资源恢复结果，请同时传入官方 2.12 `ffboot.bin`。以下 `sh build_arm.sh` 步骤保留给 POSIX 高级/实验构建：

构建器也会自动识别纯原厂 X-T4 2.12 fast base（openfugaku 生成的 `938c8a21…6267a`）：此时自动启用 `stock_base` 模式，保留原厂胶片/RAW 菜单并构建 AI AF、Fn/Q、LUT、日志和热更新，不安装 xt4-212 专属的额外胶片槽位/图标。本仓库目前只生成 SD 卡启动/热换/SD_OTA 文件，不生成可直接写机内闪存的 `FWUP0024.DAT`，也不写机内闪存。
纯原厂 stock 模式离线验证见 [docs/xt4/evidence/official-stock-base-20270102.txt](docs/xt4/evidence/official-stock-base-20270102.txt)。

```sh
sh tools/run_checks.sh
```

默认构建输出：

- `build/af3.elf`：不含日志的默认对照。
- `build/af3-log.elf`：日志 AF 变体（调用 `gfx_sd_log_init`，trace 写入 `gfx_sd_log_emit`）。
- `build/logger.elf`：独立日志器和事件环；已启用 `GFX_SD_LOG_RTOS_CLOCK`。
- `build/lut.elf`：Phase 1 SD 卡 LUT 加载模块（固定 `A:\LUT.CUB`）；`build_xt4_image.py` 的 `--lut-elf` 默认即此文件。
- `build/eye_flow.elf`、`build/eye_window36.elf`：眼模块（基线眼模型为空，默认用于对照）。
- `build/eye_flow_model.elf`、`build/eye_flow_model_log.elf`：可复现眼排序模型 accept=7000；后者从当前 `logger.elf` 自动取日志入口并带 `.logdeps`。

全量构建：

```sh
GFX_AF3_FULL=1 OUT=/tmp/xt4-full-build sh build_arm.sh
```

安全 FULL + A/B 热更新构建（要求 `GFX_AF3_FULL=1`）：

```sh
GFX_AF3_FULL=1 GFX_HOTSWAP=1 OUT=/tmp/xt4-hs-build sh build_arm.sh
```

输出包含 `/tmp/xt4-hs-build/HOTSWAP.BIN`、`hotswap.elf`、`slot_b.elf`。热更新布局/配置见 `configs/xt4-2.12-hotswap.json`、`configs/xt4-2.12-hotswap.ld` 与 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。

安全全量构建（默认的 `GFX_AF3_FULL=1`）只定义 `GFX_AF3_REARM` 和 `GFX_AF3_EMPTY_RESCUE`，链接 `firmware/native_xp4_empty_rescue.c`；它不定义 `GFX_AF3_FOURTH` 和任何 GFX 高位地址，AF ELF 中也没有 `.eye4` 段。链接脚本为 `configs/xt4-2.12-full.ld`。

主动第四窗是显式实验开关，不参与安全构建：

```sh
GFX_AF3_EXPERIMENTAL_FOURTH=1 OUT=/tmp/xt4-fourth-build sh build_arm.sh
```

AC48 候选构建在安全 FULL 基础上增加：

```sh
GFX_AF3_FULL=1 GFX_HOTSWAP=1 GFX_AF3_AC48=1 HS_BUILD_MARKER=0x00121701 \
  OUT=/tmp/xt4-hs-build-ac48 sh build_arm.sh
```

`GFX_AF3_AC48=1` 只在 AF init 时修改已确认的 A/C 门槛数组；不带该选项时构建结果与 v17 相同。
`HS_BUILD_MARKER` 可选，用于给候选构建设置不同的 `0xBD` 日志标记。验证命令：
`/tmp/xt4-venv/bin/python tools/test_af3_ac48.py --af3-elf /tmp/xt4-ac48-build/af3.elf`
（需要非热更新、AC48 构建的 `af3.elf`）。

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
  --lut-elf /tmp/xt4-full-build/lut.elf \
  --output /tmp/xt4-image-full
```

`build_xt4_image.py` 要求输出目录尚不存在；成功后会写出 `ffboot.bin`、`ffinit.bin`、`rollback.json`、`build-report.json`，并把所有改动限定在模块/钩子/日志声明范围内。仓库不附带固件二进制，构建依赖用户自己的 X-T4 2.12 base 对。

当前 xt4-212 重定基热更新镜像（X-T4-SDboot / xt4-212-patcher 的 `ffboot` + openfugaku fast `ffinit`；输出目录须不存在，名称可替换）：

```sh
BASE=/tmp/xt4-sdboot/normal
# openfugaku xp4_fast_sd_card 从官方 FWUP0024.DAT 生成的 fast ffinit
FAST_SRC=/tmp/xt4-stock-fast/ffinit.bin
FAST=/tmp/xt4-fast-xt212/ffinit.bin
OUT=/tmp/xt4-hs-build
# 只把 fast ffinit 的 base 期望 CRC 对齐到 X-T4-SDboot base；fast-read 代码不变
python3 tools/retarget_fast_ffinit.py \
  --ffinit "$FAST_SRC" --ffboot "$BASE/ffboot.bin" --output "$FAST"
GFX_AF3_FULL=1 GFX_HOTSWAP=1 OUT="$OUT" sh build_arm.sh
python3 tools/build_xt4_image.py \
  --ffboot "$BASE/ffboot.bin" --ffinit "$FAST" \
  --elf "$OUT/af3-log.elf" --logger-elf "$OUT/logger.elf" \
  --eye-flow-elf "$OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" \
  --lut-elf "$OUT/lut.elf" \
  --hotswap-elf "$OUT/hotswap.elf" \
  --hotswap-container "$OUT/HOTSWAP.BIN" \
  --output /tmp/xt4-hs-image-xt212
```

`GFX_HOTSWAP=1` 的构建同时把整包 SD_OTA 接收路径（`cmd=3`，历史）和页差分路径（`cmd=4`）编入热更控制器，不需要额外构建开关；服务端默认的 `--sdota-ffboot`/`--sdota-ffinit` 指向 `artifacts/xt4-2.12-hotswap-experimental/` 中的当前包。

离线校验与模拟器回归：

```sh
python3 tools/verify_hotswap.py \
  --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build/hotswap.elf \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
  --lut-elf /tmp/xt4-hs-build/lut.elf

python3 tools/test_hotswap_emulator.py \
  --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
  --hotswap-elf /tmp/xt4-hs-build/hotswap.elf

python3 tools/test_hotswap_sdota.py --hotswap-elf /tmp/xt4-hs-build/hotswap.elf
python3 tools/test_hotswap_protocol.py
```

`verify_hotswap.py` 检查镜像/控制器/容器一致性、AF/眼钩子跳转表和 Slot A 字节一致性；`test_hotswap_emulator.py` 使用本机已有的 `/tmp/xt4-emu-run` 官方 NOR/handoff，验证容器写入 Slot B、跳转表切换和探针/XN 检查（`active_slot=1`、`commits=1`）。`--no-file`、`--bad-crc`、`--net-config` 可测无文件、坏 CRC 和网络配置下的负向路径。

`test_hotswap_sdota.py` 在 Unicorn 中直接执行 `hs_sdota_write_file()` 与 `hs_net_delta()`，用模拟的 FileX 创建/覆盖/部分写/seek/close/read 回调和分段网络接收，覆盖整包写卡、页差分成功（逐页旧页校验/写入/回读）、base 不匹配（status 9）以及各类失败状态码；`test_hotswap_protocol.py` 在本地回环启动 `tools/hotswap_server.py`，模拟相机完成 v2 无更新、模块容器、AF 日志上传、旧整包 SD_OTA（24 字节元数据 + 70.5 MB 文件 + status 0）、页差分（cmd=4 载荷 + 进度帧 + status 0）和 `ffinit`/`ffboot` 不匹配拒绝。**这些是离线回归；相机侧页差分已在 2026-12-30 真机验证通过（v16→v17，status 0 / `B9 a=0`）。**

## 安全边界与恢复

- 只使用 **SD 卡冷启动**：按住 Fn1 + 后拨轮开机。常规 v1 全镜像约 65 秒；当前热更新包使用 fast `ffinit`，实际启动耗时尚未测量。
- 不刷写机内闪存，不生成机内更新文件。
- 热更新通过原厂 Wi-Fi 以明文 TCP + CRC32 下发，无认证/加密，只应在可信局域网使用；在线 A/B 热更新只改 RAM，重启后回到 SD 卡 `ffboot.bin` 的版本。页差分复用同一明文/无认证通道，只把变化的 4 KiB 页写到 SD 卡的 `FFBOOT.BIN`/`FFINIT.BIN`；每页写前校验旧 CRC、写后回读，但多页更新非原子、无自动回滚，写入中断可能留下混合页，需关机后用读卡器恢复完整 base；成功后必须关机并重新 SD 冷启动才加载新 base。旧的整包 SD_OTA 不再推荐。它不写机内闪存；在线 5 秒 A/B 热换仍只替换注入的 AF/眼模块（约 45 KB XTH1），base 变更需页差分（或读卡器替换）+ 冷启动。
- 如果黑屏、死机或异常重启：先拔电池，再拔 SD 卡，正常开机回到原厂；确认稳定后再重试。
- 该版本仍是实验性版本，可能因实验钩子、眼模型或第四窗路径产生未预期行为；不要用于重要拍摄。

## openfugaku-tools 对本项目的参考价值

- `catalog/bodies/xt4/controls.json` 与 `catalog/firmware/xt4/2.12/control-ids.generated.json` 提供 X-T4 的完整物理按键/拨盘/开关定义和固件输入行（34 个控件，包括 Fn1、后拨轮、AF-ON、对焦模式 S/C/M、MENU/OK 等）。
- **已在当前预编译模拟器中实测**：动作文件里的 `control` 字段要使用 X-T4 固件的调试键名，而不是 `catalog/bodies/xt4/controls.json` 的控件 id（例如应写 `EXE_M`、`UP`、`DOWN`、`LEFT`、`RIGHT`、`DISP_B`、`S1`、`S2`、`FUNCTION`；写 `menu_ok_button` 或 `af_on_button` 会被拒绝）。用 `EXE_M` 已能打开原厂菜单，并用 `LEFT/DOWN/RIGHT/DOWN...` 导航到 `AF/MF SETTING` 第 2 页、进入 `FACE/EYE DETECTION SETTING` 子菜单（截图确认 `FACE DETECTION ON` / `OFF` 选项）。这使“开启增强对焦”菜单项的自动化截图验证成为可能，不必每次都上真机。
- **当前模拟器限制**：`AF-ON` 没有可用调试键名，`af_on_button`/`menu_ok_button` 作为动作名会被拒绝；`AF-ON` 按钮只能走物理 GPIO/扫描行，而 application-profile 的定时 GPIO 动作不被支持，因此暂时无法通过动作文件按 AF-ON。`S1` 半按动作可被接受，但快速测试没有在日志里产生 AF 请求；在菜单里打开 `FACE DETECTION ON` 后，**未改动的原厂 ffboot 可以正常运行**，而带我们 AF 模块的镜像在模拟器 CPU1 上报告 `Unaligned ARM data-abort diagnosis is unsupported`。因此在解决该模拟器/未对齐访存问题前，openfugaku 还不能替代真机验证我们的 AF 搜索钩子；菜单 UI 验证则已经可用。
- `crates/recovery/examples/xp4_fast_sd_card.rs` 可以从官方 X-T4 2.12 `FWUP0024.DAT` 生成 base 对（需在干净的 openfugaku checkout 中编译，本机约 2 分 20 秒）。已实测生成 `ffboot.bin`/`ffinit.bin`，并用本项目 `tools/build_xt4_image.py` 成功在其上构建全量镜像且在模拟器中启动到拍摄界面。当前 xt4-212 重定基热更新包的 fast `ffinit` 即来自该项目的 fast-read 程序（已按新 ffboot 更新 CRC）；xt4-212 `ffboot` + fast `ffinit` 的混合组合已真机冷启动成功。不同构建的 `ff*` 文件不要混用，切换 base 时应先单独做真机启动验证。
- `research/x100v-65-24/` 是 X-Processor 4 上通过 SD 卡扩展原生菜单的完整开源先例：包含新增菜单行、Q/主菜单标签、图标、设置保存和启动后资源重载的注意事项。它与 X-T4 的“开启增强对焦”菜单目标最接近，可作为下一阶段菜单方案的蓝本；但它不是 X-T4 的可直接运行补丁，X-T4 的菜单地址和设置存储仍需单独验证。
- `catalog/firmware/xt4/2.12/` 的 `control-ids`、`memory-reservations`、`state` 等资料可帮助确认控制输入路径、保留内存区和可安全放置的地址；之前已用其 timer/interval-timer 资料辅助确认 X-T4 日志时钟候选。
- 它主要研究菜单 UI；X-T4 分类表已由本项目独立定位（见 [AF-AC48-THRESHOLDS.md](docs/xt4/AF-AC48-THRESHOLDS.md)），不再需要从其模型直接推导 X-T4 地址。

## 许可与来源

派生自 GPL-2.0-only 的 `fuji-xp4-face`（见 `LICENSE`、`UPSTREAM.md`）和 GPL-2.0-only 的 `gfx100s-firmware`（SD 日志器源码）。LUT 模块的 SD 读取状态机与流式 CUB 解析/重采样移植自 GPL-2.0-only 的 [kevin-hoomes/GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)。致谢与参考仓库列表见根目录 [README.md](README.md)。X-T4 移植改动：2026-12-28。

AI AF 纯整型神经网络、权重与追踪器移植自
[joker08267/gfx100s-autonomous-ai-af](https://github.com/joker08267/gfx100s-autonomous-ai-af)
（GPL-2.0-only，上游提交 `120946f`；V4.6.3 稳定性修复来自 `8154cd8`）。
