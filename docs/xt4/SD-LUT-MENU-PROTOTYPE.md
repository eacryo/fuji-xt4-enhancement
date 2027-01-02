# X-T4 机内 LUT 菜单与实时装载

> **更新（2027-01-02，LUT FILE 选择页）**：`LUT FILE`（静态与电影）改为原厂
> `menu_type=2` 专用选择页，外观与 FILM SIMULATION 同系：仅顶部 `LUT FILE` 标题、
> 中央当前文件名和右侧 LUT 图标条，保留实时取景背景。选择移动时提交/重载 LUT，
> 无需退出选择页；`CUSTOM 3D LUT` 的 DISPLAY ONLY / STILLS + DISPLAY 模式语义不变。
> 模拟器证据见 [lut-file-picker-ui-20270102.txt](evidence/lut-file-picker-ui-20270102.txt)。
>
> **更新（2026-12-31，实验 v30）**：后续胶片模拟扩展版本已把 CUSTOM 3D LUT
> 移入 `FILM SIMULATION` 末尾（与额外 REALA ACE / NOSTALGIC Neg. 并列），并移除
> 本文第 1 节的独立 `CUSTOM 3D LUT` 模式行和 `DISPLAY ONLY` 入口，保留
> `LUT FOLDER` / `LUT FILE`。v30 进一步把同一列表扩展到静态/视频 IQ、My Menu、
> Fn/Q/BKT/机内 RAW 入口，拆分静态/视频状态，恢复原厂 SEPIA/MONOCHROME 显示资源并接入
> MakerNote 元数据钩子和 RAW 类别路由钩子。
> 本文以下内容仍准确记录 v17 的三行布局与历史验证。新布局、恢复资源、元数据与
> 未完成边界见
> [FILM-SIM-EXTRA-SLOTS.md](FILM-SIM-EXTRA-SLOTS.md)。

> 状态（2026-12-30）：**已从占位菜单原型推进到可用联动版，并在 FujiMod X-T4
> 2.12 application-start 模拟器中验证**：
> `LUT FILE` 真实枚举卡上 `A:\LTn\*.CUB`；菜单状态通过共享 RAM 驱动
> `native_lut.c` 实时加载/卸载，无需重启；`DISPLAY ONLY` 与
> `STILLS + DISPLAY` 的取景/静帧路由已在模拟器中区分。
> **当前 v17 已写入 SD 卡并真机冷启动运行**（2026-12-30；启动事件 `0xBD a=0x00111601`），
> 菜单三行显示和实际出图的手动确认仍建议补做。
> v16→v17 页差分远程更新已真机通过（24,728 字节、6 页、status=0），完成后
> `diskutil verifyVolume` 退出码 0、大写目录项与文件哈希正确；此前的远程整包 SD_OTA
> 失败根因是 exFAT 小写文件名 NameHash bug，详见 [SD-OTA-AND-DELTA.md](SD-OTA-AND-DELTA.md)。
> 原厂没有 LUT 菜单；这三行是新增的。默认模式保持 **OFF**，不覆盖原厂胶片模拟。

## 1. 菜单与状态

在 stock IMAGE QUALITY 菜单（`MenuTable @ 0x01516FA0`，23 行）中，
在 `FILM SIMULATION` 之后插入三行：

```text
CUSTOM 3D LUT   OFF / DISPLAY ONLY / STILLS + DISPLAY
LUT FOLDER      LT1 .. LT64
LUT FILE        当前文件夹内按名字排序的真实 .CUB 列表（最多 64 个）
```

语义：

| CUSTOM 3D LUT | 取景/显示 LUT（lookup view 1） | 静帧照片 LUT（lookup view 0） |
|---|---|---|
| `OFF` | 原厂 | 原厂 |
| `DISPLAY ONLY` | 自定义 LUT | 原厂（自定义 LUT 不进入静帧路径） |
| `STILLS + DISPLAY` | 自定义 LUT | 自定义 LUT |

与 [GFX100S-3000LUT](https://github.com/kevin-hoomes/GFX100S-3000LUT) 一致，
`DISPLAY ONLY` 只影响取景/显示，`STILLS + DISPLAY` 同时应用于静帧输出。
本仓库按用户偏好把启动默认值设为 `OFF`（参考项目默认是
`STILLS + DISPLAY`），因此不选模式时原厂胶片模拟不变。

三行父菜单 item value 为 `0x1E0/0x1E1/0x1E2`，子菜单 display-group 为
`0x7D9/0x7DA/0x7DB`。菜单工具栏/滚动和 `BACK` 退出均由 stock 菜单引擎处理。

## 2. 关键地址与布局

| 用途 | X-T4 地址 |
|---|---:|
| IMAGE QUALITY `FujiMenuTable` | `0x01516FA0` |
| 原 entries / props48 | `0x01516A60` / `0x01516B20` |
| menu_pred 入口 | `0x0206715C` |
| menu_get 入口 | `0x0205DB58` |
| menu_gate 入口 | `0x0205BE4C` |
| menu_commit 入口 | `0x020517FC` |
| 共享菜单状态 `LutMenuShared` | `0x0450FF00`（非 AI 88 B；AI 菜单 96 B） |
| 控制器 BSS | `0x044E0000..0x044E6C48`（< `0x7000`） |
| 控制器 `.text` | `0x0089C008..`（当前 `0x3BE4`，槽上限 `0x3FF8`） |
| 菜单初始化/属性表附加段 | `0x00898480`（`0x84E`，`0x898480..0x899000` 间隙） |
| 菜单扫描任务附加段 | `0x008995A0`（`0x744`，`0x899588..0x89A000` 间隙） |
| 菜单 hook/入口附加段 | `0x0089B830`（`0x638`，`0x89B830..0x89C000` 间隙） |
| LUT 主代码 | `0x00896000..0x00897AFB`（`0x1AFB`，槽上限 `0x1F58`） |
| LUT hook 附加段 | `0x0089A940..0x0089ABEC`（`0x2AC`，`0x89A940..0x89B000` 间隙） |
| LUT BSS | `0x04500000..0x0450FF58`（AI 菜单到 `0x0450FF60`；数据结束 `0x0450C148`，共享块从 `0x0450FF00` 开始） |

- 菜单三个附加代码段由 `configs/xt4-2.12-hotswap.ld` 的独立 `PHDRS`
  固定放置；字符串放在同一段的 `.rodata.lutmenu`。主 `.text` 仍从
  `0x0089C008` 开始，不会把中间的空隙写成零而覆盖 AF/眼模块。
- 菜单 BSS 扩展为 `g_iq_entries[27]`、`g_iq_props[27]`、模式/文件夹/文件
  子表、`g_file_labels[64][48]`、文件条目/props 和 192 B 对齐的 find
  目录项缓冲。控制器链接脚本的 BSS 断言已从 `0x6000` 提到 `0x7000`。
- `configs/xt4-2.12-hooks.json` 的 `entry_hooks` 在四个菜单引擎函数入口写入
  `ldr pc,[pc,#-4]` + 目标地址；naked wrapper 调 C hook，未处理时重放被覆盖的
  两个 stock prologue 指令并跳到入口 +8。
- IQ 表在 ffboot 中，运行时直接写表头会卡在初始化 stage 7；仍由
  `symbol_patches` 把 `MenuTable.entries/props48` 指向控制器 BSS 数组
  （`g_iq_entries` / `g_iq_props`）。
- `native_lut.c` 的 hook 入口因主 LUT 代码槽紧张，移到
  `0x0089A940` 的 `.text.lutextra`；主 LUT `.text` 保持不超过 `0x1F58`。
  LUT `.bss` 的 `.zerobss` 元数据覆盖完整 `0x04500000..0x0450FF58`（AI 菜单
  构建因共享块新增 `scan_request/menu_lock` 两字段延伸到 `0x0450FF60`）；
  `lut_ensure_started()` 清零时跳过共享块，避免把菜单状态清掉。

## 3. 共享状态与目录扫描

`firmware/lut_menu_shared.h` 定义两端共享的结构（固定地址
`0x0450FF00`；非 AI 构建 88 B，AI 菜单构建在末尾追加 `scan_request` 与
`menu_lock`，共 96 B）：

```c
typedef struct {
    uint32_t magic;         /* 'LUM1' = 0x314D554C */
    uint32_t mode;          /* 0 OFF, 1 DISPLAY ONLY, 2 STILLS + DISPLAY */
    uint32_t folder;        /* 0 = LT1 ... 63 = LT64 */
    uint32_t file;          /* index into scanned list */
    uint32_t file_count;    /* scanned .CUB count, max 64 */
    uint32_t generation;    /* bumped on selection/scan change */
    uint32_t scan_pending;  /* controller task must rescan folder */
    uint32_t reserved;
    char folder_name[8];    /* "LT1".."LT64" */
    char file_name[48];     /* selected leaf name */
#if defined(GFX_AI_AF_MENU) || defined(GFX_LUT_LAZY_LOAD)
    uint32_t scan_request;  /* menu/shortcut asks for the first scan */
    uint32_t menu_lock;     /* controller/LUT publication lock */
#endif
} LutMenuShared;
```

- AI 菜单构建使用热换容器 ABI 3、AI 无菜单构建使用 ABI 4（默认非 AI 为
  2），控制器在 `gfx_hotswap_compat` 中显式声明 ABI 与 AI 能力；
  `hs_validate_header()` 装载前拒绝不匹配的 ABI，因此菜单/无菜单/默认三类
  固定布局不能交叉装载。构建器同时拒绝没有声明
  但引用固定 AI 地址的旧 tr10 类控制器，避免新旧容器固定入口混装。
- 菜单 hook 写共享块后做 D-Cache clean+invalidate；LUT 轮询任务读前
  clean+invalidate。菜单 `get/pred/gate` 只在对自定义组取值时同步缓存，
  避免在 stock 菜单每秒数千次普通行查询上做不必要的缓存维护。
- `hs_task` 每轮调用 `gfx_lut_menu_task()`：若 `scan_pending` 置位，用
  `A:\LTn` + `*.CUB` 调 X-T4 async FileX：
  - `find_first(0x0127A384)`
  - `find_next(0x0127A3E0)`
  - 回调写完成标志，任务以有限 1 ms 睡眠等待（最多 2000 轮），超时则
    poison 共享 `card_lock`。
- 扫描最多看 128 个目录项，跳过 `entry[0x30] & 0x10` 的目录、
  非 `.CUB` 后缀、以 `._` 开头的 AppleDouble、重复名（大小写不敏感），
  按名字排序后保留最多 64 个；结果填入 `LUT FILE` 子表与共享块。
- 切换 `LUT FOLDER` 会清空旧文件列表、置 `scan_pending` 并递增
  `generation`；切换 `LUT FILE` 也递增 `generation`。`CUSTOM 3D LUT` 模式变化
  不递增 `generation`：LUT 任务每次轮询直接读 `mode` 更新取景/静帧路由，所以
  在 `OFF → DISPLAY ONLY → STILLS + DISPLAY` 间滚动不会重复读取同一个文件。
- LUT 模块的常驻任务轮询共享块：`OFF` / 无文件 / 文件名非法时把
  `g_lut_ready=0`，旧表不再进入路由；模式/文件夹/文件变化时立即清 ready，
  按 `A:\LTn\<file>` 重新打开、读取、解析，确认加载期间 `generation` 未变后
  才发布 `g_lut_ready=1`；加载中若菜单变化就丢弃本次结果并重载。
- `LUT.CFG` **不再读取**。卡上的旧 `LUT.CFG` 可以保留，不影响本版。

## 4. 模式路由的实现

X-T4 的 stock LUT lookup 入口有两个包装函数：`0x208a960` 以 `r2=1` 调用
lookup（取景/监视），`0x208b274` 以 `r2=0` 调用 lookup（静帧）。在 lookup
内部调用 `param 0x1FC1B` 的钩子处（`0x0208AD10`），`r4` 是 ctx、`r2` 仍是
该 view 标志。

- `gfx_lut_param_impl(param, ctx, view)`：只有 `ready && helper(ctx)==0` 且
  `mode==2`（STILLS+DISPLAY）或 `mode==1 && view!=0`（DISPLAY ONLY 的取景）
  时返回附加 LUT id（`stock_count`），否则返回 stock param。这样
  `DISPLAY ONLY` 的静帧 lookup 使用原厂 id/表。
- `gfx_lut_enabled(ctx, is_liveview)`：两个 stock 调用点分别传
  `is_liveview=1`（监视）和 `0`（静帧）。先调用 stock enable，若 stock 已
  返回非零则保留；仅当 stock 为 0、表 ready、`ctx[0x148]!=7`、
  `helper(ctx)==0` 且模式允许该 view 时才强制返回 1。
- `gfx_lut_get_count/get_ptr`：表 ready 时向 stock 多提供一个 id
  （`stock_count`）；该 id 的指针为 32 KiB `g_lut_table`。是否选到该 id
  由上面的 param 逻辑按 view/模式决定。
- 模拟器 OFF 基线（只按 S1/S2 拍照）表明 view 0 与 view 1 目标缓冲均为零，
  `HITS_PARAM/COUNT/PTR/CUSTOM=0`；`DISPLAY ONLY` 只让 view 1 匹配自定义表、
  view 0 保持 OFF 基线（零）；`STILLS + DISPLAY` 让 view 0 和 view 1 都匹配
  自定义表。验证过程见 [模拟器证据](evidence/sd-lut-menu-live-emulator-20261230.txt)。

## 5. 模拟器验证

```sh
/tmp/xt4-venv/bin/python tools/test_lut_menu_emulator.py \
  --ffboot /tmp/xt4-hs-image-menu-v17/ffboot.bin \
  --hotswap-elf /tmp/xt4-hs-build-menu-v17/hotswap.elf \
  --lut-elf /tmp/xt4-hs-build-menu-v17/lut.elf \
  --work /tmp/xt4-lut-menu-v17-test --wall-seconds 500
```

`test_lut_menu_emulator.py` 使用虚拟卡：

```text
LT1/BW.CUB             真实 33³ BW LUT（970,388 B）
LT1/PORTRA.CUB         生成的 16³ warm 图案（与 BW 不同）
LT1/README.TXT         非 .CUB，必须跳过
LT1/HIDE.CUB/...       *.CUB 命中但是目录，必须跳过
LT2/CINE1.CUB          生成 16³ identity
LT2/PORTRA.CUB         生成 16³ warm（红/蓝缩放不同）
```

三个场景（FujiMod X-T4 2.12 application-start，28–30 guest 秒）：

| 场景 | 动作 | 共享状态/结果 |
|---|---|---|
| stills | 选 STILLS+DISPLAY，退出菜单，S1/S2 拍照 | `mode=2,folder=0,file=0,count=2,file_name=BW.CUB`；`READY=1`；view 0/1 都等于自定义表 |
| display | 选 DISPLAY ONLY，退出菜单，S1/S2 拍照 | `mode=1,...,file_name=BW.CUB`；`READY=1`；view 1 等于自定义表，view 0 保持 OFF 零基线 |
| folder_file | 选 STILLS+DISPLAY → LUT FOLDER=LT2 → LUT FILE=PORTRA.CUB | 重新扫描后 `folder=1,folder_name=LT2,file=1,file_count=2,file_name=PORTRA.CUB`；最终表逐节点匹配 LT2/PORTRA 的 warm 图案（不是 LT1 或 BW） |

此外 `test_lut_emulator.py` 从旧的 `LUT.CFG` 路径改为通过同一菜单选择
`STILLS + DISPLAY`，并回归：

- 默认 17³ warm / 真实 33³ `BW.CUB`（970,388 B，1846 个灰阶值，view 1 匹配）；
- 科学计数法 16³ identity；
- 非法尺寸 `LUT_3D_SIZE 10`（错误 -2，不发布，只读一次）；
- 语法错误 `LUT_3D_SIZE 16abc`（错误 -3，不发布，只读一次）；
- 空 LT1、旧根目录 `LUT.CUB`（均 `PARSE_RC=-42`，不发布）；
- 模式保持 OFF（`PARSE_RC=-41`，不加载）。

其他回归在同一镜像通过：`verify_xt4_hooks.py`（10 trampoline + 16 direct BL +
1 fixed patch）、`test_hotswap_sdota.py`、`test_hotswap_emulator.py`（Slot B 提交）。

当前 v17 镜像（已写入当前卡并真机冷启动运行）：

```text
FFBOOT.BIN  SHA-256 88c96fe26c182018364b7f7dc0675e1fce313fc52c707694412707e68243622b
FFINIT.BIN  SHA-256 2e0c8f3c8dc19652eb8540ae6d4fe972729d808a1c17ab4ecac053404349ba5a
HOTSWAP.BIN SHA-256 b77ca0a442b7f7bbd22a4f4dbfeee46f36286cb70427712f61036df395f1dfbd
```

## 6. 仍需真机验证 / 已知限制

1. **真机菜单确认**：v17 已真机冷启动成功；仍需人工确认 IMAGE QUALITY 中三行正常、`LUT FILE` 显示卡上真实文件名、选择后无需重启即生效并实际出图。
2. **真实画面与拍摄**：分别测试 `OFF`、`DISPLAY ONLY`、`STILLS + DISPLAY`，
   确认 `DISPLAY ONLY` 只改变取景/显示、静帧照片保持原厂；测试 LT1/LT2 切换、
   文件排序、≤64 个文件、无卡/空文件夹、卡移除后的安全降级。
3. 启动默认固定为 `OFF / LT1 / 排序后第一个文件`；菜单选择保存在 RAM，
   重启/冷启动后不持久化。若以后需要保存选择，需要另行实现卡上配置持久化。
4. 扫描只查 `A:` 卡；每次文件夹最多 64 个 `.CUB`，目录项最多遍历 128 个。
   只在 `hs_task` 中扫描（网络轮询期间不抢占），不会在菜单 hook 里阻塞。
5. 共享块位于 LUT 模块 BSS 保留区 `0x0450FF00`，与控制器 BSS 分离；若未来
   改变两端布局，必须同步更新 `lut_menu_shared.h`、两个链接脚本和断言。
6. **远程更新状态**：旧整包 SD_OTA（cmd=3）不再推荐；推荐 4 KiB 页差分（cmd=4），已真机验证 v16→v17（24,728 字节、6 页、status=0，冷启动 `0xBD a=0x00111601`，卡 `verifyVolume` OK）。**卡上实际目录项必须是 `FFBOOT.BIN` / `FFINIT.BIN` 大写**，否则会触发原厂 FileX 的 exFAT NameHash 写回 bug。详见 [SD-OTA-AND-DELTA.md](SD-OTA-AND-DELTA.md)。
