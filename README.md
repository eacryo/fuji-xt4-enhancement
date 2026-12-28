# X-T4 对焦增强固件（基于 fuji-xp4-face）

本项目基于 [fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face) 的 XP4 人脸/人眼识别与搜索优化，面向富士 X-T4 2.12 增强人脸/人眼对焦，最终目标是产出可通过 SD 卡冷启动使用的固件包（不写机内闪存）。

> **当前状态：实验性、模拟器验证阶段。** 无日志/日志版已在 FujiMod 的 X-T4 2.12 模拟器应用启动路径运行到拍摄界面，日志任务与虚拟 SD 写卡已实际执行；完整 ROM SD 冷启动、AF 搜索调度和真机仍未验证。还没有可直接使用的固件包；请不要把中间产物刷入相机或放进相机。

## 进度

- **M1 已完成（离线）**：X-T4 2.12 地址映射与模块适配；ARM 模块构建通过；ELF 地址检查与 Unicorn 几何模拟通过。见 [README-XT4.md](README-XT4.md)。
- **M2 进行中（模拟器验证）**：已实现 X-T4 SD 镜像构建器、10 个 AF/眼搜索 trampoline、8 个必需直接 `BL` 和 1 个眼工作窗补丁；Unicorn 钩子包装器自检通过。模拟器发现并修正了 BSS 落点冲突：AF/日志大块 BSS 移到 ffboot 之外的未占用 RAM，由模块初始化时显式清零；眼 BSS 留在镜像内空闲区。无日志版已运行到拍摄界面并确认 AF 初始化状态在 40 秒内保持；可选日志版已确认任务创建和虚拟 SD 文件写入。完整 ROM SD 冷启动、AF 搜索调度、眼排序模型与 X-T4 检测参数标定尚未完成。见 [docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md) 和 [docs/xt4/evidence/m2-emulator.txt](docs/xt4/evidence/m2-emulator.txt)。

## 快速入口

- [README-XT4.md](README-XT4.md)：移植改动、构建命令、当前验证结果
- [docs/xt4/EMULATOR.md](docs/xt4/EMULATOR.md)：FujiMod X-T4 2.12 模拟器复现步骤与限制
- [docs/xt4/M2-FINDINGS.md](docs/xt4/M2-FINDINGS.md)：SD 启动镜像格式、钩子层分析、下一步
- [docs/xt4/PORTING-CHECKLIST.md](docs/xt4/PORTING-CHECKLIST.md)：地址/钩子/数据映射清单
- [docs/xt4/mappings.json](docs/xt4/mappings.json)：机器可读映射
- [docs/xt4/evidence/](docs/xt4/evidence/)：离线验证证据

## 常用命令

```sh
sh build_arm.sh
sh tools/run_checks.sh
python3 tools/build_xt4_image.py --help
python3 tools/patch_ffboot.py --help
```

需要 ARM LLVM 工具链（`clang --target=armv7-none-eabi` 与 `ld.lld`）；`run_checks.sh` 的检查步骤另需 Python 的 `capstone` 与 `unicorn`。镜像构建需要用户自行提供 X-T4-SDboot v1.0 格式的 `ffinit.bin`/`ffboot.bin`，仓库不附带固件二进制；当前产物仍为实验性，不能放进相机。

## 许可

本项目沿用上游的 **GPL-2.0-only** 许可，详见 [LICENSE](LICENSE) 与 [UPSTREAM.md](UPSTREAM.md)。不同来源文件的许可情况见下方致谢。

## 致谢与参考

- [xlxsui/fuji-xp4-face](https://github.com/xlxsui/fuji-xp4-face)（GPL-2.0）——本项目的基础：构建人脸/人眼识别增强。
- [xlxsui/gfx100s-firmware](https://github.com/xlxsui/gfx100s-firmware)（GPL-2.0）——GFX100S 的 AF 钩子注入、SD 冷启动打包与诊断日志参考；`native_sd_diagnostic.c/.h` 的移植来源。
- [Kailujiang/X-T4-SDboot](https://github.com/Kailujiang/X-T4-SDboot)（MIT）——X-T4 SD 冷启动 `ffinit.bin`/`ffboot.bin` 布局参考。
- [XT4-research/xt4-212-patcher](https://github.com/XT4-research/xt4-212-patcher)（未声明许可证；仅作参考，未复制代码）——X-T4 2.12 固件容器与校验和相关公开研究。
- [nice-winter/fuji-xt4-firmware-reverse](https://github.com/nice-winter/fuji-xt4-firmware-reverse)（未声明许可证；仅作参考）——X-T4 固件结构与逆向笔记。
- [openfugaku/openfugaku-tools](https://github.com/openfugaku/openfugaku-tools)（GPL-2.0，原 FujiMod）——XP4 SD 启动/恢复框架与工具链参考。
- [XT4-research/XT4-research](https://github.com/XT4-research/XT4-research)（未声明许可证；仅作参考）——固件研究方法与证据边界参考。
