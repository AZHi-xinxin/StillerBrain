# StillerBrain 1.0.11 · 星海漫游

## 下载

| 想做什么 | 下载 | 使用方法 |
| --- | --- | --- |
| 新装或手动更新 ST | [ST 1.0.11 完整源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.11/StillerBrain-1.0.11-source.zip) | Windows 和 Linux 可用。1.0.3 起支持一键更新 |
| 用手机看星海 | [Android 1.1.10 安装包](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.11/StillerBrain-Atlas-Android-1.1.10.apk) | Android 8 起，需支持 WebGL 2 的 WebView 和 OpenGL ES 3.0 |
| 用电脑看星海 | [Linux 0.1.3 桌面版](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.11/StillerBrain-Atlas-Linux-0.1.3.zip) | 解压后进入「星海桌面」，运行 `sh ./打开星海`。依赖见包内说明 |
| 自行构建客户端 | [星海客户端源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.11/StillerBrain-Atlas-Clients-1.0.11.zip) | 内含 Android 与 Linux 源码和构建说明 |

[校验文件](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.11/SHA256SUMS.txt) · [全部附件](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.11)

## 第一次连接

已部署 ST 的用户只需更新服务，再按设备下载客户端。初次打开可以先看示例。

1. 在 ST 连接设置中找到**模型网关地址和单个网关密钥**。优先使用设备可访问的 HTTPS 地址，例如 `https://st.example.com/v1`。地址与密钥分开填写。
2. **Android** 点左上角「绑定 ST」→「连接星图」。想读文字时，点「已连接」→「开启一句话摘要」，再输入网关密钥并确认。
3. **Linux** 点「绑定 ST」，按需勾选「点星时显示一句话」，再点「连接星海」。进入漫游可点星或打开「记忆星表」。首页「设置桌面壁纸」提供 GNOME 静态壁纸。动态壁纸已在 GNOME 50 的 XWayland 主屏环境验证。
4. **Orbis** 在支持星图的版本中，打开星图连接设置，选择「使用已有 ST 连接」，选取已配置的 ST 模型网关并授权。

基础授权仅展示匿名星点、时间、类型和关系。**一句话摘要授权会让这台设备读到记忆文字**，包括摘要或原文首句、标题或工具提示、银心自我定义的段首句和短期回复首句，以及合并记录。限制自动召回的可见记录也可能显示摘要。已有摘要授权的客户端升级后可直接读取扩展内容。只在本人信任的设备上开启，公开投屏前可在连接设置关闭摘要。

## 本次更新

- 星海新增单星摘要、银心自我定义、记忆汇合和短期记忆流星。独立 Android、Linux 客户端可以直接连接自己的 ST 网关。
- Google 官方兼容线路的 Gemini 4 Carbon 支持原声直传和思考摘要请求，保留显式关闭选项。
- 调整部分 Gemini、GPT、Claude 和 DeepSeek 线路的上下文排列，减少临时状态对重复前缀的影响。实际命中量看上游返回的用量。

## 已有实例升级

更新前备份配置、数据库和附件。等待对话与写入完成。1.0.3 起可在原安装目录双击 `一键更新ST.bat`（Windows）或运行 `./update_stiller.sh`（Linux）。[新装与早期版本升级](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.11/docs/INSTALL.md)。沿用原有身份、模型线路与星图开关。旧实例若尚未开启星图设备登记，请按[配置升级指南](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.11/docs/ATLAS.md)核对配置。手机本地运行 ST 请看[手机升级说明](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.11/docs/PHONE-UPGRADE.md)。

Android 独立版沿用 1.1.10 原签名。Linux 桌面版 0.1.3 修复了漫游相机保存图片时无法打开文件对话框的问题。上述下载中的桌面客户端适用于 Linux，Windows 用户可以运行 ST 后端并从手机连接。
