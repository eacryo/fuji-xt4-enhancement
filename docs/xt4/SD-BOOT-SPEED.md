# X-T4 SD 冷启动速度与 GFX100S 快速启动方案分析（2026-12-29）

状态：2026-12-29 分析记录；当时 **X-T4 fast-read 镜像尚未真机验证**（后续 q20/q21
已以此 fast-read `ffinit` 冷启动）。所有真机实验仍须坚持"只走 SD 冷启动、不写机内
闪存"；失败恢复为先拔电池、再拔 SD 卡，正常开机回原厂。

> **2027-01-02 更新**：q21 已把 fast-read `ffinit` 作为当前基线（4,492 个非零字节的
> fast-read 程序在 `0x2000..0x3400`）。在已有 fast-read 之上，对“跳过零页 35.21 MB /
> LZ4 16.14–16.28 MB / 原厂固件+差异 overlay 0.45–1.43 MB”的重新测量、启动器改造量、
> 风险与推荐顺序见 [BOOT-SPEED-REDUCTION.md](BOOT-SPEED-REDUCTION.md)。该文为方案研究
> 与离线格式原型，尚未改 `ffinit` 装载器或写入相机；本页保留 2026-12-29 的分析背景。

## 1. 现在的速度基线

当前测试包 / X-T4-SDboot v1 使用的是 **full-image cold 布局**：`ffinit.bin`（43,112 B）
通过相机原厂 FileApi 把 `ffboot.bin`（70,504,448 B，约 70.5 MB 原始 RAM 镜像）整块读入
内存，再做 CRC32 校验并进入 RAM。

- 上游 [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot) 实测/说明：
  冷启动固定黑屏约 **65 秒**（把 70.5 MB `ffboot.bin` 读入 RAM 的时间），之后进入系统；
  "快启版" `ffinit.bin` 只跳过 70.5 MB 的 CRC32 校验，**约省 1–3 秒**。
- 本仓库当前测试包中的 fastboot `ffinit` 与 normal `ffinit` 只差 4 字节
  （偏移 `0x42C8` 附近的一条分支），`ffboot.bin` 完全相同；因此 fastboot 不是数量级优化。
- 原厂从机内 NOR 启动的正常速度：Fujifilm 官方 X-T4 规格标称启动时间约 **0.39 秒**
  （[Fujifilm X-T4 中国官网](https://www.fujifilm-x.com/zh-cn/products/cameras/x-t4/)）。
  这是原厂内部启动，不是 SD 卡启动。
- 因此：
  - **当前全镜像布局的"正常 SD 启动"**：作者环境约 **65 秒**（有效吞吐约 1.08 MB/s）。
  - **用户实测 3–5 分钟**：明显异常（约 0.25–0.4 MB/s，慢 3–5 倍）。优先排查卡和格式，
    而不是先改固件。
  - **改 fast-read 后的预期**：取决于卡的高速度模式与 SD 主机实际吞吐，传输 70.5 MB
    在 10–20 MB/s 下约需 3.5–7 秒，整机有望从分钟级降到十几秒量级；**X-T4 未实测**，
    不要当成承诺。参考 openfugaku 的 X-T3 5.11：boot ROM 读约 35 秒到绿灯，
    fast-read + bound packed stage 约 5 秒到 live view（其他机身未测）。
- 当前附带的 `LUT.CUB` 只有 970,388 B，按同样低速读取大约只增加 1–5 秒，**不是 3–5 分钟
  的主因**。

### 先做的排查（不改固件）

1. 换一张确定正常的 UHS-I/UHS-II 卡（建议 32–64 GB 名牌卡），在电脑上做**完整格式化**
   为 exFAT 或 FAT32，簇大小用默认或 64 KiB 试一次；不要用长期拍满、碎片很多的卡。
2. 卡根目录只保留 `ffboot.bin`、`ffinit.bin`（以及需要的 `LUT.CUB`），**插 1 号槽**，
   满电，先切 PROVIA、自动关机设为关；先拷 `ffboot.bin` 再拷 `ffinit.bin`。
3. 排除假卡/坏卡（用 H2testw / F3 检查），并确认卡在相机里能正常高速读写。
4. 用另一张卡对比计时；记录"按下电源开关 → 绿灯 → 可操作/进入系统"的时间。
5. 如果换好卡后仍在 2–3 分钟以上，说明是 v1 FileApi 全镜像读路径与卡不匹配，直接换用
   下面的 fast-read 方案。
6. 只想立刻省一点：换上 fastboot 版 `ffinit`（确认库中 `firmware` 的 SDboot pair），
   但预期只省 1–3 秒，不能解决 3–5 分钟问题。

## 2. 立即可用的加速方案：openfugaku / FujiMod 的 XP4 Fast SD read

openfugaku（FujiMod 上游）已经在 `crates/recovery` 里提供通用 XP4 实现：

- 示例：`crates/recovery/examples/xp4_fast_sd_card.rs`
  （`recipe.build_with_sd_card_read(&dat, SdCardRead::Fast)`）。
- 核心：把 fast-read 程序放进 `ffinit` 的零间隙文件偏移 **0x2000**
  （SRAM `0xFFF12000`），ffinit 长度仍为 43,112 B；`ffinit` 的读指针、CRC 例程和
  load / enter-RAM 分支被重定向。第一块 4 KiB 走 boot ROM，其余通过 SD 主机
  **CMD18 + SDMA** 读取，SDMA 读下一块时重叠计算 CRC32，失败可回退 boot ROM；
  装载期间打开 I-cache。
- 生成：用官方 X-T4 2.12 `FWUP0024.DAT` 在干净 openfugaku checkout 中编译
  `xp4_fast_sd_card` 示例（本机约 2 分 20 秒），得到一对新的 `ffinit.bin`/`ffboot.bin`。
  本机生成的 base：`/tmp/xt4-openfugaku-base/`：
  - `ffinit.bin` 43,112 B，SHA-256 `02893d172e7dfda28989aef97084c58b85b5a8d5e2c38a1cc680163b0428c454`；
    其中 `0x2000..0x3400` 有 4,492 个非零字节的 fast-read 程序，旧 SDboot ffinit 该区全零。
  - `ffboot.bin` 70,504,448 B，SHA-256 `938c8a213673ec8a54856a0d0cea4201248ee05a96d72f9bc569d8bcf256267a`；
    为官方 2.12 stock RAM 镜像（**不含 xt4-212-patcher 附加功能**）。

### 本机已经做到哪一步

1. 用当前全部模块（FULL 安全 AF + logger + eye model + LUT）在 openfugaku fast base 上
   重建成功，输出在 `/tmp/xt4-lut-fast-image/`：
   - `ffboot.bin` SHA-256 `cc58c18d2e5da1a72a18f7eecfae328221b22451e660b837966ec1807f39e791`
   - `ffinit.bin` SHA-256 `5b4e2f67de1383f17c4ccc5bfecfc5fa349c7ed2720506fe915f3347db9d73b2`
   - 该 ffinit 与 openfugaku base 只差 `0x4788..0x478b` 的 CRC 字段（4 字节），
     fast-read 程序与重定向分支完整保留。
2. FujiMod X-T4 application-start 模拟器验证（仅验证 application 层，不执行 ffinit 的
   SD 读路径）：
   - warm 17³：exit 0、`failure: null`、`unmodeled_system: []`、LUT READY=1、view 1 匹配；
   - BW 33³（LUT.CUB）：exit 0、`failure: null`、`unmodeled_system: []`、120 次读、
     970,388 B、READY=1、view 1 匹配、1846 个灰阶。
3. **测试包已打包**：`artifacts/xt4-2.12-lut-fastboot-experimental/`（及同名 `.zip`），
   含 `ffboot.bin`、`ffinit.bin`、`LUT.CUB`、`README.txt`、`SHA256SUMS`、`build-report.json`、
   `rollback.json`；详细证据见 `docs/xt4/evidence/sd-fastboot-phase1.txt`。
4. 模拟器还补跑了**只按快门（S1 半按 800ms + S2 全按 150ms、不碰菜单）**路径
   （`/tmp/xt4-fast-pass-shutter/run-80669-1798533857771`）：exit 0、`failure: null`、
   `unmodeled_system: []`，`READY=1`，`HITS_ENABLE=83`、`PARAM/COUNT/PTR/CUSTOM=10`，
   **view 0 与 view 1 都匹配 LUT 表**。
5. **注意**：模拟器不会执行录 ROM→ffinit→读 SD 的冷启动路径，因此 fast-read 是否在真机
   走到 SD 主机高速读、真实启动耗时，都还没有硬件证据。

### 保留 xt4-212 功能的候选组合（已构建，未验证）

openfugaku base 是官方 stock 2.12，会丢掉 X-T4-SDboot 底子里的 NOSTALGIC Neg./REALA ACE、
F-Log2、2 小时录像、多画幅等 xt4-212-patcher 修改。对比两版 `ffboot.bin`：

- 前 **0x1E902C** 字节（含 `0x0..0x5B0C0` 的 loader/kernel 区及中间数据）**完全相同**；
- 首个差异在 `0x1E902C`，差异集中在应用/资源段（共 451,090 字节不同，属 xt4-212 改动）。

因此本机用 openfugaku 的 fast `ffinit` 配上 X-T4-SDboot 的 xt4-212 `ffboot`，只改 ffinit
的 CRC 字段（`0x4788`）后重新构建成功，输出 `/tmp/xt4-hybrid-fast-212/`：

- `ffboot.bin` SHA-256 `ea92d9723253422a9916f53014c4d33cdcb8b2b18e531e37ec6be771b8289786`
  （与当前最终 xt4-212 测试包的 ffboot 逐字节相同，包含 LUT/日志/AF 模块）；
- `ffinit.bin` SHA-256 `5bd8236273586e8b68715b04c4eff32dc1203c800fa2ac8cc530c654288ff7fe`
  （fast-read 程序在 `0x2000..0x3400`，期望 CRC 已更新为修改后 ffboot 的 CRC `0x7d9abe9e`）。

结构上兼容理由：fast `ffinit` 的 loader 模板与旧 pair 相同，唯一预期校验（CRC/长度/span）
已匹配，ffboot 中它要进入的早期 loader/kernel 区与 stock 完全一致。**但这是未经真机
验证的组合，不保证可启动**；建议真机顺序：

1. 先测本测试包 `artifacts/xt4-2.12-lut-fastboot-experimental/`（fast base + 本项目模块）；
   如果启动失败、无法判断是 base 还是模块问题，再用**未修改的 openfugaku fast base pair**
   （`/tmp/xt4-openfugaku-base/` 原始文件）单独做一次 SD 冷启动对照；
2. 如果还需要 xt4-212 附加功能，再测 `/tmp/xt4-hybrid-fast-212/`（保留 xt4-212 功能 +
   fast 读，**未验证**，尚未打包）。

每次只换一对同批构建的 `ffinit.bin`/`ffboot.bin`，不混用；异常立即拔电池、拔卡。

## 3. GFX100S 的快速启动是怎么实现的

参考仓库：[YutingXu/GFX100SFirmwarePatch](https://github.com/YutingXu/GFX100SFirmwarePatch)
（GFX100S 2.13，GPL-2.0-only）。它快在三层叠加，而不是单纯"把文件压小"：

### (a) ffinit 内 fast SD read（通用 XP4 资产）

与第 2 节同源的 `sd-boot-v1-xp4-sd-card-fast-read` 程序（5,176 B）放在 ffinit 零间隙
`0x2000`，首 4 KiB 走 boot ROM、其余 CMD18+SDMA，CRC 与读取重叠，支持 ROM 回退；
并附带早亮绿灯等 GFX100S 专属逻辑。对应 `packer/hyb2_sd_pack.py` 的
`_install_fast_read` / `build_xp4_ffinit`。

### (b) HYB2 紧凑覆盖层：只从 SD 读约 1 MB，原厂固件从机内 NOR 加载

这是它比 X-T4 SDboot 快的根本原因：

- **不在 SD 卡上放 70.5 MB 全 RAM 镜像**；`ffboot.bin` 只包含原厂 loader 的 256 KiB
  （DAT `0x20274..0x60274`）＋ HYB2 载荷（默认 full profile 约 1.27 MB，quick 约 0.82 MB）。
- 相机仍从 SD 卡启动，但原厂各段由 loader 从**机内 NOR** 读取/解压；HYB2 在内核运行前
  把修改 overlay 应用到内存中的原厂镜像上（校验、copy/zero、old-word 逐条验证）。
- GFX100S 2.13 的 loader 固定补丁点：`0x154` 暂存/解包、`0x678` 解包全部 NOR、
  `0x10F0` 次核 LZ 循环、`0x180` 校验并应用补丁；此外原厂 `0x678` 只解 section 5，
  HYB2 在此额外从 NOR 读 14.125 MiB（section 6、overlays、两个资源 bank）并标记预载。
- `ffboot` 体积数据（full profile）：默认 HYB2 1,270,084 B；quick HYB2 **823,708 B**
  （−35.1%）。核心数据来自 `docs/BOOT_SPEED.md`。
- 三道门：HYB2 magic/length/CRC32、嵌入 stock 身份块 SHA-256、运行时 old-word 比较；
  失败亮红灯停机。全程 `flash_writes=0`。

### (c) quick-boot：减少打包后的校验/暂存/拷贝指令，打开 I-cache

- 默认开启 `--quick-boot`（`patch.py`），`--no-quick-boot --no-loader-icache` 回到旧 loader。
- 两个 slot 等长时先暂存 A 两次、再把 B 相对 A 的差异字作为 region record 回写（全量例子：
  1,701 个差异字、704 段）；元数据上限 124 KiB。
- `quick_crc` 用 4 张 slicing 表（4 KiB），每轮 4 字节并局部开 I-cache；拷贝/清零 32 B/轮；
  所有 CRC、身份校验、old-word 比较、清零与四核交接都保留。
- 实测（模拟器指令数，full profile）：校验+暂存 13,607,111→2,234,102（−83.6%），
  校验+应用 2,724,851→417,725（−84.7%），两阶段合计 −83.8%；Core 0 从 RAM 入口到
  kernel 62,878,494→49,171,379（−21.8%）。
- 作者在一台相机上两次启动测得"自己这部分"约 **0.31 秒 vs 1.99 秒**；
  **整机对原厂启动未测**。原厂 GFX100S 参考值（Fujifilm 约 0.5 s、Image Engineering
  1.8 s）只是不同口径的背景，不是 HYB2 实测。

## 4. 能否移植到 X-T4？

### 可以立刻用：fast SD read

Fast-read 程序本身是通用 XP4/ARMv7-A 资产，openfugaku 已经做成 X-T4 2.12 recipe 的
`SdCardRead::Fast`，本机也已完成构建和 application 层模拟器验证（见第 2 节）。
它把"从 boot ROM 读 70.5 MB"换成"SD 主机高速读 70.5 MB"，是当前成本最低、收益最大的
一步；但**仍需真机验证**。

### 不能直接搬：HYB2 混合覆盖层

HYB2 的**容器/quick 辅助代码**（ARM 汇编）形式上可复用，但其核心内容绑定 GFX100S 2.13：

- loader 固定补丁点与旧指令（`0x154`/`0x678`/`0x10F0`/`0x180`）在 X-T4 上不存在对应
  指令（X-T4 的 `0x678` 是 `0xE592200C`，不是 GFX 的 BL）；mode flag 在 X-T4 是 `0xB060`
  而非 `0xB3D8`。
- LED 描述符/GPIO、NOR section 布局与预载地址、stock 身份块、old-word 补丁表、HYB2
  slot/room 常量、`FWUP0026.DAT` 2.13 的严格大小/SHA 都是 GFX100S 专属。
- 要移植到 X-T4 2.12，需要重新做：定位 X-T4 loader 的 section 5/6 NOR 解包、校验/应用、
  次核 LZ 循环、绿灯 GPIO 等 hook 点并写新 stub；找 X-T4 自己的身份/witness 块与 old-word
  表；把现有模块/钩子/槽位映射成 overlay region；让 ffinit 只读约 1–2 MB 的紧凑 ffboot。
- 工作量与风险：**中等偏高**，需要深入反汇编 loader + 四核交接/缓存维护验证。好处是
  SD 读取可从 70.5 MB 降到约 1–2 MB，但 NOR 读取/解压仍在，不是"秒开"；且失败会停住或
  亮红灯（仍不写 flash，可拔卡回退）。openfugaku 的 X-T4 recipe 已经给出冷启动计划、
  NOR regions（section5 `0x1021000`、section6 `0x1E0F000`、overlays `0x3979000` 等）与
  BSS，能降低定位成本，但没有现成的 X-T4 HYB2 实现。

### 压缩/稀疏全镜像（中间路线，偏研究）

70.5 MB ffboot 中 63.5% 是零字节，`xz -9` 约 7.1 MB、`zstd -19` 约 8.7 MB、`zlib -6`
约 11.0 MB；但当前 ffinit 不会解压，需要自写 ARM 解包/散读/重算 CRC 代码，且 fast-read
已占 `0x2000..0x3438`，零间隙余量很紧（openfugaku 的 `bind_packed_stage` 只服务 ≤0x2000 B
的 X-T3 式 packed stage，不是通用全镜像压缩）。它仍是全量 base，不能省启动后 CPU 工作，
适合作为 fast-read 仍不够快后的实验，不如 HYB2 干净。

## 5. 建议

1. **先排查 3–5 分钟**：换好卡、完整格式化、只放两文件、槽 1 复测；若仍慢，问题在 v1
   FileApi 路径而不是 LUT。
2. **测 fast-read**：先用未修改的 openfugaku X-T4 fast base 真机冷启动，确认能启动并计时；
   确认 SD 读路径确实走到高速模式（如仍慢，检查卡或是否回退 ROM）。
3. **再加载模块**：测试 `/tmp/xt4-lut-fast-image/`（含当前 LUT/日志/AF 模块）；模拟器
   application 层已过，真机 ISP 颜色/缓存/句柄容量仍需验证。
4. **最后考虑保留 xt4-212 功能**：测试 `/tmp/xt4-hybrid-fast-212/`，或接受 stock 2.12
   base 的取舍。
5. **HYB2 式移植**：只有当 fast-read 仍达不到目标且愿意投入中高工程量时再做；建议单独立项，
   先逆向 X-T4 loader/NOR 流程，再设计 X-T4 自己的 overlay 容器与校验。

## 参考

- [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)
- [openfugaku/openfugaku-tools recovery](https://github.com/openfugaku/openfugaku-tools)
- [YutingXu/GFX100SFirmwarePatch](https://github.com/YutingXu/GFX100SFirmwarePatch)
- [Fujifilm X-T4 官方规格（启动时间约 0.39 秒）](https://www.fujifilm-x.com/zh-cn/products/cameras/x-t4/)
