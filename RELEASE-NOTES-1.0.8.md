# StillerBrain 1.0.8 更新说明

## 让兼容中转也能接收原声

如果直连时能听见语音，经过 ST 却收到 `input_audio_unsupported_route`，现在可以给这条线路单独开启原声转发。先确认上游支持 Chat Completions 的 `input_audio`。把下面三个示例值换成现有路由的 ST 模型名、上游基础地址和上游模型 ID，整行写入私有 `config.env`。

```dotenv
STBRAIN_GATEWAY_AUDIO_ROUTES_JSON=[{"public_model":"my-gemini","upstream_base_url":"https://relay.example/v1","upstream_model":"gemini-example"}]
```

重启 ST，给助手开启主模型原声直传，并为该模型开启音频输入。新增中转默认关闭。开启后中转和模型服务将接收当轮录音。每次可附一段 MP3 或 WAV 和文字，工具续轮沿用同一段录音。历史与记忆使用文字。详见[配置说明](rikkahub_gateway/README.md#中转语音直传)与[隐私说明](PRIVACY.md)。

## ZenMux 接入与缓存

- GPT-6.3 Astra 支持当轮语音及工具续轮，下一轮文字恢复原接口。Astra 与 GPT-5.6 Sol 在最近三条历史用户消息处设置缓存标记，方便下一轮复用相同的对话前缀。
- Claude Opus 4.6 和 5.5 对最近三轮历史用户消息请求一小时缓存，修正部分响应把缓存读写分开统计时的用量显示。客户端已有的缓存设置优先。
- Opus 5.5 普通聊天可显示服务返回的思考摘要，并支持图片与连续工具调用。模型每轮自行决定是否产生摘要。

按[路由对照表](docs/CACHE.md#zenmux-模型配置)设置模型名和接口。工具列表、历史或模型改变时，首轮可能重建缓存。实际命中和费用以服务商用量为准。

## 更新

本版沿用原有数据库结构和核心依赖。保留私有目录及原路由配置。

- **从 1.0.3 至 1.0.7 升级**。先停止 ST，Windows 双击 `一键更新ST.bat`，Linux 或 macOS 在原源码目录运行 `./update_stiller.sh`。手机在 Termux 外层运行 `python -B scripts/install_phone.py update --execute`。
- **从 1.0.2 及更早版本升级**。从本版 Release 下载 `StillerBrain-1.0.8-source.zip` 和 `SHA256SUMS.txt`。解压后运行 `python -B scripts/check_source_package.py` 校验完整性，按[安装文档](docs/INSTALL.md)或[手机升级文档](docs/PHONE-UPGRADE.md)保留原私有目录与数据库升级。
