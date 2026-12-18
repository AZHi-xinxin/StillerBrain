# 星海桌面 macOS 0.1.4

[使用说明](使用说明.md) · [许可](LICENSE) · [署名](NOTICE) · [依赖说明](THIRD_PARTY_NOTICES.md)

同一份应用包提供 Apple 芯片与 Intel 两种架构。桌面协议、设备授权、扫码配对和渲染来自 StillerBrain 1.0.11 的 Linux 星海 0.1.3。Mac 端入口为 `launcher.c` 和 `sky.py`。主窗口在非持久化 WKWebView 中加载本地页面，ST 请求由单独的串行线程执行。`vault.py` 在 macOS 登录钥匙串中保存独立设备凭据。`wallpaper.py` 的无边框窗口在主屏图标下绘制星海，接收数值形式的星点、时间、视角、画质和颜色设置。`background.py` 用 NSWorkspace 记录和恢复主屏图片。

### 动态壁纸

设置通过本地消息同步。选择闲置启动时，AppKit 定时器约每秒读取一次 [Quartz 会话闲置秒数](https://developer.apple.com/documentation/coregraphics/cgeventsource/secondssincelasteventtype%28_%3Aeventtype%3A%29)，恢复操作或查询失败时回到静谧星海。主窗口和壁纸的摘要请求按编号正负分别排序。记忆巡航开启本次文字显示后，壁纸通过当前星图的星点序号和一次性请求编号向主窗口索取一条摘要，授权和星点标识留在主窗口。切换星图、撤销授权或停止壁纸会让旧请求失效。

## 构建

在 x86_64 Linux 上使用 Python 3.12 及以上版本和 curl。首次构建会核对锁定依赖并缓存到 `downloads/`。可通过 `--cache` 和 `--out` 指定缓存和成品目录。

```sh
python3 -B build.py
python3 -B verify.py dist/StillerBrain-Atlas-macOS-0.1.4-universal.zip
```

脚本使用 Zig 0.14.1 交叉编译启动器，内置 CPython 3.13.18 和依赖，再用 apple-codesign 0.29.0 对应用做 ad hoc 临时签名。`verify.py` 从 ZIP 读取每个 Mach-O 的两个切片，核对代码页、Info.plist、资源摘要和动态库路径。

## 验证

安装 Python cryptography 后，可运行合成协议与壁纸状态测试。

```sh
python3 -B -m unittest -v test_desktop
```

测试仅使用回环地址的模拟网关、内存钥匙串和临时壁纸文件。页面测试使用 Node.js、playwright-core、Chromium 和 Python Pillow。设置 `PLAY` 为 playwright-core 模块目录，`BIN` 为 Chromium 可执行文件路径，运行 `bash render.sh`。测试在临时目录生成合成星图和导出画面。

## Mac 验收

解压后在应用所在目录检查两个架构和本机签名验证结果。

```sh
lipo -archs 星海桌面.app/Contents/MacOS/StarSea
codesign --verify --deep --strict --verbose=2 星海桌面.app
```

分别在 Apple 芯片和 Intel Mac 上核对启动、网络访问与 HTTPS、钥匙串保存和重开、扫码回执、漫游、快照、拍照、主屏静态壁纸恢复、动态壁纸在最小化和显示器变化后的播放与同步、三种播放模式、闲置启动与恢复工作时的远景切换、本次文字授权和关闭退出。应用分发还需单独处理 Developer ID 签名和 Apple 公证。
