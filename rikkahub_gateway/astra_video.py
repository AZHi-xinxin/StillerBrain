"""Request-local, stateless Responses client video reads for Astra."""
from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable

import httpx

from .native_video import NativeVideo
from .responses_adapter import (MAX_EVENT_BYTES, MAX_WIRE_BYTES, ResponsesAdapter,
                                ResponsesProtocolError, encode)
from .routes import _unique_pairs
from .video_reader import VideoReader, VideoReadError

VIDEO_ID = "video_1"
MAX_READ_ROUNDS = 6
MAX_VIDEO_CALLS = 12
MAX_MEDIA_BYTES = 32 * 1024 * 1024
_VIDEO_CALLS = ("video_read_call", "video_metadata_call")
_RETRY_HINTS = {
    "video_read_too_large": "Request a shorter interval, lower frame rate or smaller frames.",
    "video_decode_limit": "Request a shorter interval.",
    "video_audio_too_short": "Request at least 12.5 milliseconds of audio.",
    "video_no_audio": "This source has no audio. Request frames.",
}


class VideoProtocolError(ValueError):
    def __init__(self, code: str = "video_protocol_invalid", status: int = 502):
        super().__init__(code)
        self.code = code
        self.status = status


def _check(condition):
    if not condition:
        raise VideoProtocolError()


def _request(adapter: ResponsesAdapter) -> dict:
    body = adapter.request()
    body.update(stream=False, store=False, include=["reasoning.encrypted_content"])
    if body.get("tool_choice") == "none":
        # The host disabled external functions. The request-local video reader
        # remains the only tool available to the model.
        body.pop("tool_choice")
        body.pop("tools", None)
    body.setdefault("tools", []).append({"type": "video_read", "execution": "client"})
    user = next((item for item in reversed(body["input"]) if item.get("role") == "user"), None)
    _check(user is not None)
    parts = user["content"]
    if isinstance(parts, str):
        parts = [{"type": "input_text", "text": parts}]
    user["content"] = [{"type": "input_video_reference", "execution": "client",
                        "video_id": VIDEO_ID}, *parts]
    return body


def _add_usage(totals: dict, usage) -> None:
    if usage is None:
        return
    _check(isinstance(usage, dict))
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        default = usage.get("input_tokens", 0) + usage.get("output_tokens", 0) if key == "total_tokens" else 0
        value = usage.get(key, default)
        _check(type(value) is int and value >= 0)
        totals[key] = totals.get(key, 0) + value
    for key in ("input_tokens_details", "output_tokens_details"):
        details = usage.get(key) or {}
        _check(isinstance(details, dict))
        for name, value in details.items():
            if value is None or not re.fullmatch(r"[a-z_]{1,48}_tokens", name):
                continue
            _check(type(value) is int and value >= 0)
            group = totals.setdefault(key, {})
            group[name] = group.get(name, 0) + value


def _validate_output(response, seen: set[str], functions: set[str], fingerprints: set[str]) -> list[dict]:
    """Validate the entire batch before decoding media or recording any normal calls."""
    output = response["output"]
    _check(isinstance(output, list) and output)
    _check(isinstance(response.get("id", ""), str) and type(response.get("created_at", 0)) in (float, int))
    reads, visible, summaries = [], [], []
    ordinary = False
    for item in output:
        _check(isinstance(item, dict))
        kind = item.get("type")
        if kind == "message":
            _check(item.get("role", "assistant") == "assistant" and isinstance(item.get("content"), list))
            for part in item["content"]:
                _check(part.get("type") in ("output_text", "refusal"))
                visible.append(part["text"] if part["type"] == "output_text" else part["refusal"])
        elif kind == "reasoning":
            for part in item.get("summary", []):
                _check(part.get("type") == "summary_text" and isinstance(part.get("text"), str))
                summaries.append(part["text"])
        elif kind in _VIDEO_CALLS or kind == "function_call":
            call_id = item.get("call_id")
            _check(isinstance(call_id, str) and 0 < len(call_id) <= 256 and call_id.isprintable()
                   and not any(c.isspace() for c in call_id) and call_id not in seen)
            seen.add(call_id)
            _check(item.get("status", "completed") == "completed")
            if kind == "function_call":
                _check(item.get("name") in functions and isinstance(item.get("arguments"), str))
                ordinary = True
            else:
                _check(item.get("video_id") == VIDEO_ID and item.get("execution") == "client"
                       and item.get("file_id") is None)
                reads.append(item)
        else:
            raise VideoProtocolError()
    if ordinary and reads:
        # Only the host can execute a normal function. A partial replay would leave
        # an outstanding function call and could silently reorder side effects.
        raise VideoProtocolError("video_mixed_tool_calls")
    text = "".join(visible)
    _check(reads or ordinary or text.strip())
    # Check all returned fields, not just visible text: the adapter stores opaque
    # items for tool continuations. Adjacent text fragments may also form a URL.
    wire = (encode(response).decode() + text + "".join(summaries)).replace(r"\/", "/")
    if re.search(r"data:\s*(?:image|audio|video)/", wire, re.I) or any(s in wire for s in fingerprints):
        raise VideoProtocolError("video_media_echo")
    return reads


def _result(reader: VideoReader, call: dict, fingerprints: set[str]) -> tuple[dict, int, bool]:
    result = {"type": call["type"] + "_output", "execution": "client", "call_id": call["call_id"]}
    if call["type"] == "video_metadata_call":
        result["output"] = reader.metadata()
        return result, 0, False
    result["status"] = "completed"
    try:
        output = reader.read(call)
    except VideoReadError as exc:
        if exc.code not in _RETRY_HINTS:
            raise
        result["output"] = _RETRY_HINTS[exc.code]
        return result, 0, False
    frames = output.get("frames", [])
    urls = [frame["image_url"] for frame in frames]
    _check(all(url.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")) for url in urls))
    if "audio" in output:
        audio = output["audio"]["audio_url"]
        _check(audio.startswith(("data:audio/wav;base64,", "data:audio/m4a;base64,")))
        urls.append(audio)
    _check(urls)
    for url in urls:
        start = url.index(",") + 1
        _check(start < len(url))
        fingerprints.add(url[start:start + 96])
    result["output"] = output
    return result, sum(map(len, urls)), bool(frames)


def _chat(adapter: ResponsesAdapter, response: dict) -> httpx.Response:
    if not adapter.stream:
        return httpx.Response(200, json=adapter.completion(response))
    # Use the normal adapter's usage, summary, tool-name and finish handling.
    events = ({"type": "response.created", "response": {"id": response.get("id", "")}},
              {"type": "response.completed", "response": response})
    source = httpx.Response(200, content=b"".join(b"data: " + encode(e) + b"\n\n" for e in events))
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=b"".join(adapter.wrap(source).iter_bytes()))


def run_video_turn(adapter: ResponsesAdapter, video: NativeVideo,
                   send: Callable[[bytes], httpx.Response], *, reader: VideoReader | None = None) -> httpx.Response:
    """Resolve internal media requests and return only the final Chat response."""
    try:
        if reader is None:
            reader = VideoReader(video.data)
        body = _request(adapter)
        transcript = body["input"]
        seen = {x["call_id"] for x in transcript if "call_id" in x}
        functions = {t["name"] for t in body["tools"] if t["type"] == "function"}
        fingerprints = {base64.b64encode(video.data[:72]).decode("ascii")}
        usage = {}
        received_frames = False
        calls = media_bytes = 0
        for turn in range(MAX_READ_ROUNDS + 1):
            wire = encode(body)
            if len(wire) > MAX_WIRE_BYTES:
                raise VideoProtocolError("video_payload_too_large", 413)
            upstream = send(wire)
            try:
                if not upstream.is_success:
                    status = upstream.status_code
                    raise VideoProtocolError("video_upstream_error", status if 400 <= status < 600 else 502)
                _check(len(upstream.content) <= MAX_EVENT_BYTES)
                response = json.loads(upstream.content, object_pairs_hook=_unique_pairs)
            finally:
                upstream.close()
            _check(isinstance(response, dict) and response.get("status") == "completed"
                   and not response.get("error"))
            output = response["output"]
            reads = _validate_output(response, seen, functions, fingerprints)
            _add_usage(usage, response.get("usage"))
            if not reads:
                if not received_frames:
                    raise VideoProtocolError("video_frames_not_read")
                if usage:
                    response["usage"] = usage
                return _chat(adapter, response)
            calls += len(reads)
            if turn >= MAX_READ_ROUNDS or calls > MAX_VIDEO_CALLS:
                raise VideoProtocolError("video_read_limit")
            # Stateless replay includes every output item, including encrypted
            # reasoning and the original compression and interval parameters.
            transcript.extend(output)
            for call in reads:
                result, size, frames = _result(reader, call, fingerprints)
                media_bytes += size
                if media_bytes > MAX_MEDIA_BYTES:
                    raise VideoProtocolError("video_payload_too_large", 413)
                received_frames |= frames
                transcript.append(result)
    except VideoProtocolError:
        raise
    except VideoReadError as exc:
        if exc.code == "video_decoder_unavailable":
            raise VideoProtocolError("video_decoder_unavailable", 503) from None
        if exc.code == "input_video_too_large":
            raise VideoProtocolError("input_video_too_large", 413) from None
        if exc.code == "invalid_input_video":
            raise VideoProtocolError("invalid_input_video", 400) from None
        if exc.code == "invalid_video_read":
            raise VideoProtocolError() from None
        raise VideoProtocolError("video_decode_failed", 400) from None
    except (ResponsesProtocolError, KeyError, ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        raise VideoProtocolError() from None
