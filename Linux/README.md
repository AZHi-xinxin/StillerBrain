# StillerBrain Atlas · 星海桌面 0.1.4

[使用说明](使用说明.md) 包含启动、连接、漫游、拍照和 GNOME 壁纸操作。0.1.4 新增三种动态壁纸播放模式、闲置巡航和逐星可选文字。

## 从源码运行与打包

进入此目录，运行 `sh ./打开星海`。窗口由 `sky.py` 创建，`compose.py` 将 `ui/scene.html` 中的星图、着色器与内嵌图像和同目录的交互脚本、样式组合。网络协议在 `atlas_client.py`，壁纸由 `wallpaper.py`、`wall_render.py` 和 `extension/` 实现。`wall_protocol.py` 校验星图帧和逐条文字请求。壁纸进程只在选用闲置启动后，通过 Mutter 的 `GetIdletime` 读取空闲时长。

在源码目录运行 `python3 -B -m unittest -v test_wallpaper.py` 可使用合成数据核对播放设置、单句授权、消息过期、空闲时长和窗口切换。

运行以下命令可在当前目录生成 Linux ZIP 并打印 SHA-256。也可以把输出目录作为第一个参数传给脚本。脚本只用 Python 标准库，固定收录文件、顺序、权限和时间戳。相同 Python 与 zlib 环境下重复打包得到相同字节。

```sh
python3 -B build_zip.py
```

[项目许可](LICENSE) · [署名](NOTICE) · [依赖与第三方许可](THIRD_PARTY_NOTICES.md)
