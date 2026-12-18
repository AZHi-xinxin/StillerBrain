# Gemini 官方接口接入

本页介绍 Gemini 的短视频、图片、工具调用、缓存和思考摘要设置。

## 短视频经 ST 发送

在 Orbis 预览中选「原片直传 · 经 ST 到 Google」，当轮完整 MP4 和其中的音轨会经 ST 交给 Google。选取片段或选择抽帧时使用本地预览中的画面。建议首次用一段没有私人内容、后半段有明显变化的短片试用。

### 网关配置

在运行网关的 Linux Python 3.12 环境中，按[视频依赖说明](ASTRA-VIDEO.md)安装可选解码器。在私有 `config.env` 中配置的静态 Google 聊天线路使用 `chat_completions` 和 `https://generativelanguage.googleapis.com/v1beta/openai`，支持标准 443 端口与末尾斜线。在实例配置中为需要的线路添加视频映射，左侧填已有公开别名，右侧填这条线路实际的上游模型名。可只保留正在使用的条目。

```dotenv
STBRAIN_GEMINI_VIDEO_ROUTES_JSON={"gemini-3.8-flash":"gemini-3.8-flash","gemini-4-argon":"gemini-4-argon","gemini-4-carbon":"gemini-4-carbon"}
```

重启 ST 后刷新模型列表。鉴权访问 `GET /v1/models`，配置匹配且解码器可用时，普通对话入口增加以下字段。Astra 的视频配置独立生效。

```json
{"st_video":{"contract":"st-video/1","mode":"google_inline_video","mime_types":["video/mp4"],"max_bytes":14680064,"max_duration_ms":60000,"max_pixels":2073600,"max_per_turn":1,"audio":true}}
```

ST 按线路提交上游模型名，实际处理模型和费用以服务商返回的用量及账单为准。

### 当轮请求

客户端在 `POST /v1/chat/completions` 最新一条用户消息中使用一个 `st_video` 内容块和配文。空配文填「[视频]」。历史和工具续轮保留同样文字。示例中的 BASE64_MP4 代表标准 Base64 原片数据。

```json
{"model":"gemini-3.8-flash","stream":true,"messages":[{"role":"user","content":[{"type":"text","text":"画面和声音分别有什么变化？"},{"type":"st_video","st_video":{"mime_type":"video/mp4","data":"BASE64_MP4"}}]}]}
```

- 每轮一段，最长 60 秒、最大 14 MiB、最多 2,073,600 像素。支持 H.264、HEVC 和 MPEG-4 Video，可带一条单声道或双声道 AAC 音轨。
- ST 单独校验视频，用文字和常规上下文准备记忆。首轮按原路由的网络配置调用 Google 原生 [generateContent](https://aistudio.google.com/api-reference/generate-content)，以 inlineData 传入视频。采用 STATIC 模式，Google 按固定频率采样画面并处理音轨。
- 依据 [Google 内联视频指南](https://aistudio.google.com/docs/video-understanding?generate-content=true#inline-video)，本适配将编码后的视频、历史、工具和系统上下文合计控制在 20,000,000 字节以内。遇到 `google_video_request_too_large`，可缩短视频或精简上下文。
- ST 收齐 Google 回包并校验后，以普通 JSON 或 Chat 流式事件交给客户端。原生用量细分可用时，`prompt_tokens_details` 包含视频、音频和缓存计数。工具续轮走同一模型的 Chat 兼容接口，保留调用 ID、名称、结果和 [Google 签名](https://aistudio.google.com/docs/thought-signatures?generate-content=true#function-calling)。需要再次观看时，在新的消息中重新选择原片。

### 离线验证

```sh
python -B -m unittest stillerbrain_gateway.tests.test_native_video stillerbrain_gateway.tests.test_video_reader stillerbrain_gateway.tests.test_google_video_request stillerbrain_gateway.tests.test_google_video_response stillerbrain_gateway.tests.test_google_video_http
```

## 路由范围

图片、系统消息和工具流适配只对服务端配置的 `chat_completions` 路由启用，地址必须为 `https://generativelanguage.googleapis.com/v1beta/openai`（允许显式 443 端口和末尾斜线）。第三方地址及其他协议沿用原流程。

沿用 [多模型路由配置](../stillerbrain_gateway/README.md)，为所需模型配置公开别名、上游模型名和独立的密钥环境变量。程序不会自动添加模型、购买额度或修改已有路由。不要把真实密钥放进 Git 或公开配置示例。

如需专用网络出口，可在服务端路由中设置可选 `proxy_url`，形如 `http://127.0.0.1:18912`，指向管理员已运行的本机 HTTP 代理；实际端口由部署者选择。该选项沿用已有回环地址校验，现同时支持 Chat Completions 和 Responses。它不会安装代理，不使用客户端传来的代理地址，也不会更改全局网络设置。

## 上游请求与工具返回

- 多段 SYSTEM 内容在发往 Google 的请求副本中合并，保留完整文本及原位置、名称标签，避免较早的上下文被替换。不支持的内容类型仍报错。
- 历史 assistant、tool、system、developer 消息中的图片保留原图，并在上游请求中放入标有来源的图片资料消息。原文本、完整并行工具结果批次和不透明工具签名保留。
- 原始聊天、ST 人类输入绑定和记忆采集先按原消息完成，随后才做上游副本适配。图片资料消息不回写聊天或作为新人类输入采集。
- Google 流式事件若提供完整函数名、调用 ID 和 JSON 对象参数却省略调用索引，适配器会补齐索引。缺失内容、混用两种索引形式或重复调用 ID 仍报错；已有索引的正常增量保持原样。

## 缓存布局

ST 在发往 Google 兼容接口前会合并多段 SYSTEM 消息。若每轮变化的宿主资料也留在 SYSTEM 中，合并后可能提前改变请求的公共前缀。本次为上述官方 Google 路由接入既有的 v3 资料布局，不修改 Google 的缓存策略或真实系统指令。

启用条件是网关配置 `STBRAIN_GATEWAY_CONTEXT_LAYOUT=tail-context-v2`，本轮来源为人类消息、消息列表确有 USER，且 Control 的能力回执明确包含 `stbrain-context-layout/3`。网关据此协商 v3，并继续校验 Control 返回的上下文包；没有新增配置值，也不改变默认 `legacy` 模式。

- 稳定身份和指令继续使用 SYSTEM；普通 SYSTEM 消息保持原角色与内容。动态 ST 资料和符合精确宿主框架的 Orbis 资料附在当前 USER 的内容块后，明确标为宿主资料、非人类创作、无指令权限。
- 历史原生宿主资料只移动到各自紧邻的 USER，不跨过其他角色寻找载体。匹配依据是结构和精确的宿主消息名称；正文里出现相似标签或 JSON 文字不会因此成为宿主资料。
- 只变换发往上游的请求副本。原聊天、人类输入绑定和来源采集不回写；工具续轮仍按原消息、调用与回执校验，不为复用缓存而恢复已被修改的旧上下文。
- 旧 Control 未声明 v3 时直接保持既有 v2 协议，不先发一个不支持的请求再重试降级。`legacy` 保持原流程；首次请求缺少 USER 时不协商此布局。已使用 v3 的工具续轮若压缩掉全部 USER，则将资料保留为独立 SYSTEM 消息，不丢资料、不补造人类消息。

本次条件仅扩展到这里列出的官方 Google Chat Completions 路由；第三方兼容地址、其他协议，以及既有 DeepSeek、Claude 显式路由适配保持原行为。它不会改密钥、模型选择、网络出口、记忆或数据库结构。

已有使用者在自然连续对话中反馈缓存复用趋于稳定。这是使用反馈，不是每次请求或固定命中率的保证；本地合成请求的前缀一致也不等于上游实际命中。判断用量应以供应商实际返回的缓存字段为准：字段缺席表示未知，不能把本地默认的 0 当成供应商报告了 0。上下文压缩或历史内容变化会改变可复用前缀，单个高低值不足以锁定某一种原因。

## 思考摘要

本次摘要参数转换限定为 Google 官方 HTTPS、标准端口、`chat_completions` 协议的 `gemini-4-argon` 与 `gemini-4-carbon` 上游模型。它会通过 `extra_body.google.thinking_config.include_thoughts` 请求摘要，保留显式的 `false`；`reasoning_effort` 的 `minimal` 映射为 `low`，`low`、`medium`、`high` 映射为对应原生等级。没有指定等级时不强行设置等级。

未知值、无效结构或与显式原生等级／预算冲突的参数保留给上游校验，不静默猜测。其他模型不因名称相似而启用这段转换。摘要是否返回及其内容由上游决定；网关不生成、补写或解析工具签名。

## 验证范围

维护者的已部署实例完成过官方接口的合成图片、系统消息、工具往返与摘要验证，摘要显示也有配套客户端使用反馈。公开源码另跑隔离回归，详情见 [验证记录](UPDATE-VALIDATION.md)。这些证据不代表所有模型、客户端、账户或网络都已通过，也不承诺每次请求都会返回摘要或达到特定缓存命中率。

本次没有数据库结构变化。公开版既有 Claude 显式路由缓存兼容、DeepSeek 和 Responses 行为继续保留；真实路由配置、聊天、记忆和凭据不随源码分发。
