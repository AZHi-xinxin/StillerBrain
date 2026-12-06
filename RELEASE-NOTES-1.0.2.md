# StillerBrain 1.0.2 · 自我定义思考段稳定投递与分阶段流式读超时

下载 [StillerBrain-1.0.2-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.2/StillerBrain-1.0.2-source.zip)，使用同页 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.2/SHA256SUMS.txt) 校验。Git 用户使用固定标签 `v1.0.2`。

## 1. 自我定义层 `self_thought` 稳定投递与显式标注

- **默认 `auto` 策略收紧为无损 SYSTEM 文本投影**：部分上游（如 DeepSeek 官方接口）会在出现后续 `user` 消息时剥离前置历史 `assistant.reasoning_content`，导致 `self_thought` 思考段在模型侧读成空。本版将默认 `native_self_thought="auto"` 与 `"off"` 统一走无损 SYSTEM 文本投影；仅当部署者显式为支持该形态的路由配置 `native_self_thought="on"` 时，才发送前置原生 `assistant` 消息。
- **SYSTEM 投影键名显式标注**：开启 `self_thought` 且思考非空时，配对条目投影为 `[{"自我定义的思考": ...}, {"对应定义": ...}]`（关闭或思考留空仍保持 `[{"定义": ...}]`），减少模型把自我定义思考段误认成普通正文或外部内容。
- **`takes_effect` 语义说明补齐**：`self_thought` 引导与回执保留既有 `takes_effect: "next_real_wake"` 字段，同时新增 `takes_effect_meaning` 明确区分“修改开关模式后从下一次真实唤醒生效”与“已开启时本轮已带入”。

## 2. 分阶段自适应流式读超时（兼容 Gemini 等大参数工具整块缓冲）

- 当上游（如 Google OpenAI 兼容 SSE 端点）在开始流式输出后，为生成数千字工具调用参数进行长时间整块缓冲时，原 `120` 秒统一读超时会提前切断连接并报 `upstream_unavailable`。
- 本版在 `upstream_limits_only=1` 下采用**两段自适应读超时**：
  - **等待响应头阶段**：沿用 `STBRAIN_GATEWAY_TIMEOUT_SECONDS`（默认 `120` 秒），上游建连或首响应头卡死仍快速释放窗口。
  - **收到 `2xx` 响应头后的流内读取阶段**：自动切换为 `STBRAIN_GATEWAY_STREAM_READ_TIMEOUT_SECONDS`（默认 `420` 秒 / 7 分钟，范围 `0`–`3600` 秒，`0` 表示不设流内读超时上限）。若通过 Xray/代理出站，请确保代理空闲超时不低于本值。

## 更新方法

从 1.0.1 / 1.0.0 升级沿用原数据库、身份、配置与核心依赖，无表结构变更。电脑或服务器按 [保留数据升级](docs/INSTALL.md#从-101-保留数据升级到-102) 操作；手机本地部署按 [升级说明](docs/PHONE-UPGRADE.md) 使用新源码目录。

完整发行包包含源码、依赖锁、安装升级脚本、测试、文档和逐文件完整性清单。实际验证范围见 [本版验证](docs/UPDATE-VALIDATION.md)。
