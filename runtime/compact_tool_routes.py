"""Fixed ST-only action routing shared by host leases and MCP dispatch.

Discovery is a presentation choice, not a new authorization authority. The
resolved existing operation still passes every existing execution/access guard.
No arbitrary tool, import, URL or external executor can be selected here.
"""
from __future__ import annotations

from typing import Any, Mapping

MANAGE_TOOL = "stbrain_manage"
DISCOVERY_TOOL = "stbrain_tools"
CATEGORIES = {
    "people": ("人物认识 · 我眼中的人：自由记述、查找、置顶、修改与删除", ("save_person", "read_person", "search_people", "delete_person")),
    "organize": ("四脑记忆时间线、整理或关联候选、关闭单条提示", ("memory_timelines", "merge_memories", "dismiss_memory_hint")),
    "force_recall": ("关键词必浮现：普通四脑合计10条，由AI自主管理", ("memory_force_recall",)),
    "feelings": ("自定义情绪词表与跨脑情绪标签", ("emotion_list", "emotion_manage", "memory_emotions")),
    "desires": ("欲望：情感记忆上的可选短备注", ("memory_desires",)),
    "images": ("记忆图片：真实原图与描述，显式存取，不自动浮现", ("store_memory_image", "list_memory_images", "read_memory_image", "remove_memory_image")),
    "relations": ("真实记忆关系：显式连接、解除、一跳查询", ("attach_memory_relation", "detach_memory_relation", "read_memory_relations")),
    "system": ("状态与手册", ("stbrain_health", "stbrain_help", "stbrain_open", "stbrain_open_direct")),
    "memory": ("通用存入、查询与修改", ("remember_memory", "revise_memory", "advance_plan")),
    "work": ("工作脑：仅主动查询的正文与标签", ("remember_work_memory", "recall_work_memory", "revise_work_memory")),
    "self": ("模块一自我定义", ("authorize_self_model", "query_self_model", "submit_self_model_candidate", "activate_self_model_candidate")),
    "person": ("人称、存前提醒与改写", ("manage_person_reference_advisory", "preview_person_reference_rewrite", "confirm_person_reference_rewrite")),
    "emotion": ("情感记忆与常驻", ("remember_emotional_memory", "recall_emotional_memory", "revise_emotional_memory", "integrate_emotional_memories", "manage_brain_pin", "veto_ephemeral_memory")),
    "learning": ("学习、对照与归纳", ("remember_learning_memory", "remember_learning_contrast_pair", "recall_learning_memory", "revise_learning_memory", "integrate_learning_memories", "review_learning_change", "preview_learning_recall")),
    "tools": ("工具卡与调用经验", ("remember_tool_guidance", "recall_tool_guidance", "revise_tool_guidance", "review_tool_guidance_candidate", "record_tool_experience")),
    "planning": ("计划与进展", ("remember_planning_memory", "recall_planning_memory", "record_planning_event", "revise_planning_memory", "review_planning_change")),
    "diy": ("自写提示词、安全阀与浮现开关", ("manage_self_governance_profile", "query_self_governance_profile", "manage_injection_control", "query_injection_control")),
    "vault": ("幻觉黑匣子", ("hold_hallucination_record", "open_hallucination_vault", "transfer_hallucination_record", "review_hallucination_restore")),
}
ACTION_CATEGORIES = {name: key for key, (_, names) in CATEGORIES.items() for name in names}
# Status/manual action names are public aliases, not independent executors.
# Gateway and MCP must normalize them identically before hashing/claiming.
SELF_ACTION_ALIASES = {
    "submit": "submit", "revise": "revise", "accept_review": "accept_review",
    "patch": "patch", "patch_candidate": "patch", "confirm_candidate": "confirm_candidate",
    "acknowledge": "acknowledge", "withdraw": "withdraw", "recover": "recover",
    "confirm_brain_intro": "acknowledge", "confirm_module_intro": "acknowledge",
    "save_calm_prompt": "save_calm_prompt", "submit_candidate": "submit",
    "accept_candidate_review": "accept_review", "revise_candidate": "revise",
    "respond_to_objection": "respond_to_objection", "withdraw_candidate": "withdraw",
    "begin_edit": "begin_edit", "confirm_edit": "confirm_edit", "cancel_edit": "cancel_edit",
    "recover_candidate": "recover",
}


def compact_action_target(action: str) -> tuple[str, str | None]:
    if action in SELF_ACTION_ALIASES:
        return "submit_self_model_candidate", SELF_ACTION_ALIASES[action]
    if action == "activate_candidate":
        return "activate_self_model_candidate", None
    return action, None


if len(ACTION_CATEGORIES) != sum(len(names) for _, names in CATEGORIES.values()):
    raise RuntimeError("compact_action_mapping_duplicate")


class CompactRouteError(ValueError):
    """Only fixed diagnostics; never reflect model arguments or credentials."""


def _self_arguments(action: str, intent: str | None, arguments: dict[str, Any]) -> dict[str, Any]:
    """Canonicalize syntax only, identically before host hashing and dispatch.

    Both the flat toolbox form and the old intent/payload envelope pass the
    original operation's schema and authority checks. Never merge two bodies,
    infer confirmation, or fill a candidate/version from model-supplied context.
    """
    if action not in {"submit_self_model_candidate", "activate_self_model_candidate"}:
        return arguments
    args = dict(arguments)
    supplied = args.get("intent")
    normalized = SELF_ACTION_ALIASES.get(supplied, supplied) if isinstance(supplied, str) else supplied
    if intent is not None and "intent" in args and normalized != intent:
        raise CompactRouteError("compact_alias_intent_conflict")
    if action == "submit_self_model_candidate":
        if intent is not None or "intent" in args:
            args["intent"] = intent if intent is not None else normalized
        outer = {"intent", "write_context_ref", "expected_row_version"}
        fields = set(args) - outer - {"payload"}
        if "payload" in args and fields:
            raise CompactRouteError("compact_self_argument_shape_conflict")
        if fields:
            args["payload"] = {key: args.pop(key) for key in sorted(fields)}
        return args
    if "intent" in args:
        if supplied not in ("activate_candidate", "activate_self_model_candidate"):
            raise CompactRouteError("compact_alias_intent_conflict")
        args.pop("intent")
    if "payload" in args:
        payload = args.pop("payload")
        if not isinstance(payload, dict) or any(not isinstance(key, str) for key in payload):
            raise CompactRouteError("compact_arguments_object_required")
        if set(args) - {"write_context_ref", "expected_row_version"} or set(args) & set(payload):
            raise CompactRouteError("compact_self_argument_shape_conflict")
        args.update(payload)
    if "execution_ref" in args:
        raise CompactRouteError("compact_nested_execution_ref_forbidden")
    return args


def resolve_compact_action(envelope: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    if not isinstance(envelope, Mapping) or set(envelope) - {"action", "arguments"}:
        raise CompactRouteError("compact_envelope_invalid")
    action = envelope.get("action")
    arguments = envelope.get("arguments", {})
    if not isinstance(action, str):
        raise CompactRouteError("compact_action_unknown")
    action, intent = compact_action_target(action)
    if action not in ACTION_CATEGORIES:
        raise CompactRouteError("compact_action_unknown")
    if not isinstance(arguments, dict) or any(not isinstance(key, str) for key in arguments):
        raise CompactRouteError("compact_arguments_object_required")
    if "execution_ref" in arguments:
        raise CompactRouteError("compact_nested_execution_ref_forbidden")
    return action, _self_arguments(action, intent, arguments)
