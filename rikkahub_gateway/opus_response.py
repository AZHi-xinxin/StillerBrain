"""Project native Opus Messages responses onto ST's Chat Completions wire.

Only the public thinking summary becomes reasoning_content. Signed blocks stay
inside the current tool turn. Tool calls are emitted only after message_stop.
"""
from __future__ import annotations

import json
import re

import httpx

from .responses_adapter import encode


_FINISH = {
    "end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls",
    "max_tokens": "length", "model_context_window_exceeded": "length",
    "refusal": "content_filter", "content_filter": "content_filter",
}
_BOUNDARY = re.compile(rb"\r?\n\r?\n|\r\r")
_VISIBLE = {"text": ("text", "content"), "thinking": ("thinking", "reasoning_content")}


def _require(valid, code="opus_invalid_response"):
    if not valid:
        raise httpx.RemoteProtocolError(code)


def _events(upstream):
    """Decode SSE independent of HTTP chunk boundaries, ignoring comments."""
    pending = bytearray()
    for chunk in upstream.iter_bytes():
        pending.extend(chunk)
        start = 0
        for boundary in _BOUNDARY.finditer(pending):
            raw = bytes(pending[start:boundary.start()])
            start = boundary.end()
            data = b"\n".join(line[5:].lstrip(b" ") for line in raw.splitlines()
                              if line.startswith(b"data:"))
            if data.strip():
                event = json.loads(data.decode("utf-8"))
                _require(isinstance(event, dict))
                if event.get("type") == "message_stop":
                    # Validate any data already received before releasing a tool
                    # batch, without blocking on an HTTP EOF after the terminal.
                    for line in pending[start:].splitlines():
                        if line.startswith(b"data:"):
                            _require(line[5:].strip() in (b"", b"[DONE]"), "opus_output_after_stop")
                yield event
        if start:
            del pending[:start]


def _merge_usage(totals, update):
    # message_delta reports cumulative counts. Some providers omit the
    # input/cache fields or reset them to zero in the last update.
    if not update:
        return
    for source, fields in (
        (update, ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
        (update.get("cache_creation") or {}, ("ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens")),
    ):
        for field in fields:
            n = source.get(field)
            if type(n) is int and n >= 0:
                totals[field] = max(totals.get(field, 0), n)


def _usage(totals):
    hour = totals.get("ephemeral_1h_input_tokens", 0)
    short = totals.get("ephemeral_5m_input_tokens", 0)
    read = totals.get("cache_read_input_tokens", 0)
    written = max(totals.get("cache_creation_input_tokens", 0), hour + short)
    prompt = totals.get("input_tokens", 0) + read + written
    completion = totals.get("output_tokens", 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": read, "cacheCreationInputTokens": written,
                                      "ephemeral_1h_input_tokens": hour, "ephemeral_5m_input_tokens": short}}


def _visible(block):
    kind = block["type"]
    if kind in _VISIBLE:
        field, key = _VISIBLE[kind]
        value = block.get(field, "")
        _require(isinstance(value, str))
        if value:
            return {key: value}
    else:
        _require(kind in ("tool_use", "redacted_thinking"), "opus_unknown_block")
    return {}


def _append(block, delta, arguments):
    kind = delta["type"]
    if kind == "input_json_delta":
        _require(block["type"] == "tool_use" and isinstance(delta["partial_json"], str))
        arguments.append(delta["partial_json"])
        return {}
    if kind == "signature_delta":
        _require(block["type"] == "thinking" and isinstance(delta["signature"], str))
        block["signature"] = (block.get("signature") or "") + delta["signature"]
        return {}
    field, key = _VISIBLE[block["type"]]
    _require(kind == field + "_delta" and isinstance(delta[field], str), "opus_invalid_delta")
    block[field] = block.get(field, "") + delta[field]
    return {key: delta[field]} if delta[field] else {}


def _tool_calls(blocks, finish, names, state):
    tools = [b for b in blocks if b["type"] == "tool_use"]
    # A length/refusal stop can leave a syntactically incomplete tool input.
    # Preserve the preceding text and finish reason without releasing any call.
    if finish != "tool_calls":
        _require(not tools or finish in ("length", "content_filter"), "opus_unexpected_tool")
        return []
    _require(tools, "opus_missing_tool")
    ids = set()
    calls = []
    for tool in tools:
        ident, name, args = tool["id"], tool["name"], tool["input"]
        _require(isinstance(ident, str) and ident and ident not in ids
                 and isinstance(name, str) and name and isinstance(args, dict), "opus_invalid_tool")
        ids.add(ident)
        calls.append({"id": ident, "type": "function", "function": {
            "name": names.get(name, name), "arguments": encode(args).decode()}})
    if state is not None:
        state.remember(blocks)
    return calls


class _Response:
    def __init__(self, upstream, streaming, state, names, model):
        self.upstream = upstream
        self.streaming = streaming
        self.state = state
        self.names = names
        self.model = model
        self.status_code = upstream.status_code
        self.extensions = upstream.extensions
        self.headers = httpx.Headers(upstream.headers)
        for key in ("content-length", "content-encoding", "transfer-encoding"):
            self.headers.pop(key, None)
        self.headers["content-type"] = ("text/event-stream" if streaming and self.status_code == 200
                                        else "application/json")

    @property
    def is_closed(self):
        return self.upstream.is_closed

    @property
    def num_bytes_downloaded(self):
        return self.upstream.num_bytes_downloaded

    @property
    def close(self):
        return self.upstream.close

    @close.setter
    def close(self, value):
        # Preserve the gateway's disconnect fence, including HTTPX EOF.
        self.upstream.close = value

    def iter_bytes(self):
        try:
            if not 200 <= self.status_code < 300:
                # An upstream validation message can echo the request body.
                yield encode({"error": {"type": "upstream_error", "code": "upstream_error",
                                        "message": "Claude 请求失败（HTTP %d）" % self.status_code}})
            elif self.streaming:
                yield from self._stream()
            else:
                raw = b"".join(self.upstream.iter_bytes())
                yield self._completion(json.loads(raw.decode("utf-8")))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            raise httpx.RemoteProtocolError("opus_invalid_response") from None

    def _completion(self, body):
        _require(not body.get("error") and body.get("role", "assistant") == "assistant"
                 and isinstance(body.get("id"), str) and body["id"])
        finish = _FINISH[body["stop_reason"]]
        blocks = body["content"]
        _require(isinstance(blocks, list))
        message = {"role": "assistant", "content": ""}
        for block in blocks:
            for key, value in _visible(block).items():
                message[key] = message.get(key, "") + value
        calls = _tool_calls(blocks, finish, self.names, self.state)
        if calls:
            message["tool_calls"] = calls
        result = {"id": body["id"], "object": "chat.completion", "model": self.model,
                  "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        totals = {}
        _merge_usage(totals, body.get("usage"))
        if totals:
            result["usage"] = _usage(totals)
        return encode(result)

    def _stream(self):
        message_id = None
        finish = None
        blocks = []
        arguments = {}
        opened = set()
        totals = {}

        def chunk(delta, reason=None):
            out = {"id": message_id, "object": "chat.completion.chunk", "model": self.model,
                   "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            if reason and totals:
                out["usage"] = _usage(totals)
            return b"data: " + encode(out) + b"\n\n"

        for event in _events(self.upstream):
            kind = event["type"]
            if kind == "ping":
                continue
            _require(kind != "error" and not event.get("error"), "opus_stream_error")
            if kind == "message_start":
                msg = event["message"]
                _require(message_id is None and not msg.get("content") and msg.get("role", "assistant") == "assistant")
                message_id = msg["id"]
                _require(isinstance(message_id, str) and message_id)
                _merge_usage(totals, msg.get("usage"))
                yield chunk({"role": "assistant"})
                continue
            _require(message_id is not None, "opus_missing_start")
            if kind == "message_delta":
                _require(not opened, "opus_incomplete_block")
                reason = event["delta"].get("stop_reason")
                if reason is not None:
                    _require(finish is None, "opus_duplicate_stop")
                    finish = _FINISH[reason]
                _merge_usage(totals, event.get("usage"))
            elif kind == "message_stop":
                _require(finish and not opened, "opus_incomplete_stop")
                if finish == "tool_calls":
                    for i, fragments in arguments.items():
                        raw = "".join(fragments)
                        if raw:
                            _require(not blocks[i].get("input"), "opus_duplicate_tool_input")
                            blocks[i]["input"] = json.loads(raw)
                calls = _tool_calls(blocks, finish, self.names, self.state)
                if calls:
                    yield chunk({"tool_calls": [dict(c, index=i) for i, c in enumerate(calls)]})
                yield chunk({}, finish)
                yield b"data: [DONE]\n\n"
                return
            elif kind in ("content_block_start", "content_block_delta", "content_block_stop"):
                i = event["index"]
                _require(finish is None and type(i) is int, "opus_invalid_block")
                if kind == "content_block_start":
                    _require(i == len(blocks), "opus_block_index")
                    block = event["content_block"]
                    blocks.append(block)
                    opened.add(i)
                    arguments[i] = []
                    delta = _visible(block)
                else:
                    _require(i in opened, "opus_closed_block")
                    if kind == "content_block_stop":
                        opened.remove(i)
                        continue
                    delta = _append(blocks[i], event["delta"], arguments[i])
                if delta:
                    yield chunk(delta)
            else:
                raise httpx.RemoteProtocolError("opus_unknown_event")
        raise httpx.RemoteProtocolError("opus_missing_terminal")


def wrap_response(response, *, streaming, state, names, model):
    return _Response(response, streaming, state, names, model)
