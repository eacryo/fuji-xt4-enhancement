# X-T4 2.12 A/B RAM 热更新与 SD_OTA（SD 兜底 + 局域网 TCP 下发）

状态：**A/B 模块热更新和无线日志拉取已在真机验证通过（2026-12-29，官方 stock 2.12 fast base 构建、当时布局）。** 相机通过原厂“无线TETHER拍摄固定”连上服务端，下载 XTH1 容器并热切换到 Slot B；AF 日志记录 `B6`（L1 表项 `0x04516c16 → 0x04516c06`）、`B7/B8`（Slot B 探针返回 `0x5A`）和 `B4`（提交 Slot B），之后继续记录 14,267 条 AF 事件，相机稳定运行未再卡死。调试曾发现：不清 XN 时 Slot B 不可执行；只清 XN 而在修改页表项后未做 D-Cache clean 时真机仍卡死；加入页表项 D-Cache clean 后通过。LUT.CUB 在本次验证中未放入，LUT 路径仍需单独验证。

当前 `artifacts/xt4-2.12-hotswap-experimental/` 包已重新基于 **xt4-212-patcher / X-T4-SDboot base** 构建（包含 REALA ACE、NOSTALGIC Neg. 等附加胶片模拟），并叠加同一套 AF/日志/LUT/热更新/局域网日志模块和 SD_OTA；配套 fast `ffinit`。新布局（跳转表 `0x0089B000`、控制器 `.text` `0x0089C008`、元数据/guard `0x0089B800..0x0089B82F`、Slot B 3 段含探针）已真机冷启动运行，**相机侧 SD_OTA 写卡已真机验证通过（服务端收到 status=0，日志 `0xB9 a=0`，写入 70.5 MB `ffboot.bin` + 43 KB `ffinit.bin`）**；**新布局 ABI 2 A/B 模块热换也已真机验证通过**（`B6/B7/B8/B4`，提交后继续 926 条 AF 事件）。上面的 2026-12-29 A/B 热换真机证据来自官方 stock fast base 构建（ABI 1 布局）。

当前热更新 ABI 为 **2**（布局变更后从 1 提升）：跳转表/控制器地址与 ABI 1 不兼容，旧相机应拒绝 ABI 2 容器，避免误换到未初始化的跳转表。

在线 A/B 热切换只做纯 RAM 切换，不写 NOR / BKUP，也不修改机内闪存；SD_OTA 只覆盖 SD 卡上的 `ffboot.bin`/`ffinit.bin`，同样不写机内闪存。相机运行后
由一个固定地址的后台任务每 2 秒轮询一次：

- 如果卡根目录存在 `A:\HS_NET.TXT`（内容为开发机 IP:端口），则通过原厂
  Wi-Fi/KASAGO 网络栈连接电脑上的 TCP 服务，下载 `HOTSWAP.BIN` 容器；
- 否则退回为读取卡根目录的 `A:\HOTSWAP.BIN`。

无论哪种来源，校验后都只写**非活跃槽**，然后原子切换固定跳转表。
完整的热更新思路来自上游研究 PR
[xlxsui/gfx100s-firmware#6](https://github.com/xlxsui/gfx100s-firmware/pull/6)；
本仓库没有照搬 GFX100S v2.13 的地址和源码，而是按 X-T4 2.12 重新实现。

## 1. 布局

| 地址 | 大小 | 用途 |
|---|---:|---|
| `0x0089B000..0x0089B7FF` | 2 KiB | 固定跳转表：256 项，每项 `ldr pc,[pc,#-4]` + `.word target` |
| `0x0089B800..0x0089B82F` | 48 B | 控制器初始化一次性 guard（`0x0089B800`）与 `.modulemeta`/`.zerobss` 元数据（`0x0089B810`/`0x0089B820`） |
| `0x0089C000..0x0089C007` | 8 B | 日志器 guard（属于 `logger.elf`，控制器不得覆盖） |
| `0x0089C008` 起 | 最多 `0x3FF8`（当前 `0x2D3C`） | `hotswap.elf` `.text`：固定热更控制器（SD/网络读取、校验、写槽、切换、SD_OTA） |
| `0x00898480` / `0x008995A0` / `0x0089B830` | `0x84E` / `0x744` / `0x638` | 机内 LUT 菜单附加段：初始化与属性表、目录扫描任务、菜单 hook/入口（见 `SD-LUT-MENU-PROTOTYPE.md`） |
| `0x0089A940` | `0x2AC` | LUT 模块 hook 入口附加段（避开主 LUT 代码槽限制） |
| Slot A | 多个固定段 | 现有冷启 AF/眼模块：AF `.text @0x890000`、`eye_window36 @0x898000`、`eye_flow+model @0x899000/0x89A000`；当前 4 个段 |
| Slot B `0x04510000..0x0452FFFF` | 128 KiB | 同一份 AF/眼源码在 `0x04510000` 的连续重定位；当前 3 个段（代码、眼模型、`0x0452FF00` 8 B 探针） |
| `0x04340000..0x044CF195` | 1.6 MiB | AF 共享 BSS（两个槽共用，固定地址） |
| `0x044E0000..0x044E6C48` | ~27.1 KiB | 热更控制器自己的 BSS（含 8 KiB 任务栈、4 KiB 读缓冲、扩展 IQ 菜单表、真实文件列表和 192 B find 缓冲） |

最初 `active_slot = 0`，跳转表字面量指向 Slot A 的函数；热更只写
`1 - active_slot` 的槽，切换时把新槽的 256 个 dispatch 地址写进跳转表字面量，
做完整 D-Cache clean、I-Cache 失效（含 inner-shareable 广播）和 DSB/ISB。
Slot A 的旧代码在热换到 B 时保持原样；再次热换（目标 A）时才被新版本覆盖。

## 2. 容器 `HOTSWAP.BIN`（XTH1）

- 4096 字节头（`firmware/hotswap_layout.h` 等价结构，2232 字节有效 + 零填充），
  包含 `magic 'XTH1'`、版本、总大小、头 CRC、generation、ABI 版本、两个槽的描述。
- 每个槽最多 4 个段，每段带 `address/len/file_offset/crc32`；随后是连续的有效载荷
  （先 Slot A 再 Slot B）。当前包 Slot A 有 4 个段，Slot B 有 3 个段：重定位代码、
  眼模型、以及 `0x0452FF00` 的 8 字节探针段（探针必须返回 `0x5A`；探针作为普通段
  参与范围与 CRC 校验）。
- 每个槽有一份 256 项 dispatch 表；当前 **17 个 AF/眼钩子函数**按
  [configs/xt4-2.12-hotswap.json](../../configs/xt4-2.12-hotswap.json) 的固定顺序排列，
  其余项必须为 0。
- 相机端校验：头 CRC、总大小、ABI 版本、段顺序/范围/重叠、段 CRC、槽载荷 CRC、
  dispatch 目标范围；失败时不提交、不修改活跃槽。提交 Slot B 前还会清页表 XN
  并调用 `0x0452FF00` 探针。它不校验密码学签名，这是开发工具，请只在可信 SD 卡
  上使用。

分段地址在相机端是白名单：

- Slot A：`0x890000..0x894C00`、`0x898000..0x898400`、`0x899000..0x89A000`、
  `0x89A000..0x89A8A0`
- Slot B：`0x04510000..0x04530000`

## 3. 使用

### 3.1 推荐：局域网 TCP 下发（不用拔卡、不用重启）

`artifacts/xt4-2.12-hotswap-experimental/` 包含 `ffboot.bin`、`ffinit.bin`、
`HOTSWAP.BIN`、`HS_NET.TXT.example`（以及 README、SHA256SUMS、报告）。

**一次性准备：**

1. 备份 SD 卡。卡根目录放 `ffboot.bin`、`ffinit.bin`，以及从
   `HS_NET.TXT.example` 复制出来并改名的 `HS_NET.TXT`。
2. `HS_NET.TXT` 写开发机的局域网 IPv4 和端口，一行即可，例如：

   ```
   192.168.1.20:18765
   ```

   文件上限 63 字节；支持 `IP:端口`、`IP 端口` 或只写 `IP`（默认端口 18765）。
   相机必须和开发机在同一个路由器/局域网内。
3. 相机用 SD 冷启动（关机状态下按 **Fn1 + 后拨轮**）。

**让相机接上 Wi-Fi（使用原厂功能，不修改射频初始化）：**

1. 在相机菜单里配置网络：
   **设置（D）→ 连接设定 → 网络设置 → 无线接入点设置**，连接一个可用
   **2.4 GHz** Wi-Fi（X-T4 的 BCM43438 只支持 802.11 b/g/n 2.4 GHz）；
   无线 IP 地址设置选“自动”。参见
   [X-T4 连接设置官方说明](https://app.fujifilm-dsc.com/zhs/manual/x-t4/menu_setup/connection_setting/index.html)。
2. **连接设定 → 连接模式 → 无线TETHER拍摄固定**。这样相机会保持在 wifi
   连接状态；`hs-swap` 任务会检查 X-T4 2.12 的 KASAGO 接口句柄
   `0x0394AD84`，非零时才尝试连接开发机，否则不调用网络栈。
3. 如果相机进入 TETHER/遥控界面，AF 钩子可能不执行；你可以更新完新代码后
   退出 TETHER 模式回到普通拍摄界面。**代码已经热换在 RAM 里，退出 Wi-Fi
   模式不会回退代码**；要继续更新时再进入该模式即可（不需要重启或拔卡）。

**开发机：**

1. 构建最新版本（会生成新的 `HOTSWAP.BIN`）：

   ```sh
   cd /Users/ceres/IdeaProjects/fuji-xt4-face
   OUT=/tmp/xt4-hs-build GFX_AF3_FULL=1 GFX_HOTSWAP=1 sh build_arm.sh
   ```

2. 启动服务（每次请求都会重新读容器文件，所以后续重新构建不需要重启服务）：

   ```sh
   python3 tools/hotswap_server.py \
     --container /tmp/xt4-hs-build/HOTSWAP.BIN \
     --port 18765 \
     --sdota-ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
     --sdota-ffinit artifacts/xt4-2.12-hotswap-experimental/ffinit.bin \
     --sdota-trigger-file /tmp/xt4-hotswap.sdota
   ```

   服务默认 **DISARMED**：相机会正常轮询，但不会收到容器，因此开机不会自动热换。
   要让相机更新一次，在服务端终端按回车，或在另一终端执行
   `touch /tmp/xt4-hotswap.arm`；服务端在相机下一次轮询时只下发一次，然后自动
   回到 DISARMED。也可以启动时加 `--arm` 恢复自动下发。SD_OTA 使用同一服务端，
   默认 `--sdota-ffboot`/`--sdota-ffinit` 就指向 `artifacts/xt4-2.12-hotswap-experimental/`
   中的 `ffboot.bin`/`ffinit.bin`，`--sdota-trigger-file` 默认为
   `/tmp/xt4-hotswap.sdota`；要发送另一对 base 时用这三个选项覆盖。`--container` 和
   日志相关选项保持原用途，彼此独立。
3. 相机每约 2 秒连接一次 `HS_NET.TXT` 里的 `IP:端口`，发送 v2 请求
   `{magic 'XT4V', active_slot, last_header_crc32, abi_version}`。服务端回复
   12 字节 `{magic 'XT4S', cmd, length}`：`cmd=0` 无更新；`cmd=1` 后紧跟
   `length` 字节 XTH1 容器（需要先 ARMED 且 CRC 不同）；`cmd=2` 表示请相机上传
   当前 AF 日志；`cmd=3` 表示 SD_OTA（`length=0`，随后发送 24 字节元数据和
   `ffboot.bin`/`ffinit.bin`，见 3.1.2）。旧固件的 `XT4Q`/`XT4R` 请求服务端仍兼容。
4. 相机校验、写非活跃槽并切换后，会在 SD 卡根目录新建一个
   `HSxxxxxx.TXT`，内容形如：

   ```
   XTH1 OK slot=1 segs=00000003 gen=E8544FC0 crc=4BCC57A3
   ```

   `segs` 是目标槽的段数（当前 Slot B 为 3，含探针段）。
   之后再次执行构建命令，再显式触发一次下发；**不需要拔 SD 卡，也不需要重启相机。**

### 3.1.1 无线拉取 SD 日志（不用插卡）

服务端默认还会监听日志触发文件 `/tmp/xt4-hotswap.log`，上传目录默认
`artifacts/xt4-wifi-logs/`（也可用 `--log-dir` 指定）。相机运行本包固件、已连上
Wi-Fi 且服务端在运行时：

```sh
touch /tmp/xt4-hotswap.log
```

或者在交互式服务端终端输入 `log` 回车。相机下一次轮询会收到 `cmd=2`，用 FileX
读取日志器当前正在写的 `AFxxxxxx.LOG`（路径/索引来自 logger 固定符号地址），
再通过同一 TCP 连接发送：

```
16 字节头 {magic 'XT4L', status, file_index, reserved}
重复的 [u32 len][len 字节数据]
u32 len=0
u32 CRC-32
```

服务端校验 CRC 后保存为 `artifacts/xt4-wifi-logs/AFxxxxxx-<时间戳>.LOG`，并打印
`[hotswap] saved camera log ...`。这是一次性触发（相机主动轮询、电脑端请求），
不会主动连相机；读取期间与日志器共用 `card_lock`，不会并发写同一个卡文件。
旧固件不支持该命令，需要把本包的 `ffboot.bin`/`ffinit.bin` 写入卡后重启一次。

> 重要：**只要 `HS_NET.TXT` 存在，SD 卡上的 `HOTSWAP.BIN` 就不再被轮询**
> （避免 SD 旧文件与网络新文件来回覆盖）。要回到 SD 兜底模式，请删除
> `HS_NET.TXT` 并重启相机。
>
> 网络协议目前是明文、无认证的（XTH1 只有 CRC32），SD_OTA 也复用这个通道，
> 只适合你自己的可信局域网；不要在公共 Wi-Fi 上使用。真机已确认“无线TETHER拍摄固定”
> 下可以连上服务端、下载容器并提交；Slot B 卡死问题见文末风险 #9（XN 页权限，已在
> 控制器中修复）。新布局 ABI 2 热换、SD_OTA 写卡及写卡后重新冷启动均已于 2026-12-30 真机验证通过。

### 3.1.2 SD_OTA：无线写入整包 base（写卡成功后仍需冷启动）

需要更新 `ffboot.bin`/`ffinit.bin`（例如换用包含新胶片模拟/菜单资源的 base）时，
用这一路。它仍然由相机主动轮询、电脑端一次性触发，**不是在线整机热换**：

- **服务端**：`--sdota-ffboot` 默认 `artifacts/xt4-2.12-hotswap-experimental/ffboot.bin`，
  `--sdota-ffinit` 默认 `artifacts/xt4-2.12-hotswap-experimental/ffinit.bin`，
  `--sdota-trigger-file` 默认 `/tmp/xt4-hotswap.sdota`。服务端读取这一对文件，校验
  `ffinit` 头 `0x4784` 处的 `{len, crc32, span}` 与 `ffboot` 匹配（`crc32` 为整份
  `ffboot` 的 CRC32，`span` 为 `ffboot` 长度按 64 KiB 向上取整）；不匹配则不下发。
- **触发**：`touch /tmp/xt4-hotswap.sdota`，或在交互式服务端终端输入
  `sdota`/`ota`/`base`。这是一次性触发；服务端在相机下一次轮询回复
  `XT4S {cmd=3, length=0}`，然后发送 24 字节元数据：

  ```
  u32 magic = 'XT4F' (0x46345458), u32 ffboot_len, u32 ffboot_crc32,
  u32 ffinit_len, u32 ffinit_crc32, u32 flags = 0
  ```

  随后依次发送 `ffboot.bin`、`ffinit.bin` 的原始字节。发送完成后服务端阻塞等待
  相机回传 4 字节状态，并打印发送大小与结果（同时提示需要断电冷启动）。
- **相机端**：收到 `cmd=3` 后先获取 `card_lock`、确认 `A:` 盘已挂载，再读取并校验
  24 字节元数据（magic、长度范围、`flags=0`）；随后用原厂同步 FileX 包装函数写
  `A:\ffboot.bin` 和 `A:\ffinit.bin`。优先以 mode 1 创建/覆盖写入；若失败则回退到
  mode 0 probe、close 该 probe（失败则 status 10）、再以 mode 2 打开并 seek 0；
  随后按 4 KiB 分块接收，边收边写并计算 CRC32；close 后与元数据中的 CRC32 比对。
  **只校验收到的字节，没有整文件回读验证**；没有原子重命名或回滚，直接原地覆盖。
  写卡结果以日志事件 `0xB9` 记录（`a=status`，`b/c=ffboot/ffinit` 长度；元数据读取前
  失败时 `b/c=0`）；写入失败时额外记录 `0xBA`（`a=0x100|mode`，`b=已写字节偏移`，
  `c=XT4_SYNC_WRITE 返回值`，`d=句柄`），并向服务端回传 4 字节状态：

  | status | 含义 |
  |---:|---|
  | 0 | 成功 |
  | 1 | 拿不到 `card_lock` |
  | 2 | `A:` 盘未挂载 |
  | 3 | 网络接收失败 |
  | 4 | 元数据非法 |
  | 5 | 打开文件失败 |
  | 6 | seek 失败 |
  | 7 | 写入失败 |
  | 8 | close 失败 |
  | 9 | CRC32 不符 |
  | 10 | 回退路径 probe close 失败 |

- **生效条件**：写卡成功后相机**仍继续运行当前 RAM 中的旧镜像**；必须关机，再按
  **Fn1 + 后拨轮**重新做 SD 冷启动，才会加载新写入的 `ffboot.bin`/`ffinit.bin`。
  这是“无线写卡 + 冷启动”，不是在线整机热换。在线 5 秒 A/B HOTSWAP（`cmd=1`）仍然
  只替换注入的 AF/眼模块（约 45 KB XTH1），无法更新胶片模拟、菜单资源等整包 base；
  整包变更必须走 SD_OTA 后冷启动（或拔卡在电脑上替换文件）。
  **免按键激活实验（2026-12-30）**：从 Slot B 探针调用原厂关机发送函数
  `0x020EC798`（request `0x86`、deadline `1`、token `0x01020001`）后相机断电/重启，
  但最终回到原厂固件（REALA ACE / NOSTALGIC Neg. 消失），需要 Fn1 + 后拨轮恢复。
  因此普通 shutdown+wake 不能用于免按键激活。Codex 复查未找到可调用的 SoC 暖复位/
  看门狗入口；剩余软件路线是 RAM 重新引导（非零页暂存、四核停驻、MMU 重建、
  从 `0x000576AC` 进入内核），尚未实现。证据见
  [evidence/keyless-shutdown-test-20261230.txt](evidence/keyless-shutdown-test-20261230.txt)。
- **耗时与供电**：当前包 `ffboot.bin` 约 70.5 MB、`ffinit.bin` 约 43 KB，经 2.4 GHz
  Wi-Fi 传输，耗时取决于网络；写卡期间不要关机、拔卡或断开 Wi-Fi，必须保持稳定供电。
  **失败处理**：写入失败或中断后不要重启相机（旧 RAM 镜像仍在运行），重新触发
  SD_OTA；若无法重试，关机后把卡插到 Mac 恢复 `ffboot.bin`/`ffinit.bin`（或按恢复
  步骤不插卡开机回原厂）。SD_OTA 只写 SD 卡，不写 NOR/BKUP。
- **安全**：SD_OTA 复用明文、无认证的 TCP 通道；任何能冒充或控制 `HS_NET.TXT`
  所指向服务器的人都能覆盖卡上的 `ffboot.bin`/`ffinit.bin`。仅限可信局域网和自己
  控制的服务器。

### 3.2 SD 兜底模式（没有 `HS_NET.TXT` 时）

1. 卡根目录放 `ffboot.bin`、`ffinit.bin`、`HOTSWAP.BIN`（不要放 `HS_NET.TXT`）。
2. SD 冷启动后约 2 秒，`hs-swap` 任务轮询 `A:\HOTSWAP.BIN`；成功后同样生成
   `HS000001.TXT`，内容里的 `slot=1` 表示已切到 Slot B。
3. 改代码后重新生成 `HOTSWAP.BIN` 并放到卡根目录：

   ```sh
   OUT=/tmp/xt4-hs-build GFX_AF3_FULL=1 GFX_HOTSWAP=1 sh build_arm.sh
   ```

> SD 模式仍需要把新文件写到卡上。运行中的相机拔卡再插回是否可靠、原厂会不会
> 报错或重新挂载，尚未在真机验证；如果不行，这一步可能仍要重启。这也是为什么
> 推荐使用上面的网络下发模式。无论哪种模式，热换都只存在 RAM，重启后回到 SD 卡
> `ffboot.bin` 里的冷启代码。SD 兜底模式只涉及模块热换；整包 base 更新需要用
> 3.1.2 的 SD_OTA，或拔卡替换 `ffboot.bin`/`ffinit.bin` 后重新 SD 冷启动。

### 3.3 从干净 base 重建完整冷启包

需要一个未打补丁的 X-T4 2.12 fast `ffboot.bin`/`ffinit.bin` 对（本仓库不附带厂商
固件二进制；本机原文件在 `/tmp/xt4-openfugaku-base/`）：

```sh
BASE=/tmp/xt4-openfugaku-base
OUT=/tmp/xt4-hs-build
GFX_AF3_FULL=1 GFX_HOTSWAP=1 OUT="$OUT" sh build_arm.sh
python3 tools/build_xt4_image.py \
  --ffboot "$BASE/ffboot.bin" \
  --ffinit "$BASE/ffinit.bin" \
  --elf "$OUT/af3-log.elf" \
  --eye-flow-elf "$OUT/eye_flow_model_log.elf" \
  --eye-window36-elf "$OUT/eye_window36.elf" \
  --logger-elf "$OUT/logger.elf" \
  --lut-elf "$OUT/lut.elf" \
  --hotswap-elf "$OUT/hotswap.elf" \
  --hotswap-container "$OUT/HOTSWAP.BIN" \
  --output artifacts/xt4-2.12-hotswap-experimental
```

镜像构建器会拒绝基地址/钩子/容器与 ELF 不一致的输入：

- 确认非 LUT 钩子全部经固定跳转表；
- 确认 `gfx_hotswap_init` 位于 `0x0089C008`，跳转表位于 `0x0089B000`；
- 确认容器 Slot A 的代码、数据、CRC 和 dispatch 表与冷启 ELF 完全一致；
- 确认 Slot B 只落在 `0x04510000..0x04530000`；
- 确认 A/B 的共享 AF BSS 范围一致。

`GFX_HOTSWAP=1` 的构建同时把 SD_OTA 接收路径编入热更控制器，不需要额外构建开关。

### 3.4 改 ROM 钩子时（需要冷启）

新增/修改钩子站点、目标函数清单或共享 BSS 布局时，不能只换 `HOTSWAP.BIN`：
必须更新 `configs/xt4-2.12-hooks.json`、`configs/xt4-2.12-hotswap.json`
（`dispatch_symbols` 只能追加，已有序号不能重排），重新构建完整
`ffboot.bin`/`ffinit.bin` 并重新 SD 冷启动（新的 `ffboot.bin`/`ffinit.bin` 可以在
构建后通过 SD_OTA 无线写到卡上，但写卡成功后仍要重新冷启动才生效；不能只下发
新的 `HOTSWAP.BIN`）。`GFX_HOTSWAP_DISPATCH_USED`
（当前 17）也必须与配置保持同步。

## 4. 验证与诊断

- 离线验证：
  ```sh
  python3 tools/verify_hotswap.py \
    --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
    --hotswap-elf /tmp/xt4-hs-build/hotswap.elf \
    --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
    --lut-elf /tmp/xt4-hs-build/lut.elf
  ```
  检查镜像与控制器 ELF 一致、所有 AF/眼钩子经固定跳转表、LUT 钩子仍为固定
  地址、容器 Slot A 与镜像字节一致，并用 Unicorn 实际执行 17 个跳转项（A 与 B
  两套 dispatch 都验证）。当前新布局版本（构建同时含 SD_OTA）的 `verify_hotswap.py` 已 PASS。
- 模拟器（需要本机已有的 `/tmp/xt4-emu-run` 官方 NOR 与 handoff）：
  ```sh
  python3 tools/test_hotswap_emulator.py \
    --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
    --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
    --hotswap-elf /tmp/xt4-hs-build/hotswap.elf
  ```
  `--no-file` 验证无文件不切换；`--bad-crc` 验证坏容器不切换；
  `--net-config 192.168.1.20:18765` 验证 `HS_NET.TXT` 被解析、SD 路径被禁用，
  且模拟器中 WLAN 句柄为 0 时不会调用网络栈。当前新布局版本已 PASS
  （`active_slot=1`、`commits=1`、probe/XN 检查）。
- 服务端协议自测（可选）：
  ```sh
  python3 tools/hotswap_server.py --container /tmp/xt4-hs-build/HOTSWAP.BIN \
    --bind 127.0.0.1 --port 18769
  ```
  向 18769 发送 16 字节 `XT4V` 请求：默认应返回 `XT4S` + cmd=0 + length=0；
  触发 `/tmp/xt4-hotswap.arm` 后应返回 `XT4S` + cmd=1 + length=容器大小 + 容器内容；
  触发 `/tmp/xt4-hotswap.log` 后应返回 `XT4S` + cmd=2，随后按日志分块协议上传
  数据并保存到 `--log-dir`；触发 `/tmp/xt4-hotswap.sdota`（或输入
  `sdota`/`ota`/`base`）后应返回 `XT4S` + cmd=3 + length=0，随后收到 24 字节
  元数据、`ffboot.bin` 和 `ffinit.bin`；回传 4 字节 status 后服务端应打印
  `SD_OTA finished: status=...`。旧 `XT4Q`/`XT4R` 兼容路径仍可用。
- **SD_OTA 验证状态**：服务端协议已用 Python 相机客户端在本地模拟通过：触发后收到
  24 字节元数据 + 70.5 MB `ffboot.bin` + `ffinit.bin`，回传 status 0，服务端打印 OK。
  电脑端回归可运行 `python3 tools/test_hotswap_protocol.py`。相机端
  `hs_sdota_write_file()` 已用 `python3 tools/test_hotswap_sdota.py --hotswap-elf
  /tmp/xt4-hs-build/hotswap.elf` 在 Unicorn 中验证：模拟 FileX 的创建、覆盖、部分写、
  seek/close 和分段接收，覆盖 CRC 不符及 open/seek/write/close 失败状态码。
  **2026-12-30 真机写卡验证通过**：相机端用 mode 1 创建/覆盖写完成
  `ffboot.bin` + `ffinit.bin`，服务端收到 `status=0 (OK)`，日志记录
  `0xB9 a=0`。早期 mode 2 覆盖写曾在约 14 MiB 处返回 status=7（写失败），
  改为优先 mode 1 后成功；写失败会额外记录 `0xBA` 细节。写卡成功后重新冷启动
  加载新 base 的最终确认尚待完成；当前新布局镜像已真机冷启动运行过。
  **2026-12-30 后续两次 SD_OTA 中断**：两次都在发送/写入 `ffboot.bin` 时
  `Broken pipe`，卡上 `ffboot.bin` 丢失而旧 `FFINIT.BIN` 保留。对比确认控制器
  代码与 09:15 成功构建逐字节相同；`diskutil verifyVolume` 报告 exFAT
  active bitmap 损坏（退出码 203），`diskutil repairVolume` 修复后复查 OK。
  这说明两次失败的直接原因是卡文件系统损坏，而不是 Phase 2a/菜单构建改了
  SD_OTA 代码。已在 `native_hotswap.c` 增加 SD_OTA 接收缓冲的 D-Cache
  clean/invalidate（与容器接收路径一致）以及每 256 个 4 KiB 分块一次的线程
  让出；修复后的远程 SD_OTA 尚未再次真机验证。证据见
  `evidence/sd-ota-card-corruption-20261230.txt`。
- 相机端状态文件：每次成功提交在 `A:\` 新建 `HS000001.TXT`、`HS000002.TXT`…；
  每个文件三行字段合并为一行：`XTH1 OK slot=<0|1> segs=<hex> gen=<hex> crc=<hex>`；
  `segs` 是目标槽的段数（当前 Slot B 为 3，含探针段）。
- **排查日志**：当前测试包是日志版（`af3-log.elf` + `logger.elf`），SD 卡根目录会
  生成 `AF000001.LOG` 等文件（文本，每行 8 个十六进制字段：序号、事件 ID、
  64 位时间戳(lo,hi)、a/b/c/d）。AF/眼事件之外，热更/网络控制器也会把状态变化
  写入同一日志（通过固定地址的 `gfx_sd_log_emit` + `gfx_sd_log_request_flush`）：

  | 事件 | 含义 | a | b | c | d |
  |---|---|---|---|---|---|
  | `0xB0` | 网络配置已读取 | ip (网络序 u32) | port | active_slot | abi_version |
  | `0xB1` | WLAN 接口未就绪 | wlan_handle | polls | net_configured | net_last_err |
  | `0xB2` | TCP 连接失败 | net_attempts | net_fail | active_slot | last_header_crc32 |
  | `0xB3` | 协议/校验失败 | last_error | net_fail | net_attempts | net_connects |
  | `0xB4` | 网络热换提交成功 | target_slot | generation | header_crc32 | net_attempts |
  | `0xB5` | 网络空闲/重复容器 | generation | header_crc32 | active_slot | 0=无更新，5=重复 |
  | `0xB6` | Slot B 页表 XN 处理 | L1 旧表项 | L1 新表项 | TTBR0 表基址 | 0=布局不符拒绝，1=已清 XN，2=原本可执行 |
  | `0xB7` | 即将调用 Slot B 探针 | 探针地址 0x0452FF00 | 0 | 0 | 0 |
  | `0xB8` | Slot B 探针返回 | 实际返回值 | 期望值 0x5A | 0 | 1=返回值正确 |
  | `0xB9` | SD_OTA 写卡结束（成功或失败） | status（0–10，见 3.1.2） | ffboot 长度 | ffinit 长度 | 0 |
  | `0xBA` | SD_OTA 写失败细节 | `0x100|mode` | 已写字节偏移 | `XT4_SYNC_WRITE` 返回值 | 句柄 |

  为避免频繁写卡，`0xB2/0xB3` 在状态不变时最多每 30 次网络尝试记一条；
  `0xB1/0xB5` 只在状态变化时记录。`HS*.TXT` 只在成功提交时写。
  注意这些日志依赖 SD 日志器/LUT/热更共用的 `card_lock`；如果它被 poison，
  或相机卡不可写，就不会有新日志。TETHER 模式下如果 AF 不运行，仍应能看到
  启动日志和热更/网络事件。
- 热更任务使用 TID 203、优先级 14、8 KiB 栈、共享 `card_lock`（`0x00897F78`）。
  与 SD 日志器/LUT 一样：一次只打开一个我们的文件；close 失败会 poison 锁并停止
  后续文件操作（直到重启）。

## 5. 已知边界与风险

1. **真机已验证（网络热更 + Slot B；官方 stock fast base、当时布局）**：冷启 Slot A → Wi-Fi 连服务端 → 下载容器
   → 清 Slot B 所在 `0x04500000` section 的 XN（`B6`：`0x04516c16 → 0x04516c06`）
   → Slot B 探针返回 `0x5A`（`B7/B8`）→ 提交 Slot B（`B4`）→ 之后继续记录
   14,267 条 AF 事件，相机稳定未卡死。关键是修改 L1 页表项后必须做 D-Cache clean；
   只清 XN 而不做 D-Cache clean 的真机版本仍会在切换后卡死。证据见
   [evidence/hotswap-success-20261229.txt](evidence/hotswap-success-20261229.txt)。
   原厂 40 秒内存快照证明
   `0x433D000..0x45E0000` 与 `0x89A000..0x8A0000` 空闲，但真机长时间/更多拍摄
   模式下这些区域是否始终安全、以及清除 XN 后高地址代码稳定性仍需验证。
   **当前新布局（跳转表/控制器地址、元数据/guard、Slot B 3 段含探针）、相机侧 SD_OTA
   和 xt4-212 重定基镜像均已真机验证**；写卡与 A/B 热换证据见
   [evidence/hotswap-abi2-success-20261230.txt](evidence/hotswap-abi2-success-20261230.txt)。
2. **共享 BSS ABI**：热换要求新代码与旧代码的 AF BSS 布局相容。构建器只校验同一
   次构建的 A/B ELF 的 `.bss` 范围相同；跨版本改变 BSS 布局时必须一并改
   `abi_version`，相机拒绝 ABI 不匹配的容器（或重新冷启）。
3. **SMP/缓存**：切换在单个核上做 D-Cache clean 与 I-Cache/branch predictor
   invalidate（已发 inner-shareable 广播指令）。若 X-T4 上多个核会同时执行
   被钩代码，其他核的 D-Cache 可能仍缓存跳转表字面量；真机需确认钩子任务/核约束。
   目前没有修改任何核亲和性。
4. **ROM 钩子不变性**：HOTSWAP 只适用于钩子字和固定跳转表索引不变的 C 逻辑改动；
   否则必须重新构建冷启 `ffboot.bin`/`ffinit.bin`，并重新 SD 冷启动。新的
   `ffboot.bin`/`ffinit.bin` 可以用 SD_OTA 无线写卡（或拔卡替换），但写卡成功后
   仍要断电冷启动才生效。
5. **持久化与整包更新**：在线 A/B 热换只存在 RAM；重启后回到 SD 卡上的 ffboot
   版本。整包 base（`ffboot.bin`/`ffinit.bin`，含胶片模拟/菜单资源等）的变更通过
   SD_OTA 无线写卡（或拔卡替换文件）后再关机重新 SD 冷启动加载；SD_OTA 写卡成功后
   相机仍运行旧 RAM 镜像，不会在线把整机切换到新 base。在线 A/B 热换始终只替换
   注入的 AF/眼模块（约 45 KB XTH1）。
6. **网络路径真机验证情况**：X-T4 的 KASAGO socket 入口来自 GFX100S 2.13 对应函数
   的指令归一化匹配（逐函数 80/80 或到函数结束一致，映射记录见
   [evidence/wifi-symbol-map.txt](evidence/wifi-symbol-map.txt)），并用
   KASAGO 接口句柄 `0x0394AD84` 非零作为安全门。真机日志已确认：配置读取（`B0`）、
   首次 WLAN 未就绪（`B1`）、一次连接失败（`B2`）、随后连接成功并提交（`B4`）以及
   提交后的持续 AF 运行。仍需注意：
   - “无线TETHER拍摄固定”下 `0x0394AD84` 是否持续非零、`hs-swap` 任务是否持续运行；
   - 原厂 TETHER 服务是否允许我们的第二条 TCP 连接；
   - 2.4 GHz AP 连接、DHCP、收包时序、超时与断开重连；
   - 退出 TETHER/切换回拍摄界面后，固定 BSS 和任务是否仍然安全。
7. **没有后台 STA/GXO1/HIL**：本阶段不主动调用 `wifi_init/open/join_l2`，也不移植
   PR 的 GXO1 加密协议或 HIL；Wi-Fi 由原厂连接模式提供，传输层是明文 TCP +
   XTH1 CRC。GFX100S 的 `pro_bg_wifi.c`/`pro_ota_client.c` 仍依赖未提供的头文件
   和 v2.13 地址，不能直接编译。真机验证网络路径后，可以再替换为后台 STA + GXO1。
8. **安全**：XTH1、TCP 协议和 SD_OTA 都没有认证/加密，只做 CRC32 完整性校验；
   任何能冒充/控制 `HS_NET.TXT` 指定服务器的人都能下发镜像，甚至通过 SD_OTA 覆盖
   卡上的 `ffboot.bin`/`ffinit.bin`。仅限可信局域网和自己可控的服务器；不要把
   相机暴露在公共 Wi-Fi。
9. **修改页表 XN**：`hs_make_slot_b_executable()` 读取当前 TTBR0，检查
   `0x04500000` 的 L1 表项必须是 identity-map 的 1 MiB section（当前真机/模拟器
  为 `0x04516c16`），清除 bit4 XN 后执行 TLBIALLIS/TLBIALL + DSB/ISB。如果未来
   固件改用 L2 页表或不同的 TTBR0 布局，函数会拒绝提交（`B3`/`HS_ERR_LAYOUT`），
   不会盲目执行。该做法依赖 X-T4 2.12 的短描述符页表；切换其他固件版本需重新核对。
   当前版本在写页表项后做 D-Cache clean，并记录 `B6`（旧/新表项）；提交前调用
   Slot B 里固定地址 `0x0452FF00` 的 8 字节探针（`B7` 调用前、`B8` 返回 0x5A）。
   真机验证 `B6/B7/B8/B4` 全部成功，说明页表权限和 Slot B 执行问题已解决。
10. **SD_OTA 原地写卡风险**：SD_OTA 用同步 FileX 直接覆盖 `A:\ffboot.bin`/
    `A:\ffinit.bin`（已存在时 mode 2 + seek 0，不存在时创建），按 4 KiB 分块接收，
    只校验收到的字节 CRC32，**没有整文件回读校验**，也没有原子重命名或回滚。
    当前包传输约 70.5 MB + 43 KB，2.4 GHz Wi-Fi 下耗时取决于网络；写入期间必须
    保持稳定供电，不要关机、拔卡或断开 Wi-Fi，否则可能留下半覆盖的 base。
    失败后相机仍运行旧 RAM 镜像：不要重启，重新触发 SD_OTA；若无法重试，关机后
    把卡插到 Mac 恢复 `ffboot.bin`/`ffinit.bin`，或按恢复步骤不插卡开机回原厂。
    状态码、日志 `0xB9` 和服务端等待的 4 字节状态见 3.1.2。SD_OTA 不写 NOR/BKUP。

## 6. 待验证与下一步

1. 真机复测当前 xt4-212 重定基包（xt4-212 `ffboot` + fast `ffinit`）：新布局
   下的 A/B 模块热换、AF/眼稳定性和更长时间运行；测量 fast `ffinit` 的实际启动耗时。
2. 真机验证新布局：跳转表 `0x0089B000`、控制器 `.text` `0x0089C008`、元数据/guard
   `0x0089B800..0x0089B82F`、Slot B 3 段（含探针）下的 `B6/B7/B8/B4`、`HS*.TXT`
   和页表 XN 处理。
3. 真机确认 SD_OTA 写卡后重新冷启动可加载新 base；继续覆盖失败码 1–10 路径、
   CRC 不符、断网/写卡中断，以及失败后不重启可重试或从 Mac 恢复。
4. 继续验证长时间/反复热更新、退出 TETHER 后拍摄、断线重连和坏容器拒绝；验证
   热更新与 `LUT.CUB` 同时使用；保持明文网络仅用于可信局域网。
