# X-T4 对焦增强固件（基于 fuji-xp4-face）

本项目基于 [fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face) 的 XP4 人脸/人眼识别与搜索优化，面向富士 X-T4 2.12 增强人脸/人眼对焦。固件通过 SD 卡冷启动加载到 RAM，**不写机内闪存**，每次重启都从原厂固件启动。

> **当前状态（2026-12-29）**
>
> - **A/B RAM 热更新已实现并在 X-T4 2.12 真机验证通过**（官方 stock 2.12 fast base 构建）：固定跳转表 `0x0089D000`、控制器 `0x0089D800`；Slot A 为现有固定地址 AF/眼模块，Slot B 重定位到 `0x04510000`（128 KiB 槽）；`HOTSWAP.BIN`（XTH1）包含两个槽和 dispatch 表。真机日志确认 L1 页表清 XN（`B6`：`0x04516c16 → 0x04516c06`）、Slot B 探针返回 `0x5A`（`B7/B8`）、提交 Slot B（`B4`），提交后继续记录 14,267 条 AF 事件未再卡死，`HS000001.TXT` 显示 `slot=1`。关键修复：清 XN 后必须对修改的 L1 页表项做 D-Cache clean；只清 XN 而不做 D-Cache clean 的版本仍会在 B4 后立即卡死。详见 [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md) 与 [真机证据](docs/xt4/evidence/hotswap-success-20261229.txt)。
> - **网络传输与无线日志拉取已真机验证**（官方 stock 2.12 fast base 构建）：相机仅在卡根目录存在 `A:\HS_NET.TXT` 时，通过原厂 Wi-Fi/KASAGO 每约 2 秒轮询电脑 TCP 服务（“无线TETHER拍摄固定”连接模式、2.4 GHz AP；不自行初始化射频）；无 `HS_NET.TXT` 时退回 `A:\HOTSWAP.BIN`。`tools/hotswap_server.py` 默认 **DISARMED**，`touch /tmp/xt4-hotswap.arm` 或回车下发一次容器，`touch /tmp/xt4-hotswap.log` 或输入 `log` 拉取一次当前 AF 日志。真机拉取样例保存于 `artifacts/xt4-wifi-logs/AF000001-20261229-222717.LOG`（162,304 字节，CRC-32 `0xbd4c78e7`）。
> - **最新构建已重定基到 xt4-212-patcher base**，包含该 base 提供的 REALA ACE / NOSTALGIC Neg. 等胶片模拟；构建、`verify_hotswap.py` 离线校验、模拟器热更新回归和 `run_checks.sh` 均通过。**该重定基镜像的真机复测尚未进行**；现有热更新/无线拉日志真机证据来自官方 stock 2.12 fast base 构建。新包使用 fast `ffinit`（fast-read 程序），xt4-212 base + fast `ffinit` 的混合组合仍需真机验证。
> - **安全 FULL AF/眼增强（P0）**：保留原厂眼结果调用与空候选补救，不编译主动第四窗和 5 个 GFX100S 高地址；AFC 平移时的画面缩放抽搐根因尚未证实，安全包不是抽搐修复版。
> - **SD 卡 LUT（Phase 1 原型）**：独立 `lut.elf` 自动读取 `A:\LUT.CUB`，已在模拟器验证读卡/解析/原厂查询取表，**真机未验证**；A/C 分类表门槛调整与原厂菜单“开启增强对焦”开关尚未接入。

## 快速开始（当前推荐：A/B 热更新实验包）

1. 备份 SD 卡；卡根目录放 `artifacts/xt4-2.12-hotswap-experimental/` 中的 `ffboot.bin`、`ffinit.bin`，以及 `HS_NET.TXT`（内容为电脑的局域网 `IP:端口`，例如 `192.168.0.101:18765`；可从 `HS_NET.TXT.example` 复制修改）。`LUT.CUB` 可选（包内附带，当前测试卡未放，可自行拷入恢复）。
2. 相机用原厂功能连接 **2.4 GHz** Wi-Fi（X-T4 的 BCM43438 只支持 802.11 b/g/n），连接模式选择“**无线TETHER拍摄固定**”。
3. 电脑运行服务端（`--container` 指向后续要更新的 `HOTSWAP.BIN`；服务端每次请求都会重新读取该文件，后续重建只需覆盖它，不必重启服务）：

   ```sh
   python3 tools/hotswap_server.py \
     --container artifacts/xt4-2.12-hotswap-experimental/HOTSWAP.BIN \
     --port 18765
   ```

   默认 **DISARMED**：相机轮询但不会收到容器。按回车或执行 `touch /tmp/xt4-hotswap.arm` 显式下发一次；输入 `log` 或执行 `touch /tmp/xt4-hotswap.log` 请求上传当前 AF 日志一次。日志默认保存到 `artifacts/xt4-wifi-logs/`。
4. 相机冷启动：关机状态下按住 **Fn1 + 后拨轮**开机。热更新成功后卡根目录生成 `HSxxxxxx.TXT`（`slot=1` 表示已切到 Slot B）。进入 TETHER/遥控界面后 AF 钩子可能不执行；更新后可退出 TETHER 回到普通拍摄，热换后的代码仍在 RAM 中。
5. 热更新只存在于 RAM；重启或重新冷启动后回到 SD 卡 `ffboot.bin` 的版本。

> **安全边界**：网络协议为明文 TCP，XTH1/TCP 仅 CRC32 完整性校验，无认证/加密；仅限可信局域网和自己控制的服务器。失败恢复：先拔电池，再拔 SD 卡，不插卡正常开机即可回到原厂；不要把这套实验固件刷入机内闪存。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

- **当前推荐：`artifacts/xt4-2.12-hotswap-experimental/`**（xt4-212 base + fast `ffinit` + 安全 FULL AF/眼 + 日志 + LUT + 热更新/无线拉日志）：
  - `ffboot.bin` SHA-256：`f97071f968a35f95da65871e93c9e50336940422bce1e84bbb2be810e902dd77`
  - `ffinit.bin` SHA-256：`efc53e4aba0db311ec03dfe49fbfba20f04873b128a136b8733173bb7abe8e49`
  - `HOTSWAP.BIN` SHA-256：`bd4da9b8bce863111550a8718c16ca14cfdb8151b3009893692cfaa1b0a4d108`
  - 构建/离线校验/模拟器回归通过；重定基镜像的真机复测待做。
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
```

需要 ARM LLVM 工具链（`clang --target=armv7-none-eabi`、`ld.lld`）和 Python 的 `capstone`/`unicorn`；仓库不附带厂商固件二进制，镜像构建需自备 X-T4-SDboot 兼容 base。当前 xt4-212 重定基镜像的完整重建命令见 README-XT4.md。

## 快速入口

- [README-XT4.md](README-XT4.md)：详细状态、验证边界、硬件结果、构建与用法
- [docs/xt4/HOTSWAP.md](docs/xt4/HOTSWAP.md)：A/B 热更新布局、XTH1 容器、TCP 协议、诊断与风险
- [docs/xt4/SD-BOOT-SPEED.md](docs/xt4/SD-BOOT-SPEED.md)：SD 冷启动与 fast-read 分析
- [docs/xt4/SD-LUT-PHASE1.md](docs/xt4/SD-LUT-PHASE1.md)：SD 卡 LUT 原型
- [docs/xt4/evidence/](docs/xt4/evidence/)：离线与真机验证证据
- [docs/xt4/EMULATOR.md](docs/xt4/EMULATOR.md)：FujiMod X-T4 2.12 模拟器复现
- [docs/xt4/PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md)、[docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)：地址/钩子/镜像格式分析

## 下一步

1. 真机复测 xt4-212 重定基包（冷启动、热更新、AF/眼稳定性和无线日志拉取），并测量 fast `ffinit` 的实际启动耗时；单独验证热更新与 `LUT.CUB` 同时使用。
2. 继续验证长时间/反复热更新、退出 TETHER 模式后拍摄、断线重连和坏容器拒绝；保持明文网络仅用于可信局域网。
3. 处理 AFC 平移时的画面缩放抽搐：先补切窗原因日志，做同场景 A/B，不要直接沿用未证实的场景重捕归因；同时修复独立审查遗留的 HIGH/MEDIUM。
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
- [eacryo/oh-my-tab](https://github.com/eacryo/oh-my-tab)（MIT）——独立 Codex 审查流程（`tools/agent-review.sh`，任务级会话、模型/推理强度配置、逐轮归档）参考。
