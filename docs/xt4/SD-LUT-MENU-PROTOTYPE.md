# X-T4 机内 LUT 菜单原型（仅模拟器）

> 状态（2026-12-30）：**已在 FujiMod X-T4 2.12 application-start 模拟器中跑通**
> 菜单显示和选择状态机；**已用读卡器写入当前 SD 卡（含后续 SD_OTA 硬化），
> 但尚未在真机冷启动验证**。原厂没有 LUT 菜单；这三行是新增的。

## 已实现

在 stock IMAGE QUALITY 菜单（`MenuTable @ 0x01516FA0`，23 行）中，
在 FILM SIMULATION 之后插入三行：

```text
CUSTOM 3D LUT   OFF / DISPLAY ONLY / STILLS + DISPLAY
LUT FOLDER      LT1 .. LT64
LUT FILE        BW.CUB / PORTRA.CUB / CINE1.CUB   (原型占位列表)
```

菜单渲染、打开选项列表、下移选择和提交状态都已在模拟器中验证。三行对应的
父菜单 item value 为 `0x1E0/0x1E1/0x1E2`，子菜单 display-group 为
`0x7D9/0x7DA/0x7DB`。

截图（本地忽略产物）：

- `artifacts/xt4-lut-menu-emulator-20261230/custom-3d-lut.png`
- `artifacts/xt4-lut-menu-emulator-20261230/lut-folder.png`
- `artifacts/xt4-lut-menu-emulator-20261230/lut-file.png`

## 关键地址与机制

| 用途 | X-T4 地址 |
|---|---:|
| IMAGE QUALITY `FujiMenuTable` | `0x01516FA0` |
| 原 entries / props48 | `0x01516A60` / `0x01516B20` |
| menu_pred 入口 | `0x0206715C` |
| menu_get 入口 | `0x0205DB58` |
| menu_gate 入口 | `0x0205BE4C` |
| menu_commit 入口 | `0x020517FC` |

- `firmware/native_lut_menu.c` 链接进固定的 hotswap 控制器模块
  （`0x0089C008`，代码槽 `0x3FF8`），不是 A/B 热换模块。
- `configs/xt4-2.12-hooks.json` 新增 `entry_hooks`：在四个菜单引擎函数入口写入
  `ldr pc,[pc,#-4]` + 目标地址。naked wrapper 保护调用者寄存器，调用 C hook；
  若 hook 返回未处理，则重放被覆盖的两个 stock prologue 指令并跳到入口 +8。
- menu_pred 返回 0=可用 / 1=灰 / 3=隐藏；menu_get 返回当前选项；menu_gate 对
  父容器行返回 0 让 stock 打开子菜单，对叶子行 mode=1 返回 1；menu_commit 保存
  状态并返回 1。
- Stock IMAGE QUALITY 表位于 ffboot 中，**在模拟器中直接写它的表头会在写完后
  停住**（初始化调试停在 stage 7）。因此改为在构建镜像时由
  `symbol_patches` 把 `MenuTable.entries/props48` 指向 hotswap 控制器 BSS 中的
  新数组；运行时只填充 BSS，不再写 stock 表头。新增的 `entry_hooks` /
  `symbol_patches` 支持已加入 `tools/build_xt4_image.py`；对象符号现在也由
  `load_symbols_bytes()` 读取。
- 状态位于控制器 BSS：`g_lut_menu_mode`、`g_lut_menu_folder`、
  `g_lut_menu_file`；`g_lut_menu_dbg` 记录 hook/初始化计数。控制器 BSS 仍以
  `g_hs @ 0x044E0000` 开头，当前占用小于 `0x6000` 限制。

## 模拟器验证结果

新增 `tools/test_lut_menu_emulator.py`。用固定动作从 IMAGE SIZE 开始分别下移
四/五/六行，打开对应列表，下移到第二个选项并确认：

| 场景 | 最终菜单状态 (mode, folder, file) | 结果 |
|---|---|---|
| CUSTOM 3D LUT → DISPLAY ONLY | (1, 0, 0) | PASS |
| LUT FOLDER → LT2 | (0, 1, 0) | PASS |
| LUT FILE → PORTRA.CUB（占位） | (0, 0, 1) | PASS |

每次运行都检查了初始化完成（`dbg[0]=1`, `dbg[9]=9`）、自定义 pred/get/gate/
commit 命中，以及截图生成。最新输出：

```text
LUT menu emulator test OK (mode/folder/file)
```

同时回归：

- `tools/verify_xt4_hooks.py ... --lut-elf ...`：PASS（10 trampoline hooks,
  16 direct BL hooks, 1 fixed patch；entry/symbol hooks 在无 hotswap ELF 的
  自测中按设计跳过）
- `tools/test_lut_emulator.py` 在新镜像上：PASS（LUT.CFG 路径未回退）
- 新镜像：`ffboot` SHA-256 `e14ae2a8…b9dff`，`ffinit` `07771738…7b827`

## 仍未完成（重要）

1. **LUT FILE 还是静态占位列表**，尚未枚举 `A:\LTn` 目录；需要接入 X-T4 的
   find_first/find_next 或同步目录接口，填充真实文件名。
2. **菜单状态还未接到 LUT 装载器**：当前选择和保存只改变控制器 BSS 状态；
   `native_lut.c` 仍只读 `A:\LUT.CFG`。下一步要建立共享状态块，让
   `OFF / DISPLAY ONLY / STILLS + DISPLAY` 真正控制 LUT 装载和显示范围，
   并让 FOLDER/FILE 选择改变加载路径。
3. **真机未验证**：此页只是模拟器证明。完成文件列表和装载联动后，先在模拟器
   回归，再由操作员插卡冷启动验证。当前卡上已写入本原型镜像（`LUT.CFG=OFF`），
   仅用于验证菜单界面，不要当作完整 LUT 功能使用。
