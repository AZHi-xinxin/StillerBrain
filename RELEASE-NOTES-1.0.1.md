# StillerBrain 1.0.1 · 流式等待保活

下载 [StillerBrain-1.0.1-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.1/StillerBrain-1.0.1-source.zip)，使用同页 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.1/SHA256SUMS.txt) 校验。Git 用户使用固定标签 `v1.0.1`。

## 流式等待保活

当上游模型已返回 `2xx` 流式响应头并进入较长思考、队列等待或持续发送上游 SSE 注释，而首条业务内容尚未到达时，网关现在会在等待期间定期向下游输出标准本地 SSE 保活注释（`: st-gateway keep-alive\n\n`），减少客户端在等待阶段提前触发读超时的概率。

- 默认间隔为 `15` 秒，可通过环境变量 `STBRAIN_GATEWAY_STREAM_KEEPALIVE_SECONDS` 调整（支持 `0` 至 `300` 秒；设为 `0` 可关闭等待保活）。
- 仅在收到上游 `2xx` 响应头后启动，不改变早期 `4xx`/`5xx` 原生错误透传，也不透传上游任意 SSE 注释内容。
- 保活注释仅用于维持连接活性，不进入最终正文归档、重放前缀或消息历史；若保活之后上游发生断流、非法帧或安全缓冲拦截，网关沿既有 SSE 错误收尾并释放会话锁。

## 更新方法

从 1.0.0 升级沿用原数据库、身份、配置与核心依赖，无表结构变更。电脑或服务器按 [保留数据升级](docs/INSTALL.md#从-100-保留数据升级到-101) 操作；手机本地部署按 [升级说明](docs/PHONE-UPGRADE.md) 使用新源码目录。

完整发行包包含源码、依赖锁、安装升级脚本、测试、文档和逐文件完整性清单。实际验证范围见 [本版验证](docs/UPDATE-VALIDATION.md)。
