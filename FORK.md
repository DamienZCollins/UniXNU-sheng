# sheng 的 8 GB 单 macOS 维护分支

这里只维护已安装 macOS 27.3（26C5035r）的小米平板 6S Pro 12.4，代号 `sheng`。日常只选 **Boot**。首次安装、多系统和其他内存型号不在这个分支的构建范围内。

[建议开发顺序与验收条件](reports/8gb-development-order.md) · [变更记录](CHANGELOG.md) · [历史 PR 与 issue 审查](reports/upstream-review-20261231.md) · [上游项目](https://github.com/UniXNU/UniXNU-sheng)

## 与上游的差异

| 项目 | 维护方式 |
| --- | --- |
| `main` | 跟踪上游。2026-12-31 对齐 `d08f67e1`，与 v1.1.2 相同。不要用此分支构建日用镜像。 |
| `sheng-8g-v112-aks-defaults-20261231` | 8 GB 维护分支。以 `2a3fb9c` 为共同起点，整合 AKS 默认参数、只读诊断及温控分支的保护逻辑和工具。 |
| 温控分支（已删除） | 两笔提交已合入 `d1648bd`，可从该提交追溯实验历史。 |
| 构建目标 | 8 GB RAM，16 KiB CPU 页，4 KiB GPU 页，NativeMetal。固定配套源码，见 [companion-pins.toml](configs/companion-pins.toml)、`feeds.toml` 和 `unixnu.lock`。 |
| 已安装系统 | 沿用安装时的原始 Data 种子。默认 `aks-sls=3 aks-keybag=1 aks-data-identity=1`。不重新生成种子，不改身份。 |
| 最终产物 | `boot-8gb.img`、`boot-8gb.img.sha256` 和 `boot-8gb.json`。固件菜单只留 Boot、Restart、Power off，默认 Boot。 |

### 哪些改动进入了哪个版本

| 版本 | 包含的改动 | 验证范围 |
| --- | --- | --- |
| [原始成功构建 `2a3fb9c`](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52713372406) | v1.1.2、14 项板级适配、Wi-Fi 扫描修正、[蓝牙驱动 #12](https://github.com/UniXNU/QcaBluetooth/pull/12)、提前准备指纹固件。旧参数为 `aks-keybag=0`，未传 `aks-sls`。 | 8 GB 构建成功。Sheng Desk 单独打包。 |
| RC1 | 复用上行的内核和固件，以 `6e91b2f` 的参数重打包，移除初始化菜单。 | 一次临时启动到桌面。 |
| `d1648bd` | 保留 RC1 的启动参数，合入接口温度缺样保护、Sheng Power、充电诊断和帧日志解析修正。 | 主机测试。 |
| 当前维护源码 | 加固睡眠取消、限流回包、过期数据和 Wi-Fi 扫描，增加内核版本标识、构建记录和槽位只读检查。 | 主机测试。驱动改动需要重新编译内核，复现 RC1 不会带入新代码。 |

14 项适配分为外接显示与面板（#247、#301、#302、#316、#332、#371、#380）、按键和无线（#260、#280、#333、#373）、温度读数和构建稳定性（#319、#324、#327）。[整合说明](reports/8gb-macos-integration.md)列出各项来源和移植范围。当前配置固定 120 Hz。#301 的切换线程要求同时配置 `panel-hz` 和 `vsync=60`，默认不启动。桌面合成帧率需单独测量。

相对上游 v1.1.2，设备子模块只有 `drivers/QcaBluetooth` 改变。UniXNU、NativeMetal、UEFI、SM8550 和其余设备驱动沿用上游固定版本。维护分支已恢复上游的 AKS 选项，`board.toml` 保留的差异是矩形屏幕的显示描述。

### 两个独立工具

- [Sheng Desk](tools/sheng-desk/README.md) 提供屏幕键盘入口、限时保持唤醒和状态摘要。
- [Sheng Power 1.1](tools/sheng-power/README.md) 显示温度、负载和电源模式。旧内核（含 `2a3fb9c` 和 RC1）缺少温度采样时间，应用隐藏电池温度并保持只读。新内核上切换模式需要有效读数、用户确认及管理员授权。切回标准模式仍是本次启动的手动选择，重启后才恢复自动策略。

两个工具都不会随 boot 自动安装。需要应用时，在装有 Xcode 的 Mac 上从仓库根目录分别构建。

```bash
bash tools/sheng-desk/build.sh "$PWD/../artifacts/apps"
bash tools/sheng-power/build.sh "$PWD/../artifacts/apps"
```

## 先确定构建方式

- 复现 RC1 用 Windows 重打包。这个步骤使用已经编译的固件和内核。修改驱动或更新子模块后，请走源码构建。
- 验证新代码用 macOS 源码构建。本地脚本和 GitHub Actions 共用入口。源码版本与输入固定，生成的设备树可能含随机种子，每次应独立计算摘要。参见 [UniXNU 载荷说明](https://unixnu.com/concepts/payload)。
- 原安装的 `data.dbr` 是构建输入。它无法恢复平板上的个人文件。将它、原始 boot、参数备份和验收日志保存在仓库外，切勿提交到 Git。

### Windows 复现 RC1

在本仓库根目录用 PowerShell 执行。需要 Python 3.12 及 [原始成功构建](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52713372406) 的 8 GB boot，脚本会校验精确摘要。存档过期时只能用已有的可信副本。选择一个尚不存在的输出目录。

```powershell
py -3.12 -m venv ..\.venv
$python = '..\.venv\Scripts\python.exe'
& $python -m pip install --only-binary=:all: -r scripts\maintenance-requirements.txt
& $python scripts\maintenance-boot.py repack ..\private\reference-2a3fb9c\boot-8gb.img --out ..\artifacts\rc1-repeat
& $python scripts\maintenance-boot.py verify ..\artifacts\rc1-repeat\boot-8gb.img
Get-FileHash -Algorithm SHA256 -LiteralPath ..\artifacts\rc1-repeat\boot-8gb.img
```

RC1 共 71,995,392 字节。相同 Windows 环境下两次输出逐字节一致，SHA256 为 `725414134021542044ad7b21120e2bc619a9bc9e9bae159670886f7dea45feea`。原包 `2a3fb9c` 的 AKS 参数不同，不能当成当前系统已验证的回退镜像。

### 从原归档恢复构建输入

原构建归档已过期。若保留了未经改动的原始 ZIP，可以在上面创建的 Python 环境里离线恢复种子。存放位置必须在仓库外，脚本校验归档、镜像、文件清单和种子，只创建新文件。不要将种子、未加密的 boot 或归档上传至公开仓库。

```powershell
New-Item -ItemType Directory -Force -Path ..\private | Out-Null
& $python scripts\maintenance-boot.py restore ..\private\data.dbr --from-archive ..\private\images-macos-16k-8gb.zip
& $python scripts\maintenance-boot.py check-seed ..\private\data.dbr
```

### macOS 从源码构建

在干净的 macOS 构建机上安装 Xcode 26、Python 3.12、Homebrew、Rust 和交叉编译工具。按 [上游构建说明](https://unixnu.com/building) 准备 SDK、固件和运行时输入。依赖及 EFI 链接器检查见 [托管构建机准备脚本](scripts/prepare-maintenance-host.sh)，该脚本只在 Actions 运行。本地需要可用的 `CLANG_BIN` 目录，含 clang、llvm-lib、llvm-rc、llvm-nm、llvm-objcopy 和 lld-link。把构建目录与正在工作的源码分开。

从整合分支的全新检出目录执行。以下命令只在同级目录不存在时克隆配套仓库。已有仓库须自行保持在固定版本，构建入口会核对版本、子模块和已跟踪文件的改动。

```bash
set -eu
git submodule update --init --recursive
python3.12 -m venv ../.venv-sheng
. ../.venv-sheng/bin/activate
python3 -m pip install --only-binary=:all: -r scripts/maintenance-requirements.txt
python3 - <<'PY'
import pathlib, subprocess, tomllib
pins = tomllib.loads(pathlib.Path("configs/companion-pins.toml").read_text())["companion"]
for item in pins.values():
    repo = item["repository"]
    dest = pathlib.Path("..") / repo.split("/")[-1]
    if dest.exists():
        continue
    subprocess.run(["git", "clone", "--no-checkout", "https://github.com/" + repo + ".git", dest], check=True)
    subprocess.run(["git", "-C", dest, "checkout", "--detach", item["commit"]], check=True)
    subprocess.run(["git", "-C", dest, "submodule", "update", "--init", "--recursive"], check=True)
PY
python3 scripts/maintenance-boot.py check-seed ../private/data.dbr
bash scripts/build-maintenance.sh ../private/data.dbr ../artifacts/source-candidate
python3 scripts/maintenance-boot.py verify ../artifacts/source-candidate/boot-8gb.img
```

源码构建使用原安装的固定参数。不要用不同安装的 boot 或 Data 种子替换输入。**只使用指定的最终输出目录。** 中间目录 `out/.../boot/` 中的同名文件可能仍含初始化菜单。

### 识别构建和实际启动的内核

发布前校对上游构建报告、8 GB 固件定义、机型、页配置、固件、设备树及实际装入的载荷。最终校验检查完整菜单、七个命名文件、指纹固件、两个可执行服务副本和内核标识。清单随镜像一同传递，无法独立证明来源。用可信构建日志中的 **40 位设备仓库提交** 和 **64 位最终镜像摘要** 再核对一次。

```bash
python3 scripts/maintenance-boot.py verify ../artifacts/source-candidate/boot-8gb.img \
  --expected-commit "$SOURCE_COMMIT" --expected-sha256 "$IMAGE_SHA256"
```

在已经启动的平板 macOS 终端可只读查询 `sysctl -n kern.unixnu_sheng_build`。新维护内核返回 `sheng/26C5035r/8gb/16k/<完整提交>`，可与 `boot-8gb.json` 的 `kernel_commit` 对照。旧版缺少该接口。RC1 的内核仍是 `2a3fb9c`，不会被标成新编译版本。校验器只为已知摘要的旧 RC1 允许缺少 JSON。

### GitHub Actions

截至 2026-12-31，打包工作流仍为停用状态。本轮仅验证了本地逻辑。若日后恢复调度，仅使用[维护分支流程](.github/workflows/package.yml)。若出现 `init_data`、其他内存型号或系统选择，请停止并核对分支，`main` 上的通用流程没有本分支的限制。

- 应用任务单独编译、自测 Desk 和 Power。归档 `sheng-apps` 只包含两个应用 ZIP，保留 7 天，不读取安装输入。
- 未设置仓库变量 `SHENG_BOOT_RECIPIENT` 时跳过镜像任务。需要云端构建时，使用本机 [age](https://age-encryption.org/) 密钥对的单个 `age1…` **公钥**。私钥留在本地。另将指向原始 `data.dbr` 的私有、临时 HTTPS 直链保存到 Actions secret `SHENG_SEED_URL`。只在恢复步骤读取，禁止重定向，摘要不符时停止。
- 镜像任务只上传 `sheng-8gb-encrypted`，保留 1 天。下载 GitHub 归档，提取其中的 `sheng-8gb.tar.age`，在仓库外的私有目录解密到新文件。核对 tar 内只有上述三个文件后再解包并使用独立摘要验证。任何情况下都不要上传私钥。

```bash
age -d -i "$AGE_IDENTITY" -o sheng-8gb.tar sheng-8gb.tar.age
tar -tf sheng-8gb.tar
```

### A/B 状态只读检查

优先读取已有的单次 Fastboot 文本快照。快照需要 `product`、`is-userspace`、`unlocked`、`current-slot`，以及 a、b 各自的 `slot-successful`、`slot-unbootable` 和 `slot-retry-count`。原始内容仅留在本地。

```bash
python3 scripts/maintenance-slots.py --snapshot ../private/slots.txt
```

仅当设备已经处于引导加载器 Fastboot 且明确选定它时，才使用 `--serial` 代替 `--snapshot`。脚本只执行指定设备的十项 `getvar`，不重启、切槽或改写分区。退出码 0 表示活动槽已有成功标记，1 表示活动槽未确认、已耗尽或不可启动，2 表示信息不全、冲突或设备条件不符。已有成功标记时，单看剩余次数为零不能判定耗尽。结果不能替代冷启动验收。参见 [AOSP 变量定义](https://source.android.com/docs/core/ota/ab/ab_implement) 与 [同机型报告 #379](https://github.com/UniXNU/UniXNU-sheng/issues/379)。

## 每次更新与真机验收

1. 抓取 `upstream/main`，记录原分支头并创建备份分支。主线只快进。将主线合入整合分支时逐文件记录冲突、选择和验证依据。独立审查新增 PR 的实际差异、依赖和硬件适用条件。
2. 修改任何 boot 参数前，备份原镜像、菜单和配置。涉及身份、序列号、AKS identity 时停下来单独确认。禁止初始化、软件更新、回锁和其他机型固件。
3. 检查 `git diff --check` 和 `python3 ../UniXNU/scripts/porting-record.py check --device . --base origin/main`，运行受影响模块的测试。离线帧日志回归用 `python3 scripts/check-sheng-frame-timing.py`。
4. 核对唯一目标、`product=sheng`、当前槽、解锁状态、电量和槽重试信息，以及候选文件的绝对路径、大小和 SHA256。任何结果异常都先停止。首次验证只用 `fastboot -s <目标设备> boot <已核验的镜像路径>`，菜单只选 Boot。
5. 分开记录到达桌面、触控与存储、冷启动、Wi-Fi、蓝牙键盘、插拔充电、合盖再开盖、电源键唤醒、已有 Apple 账户和 WindowServer CPU。临时启动不代表冷启通过。A/B 成功标记仍待修复，避免用反复重启做压力测试。
6. 在平板 macOS 终端运行 `bash scripts/maintenance-sample.sh`。它只读取摘要，测量 CPU 时丢弃首个采样，再采 15 次。记录空闲或交互场景、供电方式和时间。屏幕熄灭与系统进入睡眠分别看背光和 sleep 计数。只在本地保留原始诊断。
7. 此流程止于临时验证。将来写入需要重新完成预检、通过真机清单、保存已验证的回退镜像并确认写入范围。不能把临时启动成功当作写入授权。

### 判断充电状态

`battery: ma` 是电池净电流，正值表示电量流入。先看 `charger: on` 和 `battery: usb`，再看电池净电流。插上电源后仍有净放电可能是输入不足。`w` 是适配器报告的能力，不能当作实测功率。

| 字段 | 含义 |
| --- | --- |
| `user_charge_limit`、`requested_pct` | 用户设置和驱动请求。自动旁路可能在用户上限为 0 时请求 60%。 |
| `smart_configured`、`smart_readback_nonzero` | 记录的策略状态和设备属性读回。两者都不能单独证明已经停充。 |
| `charge_inhibited`、`limit_fault` | 当前快照中的驱动停充判断与控制故障。结合在线状态、电池净电流和目标值解读。 |
| `requested_fcc_ma`、`acked_fcc_ma` | 驱动请求的电池充电电流上限和收到应答的值，单位 mA。两者均非实际输入电流。 |
| `temp_age_ms`、`temp_status` | 最近一次匹配的有效电池温度距今的毫秒数和时效。外接电源超过 25 秒、电池供电超过 80 秒按过期显示。 |

旧内核缺少新增字段时，摘要标为 `legacy`，不可判定的值显示 `unknown`。必需组读取或解析失败会保留其他组，显示 `unavailable` 或 `invalid`，退出码为 1。不要以单次温度读数推断原因或人为升温验证保护。

在有 Bash 和 awk 的主机上运行 `python3 scripts/check-maintenance-sample.py`，可离线验证充电标志解码和输出字段过滤。
