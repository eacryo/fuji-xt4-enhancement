# 在 FujiMod 模拟器上运行 X-T4 2.12

本文记录本仓库在 2026-12-28 实际执行的模拟器路径。它是 **application-start
路径**：把补丁后的 `ffboot.bin` 作为应用镜像加载，使用官方 loader handoff 和
NOR；**不是** ROM 复位 → `ffinit.bin` → SD 卡的完整冷启动路径，因为当前拿到的
发布包/本地文件里没有 X-T4 boot ROM（catalog 里也注明 X-T4 boot ROM 未实际读取）。

## 1. 取得模拟器

```sh
mkdir -p /tmp/fujimod-cli/extracted
gh release download build-8d76ec91bf10592900365a7504f3b33eac7cf0aa \
  -R openfugaku/openfugaku-tools \
  -p fujimod-cli-macos-arm64.tar.gz -D /tmp/fujimod-cli
tar -xzf /tmp/fujimod-cli/fujimod-cli-macos-arm64.tar.gz -C /tmp/fujimod-cli/extracted
/tmp/fujimod-cli/extracted/bin/fujimod-emulator --help
```

本机使用的是 macOS arm64 CLI，`engine=unicorn`。官方 `FWUP0024.DAT`（sha256
`853d273b5603d3a2b93493f0ebd6a762b0b4b6bdc70317777775ae5f8ed93bc5`）放在
`/Users/ceres/Downloads/FWUP0024.DAT`。

## 2. 生成官方 settings 状态和 NOR

只有官方 catalog application start 会放置 X-T4 的 profile header；给它设置
`settings: {"language":"en","setup":"done"}`，可跳过一次开机的语言/设置向导。
运行 5 个 guest 秒并保存 handoff、NOR：

```sh
mkdir -p /tmp/xt4-emu
/tmp/fujimod-cli/extracted/bin/fujimod-emulator boot \
  --camera '{"body":"xt4","firmware":"2.12","firmware_files":{"update":"/Users/ceres/Downloads/FWUP0024.DAT"},"settings":{"language":"en","setup":"done"},"engine":"unicorn"}' \
  --seconds 5 --wall-seconds 120 \
  --output /tmp/xt4-emu/official \
  --dump 0x10AEC:0x5D0 \
  --save-nor /tmp/xt4-emu/official-nor.bin
```

得到：

- `/tmp/xt4-emu/official-nor.bin`（64 MiB 的 NOR 状态）
- `/tmp/xt4-emu/official/dump-10aec.bin`（1,488 字节 loader handoff）

`official-nor.bin` 不只是原始 DAT 的解码结果，它包含官方运行后写出的 profile
journal；不要用未写 settings 的 NOR 代替。

## 3. 用 application plan 加载补丁后的 ffboot

先构建镜像（输出目录必须不存在）：

```sh
cd /Users/ceres/IdeaProjects/fuji-xt4-face
sh build_arm.sh
python3 tools/build_xt4_image.py \
  --ffboot /tmp/xt4-sdboot/normal/ffboot.bin \
  --ffinit /tmp/xt4-sdboot/normal/ffinit.bin \
  --elf build/af3.elf \
  --output /tmp/xt4-emu/default-image
```

生成 plan/camera JSON（把这里的 `ffboot` 路径换成你的构建输出）：

```sh
python3 - <<'PY'
import hashlib, json
from pathlib import Path

base = Path("/tmp/xt4-emu")
ffboot = Path("/tmp/xt4-emu/default-image/ffboot.bin")
handoff = base / "official/dump-10aec.bin"
core = [["Pc", 358060], ["Pstate", 211],
        [{"Arm32": {"R": 0}}, 19468484],
        [{"Arm32": {"R": 1}}, 68332]]
plan = {
    "configuration_id": "xt4-212",
    "flash": "/tmp/xt4-emu/official-nor.bin",
    "images": [
        {"address": 0, "file": str(ffboot),
         "sha256": hashlib.sha256(ffboot.read_bytes()).hexdigest()},
        {"address": 0x10AEC, "file": str(handoff),
         "sha256": hashlib.sha256(handoff.read_bytes()).hexdigest()},
    ],
    "board": {"kind": "xp4", "registers": [core, core, core, core],
              "labels": [358060, 19468484]},
}
(base / "default-plan.json").write_text(json.dumps(plan, indent=1) + "\n")
camera = {
    "body": "xt4", "firmware": "2.12",
    "firmware_files": {"update": "/Users/ceres/Downloads/FWUP0024.DAT"},
    "application_plan": "/tmp/xt4-emu/default-plan.json",
    "engine": "unicorn",
}
(base / "default.camera.json").write_text(json.dumps(camera, indent=1) + "\n")
PY
```

运行并转储 AF BSS：

```sh
/tmp/fujimod-cli/extracted/bin/fujimod-emulator boot \
  --camera /tmp/xt4-emu/default.camera.json \
  --seconds 40 --wall-seconds 240 \
  --output /tmp/xt4-emu/default-run \
  --dump '0x4340000:0x18F195;0x89B000:0x1000'
```

成功的判据：退出码 0；输出目录有 `latest-bank1.png`；
`0x4340000..0x44CF195` 中有约 39 个非零字节，BSS 偏移 `0x150` 处有
`00 07 ff 0f 01 00 ...` 的请求初始化模式；日志里 `failure: null`、
`unmodeled_system: []`。

## 4. 日志变体

用 `--elf build/af3-log.elf --logger-elf build/logger.elf` 构建日志镜像，重复
第 3 步并额外保存虚拟卡：

```sh
/tmp/fujimod-cli/extracted/bin/fujimod-emulator boot \
  --camera /tmp/xt4-emu/log.camera.json \
  --seconds 15 --wall-seconds 200 \
  --output /tmp/xt4-emu/log-run \
  --save-card /tmp/xt4-emu/log-card.img \
  --dump '0x4340000:0x18F195;0x44D0000:0x9000;0x89C000:0x1000'
```

截至 2026-12-28，实际运行结果是：task result 0、active 1，虚拟卡上出现
`A:\AF000001.LOG`，大小 1024 字节，含 `#AFLOG` 会话头和一条 AFD4 事件；
open/seek/write/close 均返回正常值。

## 5. 完整 ROM/SD 冷启动需要什么

若要验证真正的 `ffinit.bin` + `ffboot.bin` SD 冷启动，需要：

- X-T4 2.12 boot ROM，SHA-256
  `2a8b69986dd3fad0b73808c44e0834fa95c7b4e4f84e6c8664d4b0a82f7b24a4`；
- 在 camera JSON 的 `firmware_files.boot_rom` 指向该文件；
- `sd_card.files` 中放根目录的 `ffinit.bin` 和 `ffboot.bin`；
- 使用 `fujimod-emulator boot --camera ...`，让 ROM 从 SD 卡加载第一级。

这条路径尚未在本仓库运行。当前已验证的 AF 搜索钩子也只到初始化阶段；
模拟器的 X-T4 控制输入/对焦动作尚未实现，无法在这里完成半按快门/AF-ON 的
实际对焦调度测试。

## 6. 已知边界

- 模拟器的虚拟 SD、任务调度和文件 API 是模型实现，不等价于 X-T4 硬件。
- `0x04340000`/`0x044D0000` 新 BSS 在原厂模拟器 40 秒运行中未被触碰，但不代表
  所有相机模式或真机内存权限都安全。
- 不要把这些镜像放进真实相机；更不要刷写机内闪存。
