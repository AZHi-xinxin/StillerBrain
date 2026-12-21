# StillerBrain 1.0.12 · 更稳定的对话缓存

- Gemini 4 Carbon 在 Google 官方兼容接口上支持布局 v4。发送时间和附件资料跟随对应消息，实时观察、当轮记忆和换窗交接单独列在本轮消息后面。
- 工具调用中途收到的整理提醒随新增内容送达，保留并行工具调用和对应结果的顺序。
- 网关补充前后两次请求的差异位置与缓存用量诊断，便于分别排查新一轮对话和同轮工具调用。

## 怎么用

沿用 `STBRAIN_GATEWAY_CONTEXT_LAYOUT=tail-context-v2`。网关和控制服务一起升级后，在 Google 官方 `chat_completions` 线路选择 `gemini-4-carbon`，用默认缓存策略发起普通文字对话。网关日志中的 `stbrain-context-layout/4` 表示本轮已启用新布局。原生视频和自定义缓存策略沿用原有布局。

查看命中率时，分开统计每轮第一条请求和后续工具请求。用上游报告的命中量总和除以这些请求的输入量总和，缺少命中量的请求单独计数。[布局与配置](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.12/docs/CACHE.md) · [用量排查](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.12/docs/CACHE-TROUBLESHOOTING.md)

## 已有实例升级

等当前对话与写入完成，备份配置、数据库和附件，再停服更新。1.0.3 及以上可在原安装目录双击 `一键更新ST.bat`（Windows）或运行 `./update_stiller.sh`（Linux）。更新后按原命令启动，沿用原身份、数据库、模型线路和星图授权。[新装与早期版本升级](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.12/docs/INSTALL.md) · [手机本地升级](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.12/docs/PHONE-UPGRADE.md)

## 下载

| 想做什么 | 下载 | 使用方法 |
| --- | --- | --- |
| 新装或手动更新 ST | [ST 1.0.12 完整源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.12/StillerBrain-1.0.12-source.zip) | Windows 和 Linux 可用。1.0.3 起支持一键更新 |
| 用手机看星海 | [Android 1.1.10 安装包](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.12/StillerBrain-Atlas-Android-1.1.10.apk) | Android 8 起，需支持 WebGL 2 的 WebView 和 OpenGL ES 3.0 |
| 用电脑看星海 | [Linux 0.1.3 桌面版](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.12/StillerBrain-Atlas-Linux-0.1.3.zip) | 解压后进入「星海桌面」，运行 `sh ./打开星海`。依赖见包内说明 |
| 自行构建客户端 | [星海客户端源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.12/StillerBrain-Atlas-Clients-1.0.11.zip) | 内含 Android 与 Linux 源码和构建说明 |

[校验文件](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.12/SHA256SUMS.txt) · [全部附件](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.12)

本次更新 ST 后端。星海 Android 1.1.10、Linux 0.1.3 和客户端源码包沿用上版文件。已安装这些客户端的用户更新 ST 即可。[连接星图与开启一句话摘要](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.12/docs/ATLAS.md)
