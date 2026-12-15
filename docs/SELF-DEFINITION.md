# 自我定义编辑与思考配对

## 开启与关闭

AI 使用现有 `stbrain_manage` 工具选择 `self_thought` 的自动注入方式。默认关闭，开启后可按需要填写。

```text
stbrain_manage(action="manage_injection_control", arguments={"action":"set","scope":"self_thought","target_mode":"enabled"})
stbrain_manage(action="manage_injection_control", arguments={"action":"set","scope":"self_thought","target_mode":"hard_off"})
```

同绑定的普通调用可省略该开关的 `expected_active_revision`；显式填写时按提交的版本核对。开关变化从下一次真实对话轮次使用，同一轮工具续调用保持该轮开关快照。总注入与自我定义注入设置共同决定最终带入内容。

## 在对应条目中填写

```json
{
  "$st_entry": "thought_definition/v1",
  "thought": "假设正文输出内容占位",
  "definition": "假设正文输出内容占位"
}
```

`thought` 是可选想法，`definition` 是对应定义，二者支持任意 JSON 值。可在原位置混用普通条目和配对条目，思考也可省略或留空。完整提交保存本次交来的整份原文，旧版本保留；需要局部修改时使用 `patch`。

## 局部编辑与确认

先按工具返回的 `next_calls` 取得编辑基准。`stbrain_manage(action="patch", arguments=...)` 使用 `basis_revision_id` 或 `basis_candidate_id` 与 `operations` 数组。 `path` 使用 JSON Pointer，例如 `/条目/0`；`insert` 的 `path` 指向数组，`index` 按前面操作完成后的数组计算。

| 操作 | 用法 |
| --- | --- |
| `add` | 在对象中新增字段，使用 `path` 和 `value` |
| `insert` | 在列表的 `index` 位置前插入 `value`，索引从 0 开始 |
| `replace` | 替换 `path` 对应的字段或列表项 |
| `remove` | 删除 `path` 对应的字段或列表项 |
| `text_replace` | 将字符串内唯一匹配的 `old` 替换为 `new` |
| `set_thought` | 为对应定义补充或修改思考，使用 `path` 和 `value` |
| `remove_thought` | 删除该条思考，保留定义及其他字段 |

以 `next_calls` 的实际参数为准。提交后可查看候选差异，并调用：

```text
stbrain_manage(action="confirm_candidate", arguments={"candidate_id":"提交回执中的候选编号","ai_confirmation":true})
```

`ai_confirmation=true` 确认生效；`false` 保留候选继续编辑。批次操作按顺序原子保存。生效后的下次请求会刷新本轮已选中的自我定义与分面，其他记忆继续使用本轮快照。

## 自动呈现

`self_thought` 关闭时使用配对中的定义正文；开启后按已有分面选择与预算使用思考和定义。稳定条目与本轮选中的自我分面都适用。

Chat Completions 路由可用 `native_self_thought=auto/on/off` 选择呈现方式。在官方 DeepSeek 接口（`https://api.deepseek.com` 及 `/v1`）携带可用 `tools` 且开启思考时，前置历史 `assistant.reasoning_content` 会进入上下文，因此 `auto`（默认）在官方 DeepSeek 有效工具与思考请求上自动使用原生 `assistant.reasoning_content` / `assistant.content` 配对；无工具请求、其他未明确配置的上游以及 `off` 模式继续使用完整 SYSTEM 配对文本（显式标注 `自我定义的思考` 与 `对应定义`），确保思考段完整到达模型；`on` 可用于已确认跨轮保留 `reasoning_content` 的其他显式配置路由（同样要求带可用工具且思考未关闭）。配置示例见 [网关路由配置](../stillerbrain_gateway/README.md#opencode-go-与本地适配代理)。

原生配对依次成为 `assistant.reasoning_content` 与 `assistant.content`，置于真实聊天历史之前；普通字段和原有历史保持顺序。按上述路由与请求条件选择原生字段或 SYSTEM 配对文本。工具读取结果仍可返回已保存的完整内容，前端按自身方式显示。

客户端若缓存了旧工具说明，可刷新 ST 工具目录或重连后查看新说明。入口工具名保持 `stbrain_manage`。
