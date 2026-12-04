"""Pure, ordered edits of module-one authored JSON; no storage or activation.

The caller binds the immutable base revision/candidate inside its transaction.
This helper applies all operations to a copy and returns only after the complete
batch succeeds. JSON Pointer paths address the current working copy after each
preceding operation. No content names, length or importance tiers are imposed.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any, Mapping, Sequence


THOUGHT_ENTRY = "thought_definition/v1"
# The same root-only framework keys used by self_content.stable_view. They stay
# at the root when wrapping a complete authored object, so facet routing and
# retrieval configuration cannot become ordinary capsule text.
ROOT_FRAMEWORK_KEYS = frozenset({"schema_version", "anchor_references", "facet_recall", "facets"})
_FIELDS = {
    "add": {"op", "path", "value"},
    "insert": {"op", "path", "index", "value"},
    "replace": {"op", "path", "value"},
    "remove": {"op", "path"},
    "text_replace": {"op", "path", "old", "new"},
    "set_thought": {"op", "path", "value"},
    "remove_thought": {"op", "path"},
}


class SelfModelPatchError(ValueError):
    """Structural patch failure. The message contains no authored values."""

    def __init__(self, code: str, operation_index: int | None = None, path: str | None = None):
        self.code = code
        self.operation_index = operation_index
        self.path = path
        super().__init__(code)


def _json_text(value: Any) -> str:
    # Object keys from real JSON are strings. Do not silently coerce Python keys.
    def check_keys(node: Any) -> None:
        if isinstance(node, dict):
            if any(not isinstance(key, str) for key in node):
                raise ValueError("non-string JSON key")
            for child in node.values():
                check_keys(child)
        elif isinstance(node, list):
            for child in node:
                check_keys(child)
        elif node is not None and type(node) not in (str, bool, int, float):
            raise ValueError("non-JSON value")

    check_keys(value)
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    text.encode("utf-8")
    return text


def _tokens(path: Any) -> list[str]:
    if not isinstance(path, str) or path and not path.startswith("/"):
        raise SelfModelPatchError("invalid_patch_path")
    try:
        path.encode("utf-8")
    except UnicodeError as error:
        raise SelfModelPatchError("invalid_patch_path") from error
    if path == "":
        return []
    tokens = path[1:].split("/")
    if any(re.search(r"~(?![01])", token) for token in tokens):
        raise SelfModelPatchError("invalid_patch_path_escape")
    return [token.replace("~1", "/").replace("~0", "~") for token in tokens]


def _array_index(token: str, length: int) -> int:
    if not re.fullmatch(r"0|[1-9][0-9]*", token):
        raise SelfModelPatchError("invalid_array_index")
    try:
        index = int(token)
    except ValueError as error:
        raise SelfModelPatchError("invalid_array_index") from error
    if index >= length:
        raise SelfModelPatchError("array_index_out_of_range")
    return index


def _child(node: Any, token: str) -> Any:
    if isinstance(node, dict):
        if token not in node:
            raise SelfModelPatchError("patch_path_not_found")
        return node[token]
    if isinstance(node, list):
        return node[_array_index(token, len(node))]
    raise SelfModelPatchError("patch_parent_not_container")


def _at(root: Any, tokens: Sequence[str]) -> Any:
    node = root
    for token in tokens:
        node = _child(node, token)
    return node


def _replace(root: Any, tokens: Sequence[str], value: Any) -> Any:
    if not tokens:
        return value
    parent = _at(root, tokens[:-1])
    _child(parent, tokens[-1])  # Require the addressed value, never create parents.
    if isinstance(parent, dict):
        parent[tokens[-1]] = value
    else:
        parent[_array_index(tokens[-1], len(parent))] = value
    return root


def _change(op: str, path: str, before_exists: bool, after_exists: bool,
            before: Any = None, after: Any = None, **details: Any) -> dict[str, Any] | None:
    if before_exists == after_exists and (not before_exists or _json_text(before) == _json_text(after)):
        return None
    result = {"op": op, "path": path, "before_exists": before_exists, "after_exists": after_exists}
    if before_exists:
        result["before"] = deepcopy(before)
    if after_exists:
        result["after"] = deepcopy(after)
    result.update(details)
    return result


def apply_self_model_patch(content: Any, operations: Sequence[Mapping[str, Any]]) -> tuple[Any, list[dict[str, Any]]]:
    """Return ``(new_content, changes)`` without mutating either input.

    ``add`` creates an absent object member; arrays use ``insert`` with a separate
    zero-based index in 0..len, interpreted after preceding operations. Replace
    accepts root ``""``; remove targets an existing member/item, not the JSON root.
    ``text_replace`` requires one exact, nonempty old substring. A new empty string
    deletes it; including the old anchor in new inserts text next to that anchor.
    Thought operations preserve an existing v1 pair's definition and extras.
    A plain target is wrapped as the definition by set_thought. At the JSON root,
    the four existing framework keys remain outside that wrapper; their values
    and all other authored values are preserved and can be merged back exactly.

    Changes contain only affected values. For text_replace, before/after are the
    changed substring and text_span is a Unicode-code-point range in the prior
    string. For thought operations, before/after are only thought values and
    definition_unchanged is true; wrapped_definition indicates a new pair wrapper.
    No-op operations yield no change row. These are previews, not executable diffs.
    """
    try:
        _json_text(content)
    except (TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise SelfModelPatchError("patch_content_not_json") from error
    if not isinstance(operations, (list, tuple)) or not operations:
        raise SelfModelPatchError("patch_operations_required")
    working = deepcopy(content)
    changes: list[dict[str, Any]] = []
    for number, operation in enumerate(operations):
        path = operation.get("path") if isinstance(operation, Mapping) else None
        try:
            if not isinstance(operation, Mapping):
                raise SelfModelPatchError("invalid_patch_operation")
            op = operation.get("op")
            if not isinstance(op, str) or op not in _FIELDS:
                raise SelfModelPatchError("unknown_patch_operation")
            if set(operation) != _FIELDS[op]:
                raise SelfModelPatchError("invalid_patch_operation_fields")
            tokens = _tokens(path)
            if "value" in operation:
                try:
                    _json_text(operation["value"])
                except (TypeError, ValueError, UnicodeError, RecursionError) as error:
                    raise SelfModelPatchError("patch_value_not_json") from error
            change = None
            if op == "add":
                if not tokens:
                    raise SelfModelPatchError("patch_root_already_exists")
                parent = _at(working, tokens[:-1])
                if not isinstance(parent, dict):
                    raise SelfModelPatchError("add_requires_object_parent")
                key = tokens[-1]
                if key in parent:
                    raise SelfModelPatchError("patch_target_already_exists")
                parent[key] = deepcopy(operation["value"])
                change = _change(op, path, False, True, after=parent[key])
            elif op == "insert":
                target = _at(working, tokens)
                if not isinstance(target, list):
                    raise SelfModelPatchError("insert_requires_array")
                index = operation["index"]
                if type(index) is not int or not 0 <= index <= len(target):
                    raise SelfModelPatchError("insert_index_out_of_range")
                target.insert(index, deepcopy(operation["value"]))
                change = _change(op, path + "/" + str(index), False, True,
                                 after=target[index], container_path=path, index=index)
            elif op == "replace":
                before = _at(working, tokens)
                after = deepcopy(operation["value"])
                change = _change(op, path, True, True, before, after)
                working = _replace(working, tokens, after)
            elif op == "remove":
                if not tokens:
                    raise SelfModelPatchError("cannot_remove_json_root")
                parent = _at(working, tokens[:-1])
                before = _child(parent, tokens[-1])
                change = _change(op, path, True, False, before=before)
                if isinstance(parent, dict):
                    del parent[tokens[-1]]
                else:
                    del parent[_array_index(tokens[-1], len(parent))]
            elif op == "text_replace":
                target = _at(working, tokens)
                old, new = operation["old"], operation["new"]
                if not isinstance(target, str):
                    raise SelfModelPatchError("text_replace_requires_string")
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    raise SelfModelPatchError("invalid_text_replace_arguments")
                # Include overlapping matches; str.count would miss e.g. aa in aaa.
                start = target.find(old)
                if start < 0:
                    raise SelfModelPatchError("text_replace_not_found")
                if target.find(old, start + 1) >= 0:
                    raise SelfModelPatchError("text_replace_ambiguous")
                after = target[:start] + new + target[start + len(old):]
                try:
                    _json_text(after)
                except (TypeError, ValueError, UnicodeError) as error:
                    raise SelfModelPatchError("patch_value_not_json") from error
                change = _change(op, path, True, True, old, new,
                                 text_span={"start": start, "end": start + len(old)},
                                 before_characters=len(target), after_characters=len(after))
                working = _replace(working, tokens, after)
            else:
                target = _at(working, tokens)
                paired = (isinstance(target, dict) and target.get("$st_entry") == THOUGHT_ENTRY
                          and "definition" in target)
                if op == "remove_thought" and not paired:
                    raise SelfModelPatchError("thought_entry_required")
                had_thought = paired and "thought" in target
                old = target.get("thought") if had_thought else None
                if op == "set_thought":
                    value = deepcopy(operation["value"])
                    root_framework = (not tokens and not paired and isinstance(target, dict))
                    if paired:
                        after = deepcopy(target)
                    elif root_framework:
                        after = {"$st_entry": THOUGHT_ENTRY,
                                 "definition": deepcopy({k: v for k, v in target.items()
                                                         if k not in ROOT_FRAMEWORK_KEYS})}
                        after.update(deepcopy({k: v for k, v in target.items() if k in ROOT_FRAMEWORK_KEYS}))
                    else:
                        after = {"$st_entry": THOUGHT_ENTRY, "definition": deepcopy(target)}
                    after["thought"] = value
                    change = _change(op, path, had_thought, True, old, value,
                                     definition_unchanged=True, wrapped_definition=not paired)
                    if root_framework and change is not None:
                        change["root_framework_preserved"] = sorted(k for k in target if k in ROOT_FRAMEWORK_KEYS)
                else:
                    after = deepcopy(target)
                    after.pop("thought", None)
                    change = _change(op, path, had_thought, False, before=old,
                                     definition_unchanged=True, wrapped_definition=False)
                working = _replace(working, tokens, after)
            if change is not None:
                changes.append(change)
        except SelfModelPatchError as error:
            raise SelfModelPatchError(error.code, number, path if isinstance(path, str) else None) from error
    return working, changes
