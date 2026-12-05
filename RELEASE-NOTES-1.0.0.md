# StillerBrain 1.0.0 · AGPL 开源与 OpenCode Go 路由

下载 [StillerBrain-1.0.0-source.zip](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.0/StillerBrain-1.0.0-source.zip)，使用同页 [SHA256SUMS.txt](https://github.com/AZHi-xinxin/StillerBrain/releases/download/v1.0.0/SHA256SUMS.txt) 校验。Git 用户使用固定标签 `v1.0.0`。

## 正式采用 AGPL-3.0-only

ST 从本版起采用 GNU AGPL 第 3 版，支持个人与商业使用、修改和分发。完整标准文本、项目署名、贡献指南与第三方许可随源码提供。分发和修改版网络服务按许可证提供对应源码。

## OpenCode Go 与本地代理

网关增加按路由启用的 Go 会话标识。已核验的同一身份、路由与窗口在正常对话和工具续轮中使用稳定标识；辅助请求使用独立标识。流式与普通响应均支持。

默认路由和额外模型路由都可配置：`opencode_go_session=true` 启用 Go 会话头；同机 Chat Completions 代理可使用 loopback HTTP 地址。示例见 [网关配置](rikkahub_gateway/README.md#opencode-go-与本地适配代理)。

## 原生思考配对按路由选择

`native_self_thought` 支持 `auto/on/off`：自动模式沿用 DeepSeek 官方路由，`on` 为明确配置的兼容路由启用原生思考字段，`off` 使用 SYSTEM 配对文本。原生呈现配合当前请求的工具与思考设置使用。

自我定义中的思考与定义仍按原文逐组对应，使用 `assistant.reasoning_content` 与 `content` 发送。已有完整提交、局部编辑、同轮确认和独立 `self_thought` 开关继续可用，见 [自我定义编辑](docs/SELF-DEFINITION.md)。

## 更新方法

从 0.2.12 升级沿用原数据库、身份和配置，表结构与核心依赖保持一致。电脑或服务器按 [保留数据升级](docs/INSTALL.md#从-0212-保留数据升级到-100) 操作；手机本地部署按 [升级说明](docs/PHONE-UPGRADE.md) 使用新源码目录。

完整发行包包含源码、依赖锁、安装升级脚本、测试、文档和逐文件完整性清单。实际验证范围见 [本版验证](docs/UPDATE-VALIDATION.md)。
