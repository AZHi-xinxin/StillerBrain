# 通过 ST 给 Astra 发送一段视频

ST 接收 Orbis 当轮选中的完整 MP4。模型先按问题选时间段，ST 在内存中解码并返回带时间戳的画面和所需的声音。上游收到的是这些片段。普通工具续轮沿用同一个模型，只带本轮文字和工具上下文。之后如需重新查看视频，可在新消息里再选一次。

## 安装视频解码器

先在运行网关的 Linux Python 3.12 环境安装项目的常规依赖（含 Pillow），再安装可选解码器。锁文件包含 Linux x86_64 和 arm64 的 PyAV wheel 摘要。已验证 x86_64。

```sh
# 在 ST 源码目录执行。自定义安装请替换为实例的私有目录。
ST_PRIVATE="$HOME/StillerBrain-private"
"$ST_PRIVATE/venv/bin/python" -B -m pip install --require-hashes --only-binary=:all: -r requirements-astra-video-linux.lock
"$ST_PRIVATE/venv/bin/python" -B -c 'from stillerbrain_gateway.video_reader import available; assert available()'
```

只用 Gemini 时，完成上面的安装后，按 [Gemini 短视频配置](GEMINI-COMPATIBILITY.md#短视频经-st-发送)填写静态路由和视频映射即可。

## 配置两个独立入口

视频使用私有 `config.env` 中的静态主聊天路由。下面是额外路由示例，`api_key_env` 指向本机已有的密钥变量。已有同名路由时，沿用原别名、密钥变量、网络出口和文本协议。新增条目合入原数组，每个配置项写一行。

```dotenv
STBRAIN_GATEWAY_ROUTES_JSON=[{"public_model":"openai-astra-63","upstream_base_url":"https://api.openai.com/v1","upstream_model":"gpt-6.3-astra","api_key_env":"STBRAIN_UPSTREAM_ROUTE_OPENAI_API_KEY","api_mode":"responses"},{"public_model":"zenmux-astra","upstream_base_url":"https://zenmux.ai/api/v1","upstream_model":"openai/gpt-6.3-astra","api_key_env":"STBRAIN_UPSTREAM_ROUTE_ZENMUX_API_KEY","api_mode":"chat_completions"}]
```

实例 config.env 中的开关为单行 JSON。下面的例子给官方入口启用 OpenAI 原生读片工具，给 ZenMux 入口启用 ST 兼容工具。

```text
STBRAIN_ASTRA_VIDEO_ROUTES_JSON={"openai-astra-63":"openai","zenmux-astra":"zenmux_tools"}
```

| 选项 | 上游 | 读取方式 |
|---|---|---|
| openai | OpenAI | [Responses 视频读取](https://developers.openai.com/api/docs/guides/tools-video-understanding)，由 ST 执行 client 模式的 video_read |
| zenmux_tools | ZenMux | [Responses](https://zenmux.ai/docs/api/openai/openai-responses.html) 函数调用。模型用 st_read_video 选时间、帧率和音轨，ST 回送带时间戳的图像和可选 WAV |
| zenmux | ZenMux | 上游已验证能透传原生 video_read 时使用，与 OpenAI 同协议 |

每个别名单独选一种方式。ST 只请求该别名的上游，失败后由用户决定是否改用抽帧。移除开关中的对应条目并重新加载配置即可停用该入口的视频。部署者应分别用合成短片核实相应账号、模型与出口。一次读片可能产生多次上游计费，返回的 usage 累加各次成功响应中的用量。

重启 ST 后，在客户端刷新模型列表。

## Orbis 对接

鉴权 GET /v1/models，按当前连接和模型 id 查询 data 列表。可读片的普通对话入口包含以下 st_video 对象，兼容工具模式另带 transport 字段，值为 st_function。能力取决于显式配置、精确的上游和解码器。客户端在缺少声明、选取局部片段、超过限制或用户选择抽帧时沿用原预览。

```json
{"contract":"st-video/1","mode":"responses_video_read","mime_types":["video/mp4"],"max_bytes":14680064,"max_duration_ms":60000,"max_pixels":2073600,"max_per_turn":1,"audio":true}
```

POST /v1/chat/completions 示例。data 为标准 Base64 原文，以下用占位符表示。无配文用 [视频]。只在最新真人消息携带一次，其他轮次使用同样文字。独立语音另发。

```json
{"model":"openai-astra-63","stream":true,"messages":[{"role":"user","content":[{"type":"text","text":"后半段画面和声音有什么变化？"},{"type":"st_video","st_video":{"mime_type":"video/mp4","data":"BASE64_MP4"}}]}]}
```

- 每条一段自包含、非分片 MP4，14 MiB 以内，最长 60 秒，画面最多 2,073,600 像素，单边最多 4096。支持 H.264、HEVC、MPEG-4 Video，可带一条单声道或双声道 AAC 音轨。入口请求体预算需同时容纳编码后的原片、历史消息和工具目录。
- 每次至多取 64 帧，帧与音频地址合计 16 MiB。单轮最多 6 批读取、12 次调用、32 MiB 媒体地址。帧按显示方向裁剪和缩放，时间段含起点、止于终点前。声音为 16 kHz 单声道 WAV。ZenMux 兼容工具的画面长边最多 768 像素。
- ST 先剥离视频再准备记忆。视频读取在一次 Chat 请求内完成，Responses 使用 store=false，重放时保留加密推理与调用顺序。ST 用 JSON 或 SSE 返回最终回复，流式等待期间按网关配置保活。
- input_video_unsupported_route 提示刷新模型列表。invalid_input_video 提示检查容器和片长。video_frames_not_read 表示模型没有实际读取画面。video_upstream_error 保留上游 HTTP 错误状态，便于区分线路和用量问题。

## 本机验收

运行以下离线测试，使用合成短片和模拟上游。装好解码器后，视频专项应全部执行。两条实际供应商线路的可用性需要单独实测。

```sh
python -B -m unittest stillerbrain_gateway.tests.test_native_video stillerbrain_gateway.tests.test_video_reader stillerbrain_gateway.tests.test_astra_video stillerbrain_gateway.tests.test_zenmux_video stillerbrain_gateway.tests.test_video_http
```
