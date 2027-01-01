# Third-party notices / 第三方归属与许可

本仓库作者原创的代码和文档采用 MIT License，见 [LICENSE](LICENSE)。本文件列出开发过程中参考的公开项目，以及随包预编译 helper 中静态链接的 Rust 组件所适用的许可说明。MIT 不覆盖原厂固件、厂商商标或未包含的厂商二进制；本仓库不包含也不授权任何厂商固件。

## 行为参考与协议研究（MIT）

以下公开项目用于学习 MK9 同主控/同类键盘的 HID 报告、ISP 协议和逐键灯效行为。本仓库中的实现是独立重写或按行为建模，不包含它们的源文件；如果其中存在受其许可覆盖的衍生部分，则适用下列 MIT 许可与版权声明：

| 项目 | 来源 | 在本仓库中的主要参考点 |
| --- | --- | --- |
| sinowisp | <https://github.com/karstx/sinowisp> | ISP 读取时序、ENABLE_FIRMWARE/INIT_READ/GET_FEATURE 流程，`firmware/flash/fake_isp.py` 的测试行为模型，`flashlib.py`/`flash_engine.py` 的协议常量与命令顺序 |
| SinoKB | <https://github.com/GustavoDanielL/sinokb> | 同主控键盘的 HID/灯效研究思路 |
| mk853-rgb | <https://github.com/tabbyyyyyyy/mk853-rgb> | 同主控键盘的灯效/控制研究思路 |

### sinowisp — Copyright 2023 Karolis Stasaitis

```text
Copyright 2023 Karolis Stasaitis

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the “Software”), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED “AS IS”, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### SinoKB — Copyright (c) 2026 Gustavo Daniel

```text
MIT License

Copyright (c) 2026 Gustavo Daniel

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### mk853-rgb — Copyright (c) 2026 tabbyyyyyyy

```text
MIT License

Copyright (c) 2026 tabbyyyyyyy

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 参考研究（不再分发，未声明许可）

**Machenike 80%（`258a:013b` / SH68F903A / BYK903）固件转储与分析**

- 来源：<https://github.com/lleennddaarriioo/machenike-k500-258a-013b-fw>（作者 GitHub 用户 `lleennddaarriioo`），其中 `firmware/full_32k.bin` 的 SHA-256 为 `0cba470c68bc01875120d6d8a853929160d1373da2f70cfe4b4f572959675ee4`，另有 `FIRMWARE_ANALYSIS.md`。
- 2026-12-31 核查时，该仓库的 GitHub API `license` 字段为 `null`，仓库根目录没有 `LICENSE` / `LICENSE.md`，即**未声明开源许可**。
- 本仓库**不包含、不再分发**该参考转储、其分析文件或任何原厂固件/二进制。作者本地曾把它作为**事实参考**，用于核对同主控 SH68F903A 的 bootloader 等价性、复位/ISP/读门控行为和逐键灯效协议；本仓库只保留自行编写的分析、工具和结论。引用该研究的事实不表示其作者对本项目的认可，也不授予复制其未许可文件的权利。
- 如果你需要核对 bootloader 或参考分析，请直接访问上游仓库并遵守其条款。


## Rust 标准库与预编译 helper

`dsh-plugin/mk9_hid.exe` 是由 `dsh-plugin/mk9_hid.rs`（纯 std、无项目级第三方 crate）使用 rustc 1.101.0 `x86_64-pc-windows-gnu` 编译的静态链接程序。二进制中包含 Rust 标准库及其内部依赖（例如 `std`、`core`、`alloc`、`compiler_builtins`、`panic_unwind`、`std_detect`，以及回溯/解复用组件 `addr2line`、`gimli`、`object`、`rustc-demangle` 等）。

Rust 项目及其标准库按 MIT 或 Apache License 2.0 双重许可；相关版权和许可文本随附于：

- [licenses/Rust-MIT.txt](licenses/Rust-MIT.txt)
- [licenses/Rust-APACHE.txt](licenses/Rust-APACHE.txt)
- Upstream complete notices: <https://github.com/rust-lang/rust/blob/1.101.0/COPYRIGHT> and <https://github.com/rust-lang/rust/blob/1.101.0/COPYRIGHT-library.html>

本仓库的原创代码不包含 Rust 编译器的源码或预编译工具链；上述说明针对随包提供的 helper 二进制中的静态链接部分。

## 原厂固件与厂商知识产权

Lenovo、SinoWealth / Sino Wealth 等名称和商标属于各自权利人。本仓库不包含、也不授权原厂固件、原厂二进制、bootloader 镜像、厂商工具或商标。`firmware/` 等目录中的文档所载版本哈希、必要性校验字节、地址和最小协议摘录仅用于识别版本、互操作和完整性校验；使用者必须自行从合法持有的设备取得备份。
