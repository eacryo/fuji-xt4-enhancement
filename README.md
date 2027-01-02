# X-T4 对焦增强固件（基于 fuji-xp4-face）

面向 **FUJIFILM X-T4 固件 2.12** 的人脸/人眼对焦增强与机内 LUT 实验固件。修改版从 SD 卡冷启动加载到 RAM，**不刷写机内闪存、不改 NOR**；关机、拔卡或普通开机都会回到原厂固件。

项目仓库：[eacryo/fuji-xt4-enhancement](https://github.com/eacryo/fuji-xt4-enhancement)

## 快速使用（SD 卡冷启动，不写机内闪存）

1. **准备 SD 卡**：备份卡内照片，最好用相机格式化；关闭自动关机并充满电。
2. **构建固件**：本仓库不发布预构建固件包，也不在 Releases 上传打好的包；请自备 base 后本地构建：

   ```sh
   python3 tools/build_firmware.py --base-dir /path/to/base
   ```

   需要 Python 3 + LLVM `clang`/`ld.lld`；输出在 `artifacts/xt4-ai-menu/`，包含 `ffboot.bin`、`ffinit.bin`、`HOTSWAP.BIN`。`base` 需自备，获取和从官方 `FWUP0024.DAT` 生成纯原厂 fast base 的步骤见[第三节](#三自行从原厂固件构建开发者)。
3. **拷到卡根目录**：删除旧的 `ffboot.bin`/`ffinit.bin`，把 `ffboot.bin` 复制为 **`FFBOOT.BIN`**、`ffinit.bin` 复制为 **`FFINIT.BIN`**（必须大写）；可选把 `HOTSWAP.BIN` 也放到根目录。
4. **启动修改版**：把卡插到卡槽 1；相机**关机状态下按住 `Fn1 + 后拨轮` 同时开机**，保持到进入取景画面。普通开机仍然启动原厂固件。
5. **确认生效**：`AF/MF SETTING` 第一项应有 `AI AF MODE`；`FUNCTION (Fn) SETTING`/Q 菜单末尾应有 `AI AF MODE`、`LUT SELECT`；`IMAGE QUALITY` 中有自定义 LUT 菜单。
6. **回到原厂**：正常关机，拔卡或普通开机即可。修改版只存在于 SD 卡/RAM，不会写入机内闪存。

> 只做 SD 卡启动、热换和 SD_OTA，**不生成或刷写机身固件**。远程热换、LUT 和完整细节见下文。

本项目的 AI AF 纯整型推理、FaceHeadDet-V4/EyeHead-V4 权重、SMLAD 内核与追踪状态机移植自
[joker08267/gfx100s-autonomous-ai-af](https://github.com/joker08267/gfx100s-autonomous-ai-af)
（GPL-2.0-only，V4.6.3 稳定性修复 `8154cd8`）；X-T4 适配、池/眼位注入、Fn 模式和运行期门控为本仓库的移植工作。

**v37 实验分支（v32 真机可用；v37 实时取景与图标修复待真机复测）**：在 v32 的 Display Only/BKT/RAW 和审查修复基础上，修复真机反馈的“选中 CUSTOM/RA/NN 后仍为 SEPIA、半按才变色”和占位图标问题：still/movie 提交恢复原厂 mode 2/3 gate 以进入 rec_setparam；扩展身份变化通过一次性 pending 标记跳过 `0x02289808` 的基础值相等检查；still/movie IQ/Fn 使用专用 36×36 `w4` 主图标和 `w6` 选中态轮廓，Q 使用 80×48 图标（E8E..E96，RA/NN 取 donor 矢量，CUSTOM 为新建的 LUT 胶卷框图标）。**仍仅建议实验环境；RAW 图标仍为原厂占位，BKT/RAW 专属图标、F-Log/HLG 真实录制、HDMI clean output、C1–C7、BKT 逐帧、RAW 完整输出及请求级元数据绑定未完成。**

当前真机已验证版本仍为 **v17**：用 **Fn1 + 后拨轮**冷启动，启动日志记录 `0xBD a=0x00111601`。v16→v17 的 4 KiB 页差分远程更新已真机通过（24,728 字节、6 页、`status=0`），更新后卡文件系统 `diskutil verifyVolume` 返回 OK。

> **三条硬约束**
>
> 1. 启动修改版必须关机后按住 **Fn1 + 后拨轮**同时开机；普通开机仍是原厂固件。
> 2. 卡根目录实际文件名必须是 **`FFBOOT.BIN` / `FFINIT.BIN`（大写）**，不能是 Mac 创建的小写 `ffboot.bin`。原厂 FileX 的小写 exFAT NameHash bug 会破坏小写目录项。
> 3. 还没实现免按键激活。远程写入 `HOTSWAP.BIN` 可以立即热换 AF/眼模块；更新 base（`FFBOOT.BIN`/`FFINIT.BIN`）后仍要手动冷启动。

---

## 一、本地构建并使用固件

### 1. 生成修改版固件包

仓库不提交厂商镜像和构建产物（`artifacts/` 被忽略），也**不会在项目 Release 发布打好的固件压缩包**。请按[第三节](#三自行从原厂固件构建开发者)准备 base 并在本地运行构建命令；默认输出到 `artifacts/xt4-ai-menu/`，也可用 `--output` 指定目录。全新克隆的仓库不包含以下任何构建产物；下面的目录只是当前开发工作区中保留的本地包示例（不随仓库分发）：

```text
artifacts/xt4-2.12-hotswap-experimental/
```

包内至少应包含：

| 文件 | 作用 |
|---|---|
| `ffboot.bin` | 修改版 RAM 镜像主体（拷到卡上必须命名为 **`FFBOOT.BIN`**） |
| `ffinit.bin` | 冷启动 loader（拷到卡上必须命名为 **`FFINIT.BIN`**） |
| `HOTSWAP.BIN` | A/B 在线热换容器（AF/眼模块，约 45 KB） |
| `HS_NET.TXT.example` | Wi‑Fi 服务端配置示例；复制为 `HS_NET.TXT` 并填写 `IP:端口` |
| `LUT.CUB` | 黑白测试 LUT；实际使用时可放入 `LT1/` 等文件夹 |
| `SHA256SUMS` | 文件校验值 |

当前 v17 文件哈希：

| 文件 | SHA-256 |
|---|---|
| `FFBOOT.BIN`（包内 `ffboot.bin`） | `88c96fe26c182018364b7f7dc0675e1fce313fc52c707694412707e68243622b` |
| `FFINIT.BIN`（包内 `ffinit.bin`） | `2e0c8f3c8dc19652eb8540ae6d4fe972729d808a1c17ab4ecac053404349ba5a` |
| `HOTSWAP.BIN` | `b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd` |

包内 `sdota-delta.bin` 是 **v16→v17** 差分包，只适用于 v16 基底；当前卡已经是 v17，不要直接拿它去更新。

**v37 胶片全入口/实时取景刷新/专用图标/DISPLAY ONLY/BKT/RAW/元数据实验包（仅模拟器/指令级验证；v32 真机已用，v37 待真机复测）**：`artifacts/xt4-2.12-film-allslots-experimental/`，压缩包 `artifacts/xt4-2.12-film-allslots-experimental.zip`。包内含默认 X-T4 `ffboot.bin`/`ffinit.bin`、可选 X-M5 EXIF 成对 `ffboot-xm5.bin`/`ffinit-xm5.bin`、`HOTSWAP.BIN`、`LT1/BW.CUB`、`HS_NET.TXT.example`、`README.txt`、`SHA256SUMS`、默认/变体各自的 `build-report*.json` 和 `rollback*.json`。v37 保留 v32 的 RAW 包装器 ABI、HOTSWAP 固定段、电影 IQ 行数/父表、模式分侧、RA/NN 捕获清理等修复，并加入真机反馈修复：

- 默认 `ffboot.bin` SHA-256：`e236431e36d6ef742bf124a0947db9466aec12c299df11540f9eaf72e129c254`
- 默认 `ffinit.bin` SHA-256：`b144349b0eb0517ed74f6e1848d12ee518e33e75f07a80ad1761866f6e7731eb`
- X-M5 `ffboot-xm5.bin` SHA-256：`7bf4527a517dad0eced624447b47e65807ade6141559977e4170c2299e649de6`
- X-M5 `ffinit-xm5.bin` SHA-256：`4eb55245eefe26f304a9936ec54c52c8c8aeca84219a442f61d026c38861e6dc`
- `HOTSWAP.BIN` SHA-256：`b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd`
- 压缩包 SHA-256：`8aa11735c92c8c8297b8a963333606ad94776d9a41434625d16df0af3fdadd3c`

默认与 X-M5 文件必须各自成对使用；拷到卡上时仍须命名为大写 `FFBOOT.BIN` / `FFINIT.BIN`。该包保留原厂 18 个可选模拟，恢复原厂 SEPIA/MONOCHROME 显示并扩展已列出的静态/视频/Fn/Q/BKT/RAW 菜单；新增静态/电影 IQ 的 CUSTOM 3D LUT 模式行，支持只作用于监看 view1 的 DISPLAY ONLY，并与 FILM SIMULATION 的 CUSTOM 项双向同步。v37 新增 still/movie IQ/Fn 专用 36×36 `w4`/`w6` 图标与 Q 80×48 专属图标（E8E..E96）、原厂 mode 2/3 gate 和扩展身份刷新 pending 钩子。**尚未完成 C1–C7 扩展保存/调用、BKT 逐帧显影、RAW 私有 C000/DevelopPara/完整 RAW 输出、真实 F-Log/HDMI 录制验证、BKT/RAW 专属图标及商业 RAW 软件验证。** 旧 v18 包 `artifacts/xt4-2.12-film-slots-experimental/` 保留作历史对照。详见 [胶片模拟扩展槽位](docs/xt4/FILM-SIM-EXTRA-SLOTS.md)。

如果你拿到的是源码而不是成品包，按本文第三节自行构建。

### 2. 准备 SD 卡（Mac 示例）

1. 备份卡内照片；建议用相机格式化卡（exFAT/FAT32），至少留 100 MB 空闲。
2. 相机电池充满，关闭自动关机，先切到 `PROVIA`。
3. 删除卡根目录旧的启动文件，再以大写名拷入当前包。**不要只做大小写改名，也不要在小写文件上覆盖写入**：

   ```sh
   DISK=/Volumes/Untitled   # 改成你的卡卷名
   PKG=/Users/ceres/IdeaProjects/fuji-xt4-face/artifacts/xt4-2.12-hotswap-experimental

   rm -f "$DISK/ffboot.bin" "$DISK/FFBOOT.BIN" "$DISK/ffinit.bin" "$DISK/FFINIT.BIN"
   cp "$PKG/ffboot.bin" "$DISK/FFBOOT.BIN"
   cp "$PKG/ffinit.bin" "$DISK/FFINIT.BIN"
   cp "$PKG/HOTSWAP.BIN" "$DISK/HOTSWAP.BIN"

   # 要远程更新：复制配置模板，并把内容改成运行服务端电脑的局域网 IP:端口
   cp "$PKG/HS_NET.TXT.example" "$DISK/HS_NET.TXT"
   # 例如 192.168.0.100:18765（不是相机 IP）；只做离线使用时可以不放 HS_NET.TXT
   ```

   现有日志 `AF*.LOG`、`LUT.CFG`、`FFDB/` 等可以保留。`LUT.CFG` 已不再读取。

4. 可选：放自定义 LUT。新版菜单按文件夹扫描，例如 `A:\LT1\BW.CUB`。仓库自带 13 个风格明显的 16³ 测试 LUT（[luts/test/](luts/test/)），可直接复制到卡的 `LT2/`；建议用大写 `.CUB` 后缀，单个文件不超过 8 MiB。当前包默认模式是 `OFF`。

5. 校验目录项、哈希和文件系统：

   ```sh
   ls -la "$DISK" | grep -E 'FFBOOT|FFINIT|HOTSWAP'   # 必须显示大写名
   shasum -a 256 "$DISK/FFBOOT.BIN" "$DISK/FFINIT.BIN" "$DISK/HOTSWAP.BIN"
   diskutil verifyVolume "$DISK"                       # 必须 "The volume appears to be OK"
   diskutil eject "$DISK"                              # 安全推出后再插回相机
   ```

   `FFBOOT.BIN` 应为 `88c96fe2…43622b`，`FFINIT.BIN` 应为 `2e0c8f3c…49ba5a`。

### 3. 在相机上启动修改版

1. 关机，把卡插到相机的 1 号卡槽。
2. 按住 **Fn1 + 后拨轮**，同时把相机电源打开（Fn1 是默认驱动热换功能的键；若你改过 Fn 键，请恢复对应设置）。
3. 保持电池供电。标准 `ffinit` 冷启动约 65 秒；当前 fast `ffinit` 的启动时间尚未精确测量。黑屏/绿灯期间不要拔卡、不要关机。
4. 成功后进入修改版界面。可按以下方式辨认：
   - `IMAGE QUALITY` 菜单在 `FILM SIMULATION` 后有新增的 `CUSTOM 3D LUT` / `LUT FOLDER` / `LUT FILE` 三行；
   - `AF/MF SETTING` 的第一行是新增的 `AI AF MODE`，默认 `HUMAN`；
   - 当前 v17 的 base 保留 `REALA ACE` / `NOSTALGIC Neg.`（替换原黑白 / SEPIA 槽位）；
   - 关机取卡后根目录有 `AF000001.LOG`、`AF000002.LOG` 等 AF 日志。
5. 如果 3 分钟后仍黑屏或绿灯异常：关闭电源，拔电池，拔 SD 卡，不插卡正常开机即可回到原厂；检查卡文件系统后再重试。

**回到原厂**：正常关机并拔卡（或直接普通开机）即可。修改版不存在于机内闪存，不会覆盖原厂固件。

### 4. 使用

- **AF/眼增强 / AI AF MODE**：启动修改版后默认使用 `HUMAN` 自动生效。**`AF/MF SETTING` 菜单第一项**为 `AI AF MODE`（在 `FOCUS AREA` 之前），可选 `HUMAN`（人类 AI）/ `CAT & DOG`（猫狗 AI）/ `OFF`（关闭 AI，回退原厂 AF）；`IMAGE QUALITY` 不再包含 AI 行。也可以把一个 Fn 键设为原厂 **「仅白平衡锁定 / AWB LOCK ONLY」**，短按循环同一组三态。菜单和 Fn 共用同一状态；冷启动恢复默认 `HUMAN`，目前不持久化。`AF`/`M` 对焦模式、拍摄和回放仍使用原厂界面。
- **快捷键入口（tr11 实验）**：`SET UP → BUTTON/DIAL SETTING → FUNCTION (Fn) SETTING` 的末尾新增 `AI AF MODE` 和 `LUT SELECT`；`EDIT/SAVE QUICK MENU` 的拍照与视频候选列表末尾也各新增这两项。Fn 项使用设置 ID `0x69/0x6A`；Q 候选列表使用 `0x02/0x23`，经 Q 原生转换钩子落到原厂有效配置字节 `0x10/0x1F`（原厂网格转换到 ID `0x84/0x117`）；两项排在“无”之前。绑定或分配后，`AI AF MODE` 循环 `HUMAN → CAT & DOG → OFF`；`LUT SELECT` 循环当前已扫描的 LUT 文件（首次使用会触发目录扫描；不会改变 LUT 的 `OFF` / `DISPLAY ONLY` / `STILLS + DISPLAY` 模式）。Q 网格标题直接使用字符串指针，精确显示 `AI AF MODE` / `LUT SELECT`；候选列表也显示精确名称（列表行无独立小图标），LUT tile 使用通用 LUT 图标。两个自定义 Q 网格 ID 的父级可用性判断已单独放行，不再继承无关原厂拍摄模式限制；LUT Q 代理表固定 64 行并在扫描后同步实际文件状态。原有 Fn/Q 项目的映射和功能不变。AI 菜单离线构建使用热换容器 ABI 3、AI 无菜单构建使用 ABI 4，并带 `gfx_hotswap_compat` 声明；它们与旧 tr10 的 ABI 2 容器以及彼此之间都不能交叉装载，默认非 AI 构建仍为 ABI 2。
- **启动速度**：继续使用 fast-read `ffinit`；AI 构建在 LUT 模式为 `OFF`（冷启动默认）时不再扫描 `LT1..` 目录、也不预读/解析 LUT 文件。首次扫描由以下任一操作请求：打开 LUT 菜单、使用 `LUT SELECT` 快捷键，或从 CUSTOM/胶片菜单直接启用非 `OFF` LUT 模式；实际文件读取只在非 `OFF` 模式下进行。因此不再把开机 SD I/O 花在未启用的 LUT 上；`ffinit` 的 70.5 MB fast-read 时序仍取决于卡速。
- **机内 LUT**：`IMAGE QUALITY → CUSTOM 3D LUT`：
  - `OFF`：保持原厂 Look（默认，不覆盖胶片模拟）；
  - `DISPLAY ONLY`：只改变取景/显示，静帧照片仍用原厂；
  - `STILLS + DISPLAY`：取景和静帧照片都使用自定义 LUT。
  - `LUT FOLDER` 选择 `LT1..LT64`；`LUT FILE` 实时枚举当前文件夹内的 `.CUB`（按名字排序，最多 64 个）。切换文件夹/文件后无需重启即重载。
  - **生效媒体范围**：`STILLS + DISPLAY` 作用于相机渲染的静帧（直出 JPG / HEIF）和取景/显示；`DISPLAY ONLY` 只作用于 EVF/LCD/取景显示，不影响静帧成片。**不会改写 RAW（.RAF）中的传感器数据**；RAW+JPG 时是 JPG 带效果，电脑 RAW 软件仍需自行加载同一个 `.cube`。RAW 内嵌预览和机内 RAW 转换是否带 LUT 尚未单独验证。当前 X-T4 版本只对静帧和取景路径做了实现/模拟器验证，**视频成片尚未验证，不保证生效**；测视频请用 OFF 与 STILLS + DISPLAY 各录一段对比。
  - 当前 LUT 菜单代码已通过模拟器回归；v17 真机已冷启动成功，**三行显示与实际出图仍建议你目视确认一次**。
- **日志**：卡根目录 `AFxxxxxx.LOG` 记录 AF/眼与控制器事件；每行 8 个十六进制字段（序号、事件、时间戳 lo/hi、a/b/c/d）。事件 `0xBD` 是启动构建标记，v17 为 `a=0x00111601`、`b=2`。
- **Wi‑Fi**：只有需要远程更新/拉日志时才配置。相机用原厂功能连接 **2.4 GHz** Wi‑Fi，连接模式选“**无线TETHER拍摄固定**”；`HS_NET.TXT` 写**运行服务端电脑**的局域网 `IP:端口`（如 `192.168.0.100:18765`，不是相机 IP）。进入 TETHER 界面后 AF 钩子可能暂停，退出 TETHER 后可继续拍摄，RAM 中的修改版仍在。

---

## 二、远程更新（Wi‑Fi）

远程写卡不是 clone 仓库后就能直接对原厂相机执行：相机必须先运行包含热更控制器的**修改版固件**，再由电脑上的 `tools/hotswap_server.py` 服务端通过局域网 TCP 下发指令和数据，相机端用原厂 FileX 写入 SD 卡。全程只写 SD 卡，**不写机内 flash/NOR**。

### 1. 首次写卡必须用读卡器（每张新卡/新相机一次）

1. 按前两节在本地构建，得到 `ffboot.bin`、`ffinit.bin`、`HOTSWAP.BIN`。仓库不附带预构建固件包；下文出现的 `artifacts/xt4-2.12-hotswap-experimental/` 等只是我们本地历史实验产物，被 `.gitignore` 排除，clone 后不存在，请替换成自己的构建目录。
2. 用 Mac/读卡器把 SD 卡挂载后删除旧的 `ffboot.bin`/`ffinit.bin`，将构建产物以**大写**文件名写入卡根目录：`FFBOOT.BIN`、`FFINIT.BIN`、`HOTSWAP.BIN`。要远程操作时，再写入 `HS_NET.TXT`（见下）。写后校验哈希、`sync` 并安全卸载。
3. 把卡插回相机，按 **Fn1 + 后拨轮**冷启动修改版。原厂固件和仅含旧版固件的卡不会响应远程服务。

### 2. 相机联网配置

- 卡根目录的 `HS_NET.TXT` 只有一行，内容是**运行 `hotswap_server.py` 的电脑/服务器**的局域网地址和端口，例如 `192.168.0.100:18765`（示例中电脑是 `.100`，相机是 `.101`，**不要写成相机 IP**）。文件上限 63 字节；支持 `IP:端口`、`IP 端口` 或只写 `IP`（默认端口 18765）。
- 相机和电脑必须在同一局域网；相机用原厂菜单连接 **2.4 GHz** Wi‑Fi，连接模式选“**无线TETHER拍摄固定**”。防火墙需放行服务端 TCP 端口（默认 18765）。
- 相机启动修改版后才会每约 2 秒主动轮询服务端。`HS_NET.TXT` 存在时走 Wi‑Fi 路径；没有它时只会轮询卡上的 `HOTSWAP.BIN`，不能远程更新。
- 进入 TETHER 界面时 AF 钩子可能暂停，更新完成后可退出 TETHER 继续拍摄，热换到 RAM 的模块不会因此回退。
- 协议是**明文 TCP + CRC32，无认证/加密**，只适合可信局域网，不要把端口暴露到公网。

### 3. 启动服务端

在仓库目录运行，把所有路径换成自己的构建产物和差分包。服务端默认 **DISARMED**，只有显式创建触发文件（或交互输入命令）才发送一次；每次请求都会重新读取对应文件：

```sh
cd /path/to/fuji-xt4-enhancement
PYTHONUNBUFFERED=1 python3 tools/hotswap_server.py \
  --container /path/to/your/build/HOTSWAP.BIN \
  --bind 0.0.0.0 --port 18765 \
  --trigger-file /tmp/xt4-hotswap.arm \
  --log-trigger-file /tmp/xt4-hotswap.log \
  --log-dir artifacts/xt4-wifi-logs \
  --delta-file /path/to/matching-current-to-target.delta \
  --delta-trigger-file /tmp/xt4-hotswap.delta \
  --sdota-ffboot /path/to/your/build/ffboot.bin \
  --sdota-ffinit /path/to/your/build/ffinit.bin \
  --sdota-trigger-file /tmp/xt4-hotswap.sdota
```

服务端日志出现 `[hotswap] camera <相机IP> polling ...` 才表示相机已连上。启动前先删除可能残留的一次性触发文件，避免服务一启动就自动下发旧操作；确认配置和服务端输出后再触发。

### 4. 三种远程操作：更新什么、何时生效

| 目的 | 触发（另一个终端） | 实际写入位置与生效方式 | 风险/建议 |
|---|---|---|---|
| 在线热换 AF/眼模块（约 45 KB） | `touch /tmp/xt4-hotswap.arm` | 只通过 `HOTSWAP.BIN` 换 RAM 里的 A/B 模块，不写 SD base；立即可用，**重启后回到卡上的 base** | 要求容器 ABI/固定入口与当前固件匹配；定期重启仍会运行卡上旧版 |
| 远程更新 base（**推荐**，4 KiB 页差分 `cmd=4`） | `touch /tmp/xt4-hotswap.delta` | 相机原地 `mode 2` 改写卡上 `FFBOOT.BIN`/`FFINIT.BIN` 中变化的页；逐页校验旧页 CRC、新页 CRC，并用独立句柄回读。成功回 `status=0` 后**关机，Fn1+后拨轮冷启动**才运行新 base | 必须新旧**文件长度相同**且旧 base 与卡上完全匹配；只传变化页，最省时且不删除目录项；仍非原子事务、无自动回滚 |
| 拉取当前 AF 日志 | `touch /tmp/xt4-hotswap.log` | 相机上传当前 `AF*.LOG`，保存到 `artifacts/xt4-wifi-logs/AFxxxxxx-时间戳.LOG` | 可随时使用；不会写 base |
| 远程整包覆盖 base（旧 `cmd=3` SD_OTA，**不再推荐**） | `touch /tmp/xt4-hotswap.sdota` | 相机联网接收完整 `ffboot.bin` + `ffinit.bin`，经 FileX `mode 1` 创建/覆盖旧文件；成功也需冷启动 | **高风险**：会先移除/截断旧 `FFBOOT.BIN`，传较大文件期间断链可能留下缺失的启动文件并损坏 exFAT 位图。首次部署、文件长度变化或没有读卡器恢复条件时不要用 |

在线热换成功可看服务端回包和日志；base 页差分成功后服务端会打印 `DELTA finished: status=0 (OK); power-cycle and SD cold-boot`。成功后仍运行旧 RAM 镜像，必须断电/关机再以 **Fn1 + 后拨轮**冷启动；之后可拉日志确认启动标记，或关机取卡核对 `FFBOOT.BIN` / `FFINIT.BIN` 哈希和 `diskutil verifyVolume`。

### 5. 生成与当前卡匹配的 base 差分包

仓库里的 `sdota-delta.bin` 示例（若你的本地历史包中还有）只是历史版本（如 v16→v17）的差分，**不能**直接用于当前版本或其他人的卡。差分必须从**卡上当前版本**到目标版本重新生成：

```sh
python3 tools/make_sdota_delta.py \
  --base-ffboot /path/to/current-FFBOOT.BIN --base-ffinit /path/to/current-FFINIT.BIN \
  --target-ffboot /path/to/new/ffboot.bin --target-ffinit /path/to/new/ffinit.bin \
  --output /tmp/xt4-delta-next.bin
```

`FFBOOT.BIN` 与 `FFINIT.BIN` 在新旧版本之间必须**长度逐一相同**；生成器只打包实际变化的 4 KiB 页。若目标包含压缩启动（XT4Z）且压缩后长度与旧版不同，需要先把目标重新分块/调整 LZ4 编码参数，使卡上 `FFBOOT.BIN` 总长度与旧版一致，再生成差分；q25→q26 就是这样把 3247 页的差异缩到 47 页（193,484 字节）并远程成功。详见 [BOOT-SPEED-REDUCTION.md](docs/xt4/BOOT-SPEED-REDUCTION.md) 和 [q26 真机记录](docs/xt4/evidence/boot-timing-q26-20270102.txt)。

把 `--delta-file` 指向新差分包并重启服务端后触发 `.delta`。相机逐页：校验旧页 CRC（不匹配返回 `status=9`，该页不写）→ 接收并校验新页 → `mode 2` 写入 → 独立读句柄回读校验；服务端实时显示每页阶段和最终状态。

### 6. 失败恢复与安全边界

- **页差分失败**（`status=9` 等）：不要反复重试不匹配的差分；关机后把卡插回读卡器，重新写入完整的已验证 base。写入中断可能留下部分页已更新的混合镜像，不要用这种卡启动。
- **整包 SD_OTA 中断**：如果相机卡死或服务端报 `Broken pipe`，直接关机/断电取卡。用读卡器检查卡根是否还完整存在 `FFBOOT.BIN`；缺失或文件系统损坏时在 Mac 执行 `diskutil repairVolume /Volumes/Untitled`（卷名按实际替换），确认 `diskutil verifyVolume` 通过后再写入完整 base。我们在真机上实际遇到过写入约 3.4 MB 时断链、`FFBOOT.BIN` 丢失和 exFAT active bitmap 需修复；修复并重写完整 base 后才恢复。
- 远程更新只改 SD 卡；在线热换只改 RAM。两者都不会覆盖相机机内固件，普通开机/拔卡即可回到原厂。

更完整的协议、状态码、实验与风险记录见 [HOTSWAP.md](docs/xt4/HOTSWAP.md)、[SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md)；压缩启动细节见 [BOOT-SPEED-REDUCTION.md](docs/xt4/BOOT-SPEED-REDUCTION.md)。

---

## 三、自行从原厂固件构建（开发者）

仓库不附带任何厂商或第三方固件二进制。构建前准备：

- 官方 X-T4 2.12 升级文件 `FWUP0024.DAT`（51,278,280 字节，SHA-256 `853d273b5603d3a2b93493f0ebd6a762b0b4b6bdc70317777775ae5f8ed93bc5`）；
- ARM LLVM 工具链（`clang`、`ld.lld`、`llvm-nm`、`llvm-objdump`、`llvm-objcopy`；macOS 可用 Homebrew LLVM，脚本会优先用 `/opt/homebrew/opt/llvm/bin`，也可用 `CLANG=` 指定）；
- Python 3；运行 Unicorn 回归还需 `capstone`、`unicorn`、`pyelftools`；
- 生成 openfugaku base 需要 Rust/Cargo 和 Git。

### 0. 一键跨平台构建（推荐）

修改后的固件只在本地生成，不会上传到仓库（`artifacts/`、`build/` 均在 `.gitignore` 中）。准备好自备的 base 对（目录中需有 `ffboot.bin`/`ffinit.bin`，Windows/相机卡上的大写 `FFBOOT.BIN`/`FFINIT.BIN` 也可识别）后，在仓库根目录执行一条命令：

```sh
python3 tools/build_firmware.py --base-dir /path/to/base
```

Windows PowerShell / CMD：

```bat
py tools\build_firmware.py --base-dir C:\path\to\base
```

也可以用 `--base-ffboot` 和 `--base-ffinit` 分别指定两个文件。命令会完成模块编译、热换容器打包和最终镜像组装，默认 profile 为 `ai-menu`（安全 FULL + A/B 热更新 + AI AF/菜单 + Fn/Q 快捷键 + LUT 延迟加载），输出到 `artifacts/xt4-ai-menu/`；输出已存在时需要指定新的 `--output`，或自行清理旧目录。

可用 profile：`ai-menu`（默认）、`ai-no-menu`、`full-hotswap`、`full`、`default`；可用 `--stock-ffboot` 指定官方 2.12 `ffboot.bin` 以恢复原厂胶片资源（不提供时保留 base 自身的胶片资源；要复现当前 AI 菜单实验包的资源恢复结果，请同时传入官方 stock ffboot）。构建脚本只要求 Python 3 标准库 + LLVM `clang` 与 `lld`（打包需要 `ld.lld`），不依赖 `sh`、`awk`、Homebrew 固定路径或 `/tmp`；Windows 可安装官方 LLVM 后将 `clang.exe`/`ld.lld.exe` 所在目录加入 `PATH`，或用 `--clang` 指定。macOS Homebrew 和 Linux 发行版自带的 LLVM 包同样适用。

构建器会自动识别两类 base：

- **xt4-212 / X-T4-SDboot base**（`ffboot.bin` SHA-256 `9d1ef1e8…03163`）：完整功能，包含额外胶片模拟槽位/图标。
- **纯原厂 X-T4 2.12 fast base**（openfugaku 生成，`ffboot.bin` SHA-256 `938c8a21…6267a`）：自动进入 `stock_base` 模式，保留原厂胶片/RAW 菜单，仍提供 AI AF、Fn/Q 快捷键、LUT 菜单、日志、热更新和 SD_OTA；不安装 xt4-212 专属的额外胶片槽位与图标。其他纯原厂衍生 base 可用 `--stock-base` 显式指定。

当前命令只生成 SD 卡启动/热换/SD_OTA 所需的 `ffboot.bin`、`ffinit.bin`、`HOTSWAP.BIN`，不生成可直接刷入机内闪存的 `FWUP0024.DAT`，也不会写机内闪存。类似 [Yiliiiiiiii/fujifilm-xt3-r6-firmware](https://github.com/Yiliiiiiiii/fujifilm-xt3-r6-firmware) 用纯 Python 与小差分补丁从官方 DAT 直接重构 SD 包和机身 DAT；本仓库当前采用“官方 DAT 经 openfugaku 生成 fast base + 源码编译”的路线，尚未集成 X-T4 的 FFLZ/DAT 重打包直写流程。

仓库中的 `build_arm.sh` 仍保留给 POSIX 高级/实验构建（AC48、第四窗等）；普通用户优先使用上面的 Python 一键命令。

### 1. 从官方原厂固件生成干净的 fast-read base

openfugaku 的 `xp4_fast_sd_card` 示例会校验官方 DAT 身份，输出**纯原厂 2.12** + fast SD read 的 `ffboot.bin` / `ffinit.bin`：

```sh
git clone https://github.com/openfugaku/openfugaku-tools
cd openfugaku-tools
cargo run -p fujimod-recovery --example xp4_fast_sd_card -- \
  xt4-212 /path/to/FWUP0024.DAT /tmp/xt4-stock-fast
cd /Users/ceres/IdeaProjects/fuji-xt4-face
```

预期输出：`/tmp/xt4-stock-fast/ffboot.bin` 与 `ffinit.bin`。该 base 是纯原厂内容，**不含** `xt4-212-patcher` 的额外胶片模拟/Nostalgic Neg./REALA ACE 等改动。

随后直接运行一键构建（会自动识别为纯原厂 stock 模式）：

```sh
python3 tools/build_firmware.py --base-dir /tmp/xt4-stock-fast
```

输出为 `artifacts/xt4-ai-menu/`；若想使用其它 profile，加 `--profile`。纯原厂 stock 模式的离线验证记录见 [docs/xt4/evidence/official-stock-base-20270102.txt](docs/xt4/evidence/official-stock-base-20270102.txt)。

### 2. 分步构建本项目的模块（POSIX）

```sh
GFX_AF3_FULL=1 GFX_HOTSWAP=1 OUT=/tmp/xt4-hs-build sh build_arm.sh
```

`GFX_AF3_FULL=1` 启用安全 FULL AF/眼增强；`GFX_HOTSWAP=1` 同时构建 A/B 热更新控制器、无线日志和页差分路径。输出包括 `af3-log.elf`、`logger.elf`、`eye_flow_model_log.elf`、`eye_window36.elf`、`lut.elf`、`hotswap.elf`、`HOTSWAP.BIN`。

### 3. 分步组装修改后的 `ffboot.bin` / `ffinit.bin`

```sh
python3 tools/build_xt4_image.py \
  --ffboot /tmp/xt4-stock-fast/ffboot.bin \
  --ffinit /tmp/xt4-stock-fast/ffinit.bin \
  --elf /tmp/xt4-hs-build/af3-log.elf \
  --logger-elf /tmp/xt4-hs-build/logger.elf \
  --eye-flow-elf /tmp/xt4-hs-build/eye_flow_model_log.elf \
  --eye-window36-elf /tmp/xt4-hs-build/eye_window36.elf \
  --lut-elf /tmp/xt4-hs-build/lut.elf \
  --hotswap-elf /tmp/xt4-hs-build/hotswap.elf \
  --hotswap-container /tmp/xt4-hs-build/HOTSWAP.BIN \
  --output /tmp/xt4-firmware
```

输出目录必须尚不存在。成功会得到修改后的 `/tmp/xt4-firmware/ffboot.bin`、`ffinit.bin`、`HOTSWAP.BIN`、`build-report.json`、`rollback.json`；构建器会自动更新 `ffinit` 中期望的新 `ffboot` CRC32，并校验所有模块/钩子地址。**注意：这条纯原厂路线产出的是 stock base 的修改版，不含额外胶片模拟；功能上包含 AF/眼、LUT 菜单、日志、A/B 热换和页差分。**

### 4. 生成与当前 v17 相同功能组合的包（推荐发布配置）

当前 v17 的 base 来自 [Kailujiang/X-T4-SDboot v1.0](https://github.com/Kailujiang/X-T4-SDboot) 的 `X-T4-2.12-SDboot.zip`：它的 `ffboot.bin` 是 **xt4-212-patcher 改版**，带 `REALA ACE` / `NOSTALGIC Neg.` 等附加改动；它不是纯原厂。第三方 base 不在本仓库内，需自行下载并遵守其许可。

1. 从上游 [Kailujiang/X-T4-SDboot Releases](https://github.com/Kailujiang/X-T4-SDboot/releases) 下载 `X-T4-2.12-SDboot.zip` 并解压，例如 `/tmp/xt4-sdboot/normal/`（原始 `ffboot.bin` SHA-256 `9d1ef1e85e0f48a8e3dbf05e85a906ea81816462f7c6bb23a199419d85203163`）。这里的 Release 指上游 base，本仓库不提供预构建固件包。
2. 当前 v17 使用 fast `ffinit`。把上一步 openfugaku 生成的 fast `ffinit.bin` 对齐到 X-T4-SDboot base 的期望 CRC（只改 `0x4788` 的 4 字节，fast-read 代码不动）：

   ```sh
   python3 tools/retarget_fast_ffinit.py \
     --ffinit /tmp/xt4-stock-fast/ffinit.bin \
     --ffboot /tmp/xt4-sdboot/normal/ffboot.bin \
     --output /tmp/xt4-fast-xt212/ffinit.bin
   ```

   如果不需要 fast-read，也可以直接用 X-T4-SDboot 自带的 `normal/ffinit.bin`（启动约 65 秒），跳过此步。
3. 用第 2 节的命令构建模块，再运行 `build_xt4_image.py`，把 `--ffboot` 改为 `/tmp/xt4-sdboot/normal/ffboot.bin`，把 `--ffinit` 改为 `/tmp/xt4-fast-xt212/ffinit.bin`（或 normal 组合自带的 `ffinit.bin`）。`build_xt4_image.py` 会再次把最终修改后 ffboot 的 CRC 写入 `ffinit`。

当前 v17 预构建包对应的输入组合是：

```text
ffboot 输入: X-T4-SDboot v1.0 normal/ffboot.bin (9d1ef1e8…03163)
ffinit 输入: openfugaku xp4_fast_sd_card 输出 (02893d17…8c454)
             retarget 到 xt4-212 base 后为 373ea60d…bfa7（用作 base ffinit）
最终输出:    ffboot SHA-256 88c96fe2…43622b
             ffinit SHA-256 2e0c8f3c…49ba5a
生成标记:    0x00111601
```

> 说明：X-T4-SDboot 的 base 是由 `XT4-research/xt4-212-patcher` 对官方 2.12 固件改版后生成的；本项目只负责在其上叠加 AF/眼、LUT、日志和远程更新模块。要严格从原厂 DAT 出发且不引入第三方改版 base，请用第 1–3 节的纯原厂路线；要完整复现当前 v17 的附加胶片模拟，则需使用第 4 节的第三方 base。

### 5. 验证与回归

```sh
/tmp/xt4-venv/bin/python tools/test_hotswap_sdota.py --hotswap-elf /tmp/xt4-hs-build/hotswap.elf
/tmp/xt4-venv/bin/python tools/test_hotswap_protocol.py \
  --ffboot /tmp/xt4-firmware/ffboot.bin \
  --ffinit /tmp/xt4-firmware/ffinit.bin \
  --container /tmp/xt4-firmware/HOTSWAP.BIN
/tmp/xt4-venv/bin/python tools/verify_hotswap.py \
  --ffboot /tmp/xt4-firmware/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build/hotswap.elf \
  --container /tmp/xt4-firmware/HOTSWAP.BIN \
  --lut-elf /tmp/xt4-hs-build/lut.elf
```

`test_hotswap_sdota.py` 覆盖相机端写卡状态机及页差分成功/base 不匹配 `status=9`；`test_hotswap_protocol.py` 覆盖服务端 `cmd=4` 差分载荷、进度帧、最终状态、旧整包写卡与 `ffinit`/`ffboot` 校验。模拟器回归（`test_hotswap_emulator.py`、`test_lut_menu_emulator.py`）需要本机安装 FujiMod 模拟器；v17 已通过 `active_slot=1`、`commits=1`、真实 LUT 扫描/在线重载/OFF/DISPLAY/STILLS 路由。完整构建与老版本细节见 [README-XT4.md](README-XT4.md)。

---

## 四、当前 v17 状态与边界

- **已验证**
  - X-T4 2.12 真机冷启动（Fn1 + 后拨轮）运行 v17；启动日志 `0xBD a=0x00111601`。
  - 新布局 ABI 2 A/B 模块热换：`B6/B7/B8/B4`，提交后继续 926 条 AF 事件。
  - 无线日志拉取与 v16→v17 页差分：6 页/24,728 字节，`status=0`，卡 `verifyVolume` 退出码 0，大写目录项和 v17 哈希正确。
  - 安全 FULL AF/眼、胶片模拟菜单新增 `REALA ACE` / `NOSTALGIC Neg.`（当前 v17 的 xt4-212 base）。
- **仍待手动确认/未实现**
  - v17 的 LUT 菜单三行显示与实际取景/静帧出图建议人工确认；热更新与 `LUT.CUB` 同时长时间使用仍待验证。
  - **免按键激活未实现**：原厂关机/唤醒请求会回到原厂固件；远程更新后仍需 Fn1 + 后拨轮冷启动。
  - 原厂“开启增强对焦”菜单开关和 AFC 平移缩放抽搐修复尚未完成；A/C 分类阈值 `-48` 已有可选 AC48 候选（模拟器验证、默认不启用，待真机 A/B），见 [AF-AC48-THRESHOLDS.md](docs/xt4/AF-AC48-THRESHOLDS.md)。
  - **禁止使用** `firmware/experiments/` 的旧诊断探针、`--stage-blob` 暂存接收器、L2/MMIO 诊断 payload 和 `HOTSWAP.*DIAG*.BIN`；它们仅离线验证，真机可能卡死。不要使用 `GFX_AF3_EXPERIMENTAL_FOURTH=1` 的主动第四窗。

---

## 五、恢复与故障排查

- **黑屏/卡死/异常重启**：关闭电源 → 拔电池 → 拔 SD 卡 → 不插卡正常开机，确认原厂恢复；再检查卡和电池。
- **`fsck_exfat` 报 `Invalid file name in /` / bitmap 需修复**：这是小写目录项触发原厂 FileX 的 NameHash 缺陷。执行 `diskutil repairVolume`，然后按第一节用**大写** `FFBOOT.BIN` / `FFINIT.BIN` 重新写入完整 base；不要只覆盖旧小写文件。
- **按 Fn1 + 后拨轮无法进入修改版**：确认卡在 1 号槽、文件为大写、文件系统 OK、哈希正确、电池充足；确认按住了 Fn1 与后拨轮再上电。普通开机本来就是原厂。
- **页差分 `status=9`**：差分包 base 与卡上当前版本不匹配，该页未写入。重新从当前 base 生成差分包；不要反复重试错误差分。
- **卡插到 Mac 时**：先 `diskutil verifyVolume`，再核对哈希；操作前安全推出。

---

## 六、构建与文件说明

- 跨平台一键构建：[tools/build_firmware.py](tools/build_firmware.py)（推荐；Python 3 + LLVM clang/lld）。
- 主 POSIX 构建脚本：[build_arm.sh](build_arm.sh)，镜像组装：[tools/build_xt4_image.py](tools/build_xt4_image.py)，A/B 容器：[tools/build_hotswap.py](tools/build_hotswap.py)。
- 服务端：[tools/hotswap_server.py](tools/hotswap_server.py)；页差分生成：[tools/make_sdota_delta.py](tools/make_sdota_delta.py)；fast ffinit base 对齐：[tools/retarget_fast_ffinit.py](tools/retarget_fast_ffinit.py)。
- 开发与硬件证据：[README-XT4.md](README-XT4.md)、[HOTSWAP.md](docs/xt4/HOTSWAP.md)、[SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md)、[SD-LUT-MENU-PROTOTYPE.md](docs/xt4/SD-LUT-MENU-PROTOTYPE.md)、[KEYLESS-UPDATE.md](docs/xt4/KEYLESS-UPDATE.md)。
- 真机证据目录：[docs/xt4/evidence/](docs/xt4/evidence/)；当前 v17 差分证据：[sd-delta-v16-v17-20261230.txt](docs/xt4/evidence/sd-delta-v16-v17-20261230.txt)；此前损坏历史与根因更正：[sd-ota-card-corruption-20261230.txt](docs/xt4/evidence/sd-ota-card-corruption-20261230.txt)。

---

## 七、许可与来源

本项目代码沿用上游 **GPL-2.0-only**（见 [LICENSE](LICENSE) 与 [UPSTREAM.md](UPSTREAM.md)）。仓库不附带原厂或第三方固件镜像；构建需自备合法取得的官方 2.12 `FWUP0024.DAT`。当前 v17 的 base 来自第三方的 X-T4-SDboot / xt4-212-patcher，对外发布含该 base 的固件前请自行核对各上游仓库的许可/授权与再分发条件（`xt4-212-patcher` 未声明许可证，`X-T4-SDboot` 为 MIT）。

参考与致谢：

- [xlxsui/fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face)（GPL-2.0）——AF/眼增强基础。
- [xlxsui/gfx100s-firmware](https://github.com/xlxsui/gfx100s-firmware)（GPL-2.0）——SD 日志器、AF 钩子和热更新参考。
- [openfugaku/openfugaku-tools](https://github.com/openfugaku/openfugaku-tools)（GPL-2.0）——从官方 `FWUP0024.DAT` 生成 fast-read base 的 `xp4_fast_sd_card` 示例。
- [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)（MIT）——X-T4 2.12 SD 启动 base（基于 xt4-212 改版）。
- [XT4-research/xt4-212-patcher](https://github.com/XT4-research/xt4-212-patcher)（未声明许可证，仅参考）——官方 2.12 固件的额外胶片模拟/画幅/F-Log2 补丁。
- [kevin-hoomes/GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)（GPL-2.0-only）——SD 卡 LUT 加载与菜单参考。
- [joker08267/gfx100s-autonomous-ai-af](https://github.com/joker08267/gfx100s-autonomous-ai-af)（GPL-2.0-only）——纯整型 INT8 FaceHeadDet-V4 / EyeHead-V4 推理、SMLAD 内核、权重、追踪状态机与 X-T4 AI AF 移植来源。
