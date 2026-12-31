# 维护分支变更记录

本记录只覆盖 `sheng-8g-v112-aks-defaults-20261231`。构建步骤和操作边界见 [FORK.md](FORK.md)。上游功能移植的原始记录见 [8 GB 整合说明](reports/8gb-macos-integration.md)。

## 2026-12-31 · 整合温控与电源工具

- `fix-aks-keybag`、`v102-port`、`v112-port` 三条历史分支的最后构建提交 `9e924e6`、`f21c946`、`2a3fb9c` 已在共同历史中。保留维护分支恢复的 AKS 默认参数和原安装种子校验。
- 合入 [温控保护和 Sheng Power](https://github.com/DamienZCollins/UniXNU-sheng/commit/af2e039a4) 及[配套测试和构建改动](https://github.com/DamienZCollins/UniXNU-sheng/commit/c572e1ced)。接口超温后若采样中断，保留限流保护。缺少电池温度时，已有的更低电流上限继续生效。修正 C++17 下枚举与整数类型混用的编译警告。
- [Sheng Power](tools/sheng-power/README.md) 和 [Sheng Desk](tools/sheng-desk/README.md) 在独立目录编译、自测。维护流程只发布 boot 及其校验文件。统一用 `scripts/maintenance-boot.py` 恢复并校验原始种子，避免保留两套归档解包流程。
- 新增电池和接口温度分开恢复的回归用例。GCC 13 和 Clang 20 均通过 297 项温控检查与 76 项面板检查。主机测试使用模拟数据。合并后尚未在 macOS 编译应用或完整内核，也没有新增真机结果。

## 2026-12-31 · RC1 临时启动候选

### 同步与选取

- fork 的 `main` 从 `68e4e530` 快进 13 个提交至 `d08f67e1`，与上游 v1.1.2 相同。`6e91b2f0` 已包含该基线，实际同步没有冲突。
- 保留已有 14 项适配。[审查 76 个开放 PR 和 44 个开放 issue](reports/upstream-review-20261231.md) 后，新增 [#1](https://github.com/UniXNU/UniXNU-sheng/pull/1) 的离线日志解析修复（`b6ae73e`）。同一测试样本在 LF 与 CRLF 下均读到 2 条指令和 2 次交换。这项修改不影响运行中的内核。
- #294 与 #385 待独立复现后再评估。仍需排查 A/B 成功标记、充电识别、唤醒可靠性和 Apple 账户登录。

### 构建与检查

- `002222d` 至 `1309f78` 增加单一 8 GB 维护构建、固定输入的 Windows 重打包和只读采样。原始种子需要通过摘要检查。最终菜单移除初始化入口，产物带 SHA256。
- 本机验证了原始输入、错误输入拒绝、打包回读、参数和七个非菜单文件的一致性。Actions 配置通过 actionlint。GitHub 调度被 HTTP 422 拒绝，云端构建未验证。
- Linux 主机完成配置、源码树和 25 个内核组件的输入预检。环境缺少专用 XNU Clang，完整编译未完成。充电认证测试依赖 macOS 的 CommonCrypto，Wi-Fi 固件仅做 VFS 验证，WN8030 缺少固件命令输入。主机模拟不能替代设备回归。
- 只读采样会区分供电在线、用户限充、驱动暂停充电与限充控制错误，并同步输出温控读数和睡眠计数。未修改充电和温控策略。

### RC1 的范围

RC1 复用原构建 `2a3fb9c` 的固件和内核，采用 `6e91b2f0` 的 Boot 参数，未重新编译内核。两次 Windows 输出相同。镜像大小和 SHA256 见 [复现说明](FORK.md#windows-复现-rc1)。

候选镜像已通过一次 Fastboot 临时启动并到达桌面。没有写入启动分区。断电冷启动、从睡眠中可靠唤醒和日用回归仍待验证。此条记录不构成刷入建议。
