# X-T4 远程更新 base：exFAT NameHash 根因与 4 KiB 页差分

状态（2026-12-30）：**4 KiB 页差分更新已在真机完成端到端验证**。相机从
v16 基底（`0x00101601`）通过 Wi-Fi 接收 **24,728 字节、6 个页**（`ffboot`
5 页 + `ffinit` 1 页），逐页校验旧页、写入、独立句柄回读，返回 `status=0`。
关机后用 **Fn1 + 后拨轮**冷启动进入 v17，上传日志中的启动事件为：

```text
0xBD  a=0x00111601  b=0x00000002
```

随后把卡插到 Mac：`diskutil verifyVolume` 返回
`The volume appears to be OK`（`fsck_exfat` 退出码 0），目录项仍为
`FFBOOT.BIN` / `FFINIT.BIN`，两个文件的 SHA-256 与 v17 目标一致。
因此 **不再推荐整包 70.5 MB 远程 SD_OTA**；推荐并已验证的是“小差分 + 冷启动”。

## 1. 根因：原厂 FileX 对包含小写字符的 exFAT 文件名写回错误 NameHash

exFAT 规范要求 NameHash 基于**转为大写后的文件名**计算。独立审查和真机对照确认，
X-T4 2.12 原厂 FileX 在**可写关闭**时序列化目录项、重算 NameHash 的循环
（`0x00E3DA48–0x00E3DA94`）没有把文件名转成大写。

| 磁盘上的目录项名 | 原始字节哈希 | exFAT 规范要求的哈希 | 结果 |
|---|---:|---:|---|
| `ffboot.bin` | `0x98A3` | `0x833A` | 写坏目录项，`fsck_exfat` 报 `Invalid file name in /` 并删除文件 |
| `FFBOOT.BIN` | `0x833A` | `0x833A` | 正确 |
| `ffinit.bin` | `0x97E9` | `0x8280` | 若磁盘项为小写，同样会被写坏 |
| `FFINIT.BIN` | `0x8280` | `0x8280` | 正确 |

关键点是**磁盘上实际目录项的大小写**，不只是 C 代码里的路径字符串。X-T4 的
exFAT 查询大小写不敏感，所以即使代码写 `A:\FFBOOT.BIN`，若卡上目录项是 Mac
创建的小写 `ffboot.bin`，仍会在可写关闭时被写坏。修复必须：

1. 卡根目录实际使用大写目录项 **`FFBOOT.BIN` / `FFINIT.BIN`**（从 Mac 删除旧的
   小写项后以大写名拷入；只有大小写不敏感的卷不要只做改名）。
2. 固件中的路径也改为 `A:\FFBOOT.BIN` / `A:\FFINIT.BIN`。
3. 写后校验目录项与文件系统；已有卡建议先 `diskutil verifyVolume`，
   若已损坏先 `diskutil repairVolume`，再重新放入大写文件。

### 原厂 open mode 语义（`0x0127A55C` 公共包装，内部 handler `0x00E31E58`）

| 公共 mode | 内部字符 | 实际行为 |
|---:|---|---|
| 0 | `r` | 打开已存在文件只读 |
| 1 | `w` | 创建或破坏性重建（使旧目录项失效） |
| 2 | `a` | 打开已存在文件可写，初始位于 EOF，但支持向后 seek 和原地覆盖 |
| 3 | `s` | 内部被改成 `w`：破坏性重建/截断，不能用于 update |

`0x00E32F5C–0x00E32F68` 会把 mode 3 的 `'s'` 转成 `'w'`；旧删除/截断路径在
`0x00E33140–0x00E33148`。因此 mode 3 在旧文件上会先删除老目录项并建立新文件。

### 真机对照（同一张卡、同一构建链）

| 实验 | 写入方式 | 内容哈希 | 文件系统结果 |
|---|---|---|---|
| v11 空闲运行 2–3 分钟 | 只用 mode 2 追加 AF 日志（大写 `AF000001.LOG`） | 正常 | `verifyVolume` OK，base 哈希正确 |
| v10→v11 差分 | 小写磁盘项，mode 2 随机页写 | 写入后哈希与目标一致 | `fsck` 退出码 203：`Invalid file name in /`、bitmap 需修复；修复后 `ffboot.bin` 被删除 |
| v12→v13 差分 | mode 3 打开旧文件写入 | `ffboot.bin` 变为 **0 字节** | `status=6`，`verifyVolume` OK（mode 3 先把文件截断） |
| v16→v17 差分 | **大写磁盘项 + mode 2 随机页写**，close 前 seek 回原 EOF | 目标哈希正确，回读 CRC 全部通过 | `status=0`；`verifyVolume` 退出码 0；大写目录项保留；冷启动 v17 成功 |

这解释了此前的矛盾现象：日志写入一直健康（大写名），而整包 SD_OTA / 差分写
`ffboot.bin` 后“内容正确但文件系统坏”（小写名）。也说明早期把 bitmap 损坏归因于
“传输中断 / 大文件写入”是错误诊断；**可写关闭时的 NameHash 缺陷才是根因**，中断
只是让问题更早暴露。旧证据文件保留历史记录，并已在末尾加更正说明。

## 2. 页差分协议（`XT4S cmd=4`）

服务端在相机下一次轮询回复 12 字节 `{magic 'XT4S', cmd=4, length=0}`，随后发送
一个自描述的差分包；相机在同一 TCP 连接上回传进度帧与最终 4 字节状态。旧固件
不认识 cmd=4，会当作无更新，因此这个方向兼容旧相机。

### 2.1 差分包

32 字节头，字段均为 little-endian u32：

```text
magic=0x4C445458 ('XTDL'), version=1,
ffboot_length, ffinit_length,
target_ffboot_crc32, target_ffinit_crc32,
records, reserved=0
```

随后是 `records` 条记录（每条 20 字节记录头 + `length` 字节新页数据）：

```text
file_id (1=FFBOOT.BIN, 2=FFINIT.BIN),
offset (4 KiB 对齐),
length (1..4096),
old_crc32, new_crc32,
data[length]
```

生成器只输出 base 与 target 不同的 4 KiB 页；两个文件长度必须保持不变。
每页携带旧页 CRC（写前校验基底）和新页 CRC（接收后、回读后各校验一次）。

```sh
/tmp/xt4-venv/bin/python tools/make_sdota_delta.py \
  --base-ffboot /path/to/v16/ffboot.bin --base-ffinit /path/to/v16/ffinit.bin \
  --target-ffboot /path/to/v17/ffboot.bin --target-ffinit /path/to/v17/ffinit.bin \
  --output /tmp/xt4-delta-v16-v17.bin
```

### 2.2 相机端逐页流程

对每条记录：

1. `mode 0` 打开目标文件，seek 到页偏移，读当前页，校验 `old_crc32`；不匹配立即
   中止并返回 `status=9`，此时尚未写入。
2. 从 socket 接收新页数据，校验 `new_crc32`；不匹配返回 `status=10`。
3. `mode 2` 打开目标文件，seek 到页偏移，循环写完整页，seek 回原文件 EOF，close。
4. 用新的独立 `mode 0` 句柄 seek、读回同一页并校验 `new_crc32`；不匹配返回
   `status=11`。任一记录失败即停止，不会继续后续记录；已写入的先前页不回滚。
5. 所有记录完成回传 `status=0`。

相机在写入每页前做 D-Cache clean/invalidate，并在回读后再次 clean/invalidate。
整个更新持有所卡锁，不与其他日志/LUT 文件操作并发。

### 2.3 状态与进度帧

最终状态为 4 字节 little-endian u32；服务端打印并结束本次连接：

| status | 含义 |
|---:|---|
| 0 | 成功 |
| 1 | 拿不到卡锁 |
| 2 | `A:` 盘未挂载 |
| 3 | 网络接收失败/中断 |
| 4 | 差分头非法（magic/version/长度/记录数/保留字段） |
| 5 | 打开目标文件失败 |
| 6 | seek 或读取失败 |
| 7 | 写入失败 |
| 8 | close 失败 |
| 9 | 旧页 CRC 不匹配（基底不匹配，未写该页） |
| 10 | 新页接收后 CRC 不匹配（未写该页） |
| 11 | 写入后回读 CRC 不匹配 |
| 12 | 记录非法（文件 ID/偏移/长度越界） |

相机另发 16 字节进度帧 `{magic=0x50525855 ('TXUP'), code, index, detail}`，
服务端实时打印，便于定位失败阶段：

- `0x1`：头接受，index=0，detail=记录数
- `0xA/0xB/0xC/0xD/0xE`：读旧页的打开/句柄/seek/读/CRC OK
- `0x14/0x15/0x16/0x17/0x18`：mode 2 写入的打开/句柄/seek/写/EOF seek
- `0x1E/0x1F/0x20/0x21`：独立回读的打开/句柄/seek/读+CRC OK
- `0x28`：单条记录全部完成
- `0xFF`：出错，detail 为错误详情；随后发送最终 4 字节状态
- 结束时相机记录日志事件 `0xB9`（`a=status`、`b/c=ffboot/ffinit` 长度、
  `d=记录数`）。

服务端读取线程按帧解析；收到最终状态后输出
`[hotswap] DELTA finished: status=...`。

## 3. 使用与安全操作

### 3.1 准备

- 卡根目录实际文件名为大写 `FFBOOT.BIN` / `FFINIT.BIN`。卡在 Mac 上时可先执行
  `diskutil verifyVolume /Volumes/<卷名>`；若返回非 0 先修复，再放入大写文件。
- base 必须与相机当前运行版本和差分包中的旧页 CRC 完全匹配；否则第一条不匹配的
  记录会返回 `status=9` 且不写该页。**不要拿不匹配的 base 反复重试。**
- 当前已验证的 v16 基底与 v17 目标见第 4 节。差分成功后必须关机，按
  **Fn1 + 后拨轮**冷启动，才会加载新 base；不能免按键激活。

### 3.2 服务端

```sh
# 先清掉可能残留的一次性触发文件，避免启动后立即下发其他操作
rm -f /tmp/xt4-hotswap.arm /tmp/xt4-hotswap.log /tmp/xt4-hotswap.sdota /tmp/xt4-hotswap.delta
PYTHONUNBUFFERED=1 /tmp/xt4-venv/bin/python tools/hotswap_server.py \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
  --bind 0.0.0.0 --port 18765 \
  --trigger-file /tmp/xt4-hotswap.arm \
  --log-trigger-file /tmp/xt4-hotswap.log \
  --log-dir artifacts/xt4-wifi-logs \
  --sdota-trigger-file /tmp/xt4-hotswap.sdota \
  --delta-trigger-file /tmp/xt4-hotswap.delta \
  --delta-file /path/to/delta.bin
```

`--delta-file` 默认 `/tmp/xt4-sdota-delta.bin`；`--delta-trigger-file` 默认
`/tmp/xt4-hotswap.delta`。服务默认 DISARMED；触发文件出现后在相机下一次轮询时
执行一次，随后自动解除。也可在交互终端输入 `delta` 或 `patch`。
`--sdota-ffboot/--sdota-ffinit` 默认指向当前 artifacts 包，但整包 SD_OTA 已不推荐。

### 3.3 操作顺序

1. 相机用 Fn1 + 后拨轮冷启动当前 base，连接原厂 2.4 GHz Wi-Fi 并选“无线TETHER拍摄固定”。
2. 服务端监听 18765；确认有相机轮询日志后，`touch /tmp/xt4-hotswap.delta`。
3. 观察服务端逐页的 `DELTA camera stage=...` 与最终 `status=0 (OK)`。
4. 关机、按 Fn1 + 后拨轮冷启动；`touch /tmp/xt4-hotswap.log` 拉取 AF 日志，确认
   `0xBD` 的 `a` 等于目标构建标记；如需最终文件系统确认，关机取卡在 Mac 上
   `diskutil verifyVolume` 并核对两个文件 SHA-256。

暂不支持在运行中自动回滚；写入过程中断电可能留下部分页已更新、部分未更新的
混合镜像。因为每页写前都校验旧 CRC，混合镜像再次运行同一差分会在已更新的页
返回 `status=9`。遇到这种情况请关机，用读卡器重新写入完整的已验证 base/target。

### 3.4 安全边界

明文 TCP、无认证，仅限可信局域网。差分只写 SD 卡上的 `FFBOOT.BIN` / `FFINIT.BIN`
文件，不写机内闪存或 NOR。它比整包 SD_OTA 小得多，但仍不是原子事务、没有签名和
自动回滚。

## 4. 已验证版本（2026-12-30 真机）

| 项 | v16 基底 | v17 目标（当前卡） |
|---|---|---|
| 构建标记 `0xBD.a` | `0x00101601` | `0x00111601` |
| `ffboot.bin` SHA-256 | `e65f5e6c1f026744865dda7aeb7afc43c7b06af20b4bb8c114600241ce5aeb87` | `88c96fe26c182018364b7f7dc0675e1fce313fc52c707694412707e68243622b` |
| `ffinit.bin` SHA-256 | `09b6fdc252e0373724bd687775f26cf529d8d1b13c48c6877dc313ee9c6b3606` | `2e0c8f3c8dc19652eb8540ae6d4fe972729d808a1c17ab4ecac053404349ba5a` |

- v16→v17 差分：`artifacts/xt4-2.12-hotswap-experimental/sdota-delta.bin`，
  **24,728 字节、6 页**，SHA-256
  `702faf7756824b3373c66c28b69ec6af412f6af2d98869ca446fb8ae73d3a7cd`。
- 服务端：`DELTA finished: status=0 (OK)`；`ffboot` 5 页、`ffinit` 1 页全部完成。
- 当前卡大写目录项 `FFBOOT.BIN` / `FFINIT.BIN`，哈希与 v17 目标一致；
  `diskutil verifyVolume` 退出码 0；生成 `AF000001.LOG` 与 `AF000002.LOG`。
- 上传日志 `artifacts/xt4-wifi-logs/AF000002-20261230-175531.LOG`（686,080 字节）
  含 `seq=0x6b event=0xBD a=0x00111601 b=0x2`。
- 详细证据：[sd-delta-v16-v17-20261230.txt](evidence/sd-delta-v16-v17-20261230.txt)。

## 5. 整包 SD_OTA（`cmd=3`）为何不再推荐

`cmd=3` 会经 Wi-Fi 发送约 70.5 MB `ffboot` + 43 KB `ffinit`，用 mode 1 创建/覆盖
整文件，只计算接收字节 CRC，无整文件回读、无原子回滚。历史上整文件写入曾返回
`status=0`，但多次出现约 75 秒后 `Broken pipe` 和卡上 `ffboot.bin` 丢失；
在定位到 NameHash 根因之前，这些现象被误归因于“大文件写入/中断”。现在根因已明，
**推荐路径固定为页差分**：发送量从 70.5 MB 降到约 25 KB，保留逐页旧/新 CRC 校验与
写入后回读校验。`cmd=3` 代码仍保留供历史验证，但不再作为日常更新方式。

## 6. 回归测试

```sh
/tmp/xt4-venv/bin/python tools/test_hotswap_sdota.py \
  --hotswap-elf /tmp/xt4-hs-build-menu-v17/hotswap.elf
/tmp/xt4-venv/bin/python tools/test_hotswap_protocol.py \
  --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
  --ffinit artifacts/xt4-2.12-hotswap-experimental/ffinit.bin \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN
```

Unicorn 回归覆盖 `hs_sdota_write_file()` 的状态码，以及 `hs_net_delta()` 的成功
逐页更新和 base 不匹配（`status=9`）；协议回归覆盖 `cmd=4` 差分载荷、进度帧、
最终状态和一次性解除。两者均在 2026-12-30 通过。
