# X-T4 胶片模拟全入口扩展与 MakerNote 元数据（实验版）

> 状态（2027-01-01，构建 v37）：**FujiMod X-T4 2.12 模拟器 + Unicorn 指令级验证；v32 已在真机进入扩展槽，v37 的实时取景刷新和专用图标修复待真机复测。**
> 仅用于 SD 冷启动实验，不要放进日常拍摄卡。模拟器/指令级测试不能替代真机拍摄、
> RAW/JPEG 样本及 Lightroom/Capture One 实测。

## 1. 本版完成的内容

1. `IMAGE QUALITY -> FILM SIMULATION` 保留原厂 12 个主条目和两个黑白滤镜子菜单，
   末尾追加 `CUSTOM 3D LUT`、`REALA ACE`、`NOSTALGIC Neg.`（item `0x1E3/0x1E4/0x1E5`）；
   不覆盖原厂 18 个可选模拟，也不写入原厂胶片枚举。
2. 复制并重定向下列原厂胶片列表的表头指针，使三个扩展项进入相同列表：
   - 静态 IQ、静态 My Menu（共享静态 12+3 条目/属性）；
   - 静态 Fn（保留 Fn 自己的 ACROS/MONO 子表指针）；
   - 视频 IQ、视频 My Menu（共享视频 12+3 条目/属性）；
   - 视频 Fn、视频优化控制 `0x014EC1B0`（共享视频 Fn 12+3 表）；
   - 静态 Q、视频 Q、BKT FILM 1/2/3（共享 18+3 平坦条目；Q/BKT 各自属性副本）；
   - 机内 RAW 转换表 `0x014FD230`（独立 18+3 条目/属性）。
3. `--stock-ffboot` 从纯原厂镜像恢复 SEPIA/普通 MONOCHROME 显示资源，同时保留 donor 的
   多画幅和 NN/RA 新文字数据。
4. 在 Fuji MakerNote `FilmMode` (`0x1401`) 与 `Saturation` (`0x1003`) 编码函数入口增加
   标准值输出；可选 X-M5 机型变体只改 EXIF Model。
5. **静态/视频选择状态已分离**：`g_film_extension`（静态）与
   `g_film_extension_movie`（视频）独立，并各自记录 CUSTOM 的 LUT mode；class producer
   根据记录类型字节 `ctx+0x48 == 2` 区分视频。共享 LUT loader mode 随当前模式切换。
6. **IQ `CUSTOM 3D LUT` 模式行重新加入，并支持独立 DISPLAY ONLY**：
   - 静态 IQ 和电影 IQ 都插入 `CUSTOM 3D LUT`（模式）、`LUT FOLDER`、`LUT FILE`
     三行（静态表 23+3、电影表 11+3）；
   - 模式选项为 `OFF` / `DISPLAY ONLY` / `STILLS + DISPLAY`，当前值存于共享
     `LutMenuShared.mode`；
   - FILM SIMULATION 选择 `CUSTOM 3D LUT` 会切到 `STILLS + DISPLAY`；IQ 选择
     `STILLS + DISPLAY` 也会反向把当前静态/视频侧胶片身份切到 CUSTOM；IQ 选择
     `DISPLAY ONLY` 或 `OFF` 会把当前侧的 CUSTOM 捕获身份退回原厂胶片；
   - 原厂胶片变更不会关闭已经启用的 `DISPLAY ONLY` 监看层（保持共享 mode=1）；
   - `DISPLAY ONLY` 不改 `g_film_extension`/`g_film_extension_movie`，LUT 模块只在
     `is_liveview != 0` / `view != 0` 的监看路径应用自定义 LUT，因此仍为 F-Log/HLG
     或原厂胶片的捕获路径不受影响；MakerNote/FilmMode 也不因监看 LUT 改变。
7. **BKT 六槽与 RAW 转换选择已接入**：
   - `g_film_extension_bkt[6]` 对应 SETP `0x436..0x43B`，BKT 菜单提交/读取与
     英文标签回退属性已接入；BKT 保持 passive，不改普通拍摄状态或共享 LUT mode，
     v33 之后也不再向 BKT 的 w4 写错误占位图标（沿用原厂 w4=0）；
   - `g_film_extension_raw` 对应 RAW group `0x677`，`0x020375D4` 入口捕获扩展项并
     把原厂 RAW 参数块退回合法 PROVIA 基础（item 0），原厂项目则清扩展状态；
   - 在 RAW 转换引擎两个 `bl 0x021A27C8` 调用点（`0x02249790`、`0x0224A854`）
     安装固定地址包装器 `gfx_film_raw_engine_wrap`，用 `g_raw_engine_depth` 标记 RAW
     请求；class producer 在深度非零时读取 `g_film_extension_raw`，不再误用拍摄状态。
   - MakerNote 钩子跟随 class producer 记录的 `g_film_active_extension`，因此 RAW
    转换阶段也能输出 CUSTOM/RA/NN 对应的 FilmMode/Saturation。
8. **LUT FILE 采用胶片模拟式紧凑选择页（2027-01-02）**：
   - 静态 `g_file_table` 与电影 `g_movie_file_table` 均设为 `menu_type=2`，复用原厂
     FILM SIMULATION 的专用选择界面；背景保留实时取景，不再进入全屏设置菜单。
   - 文件行属性：`w[0]` 指向 `LUT FILE` 字符串（顶部标题），`w[2]` 指向动态文件名
     （中央当前值），`w[4]=0xFF000E91` 为 80×48 LUT 图标（右侧竖排）；`w[3]=0`，
     不显示说明框以尽量少挡画面。`w[1]` 置 0。
   - 选择移动时原厂选择页即提交该行，共享 `file/generation` 递增并重载 LUT；在
     DISPLAY ONLY 下已验证选择页保持打开时 `g_lut_ready=1` 且 `HITS_CUSTOM` 增长，
     因此实时预览取景查询已切换到新 LUT。若 `CUSTOM 3D LUT` 为 OFF，文件改变但按
     设计不应用 LUT。
   - AI 构建将属性助手放在主 `.text` 余量；非 AI 构建放在 `.text.lutmenu_task`
     余量，避免撑爆已满的 `.text.lutmenu` / hooks 段。AI 菜单、非 AI full-hotswap、
     纯原厂 stock-base 三种构建均通过链接。
   - 模拟器截图、选择页实时提交/重载断言见
     [lut-file-picker-ui-20270102.txt](evidence/lut-file-picker-ui-20270102.txt)。

## 2. 菜单表、状态与选择

`firmware/native_lut_menu.c` 在控制器 BSS 中维护以下副本；原厂 flash 条目/属性数组
不被原地扩写，只通过 `configs/xt4-2.12-hooks.json` 的 `symbol_patches` 改写表头指针：

| 用途 | 副本（BSS 符号） | 行数 |
|---|---|---:|
| 静态 IQ/My Menu | `g_film_entries/props` | 12+3+1 |
| 视频 IQ/My Menu | `g_film_movie_entries/props` | 12+3+1 |
| 静态 Fn | `g_film_fn_entries/props` | 12+3+1 |
| 视频 Fn/优化控制 | `g_film_movie_fn_entries/props` | 12+3+1 |
| 静态/视频 Q | `g_film_flat_entries` + 两份 props | 18+3+1 |
| BKT 1/2/3 | 共享 `g_film_flat_entries` + `g_film_bkt_props` | 18+3+1 |
| 机内 RAW | `g_raw_entries/props` | 18+3+1 |

IQ 菜单追加的三行顺序为：

```text
CUSTOM 3D LUT   OFF / DISPLAY ONLY / STILLS + DISPLAY
LUT FOLDER      LT1 .. LT64
LUT FILE        selected .CUB
```

> AI 菜单（`GFX_AI_AF_MENU=1`）不在这三行之后追加；它位于独立的
> `AF/MF SETTING` 菜单第一项（`FOCUS AREA` 之前）。

`DISPLAY ONLY` 只影响监看 view1；捕获 view0、静帧 JPEG、F-Log/HLG 录制和 RAW/BKT
捕获请求不会因子项选择而启用自定义 LUT。进入 `STILLS + DISPLAY` 才会把当前
静态/视频侧的胶片身份设为 CUSTOM，并让 view0/view1 都使用所选 LUT。

普通分层表的原厂 `sub_tbl` 指针逐项复制，因此 Fn 的黑白滤镜子菜单仍返回 Fn 自己的
表头，不会错误跳回普通 IQ 菜单。RAW 表保持原厂顺序
`0,1,2,3,4,5,6,7,8,9,11,10,12,13,15,14,16,17`，并保持 RAW 属性布局
`w[0]=0,w[1]=名称ID,w[3]=图标ID`；RAW 三个扩展项的属性暂用有效原厂 RAW 名称/图标
ID（`0xA2/0xA3`, `0xA4/0xA5`, `0xA6/0xA7`）占位，**不是完整的新名称/图标**。
BKT 属性沿用原厂 18 行并追加普通英文标签回退，扩展行 `w4=0`；其 150×42 `w1`
专属图标尚未安装。普通 IQ/Fn 使用 E8E..E90，Q 使用 E91..E93。

### 状态

```text
g_film_extension         静态扩展：0 STOCK / 1 CUSTOM / 2 REALA ACE / 3 NOSTALGIC Neg.
g_film_extension_movie   视频扩展：同值域
g_film_extension_bkt[6]  BKT SETP 0x436..0x43B 六个独立扩展槽
g_film_extension_raw     RAW group 0x677 扩展
g_film_mode_still        当前静态侧 LUT 模式：0 OFF / 1 DISPLAY ONLY / 2 STILLS+DISPLAY
g_film_mode_movie        当前视频侧 LUT 模式：同值域
```

每个模式各自记录 CUSTOM LUT mode（静态/视频）；BKT 槽的 menu 提交只保存槽身份，
不改普通拍摄的当前状态和共享 LUT mode。RAW 提交保存扩展并提交合法基础参数；
RAW 引擎执行期间不调用普通模式同步，避免污染普通拍摄 LUT 状态。

`0x01E0F040` 的类类别入口根据 `g_raw_engine_depth`、`g_film_active_movie` 与
`ctx+0x48` 选择扩展，设置：

| 扩展 | `ctx[0]` class | `ctx[0x1B]` marker |
|---|---:|---:|
| STOCK | 原厂传入 class | 0 |
| CUSTOM | 5（PROVIA 彩色基础） | 0 |
| REALA ACE | 10 | 2 |
| NOSTALGIC Neg. | 10 | 1 |

原厂胶片项在菜单 commit 时清空对应模式扩展；静态/视频独立清空。原厂黑白/SEPIA
因此走原厂 class/LUT。`--stock-ffboot` 同时恢复 COLOR 规则字节
`0x0140736D/0x0140739D`。

### Q 菜单属性兼容

Q 菜单每个选项使用不同的 48 B 属性布局：`w[0]` 为样式（静态 `0x833`、视频 `0xAE8`），
`w[4]` 为 `0xFF000000 | 资源 ID` 图标字段。本版对三个扩展 Q 行写入合法样式/图标
（暂用原厂已有 Q 图标 `0x85E/0x85F/0x869`）并保留 `w[1]/w[2]` 文本指针作回退，
避免普通菜单属性布局导致 Q 行空白。**完整的新 Q 图标/本地化标签资源尚未制作**。

## 3. 构建与容量

```sh
GFX_HOTSWAP=1 GFX_AF3_FULL=1 HS_BUILD_MARKER=0x00111602u \
  OUT=/tmp/xt4-hs-build-menu-v37 sh build_arm.sh

python3 tools/build_xt4_image.py \
  --ffboot /tmp/xt4-sdboot/normal/ffboot.bin \
  --ffinit /tmp/xt4-fast-xt212-v18/ffinit.bin \
  --stock-ffboot /tmp/xt4-openfugaku-base/ffboot.bin \
  --elf /tmp/xt4-hs-build-menu-v37/af3-log.elf \
  --logger-elf /tmp/xt4-hs-build-menu-v37/logger.elf \
  --eye-flow-elf /tmp/xt4-hs-build-menu-v37/eye_flow_model_log.elf \
  --eye-window36-elf /tmp/xt4-hs-build-menu-v37/eye_window36.elf \
  --lut-elf /tmp/xt4-hs-build-menu-v37/lut.elf \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf \
  --hotswap-container /tmp/xt4-hs-build-menu-v37/HOTSWAP.BIN \
  --output /tmp/xt4-hs-image-menu-v37
```

可选兼容变体在命令末尾加 `--xm5-exif`。v37 布局：

```text
.text.lutmenu       0x0AAE  (cap 0x0B80)
.text.lutmenu_task  0x0994  (cap 0x0A60)
.text.lutmenu_hooks 0x07A8  (cap 0x07D0)
.text.film_extra    0x09EA  (cap 0x0A00，固定空洞 0x894200..0x894C00)
.text               0x3FD3  (cap 0x3FF8)
.bss                0x8F88  (cap 0x9000)
```

`init_iq_and_mode_rows`、读取/提交菜单处理和部分钩子移到 `.text.film_extra`，
电影 IQ 行初始化在 hooks 段；避免固定段继续挤占 logger/控制器的邻接保护范围。
AF Slot A 可写上界已收紧至 `0x894200`，eye flow/model code 上界收紧至
`0x8995A0`，防止后续热更容器覆盖固定控制器/任务段。

8 个 entry hooks（4 个菜单 hook、`film_virtual_branch`、`film_raw_commit`、两个
MakerNote hook）、19 个 direct BL hooks（9 个 AF/眼入口 + 7 个 LUT 固定入口 +
`raw_engine_first`/`raw_engine_second`/`film_change_notify`）、
30 个 symbol patches（静态 IQ 2 + 电影 IQ 2 + 胶片表 18 + BKT 6 + RAW 2）全部安装，
`skipped_hooks=[]`。
BSS 上限提高到 `0x9000`；模拟器运行后 `0x044E8200..0x044E8FFF` 为全零，之前
`0x044E7000..0x044E81FF` 也已验证为全零。**这不是真机 RAM 所有权证明。**

## 4. 原厂 SEPIA/MONO 显示资源恢复

`tools/build_xt4_image.py --stock-ffboot <纯原厂 ffboot>` 调用
`restore_stock_film_resources()`：

- 35 种语言 × 禁用 11 条旧文本覆盖记录 `{0,1,2,4,5,6,7,8,9,10,11}`，
  共 385 条（`end=start`）；保留记录 `3,12,13,14,15`（多画幅与 NN/RA 新文字）；
- 恢复 10 个 GVFF 图标目录指针和 10 段原厂资源内容（`0x002EDA04..` 等）；
- 恢复 `0x0140736D`、`0x0140739D` 两个 COLOR 规则字节为 0。

构建报告 `film_resource_restore` 应输出：

```json
{"overlay_records_disabled":385,"gvff_pointers_restored":10,
 "gvff_ranges_restored":10,"color_rule_bytes_restored":2,
 "extra_film_icons":{...}}
```

### 4.1 v33–v37 的专用图标和实时取景刷新

`install_extra_film_icons()` 在恢复原厂资源后执行：

- 从尚未恢复覆盖的 donor 原始镜像复制 NN/RA 矢量资源，并从 donor 的 36×36 NN
  模板派生 36×36 CUSTOM；从 80×48 NN 模板派生 Q CUSTOM。CUSTOM 图标是新建的
  胶卷框 + `LUT` 字形路径（66 指令/80 点，Q 为 56 指令/70 点），不是原厂胶片占位；
- donor 扩展目录上限从 `0xE8D` 扩到 `0xE96`，14 个上限立即数逐址校验后同步修改；
  新增目录项位于 `0x002DA684..0x002DA6EF`，九个资源分别放在零填充区
  `0x0088C000..0x00890000`（8 项）与 `0x0088B800`（1 项，每项预留 0x800 字节）；
- E8E/E8F/E90 为 CUSTOM/RA/NN 的 36×36 普通菜单、IQ、Fn 图标；E91/E92/E93 为
  对应 80×48 Q 图标；E94/E95/E96 为 RA/NN/CUSTOM 的 36×36 `w6` 选中态轮廓
  （E96 与 E8E 使用相同的 LUT 胶卷框设计，71 指令/101 点）。BKT 保持 w4=0，
  不再写错误占位；BKT 的 150×42 w1 专属图标与 RAW 的独立名称/图标编号仍未制作。

实时取景不刷新来自菜单提交后的原厂门控和 ISP 参数相等判断：

- `gfx_lut_menu_gate_hook()` 对 still/movie 的 synthetic 项在 mode 2/3 返回 1；
  commit wrapper 继续提交合法 PROVIA(0)，使原厂 handler 进入 `rec_setparam`。
  BKT/RAW 保持 passive，BKT 不再因 return 2 写入 PROVIA 基础值；
- `commit` 发现扩展身份或模式改变时置位 `g_film_force_refresh`；
  `0x0228AC98` 的固定 BL 钩子 `gfx_film_change_notify_entry` 正常尾跳
  `0x02289808`，仅在待处理标记非零且 `r1!=0` 时消费标记并跳入 `0x02289820`，
  跳过基础值相等返回。`r1=0` 的无通知参数同步保持原厂行为。

## 5. MakerNote / EXIF

Fuji MakerNote 编码函数：

- `FilmMode` tag `0x1401` @ `0x0221D1B0`：
  - STOCK 重放原函数；
  - CUSTOM → `0x0000`（合法彩色 PROVIA 基础，无标准自定义 LUT 标识）；
  - REALA ACE → `0x0B00`；
  - NOSTALGIC Neg. → `0x0A00`。
- `Saturation` tag `0x1003` @ `0x0221CAB4`：
  - STOCK 重放原函数；
  - 三个扩展项都输出 `0x8000`（Film Simulation），清除继承的黑白/SEPIA 标记。

两个编码钩子跟随 class producer 记录的 `g_film_active_extension`，所以普通静态、
视频和 RAW 转换请求都能得到对应值。构建器 `--xm5-exif` 仅把镜像
`0x00DA015C` 处的 `"X-T4"` 改为 `"X-M5"`。默认交付仍保留 X-T4 机型。
**未修改 RAF 私有 `C000+0xCC` 开发枚举或 `DevelopPara` 紧凑参数**，因此 RAW 私有
显影数据/第三方软件仍可能回落到基础枚举；需真机 RAF 样本确认。

## 6. 验证命令与当前证据

```sh
/tmp/xt4-venv/bin/python tools/test_lut_menu_emulator.py \
  --ffboot /tmp/xt4-hs-image-menu-v37/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf \
  --lut-elf /tmp/xt4-hs-build-menu-v37/lut.elf \
  --work /tmp/xt4-lut-menu-v37-all --wall-seconds 700
```

同一时刻只能运行一个模拟器进程。测试现包括九场景（原有六场景 + 静态 DISPLAY ONLY、
视频 DISPLAY ONLY、IQ STILLS+DISPLAY 反向同步 CUSTOM），并校验全部表头指针、条目
顺序/子表指针、原厂属性行、Q/BKT/RAW 扩展属性、sentinel 和静态/视频/BKT/RAW 状态
独立性。DISPLAY ONLY 场景断言共享 `mode=1`、自定义 LUT ready、捕获
`film_extension=0`，且只有 view1 匹配自定义表；STILLS+DISPLAY 反向同步场景断言
`film_extension=1/mode=2` 且 view0/view1 都匹配。

额外指令级测试：

```sh
/tmp/xt4-venv/bin/python tools/test_film_metadata_hooks.py \
  --ffboot /tmp/xt4-hs-image-menu-v37/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf
/tmp/xt4-venv/bin/python tools/test_film_bkt_hooks.py \
  --ffboot /tmp/xt4-hs-image-menu-v37/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf
/tmp/xt4-venv/bin/python tools/test_film_raw_hooks.py \
  --ffboot /tmp/xt4-hs-image-menu-v37/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf
/tmp/xt4-venv/bin/python tools/test_film_display_only_hooks.py \
  --ffboot /tmp/xt4-hs-image-menu-v37/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v37/hotswap.elf
```

四个脚本分别验证 MakerNote（静态/视频/RAW 输出与 STOCK 重放）、BKT 六槽提交/get/
pred 与共享 mode 隔离、RAW 提交/get/pred 和 RAW class/marker 路由，以及 IQ 模式行
与 FILM SIMULATION 双向同步、DISPLAY ONLY 保留和关闭规则。完整输出见
[验证证据](evidence/film-all-ui-exif-emulator-20261231.txt)。

## 7. 尚未完成或未验证的边界

1. **C1–C7 保存/调用仍未接入扩展状态**：只扩展了 C1–C7 所选胶片列表，未在
   `0x0111F394` / `0x010211F0` 设置复制路径同步 `still[7]/movie[7]` 扩展槽；调用
   C1–C7 保存的 CUSTOM/RA/NN 不会自动恢复。这是下一项优先工作。
2. **BKT 尚未完成逐张显影路由**：六个 BKT 槽的状态、菜单提交/get/pred 已实现，
   但包围曝光三张 JPEG 的每帧扩展身份/请求快照尚未接入；该菜单只完成选择保存层。
3. **RAW 转换只完成选择/class producer/metadata 钩子级验证**：
   - 尚未在模拟器里走完整 RAW 转换 UI/引擎生成 RAF；未验证真实 RAW 显影输出；
   - RAW 三个扩展项仍用原厂名称/图标占位，不是真正的新 RAW 本地化名称；
   - RAW 私有 `C000+0xCC` 字段、`DevelopPara` 紧凑块与 RAW 输出文件名/MakerNote
     的文件级识别尚未闭环；RAW CUSTOM 的卡上 `.CUB` 显式装载/共享 mode 也未在
     RAW 转换中验证。
4. **Q 菜单视觉/点击未做 UI 级验证**：FujiMod 控制无法模拟后拨轮中心，Q 只验证了
   表头、内存数组与属性布局；v37 已安装 E91..E93 专用 80×48 图标并做离线矢量
   预览，但标签仍为硬编码英文，未做 Q 实际点击/视觉与完整 35 语言本地化。
5. **未扩展原厂内部胶片枚举**：`MODE_FSIM`、转换表、设置读写、PTP/X 协议仍保留
   原厂合法值域，避免持久设置、旧 RAW 和卸载兼容风险；外部协议不会出现新枚举。
6. **MakerNote 未真机采样**：只做了指令级 hook 验证，没有生成真实 RAF/JPEG 检查
   MakerNote/RAF 私有字段，也未在 Lightroom、Capture One、X RAW Studio 中测试。
   CUSTOM 3D LUT 没有标准 FilmMode，第三方软件无法仅凭新枚举自动还原卡上 `.CUB`；
   本版写入 `0x0000` 彩色回退，尚未实现 sidecar/自定义 profile。
7. **静态/视频请求快照仍是控制器 RAM 当前状态**：按 class producer 的请求类型区分
   模式，但后台并行显影与连拍时切换设置仍可能有竞态；BKT/RAW 多请求并发同理。
8. **代码仍使用固定空洞**：`.text` 余 `0x25`、`.text.film_extra` 余 `0x16`、
   hooks 余 `0x28`；新模式行代码放在 AF 与 logger 之间的固定空洞
   `0x894200..0x894C00`，该地址范围仍须真机确认不与原厂运行数据冲突。
9. **35 语言显示未全量视觉检查**：资源恢复只做字节级/结构级检查，模拟器主菜单英文
   场景已验证原厂路径；其他语言、画幅、F-Log2、视频输出和长时间运行仍需真机验证。
10. **Display Only 的 F-Log/HLG 真实录制尚未在模拟器走完整录制/出片流程**：已通过
    模块路由检查（`is_liveview` 才启用）和静态/视频 IQ DISPLAY ONLY 场景验证
    view1-only 行为；真实 F-Log 录制的视频编码输出、HDMI clean output 及 LUT 在
    F-Log 颜色空间的正确性仍需真机确认。Display Only 不改变捕获 extension 和
    MakerNote，但目前不计划自动把监看 LUT 注入录制流。
11. **Codex 审查后仍保留的请求级边界**：
    - RAW 引擎 `0x021A27C8` 也被电影路径复用，`g_raw_engine_depth` 与
      `g_film_extension_raw != 0` 的组合仍不能完全区分 RAW STOCK 与电影请求；
      当前常见场景已验证，但请求来源仍不是可靠判别；
    - MakerNote 两个编码函数仍读取最近一次 class producer 写入的
      `g_film_active_extension`，尚未绑定到每个拍摄/RAW 请求的不可变快照，
      并行显影时存在串写风险；
    - 文件级 RAF `C000+CC`、F-Log/HLG 编码输出和 HDMI clean output 未验证。
12. **模式切换瞬间的 LUT 权限已改为读取当前共享 mode**（不再等待 LUT 任务
    的 `g_lut_active_mode` 延迟），但文件 generation/ready 快照仍由后台任务更新；
    静态/电影菜单现在使用不同的 mode 子表 group（0x7DC/0x7DD）区分所属侧。

## 8. 相关文件

- `firmware/native_lut_menu.c`：表副本、Q/BKT/RAW 属性、菜单/类别/RAW/MakerNote hooks；
- `configs/xt4-2.12-hooks.json`：8 个 entry hooks、19 个 direct BL hooks、30 个 symbol patches；
- `configs/xt4-2.12-hotswap.ld`：BSS 上限 `0x9000`，`fixed` direct BL 钩子保持固定地址；
- `tools/build_xt4_image.py`：资源恢复、X-M5 变体、fixed direct BL 支持、构建报告；
- `tools/build_hotswap.py` / `tools/verify_hotswap.py`：fixed direct BL 跳过 dispatch 并校验；
- `tools/test_lut_menu_emulator.py`：九场景模拟器与全表结构断言；
- `tools/test_film_metadata_hooks.py`：MakerNote 指令测试；
- `tools/test_film_bkt_hooks.py`：BKT 六槽/共享 mode 指令测试；
- `tools/test_film_raw_hooks.py`：RAW 选择/class 路由指令测试；
- 旧 v18 包 `artifacts/xt4-2.12-film-slots-experimental/` 保留原样；当前 v37 实验包为
  `artifacts/xt4-2.12-film-allslots-experimental/`。
