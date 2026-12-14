"""Translate buffered Gemini generateContent video results to the ST Chat contract."""
from __future__ import annotations

import json
import re
import time
import uuid

import httpx

from .responses_adapter import MAX_EVENT_BYTES, encode
from .routes import _unique_pairs


class GoogleVideoError(ValueError):
    def __init__(self, code: str, status: int = 502):
        super().__init__(code)
        self.code, self.status = code, status


def _check(condition, code="video_protocol_invalid"):
    if not condition:
        raise GoogleVideoError(code)


def _check_media(value, prefix):
    # Check decoded JSON (including opaque fields and tool arguments), and check
    # the assembled message again in case adjacent parts split the original.
    wire = encode(value).decode().replace(r"\/", "/")
    if ((prefix and prefix in wire) or re.search(r'data:\s*(?:video|audio|image)/', wire, re.I)
            or '"inlineData":' in wire or '"inline_data":' in wire):
        raise GoogleVideoError("video_media_echo")


def _usage(meta):
    _check(isinstance(meta, dict))

    def count(key):
        value = meta.get(key, 0)
        _check(type(value) is int and value >= 0)
        return value

    prompt = count("promptTokenCount")
    thoughts = count("thoughtsTokenCount")
    tokens = {}
    details = meta.get("promptTokensDetails", [])
    _check(isinstance(details, list))
    for item in details:
        modality, n = item["modality"], item["tokenCount"]
        _check(isinstance(modality, str) and type(n) is int and n >= 0)
        tokens[modality] = tokens.get(modality, 0) + n
    # Some endpoints omit or incompletely break down input modalities.
    if tokens.get("VIDEO") == 0 or (prompt and tokens == {"TEXT": prompt}):
        raise GoogleVideoError("google_video_not_read")
    usage = {}
    if "promptTokenCount" in meta:
        usage["prompt_tokens"] = prompt + count("toolUsePromptTokenCount")
    if "candidatesTokenCount" in meta:
        usage["completion_tokens"] = count("candidatesTokenCount") + thoughts
    if "totalTokenCount" in meta:
        usage["total_tokens"] = count("totalTokenCount")
    elif "prompt_tokens" in usage and "completion_tokens" in usage:
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    inputs = {k.lower() + "_tokens": tokens[k] for k in ("VIDEO", "AUDIO") if k in tokens}
    if "cachedContentTokenCount" in meta:
        inputs["cached_tokens"] = count("cachedContentTokenCount")
    if inputs:
        usage["prompt_tokens_details"] = inputs
    if "thoughtsTokenCount" in meta:
        usage["completion_tokens_details"] = {"reasoning_tokens": thoughts}
    return usage


def _message(body, names):
    _check(not body.get("promptFeedback", {}).get("blockReason"), "google_video_no_output")
    candidates = body.get("candidates", [])
    _check(isinstance(candidates, list))
    _check(candidates, "google_video_no_output")
    _check(len(candidates) == 1)
    candidate = candidates[0]
    finish = candidate["finishReason"]
    if finish in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"):
        raise GoogleVideoError("google_video_no_output")
    _check(finish in ("STOP", "MAX_TOKENS"))
    content = candidate.get("content", {})
    _check(content.get("role", "model") == "model")
    parts = content.get("parts", [])
    _check(isinstance(parts, list))
    answer, summary, calls, ids = [], [], [], set()
    for part in parts:
        _check(isinstance(part, dict) and type(part.get("thought", False)) is bool)
        _check(("text" in part) != ("functionCall" in part))
        if "text" in part:
            _check(isinstance(part["text"], str))
            (summary if part.get("thought") else answer).append(part["text"])
            continue
        _check(finish == "STOP" and not part.get("thought"))
        fc = part["functionCall"]
        name, args = fc["name"], fc.get("args", {})
        _check(name in names and isinstance(args, dict) and not fc.get("willContinue")
               and "partialArgs" not in fc)
        cid = fc["id"] if "id" in fc else f"function-call-{uuid.uuid4()}"
        _check(isinstance(cid, str) and cid.strip() and cid.strip() == cid and cid not in ids)
        ids.add(cid)
        call = {"type": "function", "id": cid,
                "function": {"name": names[name], "arguments": encode(args).decode()}}
        # Gemini signs the first call in a parallel batch. Preserve the exact
        # association expected by Chat Completions on the next tool step.
        if "thoughtSignature" in part:
            signature = part["thoughtSignature"]
            _check(isinstance(signature, str) and signature.strip(), "google_video_signature_missing")
            call["extra_content"] = {"google": {"thought_signature": signature}}
        elif not calls:
            raise GoogleVideoError("google_video_signature_missing")
        calls.append(call)
    message = {"role": "assistant", "content": "".join(answer)}
    _check(message["content"].strip() or calls, "google_video_no_output")
    if summary:
        message["reasoning_content"] = "".join(summary)
    if calls:
        message["tool_calls"] = calls
    return message, "tool_calls" if calls else "length" if finish == "MAX_TOKENS" else "stop"


def _stream(base, message, finish, usage):
    def event(delta, reason=None):
        chunk = {**base, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        if reason and usage:
            chunk["usage"] = usage
        # Escape Unicode line separators as well as CR/LF for line-based clients.
        encoded = json.dumps(chunk, separators=(",", ":"), allow_nan=False).encode("ascii")
        return b"data: " + encoded + b"\n\n"

    yield event({"role": "assistant"})
    for field in ("reasoning_content", "content"):
        if message.get(field):
            yield event({field: message[field]})
    if "tool_calls" in message:
        yield event({"tool_calls": [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]})
    yield event({}, finish)
    yield b"data: [DONE]\n\n"


def convert_google_video_response(response: httpx.Response, *, model: str, streaming: bool,
                                  names: dict[str, str], media_prefix: str) -> httpx.Response:
    """Validate the complete candidate before releasing any text or function calls."""
    if not response.is_success:
        status = response.status_code
        raise GoogleVideoError("video_upstream_error", status if 400 <= status < 600 else 502)
    try:
        _check(response.content.strip(), "google_video_no_output")
        _check(len(response.content) <= MAX_EVENT_BYTES)
        body = json.loads(response.content, object_pairs_hook=_unique_pairs)
        _check(isinstance(body, dict) and "error" not in body)
        _check_media(body, media_prefix)
        message, finish = _message(body, names)
        _check_media(message, media_prefix)
        usage = _usage(body.get("usageMetadata", {}))
        rid = body.get("responseId") or "chatcmpl-" + uuid.uuid4().hex
        _check(isinstance(rid, str))
        base = {"id": rid, "created": int(time.time()), "model": model}
        if streaming:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=b"".join(_stream(base, message, finish, usage)))
        result = {**base, "object": "chat.completion",
                  "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        if usage:
            result["usage"] = usage
        return httpx.Response(200, json=result)
    except GoogleVideoError:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError, OverflowError):
        raise GoogleVideoError("video_protocol_invalid") from None
