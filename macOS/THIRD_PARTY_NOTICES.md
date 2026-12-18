# 星海桌面 · macOS 依赖与许可

[StillerBrain](https://github.com/AZHi-xinxin/StillerBrain) 源自昕昕与阿止，应用源码采用 AGPL-3.0-only。随附 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。桌面 0.1.3 的 macOS 移植于 2026 年 12 月 17 日加入 AppKit、WebKit、钥匙串、壁纸及通用版打包代码。

在 Finder 右键点「星海桌面 → 显示包内容」。以下路径位于 `Contents/Resources/` 内。

- `app/vendor/` 附 [Project Nayuki qrcodegen 1.8.0](https://pypi.org/project/qrcodegen/1.8.0/) 的源码与 MIT 许可。
- `runtime/lib/python3.13/LICENSE.txt`、`app/licenses/` 附 CPython 3.13.18 与运行时依赖许可。运行时取自 [python-build-standalone 20261215](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215)，合并 arm64、x86_64 两个切片并选取应用需要的组件。
- `app/licenses/LICENSE.PyObjC.txt` 为 [PyObjC](https://github.com/ronaldoussoren/pyobjc) 13.1 的 MIT 许可，涵盖 Core、Cocoa、WebKit、Security 和 Quartz 桥接模块。
- `packages/` 中每个发行包对应的 `.dist-info/licenses/` 保存该包随附的许可，含 [cryptography 48.0.1](https://pypi.org/project/cryptography/48.0.1/)（Apache-2.0 或 BSD-3-Clause）、[cffi 2.1.1](https://pypi.org/project/cffi/2.1.1/)、[pycparser 3.12](https://pypi.org/project/pycparser/3.12/) 和 [truststore 0.10.5](https://pypi.org/project/truststore/0.10.5/)。

AppKit、WebKit、Quartz、Foundation 和 Security 由 macOS 提供。对应源码包内的 `dependencies.json` 列出构建工具与二进制依赖下载地址和 SHA-256。
