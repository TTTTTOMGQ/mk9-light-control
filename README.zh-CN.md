# mk9-light-control

[English](README.md) | 简体中文

这个项目让 MK9 键盘的 F1–F12 灯光跟着 DeepSeek Harness（DSH）中的会话状态变化。DSH 是一个可以同时运行多个编程会话的桌面应用，每个会话在窗口左侧列表里有一个状态。项目把这些状态汇总后显示到键盘上：不用切回 DSH 窗口，看一眼键盘就知道有没有会话在等你处理。它由三部分组成：负责灯效的固件补丁（v3）、汇总会话状态并通过 USB 发给键盘的 DSH 插件，以及生成、检查、刷写和恢复固件的工具。日常使用需要 Windows 和 DSH 0.4.1-alpha.1；生成或修改固件需要 Python 3.12。

## 它是怎么工作的

装在 DSH 里的插件会读取左侧会话列表的状态，按优先级选出一个最需要你关注的状态，把它变成一个 0–6 的状态号，再交给插件目录里的小程序 `mk9_hid.exe`，通过 USB 发给键盘。键盘上刷入的固件补丁（v3）收到状态号后，负责画出对应的 F1–F12 灯效。插件不发送逐帧灯光数据，也不负责刷固件。

MK9 的原厂固件不支持这种状态灯控制，所以要先刷入 v3；刷好一次后，之后只需要插件发送状态。

## 工具与技术栈

**使用插件**
- Windows 10/11 和 DSH 0.4.1-alpha.1。
- 插件目录自带 `mk9_hid.exe`，这是一个用 Rust 编译的辅助程序，通过 Windows 的 USB HID 接口（键盘类设备的标准 USB 接口）把状态发给键盘。运行时不需要 Python、Node、.NET 或 Rust。

**生成和刷写固件**
- Python 3.12（仅标准库）。`patch_firmware.py` 以你自己的 32 KiB 备份为底，生成要刷入的 v3 固件；`gen_tables.py` 生成灯效亮度表；`asm8051.py` 是项目自带的小型 8051 汇编器，把补丁代码变成 SH68F903A 控制器能执行的机器码。不需要 SDCC、as31 这类外部 8051 工具链。
- `firmware/flash/` 下的脚本通过 Windows 的 USB HID 接口让键盘进入内置的编程/恢复模式（ISP），写入固件区、读回来检查，必要时回滚。`fake_isp.py` 模拟 bootloader（键盘的受保护启动代码），同一套流程可以在不接硬件的情况下演练。
- `tools/` 包含读取 32 KiB 备份的 `isp_dump.py`，以及查询 HID 报告和试验灯效的脚本。有些脚本会改键盘设置或进入 ISP，运行前先读脚本内容。

**验证、开发和预览**
- `verify_firmware.py` 会把生成的固件拆回 8051 指令来核对，并在电脑上模拟执行。`firmware/sim/` 是另一套离线测试，用 8051 解释器和参考模型检查状态命令、切换和动画时序。
- Node.js v24.22.3（只用内置模块）用于跑插件测试和重新生成 DSH 页面里的插件界面脚本；Rust 1.101.0 只在需要重新编译 `mk9_hid.exe` 时使用，普通使用不需要。
- 灯效预览是一个 HTML 文件，用浏览器直接打开即可。

## 硬件与刷写

- 支持的键盘：MK9（USB 设备 ID `17EF:61B6`），SH68F903A 控制器，32 KiB flash（存放固件的闪存）。生成或回滚固件需要使用你自己的原厂备份，SHA-256（文件指纹）为 `b43aef255c01d414844471a3ff529a8c1fd572dc5486ecc347402f4d9bf88b8f`。
- 仓库不包含原厂固件或备份。真实刷写会改写键盘的固件区（bootloader 之上的应用区）：运行 `firmware/flash/flash_write.py --execute` 并手动输入 `FLASH` 确认；先用 `--simulate` 或默认的预演模式查看计划。只接受 28,672 字节的 `*_app.bin`，不接受 32 KiB 全片镜像。写错可能让键盘无法启动。
- 如果补丁固件在 USB 启动前出错，键盘内置的恢复模式（ISP）可能进不去，需要用外部编程器（直接读写 flash 的硬件工具）恢复。刷写前先读 [firmware/flash/RECOVERY_PLAN.md](firmware/flash/RECOVERY_PLAN.md)。

## 快速开始

**预览灯效：** 用浏览器打开 [`mockups/mk9-f-row-status-demo.html`](mockups/mk9-f-row-status-demo.html)，不会接触硬件。

**使用 DSH 插件（键盘已刷入 v3）：** 在 DSH 的 **Plugins → Add plugin** 里选择 [`dsh-plugin/`](dsh-plugin/)，启用插件。如果装好后没有出现插件界面，重启 DSH。如果键盘还是原厂固件，先完成下面的生成和刷写步骤。

**生成并检查 v3：** 以下命令会读出备份、生成并检查固件；在仓库根目录用 Python 3.12 运行：

```powershell
python tools/isp_dump.py --yes
(Get-FileHash backups\mk9_flash_full_32k.bin -Algorithm SHA256).Hash.ToLower()
python firmware/builder/patch_firmware.py
python firmware/builder/verify_firmware.py
python -B firmware/sim/run_v3.py --no-write
```

`isp_dump.py` 通过 ISP 读取你的 32 KiB 备份，不擦除也不写 flash。把打印出的哈希与[硬件与刷写](#硬件与刷写)里的期望值比较；不匹配时 `patch_firmware.py` 会拒绝继续。

**刷真机：** 运行任何带 `--execute` 的命令之前，先读 [硬件与刷写](#硬件与刷写) 和 [恢复预案](firmware/flash/RECOVERY_PLAN.md)。

## DSH 状态灯插件

插件把左侧栏所有会话的状态汇总成一个 0–6 的状态号。多个会话同时存在时，优先级最高的生效：等待回答（4）> 等待审批（2）> 计划待审（3）> 运行出错（6）> 未读完成（5）> 进行中（1）> 空闲（0）。只统计左侧栏里显示的会话；状态号对应的灯效见下面的状态灯规则。

状态灯只在键盘的 Game Mode 12 灯效模式下生效。每次要发状态前，辅助程序会检查当前灯效模式；如果不在 Game Mode 12，它会切到 12、再读一次确认，然后才发状态。这个模式改动会保存到键盘，可能覆盖你原来选的灯效模式。没有状态要发时，它不会去改灯效模式。

插件会把运行日志写到 `%LOCALAPPDATA%\mk9-status-light\plugin.log`；每个日志文件到 2 MiB 就自动换新文件，最多保留 5 个。日志包含会话 ID 和状态值，不包含标题、聊天内容或凭据，分享前请先删掉敏感信息。禁用或卸载插件时，键盘默认回到状态 0（空闲）；如果 DSH 崩溃，则不会自动复位。

## 状态灯规则

| 状态号 | DSH 含义 | F1–F12 灯效 |
| ---: | --- | --- |
| 0 | 空闲 | 全灭（上电默认） |
| 1 | 进行中 | F1–F4 先填满，随后一个四格窗口在 F1–F12 上往返 |
| 2 | 等待审批 | F5–F8 按基础频率呼吸 |
| 3 | 计划待审 | F5–F8 以更低峰值呼吸 |
| 4 | 等待回答 | F5–F8 以两倍基础频率呼吸 |
| 5 | 未读完成 | F5–F8 约 1 秒渐亮，然后常亮 |
| 6 | 运行出错 | F5/F7 与 F6/F8 每 220 ms 交替 |

在 Game Mode 12 下，切换到非进行中状态时，按真实时间先全亮 1 秒，再渐暗 1 秒；进入进行中则立即开始播放。重复写入当前状态时，键盘不做任何操作。状态号只保存在键盘内存（RAM）中，正常发送状态不会写键盘闪存（flash）；插件唯一会写键盘 flash 的情况，是上面提到的保存 Game Mode 12 设置。

## 验证与限制

离线检查全部通过：`verify_firmware.py` 16/16 项，`run_v3.py` 707 项，flash 测试 37 项，Node 插件测试 21 项，Rust 辅助程序模拟测试 14 项。测试使用模拟设备，不连接真实键盘。

当前 v3 已修复发状态很慢的问题：之前发一次状态要等约 5 秒，现在约 27 毫秒（插件日志中约 6 毫秒）。修复后的固件已真机刷入，回读一致，bootloader 未变。

硬件实测使用一台 MK9、一台 Windows 电脑和 DSH 0.4.1-alpha.1。长时间运行、反复插拔、其它固件或 DSH 版本、亮度/调光观感仍未验证。随包的 `mk9_hid.exe` 没有数字签名；可以核对它的 SHA-256，或用 `dsh-plugin/build-helper-rust.ps1` 重新编译。

## 许可证

作者原创代码与文档采用 MIT 许可证，见 [LICENSE](LICENSE)；第三方许可与资料见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，许可文本见 [`licenses/`](licenses/)。
