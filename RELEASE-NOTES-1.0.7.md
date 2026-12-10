# StillerBrain 1.0.7 更新说明

## 用原声和模型对话

在支持这项功能的客户端里选择带音频输入能力的模型，并为当前助手启用原声发送。发送一条用户语音后，模型能同时听到录音和看到转写，例如听出仅在录音里说出的数字。ST 使用随附文字召回和采集记忆。同一用户轮的工具续调可以再次带上同一段原声。发出下一条用户消息后，历史语音以文字呈现。

Google 官方 OpenAI 兼容接口上的 `gemini-4-argon` 和 `gemini-3.8-flash` 已分别用合成的 MP3、WAV 验证。四次请求均携带文字和工具，两款模型都成功用工具报告了只在录音中出现的内容。选择其他路由前请核对音频支持；当前轮音频发往不支持的路由时，网关会返回错误。

### 客户端如何发送

使用 Chat Completions 的 `messages`。最新一条 `role: "user"` 消息最多附一段录音，音频文件上限为 1,258,291 字节（约 1.2 MiB，按 Base64 编码前计算）。连续发送两条语音时，第二条请求保留前一条的文字，只附第二条的原声。当前消息的 `content` 数组包含以下两项。

- `{"type":"text","text":"[语音条转写] 明天早上见。"}`。没有转写时可放一条简短的语音提示。
- `{"type":"input_audio","input_audio":{"format":"mp3","data":"…"}}`。`data` 填入原始音频文件的纯 Base64，`format` 使用 `mp3` 或 `wav`。

向未启用原声的路由发送音频时，网关返回 `input_audio_unsupported_route`。同一工具续轮如换成另一段录音，会返回 `input_audio_continuation_mismatch`。请求总大小还受运行中的网关、反向代理和上游服务限制。音频接收方和本地存储范围见[数据与隐私说明](PRIVACY.md)。

## 更新

- **从 1.0.3 至 1.0.6 升级**。先停止 ST，Windows 双击 `一键更新ST.bat`，Linux 或 macOS 在原源码目录运行 `./update_stiller.sh`。手机在 Termux 外层运行 `python -B scripts/install_phone.py update --execute`。
- **从 1.0.2 及更早版本升级**。从本版 Release 下载 `StillerBrain-1.0.7-source.zip` 和 `SHA256SUMS.txt`。解压后运行 `python -B scripts/check_source_package.py` 校验完整性，按[安装文档](docs/INSTALL.md)或[手机升级文档](docs/PHONE-UPGRADE.md)保留原私有目录与数据库升级。
