# 星海桌面 0.1.3 · Windows 与 macOS 公开测试版 1

把记忆星图放到电脑桌面上。打开后可以直接漫游示例、点亮星星、拍照，也可以绑定自己的 ST，让星图随记忆更新。

## 下载与打开

| 电脑 | 客户端 | 第一次打开 |
| --- | --- | --- |
| Windows 10 / 11，Intel 或 AMD 64 位 | [下载 Windows x64 版 · 24.9 MiB](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.3-preview.1/StillerBrain-Atlas-Windows-x64-0.1.3.zip) | 右键 ZIP 选「全部解压缩」，保留整个文件夹，进入「星海桌面」双击「星海桌面.exe」。 |
| macOS 13 及以上，Apple 芯片或 Intel | [下载 Mac 通用版 · 30.5 MiB](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.3-preview.1/StillerBrain-Atlas-macOS-0.1.3-universal.zip) | 解压后把「星海桌面.app」拖到「应用程序」，双击打开。 |

**两端都待真机验收。** Windows 版未签名，需 WebView2 Evergreen、.NET Framework 4.7.2 及以上和 WebGL 2。Mac 版采用临时签名，尚未完成 Apple 开发者签名与公证。首次启动可能遇到系统拦截。请核对下载来源和 [SHA-256 校验值](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.3-preview.1/SHA256SUMS.txt)。

## 三步试用

1. **看示例**　首页点「进入星海漫游」，选择亮星或打开「记忆星表」。点右上角的显示器图标回到首页。
2. **连接自己的星图**　使用已开启星图设备登记的 [ST 1.0.11](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.11)。点「绑定 ST」，填模型网关地址和网关 Key，再点「连接星海」。默认只显示匿名星点和关系。勾选「点星时显示一句话」会授权这台设备读取记忆摘要、银心和近期回复等文字。详见[设备授权说明](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.11/docs/ATLAS.md)。
3. **设为主屏壁纸**　选好视角和画质，点「设置桌面壁纸」选择动态或静态。动态模式下最小化窗口即可观看，点「管理动态壁纸 → 停止动态壁纸」可停止。静态模式请保留原壁纸图片，便于恢复。

[Windows 使用说明](https://github.com/AZHi-xinxin/StillerBrain/blob/atlas-desktop-v0.1.3-preview.1/Windows/使用说明.txt) · [Mac 使用说明](https://github.com/AZHi-xinxin/StillerBrain/blob/atlas-desktop-v0.1.3-preview.1/macOS/使用说明.md) · [Android、Linux 和 ST 正式版](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.11)

## 测试与反馈

Windows 已在 Wine、Mono 和浏览器中验证模拟连接、同步与画面。Mac 已完成隔离测试、双架构资源核验和浏览器画面检查。欢迎在 [Issues](https://github.com/AZHi-xinxin/StillerBrain/issues) 反馈首次启动、连接、主屏图标操作和壁纸恢复情况。请附上系统版本、芯片型号、复现步骤和脱敏截图，遮住连接密钥、配对码与记忆内容。

## 对应源码

[Windows 源码与构建脚本](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.3-preview.1/StillerBrain-Atlas-Windows-0.1.3-source.zip) · [macOS 源码与构建脚本](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.3-preview.1/StillerBrain-Atlas-macOS-0.1.3-source.zip) · [浏览两端源码](https://github.com/AZHi-xinxin/StillerBrain/tree/atlas-desktop-v0.1.3-preview.1)

本次仅发布桌面客户端。ST 服务端的正式更新入口保持在 1.0.11。
