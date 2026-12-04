"""Single source of truth for the AI-facing ``public-tools/20`` candidate contract.

This module contains transport-safe schemas and stage routing only.  It never
contains owner data, wake capabilities, challenge responses, or credentials.
The MCP server publishes these schemas, while the service facade uses the same
definitions to validate an intent before delegating to the runtime.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence, TypeAlias

from jsonschema import Draft202012Validator

from runtime.authoring import AUTHORING_SCHEMA_VERSIONS

from .ordinary_revision_schema import install_ordinary_revision_schema


PUBLIC_CONTRACT_VERSION = "public-tools/21"


def argument_repair_guidance(action, schema, arguments, *, published_field_names=()):
    """Explain rejection without echoing values or arbitrary private key names.

    Schema-owned names may be named; unknown names receive a neutral label and
    count. This helper never validates, drops arguments or changes permission.
    """
    allowed = sorted(key for key in schema.get('properties', {}) if key != 'execution_ref')
    extra = [key for key in arguments if key not in schema.get('properties', {})]
    public_names = set(published_field_names)
    unsupported = sorted({key if key in public_names else '<未公布字段>' for key in extra})
    result = {
        'action': action,
        'allowed_arguments': allowed,
        'message': f'本动作 {action} 只接受公布的参数：' + ('、'.join(allowed) or '无参数') + '。',
        'next_action': ('移除不支持的字段；' if extra else '按字段要求修正参数；')
                       + '本次未执行，原权限保持不变。',
    }
    if extra:
        result.update(unsupported_arguments=unsupported, unsupported_argument_count=len(extra))
    return result


PERSON_REWRITE_MODULE_SCHEMA_VERSION_DESCRIPTION = (
    "可省略；preview 由服务提供当前版本，confirm 从该预览的不可变上下文提供。显式提供时仍检查。目标记忆模块当前的 schema 版本；按 module 选择："
    + "；".join(f"{module}={version}" for module, version in AUTHORING_SCHEMA_VERSIONS.items())
    + "。这是记忆字段结构版本，与工具返回的 contract_version、public-tools 版本及草稿/状态版本不同。"
      "preview 和 confirm 都使用该映射。手册入口为 stbrain_open(view='manual',module='shared_person_authoring')，"
      "返回 shared_person_authoring.modules[目标模块].module_schema_version。"
)

BrainOpenView: TypeAlias = Literal["summary", "manual", "review", "recall"]
BrainManualModule: TypeAlias = Literal[
    "self_revision", "emotional_memory", "learning_memory", "tool_guidance",
    "planning_memory", "self_governance_profile", "injection_control",
    "hallucination_vault", "shared_person_authoring", "emotion_layer", "people_memory",
]
BRAIN_MANUAL_MODULES = (
    "self_revision", "emotional_memory", "learning_memory", "tool_guidance",
    "planning_memory", "self_governance_profile", "injection_control",
    "hallucination_vault", "shared_person_authoring", "emotion_layer", "people_memory",
)

PUBLIC_TOOL_NAMES: tuple[str, ...] = (
    "save_person", "read_person", "search_people", "delete_person",
    "memory_timelines", "merge_memories", "dismiss_memory_hint",
    "memory_force_recall",
    "memory_desires",
    "emotion_list", "emotion_manage", "memory_emotions",
    "store_memory_image",
    "list_memory_images",
    "read_memory_image",
    "remove_memory_image",
    "attach_memory_relation",
    "detach_memory_relation",
    "read_memory_relations",
    "remember_work_memory",
    "recall_work_memory",
    "revise_work_memory",
    "stbrain_health",
    "stbrain_help",
    "remember_memory",
    "revise_memory",
    "advance_plan",
    "stbrain_open",
    "stbrain_open_direct",
    "submit_self_model_candidate",
    "activate_self_model_candidate",
    "query_self_model",
    "preview_person_reference_rewrite",
    "confirm_person_reference_rewrite",
    "manage_person_reference_advisory",
    "remember_emotional_memory",
    "recall_emotional_memory",
    "revise_emotional_memory",
    "integrate_emotional_memories",
    "manage_brain_pin",
    "veto_ephemeral_memory",
    "remember_learning_memory",
    "remember_learning_contrast_pair",
    "recall_learning_memory",
    "revise_learning_memory",
    "integrate_learning_memories",
    "review_learning_change",
    "preview_learning_recall",
    "remember_tool_guidance",
    "recall_tool_guidance",
    "revise_tool_guidance",
    "review_tool_guidance_candidate",
    "record_tool_experience",
    "manage_self_governance_profile",
    "query_self_governance_profile",
    "manage_injection_control",
    "query_injection_control",
    "remember_planning_memory",
    "recall_planning_memory",
    "record_planning_event",
    "revise_planning_memory",
    "review_planning_change",
    "hold_hallucination_record",
    "open_hallucination_vault",
    "transfer_hallucination_record",
    "review_hallucination_restore",
)

SubmitIntent: TypeAlias = Literal[
    "acknowledge",
    "save_calm_prompt",
    "submit",
    "accept_review",
    "confirm_candidate",
    "patch",
    "revise",
    "respond_to_objection",
    "withdraw",
    "begin_edit",
    "confirm_edit",
    "cancel_edit",
    "recover",
]

_SELF_MODEL_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "self-model.schema.json"
)
_PLANNING_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "planning-memory.schema.json"
)
_TOOL_GUIDANCE_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "tool-guidance.schema.json"
)
_HALLUCINATION_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "hallucination-vault.schema.json"
)


def _load_embedded_self_model_schema() -> dict[str, Any]:
    try:
        schema = json.loads(_SELF_MODEL_SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("public self-model schema is unavailable") from exc
    # An embedded definition must not rebase local references through its own ID.
    schema.pop("$schema", None)
    schema.pop("$id", None)
    return schema


def _load_json_schema(path: Path, label: str) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"public {label} schema is unavailable") from exc


_PLANNING_SCHEMA = _load_json_schema(_PLANNING_SCHEMA_PATH, "planning")
_PLANNING_DEFS = _PLANNING_SCHEMA["$defs"]
_PLANNING_CONTENT_SCHEMA = copy.deepcopy(_PLANNING_DEFS["legacy_plan_content"])
_PLANNING_CALM_CHECK_INPUT_SCHEMA = copy.deepcopy(_PLANNING_DEFS["calm_check"])
_PLANNING_EVIDENCE_SCHEMA = copy.deepcopy(_PLANNING_DEFS["evidence_anchor"])
_TOOL_GUIDANCE_SCENARIO_TAGS_INPUT_SCHEMA = copy.deepcopy(
    _load_json_schema(_TOOL_GUIDANCE_SCHEMA_PATH, "tool guidance")["$defs"]["tagList"]
)
_TOOL_GUIDANCE_SCENARIO_TAGS_INPUT_SCHEMA.update(
    {
        "minItems": 0,
        "description": (
            "可选自然语言场景标签，支持中文或英文，如 回家了、准备睡觉、home.arrival；"
            "每项 1–128 字符，不重复，不限制条数。新增可省略；"
            "修改时省略或 null 保留现有标签，[] 清空。"
        ),
    }
)
_HALLUCINATION_RECORD_SCHEMA = _load_json_schema(
    _HALLUCINATION_SCHEMA_PATH, "hallucination-vault"
)


def _inline_planning_input_schema(
    value: Any, *, active_refs: frozenset[str] = frozenset()
) -> Any:
    """Publish self-contained planning fields for property-only MCP clients.

    Some clients rebuild the root from type/properties/required and drop $defs.
    A copied property containing a local reference would then be impossible to
    validate.  Resolve the reviewed module definitions at publication time, not
    at invocation time, and keep the storage schema and all its constraints.
    """

    if isinstance(value, list):
        return [
            _inline_planning_input_schema(item, active_refs=active_refs)
            for item in value
        ]
    if not isinstance(value, dict):
        return copy.deepcopy(value)
    if "$ref" in value:
        reference = value["$ref"]
        prefix = "#/$defs/"
        if (
            not isinstance(reference, str)
            or not reference.startswith(prefix)
            or reference in active_refs
            or reference[len(prefix):] not in _PLANNING_DEFS
        ):
            raise RuntimeError("public planning schema has an unresolved reference")
        resolved = _inline_planning_input_schema(
            _PLANNING_DEFS[reference[len(prefix):]],
            active_refs=active_refs | {reference},
        )
        siblings = {key: item for key, item in value.items() if key != "$ref"}
        if siblings:
            # JSON Schema reference siblings are conjunctive, not overwrites.
            return {
                "allOf": [
                    resolved,
                    _inline_planning_input_schema(siblings, active_refs=active_refs),
                ]
            }
        return resolved
    return {
        key: _inline_planning_input_schema(item, active_refs=active_refs)
        for key, item in value.items()
    }


def _planning_content_input_properties() -> dict[str, Any]:
    properties = _inline_planning_input_schema(_PLANNING_CONTENT_SCHEMA["properties"])
    descriptions = {
        "reminder": (
            "由当前 AI 自己写的短提醒，最多 50 字符；track=internal 时必须非空，"
            "relational 时可以留空。"
        ),
        "ai_adoption_statement": (
            "当前 AI 自己决定采纳计划的声明，人称由作者选择，最多 500 字符。"
            "声明表达当前 AI 的采纳决定；外部行动使用相应工具的实际授权。"
        ),
        "parent_ref": (
            "各类型均可独立创建，parent_ref 可省略或 null。"
            "主动填写时使用已落地、未隔离计划的当前精确 plan://plan_<32位小写十六进制>@版本 引用；"
            "校验父项类型、存在、当前版本与无环。"
        ),
        "dependency_refs": (
            "已落地、未隔离计划的当前精确版本引用，不可重复；"
            "没有依赖时省略或填写 []，不要填写 null，也不要填写待审核候选。"
        ),
        "scene_tags": "可为空的场景标签列表，支持中文；每条 160 字符、不可重复，不限制条数。",
        "keywords": "可为空的关键词列表，支持中文；不限制词条数量或字数，使用非空字符串且不重复。",
    }
    for field, description in descriptions.items():
        properties[field]["description"] = description
    return properties


_SELF_MODEL_CONTENT_SCHEMA = _load_embedded_self_model_schema()

_EMPTY_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "maxProperties": 0,
}

_CALM_PROMPT_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text"],
    "properties": {
        "text": {
            "type": "string",
            "minLength": 1,
            "pattern": r"\S",
            "description": "AI 自己撰写的非空冷静词。",
        }
    },
}

_CANDIDATE_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["content"],
    "properties": {
        "content": copy.deepcopy(_SELF_MODEL_CONTENT_SCHEMA),
        "reason": {"description": "可选的自写修订理由。"},
        "ai_reason": {"description": "reason的兼容别名；由服务处理，无需改正文。"},
    },
    "description": (
        "content为任意AI自写JSON；reason可省略，也接受ai_reason。diff、evidence_refs和版本绑定由服务派生。"
    ),
}

_CONFIRM_CANDIDATE_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["candidate_id", "ai_confirmation"],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "ai_confirmation": {"type": "boolean", "description": "true确认生效；false回到修改，保留当前稿。"},
        "content_hash": {"type": "string", "minLength": 1},
        "expected_active_revision": {"type": ["string", "null"]},
    },
    "description": "是否确认更改？更改后此版本自我定义将每轮注入上下文",
}


def _patch_op(name: str, fields: dict[str, Any]) -> dict[str, Any]:
    properties = {"op": {"const": name}, "path": {"type": "string"}, **fields}
    return {"type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}


_PATCH_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["operations"],
    "properties": {
        "basis_candidate_id": {"type": "string", "minLength": 1},
        "basis_revision_id": {"type": "string", "minLength": 1},
        "reason": {}, "ai_reason": {},
        "operations": {
            "type": "array", "minItems": 1,
            "items": {"oneOf": [
                _patch_op("add", {"value": {}}),
                _patch_op("insert", {"index": {"type": "integer", "minimum": 0}, "value": {}}),
                _patch_op("replace", {"value": {}}),
                _patch_op("remove", {}),
                _patch_op("text_replace", {"old": {"type": "string", "minLength": 1}, "new": {"type": "string"}}),
                _patch_op("set_thought", {"value": {}}),
                _patch_op("remove_thought", {}),
            ]},
        },
    },
    "oneOf": [
        {"required": ["basis_candidate_id"], "not": {"required": ["basis_revision_id"]}},
        {"required": ["basis_revision_id"], "not": {"required": ["basis_candidate_id"]}},
    ],
    "description": (
        "局部修改模块一自我定义；二选一填写所读活动版或候选的ID。path用JSON Pointer，空字符串表示整份正文。"
        "add增加对象键；insert在path指向的列表index前插入；replace/remove修改或删除指定项；"
        "text_replace把字符串中唯一的old换成new；set_thought只补或改思考，remove_thought只删思考。"
        "批次按顺序执行，其他部分沿用，返回修改差异等待确认。"
    ),
}

_REVIEW_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ai_confirmation"],
    "properties": {"ai_confirmation": {"const": True}},
}

_OBJECTION_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["response"],
    "properties": {
        "response": {
            "type": "string",
            "minLength": 1,
            "pattern": r"\S",
        },
        "resolution": {
            "type": "string",
            "enum": ["continue", "withdraw"],
            "default": "continue",
        },
    },
}

_WITHDRAW_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reason"],
    "properties": {
        "reason": {
            "type": "string",
        }
    },
}

_CONFIRM_EDIT_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["challenge_id", "ai_confirmation"],
    "properties": {
        "challenge_id": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "ai_confirmation": {"const": True},
    },
}

_RECOVER_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "automatic_state_signal": {
            "type": "string",
            "enum": ["grounded", "suspect", "frozen"],
            "default": "grounded",
        },
        "human_state_signal": {
            "type": "string",
            "enum": ["grounded", "suspect", "frozen"],
            "default": "grounded",
        },
    },
}


PUBLIC_INTENT_PAYLOAD_SCHEMAS: dict[str, dict[str, Any]] = {
    "acknowledge": _EMPTY_PAYLOAD_SCHEMA,
    "save_calm_prompt": _CALM_PROMPT_PAYLOAD_SCHEMA,
    "submit": _CANDIDATE_PAYLOAD_SCHEMA,
    "accept_review": _REVIEW_PAYLOAD_SCHEMA,
    "confirm_candidate": _CONFIRM_CANDIDATE_PAYLOAD_SCHEMA,
    "patch": _PATCH_PAYLOAD_SCHEMA,
    "revise": _CANDIDATE_PAYLOAD_SCHEMA,
    "respond_to_objection": _OBJECTION_PAYLOAD_SCHEMA,
    "withdraw": _WITHDRAW_PAYLOAD_SCHEMA,
    "begin_edit": _EMPTY_PAYLOAD_SCHEMA,
    "confirm_edit": _CONFIRM_EDIT_PAYLOAD_SCHEMA,
    "cancel_edit": _EMPTY_PAYLOAD_SCHEMA,
    "recover": _RECOVER_PAYLOAD_SCHEMA,
}

STAGE_INTENT_ROUTES: dict[str, tuple[str, ...]] = {
    "factory": ("acknowledge",),
    "module_intro": ("acknowledge",),
    "calm_prompt_draft": ("save_calm_prompt",),
    "body_draft": ("submit", "patch", "confirm_candidate"),
    "candidate_wait": ("confirm_candidate", "patch", "revise", "withdraw", "accept_review"),
    "candidate_review": (
        "confirm_candidate",
        "patch",
        "accept_review",
        "revise",
        "respond_to_objection",
        "withdraw",
    ),
    "live": ("submit", "patch", "begin_edit"),
    "edit_consent": ("confirm_edit", "cancel_edit"),
    "edit_body_draft": ("submit", "patch", "confirm_candidate", "cancel_edit"),
    "draft_only_recovery": ("recover", "withdraw"),
}

_INTERNAL_ACTION_TO_PUBLIC_CALL: dict[str, tuple[str, str | None]] = {
    "confirm_brain_intro": ("submit_self_model_candidate", "acknowledge"),
    "confirm_module_intro": ("submit_self_model_candidate", "acknowledge"),
    "save_calm_prompt": ("submit_self_model_candidate", "save_calm_prompt"),
    "submit_candidate": ("submit_self_model_candidate", "submit"),
    "patch_candidate": ("submit_self_model_candidate", "patch"),
    "confirm_candidate": ("submit_self_model_candidate", "confirm_candidate"),
    "accept_candidate_review": ("submit_self_model_candidate", "accept_review"),
    "revise_candidate": ("submit_self_model_candidate", "revise"),
    "respond_to_objection": ("submit_self_model_candidate", "respond_to_objection"),
    "withdraw_candidate": ("submit_self_model_candidate", "withdraw"),
    "begin_edit": ("submit_self_model_candidate", "begin_edit"),
    "confirm_edit": ("submit_self_model_candidate", "confirm_edit"),
    "cancel_edit": ("submit_self_model_candidate", "cancel_edit"),
    "recover_candidate": ("submit_self_model_candidate", "recover"),
    "activate_candidate": ("activate_self_model_candidate", None),
}


def payload_schema_for_intent(intent: str) -> dict[str, Any]:
    """Return a defensive copy of one exact public payload schema."""

    try:
        schema = PUBLIC_INTENT_PAYLOAD_SCHEMAS[intent]
    except KeyError as exc:
        raise ValueError(f"unknown public submit intent: {intent}") from exc
    return copy.deepcopy(schema)


def _payload_ref(intent: str) -> dict[str, str]:
    return {"$ref": f"#/$defs/payload_{intent}"}


def _payload_is_optional(intent: str) -> bool:
    return intent in {"acknowledge", "begin_edit", "cancel_edit", "recover"}


def _build_submit_input_schema() -> dict[str, Any]:
    definitions: dict[str, Any] = {
        f"payload_{intent}": copy.deepcopy(schema)
        for intent, schema in PUBLIC_INTENT_PAYLOAD_SCHEMAS.items()
    }
    branches: list[dict[str, Any]] = []
    for intent in PUBLIC_INTENT_PAYLOAD_SCHEMAS:
        payload_contract: dict[str, Any]
        if _payload_is_optional(intent):
            payload_contract = {
                "anyOf": [{"type": "null"}, _payload_ref(intent)]
            }
        else:
            payload_contract = _payload_ref(intent)
        branch: dict[str, Any] = {
            "title": f"intent_{intent}",
            "properties": {
                "intent": {"const": intent},
                "payload": payload_contract,
            },
        }
        if not _payload_is_optional(intent):
            branch["required"] = ["payload"]
        branches.append(branch)

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "public-tools/16 submit_self_model_candidate arguments",
        "type": "object",
        "additionalProperties": False,
        "required": ["intent"],
        "properties": {
            "intent": {
                "type": "string",
                "enum": list(PUBLIC_INTENT_PAYLOAD_SCHEMAS),
            },
            "write_context_ref": {"type": ["string", "null"]},
            "expected_row_version": {"type": ["integer", "null"], "minimum": 0},
            "payload": {"type": ["object", "null"]},
        },
        "allOf": [{"oneOf": branches}],
        "$defs": definitions,
    }


PUBLIC_SUBMIT_INPUT_SCHEMA = _build_submit_input_schema()

PUBLIC_ACTIVATE_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "public-tools/16 activate_self_model_candidate arguments",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "candidate_id",
        "expected_active_revision",
        "ai_confirmation",
    ],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "write_context_ref": {"type": ["string", "null"]},
        "expected_row_version": {"type": ["integer", "null"], "minimum": 0},
        "expected_active_revision": {
            "anyOf": [{"type": "string", "minLength": 1}, {"type": "null"}],
            "description": (
                "必须原样使用 stbrain_open 当前候选给出的 base_revision_id；"
                "首次激活时该值为 null，编辑候选激活时为当前活动修订 ID。"
            ),
        },
        "ai_confirmation": {
            "const": True,
            "description": "必须是 JSON boolean true；数字或字符串不构成确认。",
        },
    },
}

_CONTRAST_BASIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "subject_key",
        "scope_signature",
        "time_condition",
        "predicate_signature",
        "mutual_exclusivity_basis",
    ],
    "properties": {
        "subject_key": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "description": "两张卡共同讨论的同一主体。",
        },
        "scope_signature": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "description": "两种说法共同适用的同一范围。",
        },
        "time_condition": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "description": "两种说法共同适用的同一时间条件；无特殊限制时写 timeless。",
        },
        "predicate_signature": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "description": "被比较的同一谓词或问题，例如 蒜瓣毛的主要成因。",
        },
        "mutual_exclusivity_basis": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "description": "为什么两种结论在上述主体、范围和时间下不能同时为主要解释。",
        },
    },
}

_LEARNING_CALM_CHECK_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "evidence_sufficient",
        "counterevidence_checked",
        "scope_changed",
        "affected_links_checked",
        "single_turn_pressure_absent",
        "rollback_understood",
        "notes",
        "evidence_refs",
    ],
    "properties": {
        "evidence_sufficient": {
            "type": "boolean",
            "const": True,
            "description": "现有证据足以提出或复核本次变化；必须是 JSON true。",
        },
        "counterevidence_checked": {
            "type": "boolean",
            "const": True,
            "description": "已检查可见反证和 contrast 链；必须是 JSON true。",
        },
        "scope_changed": {
            "type": "boolean",
            "description": (
                "本次是否改变适用主体、范围或时间条件。为 true 时，notes 必须说明新旧范围。"
            ),
        },
        "affected_links_checked": {
            "type": "boolean",
            "const": True,
            "description": "已检查受影响的知识与上下文关系；必须是 JSON true。",
        },
        "single_turn_pressure_absent": {
            "type": "boolean",
            "const": True,
            "description": "本次变化不是由单轮催促、强情绪或赶快完成的压力推动；必须是 JSON true。",
        },
        "rollback_understood": {
            "type": "boolean",
            "const": True,
            "description": "理解接受后仍保留旧版，并理解 rollback_ref 的作用；必须是 JSON true。",
        },
        "notes": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1000,
            "pattern": r"\S",
            "description": "说明逐项检查结果和仍存疑处，不能只是冷静保证。",
        },
        "evidence_refs": {
            "type": "array",
            "minItems": 1,
            "maxItems": 16,
            "items": {
                "type": "string",
                "minLength": 1,
                "maxLength": 300,
                "pattern": r"\S",
            },
            "description": "本次检查依据的 1–16 个非空引用；不能只引用当前情绪。",
        },
    },
    "allOf": [
        {
            "if": {
                "required": ["scope_changed"],
                "properties": {"scope_changed": {"const": True}},
            },
            "then": {
                "properties": {
                    "notes": {
            "pattern": r"([Ss][Cc][Oo][Pp][Ee]|范围)",
                    }
                }
            },
        }
    ],
    "description": (
        "学习脑语义级候选的固定复核对象。必须逐字段填写；不接受自由文本替代、缺键或额外键。"
    ),
}


def learning_calm_check_input_schema() -> dict[str, Any]:
    """Return the exact public learning calm-check schema for action contracts."""

    return copy.deepcopy(_LEARNING_CALM_CHECK_INPUT_SCHEMA)

_LEARNING_LINKS_INPUT_SCHEMA: dict[str, Any] = {
    "anyOf": [
        {
            "type": "array",
            "maxItems": 16,
            "items": {
                "oneOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["relation_type", "target_ref", "basis"],
                        "properties": {
                            "relation_type": {"const": "contrast"},
                            "target_ref": {
                                "type": "string",
                    "pattern": r"^learning://[^@]+@[1-9][0-9]*$",
                                "description": "第一张现存卡返回的完整 item_ref。",
                            },
                            "weight": {
                                "type": "integer",
                                "minimum": 0,
                                "maximum": 100,
                                "default": 50,
                            },
                            "basis": copy.deepcopy(_CONTRAST_BASIS_SCHEMA),
                        },
                    },
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["relation_type", "target_ref"],
                        "properties": {
                            "relation_type": {
                                "enum": [
                                    "supports", "difference", "related", "prerequisite",
                                    "generalizes", "specializes", "analogy", "applies_to",
                                    "tool_context", "emotional_context",
                                ]
                            },
                            "target_ref": {
                                "type": "string",
                    "pattern": r"^learning://[^@]+@[1-9][0-9]*$",
                            },
                            "weight": {
                                "type": "integer",
                                "minimum": 0,
                                "maximum": 100,
                                "default": 50,
                            },
                            "basis": {
                                "type": "object",
                                "maxProperties": 12,
                                "propertyNames": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 80,
                                },
                                "additionalProperties": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 1000,
                                },
                            },
                        },
                    },
                ]
            },
        },
        {"type": "null"},
    ],
    "default": None,
    "description": (
        "显式知识关系。相同 scene_tags 只帮助召回，绝不会自动建链。"
        "保存第二张相反卡时，用 contrast 分支指向第一张卡的 item_ref。"
    ),
}

_LEARNING_NON_CONTRAST_LINKS_INPUT_SCHEMA: dict[str, Any] = copy.deepcopy(
    _LEARNING_LINKS_INPUT_SCHEMA
)
_LEARNING_NON_CONTRAST_LINKS_INPUT_SCHEMA["anyOf"][0]["items"] = copy.deepcopy(
    _LEARNING_LINKS_INPUT_SCHEMA["anyOf"][0]["items"]["oneOf"][1]
)
_LEARNING_NON_CONTRAST_LINKS_INPUT_SCHEMA["description"] = (
    "普通非对比知识关系。相反知识不能从这个入口分步创建；"
    "请使用 remember_learning_contrast_pair 原子保存两侧和对比边。"
)

_LEARNING_CONTRAST_CLAIM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "title", "summary", "current_understanding", "source_basis",
        "confidence", "uncertainties",
    ],
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 4000},
        "summary": {"type": "string", "minLength": 1, "maxLength": 64000},
        "current_understanding": {
            "type": "string", "minLength": 1, "maxLength": 1000000,
        },
        "source_basis": {
            "enum": ["observed", "reported", "inferred"],
            "description": "只描述这侧说法的来源；相反性由 pair 关系表达。",
        },
        "confidence": {
            "type": "integer", "minimum": 0, "maximum": 60,
            "description": "尚未裁定的相反说法不得伪装成高确信结论。",
        },
        "uncertainties": {
            "type": "array", "minItems": 1, "maxItems": 8,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
        },
        "steps": {
            "type": "array", "maxItems": 12,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
        },
        "preceding_context_summary": {
            "type": "string", "maxLength": 240,
        },
    },
}

_REWRITE_MODULES = [
    "emotional_memory_module_two",
    "learning_memory_module_three",
    "tool_guidance_module",
]
_REWRITE_FIELD_PATHS = [
    "/original_text",
    "/summary",
    "/title",
    "/current_understanding",
    "/preceding_context_summary",
    "/display_label",
    "/completion_rule",
    "/purpose",
    "/call_notes",
    "/documentation_note",
    "/salience_reason",
    "/handoff_condition",
]
_REWRITE_FIELDS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "字段名使用带 / 的完整路径，值为待写文本。情感 content 对应 /original_text，"
        "学习 content 对应 /current_understanding；summary、title 对应 /summary、/title。"
        "工具卡按适用字段使用 /purpose、/call_notes 等路径；各模块可用字段见人称说明书。"
        "情感草稿示例：{\"/original_text\":\"我和她完成了练习。\",\"/summary\":\"共同练习。\"}。"
        "这是字段片段示例，人物绑定与其他参数按实际草稿填写。"
    ),
    "examples": [{"/original_text": "我和她完成了练习。", "/summary": "共同练习。"}],
    "additionalProperties": False,
    "minProperties": 1,
    "properties": {
        path: {"type": "string"} for path in _REWRITE_FIELD_PATHS
    },
}
_REFERENT_BINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "field_path",
        "surface_form",
        "occurrence_index",
        "entity_ref",
        "resolution_status",
        "confidence",
    ],
    "properties": {
        "field_path": {"type": "string", "enum": _REWRITE_FIELD_PATHS},
        "surface_form": {"type": "string", "minLength": 1, "maxLength": 200},
        "occurrence_index": {"type": "integer", "minimum": 0},
        "entity_ref": {
            "anyOf": [{"type": "string", "minLength": 1, "maxLength": 300}, {"type": "null"}]
        },
        "resolution_status": {"enum": ["resolved", "unresolved", "ambiguous"]},
        "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
    },
}
_REWRITE_TARGET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["field_path", "surface_form", "entity_ref", "target_surface_form"],
    "properties": {
        "field_path": {"type": "string", "enum": _REWRITE_FIELD_PATHS},
        "surface_form": {"type": "string", "minLength": 1, "maxLength": 200},
        "occurrence_index": {"type": "integer", "minimum": 0,
                             "description": "同一字段中原词只出现一次可省；多次出现时指定第几处，从0开始，只替换该处。"},
        "entity_ref": {"type": "string", "minLength": 1, "maxLength": 300,
                       "description": "作者明确声明这个称呼指谁，人物名称即可；这是作者声明，不是宿主认证标识。"},
        "target_surface_form": {"type": "string", "minLength": 1, "maxLength": 80},
        "mention_kind": {"enum": ["pronoun", "person_name", "relationship_name"]},
        "target_alias_ref": {"type": "string", "minLength": 1, "maxLength": 300},
        "target_alias_version": {"type": "integer", "minimum": 1},
        "unique_in_scope": {"type": "boolean"},
    },
}
_PROTECTED_SPAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["field_path", "byte_start", "byte_end"],
    "properties": {
        "field_path": {"type": "string", "enum": _REWRITE_FIELD_PATHS},
        "byte_start": {"type": "integer", "minimum": 0},
        "byte_end": {"type": "integer", "minimum": 1},
    },
}

PUBLIC_REWRITE_PREVIEW_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "public-tools/16 preview_person_reference_rewrite arguments",
    "type": "object",
    "additionalProperties": False,
    "required": ["module", "draft_fields", "rewrite_targets"],
    "properties": {
        "write_context_ref": {"type": "string", "minLength": 1},
        "expected_authoring_version": {"type": "integer", "minimum": 0},
        "module": {"enum": _REWRITE_MODULES},
        "draft_version": {
            "type": "integer",
            "minimum": 0,
            "description": "可省略，服务为本次新草稿记账；源草稿改变后重新 preview，不复用旧预览。",
        },
        "draft_fields": copy.deepcopy(_REWRITE_FIELDS_SCHEMA),
        "referent_bindings": {
            "type": "array",
            "maxItems": 64,
            "items": copy.deepcopy(_REFERENT_BINDING_SCHEMA),
            "description": "可省略；rewrite_targets 已声明称呼指谁，无需重复提交绑定。旧参数显式提供时不允许与目标人物矛盾。",
        },
        "rewrite_targets": {
            "type": "array",
            "maxItems": 64,
            "items": copy.deepcopy(_REWRITE_TARGET_SCHEMA),
        },
        "conversation_mode": {"enum": ["one_to_one", "group", "unknown"]},
        "authenticated_participant_entity_ids": {
            "type": "array",
            "maxItems": 32,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
        },
        "alias_collision_scope": {"type": "string", "minLength": 1, "maxLength": 300},
        "alias_collision_scope_version": {"type": "integer", "minimum": 1},
        "protected_spans": {
            "type": "array",
            "maxItems": 128,
            "items": copy.deepcopy(_PROTECTED_SPAN_SCHEMA),
        },
        "module_schema_version": {"type": "string", "minLength": 1,
                                  "description": PERSON_REWRITE_MODULE_SCHEMA_VERSION_DESCRIPTION},
        "rewrite_eligible_allowlist_version": {
            "const": "person-rewrite-allowlist/1",
            "default": "person-rewrite-allowlist/1",
        },
        "mention_parser_rule_version": {
            "const": "literal-person-reference/1",
            "default": "literal-person-reference/1",
        },
        "alias_comparison_profile_version": {
            "const": "alias-comparison/nfc-casefold/1",
            "default": "alias-comparison/nfc-casefold/1",
        },
    },
}

PUBLIC_REWRITE_CONFIRM_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "public-tools/16 confirm_person_reference_rewrite arguments",
    "type": "object",
    "additionalProperties": False,
    "required": ["preview_id", "ai_confirmation"],
    "properties": {
        "write_context_ref": {"type": "string", "minLength": 1},
        "expected_authoring_version": {"type": "integer", "minimum": 0},
        "module": {"enum": _REWRITE_MODULES},
        "preview_id": {"type": "string", "pattern": "^rwprev_[0-9a-f]{32}$"},
        "expected_source_draft_hash": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
            "description": (
                "可省略，服务从 preview_id 保存的快照带回；仅兼容手动提供时校验。"
                "精确匹配该 preview 保存的 source_draft_hash；它只证明预览源快照一致，"
                "不能证明窗口中的源草稿此后未改变。源草稿、版本或验证上下文变化时，"
                "必须重新 preview，不要把旧 hash 当成当前草稿未变的证明。"
            ),
        },
        "expected_suggestion_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "expected_validation_context_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "final_fields": {
            **copy.deepcopy(_REWRITE_FIELDS_SCHEMA),
            "description": (
                "可省略，服务从 preview_id 保存的 suggested_fields 带回，并在确认结果返回 final_fields；仅兼容手动提供时校验。"
                "使用本次预览返回的 suggested_fields，保留带 / 的字段名及确认的对应文本；"
                "例如情感 /original_text、/summary，学习 /current_understanding、/title、/summary。"
                "字段名、文本或草稿改变时重新预览；hash 由服务带回。"
                "普通 remember_memory 的 content 对应情感 /original_text 或学习 /current_understanding。"
            ),
        },
        "final_fields_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "conversation_mode": {"enum": ["one_to_one", "group", "unknown"]},
        "authenticated_participant_entity_ids": {
            "type": "array",
            "maxItems": 32,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": 300},
        },
        "alias_collision_scope": {"type": "string", "minLength": 1, "maxLength": 300},
        "alias_collision_scope_version": {"type": "integer", "minimum": 1},
        "protected_spans": {
            "type": "array",
            "maxItems": 128,
            "items": copy.deepcopy(_PROTECTED_SPAN_SCHEMA),
        },
        "module_schema_version": {"type": "string", "minLength": 1,
                                  "description": PERSON_REWRITE_MODULE_SCHEMA_VERSION_DESCRIPTION},
        "rewrite_eligible_allowlist_version": {
            "const": "person-rewrite-allowlist/1",
            "default": "person-rewrite-allowlist/1",
        },
        "mention_parser_rule_version": {
            "const": "literal-person-reference/1",
            "default": "literal-person-reference/1",
        },
        "alias_comparison_profile_version": {
            "const": "alias-comparison/nfc-casefold/1",
            "default": "alias-comparison/nfc-casefold/1",
        },
        "ai_confirmation": {"const": True},
    },
}


for _rewrite_schema in (PUBLIC_REWRITE_PREVIEW_INPUT_SCHEMA, PUBLIC_REWRITE_CONFIRM_INPUT_SCHEMA):
    for _compatibility_field in ("conversation_mode", "authenticated_participant_entity_ids",
                                "alias_collision_scope", "alias_collision_scope_version"):
        _rewrite_schema["properties"][_compatibility_field]["description"] = (
            "旧调用兼容字段，可省略；新预览按AI明确声明的目标改写，不用它证明人物认证或限制群聊/历史人物。"
            "确认时若显式提供，仍须与这份预览保存的值一致；旧预览保留旧上下文规则。"
        )
    for _optional_field in ("write_context_ref", "expected_authoring_version"):
        _rewrite_schema["properties"][_optional_field]["description"] = "普通模式可省略；服务按当前真实已认证操作绑定，原模块一激活和写入权限仍适用。"

for _snapshot_field in ("expected_suggestion_hash", "expected_validation_context_hash", "final_fields_hash", "module"):
    PUBLIC_REWRITE_CONFIRM_INPUT_SCHEMA["properties"][_snapshot_field]["description"] = (
        "可省略，服务从 preview_id 的已保存快照读取；仅兼容手动提供时严格校验，无法匹配时重新预览。"
    )


class PublicPayloadValidationError(ValueError):
    """One non-secret, field-addressed public payload contract failure."""

    def __init__(self, issues: Sequence[Mapping[str, Any]]) -> None:
        self.issues = tuple(dict(issue) for issue in issues)
        super().__init__("public payload does not match its intent contract")


def _string_issue(
    value: Any,
    *,
    path: str,
    maximum: int | None = None,
) -> dict[str, Any] | None:
    if not isinstance(value, str) or not value.strip():
        return {
            "path": path,
            "code": "required_string",
            "expected": "non-empty string",
        }
    if maximum is not None and len(value.strip()) > maximum:
        return {
            "path": path,
            "code": "string_too_long",
            "expected": {"type": "string", "maxLength": maximum},
        }
    return None


def validate_public_payload(
    intent: str,
    payload: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate the exact outer payload shape and return a shallow normalized copy.

    Deep self-model validation remains the runtime's responsibility.  This guard
    exists to reject guessed wrapper/container names and to name ``reason``
    precisely before the payload reaches that runtime.
    """

    if intent not in PUBLIC_INTENT_PAYLOAD_SCHEMAS:
        raise PublicPayloadValidationError(
            [{"path": "intent", "code": "unknown_intent", "expected": list(PUBLIC_INTENT_PAYLOAD_SCHEMAS)}]
        )

    if payload is None:
        body: dict[str, Any] = {}
    elif isinstance(payload, Mapping):
        body = dict(payload)
    else:
        raise PublicPayloadValidationError(
            [{"path": "payload", "code": "invalid_type", "expected": "object"}]
        )

    schema = PUBLIC_INTENT_PAYLOAD_SCHEMAS[intent]
    properties = set(schema.get("properties", {}))
    required = set(schema.get("required", []))
    issues: list[dict[str, Any]] = []
    for key in sorted(set(body) - properties):
        issues.append(
            {
                "path": f"payload.{key}",
                "code": "unexpected_property",
                "expected": sorted(properties),
            }
        )
    for key in sorted(required - set(body)):
        issues.append(
            {
                "path": f"payload.{key}",
                "code": "missing_reason" if key == "reason" else "required",
                "expected": schema["properties"][key],
            }
        )

    if intent in {"patch", "confirm_candidate"}:
        for error in Draft202012Validator(schema).iter_errors(body):
            issues.append({"path": "payload" + "".join(f".{part}" for part in error.absolute_path),
                           "code": "invalid_public_payload", "expected": error.validator})
    if intent == "save_calm_prompt" and "text" in body:
        issue = _string_issue(body["text"], path="payload.text", maximum=None)
        if issue:
            issues.append(issue)
    if intent in {"submit", "revise"}:
        # Content is an opaque authored JSON value; reason is optional commentary.
        pass
    if intent == "accept_review" and body.get("ai_confirmation") is not True:
        issues.append(
            {"path": "payload.ai_confirmation", "code": "required_true", "expected": True}
        )
    if intent == "respond_to_objection":
        if "response" in body:
            issue = _string_issue(body["response"], path="payload.response", maximum=None)
            if issue:
                issues.append(issue)
        if "resolution" in body and body["resolution"] not in {"continue", "withdraw"}:
            issues.append(
                {
                    "path": "payload.resolution",
                    "code": "invalid_enum",
                    "expected": ["continue", "withdraw"],
                }
            )
    if intent == "withdraw" and "reason" in body:
        issue = _string_issue(body["reason"], path="payload.reason", maximum=None)
        if issue:
            issues.append(issue)
    if intent == "confirm_edit":
        if "challenge_id" in body:
            issue = _string_issue(body["challenge_id"], path="payload.challenge_id")
            if issue:
                issues.append(issue)
        if body.get("ai_confirmation") is not True:
            issues.append(
                {"path": "payload.ai_confirmation", "code": "required_true", "expected": True}
            )
    if intent == "recover":
        for key in ("automatic_state_signal", "human_state_signal"):
            if key in body and body[key] not in {"grounded", "suspect", "frozen"}:
                issues.append(
                    {
                        "path": f"payload.{key}",
                        "code": "invalid_enum",
                        "expected": ["grounded", "suspect", "frozen"],
                    }
                )

    if issues:
        raise PublicPayloadValidationError(issues)
    if intent in {"submit", "revise", "patch"} and "reason" not in body and "ai_reason" in body:
        body["reason"] = body.pop("ai_reason")
    return body


def compact_next_calls(status: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    """Small, concrete call templates from the same authoritative open snapshot.

    These are choices, never execution or an AI decision. No private capability,
    fabricated author text, or guessed version is supplied.
    """
    if context.get("write_context_available") is not True:
        return []
    ref, version = context.get("write_context_ref"), context.get("row_version")
    if not isinstance(ref, str) or type(version) is not int:
        return []
    state = status["state"]
    result = []
    for action in status.get("allowed_actions", []):
        route = _INTERNAL_ACTION_TO_PUBLIC_CALL.get(action)
        if route is None:
            continue
        canonical, intent = route
        args = {"write_context_ref": ref, "expected_row_version": version}
        fill = []
        if intent is not None:
            schema = payload_schema_for_intent(intent)
            payload = {key: prop["const"] for key, prop in schema.get("properties", {}).items()
                       if "const" in prop}
            if intent == "confirm_edit" and status.get("challenge_id"):
                payload["challenge_id"] = status["challenge_id"]
            if intent == "confirm_candidate" and state.get("current_candidate_id"):
                payload["candidate_id"] = state["current_candidate_id"]
            if intent == "patch":
                if state.get("current_candidate_id"):
                    payload["basis_candidate_id"] = state["current_candidate_id"]
                elif state.get("base_revision_id"):
                    payload["basis_revision_id"] = state["base_revision_id"]
            args.update(payload)
            fill = [key for key in schema.get("required", []) if key not in payload]
        else:
            args.update(candidate_id=state.get("current_candidate_id"),
                        expected_active_revision=state.get("base_revision_id"), ai_confirmation=True)
            if not args["candidate_id"]:
                fill = ["candidate_id"]
        result.append({"tool": "stbrain_manage", "arguments": {"action": action, "arguments": args},
                       "canonical_action": canonical, "fill_required": fill,
                       "instruction": "仅在你独立选择此动作后调用；fill_required 由你撰写，不需另查操作名。"})
    return result


def current_action_contract(
    stage: str,
    *,
    allowed_actions: Sequence[str] | None = None,
    base_revision_id: str | None = None,
) -> dict[str, Any]:
    """Build the public, stage-exact call contract returned by ``stbrain_open``."""

    calls: list[dict[str, Any]] = []
    if allowed_actions is None:
        public_calls = [
            ("submit_self_model_candidate", intent)
            for intent in STAGE_INTENT_ROUTES.get(stage, ())
        ]
    else:
        public_calls = [
            _INTERNAL_ACTION_TO_PUBLIC_CALL[action]
            for action in allowed_actions
            if action in _INTERNAL_ACTION_TO_PUBLIC_CALL
        ]

    for tool_name, intent in public_calls:
        if tool_name == "activate_self_model_candidate":
            calls.append(
                {
                    "tool": tool_name,
                    "argument_schema": copy.deepcopy(PUBLIC_ACTIVATE_INPUT_SCHEMA),
                    "required_arguments": list(PUBLIC_ACTIVATE_INPUT_SCHEMA["required"]),
                    "argument_sources": {
                        "candidate_id": "$.continuation.candidate.candidate_id",
                        "write_context_ref": "$.write_context_ref",
                        "expected_row_version": "$.row_version",
                        "expected_active_revision": (
                            "$.continuation.candidate.base_revision_id"
                        ),
                    },
                    "expected_active_revision": base_revision_id,
                    "first_activation": base_revision_id is None,
                    "required_confirmation": {"ai_confirmation": True},
                    "unknown_arguments": "rejected",
                }
            )
            continue
        assert intent is not None
        call: dict[str, Any] = {
            "tool": tool_name,
            "intent": intent,
            "payload_schema": payload_schema_for_intent(intent),
            "argument_sources": {
                "write_context_ref": "$.write_context_ref",
                "expected_row_version": "$.row_version",
            },
            "unknown_payload_keys": "rejected",
        }
        if intent in {"submit", "revise"}:
            call["server_derived_fields"] = [
                "diff",
                "evidence_refs",
                "expected_active_revision",
            ]
            call["base_revision_id"] = base_revision_id
        calls.append(call)

    return {
        "contract_version": PUBLIC_CONTRACT_VERSION,
        "stage": stage,
        "allowed_calls": calls,
    }


def install_submit_input_schema(mcp: Any) -> None:
    """Install the exact root schema while retaining FastMCP's flat call signature.

    MCP Python SDK 1.29 builds function schemas from individual parameters and
    cannot express the required cross-parameter intent discriminator without an
    extra request wrapper.  The reviewed deployment pins that SDK version, so we
    replace only the registered tool's published parameters after registration;
    invocation still uses the original flat function metadata.
    """

    manager = getattr(mcp, "_tool_manager", None)
    tool = manager.get_tool("submit_self_model_candidate") if manager else None
    if tool is None:
        raise RuntimeError("submit_self_model_candidate must be registered before schema install")
    tool.parameters = copy.deepcopy(PUBLIC_SUBMIT_INPUT_SCHEMA)


def install_public_tool_input_contracts(mcp: Any) -> None:
    """Make the published schemas and FastMCP runtime reject unknown arguments.

    FastMCP's generated Pydantic argument models ignore extra fields by default.
    Merely publishing ``additionalProperties: false`` therefore is not an
    enforcement boundary.  Rebuild every public tool's runtime model with
    ``extra=forbid`` and value-free validation errors, then install the two
    reviewed hand-authored write schemas.
    """

    manager = getattr(mcp, "_tool_manager", None)
    if manager is None:
        raise RuntimeError("FastMCP tool manager is unavailable")

    for name in PUBLIC_TOOL_NAMES:
        tool = manager.get_tool(name)
        if tool is None:
            raise RuntimeError(f"public tool must be registered before contract install: {name}")
        argument_model = tool.fn_metadata.arg_model
        argument_model.model_config.update(
            extra="forbid",
            hide_input_in_errors=True,
        )
        argument_model.model_rebuild(force=True)
        parameters = copy.deepcopy(tool.parameters)
        parameters["additionalProperties"] = False
        tool.parameters = parameters

    for name in ("read_person", "delete_person"):
        parameters = manager.get_tool(name).parameters
        parameters["properties"]["person"]["description"] = (
            "人物ID、名字或别名；把返回的person_id值填在这里。也可改用person_id参数。"
            "至少一项非空，两项同时填写须字面相同；不猜测冲突值。"
        )
        parameters["properties"]["person_id"]["description"] = (
            "person的兼容别名，可直接填返回的人物ID；仅需二选一。"
            "两项同时填写须字面相同，冲突不执行。"
        )

    from .daily_argument_metadata import literal_daily_argument_metadata

    remember_tool = manager.get_tool("remember_memory")
    remember_tool.fn_metadata = literal_daily_argument_metadata(remember_tool.fn_metadata)
    remember_memory = remember_tool.parameters
    remember_memory["properties"]["content"]["description"] = (
        "唯一必填：1–1000000字原文，原样保存，不自动截断或改写。"
    )
    remember_memory["properties"]["module"]["description"] = (
        "默认 auto；省略、null或空使用明确字段线索自动分类，不猜正文。"
        "可指定 emotional_memory、learning_memory 或 planning_memory；未知模块不会转为更高权限。"
    )
    remember_memory["properties"]["kind"]["description"] = (
        "可省略、null或空；moment/event兼容shared_event；非标准分类保守回到模块默认并返回提示，"
        "不因此拒绝正文。默认情感unclassified、学习fact、规划task，不替作者判定为重要对话。"
    )
    remember_memory["properties"]["emotion"]["description"] = (
        "可省略、null或空，默认other；无法识别的感受保守归other并提示，不猜测作者情绪。"
    )
    remember_memory["properties"]["importance"]["description"] = (
        "可省略、null或空，默认50；接受0–100整数、数字字符串或整数值小数，不接受布尔或越界值。"
    )
    remember_memory["properties"]["keywords"]["description"] = (
        "可省略、null或空；支持短语数组、JSON数组字符串或分隔短语，不限制词条数量或字数，不自动编造检索标签。"
    )
    for name in ("remember_memory", "remember_emotional_memory"):
        manager.get_tool(name).parameters["properties"]["bound_plan_refs"]["description"] = (
            "绑定的 plan（情感记忆可选）：plan://…@版本 的数组，省略/null/[]均可。"
            "情感实际浮现时连带全部绑定计划的当前原文和状态；不限次数，无冷却，无额外槽位/token上限。"
            "使用 revise_memory 的 changes.bound_plan_refs 修改；[]或null解除绑定，不删除计划。"
        )
    remember_memory["properties"]["source_basis"]["description"] = (
        "observed=我亲历或观察；reported=转述/引述；inferred=推断。"
        "unmarked=未标注；省略采用 unmarked，按实际来源选择。"
    )
    remember_memory["properties"]["confidence"]["description"] = (
        "AI 自己填写 0–100；省略或 null 保存为未标注，不代填评分。"
    )

    manager.get_tool("submit_self_model_candidate").parameters = copy.deepcopy(
        PUBLIC_SUBMIT_INPUT_SCHEMA
    )
    manager.get_tool("activate_self_model_candidate").parameters = copy.deepcopy(
        PUBLIC_ACTIVATE_INPUT_SCHEMA
    )
    manager.get_tool("preview_person_reference_rewrite").parameters = copy.deepcopy(
        PUBLIC_REWRITE_PREVIEW_INPUT_SCHEMA
    )
    manager.get_tool("confirm_person_reference_rewrite").parameters = copy.deepcopy(
        PUBLIC_REWRITE_CONFIRM_INPUT_SCHEMA
    )
    for name in ("remember_tool_guidance", "revise_tool_guidance"):
        parameters = copy.deepcopy(manager.get_tool(name).parameters)
        parameters["properties"]["confidence"]["description"] = (
            "AI 按实际理解自主填写 0–100，各 source_type 使用同一范围。"
            "作者自报数值不代表独立核验，也不授予实际工具执行权限。"
        )
        parameters["properties"]["expires_at"]["description"] = (
            "可选的带时区 ISO 时间，由作者自主设置，可填过去或长期日期。"
            + ("创建时省略或 null 表示不设置到期时间。"
               if name == "remember_tool_guidance" else
               "修改时省略或 null 保留当前值；clear_fields=[\"expires_at\"] 明确清除。"
               "同次设置 expires_at 和清除它会拒绝。")
        )
        if name == "revise_tool_guidance":
            parameters["properties"]["clear_fields"]["description"] = (
                "明确清除 reminder、source_ref 或 expires_at；省略或 null 不清除。"
                "同一字段不能在同次请求里同时设置和清除。"
            )
        tags = copy.deepcopy(_TOOL_GUIDANCE_SCENARIO_TAGS_INPUT_SCHEMA)
        parameters["properties"]["scenario_tags"] = {
                "anyOf": [tags, {"type": "null"}],
                "default": None,
                "description": "可选自然语言场景标签，支持中文或英文，如 回家了、准备睡觉、home.arrival；每项 1–128 字符，不重复，不限制条数。新增可省略；修改时省略或 null 保留现有标签，[] 清空。",
            }
        parameters["properties"]["risk_level"]["description"] = (
            "作者可自主填写 low/medium/high/critical，不按动作类别或关键词设存卡下限。"
            "新卡省略为 medium，仅是默认元数据，不代表独立安全评级；修改省略保留旧值。"
        )
        parameters["properties"]["confirmation_policy"]["description"] = (
            "作者可自主填写 none/contextual/explicit_each_time，与风险标签独立。"
            "新卡省略为 none，表示卡片不额外要求确认，不表示已获执行授权；修改省略保留旧值。"
            "真实调用仍遵循调用端和目标工具的权限；作者显式逐次确认要求保留。"
        )
        manager.get_tool(name).parameters = parameters
    for name in ("remember_learning_memory", "revise_learning_memory"):
        parameters = copy.deepcopy(manager.get_tool(name).parameters)
        parameters["properties"]["links"] = copy.deepcopy(
            _LEARNING_NON_CONTRAST_LINKS_INPUT_SCHEMA
            if name == "remember_learning_memory"
            else _LEARNING_LINKS_INPUT_SCHEMA
        )
        manager.get_tool(name).parameters = parameters
    pair_parameters = copy.deepcopy(
        manager.get_tool("remember_learning_contrast_pair").parameters
    )
    pair_parameters["properties"]["first_claim"] = copy.deepcopy(
        _LEARNING_CONTRAST_CLAIM_SCHEMA
    )
    pair_parameters["properties"]["second_claim"] = copy.deepcopy(
        _LEARNING_CONTRAST_CLAIM_SCHEMA
    )
    pair_parameters["properties"]["contrast_basis"] = copy.deepcopy(
        _CONTRAST_BASIS_SCHEMA
    )
    pair_parameters["properties"]["scene_tags"]["minItems"] = 2
    pair_parameters["properties"]["application_contexts"]["minItems"] = 1
    manager.get_tool("remember_learning_contrast_pair").parameters = pair_parameters
    for name in (
        "revise_learning_memory",
        "integrate_learning_memories",
        "review_learning_change",
    ):
        parameters = copy.deepcopy(manager.get_tool(name).parameters)
        parameters["properties"]["calm_check"] = copy.deepcopy(
            _LEARNING_CALM_CHECK_INPUT_SCHEMA
        )
        if name != "review_learning_change":
            parameters["properties"]["calm_check"] = {
                "anyOf": [parameters["properties"]["calm_check"], {"type": "null"}],
                "default": None,
                "description": "可省略或 null；主动填写的旧审核备注是作者输入，不代表已完成独立审核。",
            }
            parameters["required"] = [
                field for field in parameters.get("required", []) if field != "calm_check"
            ]
        manager.get_tool(name).parameters = parameters

    # Planning uses flat public calls for ease of use while the runtime stores
    # one exact content object.  Inline its reviewed definitions so clients that
    # retain only root type/properties/required cannot strand local references.
    planning_content_properties = _planning_content_input_properties()
    remember_plan = copy.deepcopy(manager.get_tool("remember_planning_memory").parameters)
    remember_plan.pop("$defs", None)
    for field, schema in planning_content_properties.items():
        if field in remember_plan["properties"]:
            remember_plan["properties"][field] = copy.deepcopy(schema)
    remember_plan["properties"]["calm_check"] = copy.deepcopy(
        _PLANNING_CALM_CHECK_INPUT_SCHEMA
    )
    manager.get_tool("remember_planning_memory").parameters = remember_plan

    revise_plan = copy.deepcopy(manager.get_tool("revise_planning_memory").parameters)
    revise_plan.pop("$defs", None)
    revise_plan["properties"]["calm_check"] = {
        "anyOf": [copy.deepcopy(_PLANNING_CALM_CHECK_INPUT_SCHEMA), {"type": "null"}],
        "default": None,
        "description": "可省略或 null；主动填写的旧审核备注是作者输入，不代表已完成独立审核。",
    }
    revise_plan["required"] = [
        field for field in revise_plan.get("required", [])
        if field not in {"calm_check", "ai_confirmation"}
    ]
    revise_plan["properties"]["changes"] = {
        "anyOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "minProperties": 1,
                "properties": copy.deepcopy(planning_content_properties),
            },
            {"type": "null"},
        ],
        "default": None,
    }
    manager.get_tool("revise_planning_memory").parameters = revise_plan

    for parameters in (remember_plan, revise_plan):
        parameters["properties"]["idempotency_key"].update(
            {
                "maxLength": 200,
                "description": (
                    "当前 AI 为一次提交自行生成的非空幂等键，最多 200 字符。"
                    "完全相同的请求重试复用此键；正文、版本或唤醒改变后使用新键。"
                ),
            }
        )
    remember_plan["properties"]["ai_confirmation"]["const"] = True
    revise_plan["properties"]["ai_confirmation"] = {
        "anyOf": [{"type": "boolean", "const": True}, {"type": "null"}],
        "default": None,
        "description": "可省略或 null；显式填写时仅接受 JSON true。直接提交本身是作者操作，不虚构复核。",
    }

    review_plan = copy.deepcopy(manager.get_tool("review_planning_change").parameters)
    review_plan["properties"]["calm_check"] = copy.deepcopy(
        _PLANNING_CALM_CHECK_INPUT_SCHEMA
    )
    manager.get_tool("review_planning_change").parameters = review_plan

    event_plan = copy.deepcopy(manager.get_tool("record_planning_event").parameters)
    event_plan["properties"]["evidence"] = {
        "type": "array",
        "maxItems": 16,
        "items": copy.deepcopy(_PLANNING_EVIDENCE_SCHEMA),
    }
    manager.get_tool("record_planning_event").parameters = event_plan

    ordinary_revision = manager.get_tool("revise_memory")
    install_ordinary_revision_schema(ordinary_revision.parameters)
    ordinary_event = manager.get_tool("advance_plan")
    ordinary_event.parameters["properties"]["evidence"] = {
        "anyOf": [{"type": "array", "maxItems": 16,
                   "items": copy.deepcopy(_PLANNING_EVIDENCE_SCHEMA)}, {"type": "null"}],
        "default": None,
    }

    # Vault bodies use the isolated record schema.  Intent conditionals turn
    # missing fields into immediate, field-addressed tool validation instead of
    # a long sequence of server retries.
    vault_fields = _HALLUCINATION_RECORD_SCHEMA["properties"]
    hold_vault = copy.deepcopy(manager.get_tool("hold_hallucination_record").parameters)
    for field in (
        "neutral_title", "isolated_content", "current_account", "basis",
        "reflection", "uncertainty_status",
    ):
        schema = copy.deepcopy(vault_fields[field])
        if field != "reflection":
            schema = {"anyOf": [schema, {"type": "null"}], "default": None}
        hold_vault["properties"][field] = schema
    hold_vault["properties"]["warning_text"] = {
        "description": "开库前警示词：AI 自写并以‘我’或 I / My 开头；仅警示词检查人称，不检查隔离原文。首次 record 时和 warning_suffix 一起提交。",
        "anyOf": [
            {"type": "string", "minLength": 1, "maxLength": 2000},
            {"type": "null"},
        ],
        "default": None,
    }
    hold_vault["properties"]["warning_suffix"] = {
        "description": "读完后的结束警示词：独立于 warning_text，也必须以‘我’或 I / My 开头。只改 warning_text 不能修复本字段的错误。",
        "anyOf": [
            {"type": "string", "minLength": 1, "maxLength": 1000},
            {"type": "null"},
        ],
        "default": None,
    }
    hold_vault["properties"]["intent"]["description"] = (
        "record 只新建记录，补充也另存一条，不能覆盖原文；update_warning 只更新两段警示词，"
        "不得携带记录正文。已存黑匣子原记录不可修改、覆盖或删除。"
    )
    hold_vault["allOf"] = [
        {
            "if": {"properties": {"intent": {"const": "record"}}},
            "then": {
                "required": [
                    "neutral_title", "isolated_content", "current_account", "basis"
                ]
            },
        },
        {
            "if": {"properties": {"intent": {"const": "update_warning"}}},
            "then": {
                "required": [
                    "expected_warning_version", "warning_text", "warning_suffix"
                ]
            },
        },
    ]
    manager.get_tool("hold_hallucination_record").parameters = hold_vault

    transfer_vault = copy.deepcopy(
        manager.get_tool("transfer_hallucination_record").parameters
    )
    for field in (
        "neutral_title", "isolated_content", "current_account", "basis",
        "reflection", "uncertainty_status",
    ):
        schema = copy.deepcopy(vault_fields[field])
        if field != "reflection":
            schema = {"anyOf": [schema, {"type": "null"}], "default": None}
        transfer_vault["properties"][field] = schema
    transfer_vault["allOf"] = [
        {
            "if": {"properties": {"intent": {"const": "preview"}}},
            "then": {"required": ["source_ref", "expected_source_row_version"]},
        },
        {
            "if": {"properties": {"intent": {"const": "commit"}}},
            "then": {
                "required": [
                    "expected_vault_version", "expected_source_row_version",
                    "journal_id", "expected_preview_hash", "neutral_title",
                    "isolated_content", "current_account", "basis", "reason",
                    "ai_confirmation",
                ],
                "properties": {"ai_confirmation": {"const": True}},
            },
        },
        {
            "if": {"properties": {"intent": {"const": "propose_restore"}}},
            "then": {
                "required": [
                    "expected_vault_version", "record_id", "expected_record_version",
                    "destination_module", "destination_row_version", "reason",
                    "ai_confirmation",
                ],
                "properties": {"ai_confirmation": {"const": True}},
            },
        },
    ]
    manager.get_tool("transfer_hallucination_record").parameters = transfer_vault
