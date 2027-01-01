# UniXNU-sheng · 小米平板 6S Pro 12.4

[English](README.md) · [上游项目](https://github.com/UniXNU/UniXNU-sheng) · [验证记录](reports/sheng-8gb-maintenance-validation.md) · [变更记录](CHANGELOG.md)

**本项目已于 2027 年 1 月 1 日停止日常维护。** 这里公开保留 8 GB + 256 GB 机型的 macOS 适配源码、桌面工具和测试记录，供复现问题或继续研究。后续设备支持请关注 [UniXNU-sheng 上游](https://github.com/UniXNU/UniXNU-sheng)。

目标设备为小米平板 6S Pro 12.4（`sheng`，骁龙 8 Gen 2）。系统为 macOS 27.3（`26C5035r`），使用 16 KiB CPU 页和 NativeMetal。

> **存储风险**
>
> 维护版面向使用原始 Data 种子的单 macOS 安装，系统盘占用 `userdata`。把单系统根镜像写到安卓的 `userdata` 会清除安卓数据。这里没有通用安装包、双系统镜像或公开 OTA 更新源。请勿把本仓库的单系统工具用于安卓或双系统分区。

## 已提交上游的修复

三条 PR 都可以独立审查，无需使用这个 fork 的 8 GB 专用配置。审查及合并状态以各 PR 页面为准。

| 修复 | 解决的问题 |
| --- | --- |
| [指纹固件打包顺序 · #411](https://github.com/UniXNU/UniXNU-sheng/pull/411) | 全新构建时提前准备 FPC 和 KeyMint 固件，避免运行环境打包完成后才提取文件。 |
| [USB-C 充电温控 · #412](https://github.com/UniXNU/UniXNU-sheng/pull/412) | 接口已经过热时，传感器缺样不能作为降温证据。保留限流，等到有效读数满足原解除条件或确认断开。 |
| [开放网络关联 · Ath12kWifi #36](https://github.com/UniXNU/Ath12kWifi/pull/36) | 从受保护的 Wi-Fi 切换至开放网络时，清理上一次连接残留的 WPA 协议状态。 |

## 版本和验证范围

`main` 已合入原 `dev` 的 [OTA 实验源码](ota/README.md)和两项平板仓库修复。保留两条修复分支供上游审查。下表记录的是原构建与测试对应的提交。普通打包流程仍然关闭 OTA。

| 分支或版本 | 保留内容 |
| --- | --- |
| [构建 #42 · `dbe4e1f`](https://github.com/DamienZCollins/UniXNU-sheng/tree/dbe4e1f89e8e4761fa3a4b7038d5e42d5641548a) | 最后一次维护构建。[GitHub Actions #42](https://github.com/DamienZCollins/UniXNU-sheng/actions/runs/52995597277) 已生成加密启动包、Desk、Power 和 Tools。包校验通过，最终镜像未上机验收。 |
| [OTA · `cdaeac9`](https://github.com/DamienZCollins/UniXNU-sheng/tree/cdaeac96b9547a5054bab72a54c3e75ce18041eb/ota) | 桌面和内核签名更新、备用区试启动及回退实验。Linux 环境完成 241 项离线测试，没有构建 OTA 版固件、内核或管理员辅助程序，也未做真机升级。 |
| [上游 v1.1.2](https://github.com/UniXNU/UniXNU-sheng/releases/tag/v1.1.2) | 共同基线。[早期整合说明](reports/8gb-macos-integration.md)列出了移植的社区贡献及原作者。 |

## 主要改动

- **网络和输入**　[开放 Wi-Fi 排查](reports/sheng-open-wifi-26C5035r.md)、蓝牙键盘初始化、键盘套修饰键映射、黑屏按键唤醒及 [Focus Pen M80p 触控笔试验](tools/sheng-pen/README.md)。
- **显示和音视频**　[旋转与环境色温](tools/sheng-rotation/README.md)、60/120 Hz 切换试验、外屏唤醒和带宽回退、[扬声器与麦克风分离](tools/sheng-audio/README.md)、相机异常恢复与[后灯控制](tools/sheng-torch/README.md)。
- **电源和诊断**　电池、USB-C、CPU、GPU 和内存温控，[睡眠对照](tools/sheng-sleep/README.md)、[Apple 服务检查](tools/sheng-apple/README.md)及 [A/B 状态与恢复工具](tools/sheng-slots/README.md)。
- **桌面工具**　[Sheng Desk](tools/sheng-desk/README.md) 集成菜单栏、[屏幕键盘](tools/sheng-osk/README.md)和 [Sheng Power](tools/sheng-power/README.md) 电源面板。工具需要单独启动。

标准维护版默认使用 120 Hz 和硬件视频解码。笔、动态刷新率等功能要通过[独立试验](tools/sheng-recovery/README.md)启用。[8 位视频硬编码](tools/sheng-video/README.md)需要另外构建。外屏音频实际播放、芯片级深睡和硬件虚拟化仍未完成或未验证。

## 继续阅读

[维护与构建说明](FORK.md) · [移植记录](porting.toml) · [固定依赖版本](configs/companion-pins.toml)

历史计划和测试清单供参考，没有后续发版或支持承诺。请勿公开 Data 种子、解密后的启动镜像、私钥、凭据或设备备份。

感谢 [UniXNU](https://github.com/UniXNU/UniXNU)、设备驱动、固件和社区的贡献者。代码许可见 [BSD-2-Clause-Patent](LICENSE) 及各文件中的许可声明。
