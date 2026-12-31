# sheng 上游审查记录 · 2026-12-31

本文保留最初审查时的决定。后续维护已重新评估触控笔、旋转、色温、外屏缩放、无线与编码。各项当前接入范围和实机限制见[本轮验证记录](sheng-8gb-maintenance-validation.md)。

审查范围是 [UniXNU-sheng 的开放 PR](https://github.com/UniXNU/UniXNU-sheng/pulls) 和 [开放问题](https://github.com/UniXNU/UniXNU-sheng/issues)。基线为上游 `d08f67e1` 与整合分支 `6e91b2f0`。共 76 个 PR、44 个 issue。

## 本轮决定

- 保留已有 14 项适配。本轮只纳入 [#1](https://github.com/UniXNU/UniXNU-sheng/pull/1)，对应 fork 提交 [b6ae73e](https://github.com/DamienZCollins/UniXNU-sheng/commit/b6ae73e)。它修正 Windows 换行导致的帧日志漏读，不改变平板运行代码。LF、CRLF、混合换行和无末尾换行用例均通过。
- [#294](https://github.com/UniXNU/UniXNU-sheng/pull/294) 暂不合。候选补丁在已检测外接电源的情况下处理软件睡眠温控。先区分亮屏时插线不识别和合盖后电流下降，分别记录 USB、充电器、电流、电芯和限充状态。只有后一种现象复现才单独测试。它与整合分支只在 `porting.toml` 冲突。
- [#385](https://github.com/UniXNU/UniXNU-sheng/pull/385) 仍是草案。它探测不同固件的属性表，无法从机型推断匹配版本。先确认原底层固件及插拔日志。不要硬套 #195 的 OS1 键盘属性、#198 的旧表或 #323 的混合修改。
- [#379](https://github.com/UniXNU/UniXNU-sheng/issues/379) 对应 A/B 启动成功标记。目前没有直接修复该问题的开放板级 PR。[#200](https://github.com/UniXNU/UniXNU-sheng/pull/200) 清理的是正常重启时的 PMIC 原因，不能补写成功标志。[AOSP A/B 说明](https://source.android.com/docs/core/ota/ab/ab_implement)分别定义了成功标志和重试计数。不要用反复切槽代替修复。
- [#350](https://github.com/UniXNU/UniXNU-sheng/issues/350) 的旧版 class 10/11 映射修复已包含在 [AppleKeyStoreState 25b0619](https://github.com/UniXNU/AppleKeyStoreState/blob/25b0619/NativeKeyStoreKeybag.h#L131-L132)。现有账号的未知错误需看错误域和代码。新账号的设备限额提示应单独记录，[Apple 的说明](https://support.apple.com/zh-cn/101661)涉及单台设备一年内设置 iCloud 的账号数量。不更换身份，不动钥匙串，不重复注册。
- [#394](https://github.com/UniXNU/UniXNU-sheng/issues/394) 有另一台 8 GB 设备停在固件画面的报告。该报告的参数和本分支不同，先测桌面可交互性。面板时序、实际提交帧率和 WindowServer 占用需分别采集。

## 分支与冲突

fork 主线从 `68e4e530` 快进 13 个提交至 `d08f67e1`，与 `v1.1.2` 相同。整合分支已经包含上游，实际同步和本次 #1 移植均无内容冲突。#1 的离线分析脚本缺少移植记录归属，已在 diagnostics 下补齐。

下表按审查时的 PR 头提交与 `6e91b2f0` 运行 `git merge-tree --write-tree --name-only --no-messages` 预检。没有检出或执行未选 PR。60 个 PR 直接合并会冲突，其中 22 个只冲突移植记录。此列仅说明 Git 预检结果，不能证明 ABI、依赖或真机可用。已适配项是按功能移植，重复整合仍可能冲突。大范围旧分支只列前四个冲突和总数。部分旧分支引用的外部子模块提交无法抓取，当前固定的 10 个板级子模块均已核验。

## PR 逐项决定

| PR | 提交 | 决定 | 依据 | 预检冲突 |
| --- | --- | --- | --- | --- |
| [#396](https://github.com/UniXNU/UniXNU-sheng/pull/396) | `c761fcc335` | 不合 | 双系统 144 GiB，牵涉 board、打包和工作流，与现有单系统布局冲突。 | `.github/workflows/package.yml`、移植记录 |
| [#395](https://github.com/UniXNU/UniXNU-sheng/pull/395) | `6287200035` | 不合 | 改用 144 GiB 独立分区，现有 userdata 布局不适用。 | 移植记录 |
| [#389](https://github.com/UniXNU/UniXNU-sheng/pull/389) | `31326ea077` | 观察 | 集中管理电源投票，改 27 文件并依赖 ArmCpu #19。需配套验证待机电流、唤醒和各外设。 | 移植记录 |
| [#388](https://github.com/UniXNU/UniXNU-sheng/pull/388) 草案 | `56c1aea52b` | 观察 | 休眠钩子和空 USB 唤醒抑制依赖 QcomDwc3 #8，先独立测睡眠和 USB 回归。 | 无 |
| [#386](https://github.com/UniXNU/UniXNU-sheng/pull/386) 草案 | `4cab7f6014` | 不合 | 面向 27.3.1 26C91 的另一套 ABI，目标固定在 26C5035r。 | 无 |
| [#385](https://github.com/UniXNU/UniXNU-sheng/pull/385) 草案 | `c2a8d630e7` | 观察 | 按固件识别电量计、键盘和充电属性。先确认底层版本及电芯读数，未确认适配国行 306。 | 无 |
| [#380](https://github.com/UniXNU/UniXNU-sheng/pull/380) | `10f40740a2` | 已适配 | 单平面外接 DP 步幅，保持已有移植。 | 移植记录 |
| [#378](https://github.com/UniXNU/UniXNU-sheng/pull/378) | `f381d0c817` | 观察 | 指纹改用内核符号绑定，需要核对 26C5035r ABI 及锁屏回归。无账号登录修复证据。 | 移植记录 |
| [#377](https://github.com/UniXNU/UniXNU-sheng/pull/377) | `6689d60a0c` | 暂缓 | 环境光颜色和 PCC 与当前问题无直接对应，涉及显示色彩和传感器联动。 | 移植记录 |
| [#375](https://github.com/UniXNU/UniXNU-sheng/pull/375) | `baf0fb593a` | 不合 | 双系统存储、UFS 和工作流一并更改，超出范围。 | 无 |
| [#373](https://github.com/UniXNU/UniXNU-sheng/pull/373) | `af9f829a54` | 已适配 | 黑屏电源键唤醒，整合版沿用现有按键边沿。 | 移植记录 |
| [#372](https://github.com/UniXNU/UniXNU-sheng/pull/372) | `3d7ded53b5` | 暂缓 | 改面板时序、触控和亮度，面板 144 Hz 不能证明合成超过 60 Hz。需配套显示覆盖支持。 | 移植记录 |
| [#371](https://github.com/UniXNU/UniXNU-sheng/pull/371) | `a30cae188c` | 已适配 | GPU 节点补充显示枚举信息。 | 移植记录 |
| [#365](https://github.com/UniXNU/UniXNU-sheng/pull/365) | `191da720ab` | 暂缓 | 新增 NPU 和 FastRPC 接入，需单独评估内存、稳定性和固件需求。 | 移植记录 |
| [#363](https://github.com/UniXNU/UniXNU-sheng/pull/363) | `23e948f282` | 不合 | 指纹、笔和发布流程捆绑，98 个文件，包含不同依赖版本。 | `.github/workflows/package.yml`、`BootWatchdogPolicy.c`、`LegacyDisplayProbe.cpp`、`ShengBattery.cpp`、`ShengExternalDisplay.cpp`、`ShengPanelRate.cpp`、`scripts/build-gop-legacy-display-27.py`、`scripts/check-panel-rate-host.py`、`scripts/check-vmm-hide-policy-host.py` |
| [#362](https://github.com/UniXNU/UniXNU-sheng/pull/362) | `45c708c418` | 不合 | 从旧版分叉的大型集合，覆盖启动配置、依赖与工作流。 | `.github/workflows/package.yml`、`configs/companion-pins.toml`、`BootWatchdogPolicy.c`、`ButtonProbe.cpp`、共 14 项 |
| [#360](https://github.com/UniXNU/UniXNU-sheng/pull/360) | `634f8aa239` | 暂缓 | 旋转和内核虚拟键盘改动范围较大，先确保现有物理键盘与触摸唤醒稳定。 | 移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#358](https://github.com/UniXNU/UniXNU-sheng/pull/358) | `0d41dfa341` | 参考 | 保留睡眠驻留率测量方法，不改运行时。 | 无 |
| [#348](https://github.com/UniXNU/UniXNU-sheng/pull/348) | `bdc71d59bb` | 不合 | Codemagic 与板级参数修改不属于本次 GitHub Actions 路径。 | 无 |
| [#345](https://github.com/UniXNU/UniXNU-sheng/pull/345) | `c1125ae27f` | 不合 | 旧版本触控笔集合，含整套发布及依赖变更，难以独立回归。 | `.github/workflows/package.yml`、`configs/companion-pins.toml`、`BootWatchdogPolicy.c`、`ButtonProbe.cpp`、共 14 项 |
| [#344](https://github.com/UniXNU/UniXNU-sheng/pull/344) | `e41b535fae` | 不合 | 笔实验改两个输入子模块和打包流程，不替换现有固定版本。 | 无 |
| [#343](https://github.com/UniXNU/UniXNU-sheng/pull/343) | `0c0a72ca98` | 不合 | 平板体验集合混入安卓笔应用、启动及输入变更，改面过大。 | `.github/workflows/package.yml`、`BootWatchdogPolicy.c`、`KeyStoreProbe.cpp`、`WifiNet.cpp`、共 13 项 |
| [#334](https://github.com/UniXNU/UniXNU-sheng/pull/334) 草案 | `d2b0fc49ad` | 暂缓 | 指纹托管会话涉及所有者和恢复流程，需单独验证。 | `README.md`、`FingerprintProbe.cpp`、`ShengFingerprint.h`、移植记录、`scripts/build-fingerprint-app.py` |
| [#333](https://github.com/UniXNU/UniXNU-sheng/pull/333) | `baf2de7f6c` | 已适配 | WN8030 修饰键布局及测试。磁吸键盘与蓝牙键盘分开验收。 | 移植记录 |
| [#332](https://github.com/UniXNU/UniXNU-sheng/pull/332) | `33f8b9179d` | 已适配 | 外接显示热插拔延迟注册，整合版保留当前回调生命周期。 | `LegacyDisplayProbe.cpp`、`ShengExternalDisplay.cpp`、`tests/sheng_ext_display_reg_host.cpp`、移植记录 |
| [#331](https://github.com/UniXNU/UniXNU-sheng/pull/331) | `4622930cf4` | 参考 | 单槽和 12 GB 报告可对照，不采用其分区或内存方案。 | 无 |
| [#329](https://github.com/UniXNU/UniXNU-sheng/pull/329) 草案 | `beec9fd312` | 不合 | 混入音频、充电、摄像头、启动服务策略和钥匙串改动，难以归因。 | `drivers/Ath12kWifi`、`drivers/QcomCamera`、`BootWatchdogPolicy.c`、`KeyStoreProbe.cpp`、`WifiNet.cpp`、移植记录 |
| [#327](https://github.com/UniXNU/UniXNU-sheng/pull/327) | `5baa042ad4` | 已适配 | dyld 分页重试和跟踪空指针保护，16K 设备仍需实测。 | 移植记录 |
| [#325](https://github.com/UniXNU/UniXNU-sheng/pull/325) | `fa602f782c` | 观察 | 改变 Wi-Fi 休眠投票和保留策略，须有驻留率、唤醒、重连对照。 | 移植记录 |
| [#324](https://github.com/UniXNU/UniXNU-sheng/pull/324) | `d7e301ee21` | 已适配 | DTS 下载重试和主机测试。 | `scripts/check-sheng-dts-fetch.py` |
| [#323](https://github.com/UniXNU/UniXNU-sheng/pull/323) | `276081fa40` | 不合 | 电量、快充、无线及 refkey 默认值混合，依赖冲突且作者报告部分需认证应用异常。 | `drivers/Ath12kWifi` |
| [#321](https://github.com/UniXNU/UniXNU-sheng/pull/321) | `d6ac7d9bc0` | 暂缓 | 4K 外屏 HiDPI，需要接收端和热插拔实测，不解决内屏合成速率。 | `ShengExternalDisplay.cpp`、移植记录 |
| [#320](https://github.com/UniXNU/UniXNU-sheng/pull/320) | `8458cd08f6` | 参考 | 外部监控工具链接不进入系统构建。 | `README.md`、`README.zh-CN.md` |
| [#319](https://github.com/UniXNU/UniXNU-sheng/pull/319) | `42832dd8ab` | 已适配 | 无效虚拟温度输出为 none，避免将无效值当成测量值。 | 移植记录 |
| [#318](https://github.com/UniXNU/UniXNU-sheng/pull/318) | `3b83ca35a2` | 暂缓 | 触控笔为可选项，#383 有主动笔数据停滞报告。 | 移植记录 |
| [#316](https://github.com/UniXNU/UniXNU-sheng/pull/316) | `34cd8748ee` | 已适配 | 双通道 HBR3 和回退，需扩展坞单测。 | 移植记录 |
| [#315](https://github.com/UniXNU/UniXNU-sheng/pull/315) | `9dd487892e` | 不合 | 仅新增自动重试和探测工作流，未修复设备行为。 | 无 |
| [#308](https://github.com/UniXNU/UniXNU-sheng/pull/308) | `8b78d73624` | 不合 | 早期 DPU 多层接口与现有显示、休眠和 SoC 依赖重叠，不能整套回并。 | `BootDiagExport.c`、`ShengDisplayStandby.cpp`、`ShengDpu9Backend.cpp`、`ShengExternalDisplay.cpp`、`tests/sheng_dpu9_backend_host.cpp`、移植记录、`scripts/build-gop-legacy-display-27.py`、`scripts/legacy-display-26C5035r.json` |
| [#302](https://github.com/UniXNU/UniXNU-sheng/pull/302) | `c8c0f53557` | 已适配 | 矩形屏幕去除摄像头缺口提示。 | 移植记录 |
| [#301](https://github.com/UniXNU/UniXNU-sheng/pull/301) | `6fad5ea677` | 已适配 | 可选 60 Hz 面板时序，默认仍为 120 Hz。 | `ShengDpu9Backend.cpp`、`ShengPanelRate.cpp`、移植记录、`scripts/check-panel-rate-host.py` |
| [#296](https://github.com/UniXNU/UniXNU-sheng/pull/296) | `efae380035` | 不合 | 改变 launchd 对禁用服务的处理，未证明可让远程登录持久启用。 | 移植记录 |
| [#295](https://github.com/UniXNU/UniXNU-sheng/pull/295) | `be942a165a` | 不合 | 允许 root 管理用户 keybag 口令，超出本轮只读诊断范围。 | `KeyStoreProbe.cpp`、移植记录、`scripts/check-aks-diag-export-host.py` |
| [#294](https://github.com/UniXNU/UniXNU-sheng/pull/294) | `ab83fc72d3` | 候选 | 软件睡眠前补做充电温控步骤并处理取消睡眠。仅在已识别外接电源、合盖后不增电时考虑。 | 移植记录 |
| [#291](https://github.com/UniXNU/UniXNU-sheng/pull/291) | `2c551d102f` | 观察 | 待机时钟门控与当前 MMIO 保护相交，先确认是否进入对应待机级别。 | `ShengDisplayStandby.cpp`、`ShengDisplayStandby.h`、移植记录 |
| [#284](https://github.com/UniXNU/UniXNU-sheng/pull/284) | `a816628ed6` | 不合 | 标题是文档，差异还包含缓存导出、分区、多系统工作流和存储代码。 | 无 |
| [#280](https://github.com/UniXNU/UniXNU-sheng/pull/280) | `216158a1d7` | 已适配 | RSSI 边界请求和已知网络自动加入。 | 无 |
| [#267](https://github.com/UniXNU/UniXNU-sheng/pull/267) | `841bc049a8` | 不合 | 改变根分区容量和多组打包流程，与现有数据布局不匹配。 | `.github/workflows/package.yml` |
| [#262](https://github.com/UniXNU/UniXNU-sheng/pull/262) 草案 | `3b51766616` | 暂缓 | AWDL 诊断开关先等明确的隔空投送复现条件。 | 移植记录 |
| [#261](https://github.com/UniXNU/UniXNU-sheng/pull/261) | `0480a758bd` | 暂缓 | 企业 802.1X、PMK 和认证进程接入不属于当前家用网络回归范围。 | `WifiNet.cpp`、移植记录 |
| [#260](https://github.com/UniXNU/UniXNU-sheng/pull/260) | `6fddaec9a6` | 已适配 | 睡眠期间响应蓝牙电源请求，与 QcaBluetooth #12 分开。 | 移植记录 |
| [#254](https://github.com/UniXNU/UniXNU-sheng/pull/254) | `96a2cf776a` | 暂缓 | 旧版编译告警修补，先在当前工具链复现，再按具体错误处理。 | `ShengFastRpc.cpp`、`ShengSensorsRegistryData.h` |
| [#247](https://github.com/UniXNU/UniXNU-sheng/pull/247) | `cf443ce2d2` | 已适配 | 显示待机时外接 DP 工作线程的唤醒重试。 | 移植记录 |
| [#200](https://github.com/UniXNU/UniXNU-sheng/pull/200) | `d2821d45d8` | 不合 | 清理正常重启时的 PMIC 启动原因，没有向 A/B 控制层标记当前槽成功。 | 无 |
| [#199](https://github.com/UniXNU/UniXNU-sheng/pull/199) | `1394c6d8fe` | 不合 | 仅给 16 GB 设备试验 10 GiB 窗口。 | `board.toml`、移植记录 |
| [#198](https://github.com/UniXNU/UniXNU-sheng/pull/198) | `55f227f1a6` | 不合 | 只改 OS1 电池属性，无法从国行机型推断底层版本。 | `ShengBattmgr.c`、`ShengChargeAuth.c`、`tests/charge_auth_host.c`、移植记录 |
| [#197](https://github.com/UniXNU/UniXNU-sheng/pull/197) | `30405abdb4` | 参考 | USB-C 诊断说明，参考插拔观察项，不执行固件写入。 | 无 |
| [#196](https://github.com/UniXNU/UniXNU-sheng/pull/196) | `38d5f09aab` | 观察 | PMIC 和 Type-C 寄存器诊断仅在现有充电、USB 日志不足时再评估。 | 移植记录 |
| [#195](https://github.com/UniXNU/UniXNU-sheng/pull/195) | `4902822fc0` | 不合 | 键盘属性从 0xe4 改成 OS1 的 0xdc，其他固件映射不同，不可照搬。 | `ShengBattmgr.h`、移植记录 |
| [#193](https://github.com/UniXNU/UniXNU-sheng/pull/193) 草案 | `b7b183eb98` | 暂缓 | PD、MiPPS、UCSI 在同一草案内，九处冲突，需先定位检测阶段和属性版本。 | `BootDiagExport.c`、`ShengBattery.cpp`、`ShengBattmgr.c`、`ShengChargeAuth.c`、`ShengChargeAuth.h`、`tests/battmgr_host.c`、`tests/charge_auth_host.c`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#192](https://github.com/UniXNU/UniXNU-sheng/pull/192) 草案 | `f88b37c35c` | 暂缓 | BLE 地址和连续互通行为变化，与当前键盘补丁、驱动版本重叠。 | `drivers/QcaBluetooth`、`BluetoothProbe.cpp`、`BootDiagExport.c`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#191](https://github.com/UniXNU/UniXNU-sheng/pull/191) 草案 | `de6efa1371` | 暂缓 | 视频编码器与解码、桌面合成分别验收，暂不新增可选驱动。 | 无 |
| [#190](https://github.com/UniXNU/UniXNU-sheng/pull/190) 草案 | `53d6f428c1` | 暂缓 | USB、外显、休眠和控制接口一起更改，需对照现有 QcomDwc3。 | `drivers/QcomDwc3`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#189](https://github.com/UniXNU/UniXNU-sheng/pull/189) 草案 | `3f8da9e119` | 观察 | 无线共存和睡眠恢复会改蓝牙驱动，先验证现有 QcaBluetooth #12 的重连表现。 | `BluetoothProbe.cpp`、`BootDiagExport.c`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#188](https://github.com/UniXNU/UniXNU-sheng/pull/188) 草案 | `cdb72344d9` | 暂缓 | 扬声器 EQ 和保护参数需要硬件测量，本轮不动。 | `AudioProbe.cpp`、`BootDiagExport.c`、`ShengCs35l43.c`、`ShengCs35l43.h`、`tests/cs35l43_host.c`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#187](https://github.com/UniXNU/UniXNU-sheng/pull/187) 草案 | `4ee450d785` | 暂缓 | 键盘灯、挂起和笔协议捆绑，和现有 WN8030 路径重叠。 | `BootDiagExport.c`、`KeyboardProbe.cpp`、`tests/keyboard_service_host.cpp`、移植记录、`scripts/build-gop-legacy-display-27.py` |
| [#186](https://github.com/UniXNU/UniXNU-sheng/pull/186) 草案 | `719b1c5b34` | 不合 | 旧 Wi-Fi 指针与 247804bd 配套接口冲突。 | `drivers/Ath12kWifi`、移植记录 |
| [#175](https://github.com/UniXNU/UniXNU-sheng/pull/175) | `4463dcac67` | 不合 | 针对 iPadOS GL 渲染器声明，不直接用于 macOS 应用闪退。 | 无 |
| [#170](https://github.com/UniXNU/UniXNU-sheng/pull/170) | `252fef564e` | 不合 | iPadOS 27 启动和多 DTB 模板不适用。 | `.github/workflows/package.yml`、`board.toml`、`configs/sheng_ipados27_defconfig`、`drivers/QcomIris/kernel/IrisMedia.cpp`、共 15 项 |
| [#165](https://github.com/UniXNU/UniXNU-sheng/pull/165) | `ef6064e300` | 暂缓 | 发送丢包统计与当前无线适配冲突，先复现计数问题。 | `ShengEthernet.cpp`、`WifiNet.cpp`、`tests/wifi_tx_host.cpp`、移植记录 |
| [#164](https://github.com/UniXNU/UniXNU-sheng/pull/164) | `174a64bfc5` | 观察 | 触控进入 doze 的瞬时 SPI 重试，仅在实际唤醒失灵且有对应错误时考虑。 | `TouchProbe.cpp`、移植记录 |
| [#152](https://github.com/UniXNU/UniXNU-sheng/pull/152) | `061ecb864d` | 观察 | 磁吸键盘断开消抖，不能用于解决蓝牙 HID 连接问题。 | `KeyboardCover.cpp`、`KeyboardProbe.cpp` |
| [#151](https://github.com/UniXNU/UniXNU-sheng/pull/151) | `6d8ad889ff` | 暂缓 | 热点及 RA 处理影响网络栈多处，先核实是否存在对应热点故障。 | `ShengEthernet.cpp`、`WifiNet.cpp`、`WifiScan.h`、`tests/wifi_scan_host.c`、`scripts/check-wifi-association.py`、`scripts/check-wifi-rx.py` |
| [#138](https://github.com/UniXNU/UniXNU-sheng/pull/138) 草案 | `be60445545` | 不合 | iPadOS 启动日志和旧补丁上下文。 | `board.toml`、`configs/sheng_ipados27_defconfig`、`drivers/QcomIris/kernel/IrisMedia.cpp`、`drivers/QcomIris/tests/kernel-stub/IOKit/IOLib.h`、`drivers/QcomIris/tests/media_host.cpp`、`drivers/QcomIris~HEAD`、`BootLog.c`、`KeyboardProbe.cpp`、`LegacyDisplayProbe.cpp`、`patches/xnu-12377/sheng-startup-failure-log.patch`、移植记录 |
| [#98](https://github.com/UniXNU/UniXNU-sheng/pull/98) | `2e1197ac33` | 参考 | 安卓 dtbo_b 故障与本机 A/B 重试耗尽不同，旧分叉不能整合。 | `.github/workflows/package.yml`、`.gitmodules`、`README.md`、`board.toml`、共 125 项 |
| [#97](https://github.com/UniXNU/UniXNU-sheng/pull/97) | `a5936a8b24` | 不合 | 旧存储布局改动，当前已有持久化 Data 路径，不替换。 | `.github/workflows/package.yml`、`.gitmodules`、`README.md`、`board.toml`、共 125 项 |
| [#1](https://github.com/UniXNU/UniXNU-sheng/pull/1) | `d22d43a6eb` | 本轮已合 | 仅改离线帧日志解析和测试。移植前同一 LF 样本得 2 条指令、2 次交换，换 CRLF 后为 0、0。移植后两种格式都是 2、2。 | 无 |

## Issue 逐项跟踪

“已适配”和“已规避”只反映本分支的处理方式。原问题的关闭与真机验证另行记录。

| Issue | 跟踪级别 | 对 8 GB 单系统的判断与检查方法 |
| --- | --- | --- |
| [#397](https://github.com/UniXNU/UniXNU-sheng/issues/397) | 回归 | 全屏视频叠通知闪烁。用同一视频分别有无通知对照，记录显示计数。 |
| [#394](https://github.com/UniXNU/UniXNU-sheng/issues/394) | 优先 | 另一台 8 GB 停在 UEFI 画面，报告者自定义了参数。记录能否真正到桌面，不据此回退 #355。 |
| [#393](https://github.com/UniXNU/UniXNU-sheng/issues/393) | 回归 | 播放时前置绿灯亮。区分播放和录音，保留隐私指示。 |
| [#392](https://github.com/UniXNU/UniXNU-sheng/issues/392) | 优先 | 核对限充设置、固件 cap、电芯 pct、实际电流和充电标志，避免把限充误判为未识别。 |
| [#391](https://github.com/UniXNU/UniXNU-sheng/issues/391) | 暂缓 | Sidecar 同账号发现问题，先确认主账号登录与持久化。 |
| [#390](https://github.com/UniXNU/UniXNU-sheng/issues/390) | 观察 | 关机插电自动上电，区分固件冷启动与睡眠唤醒。 |
| [#387](https://github.com/UniXNU/UniXNU-sheng/issues/387) | 已适配 | 整合分支 2a3fb9c 已将指纹固件提取提前并要求两项输入，录入需另测。 |
| [#384](https://github.com/UniXNU/UniXNU-sheng/issues/384) | 不做 | 系统内更新请求不适用。维持固定系统版本。 |
| [#383](https://github.com/UniXNU/UniXNU-sheng/issues/383) | 观察 | 12 GB 主动笔数据停滞，暂缓 #318。 |
| [#382](https://github.com/UniXNU/UniXNU-sheng/issues/382) | 优先 | 合盖供电不增电。对照清醒直连、合盖前和唤醒后实际电流，验证是否符合 #294。 |
| [#379](https://github.com/UniXNU/UniXNU-sheng/issues/379) | 优先 | 同容量 A/B 重试耗尽。记录 successful、unbootable、retry-count，绝不靠连续重启复现。 |
| [#376](https://github.com/UniXNU/UniXNU-sheng/issues/376) | 观察 | 小核任务分配提高多线程吞吐的个案，与 WindowServer 空闲占用分别测量。 |
| [#368](https://github.com/UniXNU/UniXNU-sheng/issues/368) | 优先 | 腾讯会议 OpenGL 初始化和微信崩溃栈不同。分别记版本和崩溃线程，不随系统镜像分发应用补丁。 |
| [#367](https://github.com/UniXNU/UniXNU-sheng/issues/367) | 参考 | 相机偏色报告认为已有修复，暂不追加降噪实验。 |
| [#366](https://github.com/UniXNU/UniXNU-sheng/issues/366) | 优先 | 鼠标流畅但窗口拖动掉帧，记录合成层计数和拖动时 CPU，先不改分层参数。 |
| [#364](https://github.com/UniXNU/UniXNU-sheng/issues/364) | 不做 | 额外 exFAT 分区不符合单系统既有 Data 布局。 |
| [#361](https://github.com/UniXNU/UniXNU-sheng/issues/361) | 观察 | 剪映预览黑屏，按解码与渲染路径分开复现。 |
| [#357](https://github.com/UniXNU/UniXNU-sheng/issues/357) | 回归 | 早期硬件光标路径缺失。当前基线包含 #355，重新采样，不沿用旧比例。 |
| [#356](https://github.com/UniXNU/UniXNU-sheng/issues/356) | 优先 | 熄屏后电量异常跳变，需核实两个电芯读数和数据有效性。异常时停止长时间合盖测试。 |
| [#350](https://github.com/UniXNU/UniXNU-sheng/issues/350) | 优先 | 旧版 class 10/11 映射已更新。需要当前实际错误域和错误码，不能把未知错误等同于该旧问题。 |
| [#349](https://github.com/UniXNU/UniXNU-sheng/issues/349) | 参考 | 国行 306 的其他容量安装报告，关注 A/B 与充电，不能代替 8 GB 实机结论。 |
| [#322](https://github.com/UniXNU/UniXNU-sheng/issues/322) | 优先 | 钥匙串不可用、第二电量计读数及 KeyMint 失败可能各有原因，分开检查。 |
| [#312](https://github.com/UniXNU/UniXNU-sheng/issues/312) | 回归 | BLE HID 长度事件等待，已固定 QcaBluetooth #12，验证键盘输入和重连。 |
| [#298](https://github.com/UniXNU/UniXNU-sheng/issues/298) | 不执行 | 涉及钥匙串与口令重置，保留诊断线索，不在日用 Data 复刻恢复操作。 |
| [#297](https://github.com/UniXNU/UniXNU-sheng/issues/297) | 观察 | 12 GB 多层显示闪烁，按屏幕、外显、叠层场景区分。 |
| [#293](https://github.com/UniXNU/UniXNU-sheng/issues/293) | 优先 | 首次登录与重启后状态丢失是两项指标；不为复测消耗多次启动次数。 |
| [#292](https://github.com/UniXNU/UniXNU-sheng/issues/292) | 优先 | 小组件灰色时只读比较锁屏解锁前后的 keybag 状态和服务错误。 |
| [#287](https://github.com/UniXNU/UniXNU-sheng/issues/287) | 不做 | 24 GB 改装机，非目标。 |
| [#282](https://github.com/UniXNU/UniXNU-sheng/issues/282) | 优先 | 系统授权失败可与 keybag 状态无关。单独记录本地授权和 sudo 卡住的时间点，避免反复输入。 |
| [#277](https://github.com/UniXNU/UniXNU-sheng/issues/277) | 回归 | 进桌面耗时。分段记录固件交接、登录、桌面可交互时间。 |
| [#276](https://github.com/UniXNU/UniXNU-sheng/issues/276) | 回归 | 设置页掉帧，与空闲、窗口拖动分别采样。 |
| [#275](https://github.com/UniXNU/UniXNU-sheng/issues/275) | 回归 | 锁屏电源键行为，检查黑屏唤醒和重复按键。 |
| [#269](https://github.com/UniXNU/UniXNU-sheng/issues/269) | 观察 | 菜单提示内置配置或没有启动项时停止。检查 FAT 暴露和引导项，不能靠初始化处理。 |
| [#259](https://github.com/UniXNU/UniXNU-sheng/issues/259) | 优先 | OS4.0.4.0 部分属性偏移，先核实固件，不把另一固件的地址写死。 |
| [#256](https://github.com/UniXNU/UniXNU-sheng/issues/256) | 观察 | 16 GB 的 ALS、无线和显示干扰报告，保留作为掉线或卡顿的对照线索。 |
| [#236](https://github.com/UniXNU/UniXNU-sheng/issues/236) | 回归 | 旧版外显链接错误，核对当前配套 GOP 和驱动版本，等待完整链接结果。 |
| [#194](https://github.com/UniXNU/UniXNU-sheng/issues/194) | 参考 | 16 GB 的用户态启动问题，保留为交接后排障线索。 |
| [#185](https://github.com/UniXNU/UniXNU-sheng/issues/185) | 优先 | 临时可启动不等于固定槽位能冷启，两项验收分开记录。 |
| [#181](https://github.com/UniXNU/UniXNU-sheng/issues/181) | 参考 | Xcode 27.2 弱符号链接报告，流水线选 Xcode 26，保留实际工具版本。 |
| [#180](https://github.com/UniXNU/UniXNU-sheng/issues/180) | 已规避 | 打包显式选 macos，解析为 macos-27，避免误选 iPadOS。 |
| [#176](https://github.com/UniXNU/UniXNU-sheng/issues/176) | 参考 | OS4.0.2.0 早期 UEFI 故障，遇到菜单前卡住再按底层版本排查。 |
| [#158](https://github.com/UniXNU/UniXNU-sheng/issues/158) | 不做 | iPadOS 27 启动问题。 |
| [#142](https://github.com/UniXNU/UniXNU-sheng/issues/142) | 不做 | iPadOS 电源键问题。 |
| [#136](https://github.com/UniXNU/UniXNU-sheng/issues/136) | 观察 | AKS 和 SecureToken 缺失报告，先区分本地认证和云端错误。不要用 root 启动设置。 |
