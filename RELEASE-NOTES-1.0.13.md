# StillerBrain 1.0.13 · 从聊天和旧记忆库迁入 ST

- **导入聊天记录**。先预览会话，再勾选要导入的窗口，按天或按事件整理成普通记忆。支持 DeepSeek、Operit、Kelivo、RikkaHub、ChatGPT、Claude、北极星、Chatbox、Codex、Orbis 和通用文本格式。
- **搬迁已有记忆**。可从 Ombre（OB）后台、备份或其他库的导出文件读取。保留普通记忆原文，由整理模型补充分类、一句话、摘要和关键词。模块一「自我定义」留给原 AI 自己书写。
- 两种来源分别设置提示词。重新连接可查进度，沿用相同资料和分组方式可接着处理。

## 第一次迁入

1. 更新 ST，确认原 AI 已完成模块一激活。用手机或电脑浏览器打开目标网关的 `/v1/st/migration/`。例如网关为 `https://st.example.com/v1`，就打开 `https://st.example.com/v1/st/migration/`。
2. 核对目标地址，用部署目录 `config.env` 中的 `STBRAIN_HUMAN_TOKEN` 连接。选择来源，填入整理模型的 HTTPS 接口、模型 ID 和 API Key。
3. 聊天备份点「读取会话」时会整份上传至目标 ST。勾选会话并授权后，ST 将所选正文、角色、日期和提示词交给外部整理模型。搬迁旧库时，整理模型逐条读取普通记忆正文。模型服务可能按用量计费。
4. 先用一小段记录试导入，到星图检查结果。外部模型只读到当前批次和提示词，第一人称叙述可请原 AI 回看、修整。

[来源格式、反向代理与大文件设置](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.13/docs/MEMORY-IMPORT.md) · [连接星海](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.13/docs/ATLAS.md)

## 已有实例升级

等对话和写入完成后备份配置、数据库和附件，停止 ST。1.0.3 及以上版本可在原源码目录双击 `一键更新ST.bat`（Windows）或运行 `./update_stiller.sh`（Linux）。按原命令重启，沿用原身份、配置和记忆。

本版新增时区数据包 `tzdata==2026.6`。安装向导和一键更新按平台锁安装依赖。手动升级时，在原 ST 私有虚拟环境中按新版依赖锁安装后再启动。[安装与手动升级](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.13/docs/INSTALL.md) · [手机本地升级](https://github.com/AZHi-xinxin/StillerBrain/blob/v1.0.13/docs/PHONE-UPGRADE.md)

## 下载

| 想做什么 | 下载 | 使用方法 |
| --- | --- | --- |
| 新装或手动更新 ST | [ST 1.0.13 完整源码](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.13/StillerBrain-1.0.13-source.zip) | Windows 和 Linux 可用。1.0.3 起支持一键更新 |
| 用手机看星海 | [Android 1.1.11 安装包](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.13/StillerBrain-Atlas-Android-1.1.11.apk) | Android 8 起，需支持 WebGL 2 的 WebView 和 OpenGL ES 3.0 |
| 用电脑看星海 | [Linux 0.1.5 桌面版](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.13/StillerBrain-Atlas-Linux-0.1.5.zip) | 解压后按包内说明启动 |
| 自行构建星海 | [星海客户端源码合集](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.13/StillerBrain-Atlas-Clients-1.0.13.zip) | Android 1.1.11 和 Linux、Windows、macOS 桌面版 0.1.5 源码 |

[校验文件](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.13/SHA256SUMS.txt) · [全部附件](https://github.com/AZHi-xinxin/StillerBrain/releases/tag/v1.0.13)
