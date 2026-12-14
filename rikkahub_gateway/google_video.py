"""Single native generateContent call for a selected, current Gemini MP4."""
from __future__ import annotations

import base64
import json
import re

import httpx

from .google_stream import google_chat_payload
from .google_video_response import GoogleVideoError, convert_google_video_response
from .native_video import NativeVideo
from .routes import _unique_pairs


# Budget the *whole* encoded request, including tools, memory and history.
INLINE_REQUEST_BYTES = 20_000_000
_FUNCTION = re.compile(r"[a-zA-Z0-9_.:-]{1,128}")
_IMAGE = re.compile(r"data:(image/(?:png|jpeg|webp|heic|heif));base64,([a-zA-Z0-9+/]+=*)")


def _require(ok):
    if not ok:
        raise GoogleVideoError("google_video_request_invalid", 400)


def _object(value):
    _require(isinstance(value, dict))
    return value


def _parts(content):
    if content is None or content == "":
        return []
    if isinstance(content, str):
        return [{"text": content}]
    _require(isinstance(content, list))
    result = []
    for item in content:
        kind = _object(item).get("type")
        if kind == "text":
            text = item["text"]
            _require(isinstance(text, str))
            if text:
                result.append({"text": text})
        else:
            _require(kind == "image_url")
            match = _IMAGE.fullmatch(_object(item["image_url"])["url"])
            _require(match)
            result.append({"inlineData": {"mimeType": match[1], "data": match[2]}})
    return result


def _call(call, pending):
    function = _object(call["function"])
    name, uid = function["name"], call["id"]
    _require(call.get("type") == "function" and _FUNCTION.fullmatch(name)
             and isinstance(uid, str) and uid and uid not in pending)
    pending[uid] = name
    args = json.loads(function["arguments"], object_pairs_hook=_unique_pairs)
    part = {"functionCall": {"id": uid, "name": name, "args": _object(args)}}
    extra = _object(call.get("extra_content", {}))
    signature = _object(extra.get("google", {})).get("thought_signature")
    if signature is not None:
        _require(isinstance(signature, str) and signature)
        part["thoughtSignature"] = signature
    return part


def _conversation(payload, data):
    # Mark the original user before Google's existing image attribution can
    # append a synthetic carrier. Only whitelisted native fields leave here.
    messages = [dict(m, _video_target=False) for m in payload["messages"]]
    target = next((m for m in reversed(messages) if m["role"] == "user"), None)
    _require(target is not None)
    target["_video_target"] = True
    projected = google_chat_payload({"messages": messages})
    contents, systems, pending = [], [], {}
    for message in projected["messages"]:
        role = message["role"]
        parts = _parts(message.get("content"))
        if role in ("system", "developer"):
            _require(all("text" in part for part in parts))
            systems.extend(parts)
            continue
        if role == "tool":
            uid = message["tool_call_id"]
            name = pending.pop(uid)
            _require(all("text" in part for part in parts))
            result = {"result": "\n".join(part["text"] for part in parts)}
            response = {"functionResponse": {"id": uid, "name": name, "response": result}}
            if contents and "functionResponse" in contents[-1]["parts"][-1]:
                contents[-1]["parts"].append(response)
            else:
                contents.append({"role": "user", "parts": [response]})
            continue
        _require(not pending and role in ("user", "assistant"))
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                parts.append(_call(_object(call), pending))
        elif message.get("_video_target"):
            parts.insert(0, {"inlineData": {"mimeType": "video/mp4", "data": data}, "mediaProcessing": "STATIC"})
        if parts:
            contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})
    _require(contents and not pending)
    body = {"contents": contents}
    if systems:
        body["systemInstruction"] = {"parts": systems}
    return body


def _tools(payload, body):
    declarations, names = [], {}
    _require(not payload.get("functions") and not payload.get("function_call"))
    for tool in payload.get("tools") or []:
        _require(_object(tool).get("type") == "function")
        fn = _object(tool["function"])
        name = fn["name"]
        _require(_FUNCTION.fullmatch(name) and name not in names)
        names[name] = name
        decl = {"name": name, "description": fn.get("description") or name}
        if "parameters" in fn:
            decl["parametersJsonSchema"] = _object(fn["parameters"])
        declarations.append(decl)
    choice = payload.get("tool_choice", "auto")
    if not declarations:
        _require(choice in ("auto", "none"))
        return names
    body["tools"] = [{"functionDeclarations": declarations}]
    if isinstance(choice, dict):
        name = choice["function"]["name"]
        _require(choice.get("type") == "function" and name in names)
        config = {"mode": "ANY", "allowedFunctionNames": [name]}
        names = {name: name}
    else:
        config = {"mode": {"auto": "AUTO", "none": "NONE", "required": "ANY"}[choice]}
        if choice == "none":
            names = {}
    body["toolConfig"] = {"functionCallingConfig": config}
    return names


def _generation(payload):
    _require(payload.get("n", 1) == 1)
    config = {"candidateCount": 1}
    for key, native in (("temperature", "temperature"), ("top_p", "topP"), ("top_k", "topK"),
                        ("max_tokens", "maxOutputTokens"), ("max_completion_tokens", "maxOutputTokens"),
                        ("frequency_penalty", "frequencyPenalty"), ("presence_penalty", "presencePenalty"),
                        ("seed", "seed")):
        if payload.get(key) is not None:
            config[native] = payload[key]
    if stop := payload.get("stop"):
        config["stopSequences"] = [stop] if isinstance(stop, str) else stop
    if fmt := payload.get("response_format"):
        _require(fmt["type"] in ("text", "json_object", "json_schema"))
        if fmt["type"] != "text":
            config["responseMimeType"] = "application/json"
        if fmt["type"] == "json_schema":
            config["responseJsonSchema"] = _object(fmt["json_schema"]["schema"])
    extra = _object(payload.get("extra_body", {}))
    google = _object(extra.get("google", {}))
    _require(set(google) <= {"thinking_config", "thinkingConfig"})
    _require(len(google) <= 1)
    thinking = _object(google.get("thinking_config", google.get("thinkingConfig", {})))
    translated = {}
    for key, value in thinking.items():
        name = {"include_thoughts": "includeThoughts", "thinking_level": "thinkingLevel"}.get(key, key)
        _require(name in ("includeThoughts", "thinkingLevel") and name not in translated)
        translated[name] = value
    if "reasoning_effort" in payload:
        _require("thinkingLevel" not in translated)
        level = payload["reasoning_effort"]
        translated["thinkingLevel"] = "low" if level == "minimal" else level
    if "thinkingLevel" in translated:
        level = translated["thinkingLevel"]
        _require(isinstance(level, str) and level.upper() in ("LOW", "MEDIUM", "HIGH"))
        translated["thinkingLevel"] = level.upper()
    translated.setdefault("includeThoughts", True)
    _require(isinstance(translated["includeThoughts"], bool))
    config["thinkingConfig"] = translated
    return config


def run_google_video_turn(payload: dict, video: NativeVideo, send) -> httpx.Response:
    data = base64.b64encode(video.data).decode("ascii")
    try:
        body = _conversation(payload, data)
        names = _tools(payload, body)
        body["generationConfig"] = _generation(payload)
        wire = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    except GoogleVideoError:
        raise
    except (KeyError, TypeError, ValueError, RecursionError, httpx.RemoteProtocolError):
        raise GoogleVideoError("google_video_request_invalid", 400) from None
    if len(wire) > INLINE_REQUEST_BYTES:
        raise GoogleVideoError("google_video_request_too_large", 413)
    return convert_google_video_response(send(wire), model=payload["model"], streaming=payload.get("stream") is True,
                                         names=names, media_prefix=data[:96])
