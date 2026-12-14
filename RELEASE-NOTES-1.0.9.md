# StillerBrain 1.0.9 更新说明

## 把一段短片交给模型

在支持视频的客户端选一段 MP4，问一句「开头和结尾的动作有什么不同？」。ST 会按你选的线路处理画面和声音。

| 线路 | 视频如何发送 |
| --- | --- |
| [Gemini](docs/GEMINI-COMPATIBILITY.md#短视频经-st-发送) | ST 把当轮整段 MP4 连同音轨发给 Google。可配置 Flash 3.8、Argon 4 和 Carbon 4。 |
| [GPT-6.3 Astra](docs/ASTRA-VIDEO.md) | 官方和 ZenMux 入口分别配置。模型选择要看的时间段，ST 按需返回画面和声音。一轮可能产生多次上游请求。 |

每轮可发送一段 MP4，最长 60 秒，最大 14 MiB，画面最多 2,073,600 像素。原片功能默认关闭。管理员可在 Linux 上[选装视频解码器](docs/ASTRA-VIDEO.md)并启用相应线路，重启 ST 后在客户端刷新模型列表。平时只用文字、语音或本地抽帧，可直接沿用原配置。

## 字幕跟着视频走，配文用于回忆

例如你发了一段带字幕的视频，配文是「还记得我们上次来的时候吗？」。兼容客户端发送的字幕和时间点会作为附件资料交给模型，ST 用你的配文检索记忆。只有视频时，本轮也会单独划分，避免重复采集上一条消息。详见[数据与隐私](PRIVACY.md)。

## 一次查几件事，再接着聊

- 同一轮反复使用一份工具目录时，ST 复用已完成的参数定义检查，逐个核对实际调用和回执。并发数量由客户端安排。
- GPT Responses 连续发起多批工具调用时，即使客户端把相邻批次合成一条历史消息，ST 也会按调用 ID 和参数还原可核对的分组，保留续轮需要的上下文。
- 修复客户端查询线程状态后立刻发消息，偶尔复用到已关闭连接的问题。

## 安装与更新

- 新安装请下载 [StillerBrain-1.0.9-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.9/StillerBrain-1.0.9-source.zip) 和 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.9/SHA256SUMS.txt)，按[安装向导](docs/INSTALL.md)操作。
- 从 1.0.3 及以后版本更新，请先停止 ST。Windows 双击 `一键更新ST.bat`，Linux 或 macOS 在源码目录运行 `./update_stiller.sh`。手机本地部署请看[手机升级步骤](docs/PHONE-UPGRADE.md)。
- 本版沿用原数据库结构和核心依赖。视频按线路选装。已用合成媒体和模拟上游核验协议，实际线路可用性取决于部署环境和上游账户。
