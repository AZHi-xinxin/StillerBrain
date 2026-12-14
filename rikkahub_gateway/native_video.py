"""Detach request-local video from Chat messages before memory and tool processing."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from collections.abc import Collection
from dataclasses import dataclass, field

from .routes import (AUXILIARY_SUFFIX, MAX_PUBLIC_MODEL_CHARS, MAX_ROUTES_BYTES,
                     GatewayRoute, _unique_pairs, valid_model_label)


MAX_VIDEO_BYTES = 14 * 1024 * 1024
MAX_VIDEO_DURATION_MS = 60_000
MAX_VIDEO_PIXELS = 1920 * 1080
_ROUTES_ENV = "STBRAIN_ASTRA_VIDEO_ROUTES_JSON"
_TARGETS = {
    "openai": ("https://api.openai.com/v1", "gpt-6.3-astra"),
    "zenmux": ("https://zenmux.ai/api/v1", "openai/gpt-6.3-astra"),
    "zenmux_tools": ("https://zenmux.ai/api/v1", "openai/gpt-6.3-astra"),
}
_GEMINI_ROUTES_ENV = "STBRAIN_GEMINI_VIDEO_ROUTES_JSON"
_GEMINI_BASES = frozenset(
    f"https://generativelanguage.googleapis.com{port}/v1beta/openai{suffix}"
    for port in ("", ":443") for suffix in ("", "/")
)
_GEMINI_MODELS = frozenset({"gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon"})


class NativeVideoError(ValueError):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _reader_available() -> bool:
    try:
        from .video_reader import available
        return available()
    except (ImportError, OSError):
        return False


def _configured_target(env_name: str, public_model: str, targets: Collection[str]) -> str | None:
    raw = os.environ.get(env_name)
    if not raw:
        return None
    try:
        if len(raw.encode("utf-8")) > MAX_ROUTES_BYTES:
            return None
        aliases = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(aliases, dict) or any(
            not valid_model_label(alias, MAX_PUBLIC_MODEL_CHARS)
            or alias.endswith(AUXILIARY_SUFFIX)
            or not isinstance(target, str) or target not in targets
            for alias, target in aliases.items()
        ):
            return None
    except (ValueError, RecursionError):
        return None
    return aliases.get(public_model)


def video_transport(route: GatewayRoute) -> str | None:
    """A model alias opts in to one exact provider, endpoint and upstream model."""
    if route.managed or route.opencode_go_session or route.api_mode not in ("chat_completions", "responses"):
        return None
    if route.upstream_base_url in _GEMINI_BASES:
        model = _configured_target(_GEMINI_ROUTES_ENV, route.public_model, _GEMINI_MODELS)
        if route.api_mode != "chat_completions" or model is None or model != route.upstream_model:
            return None
        return "google" if _reader_available() else None
    provider = _configured_target(_ROUTES_ENV, route.public_model, _TARGETS)
    target = _TARGETS.get(provider)
    if target != (route.upstream_base_url.removesuffix("/"), route.upstream_model) or not _reader_available():
        return None
    return provider


def video_capability(route: GatewayRoute) -> dict | None:
    transport = video_transport(route)
    if transport is None:
        return None
    return {
        **({"transport": "st_function"} if transport == "zenmux_tools" else {}),
        "contract": "st-video/1",
        "mode": "google_inline_video" if transport == "google" else "responses_video_read",
        "mime_types": ["video/mp4"],
        "max_bytes": MAX_VIDEO_BYTES, "max_duration_ms": MAX_VIDEO_DURATION_MS,
        "max_pixels": MAX_VIDEO_PIXELS, "max_per_turn": 1, "audio": True,
    }


@dataclass(frozen=True)
class NativeVideo:
    data: bytes = field(repr=False)
    digest: str = field(repr=False)


def _parse(part: dict) -> NativeVideo:
    clip = part.get("st_video")
    if (set(part) != {"type", "st_video"} or part["type"] != "st_video"
            or not isinstance(clip, dict) or set(clip) != {"mime_type", "data"}
            or clip["mime_type"] != "video/mp4"):
        raise NativeVideoError("invalid_input_video")
    data = clip["data"]
    if not isinstance(data, str) or not data:
        raise NativeVideoError("invalid_input_video")
    if len(data) > 4 * ((MAX_VIDEO_BYTES + 2) // 3):
        raise NativeVideoError("input_video_too_large", 413)
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise NativeVideoError("invalid_input_video") from None
    if len(raw) > MAX_VIDEO_BYTES:
        raise NativeVideoError("input_video_too_large", 413)
    # validate=True still accepts excess padding and nonzero unused bits.
    tail = raw[-(len(raw) % 3 or 3):]
    if len(data) != 4 * ((len(raw) + 2) // 3) or base64.b64encode(tail).decode("ascii") != data[-4:]:
        raise NativeVideoError("invalid_input_video")
    return NativeVideo(data=raw, digest=hashlib.sha256(raw).hexdigest())


def _contains(value, marker: str) -> bool:
    """Inspect structured JSON fields, leaving ordinary message text untouched."""
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if marker in item or item.get("type") == marker:
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def reject_video_envelope(payload: dict) -> None:
    """Only messages are eligible for st_video projection, never custom request fields."""
    if _contains({k: v for k, v in payload.items() if k != "messages"}, "st_video"):
        raise NativeVideoError("invalid_input_video")


def project_input_video(messages, *, route: GatewayRoute, human_chat: bool) -> NativeVideo | None:
    """Validate all placements, then remove the single current human video in place."""
    if not _contains(messages, "st_video"):
        return None
    if not human_chat or video_capability(route) is None:
        raise NativeVideoError("input_video_unsupported_route")
    latest = next((m for m in reversed(messages) if m.get("role") == "user"), None)
    last_role = next((m["role"] for m in reversed(messages)
                      if m.get("role") not in ("system", "developer")), None)
    if latest is None or last_role not in ("user", "tool", "function"):
        raise NativeVideoError("input_video_not_current")
    for message in messages:
        if message is not latest and _contains(message, "st_video"):
            raise NativeVideoError("input_video_not_current")
    if _contains(messages, "input_audio"):
        raise NativeVideoError("input_video_audio_conflict")
    content = latest.get("content")
    if not isinstance(content, list) or _contains({k: v for k, v in latest.items() if k != "content"}, "st_video"):
        raise NativeVideoError("invalid_input_video")
    video_part = None
    kept = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "st_video":
            if video_part is not None:
                raise NativeVideoError("multiple_input_video_parts")
            video_part = part
        elif _contains(part, "st_video"):
            raise NativeVideoError("invalid_input_video")
        else:
            kept.append(part)
    if video_part is None:
        raise NativeVideoError("invalid_input_video")
    if not any(isinstance(p, dict) and p.get("type") == "text"
               and isinstance(p.get("text"), str) and p["text"].strip() for p in kept):
        raise NativeVideoError("input_video_text_required")
    clip = _parse(video_part)
    latest["content"] = kept[0]["text"] if len(kept) == 1 and set(kept[0]) == {"type", "text"} else kept
    return clip
