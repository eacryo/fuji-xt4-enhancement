# X-T4 Phase 2a：LT1..LT64 文件夹 + `A:\LUT.CFG` 选择

> 状态（2026-12-30）：构建、ELF/钩子校验和 FujiMod X-T4 2.12
> application-start 模拟器回归全部通过。**真机冷启动验证尚未完成**；
> 当前阶段仍只使用 SD 冷启动（Fn1 + 后拨轮），不写机内闪存。

## 为什么改

Phase 1 固定读卡根目录 `A:\LUT.CUB`，只要文件存在就把自定义表暴露给所有走
直接 LUT 拷贝路径的胶片模拟，包括 STD。这与 GFX100S-3000LUT 的行为不同：
参考项目把 LUT 放在 SD 卡的 `LT1..LT64` 文件夹中，由相机自己的
`CUSTOM 3D LUT` 开关和 `LUT FOLDER` / `LUT FILE` 菜单选择，普通胶片模拟保持
自己的 LUT。

X-T4 2.12 固件里没有 `CUSTOM 3D LUT` / `LUT FOLDER` / `LUT FILE` 字符串和菜单
行（已有 Phase 0 结论）。因此 Phase 2a 先实现**不依赖机内新菜单的卡上选择层**：

- 保留 GFX100S-3000LUT 的卡目录布局和 `.CUB` 规则；
- 用卡根目录一个文本文件 `A:\LUT.CFG` 代替菜单选择；
- 没有配置、配置为 `OFF`、配置无效或 LUT 读取失败时，所有 LUT 钩子透传原厂，
  STD 等原厂胶片模拟保持原样；
- 仍在自定义表 ready 后接入原厂 LUT 查询路径（实时取景 + 照片）；这一版没有
  新增相机菜单，因此还不是完整的 GFX100S-3000LUT 机内 UI。

旧的卡根目录 `A:\LUT.CUB` 不再读取。当前 SD 卡的旧测试文件已移到
`LT1\BW.CUB`，避免继续自动覆盖 STD。

## 卡上格式

```text
卡槽 1 根目录
  ffinit.bin
  ffboot.bin
  LUT.CFG
  LT1\
    BW.CUB
    PORTRA.CUB
  LT2\
    CINE1.CUB
  LT64\
    LAST.CUB
```

`A:\LUT.CFG` 只读第一行，格式是以下之一：

```text
LT1\BW.CUB
LT2\CINE1.CUB
OFF
```

也可以用空文件或删除 `LUT.CFG` 来关闭。要求：

- 文件夹必须是 `LT1`..`LT64`，不要写成 `LT01`、`LUTS` 或小写；
- 文件必须在对应 `LTn` 文件夹第一层，扩展名为 `.CUB`（大小写均可；
  `.CUBE` 需改成 `.CUB`）；
- 文件名 ASCII，最长 47 个字符（含 `.CUB`），不能以 `.` 开头，不能包含路径分隔符；
- 文件内容仍是 16..65 点 3D LUT，unit domain，最大 8 MiB。

## 实现位置

- `firmware/native_lut.c`：
  - 低优先级 `lut-read` 任务（TID 202，优先级 13）先同步读取
    `A:\LUT.CFG`（64 字节缓冲，单次 open/read/close，持有共享卡锁）；
  - 解析第一行，构造 `A:\LTn\NAME.CUB` 后进入原有流式 `.cube` 解析/重采样；
  - 只有解析成功才置 `g_lut_ready`，否则所有 7 个 LUT 钩子调用原厂实现。
- 读卡改用 X-T4 stock 同步 FileX 包装：open `0x0127A55C`、read
  `0x0127A6C4`（从包装函数调用点确认参数为 `handle, len, buf`，返回字节数）、
  close `0x0127A658`。`0x0127A6C4` 是本次在 stock 同步包装区反汇编定位的读函数，
  不在 Phase 1 的已验证地址表内；模拟器已执行验证，真机仍待确认。
- 共享卡锁仍在 `0x00897F78`；close 失败/丢卡会 poison 锁。被 poison 后 LUT 和
  日志模块都不再打开新文件，直到重启。
- 链接布局：`.text` 仍从 `0x00896000`，本次实际使用 `0x1EAE` 字节
  （上限 `0x1F58`）；`.modulemeta` 移到 `0x00897F58`，`.zerobss` 在
  `0x00897F68`，卡锁 `0x00897F78`，guard 仍为 `0x00897F80..0x00897FCC`。
  所有区域均位于 base ffboot 原为零的间隙内，构建器检查无重叠。

## 模拟器验证

命令示例：

```sh
/tmp/xt4-venv/bin/python tools/test_lut_emulator.py \
  --ffboot /tmp/xt4-hs-image-phase2/ffboot.bin \
  --lut-elf /tmp/xt4-hs-build-phase2/lut.elf \
  --work /tmp/xt4-lut-emu-phase2
```

结果（均为 FujiMod X-T4 2.12 application-start，14 guest 秒）：

| 场景 | 结果 |
|---|---|
| `LUT.CFG = LT1\LUT.CUB`，17³ warm | PASS；`READY=1`，`BYTES=132735`，`PARSE_RC=0`，count/ptr/param/custom hooks 命中，view 1 目标缓冲等于自定义表 |
| 无 `LUT.CFG` | PASS；`READY=0`，`PARSE_RC=-41`，`HITS_CUSTOM=0` |
| 只有旧根目录 `LUT.CUB`，无配置 | PASS；`READY=0`，`HITS_CUSTOM=0`（旧路径不再生效） |
| `LUT.CFG = OFF` | PASS；`READY=0`，`PARSE_RC=-41` |
| `LUT.CFG = LT65\LUT.CUB` | PASS；`READY=0`，`PARSE_RC=-1` |
| 非法尺寸 / 语法错误 | PASS；不发布表，只读一次，错误码为 -2 / -3 |
| 科学计数法 16³ identity | PASS；4096 个节点逐项匹配 |
| 真实 `luts/BW.CUB`（970,388 字节，33³） | PASS；`BYTES=970388`，1846 个灰阶值，view 1 目标缓冲等于表 |
| `test_hotswap_emulator.py` 同一新镜像 | PASS；Slot B 提交、未破坏 Slot A |

证据汇总见 `evidence/sd-lut-phase2a-emulator-20261230.txt`。

> 后续状态（2026-12-30）：本文记录 Phase 2a 的 `LUT.CFG` 选择方案，作为历史实现保留。
> 机内菜单已经接入真实目录扫描和共享状态实时装载，`LUT.CFG` 不再读取；
> 当前实现与模拟器验证见 [机内 LUT 菜单与实时装载](SD-LUT-MENU-PROTOTYPE.md)。

## 仍需完成

1. 真机冷启动确认 Phase 2a（配置开启/关闭两种模式）和实际画面；
2. 移植 GFX100S-3000LUT 的机内菜单：`CUSTOM 3D LUT`、`LUT FOLDER`、
   `LUT FILE`。**2026-12-30 已在模拟器中跑通三行菜单的显示和选择状态**
   （见 [机内菜单原型](SD-LUT-MENU-PROTOTYPE.md)），但仍缺真实目录扫描和与
   LUT 装载器的联动，且尚未部署到真机；
3. 菜单可用后，把 `LUT.CFG` 的解析结果改成菜单状态的持久化/初始化值，
   并支持菜单中的 `STILLS + DISPLAY` / `DISPLAY ONLY` / `OFF` 选择；
4. 改进/避免大文件 SD_OTA：2026-12-30 尝试用 SD_OTA 写新 ffboot 时连接中断，
   卡上 `ffboot.bin` 丢失，已从备份恢复旧对；在 SD_OTA 流程加固前，整包更新
   优先使用读卡器直接复制并做 SHA-256 校验。
