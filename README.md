# 星海桌面 0.1.4 · 桌面测试版 1 · 自动漫游与记忆巡航

动态壁纸现在可以自己飞近一颗记忆星，停留片刻，再去下一颗。也可以让星海等到你离开电脑后再出发。

## 下载安装

使用 0.1.3 的朋友，请先停止动态壁纸并退出旧版，下载对应系统的 0.1.4，解压到新目录。保留旧版可随时切回。

| 系统 | 下载 | 打开方式 |
| --- | --- | --- |
| Windows 10 / 11，Intel 或 AMD 64 位 | [Windows x64](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/StillerBrain-Atlas-Windows-x64-0.1.4.zip) | 右键选「全部解压缩」，保留整个文件夹，双击「星海桌面.exe」。 |
| macOS 13 及以上，Apple 芯片或 Intel | [Mac 通用版](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/StillerBrain-Atlas-macOS-0.1.4-universal.zip) | 解压后把「星海桌面.app」拖到「应用程序」，双击打开。 |
| Linux，推荐 Ubuntu 26.04 | [Linux 运行包，含源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/StillerBrain-Atlas-Linux-0.1.4.zip) | 在解压后的「星海桌面」文件夹里运行 `sh ./打开星海`。动态壁纸使用带 XWayland 的 GNOME 50。 |

[SHA-256 校验文件](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/SHA256SUMS.txt) · [Windows 说明](https://github.com/AZHi-xinxin/StillerBrain/blob/atlas-desktop-v0.1.4-preview.1/Windows/使用说明.txt) · [Mac 说明](https://github.com/AZHi-xinxin/StillerBrain/blob/atlas-desktop-v0.1.4-preview.1/macOS/使用说明.md) · [Linux 说明](https://github.com/AZHi-xinxin/StillerBrain/blob/atlas-desktop-v0.1.4-preview.1/Linux/使用说明.md)

## 让壁纸自己走进星海

1. 点首页「设置桌面壁纸」，选择 **记忆巡航**，开始时间选 **立即播放**。点「预览」可在窗口里先看效果。Linux 首次使用动态壁纸时按提示安装组件，注销并重新登录。
2. 点「设为动态壁纸」，最小化主窗口。要换模式或停止，回到首页点「管理动态壁纸」。想亲自点选星星时，点「进入星海漫游」。
3. 想等离开电脑再播放，可以选闲置 1、3、5 或 10 分钟。恢复键鼠操作后，画面会回到原取景。

| 播放方式 | 桌面效果 |
| --- | --- |
| 静谧星海（默认） | 保持选好的取景，星系缓缓旋转。 |
| 星际漫游 | 沿预设路线飞近亮星，穿过银心与星云，再回到远景。 |
| 记忆巡航 | 随机拜访记忆星，每颗停留约 11 秒，沿途回望整片星海。 |

**显示自己的记忆**　可以先用示例星图体验。要看自己的星星，点「绑定 ST」，填写模型网关地址和网关 Key，连接已开启星图设备登记的 [ST 1.0.11](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.11)。详见[设备授权说明](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.11/docs/ATLAS.md)。

**桌面文字默认关闭。** 想在星星旁读到一句话，先在星图连接中开启「一句话」，再选「记忆巡航」，勾选「本次在桌面显示记忆原句或摘要」。文字在桌面和屏幕共享中可见。停止壁纸或重开应用后，需要重新勾选。

## 桌面测试范围

三个版本已完成打包核对和隔离测试。Windows 已验证浏览器画面与模拟通信，Mac 已验证双架构文件和临时签名，Linux 已在隔离桌面验证双窗口播放。实际桌面挂载、不同显示器和真实 ST 联动还需各平台实机反馈。

Windows 版未签名，使用 WebView2 Evergreen、.NET Framework 4.7.2 及以上和 WebGL 2。Mac 版使用临时签名，尚未完成 Apple 开发者签名和公证。首次启动时系统可能提示拦截。请核对下载来源与校验值。欢迎到 [Issues](https://github.com/AZHi-xinxin/StillerBrain/issues) 提供系统版本、芯片型号和复现步骤，截图时请遮住密钥、配对码与记忆内容。

## 对应源码

[Windows 源码与构建脚本](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/StillerBrain-Atlas-Windows-0.1.4-source.zip) · [macOS 源码与构建脚本](https://github.com/AZHi-xinxin/StillerBrain/releases/download/atlas-desktop-v0.1.4-preview.1/StillerBrain-Atlas-macOS-0.1.4-source.zip) · [Linux 源码与构建脚本](https://github.com/AZHi-xinxin/StillerBrain/tree/atlas-desktop-v0.1.4-preview.1/Linux) · [桌面完整源码](https://github.com/AZHi-xinxin/StillerBrain/tree/atlas-desktop-v0.1.4-preview.1)

本次只更新桌面测试版。ST 服务端的正式更新入口保持在 1.0.11。
