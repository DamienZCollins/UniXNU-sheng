# sheng 的 8 GB 单 macOS 维护分支

这里只维护已安装 macOS 27.3（26C5035r）的小米平板 6S Pro 12.4，代号 `sheng`。日常只选 **Boot**。首次安装、多系统和其他内存型号不在这个分支的构建范围内。

[变更记录](CHANGELOG.md) · [全部 PR 与 issue 的审查](reports/upstream-review-20261231.md) · [上游项目](https://github.com/UniXNU/UniXNU-sheng)

## 与上游的差异

| 项目 | 维护方式 |
| --- | --- |
| `main` | 跟踪上游。2026-12-31 对齐 `d08f67e1`，与 v1.1.2 相同。不要用此分支构建日用镜像。 |
| `sheng-8g-v112-aks-defaults-20261231` | 8 GB 维护分支。以 `2a3fb9c` 为共同起点，整合 AKS 默认参数、只读诊断及温控分支的保护逻辑和工具。 |
| `sheng-8g-v112-thermal-20261231` | 保留实验历史。两笔提交已合入维护分支，旧打包流程由现有维护脚本接替。 |
| 构建目标 | 8 GB RAM，16 KiB CPU 页，4 KiB GPU 页，NativeMetal。固定配套源码，见 [companion-pins.toml](configs/companion-pins.toml)、`feeds.toml` 和 `unixnu.lock`。 |
| 已安装系统 | 沿用安装时的原始 Data 种子。默认 `aks-sls=3 aks-keybag=1 aks-data-identity=1`。不重新生成种子，不改身份。 |
| 产物 | 仅 `boot-8gb.img` 和 `boot-8gb.img.sha256`。固件菜单只留 Boot、Restart、Power off，默认 Boot。 |

### 哪些改动进入了哪个版本

| 版本 | 包含的改动 | 验证范围 |
| --- | --- | --- |
| [原始成功构建 `2a3fb9c`](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52713372406) | v1.1.2、14 项板级适配、Wi-Fi 扫描修正、[蓝牙驱动 #12](https://github.com/UniXNU/QcaBluetooth/pull/12)、提前准备指纹固件。旧参数为 `aks-keybag=0`，未传 `aks-sls`。 | 8 GB 构建成功。Sheng Desk 单独打包。 |
| RC1 | 复用上行的内核和固件，以 `6e91b2f` 的参数重打包，移除初始化菜单。 | 一次临时启动到桌面。 |
| 整合后的维护源码 | 保留 RC1 的启动参数。加入 USB-C 接口过热时的采样丢失保护、Sheng Power、充电诊断和离线帧日志修正。 | 主机测试。驱动改动需要重新编译内核，复现 RC1 不会带入这些改动。 |

14 项适配分为外接显示与面板（#247、#301、#302、#316、#332、#371、#380）、按键和无线（#260、#280、#333、#373）、温度读数和构建稳定性（#319、#324、#327）。[整合说明](reports/8gb-macos-integration.md)列出各项来源和移植范围。#301 提供可选的 60/120 Hz 面板时序，默认 120 Hz。桌面合成帧率需单独测量。

相对上游 v1.1.2，设备子模块只有 `drivers/QcaBluetooth` 改变。UniXNU、NativeMetal、UEFI、SM8550 和其余设备驱动沿用上游固定版本。维护分支已恢复上游的 AKS 选项，`board.toml` 保留的差异是矩形屏幕的显示描述。

### 两个独立工具

- [Sheng Desk](tools/sheng-desk/README.md) 提供屏幕键盘入口、限时保持唤醒和状态摘要。
- [Sheng Power](tools/sheng-power/README.md) 显示电池与接口温度、CPU 负载和电源模式。切换低功耗与标准模式需要用户确认和本机管理员授权。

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

源码构建使用原安装的固定参数。不要用不同安装的 boot 或 Data 种子替换输入。校验未通过时先查清差异，不能跳过保护。

### GitHub Actions

在 [package.yml](.github/workflows/package.yml) 手动选择整合分支。工作流限定 fork 和分支，其他分支的同名上游流程不受这份配置保护。构建不会向设备发送命令。

1. 首先从本 fork 同分支已经成功的维护构建读取原始种子，找不到时核对固定的历史归档。归档和种子分别校验 SHA256。
2. 归档已过期时，可由仓库所有者提供名为 `SHENG_SEED_URL` 的临时私有 HTTPS 直链密钥。仅恢复步骤读取，拒绝重定向和不匹配的种子。不要把链接放进仓库、公开附件或调度参数。输入不可用时构建停止。
3. 运行主机检查，在临时目录编译并自测两个独立工具。编译 8 GB 镜像，校验构建清单、v4 封装、菜单、启动参数、种子和其余七个文件，最后只上传镜像与校验文件。下载后再次运行 `verify`。

2026-12-31 GitHub 拒绝调度，返回 HTTP 422。当前打包工作流停用，尚无本轮云端成功记录。恢复后应先确认调度针对整合分支，再核对完整构建日志与下载内容。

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

`user_charge_limit` 是用户设置。`target_pct` 是驱动生效目标，`smart_active=1` 表示驱动报告暂停充电，`limit_fault` 记录限充控制故障。用户上限为 0 而目标为 60 且暂停生效时，可对照 [温控策略](package/ThermalPolicy.h) 的自动旁路逻辑。这里的 60 是策略目标，不是当前电量。冷却后再次采样，比较 `charger-thermal: v`（估算表面温度，毫摄氏度）、限充状态和净电流。单次读数无法还原触发温度，不要关闭保护做验证。

在有 Bash 和 awk 的主机上运行 `python3 scripts/check-maintenance-sample.py`，可离线验证充电标志解码和输出字段过滤。
