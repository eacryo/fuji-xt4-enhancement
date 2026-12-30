# X-T4 对焦增强固件（基于 fuji-xp4-face）

本项目基于 [fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face) 的 XP4 人脸/人眼识别与搜索优化，面向富士 X-T4 2.12 增强人脸/人眼对焦。固件通过 SD 卡冷启动加载到 RAM，**不写机内闪存**，每次重启都从原厂固件启动。

> **当前使用约定（2026-12-30）：本阶段只使用 SD 卡冷启动，即关机后按住 Fn1 + 后拨轮开机。**
>
> `ffboot.bin`/`ffinit.bin` 更新（包括无线 SD_OTA 写卡成功之后）仍必须用 **Fn1 + 后拨轮**冷启动加载。整包固件的免按键自动激活**没有实现**；不要期待自动重启进入修改版，也不要使用“关机后普通开机/按键唤醒”的替代流程。
>
> **LUT Phase 2a（2026-12-30）**：已废弃固定读取根目录 `A:\LUT.CUB` 的 Phase 1 行为。现在卡根目录的 `A:\LUT.CFG` 用一行 `LT1\NAME.CUB`..`LT64\NAME.CUB`（或 `OFF`/缺失）选择 LUT；`LTn` 文件夹和 `.CUB` 规则按 [GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)。**没有配置/OFF 时原厂胶片模拟不被改写；配置有效时才会把自定义表接入原厂 LUT 查询路径。** 旧的根目录 `LUT.CUB` 已被移到 `LT1\BW.CUB`，不再自动生效。该版本已在 FujiMod X-T4 模拟器验证，**真机冷启动验证待确认**。详见 [Phase 2a 说明](docs/xt4/SD-LUT-PHASE2A.md)。**注意：X-T4 原厂没有 `CUSTOM 3D LUT`、`LUT FOLDER`、`LUT FILE` 菜单，因此当前是配置文件选择，不是完整的 GFX100S-3000LUT 机内菜单。**
>
> **机内 LUT 菜单原型（2026-12-30，模拟器验证）**：已在 FujiMod X-T4 application-start 模拟器的 IMAGE QUALITY 菜单中新增 `CUSTOM 3D LUT`、`LUT FOLDER`、`LUT FILE` 三行，并验证能显示选项列表和切换状态；`CUSTOM 3D LUT` 可在 OFF / DISPLAY ONLY / STILLS + DISPLAY 间切换，`LUT FOLDER` 可选 LT1..LT64，`LUT FILE` 原型目前是占位列表（尚未枚举 SD 卡）。该镜像已直接写入当前 SD 卡（`ffboot` SHA-256 `73143783…1c4c`），**真机冷启动验证待做**；菜单状态还未接到 LUT 装载器，当前卡上 `LUT.CFG=OFF`，所以这版只先验证机内菜单界面。详见 [机内菜单原型](docs/xt4/SD-LUT-MENU-PROTOTYPE.md) 和 [模拟器证据](docs/xt4/evidence/sd-lut-menu-emulator-20261230.txt)。
>
> **SD_OTA 两次中断已定位（2026-12-30）**：两次远程写 `ffboot.bin` 都在同一阶段 `Broken pipe`，卡上 `ffboot.bin` 丢失、旧 `FFINIT.BIN` 保留；对比确认控制器代码与之前成功时逐字节相同，`diskutil verifyVolume` 发现 SD 卡 **exFAT active bitmap 损坏（退出码 203）**。已运行 `diskutil repairVolume` 修复并复查为 OK，随后从备份恢复并用读卡器写入最终镜像。另在 `native_hotswap.c` 补上 SD_OTA 接收缓冲的 D-Cache clean/invalidate 和长写卡期间的线程让出；修复后的远程 SD_OTA 尚未再次真机验证。未写机内闪存。详见 [SD_OTA 卡损坏证据](docs/xt4/evidence/sd-ota-card-corruption-20261230.txt)。
>
> 除当前已验证的 A/B 模块热换、无线日志拉取和常规 Fn1 + 后拨轮启动外，仓库中的 `firmware/experiments/`、`tools/hotswap_server.py --stage-blob`、XT4P/XT4R 暂存接收器、L2/MMIO 诊断探针和其余 `HOTSWAP.*DIAG*.BIN` 都是**仅离线验证或历史实验代码，禁止在真机上执行**；这些代码可能让热更任务或相机卡死。SD_OTA 的远程大文件写卡在本次中断后也暂不用于整包更新。服务端保持 DISARMED，不自动下发。

> **当前状态（2026-12-29）**
>
> - **A/B RAM 热更新已实现并在 X-T4 2.12 真机验证通过**：固定跳转表 `0x0089B000..0x0089B7FF`、控制器 `.text` 从 `0x0089C008` 开始（代码槽上限 `0x3FF8`）；控制器元数据/guard 在 `0x0089B800..0x0089B82F`，日志器 guard 仍在 `0x0089C000..0x0089C007`；Slot A 为现有固定地址 AF/眼模块，Slot B 重定位到 `0x04510000`（128 KiB 槽）；`HOTSWAP.BIN`（XTH1）包含两个槽和 dispatch 表，当前 Slot B 有 3 个段（含 `0x0452FF00` 探针段）。真机日志确认 L1 页表清 XN（`B6`：`0x04516c16 → 0x04516c06`）、Slot B 探针返回 `0x5A`（`B7/B8`）、提交 Slot B（`B4`）；最早官方 stock 2.12 fast base 构建提交后记录 14,267 条 AF 事件，2026-12-30 的 xt4-212 / ABI 2 构建提交后继续记录 926 条 AF 事件，`HS000001.TXT` 显示 `slot=1`。关键修复：清 XN 后必须对修改的 L1 页表项做 D-Cache clean；只清 XN 而不做 D-Cache clean 的版本仍会在 B4 后立即卡死。**新布局（含探针段）及 ABI 2 容器已于 2026-12-30 真机验证通过。** 详见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)、[2026-12-29 真机证据](docs/xt4/evidence/hotswap-success-20261229.txt) 与 [2026-12-30 ABI 2 证据](docs/xt4/evidence/hotswap-abi2-success-20261230.txt)。
> - **网络传输与无线日志拉取已真机验证**（官方 stock 2.12 fast base 构建）：相机仅在卡根目录存在 `A:\HS_NET.TXT` 时，通过原厂 Wi-Fi/KASAGO 每约 2 秒轮询电脑 TCP 服务（“无线TETHER拍摄固定”连接模式、2.4 GHz AP；不自行初始化射频）；无 `HS_NET.TXT` 时退回 `A:\HOTSWAP.BIN`。`tools/hotswap_server.py` 默认 **DISARMED**，`touch /tmp/xt4-hotswap.arm` 或回车下发一次容器，`touch /tmp/xt4-hotswap.log` 或输入 `log` 拉取一次当前 AF 日志。真机拉取样例保存于 `artifacts/xt4-wifi-logs/AF000001-20261229-222717.LOG`（162,304 字节，CRC-32 `0xbd4c78e7`）。
> - **SD_OTA（无线写整包 base + 冷启动）已实现并在相机端真机验证写卡**：服务端 `touch /tmp/xt4-hotswap.sdota`（或交互输入 `sdota`/`ota`/`base`）触发一次 `cmd=3`；相机把 `ffboot.bin`/`ffinit.bin` 通过同步 FileX 原地写到卡根目录 `A:\ffboot.bin`、`A:\ffinit.bin`，按 4 KiB 分块接收并校验 CRC，写卡结果记事件 `0xB9`；服务端等待相机回传 4 字节状态并打印结果。**2026-12-30 真机成功：写入 70,504,448 字节 `ffboot.bin` + 43,112 字节 `ffinit.bin`，服务端收到 `status=0 (OK)`，日志记录 `0xB9 a=0`。** 写卡后相机仍运行旧 RAM 镜像，必须断电后重新 SD 冷启动（Fn1 + 后拨轮）才加载新 base。**已实验原厂关机/唤醒请求（0x020EC798，request 0x86）：相机断电/重启后回到原厂固件，不能用于免按键激活；整包免按键仍需 RAM 重新引导，尚未实现。** 在线 A/B HOTSWAP 仍只替换注入的 AF/眼模块（约 45 KB XTH1）；胶片模拟/菜单等整包 base 变更要用 SD_OTA + 冷启动，不是在线整机热换。写入为原地覆盖、无原子重命名/回滚，传输约 70.5 MB + 43 KB，写卡期间必须保持稳定供电；失败时不要重启，重试 SD_OTA 或把卡插回 Mac 恢复。
> - **最新构建已重定基到 xt4-212-patcher base**，包含该 base 提供的 REALA ACE / NOSTALGIC Neg. 等胶片模拟；新包已用新布局重新构建（含 SD_OTA），`verify_hotswap.py` 与 `test_hotswap_emulator.py` 热更新回归均通过（`active_slot=1`、`commits=1`、探针/XN 检查），并已真机冷启动运行（xt4-212 base + fast `ffinit` 混合），新布局 ABI 2 A/B 热换和 SD_OTA 写卡均通过真机验证。**2026-12-30 真机胶片模拟菜单已确认出现 REALA ACE / NOSTALGIC Neg.（替换黑白 / SEPIA 槽位）。** LUT 与热更新同时使用仍待真机验证。
> - **安全 FULL AF/眼增强（P0）**：保留原厂眼结果调用与空候选补救，不编译主动第四窗和 5 个 GFX100S 高地址；AFC 平移时的画面缩放抽搐根因尚未证实，安全包不是抽搐修复版。
> - **SD 卡 LUT（Phase 1 原型）**：独立 `lut.elf` 自动读取 `A:\LUT.CUB`，已在模拟器验证读卡/解析/原厂查询取表，**真机未验证**；A/C 分类表门槛调整与原厂菜单“开启增强对焦”开关尚未接入。

## 快速开始（当前推荐：A/B 热更新 + SD_OTA 实验包）

1. 备份 SD 卡；卡根目录放 `artifacts/xt4-2.12-hotswap-experimental/` 中的 `ffboot.bin`、`ffinit.bin`，以及 `HS_NET.TXT`（内容为电脑的局域网 `IP:端口`，例如 `192.168.0.101:18765`；可从 `HS_NET.TXT.example` 复制修改）。`LUT.CUB` 可选（包内附带，当前测试卡未放，可自行拷入恢复）。
2. 相机用原厂功能连接 **2.4 GHz** Wi-Fi（X-T4 的 BCM43438 只支持 802.11 b/g/n），连接模式选择“**无线TETHER拍摄固定**”。
3. 电脑运行服务端（`--container` 指向后续要更新的 `HOTSWAP.BIN`；服务端每次请求都会重新读取该文件，后续重建只需覆盖它，不必重启服务）：

   ```sh
   python3 tools/hotswap_server.py \
     --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
     --port 18765
   ```

   默认 **DISARMED**：相机轮询但不会收到容器。按回车或执行 `touch /tmp/xt4-hotswap.arm` 显式下发一次；输入 `log` 或执行 `touch /tmp/xt4-hotswap.log` 请求上传当前 AF 日志一次。日志默认保存到 `artifacts/xt4-wifi-logs/`。
   SD_OTA 也由同一服务端提供：默认 `--sdota-ffboot`/`--sdota-ffinit` 指向本包 `ffboot.bin`/`ffinit.bin`，默认触发文件 `/tmp/xt4-hotswap.sdota`（可用 `--sdota-ffboot`/`--sdota-ffinit`/`--sdota-trigger-file` 覆盖）。执行 `touch /tmp/xt4-hotswap.sdota` 或输入 `sdota`/`ota`/`base` 触发一次；服务端会校验 ffinit 头与 ffboot 匹配后发送，并等待 4 字节状态后打印结果。协议细节见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。
4. 相机冷启动：关机状态下按住 **Fn1 + 后拨轮**开机。热更新成功后卡根目录生成 `HSxxxxxx.TXT`（`slot=1` 表示已切到 Slot B）。进入 TETHER/遥控界面后 AF 钩子可能不执行；更新后可退出 TETHER 回到普通拍摄，热换后的代码仍在 RAM 中。
5. 在线 A/B 热更新只存在于 RAM；重启或重新冷启动后回到 SD 卡 `ffboot.bin` 的版本。若使用 SD_OTA 更新整包 base，成功后相机仍运行旧 RAM 镜像；必须关机后重新按 **Fn1 + 后拨轮** 冷启动才会加载卡上的新 `ffboot.bin`/`ffinit.bin`。整包变更不能用在线 5 秒 A/B 热换代替（在线热换只替换 AF/眼模块，约 45 KB XTH1）。

> **安全边界**：网络协议为明文 TCP，XTH1/TCP 与 SD_OTA 都仅 CRC32 完整性校验，无认证/加密；仅限可信局域网和自己控制的服务器。在线 A/B 热换只改 RAM；SD_OTA 只写 SD 卡上的 `ffboot.bin`/`ffinit.bin`，不写 NOR/机内闪存，约 70.5 MB + 43 KB，写卡期间必须保持稳定供电，不要关机/拔卡/断网。SD_OTA 为原地覆盖，无原子重命名或回滚；失败时不要重启，先在仍运行旧镜像时重试 SD_OTA，或把卡插到 Mac 恢复 `ffboot.bin`/`ffinit.bin`。若固件导致无法启动：关闭电源、拔电池、拔 SD 卡，不插卡正常开机回到原厂；不要把这套实验固件刷入机内闪存。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

- **当前推荐：`artifacts/xt4-2.12-hotswap-experimental/`**（xt4-212 base + fast `ffinit` + 安全 FULL AF/眼 + 日志 + LUT + 热更新/无线拉日志 + SD_OTA）：
  - `ffboot.bin` SHA-256：`210a3d7cc9b3293507b0340205f73de26adb11407c678a9c211c30917162162b`
  - `ffinit.bin` SHA-256：`d34bf55bd845804e30444367e6b91a1e70733625c9cb6cf0af7ab546018845d0`
  - `HOTSWAP.BIN` SHA-256：`b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd`
  - 构建、`verify_hotswap.py`、`test_hotswap_emulator.py` 热更新回归（`active_slot=1`、`commits=1`、探针/XN 检查）通过；SD_OTA 服务端协议已本地模拟通过（Python 相机客户端收到元数据 + 70.5 MB `ffboot.bin` + `ffinit.bin`，回传 status 0，服务端打印 OK）。相机侧 SD_OTA、新布局和该重定基镜像的真机复测待做。
- 旧的 P0 安全包 `artifacts/xt4-2.12-af-full-log-safe-p0-experimental/` 仍保留作纯安全 FULL 对照，不含热更新/LUT/无线拉日志。
- 其余历史实验包（fastboot、LUT Phase 1）及其哈希、验证边界见 [README-XT4.md](README-XT4.md)；旧 v1/v2 等包已清理。

## 构建与检查

```sh
sh tools/run_checks.sh                                             # 默认 AF/眼/logger 检查
GFX_AF3_FULL=1 GFX_HOTSWAP=1 OUT=/tmp/xt4-hs-build sh build_arm.sh # 安全 FULL + 热更新模块

python3 tools/verify_hotswap.py \
  --ffboot artifacts/xt4-2.12-hotswap-experimental/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build/hotswap.elf \
  --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
  --lut-elf /tmp/xt4-hs-build/lut.elf

python3 tools/test_hotswap_sdota.py --hotswap-elf /tmp/xt4-hs-build/hotswap.elf  # 相机端写卡状态机（Unicorn）
python3 tools/test_hotswap_protocol.py                                          # 电脑端 v2/v1 协议（本地回环）
```

需要 ARM LLVM 工具链（`clang --target=armv7-none-eabi`、`ld.lld`）和 Python 的 `capstone`/`unicorn`/`pyelftools`；仓库不附带厂商固件二进制，镜像构建需自备 X-T4-SDboot 兼容 base。当前 xt4-212 重定基镜像的完整重建命令见 README-XT4.md。

## 快速入口

- [README-XT4.md](README-XT4.md)：详细状态、验证边界、硬件结果、构建与用法
- [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)：A/B 热更新布局、XTH1 容器、SD_OTA（无线写整包 base）、TCP 协议、诊断与风险
- [docs/xt4/KEYLESS-UPDATE.md](docs/xt4/KEYLESS-UPDATE.md)：整包免按键激活研究现状（关机/唤醒返回原厂，RAM 重载尚未实现）
- [docs/xt4/SD-BOOT-SPEED.md](docs/xt4/SD-BOOT-SPEED.md)：SD 冷启动与 fast-read 分析
- [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)：SD 卡 LUT 原型
- [docs/xt4/evidence/](docs/xt4/evidence/)：离线与真机验证证据
- [docs/xt4/EMULATOR.md](docs/xt4/EMULATOR.md)：FujiMod X-T4 2.12 模拟器复现
- [docs/xt4/PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md)、[docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)：地址/钩子/镜像格式分析

## 下一步

1. 继续真机验证 xt4-212 重定基包的 AF/眼长时间稳定性与反复热更新；覆盖 SD_OTA 的失败路径（CRC 不符、断电/断网、失败后重试/Mac 恢复），并测量 fast `ffinit` 的实际启动耗时；单独验证热更新与 `LUT.CUB` 同时使用。成功写卡（status 0 / `B9 a=0`）、写入后冷启动加载新 base 和新布局 ABI 2 A/B 热换已在 2026-12-30 通过。
2. 继续验证长时间/反复热更新、退出 TETHER 模式后拍摄、断线重连和坏容器拒绝，以及 SD_OTA 的写入耗时、失败后不重启可重试、从 Mac 恢复卡文件；保持明文网络仅用于可信局域网。
3. 处理 AFC 平移时的画面缩放抽搐：先补切窗原因日志，做同场景 A/B，不要直接沿用未证实的场景重捕归因；同时处理已知的待修问题。
4. 接入 A/C 分类表门槛调整；评估原厂菜单“开启增强对焦”运行时开关。
5. 第四窗不再默认启用（v2 本地第四窗真机卡死）；如要恢复，需单独定位卡点后再验证。

## 许可与致谢

本项目沿用上游的 **GPL-2.0-only** 许可，详见 [LICENSE](LICENSE) 与 [UPSTREAM.md](UPSTREAM.md)。

- [xlxsui/fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face)（GPL-2.0）——人脸/人眼识别与搜索增强基础。
- [xlxsui/gfx100s-firmware](https://github.com/xlxsui/gfx100s-firmware)（GPL-2.0）——GFX100S AF 钩子、SD 冷启动打包和诊断日志参考。
- [kevin-hoomes/GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT)（GPL-2.0-only）——SD 卡 LUT 加载、流式 `.cube` 解析/重采样、`LT1..LT64` 目录规则和 LUT 硬件路由参考；本项目的 `firmware/native_lut.c` 由其 `pro_card_load.c`/`pro_hw_lut_rawconv.c` 移植并改为 X-T4 地址。
- [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)（MIT）——X-T4 SD 冷启动 `ffinit.bin`/`ffboot.bin` 布局参考。
- [XT4-research/xt4-212-patcher](https://github.com/XT4-research/xt4-212-patcher)（未声明许可证，仅参考）——X-T4 2.12 固件容器与校验和相关研究。
- [nice-winter/fuji-xt4-firmware-reverse](https://github.com/nice-winter/fuji-xt4-firmware-reverse)（未声明许可证，仅参考）——X-T4 固件结构与逆向笔记。
- [openfugaku/openfugaku-tools](https://github.com/openfugaku/openfugaku-tools)（GPL-2.0）——XP4 模拟器、控制模型、SD 启动/恢复工具链参考。
- [XT4-research/XT4-research](https://github.com/XT4-research/XT4-research)（未声明许可证，仅参考）——固件研究方法与证据边界参考。
