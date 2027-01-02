# X-T4 SD 启动加速方案评估（q21 实测，2027-01-02）

状态：**q21 方案研究 + 2027-01-02 XT4Z LZ4 装载器原型已实施并写卡**。稀疏/overlay
路线仍为方案；XT4Z 路线已经完成 ffinit 空隙内的解压 stage、Unicorn 逐字节验证、
SD_OTA 写卡 `status=0`，真机冷启动耗时待实测。详见
[q22 实施证据](evidence/boot-speed-q22-xt4z-20270102.txt)。

## 1. 结论

当前 q21 冷启动已经在使用 fast-read `ffinit`：`ffinit` 偏移 `0x2000..0x3438` 有
5,176 字节的 XP4 fast-read 程序（4,492 个非零字节），它通过 SD 主机 CMD18+SDMA 读取
70.5 MB 的 `ffboot.bin` 全 RAM 镜像。因而下表比较的是“在已有 fast-read 基础上继续
减少 SD 读取量”，不是从 boot ROM 慢读切换到 fast-read。

| 路线 | 实测启动读取量 | 相对 70.50 MB 减少 | 当前能否直接使用 | 评价 |
|---|---:|---:|---|---|
| 当前 q21：fast-read + 原始全镜像 | 70,504,448 B（70.50 MB） | — | 已经具备 | 基线；真实耗时待测 |
| XTS1：跳过 4 KiB 全零页 | 35,217,408 B（35.22 MB） | 50.05% | 否，需要新 XP4 loader | 无解压 CPU；最适合作为低风险第一阶段 |
| XT4Z：非零区间 LZ4-1 | 16,142,907 B（16.14 MB） | 77.10% | 否，需要 XP4 LZ4 loader | **中期推荐**；读量最小且仍不碰 NOR 启动链 |
| 整镜像 LZ4-1 单块 | 16,274,517 B（16.27 MB） | 76.92% | 否 | 与上项接近；分段方案略小且便于校验 |
| 原厂 NOR 固件 + 差异 overlay | 1,430,206 B 原始页复制；LZ4 XOR 后 450,554 B | 98.0%–99.4% | 否，需要 X-T4 专用早期 loader | **长期最优**，但工程量/风险最高，不是短期可落地项 |

**推荐顺序：先量化当前 fast-read 的真实吞吐；若 SD 读量仍是主要耗时，按
`XTS1 稀疏（验证新装载框架）→ XT4Z LZ4（最终读取量）` 分两阶段推进。
“原厂固件 + 差异补丁”的 1–2 MB 读取量估计成立，但现有上游只对 EXR/XP5 提供了
对应启动 overlay 路径，X-T4 XP4 需要单独逆向和实现 LOADER，不应作为第一步。**

**卡上文件长度建议保持 70,504,448 B。** XTS1/XT4Z 容器只填充文件前部，尾部用零填充到
原长度。这样相机仍按当前长度读写 `FFBOOT.BIN`，现有 `XTDL` v1 页差分不需要支持截断；
新 loader 只读取头部记录的有效载荷长度。否则 V1 页差分明确要求新旧文件等长。

## 2. q21 基线与镜像形状

测量对象：

- `ffboot.bin` 70,504,448 B，SHA-256
  `1750eb02c1025be7e4a6809df852e17f2683b31cddd36b40480e47896e743dc4`
- `ffinit.bin` 43,112 B，SHA-256
  `2d795ba78ba1b564321c5ed9839ee2649a6d7e71a88e7d0ef1e86eefc82644d9`
- 官方 openfugaku stock 2.12 对照 `ffboot.bin` 70,504,448 B，SHA-256
  `938c8a213673ec8a54856a0d0cea4201248ee05a96d72f9bc569d8bcf256267a`

`ffinit` 的 `+0x4784/+0x4788/+0x478C` 分别是期望长度、CRC32、64 KiB 对齐跨度；
q21 的 CRC `0x11fe8fb6` 与 `ffboot.bin` 一致。`ffinit` 除 CRC 字段外与 openfugaku
fast-read 模板相同，说明 fast-read 程序仍在，不是旧版慢读 `ffinit`。

q21 全镜像按 4 KiB 页统计：

- 17,213 页中 8,616 页为全零，占 **50.06%**；
- 非零页 8,597 页 = 35,213,312 B；
- 全零区域只有 26 段，非零区域 27 段，最大连续零段 4,714 页（18.41 MiB）；
- 因而不需要通用稀疏文件系统或 4 KiB 位图：27 条运行记录仅约 432 B，能放进一个
  4 KiB 头页。位图方案也可行，但运行表对启动器更直接。

## 3. 三条路线的实测结果

### 3.1 路线 A：跳过全零页（XTS1）

有效载荷 35,213,312 B；加 4 KiB 头页后启动需读 **35,217,408 B**，相对 70.50 MB
减少 **50.05%**。

`docs/xt4/SD-BOOT-SPEED.md` 已记录 openfugaku XP4 的 `bind_sd_card_zero_ranges`：
它只有 104 B、最多四段范围，而且是在全镜像读完、进入 RAM 前把范围写成零。
**它不会减少 SD 读取量**；即使四段选得最大，也仍要先读 70.5 MB。同理，
`bind_packed_stage` 是加载后的 copy/zero stage（元数据上限 `0x2000` B），不是压缩或
稀疏全镜像装载器。当前没有“删掉零页即可启动”的现成开关。

建议的 XTS1 磁盘格式（原型已实现）：

```text
4 KiB header:
  magic 'XTS1', version, header_bytes=4096, image_bytes=0x433d000,
  page_size=4096, page_count=17213, run_count=27, payload_bytes,
  image_crc32, header_crc32
  record[run_count]: {dst_page, file_payload_offset, page_count, payload_crc32}
payload: 每个非零页段按地址顺序原样拼接
file tail: 零填充到原 ffboot 长度 70,504,448 B（兼容页差分）
```

启动器流程：

1. 先把 4 KiB 头读到现有 fast-read scratch，校验 magic/版本/长度/头 CRC；
2. 对 27 条记录逐段使用 CMD18+SDMA 直接读到最终目标地址，边读边校验该段 CRC；
3. 对 26 段被跳过的零区间执行显式清零，不依赖 RAM 初值；
4. 对重建后的完整逻辑镜像计算/校验 image CRC，再按原 `ffinit_enter_ram` 交接。

优点：没有解压算法和输入窗口；运行表小；每条 SD 读都是大块连续 DMA；零页清零可用
32/64 位写循环，预计是内存带宽级（数十毫秒量级，但尚未在 Cortex-A7 上实测）。
风险：现有 fast-read 是按目标镜像连续读取的；分散到 27 段并补零/重组 CRC 仍需修改
XP4 汇编 loader。镜像 CRC 要覆盖逻辑零页，不能只校验非零载荷；否则零填充错误无法发现。

### 3.2 路线 B：LZ4 快速压缩（XT4Z）

q21 的实测压缩结果（LZ4-1，压缩在 Mac 上离线完成，启动只解压）：

| 分块方式 | 载荷/容器字节 | 相对原镜像 |
|---|---:|---:|
| 整镜像一个 raw LZ4 block | 16,274,517 B | −76.92% |
| 27 个非零区间分别 LZ4，4 KiB 头 | **16,142,907 B** | −77.10% |
| 1 MiB 独立块（估算） | 16,301,208 B | −76.88% |
| 64 KiB 独立块（估算） | 16,445,987 B | −76.67% |
| 16 KiB 独立块（估算） | 约 17.40 MB | −75.3% |
| 4 KiB 独立块（估算） | 19,192,744 B | −72.78% |

用户给出的 **16.28 MB** 与整镜像 LZ4-1 raw block 一致；原型 XT4Z 将非零区间分块，
略小 132 KiB，并且能沿用 XTS1 的零区间/目标地址表。每段独立压缩的代价是可校验/可
流式处理，收益是对齐地址和零页不需要压入块。

上游可复用设计：openfugaku 的 XP5 `--speed-loader --speed-options lz4` 已实现
`FCZ1` 格式（magic `FCZ1`、段数、各段压缩长度、逐个 raw LZ4 block）。它按请求中的
零区间切段，对零区间由 loader 清零；XP5 loader 把整个压缩文件读到 scratch DRAM
`0x30000000`，在 EL3 建立 identity map + data cache 后逐段解压到镜像偏移，再对完整
镜像算 CRC。X100VI 真机已用该路径启动并完成 Playback 验证。**但这是 XP5 的 loader，
不是 X-T4 的 XP4 fast-read；不能直接把 `--speed-options` 用在 X-T4 上。**

对 X-T4 的具体改造点：

- `ffinit` fast-read 程序结束于 `0x3438`，模板从 `0x4000` 开始；中间有 **3,016 B**
  零间隙。若保留现有 104 B zero-ranges stage（`0x3f00`），剩 **2,760 B**。
  LZ4 解压核心可以很小，但要加上格式解析、分段 SD 读、CRC/错误处理，必须按实际
  编译结果检查是否能放入，或替换/扩展现有 fast-read 程序。
- 当前 fast-read 配置里的 scratch 是 `0x04031000`，窗口 `0x4000`（16 KiB）。
  XP5 方案把 16 MB 压缩文件先读进 `0x30000000`；X-T4 在 boot 阶段是否能安全占用
  大块 DRAM、是否需要 MMU/cache 配置，尚未验证。避免这个问题的替代方案是把镜像分成
  更小的独立 LZ4 block（8/16/64 KiB），读一块到 16 KiB scratch，解压并写入目标，再
  读下一块。代价见上表：16 KiB 分块约多 1.3 MB，4 KiB 分块约多 3.0 MB。
- LZ4 解压期间必须把输出直接写到原 RAM 镜像地址，完成后按逻辑镜像 CRC；零区间可
  先清或由解压输出覆盖。SD 读、解压、清零的相对耗时必须实测，不能只看压缩率。

LZ4 运行时 CPU 成本没有在 X-T4 Cortex-A7 上测过。以 LZ4 的常见解压吞吐，70.5 MB
输出通常明显快于秒级 SD 传输，但若实测 fast-read 已接近 20–50 MB/s，解压/清零与
CRC 的 CPU 时间会占更大比例；此时 XTS1 的“无解压”可能更稳。**所以路线选择的
首要输入是当前真机吞吐，而不是压缩文件大小。** 本文不拿 PC 或模拟器速度冒充真机数据。

### 3.3 路线 C：原厂固件 + 差异 overlay

以官方 openfugaku stock 2.12 `ffboot.bin` 为基线，q21 与它的差异实测：

- 不同 4 KiB 页 **349 / 17,213 = 2.03%**；
- 不同字节 **609,310**；
- 差异页连成 111 段页运行；
- 349 个完整页原样复制 payload = 1,429,504 B；加页表/头约 **1,430,206 B**；
- 同样页做 XOR 后 LZ4-1，加页表约 **450,554 B**；完整页 LZ4 约 **698,017 B**。

因此“预计 1–2 MB”并不离谱，**1.43 MB 未压缩 overlay 就能覆盖当前全部改动**；
压缩后甚至不到 0.7 MB。这里没有把修改限制在 AI 菜单：差异包含 xt4-212 基础功能
和当前全部固件改动。

但它不是简单换一个文件：

1. 当前 XP4 SD 启动是“ROM 运行 `ffinit` → 读完整 70.5 MB 驻留 RAM 镜像 → 交接”。
   `ffboot.bin` 本身就是展开后的 RAM 镜像，不是 NOR 解包器。缩短它就必须换启动架构。
2. GFX100S HYB2 之所以只读约 1 MB，是因为它让原厂 loader 从**机内 NOR**读取并解压
   原厂 sections，再在内核前把 overlay 补进 RAM。X-T4 的 loader 指令、section/NOR
   解包、四核交接、缓存/MMU 都与 GFX100S 不同；`docs/xt4/SD-BOOT-SPEED.md` 已确认
   不能直接复制其固定补丁点。
3. 上游 openfugaku 当前也没有给 XP4 提供这条现成路径：`--ram-overlay` 只在
   EXR/EXR Pro/XP5 提供，`--ram-patches` 是 XP5 专用；XP4 `sd-boot-v1-startup` 仍以
   独立 `ffboot.bin` 启动。也就是说需要自己实现类似 X-T4 的“原厂启动 + overlay”
   早期 loader。
4. 需要先逆向验证并固定：X-T4 哪个 loader 入口负责从 NOR 解压/加载哪些 section、
   overlay 在原厂装载的哪个阶段应用、零初始化/BSS 何时发生、四核何时释放、缓存/MMU
   状态、失败如何停在安全状态。overlay 必须校验官方 stock 身份（版本/哈希/旧字或页
   CRC），失败不能把半截修改交给系统。
5. 即使实现，整机启动仍要执行原厂 NOR 解码、初始化与内核启动，不能把原厂
   0.39 s 的规格直接当作 SD 冷启动结果。收益是 SD 读取不再是瓶颈，且不改内部 NOR。

## 4. 读取时间模型与所需真机测量

`T_SD ≈ 读取字节 / 有效吞吐`。以下只是线性模型，**不含**卡初始化、固定 CPU/loader、
CRC、零页清零、LZ4 解压和 overlay 应用。表中的吞吐仅用于说明量级，不是对 X-T4 的
性能承诺。

| 有效吞吐 | 70.50 MB 原始 | 35.22 MB XTS1 | 16.14 MB XT4Z | 1.43 MB overlay |
|---:|---:|---:|---:|---:|
| 1 MB/s | 70.50 s | 35.22 s | 16.14 s | 1.43 s |
| 5 MB/s | 14.10 s | 7.04 s | 3.23 s | 0.29 s |
| 10 MB/s | 7.05 s | 3.52 s | 1.61 s | 0.14 s |
| 20 MB/s | 3.53 s | 1.76 s | 0.81 s | 0.07 s |
| 50 MB/s | 1.41 s | 0.70 s | 0.32 s | 0.03 s |

因此**第一步必须是计时，而不是直接改 loader**：

1. 用稳定 q21 镜像、干净卡、卡槽 1，记录“上电 → 绿灯 → 可操作/live view”至少三次；
2. 记录有效吞吐 `70.504 MB / 读取耗时`（若可测到阶段点；否则以整机耗时做上界判断）；
3. 如果整机时间主要来自开机初始化而不是 SD 读（例如换卡改变很小），先做 XT4Z 的收益
   会有限；如果读量仍占大头，再做 XT4Z/LZ4；
4. 任何 loader 改动先在离线/Unicorn fake-SD 测试通过；真机只走 SD 冷启动，不写 NOR，
   保留可拔卡恢复路径。现有 `test_lut_menu_emulator.py` 等应用启动模拟器不会执行
   boot ROM→ffinit→SD 读取，不能作为 loader 真机通过证据。

## 5. 离线原型与验证结果

新增工具（均为纯分析/格式原型，不改相机）：

- `tools/measure_boot_image.py`：对任意 ffboot/ffinit/官方 stock 计算零页、压缩、差异和
  fast-read/间隙统计。
- `tools/build_boot_container.py`：生成 XTS1 / XT4Z 参考容器并做完整重建校验；支持
  `--pad-to-image-size` 保持原卡上文件长度。

对 q21 的实测命令与结果：

```sh
python3 tools/measure_boot_image.py \
  --ffboot /tmp/xt4-hs-image-ai-q21final/ffboot.bin \
  --ffinit /tmp/xt4-hs-image-ai-q21final/ffinit.bin \
  --stock-ffboot /tmp/xt4-openfugaku-base/ffboot.bin

python3 tools/build_boot_container.py --ffboot /tmp/xt4-hs-image-ai-q21final/ffboot.bin \
  --format sparse --output /tmp/xt4-bootstudy/q21.xts1 --pad-to-image-size
python3 tools/build_boot_container.py --ffboot /tmp/xt4-hs-image-ai-q21final/ffboot.bin \
  --format lz4 --output /tmp/xt4-bootstudy/q21.xt4z --pad-to-image-size
```

原型产物（均在 `/tmp/xt4-bootstudy/`，**未写入相机**）：

| 文件 | 有效载荷/文件长度 | SHA-256 |
|---|---:|---|
| `q21.xts1` | 35,217,408 B / 35,217,408 B | `ce02d7b8d3230cb062b0f2949779f05c9ab9d0a98f0d4525695bfd998c550092` |
| `q21.xts1.padded` | 35,217,408 B / 70,504,448 B | `394df0455d84f87da5b189e70244add0eb45a7776cb8b8b41dc3b41b498e9219` |
| `q21.xt4z` | 16,142,907 B / 16,142,907 B | `f3155d5024284a2a0e31418b6760f94ef182241e865ab7af832eff687400d053` |
| `q21.xt4z.padded` | 16,142,907 B / 70,504,448 B | `f7d03261bfbe01092b52c5dcb1c1a3ec258f10926ee8637256e8c30b61abdccd` |

四个容器均完成“解包重建 → image CRC + 逐字节比较” PASS。**PASS 只证明容器格式和
离线打包/还原正确，不证明相机可启动**；loader 代码、scratch 安全性和真机时序仍是
待办。实际细节见 `docs/xt4/evidence/boot-speed-q21-20270102.txt`。

## 6. 建议的里程碑

| 阶段 | 工作 | 通过条件 |
|---|---|---|
| 0 | q21 冷启动计时/吞吐；保留当前 fast-read raw 作为回退对照 | 有真实耗时，知道 SD 读占比 |
| 1 | 在 XP4 fast-read 旁实现 XTS1：解析头、27 段 scatter 读、零清零、完整 CRC | 离线 fake-SD 通过；真机仅在可恢复环境验证；启动时间测得过基线 |
| 2 | 加入 XT4Z：非零区间 LZ4 block + 有界输入缓冲/分段读；失败重试/停止 | 解包结果与 q21 raw 逐字节一致；实测读量约 16.14 MB；不破坏所有菜单/LUT |
| 3 | 独立研究原厂 NOR + overlay early loader | 证明 X-T4 装载阶段/多核/缓存安全；overlay 身份与校验通过；才考虑替换路线 |

若只能投入一条中期路线，**选 XT4Z**：它和 XTS1 复用同一套“分区+目标地址+CRC”基础
设施，但把 SD 读取从 35.22 MB 再降到 16.14 MB；XTS1 作为第一阶段的低风险验证，
没必要在完成 XT4Z 后长期保留。路线 C 只有在实测显示已有 fast-read/LZ4 后仍达不到目标、
且愿意承担 X-T4 专用 loader 逆向工作时才启动。

## 7. 参考

- 本仓库：[SD 启动速度旧分析](SD-BOOT-SPEED.md)、
  [热换与页差分](HOTSWAP.md)、[SD-OTA 与差分](SD-OTA-AND-DELTA.md)
- openfugaku commit `028b5e303755fb63337f70bd469e0edf1ea8d50f`：
  `crates/recovery/src/xp4/sd_card_fast_read.rs`、`xp4/zero_ranges.rs`、
  `xp5/speed.rs`、`crates/recovery/README.md`
- [openfugaku/openfugaku-tools](https://github.com/openfugaku/openfugaku-tools)
- [GFX100SFirmwarePatch](https://github.com/YutingXu/GFX100SFirmwarePatch)：
  HYB2/quick-boot 的 NOR + overlay 架构（GFX100S 专属，不能直接套 X-T4）

## 8. 2027-01-02 实施结果（q22 XT4Z LZ4）

在 q21（约 12 秒）上已经实现并写入 SD 卡：

- 保留 XP4 fast-read/CMD18/SDMA；仅把 ffinit 配置的读取目标改为
  `0x05000000`、读取长度改为 16,142,907 B、预期 CRC 改为紧凑 XT4Z 的 CRC。
- 保持卡上 `FFBOOT.BIN` 原长度 70,504,448 B，通过修改 `ffinit_load` 文件长度相等
  分支跳过“文件必须正好等于载荷长度”检查；尾部仍保留旧 raw 数据且被忽略。这样
  现有 XTDL v1 页差分/整包写入不必截断文件。
- 在 `ffinit` 空隙 `0x3438..0x377f` 安装 840 B 自包含 ARM 解压 stage，运行时地址
  `0xFFF13438`；把 RAM-entry 原 packed-stage `BL` 改指向它。stage 验证 XT4Z 头、
  清零零区、按记录把 raw LZ4 block 解压到最终 RAM 地址、校验每段 CRC，失败停在
  WFI，成功返回后沿用原流程关闭 I-cache 并进入地址 0。
- Unicorn 用真实 16,142,907 B 容器执行 stage，重建 70,504,448 B 后与 q21 raw
  逐字节一致；损坏 magic 停在失败循环。q21→q22 的 3,944 页差分包已生成并校验，
  但本次写卡改用 16.14 MB 整包 SD_OTA（服务端按 XT4Z 只发送压缩前缀），避免
  3,944 页多次开卡开销。
- SD_OTA 日志 `status=0 (OK)`；没有写内部 flash。q22 卡上压缩前缀 SHA-256
  `f3155d50…7400d053`，ffinit SHA-256 `2961114a…05f0781`。真实启动时间待用户
  冷启动后记录。
