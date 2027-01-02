# X-T4 快速启动同类方案调研（PEER-FAST-BOOT）

> 日期：2027-01-02（Asia/Shanghai）  
> 主题：FUJIFILM X-T4 2.12 SD 卡冷启动；只做公开资料核实与路线对照。本文不提供、也不建议任何绕过校验或写入机内 flash/NOR 的操作。  
> 证据标签：**[真机]** 真实相机观测；**[作者]** 作者/项目文档声称；**[离线]** 模拟器、静态分析或离线校验；**[估算]** 推算。不同机型、卡、计时口径的秒数不能直接横比。

> **2027-01-02 收尾实测更新**：q28 已上机（session `0x24`），解压+清零阶段实测 **10.96 s**；同内容 raw fast-read 对照（session `0x26`，raw 日志只有预期内的 `FD`，无新 `FA/FB/FC/FE`）操作者体感约 **14 s**，而 XT4Z 压缩版约 **17–20 s**。因此当前 XT4Z 方案暂不采用，保留 raw fast-read 为基线；下一步优先研究 xt3-cfw 式段表跳零直读（无解压）。详见 [q28 证据](evidence/boot-timing-q28-20270102.txt)。

**检索快照（GitHub main，2027-01-02）**：openfugaku/openfugaku-tools 与 justjake/fujimod 当时均返回 `c12db833931a`（2027-01-02T13:00:24Z）；johnborillo/xt3-cfw `1ac513674cdf`（2026-11-10）；Kailujiang/X-T4-SDboot `b0dadce2ed83`（2026-12-22）；YutingXu/GFX100SFirmwarePatch `eb4f15e216a5`（2026-12-24）；XT4-research/xt4-212-patcher `8cc117459692`（2026-12-02）。FujiMod PR #264 已合并。

## 0. 结论

1. **我们已用的 fast-read 就是 FujiMod PR #264 / openfugaku XP4 `SdCardRead::Fast` 的 5,176 B 程序**（`ffinit` 文件偏移 `0x2000..0x3438`）；它负责 CMD18+SDMA、CMD6 高速切换、FAT32/exFAT 区段、CRC 与读取重叠、I-cache 和 ROM 回退，不含稀疏或压缩。openfugaku XP4 另有 `zero_ranges`（完整镜像读完后再清零，不减少 SD 读量）和 `packed_stage`（≤8 KiB 的 copy/zero 展开 stage，不是 LZ4 全镜像格式）；截至检索日 **XP4 没有现成的 LZ4/稀疏文件装载器，X-T4 也没有上游 HYB2/quick-boot 实现**。
2. **与我们最接近的公开方案是 xt3-cfw 与 openfugaku XP5 FCZ1**：xt3-cfw 在 X-T3 5.11 上用“`ffinit` 内 segment table + 跳过 ≥64 KiB 零段”缩小卡上镜像（作者报告约 5 s 对约 95 s），但不压缩、用采样校验、异常回退 ROM；FCZ1 是 XP5 的“按零段切分、逐段 raw LZ4、解压后整镜像 CRC32”，不能直接给 XP4 用。XT4Z 相当于把两种思想合入 X-T4 自研格式：**零区间跳过 + 逐段 LZ4 + 全长压缩载荷 CRC32**。
3. **X-T4-SDboot 的 fastboot 只是跳过 70.5 MB CRC32**（作者称省约 1–3 s，Release 注明未真机验证）；标准版约 65 s。我们的 fast-read 已把 SD 读量从 70.5 MB 降到 16.14 MB，并保留 fast-read 对整段压缩载荷的 CRC32。**GFX100S HYB2/quick-boot 是“原厂 NOR 加载 + 0.82–1.27 MB overlay”的另一条架构路线**，GFX100S 2.13 专用，X-T4 没有现成实现。`xt4-212-patcher` 是离线固件内容差分生成器，不是启动加速器。
4. **当前最大问题不是缺少可选路线，而是收益尚未被可信计时证明**：仓库记录 q21（raw fast-read）约 12 s、q24 约 24 s、q25 约 16 s；q25 虽比 q24 快约 8 s，但仍比 q21 慢约 4 s。q26/q27 的计时分别遇到 CP15 c14 恒 0、PMU 在首帧前已被关闭（`PMCR=0x41072000`，E=0）；q28 诊断构建离线通过但尚未上机。**在 q28 或受控 A/B 给出“读卡+CRC / 解压+清零 / 加载后到首帧”分段之前，不应继续加压缩或换架构。**
5. **许可证**：FujiMod 与 openfugaku 为 GPL-2.0；xt3-cfw 为 MIT；X-T4-SDboot 为 MIT；GFX100S 仓库为 GPL-2.0；**xt4-212-patcher 没有任何 LICENSE 文件，GitHub API 识别为无许可证**，不能当作可自由复用/再分发的代码。本项目 GPL-2.0-only 与 GPL 上游兼容；若直接并入 xt3-cfw（MIT）的代码/文档，须保留其 MIT 版权与许可声明。

## 1. 同类方案对比表

| 项目/方案 | 处理器/机型 | 真实证据与数值 | 机制 | X-T4 可直接用？ | 对本项目：已采用/可参考 |
|---|---|---|---|---|---|
| **FujiMod PR #264 / openfugaku `SdCardRead::Fast`** | XP4；X-T3 5.11 真机；X-T4 2.12 本项目真机 | **[真机/作者]** X-T3 5.11（2026-11-10）：ROM 读约 **35 s 到绿灯**；fast-read 约 **10 s 到绿灯**；再叠加重叠 CRC、I-cache 和由 FFINIT 展开 packed stage 后 **约 5 s 到 live view**。X-T4：q21 起已用同一 5,176 B 程序冷启动成功 | `ffinit` 文件偏移 `0x2000` 放 5,176 B 程序；首 4 KiB 走 boot ROM，其余 CMD18+SDMA，支持时 CMD6 切高速，跟随 FAT32/exFAT 区段；分块 CRC32 与下一块 SDMA 重叠，CRC 总值须等于 FFINIT 期望；失败回退 ROM 读；装载期开 I-cache、进 RAM 前关闭；无 SD 写命令 | **已采用**。openfugaku 的 X-T4 recipe 原生支持；该程序本身不含 LZ4/稀疏 | 已采用（不要重写）；其 packed-stage 绑定（≤8 KiB）与零区间策略可参考，但不是当前 XT4Z 方案 |
| **openfugaku XP4 扩展：`zero_ranges` / `packed_stage`** | XP4（通用） | **[离线/源码]** `zero_ranges` 仅 104 B、最多 4 段、32 B 对齐；`packed_stage` 元数据上限 8 KiB，绑定有单元测试与拒绝规则；没有启动加速数值声称 | `zero_ranges`：**完整镜像读完后**、进 RAM 前把至多 4 段 DRAM 用字写清零；`packed_stage`：fast-read 的 RAM-entry hook 在 I-cache 打开时执行 FFBOOT 内 stage 的 copy/zero 记录，并把 stage 清零、恢复 reset literal | 可生成、可绑定，但**都不减少 SD 读取量**；`packed_stage` 也不是通用 LZ4 压缩文件装载器 | 未采用；确认了“上游 XP4 没有现成 LZ4/零区间跳读”，避免寻找不存在的开关或重复实现 |
| **johnborillo/xt3-cfw fast loader** | XP4；X-T3 5.11 | **[真机/作者]** 单台 X-T3 5.11：fast 卡约 **5 s** 到拍摄界面，standard 卡约 **95 s**；分片文件（exFAT/FAT32）仅模拟器验证；[离线] 构建脚本固定了相机测试过的文件哈希 | 基于 FujiMod recovery 的 `ffinit`（40,808 B）打补丁；`ffinit` 的 `0x3E10..0x4000` 放 `(start,len)` 段表；fast `ffboot` 去掉 ≥64 KiB 零段后按段拼接；每 64 B 取 4 B 做旋转累加采样校验（**不是 CRC32**）；异常回退 ROM 读 | **不能直接用于 X-T4**：X-T3 5.11 输入、loader 模板与哈希专用 | 参考稀疏跳读、失败回退与“慢路径=文件可能分片”的诊断；**不照搬采样校验**（弱于我们的全载荷 CRC） |
| **Kailujiang/X-T4-SDboot（normal + fastboot）** | X-T4 2.12 | **[真机]** v1.0 真机验证滤镜与菜单名/图标；标准版黑屏约 **65 s**。[作者] fastboot 只跳过 70.5 MB CRC32，约省 **1–3 s**，**Release 注明未真机验证** | xt4-212-patcher 改版固件 + FujiMod full-image cold 布局（`ffinit` 43,112 B + `ffboot` 70,504,448 B）；fastboot 仅去掉 ffinit 中的 CRC 检查分支 | 标准版可用（本项目 base 来源之一）；**fastboot 不建议**：收益小、完整性下降、未真机验证 | 已作为 base/历史路径；fastboot 不采用。其“65 s → 仅省 1–3 s”说明 CRC 不是分钟级主因 |
| **openfugaku XP5 speed-loader（FCZ1）** | XP5；X100VI、GFX100S II 等（速度 loader 源自 X-H2 SD boot） | **[作者/真机]** README 记录：x100vi-131 卡（`lz4,hs,sdma`）在 X100VI 1.32 真机启动到 live view 并通过 Playback；GFX100S II 1.22（`lz4,sdma`）从 SD 槽 1 真机启动。无 X-T4 数据 | `--speed-loader --speed-options lz4,hs,sdma`；`FCZ1` 头（magic `0x315a4346`、段数、各段压缩长）+ 逐段 raw LZ4；段=零段之间的区间，loader 自行清零；整包读入 scratch DRAM `0x30000000`，EL3 identity map + D-cache（表在 `0x2fff0000`），逐段解压到镜像偏移，最后校验**解压后整镜像 CRC32**；FAT 文件大小须等于打包大小；`hs` 用 CMD6 并在切换前后校验扇区 0；`sdma` 先做 PIO 自检，异常回退 PIO | **不能直接用于 XP4/X-T4**：独立 XP5 loader，依赖 XP5/EL3/scratch 布局；`--speed-options` 只作用于 XP5；XP4 只有 Rom/Fast 两种读法 | 强参考：分段 LZ4、零段自行清零、解压后整镜像 CRC、高速/SDMA 结果可诊断；不要移植其 loader，也不要指望 X-T4 支持该参数 |
| **GFX100S HYB2 + quick-boot（YutingXu/GFX100SFirmwarePatch）** | XP4；GFX100S 2.13 专用 | **[真机/作者]** 两次启动测得“自己这段”**0.31 s vs 1.99 s**（quick vs 默认/旧 loader，单机两次）；整机对原厂启动未测；[离线] 测试孪生指令数：校验+暂存 13,607,111→2,234,102，校验+应用 2,724,851→417,725；`ffboot` 1,270,084→823,708 B（−35.1%），`ffinit` 41,568 B 不变 | 保留原厂 NOR 加载：stock 由 loader 从机内 NOR 读取/解压，SD 只带 loader 部分 + HYB2 overlay（约 0.82–1.27 MB），内核前校验并应用 overlay；quick-boot 默认开：I-cache、4 张 slicing 表的 quick CRC、32 B/轮拷贝与清零、保留所有校验/old-word/清零/四核交接 | **不能直接移植**：GFX100S 2.13 专用 loader 补丁点、身份块、slot 常量、NOR 布局；X-T4 的 `0x678` 是 `0xE592200C` 而非 GFX 的 BL，mode flag 等也不同；2027-01-02 未发现 X-T4 现成上游实现 | 长期参考：多道校验、fail-closed、overlay 只读 SD、I-cache/字长拷贝与计时方法；仅当计时证明读量仍是瓶颈且愿做 X-T4 专用逆向时再考虑 |
| **XT4-research/xt4-212-patcher** | X-T4 2.12（离线 PC 工具） | **[离线]** README 只声称离线容器校验、LZ 槽解码与 ARM 仿真校验通过；没有启动时间数据；不含固件二进制 | 用 XOR/COPY 增量补丁从官方 `FWUP0024.DAT` 确定性重建 `xt4exif` / `xm5exif` DAT（胶片模拟、F-Log2、画幅、2 小时录像等内容改动） | 与启动加速无关；其产物经 X-T4-SDboot 成为本项目 base 内容来源 | 不用于加速；**无 LICENSE**，复用其代码或再分发其产物前须确认授权 |
| **本项目 XT4Z（q21→q28）** | X-T4 2.12 | **[真机/操作者观测]** q21 raw fast-read 约 **12 s**；q24 约 **24 s**（首次因未对齐 `LDRH` 失败，q24 修复后可启动）；q25 约 **16 s**；q26/q27 计时未得到有效秒数（CP15 c14=0；PMU E=0）；q28 离线通过、待上机。读量：q21 容器载荷 **16,142,907 B**（−77.1%） | 保留 5,176 B fast-read + CMD18/SDMA；`ffinit` 读取目标改 `0x05000000`、长度改压缩载荷长；`ffinit` 空隙 `0x3438` 起自写 stage（q22 840 B → q28 1,952 B，上限 3,016 B）；stage 校验 XT4Z 头/边界/精确输出长度、清零零区、逐段 LZ4 解压到最终 RAM 地址、成功后清压缩缓冲；fast-read 先校验完整压缩载荷 CRC32 | 当前方案本身 | 已实现；下一步先证明计时与净收益，再决定优化方向 |

## 2. 逐项核实要点

### 2.1 FujiMod PR #264 / openfugaku fast-read

- PR #264（[justjake/fujimod PR #264](https://github.com/justjake/fujimod/pull/264)，已合并）将 5,176 B 程序放入 `ffinit` 的零间隙 `0x2000`（SRAM `0xfff12000`），模板在 `0x4000`，X-T3 的 `ffinit` 保持 40,808 B。程序之外改 4 个模板字（读指针、CRC32 入口、load 入口、enter-RAM 分支）；安装器要求目标分支在模板中只出现一次。X-T4 的 `ffinit` 为 43,112 B，同一 `0x2000` 间隙放同一 5,176 B 程序（[PR #264](https://github.com/justjake/fujimod/pull/264)、[openfugaku 源码](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/sd_card_fast_read.rs)、[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)）。
- 读法要点与我们的实现一致：首 4 KiB 走 ROM，其余 CMD18+SDMA；`CMD6` 仅在卡支持时切高速；跟随 FAT32/exFAT 区段；每块 CRC32 与下一块 SDMA 重叠；所有等待有上限；任何失败回退 ROM 读；不发送 SD 写命令；`-mno-unaligned-access` 编译（MMU 关闭时未对齐字/半字访问会触发 alignment fault）。装载期间开 I-cache，RAM-entry hook 关闭并失效 I-cache 后进入原流程（[PR #264](https://github.com/justjake/fujimod/pull/264)）。
- **相机证据**：X-T3 5.11 单机，2026-11-10：ROM 读约 35 s 到绿灯；fast-read 串行 CRC32 + stage 自跑约 10 s 到绿灯；重叠 CRC + I-cache + FFINIT 代跑 packed stage 后约 5 s 到 live view。不带 `-mno-unaligned-access` 的 fast 构建在该机上无灯挂起，而当时的模拟器未报错。该 PR 同时给其 Unicorn 分支加了 MMU 关闭时的对齐 fault 建模（[PR #264](https://github.com/justjake/fujimod/pull/264)）。
- **与本项目的关系**：本仓库 q21 及之后的 `ffinit` 使用 openfugaku `xp4_fast_sd_card` 生成的 fast-read 模板；`ffinit` 的 `0x2000..0x3438` 即这 5,176 B（4,492 个非零字节）。除 CRC 字段外与模板相同（[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)、[sd-fastboot-phase1.txt](evidence/sd-fastboot-phase1.txt)）。XT4Z 没有替换它，而是在其 `0x3438..` 零间隙追加自己的 stage，并只改读取目标/长度/期望 CRC（[BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)、[q22 证据](evidence/boot-speed-q22-xt4z-20270102.txt)）。
- **来源关系**：PR #264 明确说读法计划（read plan）沿用 xt3-cfw，并按 MIT 在其源码保留 xt3-cfw 许可声明；但 PR #264 **没有**使用 xt3-cfw 的采样校验、segment table、pad reset 或 internal-flash fallback（[PR #264](https://github.com/justjake/fujimod/pull/264)、[`sd_card_fast_read.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/sd_card_fast_read.rs)）。

### 2.2 openfugaku X-T4/XP4 现有能力边界

- `Recipe::build_with_sd_card_read(..., SdCardRead::Fast)` 只对 `Generation::Xp4` 接受 `Fast`；其他代只接受 `Rom`（[`lib.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/lib.rs)）。X-T4 2.12 在目录中以 XP4 loader 冷启动建模（[firmware.json](https://github.com/openfugaku/openfugaku-tools/blob/main/catalog/firmware/xt4/2.12/firmware.json)）。
- `bind_sd_card_zero_ranges`：在 `ffinit` 文件 `0x3f00` 安装 104 B stage，最多 **4** 段、每段 32 B 对齐，用字写清零后跳回 `ffinit_enter_ram`；范围须在 SRAM FFINIT 之上、避开 payload 和 64 KiB workspace。**它发生在整镜像读完、进入 RAM 之前，不会减少 SD 读取量**；fast-read 存在时，其 continuation 先经过 packed stage 再进入 zero-ranges stage（[recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md#L420-L429)、[`zero_ranges.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/zero_ranges.rs)）。
- `bind_sd_card_packed_stage`：记录 FFBOOT 中 packed stage 的地址、header/records 偏移和总大小；FFINIT 的 RAM-entry hook 把 stage 的 header/records 复制到 scratch、在 I-cache 打开时执行 copy 与 zero 记录、清掉 stage 并恢复 reset literal，从而由 FFINIT 代跑原 stage。限制：stage 32 B 对齐、≤`0x2000`（8 KiB）、header/records 在 stage 内、必须是带 fast-read 的 FFINIT、只能绑定一次；未绑定时原 stage 在缓存关闭下自跑（[`sd_card_fast_read.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/sd_card_fast_read.rs)、[recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md)）。它**不是**按零区间跳读，也**不是**通用 LZ4 文件格式。
- `--ram-overlay` 的构建入口只在 EXR、EXR Pro、XP5 上允许（`Generation::takes_ram_overlay`），`--ram-patches` 仅 XP5；X-T4 的 XP4 没有现成 overlay 启动路径。openfugaku/fujimod main 树中未发现 XP4 的 `speed-loader` 资产或 X-T4 HYB2/quick-boot 实现（[`lib.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/lib.rs#L104-L114)、[`lib.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/lib.rs#L520-L554)、[recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md#L291-L297)）。
- 因此：**上游 XP4 没有“zero-range skip”式 SD 读优化，也没有 LZ4 全镜像装载器**；我们 XT4Z 的自写 stage 不是重复上游已有功能。XTS1 的“稀疏段表+清零”思路与 xt3-cfw 已公开的做法同类，但 XT4Z 已把零区间跳读和 LZ4 一并实现，无需再单独做 XTS1。

### 2.3 johnborillo/xt3-cfw

- **机制**：fast loader 直接驱动 SD 控制器（高速多块 DMA），跟随 exFAT/FAT32 中分片存放的文件，跳过镜像中长零区间；这些区段列在 `ffinit.bin` 的 segment table 中。启动从约 95 s 降到约 5 s；它校验“读到的内容的采样和”，任何问题回退 ROM 自己的读法（[how-it-works.md](https://github.com/johnborillo/xt3-cfw/blob/main/docs/how-it-works.md)）。
- **与 FujiMod 的准确关系**：标准 loader 是“FujiMod 的 loader + 设置它的 size/checksum 字段”；fast loader 是 `fast-loader.json.xz` 应用到 FujiMod 的 loader 后，再填入当前镜像的 segment table 和 check value。构建要求用户提供 FujiMod X-T3 5.11 recovery zip 与官方 X-T4 2.12 `FWUP0024.DAT`，并按 SHA-256 校验后固定输出（[docs/how-it-works.md](https://github.com/johnborillo/xt3-cfw/blob/main/docs/how-it-works.md)、[firmware/README.md](https://github.com/johnborillo/xt3-cfw/blob/main/firmware/README.md)）。所以：
  - fast loader **不是**脱离 FujiMod 的独立 loader；它基于 FujiMod recovery 的 `ffinit`（X-T3 为 40,808 B）做补丁，属于“改造 FujiMod loader”。
  - 它也不是 FujiMod PR #264 的 5,176 B 程序：xt3-cfw 在 `ffinit` 的 `0x3E10..0x4000` 自建段表，PR #264 则是另一份 5,176 B 程序（[tools/xt3_build.py](https://github.com/johnborillo/xt3-cfw/blob/main/tools/xt3_build.py)、[PR #264](https://github.com/justjake/fujimod/pull/264)）。
- **实现细节（来自构建脚本）**：只在零段长度 ≥`0x10000`（64 KiB）时删除，起止向内对齐到 4 KiB；fast `ffboot` 是剩余段的顺序拼接；段表每项 `<start,len>`，末尾 `len(img),0`；放在 `ffinit` 的 `0x3E10..0x4000`（496 B，约可放 61 段）。`INIT_FIELDS=0x4784` 处写 `(len(small), sampled_sum)`；采样和是把 `small` 按 64 B 步长取每步首个 4 B 小端字做旋转累加，**不是 CRC32**（[tools/xt3_build.py](https://github.com/johnborillo/xt3-cfw/blob/main/tools/xt3_build.py)）。
- **证据等级**：README 声明只在“一台装有官方 5.11 的 X-T3”上测试；fast 卡约 5 s 到拍摄界面、standard 卡约 95 s 列为相机证据；分片文件（exFAT/FAT32）下 fast loader 只列模拟器验证；SAFETY 提醒“fast boot 超过约 20 s 往往意味着 `ffboot.bin` 在卡上分片、loader 走了慢路径”，应删掉两文件重新拷入（[README](https://github.com/johnborillo/xt3-cfw)、[SAFETY.md](https://github.com/johnborillo/xt3-cfw/blob/main/SAFETY.md)）。
- **X-T4 可用性**：输入与哈希固定为 X-T3 5.11，loader 模板尺寸与表位置也是 X-T3 的；不能直接套到 43,112 B 的 X-T4 `ffinit`。可借鉴的是段表检查、失败回退、分片诊断和验证方法。

### 2.4 Kailujiang/X-T4-SDboot

- 标准版 v1.0：X-T4 2.12、无内闪写入、卡根目录两个文件（`ffinit.bin` 43,112 B + `ffboot.bin` 70,504,448 B）；README 称 v1.0 已真机验证滤镜与菜单名/图标；冷启动固定黑屏约 **65 s** 后进入系统，之后拔卡/拔电池即回原厂（[README](https://github.com/Kailujiang/X-T4-SDboot)）。
- fastboot：Release 说明“`ffinit.bin` 跳过 70.5 MB 的 CRC32 校验，约省 1–3 秒”，并明确标注**未真机验证**（[Releases](https://github.com/Kailujiang/X-T4-SDboot/releases)）。本仓库此前对比其 normal/fastboot 测试包时也记录：`ffinit` 仅差 4 字节（`0x42C8` 附近一条分支），`ffboot` 相同（[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)）。
- 定位：基于 `XT4-research/xt4-212-patcher` 的改版固件内容，套 FujiMod full-image cold 布局；不是 fast-read，更不是压缩加载。它证明了 full-image 布局下 70.5 MB 读取约 65 s，而去掉 CRC 只有 1–3 s 量级收益——这与我们“先量读取/吞吐，再谈 CRC 与压缩”的判断一致。
- 结论：标准版可作为 base 来源（本项目现状）；**fastboot 不值得采用**，尤其在我们已把 CRC 范围缩小到 16.14 MB 压缩载荷之后。

### 2.5 openfugaku XP5 speed-loader（FCZ1）

- `fujimod-sd-card --speed-loader --speed-options lz4,hs,sdma` 的动机与实现见 [`xp5/speed.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp5/speed.rs) 与 [recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md#L291-L297)：
  - `lz4`：`ffboot.bin` 为 `FCZ1` 文件——magic `0x315a4346`、段数、每段 32 位压缩长、随后每段一个 raw LZ4 block。段是请求中零区间之间的镜像区段，loader 自行清零零区间；读取整包到 scratch DRAM `0x30000000`，开启 EL3 identity map 与 data cache（页表在 `0x2fff0000`），逐段解压到镜像偏移，最后按请求的 CRC32 校验**解压后的整镜像**。`FFBOOT.BIN` 的 FAT 大小必须等于打包块大小。
  - `hs`：CMD6 切高速，切换前后做带 CRC 的扇区 0 读取，前后不一致则恢复原 divider。
  - `sdma`（仅与 `lz4` 同用）：先做一次 PIO 传输自检，之后用 SDMA 读入 scratch 窗口；任何不匹配/错误回退 PIO。
  - XP5 卡构造把镜像首个块之后的全零 64 KiB 区间列进请求（最多 16 段、最长优先），loader 用填充代替读取，CRC32 仍覆盖它们（[recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md#L445-L447)、[`xp5/speed.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp5/speed.rs#L35-L44)）。
- **真机证据（作者 README）**：`x100vi-131` 的纯 stock SD 启动卡配 `--speed-loader --speed-options lz4,hs,sdma` 在 X100VI 1.32 真机启动到 live view，并通过拍照后 Playback；GFX100S II 1.22 的 `lz4,sdma` 卡从 SD 槽 1 真机启动（[recovery README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md#L266-L297)）。
- **不能直接用于 X-T4**：`--speed-loader` 使用独立生成的 [`sd-boot-v1-xp5-speed-loader.generated.bin`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/assets/sd-boot-v1-xp5-speed-loader.generated.json) 与 XP5 启动路径（EL3/identity map/scratch 地址/loader 布局）；X-T4 是 XP4，只有 `ffinit` 的 Rom/Fast 读法。把 `--speed-options` 用于 X-T4 没有依据；XP4 的 `zero_ranges`/`packed_stage` 也不是 FCZ1。
- 可借鉴：分段 LZ4 + 零区间清零的格式思想、解压后整镜像 CRC 的完整性设计、把高速/SDMA 状态回读用于诊断、以及“FAT 大小一致”检查。不可借鉴：XP5 loader 代码、EL3 映射/scratch 地址与 XP5 启动假设。

### 2.6 GFX100S HYB2 + quick-boot

- 实现与文档位于 [YutingXu/GFX100SFirmwarePatch](https://github.com/YutingXu/GFX100SFirmwarePatch)（GFX100S 2.13 专用）。**本次未在 justjake/fujimod 或 openfugaku-tools main 树中找到对应的 X-T4/FujiMod quick-boot 实现**；可核实的 quick-boot 文档与代码都在 GFX100S 仓库（[GFX100S 仓库](https://github.com/YutingXu/GFX100SFirmwarePatch)、[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。
- 架构：GFX100S 仍从 SD 卡启动，但原厂固件由 loader 从**机内 NOR**读取/解压；SD 只带原厂 loader 的 256 KiB（DAT `0x20274..0x60274`）和 HYB2 overlay。默认 full profile 的 `ffboot` 1,270,084 B，quick 版 823,708 B（−35.1%）；`ffinit` 41,568 B 不变（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)、[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)）。
- quick-boot：默认开启，`--no-quick-boot --no-loader-icache` 才回到旧 loader。它用 4 张 slicing 表（约 4 KiB）逐轮处理 4 B 的 CRC，局部开 I-cache；拷贝/清零按 32 B/轮；两个 slot 等长时先暂存 A 两次，再把 B 相对 A 的差异字作为 region record 回写；所有 CRC、身份校验、old-word 比较、清零与四核交接都保留（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。
- 证据边界：**0.31 s vs 1.99 s** 是作者在一台相机的两次启动上测得的“自己这段”，整机对原厂启动未测；指令数来自测试孪生/模拟器，作者明确说 guest 指令数不含初始 SD 传输和内核后启动、不能换算成 wall time（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。因此不能把 0.31 s/1.99 s 当作整机启动时间，也不能拿它和 X-T4 的 12/16/24 s 直接比较。
- 为什么不能搬：GFX100S 2.13 的 loader 补丁点（`0x154`/`0x678`/`0x10F0`/`0x180`）、mode flag（GFX `0xB3D8` vs X-T4 `0xB060`）、NOR section 布局、身份块、old-word 表、HYB2 slot/room 常量都是机型/版本专用；X-T4 的 `0x678` 是 `0xE592200C` 而非 GFX 的 BL（[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)）。X-T4 要获得这条路线，需独立逆向 X-T4 loader/section/NOR 流程并设计自己的 overlay 容器与身份校验；截至 2027-01-02 无公开现成实现。

### 2.7 xt4-212-patcher

- `XT4-research/xt4-212-patcher` 是离线增量补丁生成器：输入用户自备的官方 X-T4 2.12 `FWUP0024.DAT`，应用 `patches/xt4_212_1201.patch.xz`（XOR/COPY 增量流）生成 `xt4exif` 与 `xm5exif` 两个内容改版 DAT；校验容器校验和、LZ 槽解码与输出 SHA-256（[README](https://github.com/XT4-research/xt4-212-patcher)）。
- 它**不是**启动加速器，也没有启动时间指标；本项目对它的使用是“内容 base”，经 X-T4-SDboot（及其 fast-read 组合）进入 SD 启动。README 未声明任何许可证，仓库根目录无 LICENSE 文件，GitHub API 返回 `license: null`（2027-01-02 核实）。

## 3. 当前 XT4Z 与三条路线的差异和借鉴点

### 3.1 差异对照

| 维度 | XT4Z（本项目） | xt3-cfw sparse | openfugaku FCZ1（XP5） | GFX100S HYB2 + quick |
|---|---|---|---|---|
| 卡上内容 | `ffinit` 43,112 B + 16.14 MB 压缩容器；卡文件仍填充到 70,504,448 B 以兼容 XTDL v1 等长页差分 | fast `ffboot` = 去掉长零段后的各段顺序拼接；`ffinit` 为打过补丁的 FujiMod X-T3 loader（40,808 B） | XP5 `marble_init` + FCZ1 打包 `ffboot`（loader 在 `ffinit` 之外的 XP5 启动流程） | `ffinit` 41,568 B + HYB2 overlay `ffboot` 0.82–1.27 MB；原厂镜像主体从机内 NOR 读取 |
| 零区间处理 | 头页记录 27 条非零运行；stage 按记录把零区显式清零，SD 不读这些区域 | `ffinit` 段表列出保留段；loader 按段读入，不读零段 | loader 按请求里的零区间自行清零（最多 16 段、最长优先） | 不在 SD 上放全镜像；原厂 NOR 加载整镜像，overlay 只改差异 |
| 压缩 | 逐非零运行 LZ4，q21 载荷 **16,142,907 B**（−77.1%） | **无压缩**，仅去零段 | 逐零段之间区段 raw LZ4（每段独立，无跨段压缩）；整包先读入 scratch DRAM | 无全镜像压缩；`ffboot` 是 loader + overlay 的容器 |
| 完整性校验（设备上） | fast-read 对**完整压缩载荷**（16.14 MB）算 CRC32，与 `ffinit` 期望值比较；stage 校验 magic/版本/头大小/运行表边界与不重叠/每段精确输出长度；per-run/头 CRC 仅保留供离线验证，设备不重算 | 每 64 B 取 4 B 的旋转累加采样和；异常回退 ROM 读 | CRC32 覆盖**解压后的整镜像**；`FFBOOT.BIN` FAT 大小必须等于打包大小 | 多层门：容器 magic/长度/CRC32、stock 身份 SHA-256、运行时 old-word 比较；quick CRC 仍保留全部校验 |
| 失败行为 | fast-read 读失败/CRC 不符回退 ROM 读；XT4Z stage 校验/解压失败停在 WFI（fail-closed） | 任何问题回退 ROM 自己的读法 | 读/校验失败由 loader 按自身策略处理（PIO 回退等） | 失败亮红灯停机；全程 `flash_writes=0` |
| 执行环境/缓存 | XP4 Cortex-A7，`ffinit` 阶段 MMU 关；fast-read 与 stage 均在 I-cache 打开时运行（stage 由 RAM-entry hook 调用，返回后 hook 才关 I-cache 并进入地址 0） | X-T3 XP4 `ffinit` | XP5 Cortex-A53，EL3 identity map + D-cache，scratch `0x30000000` | GFX100S 2.13 XP4 loader；quick-boot 局部开 I-cache；四核交接 |
| 真机/证据 | X-T4 2.12：q24/q25 已冷启动；q21 ~12 s、q24 ~24 s、q25 ~16 s（操作者观测，非受控 A/B）；q26/q27 计时无效；q28 待上机 | X-T3 5.11 单机：fast ~5 s、standard ~95 s；分片路径仅模拟器 | README：X100VI 1.32 live view + Playback；GFX100S II 1.22 SD 启动；无 X-T4 | 单机两次启动“自己这段”0.31 s vs 1.99 s；整机对原厂未测；测试孪生指令数 |
| 许可 | 本项目 GPL-2.0-only | MIT | GPL-2.0 | GPL-2.0 |

### 3.2 哪些是重复造轮子，哪些我们已做得更激进

- **已采用、不要重做**：5,176 B fast-read（CMD18+SDMA、CMD6 高速、FAT 区段、CRC 重叠、I-cache、ROM 回退）是上游 FujiMod/openfugaku 的成熟资产；我们的工作只是在其零间隙追加 stage 并对齐 `ffinit` 配置。openfugaku 的 packed-stage/zero-ranges 我们也**没有**重新实现，而是走自己的 XT4Z 格式（当前未使用二者）。
- **部分重复、但已被 XT4Z 覆盖**：
  - “跳过零区间”这一层与 xt3-cfw 思路重合；我们以 XT4Z 头页运行表 + stage 显式清零实现，且已有 q24/q25 真机启动证据。没有必要再单独做稀疏-only 的 XTS1 版本（除非为了做无解压对照组）。
  - “零段之间逐段 LZ4、loader 自行清零”这一层与 openfugaku FCZ1 思路重合；XT4Z 已实现，但格式、loader、运行环境（XP4 vs XP5）和完整性校验对象不同，**不是直接复制 FCZ1**。
- **上游没有、我们自研的**：XP4 上没有现成 sparse/LZ4 文件装载器；我们的 XT4Z 头页/运行表/stage 与 16.14 MB 容器是自研，且在 X-T4 上打通了压缩启动。这一点不是“重复造轮子”。
- **我们更激进的部分**：
  - 相对 xt3-cfw：多做了 LZ4 压缩（xt3-cfw 只去零段、不压缩）；完整性用全长压缩载荷 CRC32，强于其采样和；但 xt3-cfw 的 ~5 s 与我们的 ~16 s 不是同机型/同口径对比，不能据此说我们更快。
  - 相对 FCZ1：同为 per-segment LZ4，但我们把“压缩载荷校验”交给 fast-read 全量 CRC32，而未在设备上重算解压后整镜像 CRC——这是**不同的完整性取舍**，不是单纯更强；FCZ1 对最终镜像负责，我们对压缩载荷 + 结构/长度负责，并靠离线 Unicorn 逐字节重建补验证。
  - 相对 HYB2：XT4Z 不依赖原厂 NOR 加载链，卡上放完整可启动镜像的压缩版，所以 SD 读量 16.14 MB 远大于 HYB2 的 0.82–1.27 MB；但也不需要 X-T4 的 NOR loader 逆向与 overlay 身份体系。**读量上 HYB2 更激进，工程风险上 XT4Z 更可控**。

## 4. 分层建议：我们如何参考它们

### 4.1 已采用（不必重做）

1. **FujiMod PR #264 / openfugaku fast-read**：5,176 B、`0x2000..0x3438`；保留其 CMD18+SDMA、CMD6、CRC 重叠、I-cache、ROM 回退，不要改动程序本体；每次重定 base 只对齐 `ffinit` 的 CRC/长度/读取目标（[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)、[BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)）。
2. **XT4Z 自研容器与 stage**：跳零区间 + 逐段 LZ4 + 压缩载荷全长 CRC + 逐字节离线重建验证；q24/q25 已真机启动。不要退回再实现 XTS1。
3. **q24/q25 的硬件安全修复**：`-mno-unaligned-access`、消除未对齐 `LDRH`、显式对齐字读写、stage 失败 fail-closed（WFI）、成功后清 16 MB 压缩缓冲；这些与 PR #264 的 MMU-off 对齐教训一致，继续保留并做静态指令检查。
4. **卡文件保持 70,504,448 B**，只读取前 16.14 MB 压缩前缀，以兼容 XTDL v1 等长页差分与现有写卡流程（[BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)）。

### 4.2 立即可借鉴（低成本，先做）

1. **优先可信计时（最高优先级）**：
   - 按 [q27 证据](evidence/boot-timing-q27-20270102.txt) 的描述，q28 增加 PMCR/PMCNTENSET 回读、在解压入口与首帧前重新开启 PMU（`PMCR=9`）、并快照 RTOS tick；q28 离线已通过但尚未上机。上机后先确认 `FA/FB/FC/FE` 时间流量有效，再谈优化。
   - 如果 PMU 仍不可用，直接借鉴 GFX100S 的**拍摄法**：用 120/240 fps 拍下电源开关、后灯与 LCD，同卡同电池同显示设置，至少 5 次冷启动、构建交替，比较中位数与范围；它不需要在 boot 阶段塞仪表（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。
   - 同卡做 **q21 raw fast-read vs q25/XT4Z** 对照，而不是跨卡/跨版本比 12/24/16 s；q24 起 raw 镜像内容也变了（含 LUT 选择页等），不能把差异全归给 LZ4 stage。
2. **先排除卡与文件碎片**：xt3-cfw SAFETY 明确指出 fast boot 超过约 20 s 往往意味着 `ffboot.bin` 在卡上分片、loader 走了慢路径，应删掉重拷；X-T4-SDboot 也要求全新格式化、先 `ffboot.bin` 后 `ffinit.bin`、卡槽 1、满电（[SAFETY.md](https://github.com/johnborillo/xt3-cfw/blob/main/SAFETY.md)、[X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)）。在归因 q24 的 24 s 或 q25 的 16 s 前，先重建干净卡并确认文件连续。
3. **保持并补强失败诊断，不牺牲 fail-closed**：fast-read 自带“读失败/CRC 不符回退 ROM”，XT4Z stage 目前失败停 WFI；q26 的 `FD`、q28 的 `FA/FB` 这类事件应保留。可借鉴 xt3-cfw“异常回退 ROM 读”的思路评估 stage 层是否也要回退，但必须实测其恢复路径、代码空间（当前 stage 1,952 B / 上限 3,016 B）与对 RAM 状态的影响，不能直接塞入。
4. **复用 FCZ1 的读路径可观测性思路**：若计时显示“读卡+CRC”占大头，先回读/记录高速模式切换与 SDMA 是否实际生效、是否走了 ROM 回退，再考虑读取侧优化；对应 FCZ1 的 `hs` 结果与 `sdma` 状态位（[`xp5/speed.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp5/speed.rs)）。注意 stage 空间余量有限，新增遥测前先检查链接后大小。

### 4.3 中期可做（计时证明瓶颈之后）

1. **若“解压+清零”占大头**：
   - 优化 LZ4 编码参数（分块/加速度/run 划分）而不是只看压缩后体积；当前 stage 已由 fast-read hook 在 I-cache 开启时调用，且 q25 已改为显式对齐字拷贝，先确认这些在实测中确实生效。
   - 检查 stage 是否仍在 3,016 B 上限内、热路径是否被诊断代码挤占；q28 已到 1,952 B，余量约 1,064 B。不要占用 `0x3f00` 的 zero-ranges 保留区（当前未用）或覆盖模板 `0x4000`。
   - 若仍不够，再评估更重的压缩/编码或更大 stage 布局；这是最后手段，需重新验证对齐与缓存行为。
2. **若“读卡+CRC”占大头**：
   - 先确认高速模式、SDMA、卡速与碎片（见 4.2）。XT4Z 已把读量压到 16.14 MB，继续压缩的绝对收益开始变小（q21：整镜像 LZ4 16.27 MB vs 分段 16.14 MB，差距约 132 KiB），而解码/格式成本上升；不要为小体积牺牲时间。
   - 若考虑更强压缩（如 zstd/LZMA 等），先估算 Cortex-A7 解码时间与 stage/缓冲需求，再决定；当前没有证据表明读取仍是主导，因此**不先做**。
3. **完整性可选加固（FCZ1 式）**：
   - 我们目前设备上是“压缩载荷全长 CRC + stage 结构/边界/精确输出长度”，没有解压后整镜像 CRC；per-run CRC 字段只在离线校验用（[xt4_boot_stage.c](../../firmware/xt4_boot_stage.c)、[q24 证据](evidence/boot-speed-q24-alignment-fix-20270102.txt)）。
   - 若安全评估要求覆盖“解码器错误/RAM 在解压中损坏”，可考虑增加解压后整镜像 CRC32（FCZ1 做法）或恢复逐 run 校验；代价是额外遍历 70.5 MB 的 CPU 时间。先量成本、再决定；在此之前不要把当前方案描述成“有解压后全镜像 CRC”。
4. **回归与上游同步**：每次重生成 base 时保持 fast-read 程序字节不变，只对齐配置；把 X-T4 的实测结果与补丁回馈 openfugaku 有助于避免长期自行维护，但需遵循其 GPL-2.0 流程与归属。

### 4.4 长期不建议先做

1. **把 GFX100S HYB2 / NOR+overlay 移植到 X-T4**：无现成上游实现；需要 X-T4 专用 loader 逆向、NOR section 解包、身份/old-word 校验、四核与缓存维护，工作量和风险最高；只有在 P0/P1 证明读取仍是主瓶颈、且目标要求把 SD 读量逼近 1 MB 时才立项。不要照搬 GFX100S 的补丁地址、mode flag、身份块或 slot 常量。
2. **直接移植 openfugaku XP5 FCZ1 loader**：不可行；XP5 的 EL3/identity map/scratch 布局与 XP4 `ffinit` 不同。我们已有 XT4Z 等价思想实现，无需为“用上 FCZ1”而重写 XP5 loader 到 XP4。
3. **单独的 XTS1（稀疏-only）里程碑**：XT4Z 已用运行表跳过零区间并 LZ4 压缩；除非需要一个“无解压对照组”做实验，否则单独实现 XTS1 是重复劳动。
4. **X-T4-SDboot fastboot / 跳过 CRC / 采样校验**：为 1–3 s（且未真机验证）或更短校验牺牲完整性不值得；我们的 fast-read 已对 16.14 MB 压缩载荷做全量 CRC，强于采样和、范围也小于 70.5 MB。
5. **使用 xt3-cfw 的 flash stub 或任何写机内 NOR 的方案**：超出本项目“只走 SD 冷启动、不改机内 NOR”的范围，不采用。`xt4-212-patcher` 也不作为加速器，只作为内容 base 的离线工具。

## 5. 安全、可靠性与许可证

### 5.1 不改机内 NOR 与可恢复性

- 本调研涉及的加速路线（fast-read、XT4Z、xt3-cfw 的 SD fast loader、T4-SDboot fastboot、XP5 speed-loader、GFX100S HYB2）都以“不写机内 flash/NOR”为边界：XT4Z 走 SD 冷启动；HYB2 文档明确 `flash_writes=0`；X-T4-SDboot 说明拔卡/拔电池即回原厂；xt3-cfw 的 flash stub 是唯一例外且本项目不使用（[X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)、[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)、[xt3-cfw README](https://github.com/johnborillo/xt3-cfw)、[q22 证据](evidence/boot-speed-q22-xt4z-20270102.txt)）。
- 真机实验保持“只走 SD 冷启动、不写 NOR、保留可拔卡恢复路径”；异常时先断电、拔电池、拔卡，再正常开机。不要把 Unicorn/application-start 模拟器的通过当成真机通过证据（[sd-fastboot-phase1.txt](evidence/sd-fastboot-phase1.txt)、[BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)）。
- q22 的教训（两个项目独立踩到）：MMU 关闭时未对齐 `LDRH` 在硬件上触发 alignment fault，而当时 Unicorn 未建模，离线通过但真机不启动；q24 用 `-mno-unaligned-access` 修复并移除重复 CRC，q24/q25 真机可启动。PR #264 在 X-T3 上也遇到“fast 构建无灯挂起、模拟器却通过”，随后给 Unicorn 补了 MMU-off 对齐 fault 建模（[q24 证据](evidence/boot-speed-q24-alignment-fix-20270102.txt)、[q22 证据](evidence/boot-speed-q22-xt4z-20270102.txt)、[PR #264](https://github.com/justjake/fujimod/pull/264)）。今后任何 stage 改动都要做对齐指令检查与硬件语义测试。

### 5.2 完整性权衡

- **fastboot 跳过 70.5 MB CRC32**：代价是损坏/不完整的镜像可能被直接交给后续启动；收益按 Release 仅约 1–3 s 且**未真机验证**（[X-T4-SDboot Releases](https://github.com/Kailujiang/X-T4-SDboot/releases)）。我们不采用。
- **xt3-cfw 采样和**：每 64 B 只看 4 B 做旋转累加，不能发现未采样字节的损坏，强度明显低于全长 CRC32（[tools/xt3_build.py](https://github.com/johnborillo/xt3-cfw/blob/main/tools/xt3_build.py)）。我们不采用其校验方式。
- **XT4Z 当前校验范围**：fast-read 在 stage 前验证完整 16.14 MB 压缩载荷的 CRC32（与 `ffinit` 期望值比较）；stage 验证 XT4Z 头、版本、边界、运行表有序不重叠、每段精确输出长度，并在失败时停在 WFI。per-run/头 CRC 字段保留在格式里供离线校验，**设备上不重算**；因此它保证“读到的压缩载荷正确 + 解码结构/长度正确”，没有在设备上对 70.5 MB 解压结果再做一次 CRC（[xt4_boot_stage.c](../../firmware/xt4_boot_stage.c)、[q24 证据](evidence/boot-speed-q24-alignment-fix-20270102.txt)）。离线 Unicorn 已做逐字节重建；若安全模型需要覆盖解码器缺陷或 RAM 位翻转，按 4.3 第 3 条加“解压后整镜像 CRC”并先测开销。
- **HYB2 多道门**：容器 magic/长度/CRC32 + 嵌入的 stock 身份 SHA-256 + 运行时逐条 old-word 比较，失败红灯停机；这是因为它在原厂镜像上打补丁，需要同时确认“底座身份”和“补丁命中”，且其校验/拷贝经过 quick-boot 优化后仍全部保留（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。可借鉴的是分层验证与 fail-closed，而不是具体常量。

### 5.3 计时与验证纪律

- 仓库操作者观测：q21 ~12 s、q24 ~24 s、q25 ~16 s；q26 计时交接成功但 CP15 c14 返回 0（`FC` 全零）；q27 的 PMU 在首帧前已被关闭（`FC` 的 b/c/d 为 0，`FE` 见 `PMCR=0x41072000`，E=0），不能换算秒数；q28 离线回归通过、待写卡冷启动读取 `FA/FB/FC/FE`（[q22 证据](evidence/boot-speed-q22-xt4z-20270102.txt)、[q25 证据](evidence/boot-timing-q25-20270102.txt)、[q26 证据](evidence/boot-timing-q26-20270102.txt)、[q27 证据](evidence/boot-timing-q27-20270102.txt)）。
- 这些秒数是操作者单次/少量观测，不是受控 A/B；q21 与 q24/q25 的镜像内容和测量条件也不同。方法上借鉴 GFX100S 的“同条件、交替构建、≥5 次冷启动、比较中位数/范围、用 120/240 fps 拍电源开关+后灯+LCD”，以及 xt3-cfw 的“去掉卡文件分片再测”。先确认仪器本身可信，再优化。
- 模拟器/离线只能证明格式与解码正确：Unicorn 不建模真实 SD 传输、主频/缓存行为与部分 alignment fault；GFX100S 文档也明确 guest 指令数不含初始 SD 传输与内核后启动、不能换算 wall time（[BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)）。

### 5.4 许可证与来源

| 项目 | 许可证（2027-01-02 核实） | 对本项目的含义 |
|---|---|---|
| justjake/fujimod（FujiMod） | **GPL-2.0**（[LICENSE](https://github.com/justjake/fujimod/blob/main/LICENSE)，GNU GPL v2 文本） | 与我们的 GPL-2.0-only 兼容；复制/修改其代码需遵守 GPL 源码与声明要求；PR #264 的 `sd_card_fast_read.rs` 还内嵌 xt3-cfw 的 MIT 声明 |
| openfugaku/openfugaku-tools | **GPL-2.0**（[LICENSE](https://github.com/openfugaku/openfugaku-tools/blob/main/LICENSE)，README 亦声明 GPL v2） | 我们生成 fast base 与参考 XP4/XP5 源码的上游；使用时保留其许可与归属 |
| johnborillo/xt3-cfw | **MIT**（[LICENSE](https://github.com/johnborillo/xt3-cfw/blob/main/LICENSE)，Copyright (c) 2026 the xt3-cfw contributors） | 若复制其代码/文档需保留版权与 MIT 许可声明；其仓库声明不含 Fujifilm/FujiMod 文件，构建需自备输入 |
| Kailujiang/X-T4-SDboot | **MIT**（[LICENSE](https://github.com/Kailujiang/X-T4-SDboot/blob/main/LICENSE)，Copyright (c) 2026 Kailujiang） | 其项目文件为 MIT；但其发布包含基于改版固件内容生成的 `ffinit`/`ffboot`，对外再分发前还要核对 FujiMod/xt4-212 及固件内容的授权（本项目 README 已提示） |
| YutingXu/GFX100SFirmwarePatch | **GPL-2.0**（GitHub API 识别；仓库附 GPL v2 LICENSE） | 与 GPL 项目兼容，但代码 GFX100S 2.13 专用；复制其 quick-boot/校验代码前确认适配与声明 |
| XT4-research/xt4-212-patcher | **无许可证声明**（根目录无 LICENSE，GitHub API `license: null`；README 只有免责声明） | 不能默认按 MIT/GPL 复用其代码或再分发其产物；本项目仅经 X-T4-SDboot 间接使用其生成的 base，对外发布前应取得作者许可/确认 |
| Fujifilm 官方固件 | 版权归 FUJIFILM；上述仓库均不附带原厂 `FWUP0024.DAT` | 构建需用户自备合法取得的官方文件；本仓库不附带/不发布原厂或第三方固件二进制 |

（以上为工程核对，不构成法律意见；对外发布前以各上游最新 LICENSE/README 为准。）

## 6. 不确定点

- q21 ~12 s、q24 ~24 s、q25 ~16 s 都是仓库记录的操作者观测，不是受控中位数；q24 起 raw 镜像还包含 LUT 选择页等应用侧改动，**不能把 24/16 s 直接归因于 LZ4 stage**。碎片、卡速、槽位、电量与测量口径都未完全控制。
- q28 诊断尚未上机；即使上机，PMU 仍可能再次在被测点前被关闭或出现回绕/换算问题，需以 `FA/FB/FE` 实测为准，并准备拍摄法交叉验证。
- “截至 2027-01-02 没有 X-T4 HYB2/quick-boot 上游实现”基于对 YutingXu/GFX100SFirmwarePatch、justjake/fujimod、openfugaku/openfugaku-tools、xt3-cfw、X-T4-SDboot 的 README 与 main 树检索；不能排除未公开或未索引的工作。
- xt3-cfw 的 fast `ffboot` 具体大小未计算（需要组合 FujiMod zip 与官方 X-T4 DAT 运行其构建脚本）；其 ~5 s 是作者在一台 X-T3 5.11 上的报告，不是 X-T4 数据。
- xt4-212-patcher 无许可证，需作者明确授权范围。
- 本次未对 X-T4 fast-read 本身做独立吞吐测量；“约 12 s”是 q21 整机冷启动观测（用户报告），不是分段吞吐。

## 7. 主要来源

- 本仓库：[BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)、[SD-BOOT-SPEED.md](SD-BOOT-SPEED.md)、[sd-fastboot-phase1.txt](evidence/sd-fastboot-phase1.txt)、[q22 证据](evidence/boot-speed-q22-xt4z-20270102.txt)、[q24 证据](evidence/boot-speed-q24-alignment-fix-20270102.txt)、[q25 证据](evidence/boot-timing-q25-20270102.txt)、[q26 证据](evidence/boot-timing-q26-20270102.txt)、[q27 证据](evidence/boot-timing-q27-20270102.txt)、[xt4_boot_stage.c](../../firmware/xt4_boot_stage.c)
- FujiMod PR #264：<https://github.com/justjake/fujimod/pull/264>
- openfugaku recovery：[README](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/README.md)、[`xp4/sd_card_fast_read.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/sd_card_fast_read.rs)、[`xp4/zero_ranges.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp4/zero_ranges.rs)、[`xp5/speed.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/xp5/speed.rs)、[`lib.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/src/lib.rs)、[`xp4_fast_sd_card.rs`](https://github.com/openfugaku/openfugaku-tools/blob/main/crates/recovery/examples/xp4_fast_sd_card.rs)
- xt3-cfw：[README](https://github.com/johnborillo/xt3-cfw)、[how-it-works.md](https://github.com/johnborillo/xt3-cfw/blob/main/docs/how-it-works.md)、[firmware/README.md](https://github.com/johnborillo/xt3-cfw/blob/main/firmware/README.md)、[tools/xt3_build.py](https://github.com/johnborillo/xt3-cfw/blob/main/tools/xt3_build.py)、[SAFETY.md](https://github.com/johnborillo/xt3-cfw/blob/main/SAFETY.md)、[LICENSE](https://github.com/johnborillo/xt3-cfw/blob/main/LICENSE)
- X-T4-SDboot：[README](https://github.com/Kailujiang/X-T4-SDboot)、[Releases](https://github.com/Kailujiang/X-T4-SDboot/releases)、[LICENSE](https://github.com/Kailujiang/X-T4-SDboot/blob/main/LICENSE)
- GFX100S：[README](https://github.com/YutingXu/GFX100SFirmwarePatch)、[docs/BOOT_SPEED.md](https://github.com/YutingXu/GFX100SFirmwarePatch/blob/main/docs/BOOT_SPEED.md)
- xt4-212-patcher：[README](https://github.com/XT4-research/xt4-212-patcher)

## 8. 对本项目的下一步优先级

1. **P0（现在，先不再改 loader）**：完成可信计时。优先把已离线通过的 q28 诊断安全下发并读回 `FA/FB/FC/FE`（先确保卡可恢复）；并行用 120/240 fps 拍摄法做 **q21 raw fast-read vs q25/XT4Z** 的同卡、同条件、交替 3–5 次冷启动 A/B，比较中位数/范围。同时在干净格式化卡上重拷两文件，排除分片/慢路径。目标：把约 12/24/16 s 的差异拆成“读卡+CRC / 解压+清零 / 加载后到首帧”，并确认 fast-read 是否真的走了高速+SDMA、有没有回退。
2. **P1（拿到分段后，只动一个变量）**：
   - 若“读卡+CRC”占大头：先查 CMD6 高速、SDMA、卡速与文件碎片；读量已压到 16.14 MB，再压的绝对收益有限，不要先改压缩格式。
   - 若“解压+清零”占大头：在保持对齐访问、I-cache 开启、压缩载荷全长 CRC 与 fail-closed 的前提下，优化 stage 与 LZ4 参数（块/加速度/run 划分），并检查 stage 仍在 3,016 B 内。参考 GFX100S 的“局部 I-cache + 字长拷贝/CRC”思路，但我们已在 I-cache 开启的 hook 内运行，不要重复添加。
   - 任何情况下不采用“跳过 CRC”“采样校验”或写入 NOR 的方案；若需要更强完整性，再评估 FCZ1 式解压后整镜像 CRC 的开销。
3. **P2（仅当 P0/P1 证明 XT4Z 仍达不到目标）**：才考虑更重的压缩/格式，或为 X-T4 单独立项做 NOR+overlay 可行性逆向（无上游实现、成本最高）。不要直接移植 GFX100S 常量或 XP5 loader。
4. **P3（持续）**：核对许可证与归属（尤其 xt4-212-patcher 无 LICENSE、MIT 声明保留）；保持只走 SD 冷启动/不改 NOR 与可拔卡恢复路径；把本调研结论同步回项目文档与证据文件（本文只新建本文件，不改动其他文件）。
