# sheng 的 8 GB 单 macOS 维护分支

这里只维护已安装 macOS 27.3（26C5035r）的小米平板 6S Pro 12.4，代号 `sheng`。日常只选 **Boot**。首次安装、多系统和其他内存型号不在这个分支的构建范围内。

[建议开发顺序与验收条件](reports/8gb-development-order.md) · [本轮验证范围](reports/sheng-8gb-maintenance-validation.md) · [变更记录](CHANGELOG.md) · [历史 PR 与 issue 审查](reports/upstream-review-20261231.md) · [上游项目](https://github.com/UniXNU/UniXNU-sheng)

## 稳定版与 OTA 研发版

稳定版 [`main` 的构建 #42](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52995597277) 对应 `dbe4e1f`。8 GB 镜像和桌面三件套都已通过云端构建。该镜像没有 OTA 引导模块。成功出包与真实冷启动、无线连接、账户和触控笔验收分开记录。

研发版 `dev` 的 [OTA 说明](ota/README.md)涵盖[桌面更新](tools/sheng-ota/desktop.zh-CN.md)、[内核首次启用](ota/BOOTSTRAP.md)和[发布工具](tools/sheng-ota/README.md)。日常板端更新只替换已签名的启动载荷。首次启用要另行准备经过验证的固定引导镜像、外部备份和独立恢复环境。现有 `2a3fb9c` 或本次稳定版都不能直接进入内核暂存流程。当前只完成了离线模拟和源码检查。

## 与上游的差异

| 项目 | 维护方式 |
| --- | --- |
| `main` | 8 GB 稳定版。当前以 `e164219` 的设备、驱动、工具和维护脚本为基线，手动触发云构建。 |
| `dev` | 板端更新及其他研发。稳定工作流拒绝此分支。上游通过 `upstream/main` 单独追踪。 |
| 原维护分支（已合并删除） | 从 `2a3fb9c` 到 `e164219` 的历史已保留在 `main` 和 `dev`。包含 AKS 默认参数、只读诊断、温控保护和 A/B 恢复工具。 |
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
| `14c2eed` | 加固睡眠取消、限流回包、过期数据和 Wi-Fi 扫描，增加内核版本标识、构建记录和槽位只读检查。 | 主机测试。 |
| 本轮维护源码 | 接入开放网切换修复、M80p 触控笔试验、旋转与色温、外接显示回退、录放分离、相机、底层热保护、Apple 服务分层诊断和 A/B 一次性修复。 | 主机模拟与历史输入核对。新代码尚未完整编译或实机验收。复现 RC1 不会带入新驱动。 |

早期 14 项适配分为外接显示与面板（#247、#301、#302、#316、#332、#371、#380）、按键和无线（#260、#280、#333、#373）、温度读数和构建稳定性（#319、#324、#327）。[原整合说明](reports/8gb-macos-integration.md)列出当时的来源和范围。现在默认仍为 120 Hz 和四层合成。新增 `panel-auto=1` 可选择 60/120 Hz 动态节拍。真实面板状态与桌面新画面速率需分开验收。

相对上游 v1.1.2，四个设备子模块变更为 `QcaBluetooth ce1e365`、`QcomDwc3 2727fde`、`ShengHidInput 49c3721`、`ShengNovatekTouch bde30ec`。UniXNU、NativeMetal、UEFI 和 SM8550 仍使用固定版本。维护构建核对七个驱动引用，另在临时目录应用经过摘要核对的板级改动。沿用上游的 AKS 启动选项与本机原始安装种子。

### 日用工具与可选试验

- [Sheng Desk 1.2](tools/sheng-desk/README.md) 统一菜单栏，内嵌独立的 Power 应用。可查看运行版本、存储状态、无线和笔的计数，开启桌面焦点键盘、自动旋转、环境色温或保持唤醒 20 分钟。登录和锁屏仍使用系统辅助功能键盘。
- [Sheng Power 1.2](tools/sheng-power/README.md) 显示电池、USB-C、CPU、GPU、内存温度及热压力。旧内核缺少电池采样时间，保持只读。切回标准模式还需完整、新鲜的芯片读数，模式切换始终经过用户确认和系统授权。手动策略持续到重启。
- [桌面工具](tools/README.md) 包含开放网络、Apple 服务、睡眠和运行文件核对，以及计算和 Linux 客机工具。普通开放网无需启用企业认证。详细记录见[无线排查](reports/sheng-open-wifi-26C5035r.md)。
- [离线恢复与临时试验](tools/sheng-recovery/README.md) 支持十种单项选择。每种试验都从同一份已验证的新编译基础包生成，不能叠加或代替日用镜像。笔、自动降刷、DP 缩放、后摄对焦等默认未开启。
- [视频硬编码](tools/sheng-video/README.md) 需要单独选择 `--encoder` 或工作流的 `encoder-experiment`。默认维护构建只保留解码路径。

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

稳定打包只接受 `main` 上的手动请求。默认选择 `tools`。研发版不参与此工作流。

- 工作流只接受手动选择。默认 `tools` 生成两个独立的临时签名应用 ZIP 及白名单纯文本 `Sheng-Tools.zip`，保留 7 天。应用任务不读取安装种子。
- 只有 `maintenance` 和 `encoder-experiment` 请求镜像。先校验 `SHENG_BOOT_RECIPIENT` 的 age 收件公钥。原始 Data 只在内存中提取并加密传输，临时安装输入使用独立于本机收件密钥的密钥。工作流从受限 GitHub 资产的临时地址 `SHENG_SEED_URL` 读取密文，使用仅本次传输的 `SHENG_SEED_AGE_IDENTITY` 解密并核对原种子摘要。有效输入不得在任务日志中打印。任务不上传明文，失败诊断同样加密。
- 镜像任务只上传 `sheng-8gb-encrypted`，保留 1 天。下载 GitHub 归档，提取其中的 `sheng-8gb.tar.age`，在仓库外的私有目录解密到新文件。核对 tar 内只有上述三个文件后再解包并使用独立摘要验证。任何情况下都不要上传私钥。

```bash
age -d -i "$AGE_IDENTITY" -o sheng-8gb.tar sheng-8gb.tar.age
tar -tf sheng-8gb.tar
```

### A/B 启动次数与成功标记

**先区分两种故障。** 还有剩余次数、原固定系统确实正常时，才考虑一次性成功标记。若已经退回 Fastboot、两槽均为零且均被标记不可启动，[独立紧急工具](tools/sheng-slots/rearm.py)默认只做离线判断。它要求此前独立记录的固定安装、当前选择仍为同槽以及未变更的可信备份。受控恢复只允许引导器重新激活当前已选槽一次，不会宣称已成功启动。长期修复仍要单独确认成功位。

[完整操作边界](tools/sheng-slots/README.md)涵盖已安装的原始 `2a3fb9c` 和新的标准维护构建。成功位有效时零次重试也可正常启动。未成功且重试次数已耗尽，或槽位已标为不可启动时，成功位工具拒绝修改。不要用连续重启消耗剩余次数。

- `slots.py` 负责只读采集、校验和演练。新内核只有独立 `slot-read` 试验才允许管理员按需读取双 GPT 状态。底层和系统盘共用控制器，超时可能中断系统盘访问。日用模式不启用。
- 独立 Linux 恢复工具 `repair.py` 可在前置证据和两份完整启动分区备份齐全、明确授权后，仅设置匹配活动槽的成功位并核对回读。不会切槽、补满次数、改写另一槽或自动重启。此路径只通过模拟，未在本机写入或验证。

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
5. 分开记录到达桌面、触控与存储、冷启动、Wi-Fi、蓝牙键盘、插拔充电、合盖再开盖、电源键唤醒、已有 Apple 账户和 WindowServer CPU。临时启动不能证明冷启通过。本机成功标记和重试计数仍待独立核对。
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
