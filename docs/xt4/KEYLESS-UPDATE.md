# X-T4 整包固件免按键激活研究状态

**结论：目前仍只能“无线写卡 + Fn1 + 后拨轮冷启动”。普通关机/唤醒不能保留 SD 启动
选择，尚未实现整包免按键激活。** 当前工作重点是 Codex 评估的 RAM 重新引导路线。

## 已完成的实验

### 1. 原厂关机/唤醒路径返回原厂固件

2026-12-30 使用 ABI 2 Slot B 探针执行了一个临时诊断 payload（第四段位于
`0x0452F000`），通过 `0x0452FF00` 探针跳转进入，调用原厂关机请求发送函数：

```text
0x020EC798(request=0x86, deadline=1, token=0x01020001)
```

相机随后黑屏/断电，但重新亮屏后是原厂内部固件（REALA ACE / NOSTALGIC Neg.
消失），需要用 Fn1 + 后拨轮冷启动恢复修改版。该实验说明普通 shutdown+wake
不能作为免按键激活路径。记录见
[keyless-shutdown-test-20261230.txt](evidence/keyless-shutdown-test-20261230.txt)。

### 2. Slot B 只读诊断探针可用

在 `0x0452FF00` 安装 trampoline，并用第四段存放只读诊断代码，可以让控制器
执行一次诊断代码而不提交 Slot B（返回非 `0x5A`，`hs_commit` 拒绝并保持当前槽）。
实测读到 Boot Reason 运行时副本 `0x00082C1C` 的低字为 `0x0002`，日志为：

```text
B7 a=0x0452FF00
B8 a=0xB0070002 b=0x0000005A c=0 d=0
B3 a=6   # 预期的 HS_ERR_LAYOUT（故意拒绝提交）
```

可用 `tools/build_hotswap_probe_container.py` 基于正式 `HOTSWAP.BIN` 和任意
ARM payload 重复构造这种诊断容器：

```sh
python3 tools/build_hotswap_probe_container.py \
  --payload-bin /tmp/payload.bin --generation 0x42500010 \
  --output /tmp/HOTSWAP.DIAG.BIN
```

探针只应通过 TCP 单次下发，不要把诊断容器留在 SD 根目录作为正式 `HOTSWAP.BIN`。

### 3. 日志上传注意点

相机端上传当前 AF 日志时，日志可能已增长到数 MB。服务端原先 15 秒超时会导致
上传中断；已把 `cmd=2` 的 socket 超时提高到 120 秒。诊断实验中曾出现上传在
128 KiB 后停滞、控制器任务需要冷启动才能恢复轮询的情况，因此大日志诊断应谨慎，
或优先使用更小的探针结果/取卡读取日志。

## 暖复位结论

Codex 复查了当前 `210a3d7c…` 镜像和 openfugaku 资料：

- XP4 Boot ROM 启动选择寄存器 `0xFFF4A000` 只读，X-T4 实机 strap 电气实现未测量；
- 找到的 `0x011A18E4` / `0x011A2320` 是释放 `0xFFF4A400` power hold 的关机路径；
- 关机消息类型 3 / RTOS 队列 2 的请求码只有 `0x86`、`0xB6`（同一关机末端）、
  `0xB5`（SD 监控停止）和 `0x119`（sender 转成 `0x86`）；
- `UI_POWER_RESTART` 等字符串是 UI 设置枚举，不是 CPU 复位；
- 未找到可确认的 watchdog、PSCI `SYSTEM_RESET`、ARM Reset Management 或
  非释放 power hold 的 SoC 暖复位入口。

因此 **不能靠一个未知 reset 寄存器或普通电源循环实现免按键进入 SD 固件**。

## 剩余软件路线：RAM 重新引导（尚未实现）

Codex 的详细报告保存在本机
`/tmp/codex-keyless-plan.md` 与 `/tmp/codex-keyless-reset.md`。核心设计：

1. 新的 `ffboot.bin` 约 70.5 MB，但按 4 KiB 页统计只有约 35.1 MB 非零页；
   暂存非零页 + 零页位图/区间即可构造完整镜像。
   openfugaku 找出的 X-T4 原厂 `heap_malloc/heap_free`（`malloc=0x013D47B0`）
   对应 2 MiB 的堆区间 `0x01C0EFA4..0x01E0EFA4`，远不足以暂存 35.1 MB，不能
   直接把 `heap_malloc` 当成大缓冲分配器使用。
2. 需要一个已验证独占的暂存 RAM 区（尚未证明）、四核停驻和 DMA/ISP/WLAN/SD
   停机机制。原厂有跨核缓存维护/SGI 基础设施（`0x01280A04`、`0x01280D90`、
   `0x0005B088` 等），但尚未验证可用于安全重载。
3. 最终需要重建低地址镜像、恢复 Boot Information、重建 MMU/缓存，并让四核进入
   内核 reset 入口：

```text
PC = 0x000576AC
R0 = 0x012910C4
R1 = 0x00010AEC
```

这是比 SD_OTA 大得多的工程，当前没有可运行的重载器，也没有真机验证。下一步应先
在模拟器/离线环境验证四核停驻和内存所有权，再做低风险实机诊断；在此之前不要
直接覆盖运行中的 RAM 或尝试未知 MMIO/reset 写操作。

## 已准备的下一轮只读诊断

Codex 建议在继续 RAM 重载前，先被动读取四核同步标记、SGI 回调、SRAM 指针和 MMU
状态。仓库中已准备：

- `firmware/experiments/keyless_diag.c`：Slot B 只读 payload，地址 `0x0452F000`；
- `tools/build_keyless_diag.sh`：编译为 `keyless_diag.bin`；
- `tools/build_hotswap_probe_container.py`：把 payload 作为 Slot B 第四段装入
  诊断容器，并把 `0x0452FF00` 探针改为跳转到该 payload。

```sh
OUT=/tmp/xt4-keyless sh tools/build_keyless_diag.sh
python3 tools/build_hotswap_probe_container.py \
  --payload-bin /tmp/xt4-keyless/keyless_diag.bin \
  --generation 0x42500004 \
  --output /tmp/xt4-keyless/HOTSWAP.KEYLESS.DIAG.BIN
```

payload 只读取 `0x00082C1C`、`0x019828C0..CC`、`0x017893B0..EC`、
`0x02D1620C/10`、`0x0005B088`、`0x01A230A4` 和 CP15 `TTBR0/TTBCR`，写日志事件
`BC`–`C0` 后返回 `0xB00700DD`（拒绝提交 Slot B）。当前只完成了编译和容器打包
验证，以及 `python3 tools/test_keyless_diag.py --elf /tmp/xt4-keyless/keyless_diag.elf`
的 Unicorn 执行回归（日志五参数、读取值、flush 和拒绝标记均通过）；**尚未在真机
执行**。执行前要确保服务端日志读取可靠，避免再次把控制器任务卡在日志上。

### 直接 TCP 诊断回传（已真机执行）

为了避免 AF 日志上传卡住控制器任务，另加了
`firmware/experiments/keyless_diag_net.c` / `tools/build_keyless_diag_net.sh`：
payload 在 Slot B 中打开第二个 KASAGO TCP 连接，向服务器发送 `XT4D` 记录
（magic、count、version、reserved + 20 个只读诊断字），服务端保存为
`artifacts/xt4-wifi-logs/DIAG-*.txt`。它不碰 SD/FileX/MMU/MMIO，返回值仍为
`0xB00700DD`，不提交 Slot B。

```sh
OUT=/tmp/xt4-keyless sh tools/build_keyless_diag_net.sh
python3 tools/build_hotswap_probe_container.py \
  --payload-bin /tmp/xt4-keyless/keyless_diag_net.bin \
  --generation 0x42500005 \
  --output /tmp/xt4-keyless/HOTSWAP.KEYLESS.NET.BIN
```

**2026-12-30 真机结果**（见 `evidence/keyless-diag-p0-20261230.txt`）：

| 项目 | 实测值 |
|---|---|
| Boot Reason | `0x00000002` |
| 四核同步标记 | `1, 1, 1, 1` |
| SGI 12–15 回调 | `0x01280D5C`, `0x012809C0`, `0x01280AFC`, `0x012809D0` |
| 运行期 SRAM 指针 | `0xFFF10000`, `0xFFF17000` |
| MMU 同步变量 | `2` |
| TTBR0 / TTBCR | `0x0011C000` / `0` |
| L1[0xFFF] / L1[0x45] | `0x000A0C01` / `0x04516C06` |

这确认了运行期 SRAM 确实被原厂使用，以及 SGI/MMU/页表基线与 Codex 模型一致；
但不证明四核可以安全停驻或 DMA 可以安全停机，RAM 重载器仍未实现。

## 当前可用流程

- 模块级在线热换：`touch /tmp/xt4-hotswap.arm`，约 45 KB ABI 2 XTH1 容器，
  不需要重启（仅替换注入的 AF/眼模块）。
- base 更新：`touch /tmp/xt4-hotswap.delta` 发送 4 KiB 页差分（`cmd=4`），每页校验
  旧/新 CRC 并回读；卡上实际目录项必须是 `FFBOOT.BIN` / `FFINIT.BIN` 大写。写完后
  必须关机，按 **Fn1 + 后拨轮**冷启动；v16→v17（6 页、24,728 字节）已真机验证。
  旧整包 SD_OTA（`cmd=3`）不再推荐。详见 [SD-OTA-AND-DELTA.md](SD-OTA-AND-DELTA.md)。
- 服务端默认 DISARMED；不修改内部 NOR/闪存。

## P1 大内存池只读快照（2026-12-30）

Codex 进一步定位到原厂拍摄资源管理器（`0x0219A798` 连续块搜索、
`0x0372D4E0` 布局模式、`0x0372E9F4`/`0x0372E9B3` 占用位图、
`0x037311D8` 活跃资源表）。通过 `keyless_diag_pool.c` / 直接 TCP 诊断读取：

- 布局模式 `0x0372D4E0 = 0`；
- `0x53` 和 `0x52` 两个 64 B 位图均为全 0；
- 但活跃资源表并非空：如 `0x3FDCE000`/`0x3FE2F000`/`0x3FE90000`
  （0x61000 字节）和 `0x09E54000`/`0x09FD4000`（0x180000 字节）。

因此不能用“位图全 0”直接认定 36 MiB 连续块可安全独占；`0x53` 可能是
6 MiB RAW 缓冲块资源，但在当前模式下的实际可用性仍需完整的原厂分配/冲突
规则验证。构建：`OUT=/tmp/xt4-keyless sh tools/build_keyless_diag_pool.sh`。
详见 `evidence/keyless-pool-p1-20261230.txt`。**没有调用原厂分配器，也没有
用这些块做 RAM 重载。**

## P1 完整资源表与候选暂存区（2026-12-30）

`keyless_diag_resources.c` 通过直接 TCP 完整读取了 `0x037311D8` 的 512 项活跃资源表：只有 15 项非零，占用区间为
`0x09E54000..0x0B054000`（18 MB）和 `0x3FDCE000..0x3FEF1000`（1.16 MB）。
因此在 `0x04530000..0x09E54000` 有约 89 MB 的空洞，候选 36 MiB 暂存区为
`0x05000000..0x07400000`。

`keyless_diag_l1.c` 读取的 L1[0x50..0x74] 显示该候选区已映射：大部分是 XN 普通内存 1 MiB 段，另有
`0x05300000/0x05800000/0x05D00000/0x06700000/0x07000000` 五个 1 MiB 区域使用 L2 页表（尚未读取 L2 叶子）。
资源表中无该区间的活动项，但这还不等于证明内核/DMA 不会使用它；没有写该区、没有调用分配器、没有改 MMU。
证据见 `evidence/keyless-resources-l1-20261230.txt`。

离线分析工具：`python3 tools/analyze_keyless_staging.py` 会读取最新的
`DIAG-*.txt`，重建 15 项活动资源区间，确认候选 36 MiB 区间
`0x05000000..0x07400000` 位于资源表空洞内且无重叠，并列出 L1[0x50..0x74]
的 section/L2 类型；若之后拿到 count=1280 的 L2 快照，还会检查五个 L2 表的
页描述符类型和属性。当前 L2 快照仍缺失，工具会明确显示 `pending`。

## 待执行的 L2 子页表检查（2026-12-30）

已准备 `firmware/experiments/keyless_diag_l2.c`：通过直接 TCP 回传五个 L2 表
`0x0009F400/0x0009EC00/0x0009E000/0x0009E400/0x0009E800` 的全部 256 项
（共 1280 字），用于确认候选暂存区内 L2 映射的属性和连续性。该探针已在
`/tmp/xt4-keyless` 成功编译并打包为 `HOTSWAP.L2.DIAG.BIN`，但本次服务端重启后
相机没有轮询（可能进入休眠/Wi-Fi 断开），因此**尚未执行，也没有硬件结果**。
服务端已恢复正式 `HOTSWAP.BIN` 并 DISARMED；相机唤醒/重连后可直接重试。

## 模拟器 L2 离线核对（2026-12-30）

本机 Fujimod application-start 模拟器导出的 L1[0x50..0x74] 与真机 L1 快照
37 项完全一致；五个 L2 表（0x9F400/0x9EC00/0x9E000/0x9E400/0x9E800）在模拟器
中 256 项全部非零映射，属性分别为 0x431/0x5B3 等（0x9E800 另有 0x5B7/0x435）。
这支持候选暂存区已映射，但仍需真机 L2 快照和内存所有权验证；详见
`evidence/keyless-staging-emulator-20261230.txt`。硬件 L2 快照仍 pending。

## L2 探针卡死根因与修复（2026-12-30）

首次执行 `keyless_diag_l2.c` 时相机在收到容器后卡死。离线反汇编确认原因：
`const uint32_t tables[5]` 被编译器放到了 `.rodata` 地址 `0x0453F198`，而容器只
打包 `.text`（`0x0452F000` 起），Slot B 探针因此读取容器外的未映射地址，触发
访存异常/任务挂起。这是诊断 payload 的打包错误，不是整包固件写入，也不是 SD/NOR
损坏。

已修复：`keyless_diag_l2.c` 改为对五个表地址发送 5 个显式立即地址调用，不再使用
`.rodata` 常量数组；重新编译的 ELF 只有 `.text` 可执行内容（大小 0x1BC），新的
`HOTSWAP.L2.FIXED.DIAG.BIN`（generation 0x4250000b，header CRC 0x7b523102，
SHA-256 ce13d08d...0a7aac）尚未在相机上执行。相机需先按拔电池/无 SD 开机/Fn1+
后拨轮流程恢复；之后 L2 真机快照仍待采集。

修复后的 L2 探针构建脚本为 `tools/build_keyless_diag_l2.sh`（输出
`/tmp/xt4-keyless/keyless_diag_l2.bin`）。离线检查确认 ELF 只有 `.text`
（`0x0452F000`，大小 `0x1BC`）会进入 Slot B 容器，不再引用旧 `.rodata`
地址 `0x0453F198`；`.ARM.exidx` 不进容器。修复容器
`HOTSWAP.L2.FIXED.DIAG.BIN` 仍需等相机恢复后采集 L2 快照。

## XT4R 暂存镜像格式（2026-12-30）

`tools/build_reload_blob.py` 把 70,504,448 字节的 `ffboot.bin` 打包为：
64 字节头（magic `XT4R`、版本、镜像大小、页大小 4096、总页数、非零页数、
payload 大小、镜像 CRC32、位图大小、位图+payload CRC32）+ 页位图 + 非零页数据。
当前包统计：17,213 页、8,563 非零页，输出 **35,076,264 字节**，可放入
候选 36 MiB RAM 区 `0x05000000..0x07400000`（剩余约 2.55 MiB）。工具支持
`--check` 重新解包并逐字节比较；已验证可完整还原 `ffboot.bin`。该格式尚未被任何
相机端重载器加载。

`tools/analyze_keyless_staging.py --blob /tmp/xt4-keyless/ffboot.xt4r` 现在会先
校验 XT4R 的 magic/CRC/重建，再核对暂存包与候选区容量：当前
`35,076,264` 字节，候选区 `37,748,736` 字节，余量 `0x28C758`（约 2.55 MiB），
输出 `PASS blob fits candidate capacity`。这只表示容量适配，不表示内存所有权
已验证；没有写入相机 RAM。

修复版 L2 payload 已通过 `python3 tools/test_keyless_diag_l2.py --elf
/tmp/xt4-keyless/keyless_diag_l2.elf` 的 Unicorn 回归：模拟 socket 调用并检查
1 个 XT4D 头和 5 个 1024 字节 L2 表发送（共 1280 字），无容器外访问，返回
`0xB00700DD`。真机 L2 快照仍未采集（相机未恢复），不得据此写入候选暂存区。

## 实验性暂存接收器（尚未允许上真机）

新增 `firmware/experiments/keyless_stage_recv.c` 与 `tools/build_keyless_stage_recv.sh`：
Slot B payload 通过 `XT4P` 请求让 Mac 服务端在另一条连接上发送 16 字节
`XT4T {length,...}` 头和 XT4R 包，payload 调用 controller 的 `hs_sock_recv_all`
将数据接收进候选 `0x05000000`，校验 XT4R magic/版本/4096 页大小、偏移长度和
bitmap+payload CRC32，然后返回 `0xB00700EE`（成功）或 `0xB00700E0..E8`。
服务端新增 `--stage-blob <path>` 和 `XT4P` 处理；本地已用 `ffboot.xt4r`
验证服务端确实发送完整 35,076,264 字节。

**该 payload 会写入尚未证明安全的候选 RAM，当前禁止在真机上执行。** 必须先取得真机
L2 快照并证明暂存区不会被内核/DMA 使用，之后才可由操作员现场执行。编译检查确认
修复后的 payload 只有 `.text`（`0x452F000`，`0x2BC`），没有 `.rodata` 外跳。

离线回归：`python3 tools/test_keyless_stage_recv.py --elf
/tmp/xt4-keyless/keyless_stage_recv.elf` 用合成 XT4R 包在 Unicorn 中模拟
XT4P 请求、XT4T 响应和完整接收，验证候选区写入内容、头部/CRC 校验及成功标记
`0xB00700EE`，测试通过。**仍禁止真机执行**，直到 L2/内存所有权验证完成。

## 离线验证汇总（2026-12-30）

`evidence/keyless-offline-tests-20261230.txt` 记录全量离线回归：
`test_keyless_diag.py`、`test_keyless_diag_l2.py`、`test_keyless_stage_recv.py`
均 PASS；XT4R 还原校验 PASS；暂存包 35,076,264 字节适配 36 MiB 候选区；
资源表/L1 分析 PASS；真机 L2 快照仍 pending。该记录不改变“整包免按键未实现、
暂存接收器禁止真机执行”的边界。

## XT4W 远程 LUT.CUB 写入（2026-12-30）

按操作员确认的“方案二”，用一次性 Slot B payload 写卡，不拔 SD 卡：

- `firmware/experiments/keyless_lut_write.c` 通过第二条 KASAGO TCP 连接发送
  `XT4W` 请求，服务端回传 `{XT4W, length, CRC32, 1}` 和包内 `LUT.CUB`。
- payload 调用 stock FileX 同步接口写入 `A:\LUT.CUB`，使用卡锁
  `0x00897F78`，完成后校验接收数据的 CRC32 并回传 4 字节状态。
- 真机服务端日志：`LUT sent to 192.168.0.103 (970388 bytes,
  crc=0x62d9f3e0)`，随后 `LUT write finished: status=0 (OK)`。恢复普通
  `HOTSWAP.BIN` 服务端后相机仍以 `active=0` 轮询。
- payload 返回 `0xB00700F0`（非 `0x5A`），因此控制器拒绝提交 Slot B，
  活动槽保持 Slot A；本次没有写 `ffboot.bin`/`ffinit.bin`，也没有写机内闪存。
- **仍需 Fn1 + 后拨轮冷启动**才能让启动时的 LUT 装载器读取新文件；LUT
  真机画面效果尚未确认。该 LUT 为黑白测试 LUT，标准胶片模拟会使用它，
  REALA ACE / NOSTALGIC Neg. 仍使用各自 LUT。

证据：`evidence/lut-remote-write-20261230.txt`。离线构建脚本：
`tools/build_keyless_lut_write.sh`；Unicorn 回归：
`tools/test_keyless_lut_write.py`（请求、完整 LUT 接收、FileX 写入、CRC
和成功标记均通过）。
