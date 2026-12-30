# X-T4 对焦增强固件（基于 fuji-xp4-face）

本项目基于 [fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face) 的 XP4 人脸/人眼识别与搜索优化，面向富士 X-T4 2.12 增强人脸/人眼对焦。固件通过 SD 卡冷启动加载到 RAM，**不写机内闪存**，每次重启都从原厂固件启动。

> **当前使用约定（2026-12-30）：本阶段只使用 SD 卡冷启动，即关机后按住 Fn1 + 后拨轮开机。**
>
> 卡上 base 实际文件名必须是 **`FFBOOT.BIN` / `FFINIT.BIN` 大写**。`FFBOOT.BIN`/`FFINIT.BIN` 更新（包括页差分或旧整包 SD_OTA 写卡成功之后）仍必须用 **Fn1 + 后拨轮**冷启动加载。整包固件的免按键自动激活**没有实现**；不要期待自动重启进入修改版，也不要使用“关机后普通开机/按键唤醒”的替代流程。
>
> **机内 LUT 菜单与实时装载（2026-12-30，模拟器验证 + v17 真机冷启动）**：IMAGE QUALITY 菜单在 FILM SIMULATION 后新增 `CUSTOM 3D LUT`（OFF / DISPLAY ONLY / STILLS + DISPLAY）、`LUT FOLDER`（LT1..LT64）、`LUT FILE`（真实枚举当前文件夹里的 `.CUB`，按名字排序，最多 64 个）。菜单状态通过共享 RAM 实时驱动 `native_lut.c`：切换模式/文件夹/文件后无需重启即加载或卸载；`OFF` 保持原厂，`DISPLAY ONLY` 只影响取景/显示，`STILLS + DISPLAY` 同时影响静帧照片。默认 OFF，不覆盖原厂胶片模拟；`A:\LUT.CFG` 已不再读取。新镜像已通过真实目录扫描、实时重载、三种模式取景/静帧路由、LUT 解析边界、钩子验证和 A/B 热换回归；当前 v17 已真机冷启动成功，**菜单三行显示和实际出图的手动确认仍建议补做**。详见 [机内 LUT 菜单与实时装载](docs/xt4/SD-LUT-MENU-PROTOTYPE.md) 和 [模拟器证据](docs/xt4/evidence/sd-lut-menu-live-emulator-20261230.txt)。
>
> **SD_OTA 根因已定位，远程更新改用 4 KiB 页差分（2026-12-30，真机验证）**：根因是原厂 FileX 在可写关闭时重算 exFAT `NameHash` 没有把文件名转大写；卡上由 Mac 创建的小写 `ffboot.bin` 目录项因此被写成非法项，`fsck_exfat` 报 `Invalid file name in /` 并删除它。大写 `AF*.LOG` 一直健康，`mode 3 ('s')` 则会截断旧文件。修复为：卡根目录实际使用大写 **`FFBOOT.BIN` / `FFINIT.BIN`**、固件路径同样大写、差分写用 mode 2 并逐页校验旧/新 CRC 与回读。**v16→v17 只发送 24,728 字节（6 页），`status=0`，冷启动日志确认 v17 标记 `0x00111601`，卡 `verifyVolume` OK、大写目录项和两个哈希全部正确。** 整包 70.5 MB SD_OTA（cmd=3）不再推荐；推荐页差分（cmd=4），详见 [SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md) 和 [真机证据](docs/xt4/evidence/sd-delta-v16-v17-20261230.txt)。
>
> 除当前已验证的 A/B 模块热换、无线日志拉取和常规 Fn1 + 后拨轮启动外，仓库中的 `firmware/experiments/`、`tools/hotswap_server.py --stage-blob`、XT4P/XT4R 暂存接收器、L2/MMIO 诊断探针和其余 `HOTSWAP.*DIAG*.BIN` 都是**仅离线验证或历史实验代码，禁止在真机上执行**；这些代码可能让热更任务或相机卡死。服务端保持 DISARMED，不自动下发。远程更新推荐 `cmd=4` 页差分；旧的整包 `cmd=3` 仅保留作历史验证。

> **当前状态（2026-12-29）**
>
> - **A/B RAM 热更新已实现并在 X-T4 2.12 真机验证通过**：固定跳转表 `0x0089B000..0x0089B7FF`、控制器 `.text` 从 `0x0089C008` 开始（代码槽上限 `0x3FF8`）；控制器元数据/guard 在 `0x0089B800..0x0089B82F`，日志器 guard 仍在 `0x0089C000..0x0089C007`；Slot A 为现有固定地址 AF/眼模块，Slot B 重定位到 `0x04510000`（128 KiB 槽）；`HOTSWAP.BIN`（XTH1）包含两个槽和 dispatch 表，当前 Slot B 有 3 个段（含 `0x0452FF00` 探针段）。真机日志确认 L1 页表清 XN（`B6`：`0x04516c16 → 0x04516c06`）、Slot B 探针返回 `0x5A`（`B7/B8`）、提交 Slot B（`B4`）；最早官方 stock 2.12 fast base 构建提交后记录 14,267 条 AF 事件，2026-12-30 的 xt4-212 / ABI 2 构建提交后继续记录 926 条 AF 事件，`HS000001.TXT` 显示 `slot=1`。关键修复：清 XN 后必须对修改的 L1 页表项做 D-Cache clean；只清 XN 而不做 D-Cache clean 的版本仍会在 B4 后立即卡死。**新布局（含探针段）及 ABI 2 容器已于 2026-12-30 真机验证通过。** 详见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)、[2026-12-29 真机证据](docs/xt4/evidence/hotswap-success-20261229.txt) 与 [2026-12-30 ABI 2 证据](docs/xt4/evidence/hotswap-abi2-success-20261230.txt)。
> - **网络传输与无线日志拉取已真机验证**（官方 stock 2.12 fast base 构建）：相机仅在卡根目录存在 `A:\HS_NET.TXT` 时，通过原厂 Wi-Fi/KASAGO 每约 2 秒轮询电脑 TCP 服务（“无线TETHER拍摄固定”连接模式、2.4 GHz AP；不自行初始化射频）；无 `HS_NET.TXT` 时退回 `A:\HOTSWAP.BIN`。`tools/hotswap_server.py` 默认 **DISARMED**，`touch /tmp/xt4-hotswap.arm` 或回车下发一次容器，`touch /tmp/xt4-hotswap.log` 或输入 `log` 拉取一次当前 AF 日志。真机拉取样例保存于 `artifacts/xt4-wifi-logs/AF000001-20261229-222717.LOG`（162,304 字节，CRC-32 `0xbd4c78e7`）。
> - **页差分远程更新 base（v16→v17，真机验证通过）**：服务端 `touch /tmp/xt4-hotswap.delta`（或输入 `delta`/`patch`）触发一次 `cmd=4`；相机逐页校验旧页 CRC，用 mode 2 seek/写新页、close 前 seek 回原 EOF，再用独立 mode 0 句柄回读校验，结果记日志 `0xB9` 并回传状态。**只发送 24,728 字节、6 页；`status=0`；冷启动 v17 日志 `0xBD a=0x00111601`；卡 `verifyVolume` 退出码 0，大写 `FFBOOT.BIN`/`FFINIT.BIN` 哈希正确。** 写后相机仍运行旧 RAM 镜像，必须关机再按 Fn1 + 后拨轮冷启动才加载新 base。**已实验原厂关机/唤醒请求（0x020EC798，request 0x86）会回到原厂固件，不能免按键激活；整包免按键仍需 RAM 重新引导，尚未实现。** 在线 A/B HOTSWAP 仍只替换注入的 AF/眼模块（约 45 KB XTH1）；胶片模拟/菜单等 base 变更要走页差分 + 冷启动（或读卡器替换），不是在线整机热换。页差分非原子、无自动回滚；写入中断可能留下混合页，需用读卡器恢复完整 base。旧整包 SD_OTA（`cmd=3`，70.5 MB）仅保留历史验证，不再推荐。
> - **最新构建已重定基到 xt4-212-patcher base**，包含该 base 提供的 REALA ACE / NOSTALGIC Neg. 等胶片模拟；新包已用新布局重新构建（含页差分），`verify_hotswap.py` 与 `test_hotswap_emulator.py` 热更新回归均通过（`active_slot=1`、`commits=1`、探针/XN 检查），并已真机冷启动运行（xt4-212 base + fast `ffinit` 混合），新布局 ABI 2 A/B 热换已通过真机验证，v16→v17 页差分更新与冷启动现已通过真机验证。**2026-12-30 真机胶片模拟菜单已确认出现 REALA ACE / NOSTALGIC Neg.（替换黑白 / SEPIA 槽位）。** LUT 与热更新同时使用仍待真机验证。
> - **安全 FULL AF/眼增强（P0）**：保留原厂眼结果调用与空候选补救，不编译主动第四窗和 5 个 GFX100S 高地址；AFC 平移时的画面缩放抽搐根因尚未证实，安全包不是抽搐修复版。
> - **SD 卡 LUT（Phase 1 原型）**：独立 `lut.elf` 自动读取 `A:\LUT.CUB`，已在模拟器验证读卡/解析/原厂查询取表，**真机未验证**；A/C 分类表门槛调整与原厂菜单“开启增强对焦”开关尚未接入。

## 快速开始（当前推荐：A/B 热更新 + v17 页差分实验包）

1. 备份 SD 卡；卡根目录放 `artifacts/xt4-2.12-hotswap-experimental/` 中的 v17 镜像，**卡上的实际文件名必须是大写 `FFBOOT.BIN`、`FFINIT.BIN`**（不是小写；这是避免原厂 FileX NameHash bug 的关键），以及 `HOTSWAP.BIN`、`HS_NET.TXT`（内容为电脑的局域网 `IP:端口`，例如 `192.168.0.101:18765`；可从 `HS_NET.TXT.example` 复制修改）。`LUT.CUB` 可选；实际多文件使用 `LT1/`、`LT2/` 等子目录。
2. 相机用原厂功能连接 **2.4 GHz** Wi-Fi（X-T4 的 BCM43438 只支持 802.11 b/g/n），连接模式选择“**无线TETHER拍摄固定**”。
3. 电脑运行服务端（`--container` 指向后续要更新的 `HOTSWAP.BIN`；服务端每次请求都会重新读取该文件，后续重建只需覆盖它，不必重启服务）：

   ```sh
   python3 tools/hotswap_server.py \
     --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
     --port 18765
   ```

   默认 **DISARMED**：相机轮询但不会收到容器。按回车或执行 `touch /tmp/xt4-hotswap.arm` 显式下发一次；输入 `log` 或执行 `touch /tmp/xt4-hotswap.log` 请求上传当前 AF 日志一次。日志默认保存到 `artifacts/xt4-wifi-logs/`。
   页差分由同一服务端提供：`--delta-file` 指向要发送的差分包（默认 `/tmp/xt4-sdota-delta.bin`），`--delta-trigger-file` 默认 `/tmp/xt4-hotswap.delta`。执行 `touch /tmp/xt4-hotswap.delta` 或输入 `delta`/`patch` 触发一次；服务端逐页打印相机进度并等待最终状态。差分包可用 `tools/make_sdota_delta.py` 生成，base 必须匹配卡上当前版本。旧的整包 SD_OTA（`cmd=3`，`touch /tmp/xt4-hotswap.sdota`，约 70.5 MB）不再推荐。协议细节见 [docs/xt4/SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md) 和 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)。
4. 相机冷启动：关机状态下按住 **Fn1 + 后拨轮**开机。热更新成功后卡根目录生成 `HSxxxxxx.TXT`（`slot=1` 表示已切到 Slot B）。进入 TETHER/遥控界面后 AF 钩子可能不执行；更新后可退出 TETHER 回到普通拍摄，热换后的代码仍在 RAM 中。
5. 在线 A/B 热更新只存在于 RAM；重启或重新冷启动后回到 SD 卡 `FFBOOT.BIN` 的版本。若用页差分更新 base，成功后相机仍运行旧 RAM 镜像；必须关机后重新按 **Fn1 + 后拨轮** 冷启动才会加载新 `FFBOOT.BIN`/`FFINIT.BIN`。整包变更不能用在线 5 秒 A/B 热换代替（在线热换只替换 AF/眼模块，约 45 KB XTH1）。当前卡已运行 v17，v16→v17 差分包保存在 artifacts 包内，可用于回放/对照。

> **安全边界**：网络协议为明文 TCP，XTH1/TCP、页差分和 SD_OTA 都仅 CRC32 完整性校验，无认证/加密；仅限可信局域网和自己控制的服务器。在线 A/B 热换只改 RAM；页差分只改 SD 卡上的 `FFBOOT.BIN`/`FFINIT.BIN` 中发生变化的 4 KiB 页，不写 NOR/机内闪存。每页写前校验旧页、写后回读，但整个多页更新仍非原子事务、无自动回滚；写入中断可能留下混合页。失败时不要重启相机继续写，关机后把卡插到 Mac 检查 `diskutil verifyVolume`，并用读卡器恢复完整的已验证 base/target。若固件导致无法启动：关闭电源、拔电池、拔 SD 卡，不插卡正常开机回到原厂；不要把这套实验固件刷入机内闪存。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

- **当前推荐：`artifacts/xt4-2.12-hotswap-experimental/`**（v17：xt4-212 base + fast `ffinit` + 安全 FULL AF/眼 + 日志 + LUT 菜单 + 热更新/无线拉日志 + 页差分）：
  - `ffboot.bin` SHA-256：`88c96fe26c182018364b7f7dc0675e1fce313fc52c707694412707e68243622b`
  - `ffinit.bin` SHA-256：`2e0c8f3c8dc19652eb8540ae6d4fe972729d808a1c17ab4ecac053404349ba5a`
  - `HOTSWAP.BIN` SHA-256：`b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd`
  - `sdota-delta.bin`（v16→v17，6 页/24,728 字节）SHA-256：`702faf7756824b3373c66c28b69ec6af412f6af2d98869ca446fb8ae73d3a7cd`
  - 验证状态：v17 已真机冷启动运行，启动标记 `0x00111601`；v16→v17 页差分返回 `status=0`，卡 `verifyVolume` OK、大写文件名与哈希正确；A/B ABI 2 热换此前已真机通过。`verify_xt4_hooks.py`、`verify_hotswap.py`、`test_hotswap_sdota.py`（含 delta 成功/base 不匹配）和 `test_hotswap_protocol.py`（含 cmd=4）均通过。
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

python3 tools/test_hotswap_sdota.py --hotswap-elf /tmp/xt4-hs-build/hotswap.elf  # 相机端写卡与页差分状态机（Unicorn）
python3 tools/test_hotswap_protocol.py                                          # 电脑端 v2/v1 协议（本地回环）
```

需要 ARM LLVM 工具链（`clang --target=armv7-none-eabi`、`ld.lld`）和 Python 的 `capstone`/`unicorn`/`pyelftools`；仓库不附带厂商固件二进制，镜像构建需自备 X-T4-SDboot 兼容 base。当前 xt4-212 重定基镜像的完整重建命令见 README-XT4.md。

## 快速入口

- [README-XT4.md](README-XT4.md)：详细状态、验证边界、硬件结果、构建与用法
- [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)：A/B 热更新布局、XTH1 容器、TCP 协议、诊断与风险
- [docs/xt4/SD-OTA-AND-DELTA.md](docs/xt4/SD-OTA-AND-DELTA.md)：exFAT NameHash 根因、4 KiB 页差分协议与 v16→v17 真机验证
- [docs/xt4/KEYLESS-UPDATE.md](docs/xt4/KEYLESS-UPDATE.md)：整包免按键激活研究现状（关机/唤醒返回原厂，RAM 重载尚未实现）
- [docs/xt4/SD-BOOT-SPEED.md](docs/xt4/SD-BOOT-SPEED.md)：SD 冷启动与 fast-read 分析
- [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)：SD 卡 LUT 原型
- [docs/xt4/evidence/](docs/xt4/evidence/)：离线与真机验证证据
- [docs/xt4/EMULATOR.md](docs/xt4/EMULATOR.md)：FujiMod X-T4 2.12 模拟器复现
- [docs/xt4/PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md)、[docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)：地址/钩子/镜像格式分析

## 下一步

1. 继续真机验证 v17 的 AF/眼长时间稳定性、反复 A/B 热更新、LUT 菜单三行显示与实际出图；测量 fast `ffinit` 的实际启动耗时，单独验证热更新与 LUT 同时使用。页差分 v16→v17（status 0、冷启动标记、文件系统健康）和新布局 ABI 2 热换已在 2026-12-30 通过。
2. 继续验证页差分的失败路径：错误 base（status 9）、网络中断、CRC 不符、断电后的恢复流程，以及从 Mac 重新写入大写 base；保持明文网络仅用于可信局域网。不要再做无必要的整包 SD_OTA。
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
