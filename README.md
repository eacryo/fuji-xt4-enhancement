# X-T4 对焦增强固件（基于 fuji-xp4-face）

本项目基于 [fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face) 的 XP4 人脸/人眼识别与搜索优化，面向富士 X-T4 2.12 增强人脸/人眼对焦。固件通过 SD 卡冷启动加载到 RAM，**不写机内闪存**，每次重启都从原厂固件启动。

> **当前状态（2026-12-29）**
>
> - 已在真实 X-T4 2.12 上多次通过 SD 卡冷启动成功（Fn1 + 后拨轮），没有刷写机内闪存。
> - 真机已验证：AF/眼搜索钩子实际运行、日志原子写卡、内部请求 ID、眼排序模型日志、空候选补救会触发。
> - 全量 v2（X-T4 本地第四窗状态）在真机上测试时，第 26 个 AF accept 后卡死；v2 包已移除。
> - 当前测试包为**安全版**（`xt4-2.12-af-full-log-safe-experimental`）：AF 逻辑恢复到真机验证过的 v1，保留 X-T4 原厂 100Hz tick 时间戳、眼模型 accept=7000、空候选补救和日志。第四窗本地状态/`0xA9` 不再启用。
> - 尚未接入：A/C 分类表门槛调整；原厂菜单里的“开启增强对焦”运行时开关。

## 已实现能力

- **AF 三窗补搜与输入策略**：190 主链、三窗局部搜索、trust/recovery、AF 区域几何和坐标回映。
- **眼搜索增强**：快速重采样、36 窗缺眼补搜、缺眼重试；当前测试包嵌入 GFX100S 眼排序模型（12 棵树，`accept=7000`，`margin=0`）。
- **空候选补救**：候选池为空时从原厂原始候选里补一个满足余量的种子，日志事件 `0xA8`。
- **第四窗**：当前安全版使用真机验证过的 v1 行为，第四窗钩子存在（用于空候选补救），但 v1 真机日志中没有出现 `0xA5–0xA7`，不能视为第四窗已工作。v2 的 X-T4 本地第四窗状态已证实会在真机卡死，暂不启用。
- **日志默认带真实时间戳**：日志器使用 X-T4 原厂 `0x0127EC30` 100Hz tick，日志头为 `AFD5`，`time_lo/time_hi` 为 64 位 tick（1 tick = 10ms，秒数 = tick / 100）。测试包默认带日志。
- **日志事件**：`0xA0/0xA2/0xA1` 为 AF accept/prepare/complete（内部请求 ID 配对），`0xA3` 初始化，`0xA4` 取消，`0xA8` 空候选补救，`0xA5–0xA7` 第四窗（当前安全版真机未出现），`0xAA/0xAB` 眼模型评估/改选。

## 真机测试证据

全量 v1 包在真机上产生的日志（`AF000001-5.LOG` 拍屏幕、`AF000001-6.LOG` 拍真人）：

- 屏幕日志：8,020 次完成、SDK 命中 3,795 次（47.3%），最长连续命中 653 次；`0xA8` 5 次。
- 真人日志：2,055 次完成、SDK 命中 1,210 次（58.9%），最长连续命中 738 次；`0xA8` 2 次。
- v1 的 `0xA5/0xA6/0xA7` 均为 0：当时第四窗读取 GFX100S 高地址，在 X-T4 上无效。
- 用户体感：v1 拍屏幕的成功率远好于前几版；拍真人已经和原厂一样准确。

全量 v2 在真机上测试时产生 `AF000001-0722.LOG`：初始化正常，完成 25 个请求后最后一条为请求 26 的 accept（`local=0, index=3`），随后相机卡死、镜头无法驱动。最可能原因是 v2 的本地第四窗 epoch 让 `try_fourth` 第一次真正执行，进入内部眼搜索调用后卡住；日志停在 accept 26 也可能是 16 条事件批次边界、后续事件未刷盘。v2 包已从 `artifacts/` 移除，不应再使用。

失败的恢复方式：先拔电池，再拔 SD 卡，正常开机即可回到原厂。不要把这套实验固件刷入机内闪存。

## 当前测试包

本地构建产物（`artifacts/` 被 `.gitignore` 忽略，不随仓库提交）：

- 当前安全版：`artifacts/xt4-2.12-af-full-log-safe-experimental/` 及同名 `.zip`
  - `ffboot.bin` SHA-256：`f072ada20e71d1cf932a4d9fdac55bcf0cd54fa5c2cb6f64e108531fbfcb765a`
  - `ffinit.bin` SHA-256：`7fc136706ed5297925ba7fa464356b1a0695334541f0ff375b1b8b18c9f8fd49`
  - ZIP SHA-256：`87b9d4dd9b7cdb6892c56eac2aea0bd2807cf5ba0438964f8093f38db4273d57`
- 上一版全量 v1（真机已测）：`artifacts/xt4-2.12-af-full-log-experimental/`
- 已移除：全量 v2（`xt4-2.12-af-full-log-v2-experimental`，真机卡死）。
- 其他基线包：默认无日志版、旧日志版、眼模型 accept=7987/7000 测试包。

## 构建与检查

```sh
sh tools/run_checks.sh                  # 默认 AF/眼模块 + logger 检查
GFX_AF3_FULL=1 OUT=/tmp/xt4-full sh build_arm.sh   # 全量安全版：v1 AF 逻辑 + 空候选补救 + tick 日志
python3 tools/build_xt4_image.py --help
```

需要 ARM LLVM 工具链（`clang --target=armv7-none-eabi` 与 `ld.lld`）；`run_checks.sh` 的检查需要 Python 的 `capstone` 和 `unicorn`。镜像构建需要自备 X-T4-SDboot v1.0 格式的 `ffinit.bin`/`ffboot.bin`，仓库不附带厂商固件二进制。当前测试包的具体镜像构建参数和哈希见对应包的 `README.txt`。

## 快速入口

- [README-XT4.md](README-XT4.md)：当前状态、真机结果、日志事件、构建细节
- [docs/xt4/PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md)：地址/钩子/数据映射清单
- [docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)：SD 启动镜像格式与钩子层分析
- [docs/xt4/EMULATOR.md](docs/xt4/EMULATOR.md)：FujiMod X-T4 2.12 模拟器复现步骤
- [docs/xt4/evidence/](docs/xt4/evidence/)：离线验证证据

## 下一步

1. 用安全版在真机上确认恢复稳定，并取回屏幕、真人各一份带时间戳的日志。
2. 单独排查 v2 第四窗卡死：先加强制 flush/更细事件确认是否卡在 `try_fourth` 内部，再决定是否修复或移除第四窗。
3. 接入 A/C 分类表门槛调整：先定位 X-T4 运行期分类表副本/地址；上游目前只有离线 Rust 模型 `--profile ac48`，不能直接使用 GFX 地址。
4. 评估原厂菜单“开启增强对焦”开关：需要设置注册表、菜单资源、运行时旁路三层工作；[openfugaku-tools](https://github.com/openfugaku/openfugaku-tools) 的 X100V 65:24 研究可作为蓝本，其模拟器已经能用 X-T4 调试键名自动打开/导航原厂菜单，可用于后续菜单 UI 的截图验证；它仍不是现成开关。
5. 继续做同场景 A/B、各 AF 模式、长时间稳定性、误检和写卡故障验证。

## 许可与致谢

本项目沿用上游的 **GPL-2.0-only** 许可，详见 [LICENSE](LICENSE) 与 [UPSTREAM.md](UPSTREAM.md)。

- [xlxsui/fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face)（GPL-2.0）——人脸/人眼识别与搜索增强基础。
- [xlxsui/gfx100s-firmware](https://github.com/xlxsui/gfx100s-firmware)（GPL-2.0）——GFX100S AF 钩子、SD 冷启动打包和诊断日志参考。
- [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)（MIT）——X-T4 SD 冷启动 `ffinit.bin`/`ffboot.bin` 布局参考。
- [XT4-research/xt4-212-patcher](https://github.com/XT4-research/xt4-212-patcher)（未声明许可证，仅参考）——X-T4 2.12 固件容器与校验和相关研究。
- [nice-winter/fuji-xt4-firmware-reverse](https://github.com/nice-winter/fuji-xt4-firmware-reverse)（未声明许可证，仅参考）——X-T4 固件结构与逆向笔记。
- [openfugaku/openfugaku-tools](https://github.com/openfugaku/openfugaku-tools)（GPL-2.0）——XP4 模拟器、控制模型、SD 启动/恢复工具链参考。
- [XT4-research/XT4-research](https://github.com/XT4-research/XT4-research)（未声明许可证，仅参考）——固件研究方法与证据边界参考。
