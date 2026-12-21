# StillerBrain 网关

ST 网关为 Orbis 等 OpenAI 兼容客户端提供生成前记忆注入、本轮工具调用绑定和上下文接续。安装向导提供完整服务的启动命令。开发环境加载私有配置后，可用 `python -B -m stillerbrain_gateway.server` 单独启动网关。

[使用指南](../docs/GUIDE.md) · [短期换窗指南](../docs/SHORT-TERM-MEMORY.md) · [路由管理](ROUTE_MANAGEMENT.md) · [运维说明](../docs/OPERATIONS.md)

## 一轮对话怎样经过网关

1. 新用户消息到达，网关向 ST 控制面申请真实轮次。
2. 运行时准备本轮稳定自我与相关记忆快照。
3. 网关按选定布局加入精确的 ST 消息，校验并确认注入。
4. 请求转发给原模型服务；普通思考和正文按流式协议逐步交付。
5. 工具调用经相应协议与权限处理后交给客户端；普通工具错误可由客户端回传，结果继续进入聊天。
6. 普通回答完成或受控失败后结束该轮；下一条真实用户消息建立新快照。

已激活的自我与普通记忆各按设置参与上下文。核心编辑期间继续使用当前活动自我，候选材料通过对应工具主动读取。模块一的提交、后来复核与再后来激活仍是独立阶段。

## 客户端怎样填写

| 设置 | 内容 |
| --- | --- |
| 供应商类型 | OpenAI 兼容 |
| Base URL | 部署者提供的网关 HTTPS 地址，末尾 `/v1` |
| API Key | 独立的 `STBRAIN_GATEWAY_TOKEN` |
| 模型 ID | 部署配置的 `STBRAIN_GATEWAY_MODEL`，保留客户端识别模型能力所需的真实 ID |
| ST MCP | 单独连接对应 `/mcp` 地址与 MCP 凭证 |

临时别名可能影响客户端对工具、视觉等能力的识别，部署时应核对实际模型 ID 和客户端能力设置。上游地址和 API Key 保存在网关私有配置里；不要把上游密钥填成客户端的网关 Token。

流式输出可开启。思考设置、图片、原生 `tools` 与 `tool_choice` 按上游兼容契约传递；支持情况由实际模型与客户端共同决定。

## OpenCode Go 与本地适配代理

服务端维护者可为默认路由配置：

```sh
STBRAIN_GATEWAY_NATIVE_SELF_THOUGHT=on
STBRAIN_GATEWAY_OPENCODE_GO_SESSION=1
```

| 配置 | 用法 |
| --- | --- |
| `STBRAIN_GATEWAY_NATIVE_SELF_THOUGHT` | `auto`（默认）在官方 `api.deepseek.com`（含 `/v1`）且带可用工具、思考开启的请求上自动启用原生 `assistant.reasoning_content` + `assistant.content` 配对，其余上游或无工具请求回落到无损 SYSTEM 显式配对文本（`自我定义的思考` / `对应定义`）；`on` 对明确配置的其他兼容路由强制启用原生配对；`off` 始终使用 SYSTEM 显式配对文本 |
| `STBRAIN_GATEWAY_STREAM_READ_TIMEOUT_SECONDS` | `upstream_limits_only=1` 时分阶段流式读超时：等待上游响应头阶段沿用 `STBRAIN_GATEWAY_TIMEOUT_SECONDS`（默认 `120` 秒），收到 2xx 响应头后流内静默读超时自动切换为本值（默认 `420` 秒 / 7 分钟，范围 `0`–`3600`，`0` 为不设上限），兼容长思考与 Gemini 大参数工具调用整块缓冲；若走 Xray/代理出站须同步确认代理空闲超时 ≥ 本值 |
| `STBRAIN_GATEWAY_OPENCODE_GO_SESSION` | `1` 为当前 Chat Completions 路由附带稳定的 `x-opencode-session`；默认 `0` |

开启 `self_thought` 并写入思考与定义配对后，有效工具与思考请求会按条目顺序发送 `assistant.reasoning_content` 和 `assistant.content` 原文。前端选择思考模式并提供工具目录。工具续轮复用本轮路由与配对。

直连 Go 时，上游基础地址填写 `https://opencode.ai/inference/go/openai/v1`。使用本地适配代理时，填写它提供的 Chat Completions 基础地址，支持 `localhost`、`127.0.0.1` 和 `::1` 的 HTTP 地址。Go 会话标识按已确认的 ST 身份、路由和前端窗口区分，同一窗口的正常连续对话使用同一标识；前端提供 `x-st-thread-id` 或 `x-session-id`，也可沿用 Orbis 的窗口来源标记。仅有单轮绑定时，工具连续调用共享该轮标识。无记忆辅助请求使用独立的请求标识。请求使用 ST 自身的 User-Agent。

额外路由在 `STBRAIN_GATEWAY_ROUTES_JSON` 中分别配置，例如：

```json
[
  {
    "public_model": "my-go-relay",
    "upstream_base_url": "http://127.0.0.1:8040/v1",
    "upstream_model": "deepseek-v4-flash",
    "api_key_env": "STBRAIN_UPSTREAM_ROUTE_GO_API_KEY",
    "native_self_thought": "on",
    "opencode_go_session": true
  }
]
```

示例地址与模型名按实际服务填写，密钥保存在对应环境变量。保存私有环境配置后，在正常维护时重启 ST 网关生效。

## 缓存布局

`STBRAIN_GATEWAY_CONTEXT_LAYOUT` 支持：

| 值 | 布局 |
| --- | --- |
| `legacy` | 原兼容路径；源码在变量省略时采用此值 |
| `anchored-v1` | 稳定层前置，动态层绑定在本轮初始用户消息之前 |
| `tail-context-v2` | 稳定层前置，动态层置于本次客户端消息之后 |

新示例配置选择 `tail-context-v2`。它让较长聊天前缀保持稳定，同时把当前 ST 提示放在接近生成的位置。工具续轮复用同一份 ST 帧，当前客户端消息仍如实传递。旧配置省略变量时保留原布局。

**Gemini 4 Carbon** 使用 Google 官方兼容接口时，沿用 `tail-context-v2`。网关与控制服务会为符合条件的普通对话协商 `stbrain-context-layout/4`，将发送时间随对应消息保留，实时资料单独排列。详见 [Gemini 缓存布局](../docs/GEMINI-COMPATIBILITY.md#缓存布局)。

当前源码还包含 **DeepSeek V4 Pro 配套适配（已包含于 0.2.4）**：配置仍选 `tail-context-v2`，当实际上游模型是 `deepseek-v4-pro`、Control 明确支持新布局且本轮有真人消息时，自动协商 `stbrain-context-layout/3`。稳定身份与系统指令保持 SYSTEM；本轮动态资料在来源、记忆采集、工具授权与哈希确认之后，作为标明来源的资料块附在当前人类消息中。不会把这些资料写回聊天记录或当人类原话采集。工具续轮复用本轮资料；整理后没有人类消息时保留独立 SYSTEM 帧，不伪造人类消息。

DeepSeek V4 Pro 在上述 v3 布局下，也会将紧邻历史人类消息的 `orbis_host_data_v1` 宿主资料附回对应消息，避免已保存的发送时间等资料逐轮增加 SYSTEM 帧、影响缓存复用。这只改变发送给上游的请求副本；聊天原文、记忆采集和工具续轮的历史校验保持原样。普通 SYSTEM 消息不会被移动；旧协议、Flash 与其他未启用此布局的模型保持原行为。缓存改善仍以服务返回的用量为准，不保证固定命中比例。

### Claude 个别模型的缓存兼容

修复 Claude 个别模型命中率问题。若某条 Claude 模型连接在多轮聊天中持续报告零缓存，可由服务端维护者为它启用兼容布局：

```sh
STBRAIN_GATEWAY_CONTEXT_LAYOUT=tail-context-v2
STBRAIN_CLAUDE_CACHE_ROUTES_JSON='["my-claude"]'
```

列表填写服务端已有的**公开模型名称**（例如 `my-claude`），不是访问地址或密钥。该项默认空列表，仅作用于明确列出的 Claude Chat Completions 路由；请求正文和客户端请求头不能打开它，其他模型以及 Responses 路由保持原处理。保存配置后需由维护者安排重启才能生效。

Control 宣告支持并验证 v3 布局后，将当前动态资料以及各条历史人类消息相邻的宿主时间资料放回所属消息的独立资料块。稳定身份和系统指令保留，原聊天记录、原始人类文本、记忆采集与工具授权不改写。普通 SYSTEM、未知标签和跨角色的资料不移动；图像和工具调用/结果顺序保留。旧 Control 不支持时继续已有布局，不额外重试。

这项兼容处理不保证所有服务或每次请求都命中，也不改变模型上下文容量。启用后用服务实际返回的缓存用量核对结果。


Orbis 的本机记忆、身体资料需由配套客户端用标准消息名称 `orbis_host_data_v1` 标识，网关不解析正文标记来猜来源。**只更新一端不足以保证改善**；旧 Control 无能力声明时保持原协议，Flash 与其他模型保持原布局。12 次合成官方 Pro 请求中，新旧完整布局的第 3/4 轮分别约 99%/0%；这不是用户原聊天或任意中转的命中率保证。已有实例不会因下载源码自动重启或升级。

缓存命中以供应商返回的 usage 为准。实际本地使用已收到命中改善的反馈；详细机制、观察方式与边界见 [CACHE](../docs/CACHE.md)。

## 工具调用与执行结果

网关从本轮客户端实际提供的工具目录建立名称与参数 Schema 哈希绑定。上游工具片段需要完整重组；ST 受管工具、受限通路与自定义执行策略仍验证相应权限。0.2.4 的普通原生工具分发允许部分未知名称/参数错误交由客户端返回错误；这些项目没有 ST 执行凭证，不伪造绑定，也不再仅因普通工具错误中断其有效同批调用。

客户端应保留 MCP 参数 Schema，包括本地 `$defs` / `$ref` 及其约束，不能只拷贝顶层 `properties` 后删掉定义。网关按实际收到的目录验证，不会凭空补回客户端丢失的 Schema。刷新目录与完整工具续轮都应纳入客户端验收。

0.2.4 按客户端实际聊天历史续聊；当前可核对的调用 ID、名称、参数与执行记录可获得对应回执，未核对的历史不会伪造执行证明。目录变更、历史整理或旧上下文失效不再一概中断普通聊天；恢复用 `tool_continuation` 来源建立所需上下文，不捕获为本轮真人消息。目标工具是否真正成功仍由实际执行器提供证据；ST 不自动重新执行历史工具。

`X-ST-Thread-ID` 可提供额外的会话一致性检查。它与调用血缘共同工作；聊天正文、模型名和自填“执行绑定”字段都不是身份签发入口。

## 多模型路由与只读能力

原 `STBRAIN_GATEWAY_MODEL`、`STBRAIN_UPSTREAM_*` 继续定义默认路由。可选 `STBRAIN_GATEWAY_ROUTES_JSON` 添加最多 16 条额外路由；完整 JSON 不超过 64 KiB，密钥字段用 `api_key_env` 指向形如 `STBRAIN_UPSTREAM_ROUTE_EXAMPLE_API_KEY` 的独立环境变量，不在 JSON 内写明文 `api_key`。模型目录只公开模型 ID，不公开上游密钥。

显式未知模型会拒绝，不回落到默认上游。每次生成固定已选路由；0.2.4 的工具历史续聊在客户端明确切换到已配置模型后可按当前路由重建上下文，不把旧模型私有推理状态移给新模型。需要通过独立人类界面添加/更新路由时，参阅 [人类路由管理](ROUTE_MANAGEMENT.md)：默认关闭，管理 Token 与聊天 Token 分离，不把该能力提供给模型。

鉴权接口 `GET /v1/models/<经过 URL 编码的公开模型 ID>/balance` 只为当前实现支持的官方 DeepSeek 上游提供余额查询；其他供应商或中转不承诺支持，不能把“不支持/未知”显示成余额为零，也不查询默认路由来冒充所选模型。此接口不生成聊天。

`/v1/models` 同时广告 `input_origin_contract=st-input-origin/1` 和 `busy_wait_contract=st-busy-before-generation/1`。客户端应先核对能力再启用对应交互；这些能力字符串不是认证凭证。

## 普通对话通路与非人类来源

咨询对端正文与平台唤醒可以作为明确标记的普通对话事件：设置 `X-ST-Source-Kind: consultation-peer` 或 `consultation-wake`，并提供稳定窗口标识及有效 `X-Request-ID`。省略来源头沿用普通人类消息路径。来源帧 `ST_INPUT_ORIGIN_V1` 明示 `human_authorization=false`；对端内容不因此成为人类授权。

该普通通路仍使用当前已认证的 ST 身份、记忆策略与已允许工具，不因隐藏聊天 UI 而另建无记忆身份。旧的 `X-ST-Execution-Profile: consultation-active-readonly` / `consultation-archiving` 是另一条受限通路，不捕获或注入这套 30 分钟短期交接，也不能与上述来源头混用。客户端仍须实现正文转发、窗口绑定、工具执行和结束/公开动作；模型在正文中写“可公开”或“结束”不等于 ST 已执行这些动作。

正式部署启用精确执行绑定时，新的人类消息直接接替未完成的旧轮：无须等待旧工具回包、旧连接收尾或 300 秒超时。Gateway 与 Control/runtime 必须一起升级，Control 的 `st-human-replacement/1` 回执确认新轮接管；旧轮已发工具不会自动重放，已完成的业务写入不会撤销。旧执行引用失效，旧响应/定时器不能覆盖新轮。这里的“接替”不是声称外部 Shell 或服务进程已经停止。

自动唤醒及未启用精确执行绑定的旧开发模式仍可能返回 `human_turn_in_progress`。仅附带 `retry_class=busy_before_generation`、`generation_started=false`、`retry_after_ms=1000` 的特定响应表示尚未开始本次生成；不授权重放已有输出或结果未知的请求。新消息须使用新的事件标识；同一已接受事件的重发不会再次执行，也不能打断它的后继轮次。

## 失败怎样反馈

当前工具参数失败会尽量给出安全的错误码、工具名、公开字段和校验类型，帮助找到需要调整的位置。原始参数值、用户正文和凭证不进入这份诊断。

| 常见错误码 | 含义 |
| --- | --- |
| `tool_not_advertised` | 调用了本轮目录之外的名称；刷新 MCP 目录，按当前完整名称从新的用户轮次继续 |
| `tool_arguments_schema_invalid` | 模型给出的工具参数未通过本轮公开 Schema |
| `upstream_incomplete_stream` | 上游在完整结束前断开 |
| `upstream_stream_limit_reached` | 流式传输总量达到配置上限 |
| `upstream_buffer_limit_reached` | 待验证内容的缓冲达到配置上限 |
| `upstream_tool_buffer_limit_reached` | 暂扣工具尾段达到独立预算；该批工具未释放，不可据此声称已执行 |

尚未开始输出时使用对应 HTTP 错误；已经输出安全前缀时，网关使用原生 SSE `error` 结束，并发送 `[DONE]`。失败不生成伪造的模型正文或成功结束标记，不自动重放工具或调高输出额度。0.2.4 对已经提交工具结果的当前模型步骤保留有界进程内重试状态；匹配重试可复用已完成响应或重新生成当前答案。明确停止或新真人消息使旧状态失效；其他结果未知的操作不能据此盲目重发。

正常结束的空正文、空格或仅思考响应直接完成本轮，不生成 `upstream_empty_completion` 或 `upstream_output_limit_reached`，也不自动再请求一次来补正文。上游的结束原因和用量原样保留；是否需要追问由用户决定，下一条消息可以正常开始。只收到 `[DONE]` 的静默回复也正常结束。真实断流、上游明确错误和不完整工具调用仍按各自协议处理，不冒充成功。

人称预览额外字段的提示会说明带 `/` 的合法路径形式，并按当前公开工具契约提供示例；额外键的显示经过安全限制，参数原值留在诊断范围之外。普通工具错误可交给客户端生成工具错误结果；ST 授权、受限通路或协议检查失败仍会拒绝相关调用。重试前先读取已有目标的当前状态，可避免把更早已完成的操作重复执行。

客户端如何长期展示 SSE 错误取决于其实现。有些版本只短暂显示错误卡，历史记录可能只留下已经收到的思考。反馈时保留时间和错误码，有助于区分客户端显示、上游结束方式与工具参数失败。本轮诊断增强提供定位线索，历史“长思考后截断”的每一种原因仍需对应日志核实。

## 启动与边界配置

推荐先按 [GUIDE](../docs/GUIDE.md) 配置独立空白实例，再通过 [OPERATIONS](../docs/OPERATIONS.md) 启动。私有环境已经加载时可运行：

```powershell
python -B -m stillerbrain_gateway.server
```

常用配置示例：

```dotenv
STBRAIN_GATEWAY_CONTEXT_LAYOUT=tail-context-v2
# 0.2.4 默认 1：模型传输由上游限制；以下 MAX_* 预算仅设为 0 时用于模型传输
STBRAIN_GATEWAY_UPSTREAM_LIMITS_ONLY=1
STBRAIN_GATEWAY_MAX_BODY_BYTES=2097152
STBRAIN_GATEWAY_MAX_TOOL_TAIL_BYTES=33554432
STBRAIN_GATEWAY_MAX_STREAM_BYTES=67108864
STBRAIN_GATEWAY_MAX_REQUEST_BODY_BYTES=50331648
```

| 配置 | `UPSTREAM_LIMITS_ONLY=0` 时的默认预算与用途 |
| --- | --- |
| `MAX_BODY_BYTES` | 2 MiB：单事件、普通待检查缓冲及非流式响应等通用限制 |
| `MAX_TOOL_TAIL_BYTES` | 32 MiB：从首个工具片段开始暂扣的流式尾段；可配 1 KiB–32 MiB，硬上界 32 MiB |
| `MAX_STREAM_BYTES` | 64 MiB：整段流式传输；可配 1 KiB–64 MiB |
| `MAX_REQUEST_BODY_BYTES` | 48 MiB：客户端请求体；可配 1 KiB–48 MiB |

0.2.4 默认 `STBRAIN_GATEWAY_UPSTREAM_LIMITS_ONLY=1`，模型请求/响应/SSE/工具尾段/目录数量/整轮总时长不使用下面旧预算；Responses 适配也遵守同一设置。连接和网络空闲超时、协议完整性、认证、权限及非模型接口预算仍有效。大请求需要部署者配置合适的入口限流、内存与并发。

表中配置均带 `STBRAIN_GATEWAY_` 前缀。工具尾段按 SSE 事件的传输字节计量，包含重复字段与包装，不是文件原始长度或工具参数净长度；小文件的极细分片也会变大。在旧预算模式下，增大尾段预算不改变单事件预算；两种模式都保留凭证检查、协议完整性和对应权限验证。超限不截断参数、不改写事件、不自动重放。

已交付的普通思考和正文无需整轮滞留内存；工具批次仍在完整验证前暂扣。内存峰值另含解析对象和副本，应预留并发余量。以上字节数与模型 token 输出额度是不同设置，并不能解决模型自身输出截断。

健康检查路径为 `/health`；模型目录与生成接口使用网关 Bearer Token。开发模板端口为 `18796`，实际地址以配置为准。

网关、MCP、宿主、人类通道及上游凭证分别配置，运行数据库和秘密放在仓库外。服务默认使用本机监听，由受控 HTTPS 入口向授权设备提供访问。

当前内部 Control 与模型上游 HTTP 客户端均使用 `trust_env=False`，不继承 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY` 或环境 CA 设置；上游也不自动跟随重定向。依赖环境代理或私有 CA 的旧部署需先核对网络与证书兼容性，不能假定原环境变量仍生效。本版未提供一个可替代它们的通用代理环境配置入口；不要以关闭 TLS 验证绕过证书错误。

当前会话与未完成工具链在单实例内维护。更新前结束或明确终止未完成链，完成备份和维护切换后，用新用户轮验收；多实例部署需要另行实现共享会话与工具调用状态。

协议实现与合成测试在本目录；当前发布验证见 [UPDATE-VALIDATION](../docs/UPDATE-VALIDATION.md)。

## 短视频和字幕

- 原片入口由管理员在静态路由上按别名启用。客户端通过鉴权的 `GET /v1/models` 查找对应的 `st_video` 字段。见 [Astra 读片](../docs/ASTRA-VIDEO.md) 和 [Gemini 原片](../docs/GEMINI-COMPATIBILITY.md#短视频经-st-发送)。
- 字幕能力单独协商。成功的 `POST /v1/turns/thread-status` 返回 `X-ST-Attachment-Data-Projection: non-system-v1`。客户端核对原有的协议、线程、模型和 challenge 后，可将 `orbis_attachment_data=v1` 资料放在紧邻用户消息之前的 `orbis_host_data_v1` 中。ST 在上游请求中把字幕和时间点放入该条用户消息的资料区。
- 同轮沿用相同工具目录时，ST 复用工具参数定义检查。客户端按调用 ID 收齐同一批结果后提交续轮。GPT Responses 会按已核对的 ID 和参数还原被合并的连续批次。

## 中转语音直传

鉴权读取 `GET /v1/models`，按模型 ID 查 `st_audio.enabled`。布尔值表示 ST 当前是否允许普通主聊天转发原声，辅助线路返回 `false`。字段缺失时按未知处理，保留原有选择。直传还需用户启用助手和模型开关，并由上游支持该格式。

收到 ST 的 `400 input_audio_unsupported_route` 时，原声在转发前被拦下。可先关闭该模型的「原生音频输入」，按现有设置使用原声分析或转写文字。直传适用于普通主聊天和 Chat Completions 线路。管理员可按下方说明核对原声授权。若错误码为 `upstream_error`，请核对上游的请求记录和音频支持。

1.0.8 起，管理员可为已支持 Chat Completions `input_audio` 的中转逐条启用当轮原声。先确认服务商和模型支持相同格式，并核对语音接收方。选择已有的主聊天路由，在私有目录的 `config.env` 另起一行写入以下配置。三个示例值都要替换。

```dotenv
STBRAIN_GATEWAY_AUDIO_ROUTES_JSON=[{"public_model":"my-gemini","upstream_base_url":"https://relay.example/v1","upstream_model":"gemini-example"}]
```

- `public_model` 对应客户端选择的 ST 模型 ID。默认路由取 `STBRAIN_GATEWAY_MODEL`。
- `upstream_base_url` 取该路由的上游基础地址，包含版本路径，如 `/v1`。地址末尾的斜线可省略。
- `upstream_model` 取服务商的完整模型 ID，保留渠道前缀、大小写和空格。

保留原有路由和密钥配置。多条记录写在同一个 JSON 数组里，每个 ST 模型名写一次，最多 128 条。改完重启 ST，在客户端给助手打开主模型原声直传，并为该模型开启音频输入。可用一条带转写的短录音验证，让模型复述仅录音里出现的数字。收到 `input_audio_unsupported_route` 时，核对以上三项、Chat Completions 接口和普通用户聊天模式。更换中转或上游模型时同步更新对应记录。

额外路由默认为 `[]`。删掉指定记录并重启即可取消该项授权。Google 官方兼容接口上的 `gemini-4-argon`、`gemini-4-carbon`、`gemini-3.8-flash` 和[指定的 ZenMux Astra 路由](../docs/CACHE.md#astra-的原声消息)沿用内置支持。

每次随用户文字发送一段 MP3 或 WAV，编码前最多 1,258,291 字节。工具续轮可带同一段原声，下一轮的历史与 ST 记忆使用随附文字。详见[客户端消息格式](../RELEASE-NOTES-1.0.7.md#客户端如何发送)和[语音接收方](../PRIVACY.md)。
