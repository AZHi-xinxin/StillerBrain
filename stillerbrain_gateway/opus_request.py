"""Wire-only Chat Completions -> ZenMux Claude Opus 5.5 Messages input."""
from __future__ import annotations

import hashlib
import json
import re

from .cache_layout import append_host_data, project_historical_host_data
from .opus_bridge import UnsupportedRequest
from .responses_adapter import tool_name

# Orbis's native Claude provider uses 64,000 when the caller omits a limit.
_DEFAULT_MAX_TOKENS = 64_000
_OPTIONS = {
    "model", "messages", "stream", "stream_options", "tools", "tool_choice",
    "parallel_tool_calls", "max_tokens", "max_completion_tokens", "thinking",
    "reasoning_effort", "output_config", "cache_control", "stop", "stop_sequences",
    "temperature", "top_k", "top_p", "n", "response_format",
}


def _cache(target, source):
    if "cache_control" in source:
        if "cache_control" in target and target["cache_control"] != source["cache_control"]:
            raise UnsupportedRequest("cache_conflict")
        target["cache_control"] = source["cache_control"]
    return target


def _image(value):
    url = value.get("url") if isinstance(value, dict) else value
    if not isinstance(url, str):
        raise UnsupportedRequest("image")
    if url.startswith(("https://", "http://")):
        return {"type": "url", "url": url}
    match = re.match(r"data:image/(jpeg|jpg|png|webp|gif);base64,", url, re.I)
    if not match or len(url) == match.end():
        raise UnsupportedRequest("image")
    mime = match[1].lower().replace("jpg", "jpeg")
    return {"type": "base64", "media_type": "image/" + mime, "data": url[match.end():]}


def _blocks(message):
    content = message.get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if content is None:
        return []
    if not isinstance(content, list):
        raise UnsupportedRequest("content")
    blocks = []
    for part in content:
        if part["type"] == "text" and isinstance(part["text"], str):
            if not part["text"].strip():
                if "cache_control" in part:
                    raise UnsupportedRequest("empty_boundary")
                continue
            block = {"type": "text", "text": part["text"]}
        elif part["type"] == "image_url" and message["role"] == "user":
            block = {"type": "image", "source": _image(part["image_url"])}
        else:
            raise UnsupportedRequest("content_type")
        blocks.append(_cache(block, part))
    if "cache_control" in message and message["role"] != "tool":
        if not blocks:
            raise UnsupportedRequest("empty_boundary")
        _cache(blocks[-1], message)
    return blocks


def _tool_use(call, ref):
    function = call["function"]
    args = function["arguments"]
    if isinstance(args, str):
        args = json.loads(args or "{}")
    if not isinstance(args, dict) or call.get("type", "function") != "function":
        raise UnsupportedRequest("tool_arguments")
    return {"type": "tool_use", "name": tool_name(function["name"]), "id": ref, "input": args}


def _history(messages, state):
    system, history = [], []
    pending, seen = {}, set()
    # The main ST layout has already done this. Also cover unprojected auxiliary
    # histories without promoting an Orbis status annotation into instructions.
    if any(m.get("name") == "orbis_host_data_v1" for m in messages):
        messages = project_historical_host_data(messages)
    for m in messages:
        role = m["role"]
        blocks = _blocks(m)
        calls = m.get("tool_calls") or []
        if m.get("function_call") or (calls and role != "assistant"):
            raise UnsupportedRequest("calls")
        if role == "tool":
            ref = m["tool_call_id"]
            if ref not in pending:
                raise UnsupportedRequest("orphan_tool")
            blocks = [_cache({"type": "tool_result", "tool_use_id": pending.pop(ref),
                              "content": blocks or ""}, m)]
            role = "user"
        elif pending:
            raise UnsupportedRequest("missing_tool")
        elif role == "assistant" and calls:
            # Only this turn's validated native output carries signatures.
            replay = state.replay(calls) if state is not None else None
            for call in calls:
                original = ref = call["id"]
                if not original or original in pending:
                    raise UnsupportedRequest("duplicate_call")
                # Foreign providers sometimes recycle short IDs between turns or
                # use punctuation. Keep each historical reference pair together.
                if ref in seen or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref):
                    if replay is not None:
                        raise UnsupportedRequest("signed_id")
                    ref = "st_" + hashlib.sha256(f"{len(seen)}:{ref}".encode()).hexdigest()[:48]
                if ref in seen:
                    raise UnsupportedRequest("id_collision")
                seen.add(ref)
                pending[original] = ref
                if replay is None:
                    blocks.append(_tool_use(call, ref))
            if replay is not None:
                blocks = replay
        elif role in ("system", "developer"):
            if m.get("name") == "orbis_host_data_v1":
                if (not history or history[-1]["role"] != "user" or
                        any(b["type"] == "tool_result" for b in history[-1]["content"])):
                    raise UnsupportedRequest("unpaired_host_data")
                history[-1], = append_host_data([history[-1]], [("orbis_local_data", m["content"])])
                continue
            if not history:
                system.extend(blocks)
                continue
            role = "system"
        elif role not in ("user", "assistant"):
            raise UnsupportedRequest("role")
        if not blocks:
            continue
        if history and history[-1]["role"] == role:
            history[-1]["content"].extend(blocks)
        else:
            history.append({"role": role, "content": list(blocks)})
    if pending or not history or history[-1]["role"] == "assistant":
        raise UnsupportedRequest("incomplete_turn")
    # Native mid-conversation system messages must follow their user turn.
    # Bind notices immediately before a question to that same question.
    normalized = []
    notices = []
    for msg in history:
        if msg["role"] == "system":
            notices.extend(msg["content"])
            continue
        if msg["role"] == "assistant" and notices:
            if normalized[-1]["role"] != "user":
                raise UnsupportedRequest("system_position")
            normalized.append({"role": "system", "content": notices})
            notices = []
        if msg["role"] == "user" and normalized and normalized[-1]["role"] == "user":
            normalized[-1]["content"].extend(msg["content"])
        else:
            normalized.append(msg)
    if notices:
        if normalized[-1]["role"] != "user":
            raise UnsupportedRequest("system_position")
        normalized.append({"role": "system", "content": notices})
    return system, normalized


def _tools(p, out):
    tools, names = [], set()
    for definition in p.get("tools") or []:
        if definition["type"] != "function":
            raise UnsupportedRequest("tool_type")
        f = definition["function"]
        name = tool_name(f["name"])
        if name in names:
            raise UnsupportedRequest("name_collision")
        names.add(name)
        tool = {"name": name, "input_schema": f.get("parameters", {"type": "object", "properties": {}})}
        for k in ("description", "strict"):
            if k in f:
                tool[k] = f[k]
        tools.append(_cache(_cache(tool, f), definition))
    choice = p.get("tool_choice", "auto")
    if choice not in ("auto", "none"):
        raise UnsupportedRequest("tool_choice")
    if tools:
        out["tools"] = tools
        if choice == "none":
            out["tool_choice"] = {"type": "none"}
        elif p.get("parallel_tool_calls") is False:
            out["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}


def build_request(payload, state=None):
    """Return a fresh native envelope, or decline before the transport opens."""
    p = payload
    try:
        if (set(p) - _OPTIONS or p.get("n", 1) != 1 or
                p.get("response_format") not in (None, {"type": "text"})):
            raise UnsupportedRequest("options")
        thinking = p.get("thinking", {"type": "adaptive"})
        if thinking.get("type") != "adaptive" or thinking.get("display", "summarized") not in ("summarized", "omitted"):
            raise UnsupportedRequest("thinking")
        maximum = p.get("max_completion_tokens", p.get("max_tokens", _DEFAULT_MAX_TOKENS))
        if type(maximum) is not int or maximum <= 0:
            raise UnsupportedRequest("max_tokens")
        system, history = _history(p["messages"], state)
        # Opus 5.5 rejects temperature, top_p and top_k even at their defaults.
        out = {"model": p["model"], "stream": p.get("stream") is True, "max_tokens": maximum,
               "thinking": {"display": "summarized", **thinking}, "messages": history}
        if system:
            out["system"] = system
        output = dict(p.get("output_config", {}))
        if "reasoning_effort" in p:
            if "effort" in output and output["effort"] != p["reasoning_effort"]:
                raise UnsupportedRequest("effort_conflict")
            output["effort"] = p["reasoning_effort"]
        if output:
            if output.get("effort", "medium") not in ("low", "medium", "high", "xhigh", "max"):
                raise UnsupportedRequest("effort")
            out["output_config"] = output
        stop = p.get("stop_sequences", p.get("stop"))
        if stop:
            out["stop_sequences"] = [stop] if isinstance(stop, str) else stop
        _tools(p, out)
        return _cache(out, p)
    except UnsupportedRequest:
        raise
    except (KeyError, TypeError, ValueError, AttributeError):
        raise UnsupportedRequest("malformed") from None
