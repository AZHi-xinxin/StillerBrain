# 星海桌面 · Windows x64 0.1.4

直接使用请看 [使用说明](使用说明.txt)。星图、着色器和设备通信协议派生自 ST 1.0.11 随附的 Linux 桌面客户端。程序入口为 src/StarSea.cs。主页面和壁纸页面通过 compose.py 合成并嵌入 EXE。WebView2 只加载本地页面。主窗口通过私有管道调用 bridge/worker.py，按行交换 UTF-8 JSON。设备凭据通过当前用户 DPAPI 加密。壁纸默认只接收数值星图和取景设置。

## 动态壁纸

在「设置桌面壁纸」里选静谧星海、星际漫游或记忆巡航。后两种可选「立即播放」或闲置 1、3、5、10 分钟后开始。闲置模式每秒通过 GetLastInputInfo 读取上次输入距今的秒数，移动鼠标或按键会回到原取景。

记忆巡航中，已授权 ST 一句话的用户可另行开启本次桌面文字。主窗口按停靠星点读取一句话，壁纸收到的是当前星点的一行文字。src/WallpaperCruise.cs 校验当前星图版本、星点下标、请求编号及闲置状态。停止壁纸后重新选择是否显示文字。

## 构建

准备 Python 3.11 或更高版本和 .NET 8 SDK。在此目录执行下列命令。脚本通过 HTTPS 下载 packages.lock.json 固定的依赖并核对 SHA-256，已下载的文件可放入 .cache 离线使用。

    python -B build_windows.py --out dist

Linux 也可以交叉编译。在 PATH 中提供 dotnet，或用 --dotnet 指定完整路径。编译目标为 x64 .NET Framework 4.7.2。源码包与主包一并生成。使用 SHA256SUMS.txt 校验。

## 验证

- 在装有 cryptography 的 Python 环境中运行 python -B tests/bridge_smoke.py。Windows 可使用解压包内的 bridge\python.exe -I -B tests\bridge_smoke.py 解压目录\bridge。只使用临时授权文件。
- tests/bridge_integration.py 的开头列出了合成 ST 联调条件。使用独立测试环境。
- Python 安装 Playwright、Chromium 和 Pillow 后执行 python -B tests/browser.py，检查连接、同步、壁纸和 PNG/JPEG 导出。页面测试模拟 WebView2 消息通道。
- 用 Roslyn 同时编译 tests/DesktopWallpaperTest.cs 和 src/DesktopWallpaper.cs 为控制台测试程序，引用 System、System.Core、System.Windows.Forms 和 System.Drawing，运行该程序。使用模拟桌面和临时文件。
- 同法编译 tests/WallpaperCruiseTest.cs 和 src/WallpaperCruise.cs，引用 System、System.Core 和 System.Web.Extensions。模拟闲置、恢复输入、授权开关、过期响应和星点变更。
- 实机需核对常规账户双击启动、中文路径、100% 与 150% 缩放、扫码或手动绑定、动态壁纸下图标点击、键鼠唤回与字幕开关、资源管理器重启、最小化同步、退出停止、静态恢复和多显示器主屏切换。
