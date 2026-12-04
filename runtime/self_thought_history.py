"""Versioned, lossless authored samples; never inferred from displayed labels."""
from collections.abc import Mapping
from copy import deepcopy
import json

HISTORY_CONTRACT = "st-self-thought-history/1"
BUNDLE_CONTRACT = "stbrain-context-native-self/1"
SOURCE_TYPE = "authored_self_definition"
FRAMEWORK_KEYS = {"schema_version", "anchor_references", "facet_recall", "facets"}


def _empty(value):
    return value is None or isinstance(value, str) and not value.strip() or isinstance(value, (list, Mapping)) and not value


def _pair(value):
    return (isinstance(value, Mapping) and value.get("$st_entry") == "thought_definition/v1"
            and "definition" in value and not _empty(value.get("thought")))


def _has_pair(value):
    if _pair(value):
        return True
    if isinstance(value, Mapping):
        return any(_has_pair(v) for v in value.values())
    return isinstance(value, list) and any(_has_pair(v) for v in value)


def _path(parent, key):
    return parent + "/" + str(key).replace("~", "~0").replace("/", "~1")


def project_self_thought_segments(value, *, source_path=""):
    """Hit pairs are atomic; ordinary containers retain order, type and empty values.

    The path and container records preserve the original JSON topology without
    copying a paired definition into an ordinary SYSTEM residual as well.
    """
    from .self_content import project_thought_entries
    if _pair(value):
        return [{"kind": "sample", "source_path": source_path,
                 "thought": deepcopy(value["thought"]), "definition": deepcopy(value["definition"]),
                 "extra": deepcopy({k: v for k, v in value.items()
                                    if k not in {"$st_entry", "thought", "definition"}})}]
    if not _has_pair(value):
        return [{"kind": "value", "source_path": source_path,
                 "value": project_thought_entries(deepcopy(value), enabled=True)}]
    if isinstance(value, Mapping):
        result = [{"kind": "object", "source_path": source_path, "keys": list(value)}]
        for key, child in value.items():
            result.extend(project_self_thought_segments(child, source_path=_path(source_path, key)))
        return result
    result = [{"kind": "array", "source_path": source_path, "length": len(value)}]
    for index, child in enumerate(value):
        result.extend(project_self_thought_segments(child, source_path=_path(source_path, index)))
    return result


def stable_history(content, selected_facets, *, revision_id, content_hash):
    """Only selected framework facets enter the stable view; other metadata stays out."""
    from .self_content import parts
    source = {k: v for k, v in parts(content).items() if k not in FRAMEWORK_KEYS}
    segments = project_self_thought_segments(source)
    # A root pair is handled before these framework defaults, exactly as stable_view.
    if not _pair(source):
        for key in ("boot_anchor", "active_identity_capsule"):
            if key not in source:
                segments.append({"kind": "value", "source_path": "/" + key, "value": {}})
    else:
        segments.append({"kind": "value", "source_path": "/boot_anchor", "value": {}})
    segments.extend(project_self_thought_segments(selected_facets, source_path="/facets"))
    return {"contract": HISTORY_CONTRACT, "source_type": SOURCE_TYPE,
            "revision_id": revision_id, "content_hash": content_hash, "segments": segments}


def _facet_value(value):
    from .facet_recall import FACET_METADATA
    if not isinstance(value, Mapping):
        return value
    body = {k: v for k, v in value.items() if k not in FACET_METADATA}
    return body["text"] if set(body) == {"text"} else body if body else value


def prepare_history(active, explicit_names, dynamic):
    """Read only bodies/summaries already selected by the existing recall pipeline."""
    from .self_content import parts, facet_map
    from .facet_recall import effective_policy as facet_policy
    content = parts(active["content"])
    facets = facet_map(content.get("facets"))
    selected = {name: _facet_value(facets[name]) for name in explicit_names if name in facets}
    result = stable_history(active["content"], selected, revision_id=active["revision_id"], content_hash=active["content_hash"])
    entries = []
    projected = dynamic.get("self_facets", {})
    for section in ("facets", "summaries"):
        for name in projected.get(section, {}):
            if name not in facets:
                continue
            value = (_facet_value(facets[name]) if section == "facets" else
                     facets[name].get("summary") if isinstance(facets[name], Mapping) else None)
            if _has_pair(value):
                entries.append({"section": section, "name": name,
                                "segments": project_self_thought_segments(value, source_path=_path("/facets", name) + ("/summary" if section == "summaries" else ""))})
    # The authored separator is selected only when summaries are actually shown.
    if projected.get("summaries") and projected.get("summary_separator"):
        separator = facet_policy(content.get("facet_recall"), thought_enabled=None)["summary_separator"]
        # policy() stringifies values; inspect the selected raw policy value only.
        raw_policy = content.get("facet_recall")
        value = raw_policy.get("summary_separator", separator) if isinstance(raw_policy, Mapping) else separator
        if _has_pair(value):
            entries.append({"section": "summary_separator", "name": None,
                            "segments": project_self_thought_segments(value, source_path="/facet_recall/summary_separator")})
    result["dynamic_entries"] = entries
    return result


def _text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def history_messages(history):
    """Label only actual samples. Ordinary siblings retain their JSON field names."""
    result, pending = [], []
    containers = {s["source_path"]: s["kind"] for s in history["segments"] if s["kind"] in {"object", "array"}}
    def flush():
        while pending:
            segment = pending.pop(0)
            path = segment["source_path"]
            parent, _, key = path.rpartition("/")
            if path and containers.get(parent) == "object":
                value = {key.replace("~1", "/").replace("~0", "~"): segment["value"]}
                while pending and pending[0]["source_path"].rpartition("/")[0] == parent:
                    child = pending.pop(0)
                    value[child["source_path"].rpartition("/")[2].replace("~1", "/").replace("~0", "~")] = child["value"]
                path = parent
            else:
                value = segment["value"]
            result.append({"role": "system", "content": ((path + "\n") if path else "") + _text(value)})
    for segment in history["segments"]:
        kind = segment["kind"]
        if kind == "sample":
            flush()
            if segment["source_path"]:
                result.append({"role": "system", "content": segment["source_path"]})
            result.append({"role": "assistant", "reasoning_content": _text(segment["thought"]),
                           "content": _text(segment["definition"])})
            if segment["extra"]:
                pending.append({"kind": "value", "source_path": segment["source_path"], "value": segment["extra"]})
        elif kind == "value":
            pending.append(segment)
    flush()
    return result


def valid_history(value):
    if (not isinstance(value, dict) or set(value) not in ({"contract", "source_type", "revision_id", "content_hash", "segments"},
                                                        {"contract", "source_type", "revision_id", "content_hash", "segments", "dynamic_entries"})
            or value.get("contract") != HISTORY_CONTRACT or value.get("source_type") != SOURCE_TYPE
            or not isinstance(value.get("revision_id"), str) or not value["revision_id"]
            or not isinstance(value.get("content_hash"), str) or len(value["content_hash"]) != 64
            or any(c not in "0123456789abcdef" for c in value["content_hash"])
            or not isinstance(value.get("segments"), list) or not value["segments"]):
        return False
    all_segments = list(value["segments"])
    entries = value.get("dynamic_entries", [])
    if not isinstance(entries, list):
        return False
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"section", "name", "segments"}
                or entry["section"] not in {"facets", "summaries", "summary_separator"}
                or (entry["name"] is not None if entry["section"] == "summary_separator" else not isinstance(entry["name"], str))
                or not isinstance(entry["segments"], list) or not entry["segments"]):
            return False
        all_segments.extend(entry["segments"])
    for segment in all_segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("source_path"), str):
            return False
        path = segment["source_path"]
        if path and not path.startswith("/"):
            return False
        kind = segment.get("kind")
        fields = {"value": {"value"}, "sample": {"thought", "definition", "extra"},
                  "object": {"keys"}, "array": {"length"}}.get(kind)
        if fields is None or set(segment) != {"kind", "source_path", *fields}:
            return False
        if kind == "sample" and (_empty(segment["thought"]) or not isinstance(segment["extra"], dict)):
            return False
        if kind == "object" and (not isinstance(segment["keys"], list) or not all(isinstance(k, str) for k in segment["keys"])):
            return False
        if kind == "array" and (type(segment["length"]) is not int or segment["length"] < 0):
            return False
    return True


def has_samples(history):
    return bool(history and (any(segment["kind"] == "sample" for segment in history["segments"])
                             or history.get("dynamic_entries")))


def native_messages(history, stable_message, dynamic, *, compact, pinned_text, details_text):
    from .recall_projection import project_dynamic
    stable_samples = any(s["kind"] == "sample" for s in history["segments"])
    prefix = history_messages(history) if stable_samples else ([deepcopy(stable_message)] if stable_message else [])
    if stable_samples and pinned_text:
        prefix.append({"role": "system", "content": pinned_text})
    residual = []
    dynamic = deepcopy(dict(dynamic))
    for entry in history.get("dynamic_entries", []):
        selected = dynamic.get("self_facets", {})
        if entry["section"] == "summary_separator":
            selected.pop("summary_separator", None)
        else:
            selected.get(entry["section"], {}).pop(entry["name"], None)
        for segment in entry["segments"]:
            if segment["kind"] == "sample":
                without_extra = {**segment, "extra": {}}
                prefix.extend(history_messages({"segments": [without_extra]}))
                if segment["extra"]:
                    residual.extend(history_messages({"segments": [{"kind": "value", "source_path": segment["source_path"], "value": segment["extra"]}]}))
            else:
                residual.extend(history_messages({"segments": [segment]}))
    if compact:
        selected = dynamic.get("self_facets", {})
        if (history.get("dynamic_entries") and selected.get("summary_separator") and not selected.get("summaries")
                and any(entry["section"] == "summaries" for entry in history["dynamic_entries"])):
            residual.insert(0, {"role": "system", "content": _text(selected["summary_separator"])})
        dynamic = project_dynamic(dynamic, include_sources=compact == 1)
    tail = json.dumps(dynamic, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if dynamic else ""
    tail = "\n".join(part for part in (tail, details_text) if part)
    return prefix, ([{"role": "system", "content": tail}] if tail else []) + residual
