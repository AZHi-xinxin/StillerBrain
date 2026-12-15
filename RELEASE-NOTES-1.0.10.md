# StillerBrain 1.0.10 更新说明

## 发语音遇到 400，先看错误码

如果 ST 在转发前拦下原声，仍会返回 HTTP 400，`error.type` 为 `stiller_gateway_error`，`error.code` 为 `input_audio_unsupported_route`。本版的 `error.message` 会用中文说明原因，给出对应操作。

| 提示涉及的设置 | 怎样处理 |
| --- | --- |
| 聊天模式 | 在普通聊天里选主模型发送原声。 |
| 接口 | 切换到已开启原声直传的 Chat Completions 线路。 |
| 线路授权 | 请管理员核对所选模型的[原声设置](stillerbrain_gateway/README.md#中转语音直传)。也可以先关闭该模型的「原生音频输入」，按已有设置使用独立原声分析或转写文字。 |

如果发原声时收到 `400 upstream_error`，说明上游拒绝了这次请求。请按发送时间核对服务商的请求记录，确认该接口和模型支持所发的音频格式。

## 查询哪些模型可以直传

使用网关凭证访问 `GET /v1/models`，在 `data` 中按模型 `id` 查找只读字段 `st_audio.enabled`。

- `true` 表示 ST 允许普通主聊天转发原声。实际发送还取决于助手和模型的音频设置，以及上游对录音格式的支持。
- `false` 表示该线路未开放原声直传。辅助模型也返回 `false`。
- 旧版 ST 缺少该字段时，客户端按能力未知处理，沿用原有选择。

从 1.0.8 起配置的中转授权继续生效。添加线路时，管理员在私有 `config.env` 的 `STBRAIN_GATEWAY_AUDIO_ROUTES_JSON` 数组里追加记录，填写 ST 模型名、含版本路径的上游基础地址和完整上游模型 ID。重启 ST 后刷新模型列表即可核对。

## 网关目录与升级

网关实现、测试与[配置指南](stillerbrain_gateway/README.md)现已集中到 `stillerbrain_gateway`。原启动命令及网关公开类的导入方式继续可用。宿主标识、接口契约和历史会话标识保持不变。

- **从 1.0.3 及以后版本更新**，先停止 ST。Windows 双击 `一键更新ST.bat`，Linux 或 macOS 在原源码目录运行 `./update_stiller.sh`。手机本地部署按[手机升级步骤](docs/PHONE-UPGRADE.md)操作。
- **新安装或从 1.0.2 及更早版本手动升级**，下载 [StillerBrain-1.0.10-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.10/StillerBrain-1.0.10-source.zip) 和 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.10/SHA256SUMS.txt)，核对后按[安装向导](docs/INSTALL.md)操作。已有实例保留原私有目录和数据库。
