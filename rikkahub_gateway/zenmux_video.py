"""Per-turn Responses function transport for explicitly configured ZenMux video."""
from __future__ import annotations

from collections.abc import Callable
import json

import httpx

from .astra_video import VIDEO_ID, VideoProtocolError
from .responses_adapter import MAX_EVENT_BYTES, MAX_WIRE_BYTES, encode
from .routes import _unique_pairs


_BASE = "st_read_video"
_FIELDS = ("start_seconds", "end_seconds", "fps", "include_audio")
_REFERENCE = {"type": "input_video_reference", "execution": "client", "video_id": VIDEO_ID}


def _check(ok):
    if not ok:
        raise VideoProtocolError()


def _number(value):
    return type(value) in (float, int) and 0 <= value <= 1e9


def _tool(name):
    return {
        "type": "function", "name": name, "strict": True,
        "description": ("Read frames from the attached video in [start_seconds, end_seconds), "
                        "up to 64 frames per call. Choose fps and include_audio for the same interval. "
                        "The following tool media message contains timestamped frames and selected audio."),
        "parameters": {"type": "object", "additionalProperties": False, "required": list(_FIELDS),
                       "properties": {"start_seconds": {"type": "number"},
                                      "end_seconds": {"type": "number"},
                                      "fps": {"type": "number"},
                                      "include_audio": {"type": "boolean"}}},
    }


def _free_name(tools, transcript):
    used = {t["name"] for t in tools if t["type"] == "function"}
    used.update(t["name"] for t in transcript if t.get("type") == "function_call")
    name = _BASE
    n = 1
    while name in used:
        name = f"{_BASE}_{n}"
        n += 1
    return name


def _result(name, item, call):
    """Keep the function output text-only. Send media in the following user message."""
    out = item["output"]
    result = {"type": "function_call_output", "call_id": item["call_id"]}
    if isinstance(out, str):
        return [{**result, "output": out}]
    start, end = call["start_seconds"], call["end_seconds"]
    frames = out["frames"]
    _check(isinstance(frames, list) and frames)
    interval = f"{name} tool result [{start}, {end}) seconds"
    parts = [{"type": "input_text", "text": interval}]
    for frame in frames:
        t = frame["timestamp_seconds"]
        _check(_number(t) and start <= t < end and
               frame["image_url"].startswith(("data:image/jpeg;base64,", "data:image/png;base64,")))
        parts.extend([{"type": "input_text", "text": f"Frame at {t}s"},
                      {"type": "input_image", "image_url": frame["image_url"]}])
    if "audio" in out:
        track = out["audio"]
        _check("audio" in call["modalities"] and track["start_seconds"] == start
               and track["audio_url"].startswith("data:audio/wav;base64,"))
        parts.extend([{"type": "input_text", "text": f"Audio from {start}s to {end}s"},
                      {"type": "input_audio", "audio_url": track["audio_url"]}])
    summary = f"{interval}. {len(frames)} frames" + (" and audio" if "audio" in out else "") + " follow."
    return [{**result, "output": summary}, {"role": "user", "content": parts}]


class ZenMuxVideoBridge:
    """Translate one run_video_turn. The original sender owns the route and deadline."""

    def __init__(self, send: Callable[[bytes], httpx.Response], metadata: dict):
        _check(isinstance(metadata, dict))
        w, h = metadata.get("width"), metadata.get("height")
        duration, fps = metadata.get("duration_seconds"), metadata.get("source_fps")
        _check(type(w) is int and type(h) is int and 0 < w <= 4096 and 0 < h <= 4096
               and _number(duration) and duration > 0 and _number(fps) and fps > 0
               and type(metadata.get("has_audio")) is bool)
        self._send = send
        self._duration = duration
        self._has_audio = metadata["has_audio"]
        self._summary = (f"Attached video: {duration}s, {w}×{h}, {fps} fps, "
                         f"audio {'present' if self._has_audio else 'absent'}.")
        scale = min(1, 768 / max(w, h))
        self._size = {"width": max(1, round(w * scale)), "height": max(1, round(h * scale))}
        self._calls = {}
        self._name = None

    def _read(self, item):
        raw = item["arguments"]
        _check(isinstance(raw, str) and len(raw) <= 4096 and item.get("status", "completed") == "completed")
        args = json.loads(raw, object_pairs_hook=_unique_pairs)
        _check(isinstance(args, dict) and set(args) == set(_FIELDS))
        start, end, fps, audio = (args[key] for key in _FIELDS)
        _check(_number(start) and _number(end) and _number(fps) and 0 < fps <= 120
               and start < min(end, self._duration) and type(audio) is bool)
        # Keep provider fields visible to run_video_turn's whole-response media check.
        _check(not item.keys() & {"execution", "video_id", "file_id", "start_seconds", "end_seconds",
                                  "frames", "modalities"})
        return {**item, "type": "video_read_call", "execution": "client", "video_id": VIDEO_ID,
                "status": "completed", "start_seconds": start, "end_seconds": min(end, self._duration),
                "frames": {"fps": fps, "size": self._size},
                "modalities": ["frames", "audio"] if audio and self._has_audio else ["frames"]}

    def _request(self, raw):
        body = json.loads(raw, object_pairs_hook=_unique_pairs)
        tools, transcript = body["tools"], body["input"]
        _check(body["stream"] is False and body["store"] is False and "previous_response_id" not in body)
        _check([t for t in tools if t["type"] != "function"] == [{"type": "video_read", "execution": "client"}])
        name = _free_name(tools, transcript)
        if self._name is None:
            self._name = name
        _check(self._name == name)
        body["tools"] = [t if t["type"] == "function" else _tool(name) for t in tools]
        if not self._calls:
            body["tool_choice"] = {"type": "function", "name": name}
        inputs = []
        pending = {}
        completed = set()
        references = 0
        for item in transcript:
            kind = item.get("type")
            if kind == "video_read_call":
                cid = item["call_id"]
                _check(cid in self._calls and cid not in pending and cid not in completed)
                original = self._calls[cid]
                _check(item == self._read(original))
                pending[cid] = item
                inputs.append(original)
            elif kind == "video_read_call_output":
                cid = item["call_id"]
                _check(cid in pending and item["execution"] == "client" and item["status"] == "completed")
                inputs.extend(_result(name, item, pending.pop(cid)))
                completed.add(cid)
            else:
                _check(kind in (None, "function_call", "function_call_output", "reasoning", "message"))
                parts = item.get("content")
                if isinstance(parts, list):
                    for i, part in enumerate(parts):
                        if part.get("type") == "input_video_reference":
                            _check(item.get("role") == "user" and part == _REFERENCE)
                            references += 1
                            parts[i] = {"type": "input_text", "text": self._summary}
                inputs.append(item)
        _check(references == 1 and not pending and completed == self._calls.keys())
        body["input"] = inputs
        wire = encode(body)
        if len(wire) > MAX_WIRE_BYTES:
            raise VideoProtocolError("video_payload_too_large", 413)
        return wire

    def _response(self, response):
        if not response.is_success:
            return response
        try:
            raw = response.content
            _check(len(raw) <= MAX_EVENT_BYTES)
            obj = json.loads(raw, object_pairs_hook=_unique_pairs)
            output = obj["output"]
            _check(isinstance(output, list))
            changed = False
            for i, item in enumerate(output):
                kind = item["type"]
                _check(kind not in ("video_read_call", "video_metadata_call"))
                if kind == "function_call" and item["name"] == self._name:
                    cid = item["call_id"]
                    _check(isinstance(cid, str) and 0 < len(cid) <= 256 and cid not in self._calls)
                    output[i] = self._read(item)
                    self._calls[cid] = item
                    changed = True
            return httpx.Response(response.status_code, content=encode(obj) if changed else raw)
        finally:
            response.close()

    def __call__(self, body: bytes) -> httpx.Response:
        try:
            wire = self._request(body)
            return self._response(self._send(wire))
        except VideoProtocolError:
            raise
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError, OverflowError):
            raise VideoProtocolError() from None
