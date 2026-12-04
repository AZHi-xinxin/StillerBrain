"""A small stable toolbox; selected actions retain the original guarded path."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from runtime.compact_tool_routes import (
    ACTION_CATEGORIES, CATEGORIES, CompactRouteError, DISCOVERY_TOOL,
    MANAGE_TOOL, resolve_compact_action,
    SELF_ACTION_ALIASES, compact_action_target,
)
from runtime.execution_binding import EXECUTION_CONTRACT, EXECUTION_TOOLS
from runtime.injection_control import SELF_THOUGHT_OPTIONAL_NOTICE
from .public_contract import payload_schema_for_intent, argument_repair_guidance

DISCOVERY_DESCRIPTION = (
    "常用入口不是全部能力；其余 ST 操作只是收进分类工具箱，没有要求人类逐个开关。"
    "想改自己的提示词/安全阀、开关浮现、改写人称、整理归纳记忆或读调用经验时，"
    "我可以自行来这里找，不必等人类提醒。"
    "按分类找 ST 功能，不必切换 MCP 档位。省略参数列分类；category 列该类操作；"
    "action 返回一个操作的完整参数说明。分类：people 人物认识、self 自我定义、person 人称与存前提醒、"
    "diy 自写提示词/安全阀/浮现开关、images 记忆图片附件、desires 欲望备注、emotion 情感、feelings 自定义感觉、learning 学习、tools 工具、"
    "organize 记忆整理/关联提示与关闭单条提示、planning 计划、force_recall 关键词必浮现（默认关，四脑合计10条）、work 随手记（只填正文，标签可选；仅主动查询，不日常浮现）、vault 黑匣子、system 状态/手册、memory 通用记忆。"
    "已知参数可直接 stbrain_manage，不强制先读说明。"
    "状态中的 accept_candidate_review 等动作别名也可直接查询或执行。"
    + SELF_THOUGHT_OPTIONAL_NOTICE
)
MANAGE_DESCRIPTION = (
    "这是收起的 ST 功能的执行入口，不是只能使用眼前几个常用工具。"
    "使用 ST 分类工具箱中的任一操作。action 填操作名，arguments 填该操作参数，"
    "例如 action='query_injection_control', arguments={} 可查看浮现开关。"
    "不知道参数时用 stbrain_tools(action=...)，不必请人切档或刷新目录。"
    "说明书、回执或 detail_lookup 中提到的 ST 操作名，若不在当前独立工具目录中，"
    "将它填入 action、原参数填入 arguments；不要直接调用未列出的旧工具名。"
    "stbrain_open 的 next_calls 已带本轮实际引用、版本和固定参数；按你的决定选择，补 fill_required 即可。"
    "参数有误时回执只指出具体问题；模块一可省略write_context_ref和expected_row_version，由服务补齐。"
    "模块一建议直接选动作并平铺参数，如action='submit', arguments={content:自写内容}，"
    "action='confirm_candidate', arguments={candidate_id:提交回执中的ID,ai_confirmation:true或false}；局部改动选patch，旧intent/payload格式仍兼容。"
    "这是完整 ST 操作入口，不执行其他 MCP 或系统命令；原有模块一身份与权限范围不变。"
    "人类可在客户端禁用或设置审批此入口；启用它代表允许在原权限内选择其子操作。"
)


def install_compact_tool_dispatch(mcp: Any) -> None:
    manager = mcp._tool_manager
    if getattr(manager, "_compact_dispatch_installed", False):
        raise RuntimeError("compact_dispatch_already_installed")
    original = manager.call_tool  # Includes execution, password and ordinary guards.

    def available(action: str) -> bool:
        return action in ACTION_CATEGORIES and manager.get_tool(action) is not None

    def describe(action: str) -> dict[str, Any] | None:
        canonical, intent = compact_action_target(action)
        if not available(canonical):
            return None
        tool = next((item for item in manager.list_tools() if item.name == canonical),
                    manager.get_tool(canonical))
        schema = deepcopy(tool.parameters)
        schema.get("properties", {}).pop("execution_ref", None)
        if "required" in schema:
            schema["required"] = [key for key in schema["required"] if key != "execution_ref"]
        preferred = None
        if intent is not None:
            if "payload" in schema.get("properties", {}):
                outer = schema["properties"]
                schema = payload_schema_for_intent(intent)
                schema.pop("maxProperties", None)  # Empty body still permits binding metadata.
                schema.setdefault("properties", {}).update({key: deepcopy(outer[key])
                    for key in ("write_context_ref", "expected_row_version") if key in outer})
            schema.setdefault("properties", {})["intent"] = {"const": intent, "default": intent}
            schema["required"] = [key for key in schema.get("required", []) if key != "intent"]
            if "payload" in tool.parameters.get("properties", {}):
                preferred = deepcopy(schema)
                body = payload_schema_for_intent(intent)
                if intent in {"acknowledge", "begin_edit", "cancel_edit", "recover"}:
                    body = {"anyOf": [body, {"type": "null"}]}
                schema["properties"]["payload"] = body
                required = schema.pop("required")
                flat_constraints = {key: schema.pop(key) for key in ("oneOf", "anyOf", "allOf") if key in schema}
                schema["oneOf"] = [
                    {"required": required, "not": {"required": ["payload"]}, **flat_constraints},
                    {"required": ["payload"], "propertyNames": {"enum": [
                        "intent", "payload", "write_context_ref", "expected_row_version"]}},
                ]
        return {"action": action, "canonical_action": canonical,
                "category": ACTION_CATEGORIES[canonical], "description": tool.description,
                "arguments_schema": schema, "fixed_arguments": {"intent": intent} if intent else {},
                "preferred_arguments_schema": preferred or schema,
                "call_with": "stbrain_manage(action=action, arguments={...})",
                "argument_style": "参数平铺在arguments；模块一也兼容原intent/payload格式，正文不要同时放在两处。",
                "manual_required_before_call": False, "state_changed": False}

    async def stbrain_tools(category: str = "", action: str = "") -> dict[str, Any]:
        if category and category not in CATEGORIES:
            return {"decision": "reject", "reason_code": "compact_category_unknown",
                    "categories": list(CATEGORIES), "state_changed": False}
        if action:
            detail = describe(action)
            if detail is None or (category and detail["category"] != category):
                return {"decision": "reject", "reason_code": "compact_action_unknown", "state_changed": False}
            # list_tools carries the current owner-scoped, optional prewrite
            # reminder snapshot; get_tool alone is only the static base text.
            return detail
        if category:
            return {"category": category, "label": CATEGORIES[category][0],
                    "actions": [name for name in CATEGORIES[category][1] if available(name)],
                    "action_aliases": ({**SELF_ACTION_ALIASES, "activate_candidate": "activate_self_model_candidate"}
                                       if category == "self" else {}),
                    "next": "已知参数直接 stbrain_manage；需要参数说明用 stbrain_tools(action=操作名)。",
                    "state_changed": False}
        return {"categories": [{"category": key, "label": label,
                                "action_count": sum(available(name) for name in names)}
                               for key, (label, names) in CATEGORIES.items()],
                "next": "按 category 找操作，或直接按 action 看说明；无需人类开关子工具。",
                "state_changed": False}

    async def stbrain_manage(action: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        # Never execute this stub: all calls must pass the guarded dispatcher.
        return {"decision": "reject", "reason_code": "compact_dispatch_required", "state_changed": False}

    count = sum(available(name) for name in ACTION_CATEGORIES)
    toolbox_notice = f"ST 分类工具箱可按需访问 {count} 项操作（包含常用能力，不是额外新增 {count} 项）。"
    mcp.add_tool(stbrain_tools, name=DISCOVERY_TOOL, description=toolbox_notice + DISCOVERY_DESCRIPTION)
    mcp.add_tool(stbrain_manage, name=MANAGE_TOOL, description=toolbox_notice + MANAGE_DESCRIPTION)
    manage_tool = manager.get_tool(MANAGE_TOOL)
    manage_tool.parameters = {
        "type": "object", "required": ["action"], "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "description": "stbrain_tools 中的操作名（不是客户端前缀名）。"},
            "arguments": {"type": "object", "description": "该操作的参数对象；无参数可省略。", "additionalProperties": True},
            "execution_ref": {"type": "string", "pattern": "^stexec_[A-Za-z0-9_-]{43}$",
                "description": "仅网关宿主填入；模型和直连调用省略。",
                "x-stbrain-execution-tool": MANAGE_TOOL,
                "x-stbrain-execution-contract": EXECUTION_CONTRACT},
        },
    }

    def rejected(code: str, convert: bool, requested: str = "", issues: list | None = None,
                 contract_action: str = "", rejected_arguments: dict | None = None) -> Any:
        result = {"decision": "reject", "reason_code": code, "state_changed": False,
                  "next_action": "此调用未执行；按下附调用说明修正即可继续，不必另查手册，也不阻塞对话。"}
        detail = describe(contract_action or requested) if requested else None
        if detail:
            result["action_contract"] = {key: value for key, value in detail.items()
                                         if key not in {"arguments_schema", "preferred_arguments_schema"}}
            schema = detail["preferred_arguments_schema"]
            result["required_arguments"] = schema.get("required", [])
            result["argument_fields"] = {key: {part: prop[part] for part in ("type", "const", "enum") if part in prop}
                                         for key, prop in schema.get("properties", {}).items()}
            if rejected_arguments is not None and detail['canonical_action'] in {
                    'memory_timelines', 'merge_memories', 'dismiss_memory_hint'}:
                validation_schema = detail['arguments_schema']
                public_names = {key for tool in manager.list_tools()
                                for key in tool.parameters.get('properties', {})}
                result.update(argument_repair_guidance(detail['canonical_action'], validation_schema,
                    rejected_arguments, published_field_names=public_names))
        else:
            result["available_actions"] = [name for name in ACTION_CATEGORIES if available(name)]
            result["action_aliases"] = SELF_ACTION_ALIASES
        if issues:
            result["validation_issues"] = issues
        return manage_tool.fn_metadata.convert_result(result) if convert else result

    async def dispatch(name: str, arguments: dict[str, Any], context: Any = None,
                       convert_result: bool = False) -> Any:
        if name != MANAGE_TOOL:
            return await original(name, arguments, context=context, convert_result=convert_result)
        requested = arguments.get("action", "") if isinstance(arguments, dict) else ""
        if not isinstance(requested, str):
            requested = ""
        try:
            envelope = dict(arguments)
            has_ref = "execution_ref" in envelope
            ref = envelope.pop("execution_ref", None)
            action, inner = resolve_compact_action(envelope)
            if not available(action):
                return rejected("compact_action_unavailable", convert_result)
            # MCP validates the outer envelope. Validate the exact inner public
            # schema too; a free-form map never widens the original operation.
            target = manager.get_tool(action)
            errors = list(Draft202012Validator(target.parameters).iter_errors(inner))
            if errors:
                # Only schema-owned keys/types; never echo values or exception
                # text (which may contain candidate text or credentials).
                issues = [{"code": error.validator,
                           "path": list(error.absolute_path),
                           "missing_arguments": [key for key in error.schema.get("required", []) if isinstance(error.instance, dict) and key not in error.instance]}
                          for error in errors[:12]]
                intent = inner.get("intent")
                repair_action = intent if action == "submit_self_model_candidate" and isinstance(intent, str) and intent in SELF_ACTION_ALIASES else ""
                return rejected("compact_action_arguments_invalid", convert_result, requested, issues, repair_action,
                                rejected_arguments=inner)
        except CompactRouteError as error:
            return rejected(str(error), convert_result, requested)
        except (TypeError, ValueError, ValidationError):
            return rejected("compact_action_arguments_invalid", convert_result, requested)
        if has_ref:
            if action not in EXECUTION_TOOLS:
                return rejected("compact_execution_ref_unexpected", convert_result)
            inner["execution_ref"] = ref
        return await original(action, inner, context=context, convert_result=convert_result)

    manager.call_tool = dispatch
    manager._compact_dispatch_installed = True
