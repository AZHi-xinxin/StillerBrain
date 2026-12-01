"""Validate native MCP arguments before defaults or a business tool can run."""
from __future__ import annotations

from typing import Any
from pydantic import ValidationError

from runtime.execution_binding import (
    EXECUTION_CONTRACT, EXECUTION_TOOLS, ExecutionBindingError, ExecutionStore,
)
from .daily_revision_service import parse_revision_target
from .public_contract import argument_repair_guidance

READ_ONLY_TOOLS = frozenset({
    "read_person", "search_people",
    "memory_timelines",
    "list_memory_images", "read_memory_image",
    "read_memory_relations",
    "recall_work_memory",
    "query_self_model", "recall_emotional_memory", "recall_learning_memory",
    "preview_learning_recall", "recall_tool_guidance", "query_self_governance_profile",
    "query_injection_control", "recall_planning_memory", "open_hallucination_vault",
})
_DIRECT_SCOPES = {
    "save_person": "people_memory", "delete_person": "people_memory",
    "merge_memories": "memory_consolidation",
    "dismiss_memory_hint": "memory_consolidation",
    'emotion_list': 'emotion_layer', 'emotion_manage': 'emotion_layer',
    **dict.fromkeys(("attach_memory_relation", "detach_memory_relation"), "memory_relations"),
    **dict.fromkeys(("remember_work_memory", "revise_work_memory"), "learning_memory"),
    **dict.fromkeys(("submit_self_model_candidate", "activate_self_model_candidate"), "self_revision"),
    **dict.fromkeys(("preview_person_reference_rewrite", "confirm_person_reference_rewrite", "manage_person_reference_advisory"), "shared_person_authoring"),
    **dict.fromkeys(("remember_emotional_memory", "revise_emotional_memory", "integrate_emotional_memories", "manage_brain_pin", "veto_ephemeral_memory"), "emotional_memory"),
    **dict.fromkeys(("remember_learning_memory", "remember_learning_contrast_pair", "revise_learning_memory", "integrate_learning_memories", "review_learning_change"), "learning_memory"),
    **dict.fromkeys(("remember_tool_guidance", "revise_tool_guidance", "review_tool_guidance_candidate", "record_tool_experience"), "tool_guidance"),
    **dict.fromkeys(("remember_planning_memory", "record_planning_event", "revise_planning_memory", "review_planning_change"), "planning_memory"),
    "manage_self_governance_profile": "self_governance",
    "manage_injection_control": "injection_control",
    **dict.fromkeys(("open_hallucination_vault", "hold_hallucination_record", "transfer_hallucination_record", "review_hallucination_restore"), "hallucination_vault"),
}


def install_execution_guard(mcp: Any, *, store: ExecutionStore, onboarding: Any,
                            owner_id: str, model_id: str, required: bool = True,
                            ordinary_authenticated: bool = False) -> None:
    manager = mcp._tool_manager
    original = manager.call_tool
    if getattr(manager, "_st_execution_guard", False):
        raise RuntimeError("execution guard already installed")
    manager._st_execution_guard = True
    for name in EXECUTION_TOOLS:
        tool = manager.get_tool(name)
        if tool is None:
            continue
        tool.parameters.setdefault("properties", {})["execution_ref"] = {
            "type": "string", "pattern": "^stexec_[A-Za-z0-9_-]{43}$",
            "description": "Reserved host binding. Official/direct callers omit this field. The gateway host supplies it; do not invent or copy it.",
            "x-stbrain-execution-tool": name,
            "x-stbrain-execution-contract": EXECUTION_CONTRACT,
        }

    def reject(tool: Any, code: str, convert: bool) -> Any:
        result = {"decision": "reject", "reason_code": code, "reason_codes": [code],
                  "state_changed": False,
                  "message": "本次工具未执行：调用没有有效的本轮绑定，或已结束。不要重放旧调用。",
                  "next_action": "从新消息发起一次新调用；持续失败请检查网关连接。"}
        if tool.name == "stbrain_open":
            result["next_action"] = (
                "只读分模块说明请用 stbrain_help(module=...)；当前状态用 stbrain_health，"
                "读取活动自我定义用 query_self_model。编辑和复核使用合法绑定："
                + ("官端或其他直连修改模块一，先 authorize_self_model，再将返回的 grant_ref 交给 stbrain_open_direct。"
                   if ordinary_authenticated else
                   "直连使用独立授权的 grant_ref 调用 stbrain_open_direct。")
                + "网关注入调用由宿主提供本轮 execution_ref；不要自己编造或复用。"
            )
        elif code == "execution_binding_invalid_or_finished":
            result["next_action"] = (
                "官端直连应省略宿主保留的 execution_ref；模块一修改仍需合法授权上下文。"
                "网关引用由宿主提供，不能自己填写或复用旧引用；请由新消息重新发起调用。"
            )
        if (ordinary_authenticated and code == "execution_binding_required"
                and tool.name in {"submit_self_model_candidate", "activate_self_model_candidate"}):
            # Guidance only: the missing execution/direct binding still rejects.
            # Never infer a trusted gateway caller from the public model name.
            result["next_action"] = (
                "网关注入调用请从新消息取得服务端绑定；官方或其他直连修改模块一，"
                "请先用部署密码调用 authorize_self_model，再用返回的 grant_ref 调用 "
                "stbrain_open_direct，随后使用其 write_context_ref。"
            )
        return tool.fn_metadata.convert_result(result) if convert else result

    def is_direct(name: str, args: dict[str, Any]) -> bool:
        ref = args.get("write_context_ref")
        scope = _DIRECT_SCOPES.get(name)
        if name in {"remember_memory", "store_memory_image", "remove_memory_image", "memory_emotions", "memory_desires"}:
            from runtime.ordinary_access import tool_scope
            scope = tool_scope(name, args)
        if name in {"revise_memory", "advance_plan"}:
            try:
                scope, _, _ = parse_revision_target(args.get("target_ref"))
            except ValueError:
                return False
            if name == "advance_plan" and scope != "planning_memory":
                return False
        if not isinstance(ref, str) or not ref or not isinstance(scope, str):
            return False
        if name == "remember_memory" and scope not in {"emotional_memory", "learning_memory", "planning_memory"}:
            return False
        binding = onboarding.current_open_write_context(
            owner_id=owner_id, model_id=model_id, write_context_ref=ref, required_scope=scope,
        )
        return (binding.get("write_context_available") is True
                and binding.get("context_mode") == "human_attested_direct")

    async def invoke(name: str, args: dict[str, Any], context: Any, convert_result: bool) -> Any:
        tool = manager.get_tool(name)
        if name in {'save_person', 'read_person', 'search_people', 'delete_person', 'memory_timelines'} or (not ordinary_authenticated and name in {'merge_memories', 'dismiss_memory_hint'}):
            # Existing read/write gates have already run (and a legacy write's
            # host binding has been claimed). Reads have no ordinary-write guard.
            # Validate only these organization/people arguments before FastMCP wraps a
            # Pydantic exception as an opaque ToolError. No input is normalized,
            # no unknown field is accepted and no other tool's protocol changes.
            try:
                tool.fn_metadata.arg_model.model_validate(args)
            except ValidationError as exc:
                fields = tool.fn_metadata.arg_model.model_fields
                public_names = {key for item in manager.list_tools()
                                for key in item.parameters.get('properties', {})}
                result = {'decision': 'reject', 'reason_code': 'invalid_tool_arguments',
                          'state_changed': False, 'allowed_fields': sorted(fields),
                          'required_fields': tool.parameters.get('required', []),
                          'field_errors': [
                              {'field': error['loc'][0] if error['loc'] and error['loc'][0] in fields else 'unrecognized_field',
                               'issue': error['type']}
                              for error in exc.errors(include_input=False, include_url=False)[:8]]}
                result.update(argument_repair_guidance(name, tool.parameters, args,
                    published_field_names=public_names))
                return tool.fn_metadata.convert_result(result) if convert_result else result
        if name == "stbrain_open" and args.get("view") == "recall":
            try:
                if set(args) - set(tool.fn_metadata.arg_model.model_fields):
                    raise ValueError
                tool.fn_metadata.arg_model.model_validate(args)
            except (ValidationError, ValueError):
                result = {"decision": "reject", "reason_code": "invalid_recall_arguments",
                          "state_changed": False,
                          "message": "读取请填写query、可选module、1–50的limit及返回的cursor；参数值不会回显。"}
                return tool.fn_metadata.convert_result(result) if convert_result else result
        return await original(name, args, context=context, convert_result=convert_result)

    async def guarded(name: str, arguments: dict[str, Any], context: Any = None,
                      convert_result: bool = False) -> Any:
        tool = manager.get_tool(name)
        if tool is None or name not in EXECUTION_TOOLS:
            return await original(name, arguments, context=context, convert_result=convert_result)
        args = dict(arguments)
        supplied_ref = "execution_ref" in args
        ref = args.pop("execution_ref", None)
        if not supplied_ref:
            from runtime.ordinary_access import tool_scope
            if ordinary_authenticated and name == "remember_memory":
                from runtime.daily_memory_input import DailyMemoryInputError, resolve_daily_memory_module
                try:
                    resolve_daily_memory_module(args)
                except DailyMemoryInputError:
                    # A bad optional module is not a request for broader
                    # authority. Give a fixed, non-echoing correction without
                    # creating a context, consuming a lease, or writing data.
                    result = {"decision": "reject", "reason_code": "invalid_module",
                              "reason_codes": ["invalid_module"], "state_changed": False,
                              "message": "日常记忆不认识这个模块，本次未写入。",
                              "next_action": "普通存入只需 content，可省略 module；自我定义与黑匣子请使用各自入口。"}
                    return tool.fn_metadata.convert_result(result) if convert_result else result
            ordinary = ordinary_authenticated and tool_scope(name, args) is not None
            recall_only = name == "stbrain_open" and args.get("view") == "recall"
            if recall_only or ordinary or not required or (name in READ_ONLY_TOOLS and not args.get("write_context_ref")) or is_direct(name, args):
                return await invoke(name, args, context, convert_result)
            return reject(tool, "execution_binding_required", convert_result)
        if not isinstance(ref, str) or not ref:
            return reject(tool, "execution_binding_invalid_or_finished", convert_result)
        try:
            claim = store.claim(execution_ref=ref, owner_id=owner_id, model_id=model_id,
                                tool_name=name, arguments=args)
        except ExecutionBindingError:
            return reject(tool, "execution_binding_invalid_or_finished", convert_result)
        failed = True
        try:
            with store.bind(claim):
                result = await invoke(name, args, context, False)
                failed = isinstance(result, dict) and result.get("decision") == "reject"
                return tool.fn_metadata.convert_result(result) if convert_result else result
        finally:
            store.finish(claim, failed=failed)

    manager.call_tool = guarded
