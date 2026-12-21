"""Request-local Chat Completions input audio. ST memory and tool lineage use the text projection."""
from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass, field

from .cache_layout import CarbonHostData
from .google_stream import is_google_chat_route
from .routes import AudioRoutes

MAX_AUDIO_BYTES = 6 * 1024 * 1024 // 5
MAX_BASE64_BYTES = 4 * ((MAX_AUDIO_BYTES + 2) // 3)
AUDIO_MODELS = frozenset({"gemini-4-argon", "gemini-4-carbon", "gemini-3.8-flash"})


class NativeAudioError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def is_zenmux_astra(route):
    return (not route.managed and route.public_model == "zenmux-astra"
            and route.upstream_model == "openai/gpt-6.3-astra"
            and route.upstream_base_url.rstrip("/") == "https://zenmux.ai/api/v1")


def supports_native_audio(route, audio_routes: AudioRoutes = ()):
    if route.api_mode != "chat_completions":
        return False
    if is_zenmux_astra(route) or (is_google_chat_route(route) and route.upstream_model in AUDIO_MODELS):
        return True
    return any(alias == route.public_model and model == route.upstream_model
               and base.rstrip("/") == route.upstream_base_url.rstrip("/")
               for alias, base, model in audio_routes)


@dataclass(frozen=True)
class NativeAudio:
    data: str = field(repr=False)
    format: str
    part_index: int
    digest: str = field(repr=False)

    @classmethod
    def parse(cls, part, index):
        clip = part.get("input_audio")
        if (set(part) != {"type", "input_audio"} or part["type"] != "input_audio"
                or not isinstance(clip, dict) or set(clip) != {"data", "format"}):
            raise NativeAudioError("invalid_input_audio")
        fmt, data = clip["format"], clip["data"]
        if fmt not in ("mp3", "wav") or not isinstance(data, str) or not data:
            raise NativeAudioError("invalid_input_audio")
        if len(data) > MAX_BASE64_BYTES:
            raise NativeAudioError("input_audio_too_large", 413)
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise NativeAudioError("invalid_input_audio") from None
        if len(raw) > MAX_AUDIO_BYTES:
            raise NativeAudioError("input_audio_too_large", 413)
        if fmt == "wav":
            valid = len(raw) >= 12 and raw.startswith(b"RIFF") and raw[8:12] == b"WAVE"
        else:
            valid = ((len(raw) >= 10 and raw.startswith(b"ID3"))
                     or (len(raw) >= 4 and raw[0] == 0xFF and raw[1] & 0xE6 == 0xE2
                         and raw[1] & 0x18 != 0x08))
        if not valid:
            raise NativeAudioError("invalid_input_audio")
        signature = hashlib.sha256(f"{fmt}/{index}/".encode("ascii"))
        signature.update(raw)
        return cls(data, fmt, index, signature.hexdigest())

    def attach(self, payload):
        messages = list(payload["messages"])
        index = next(i for i in range(len(messages) - 1, -1, -1)
                     if messages[i]["role"] == "user" and not isinstance(messages[i], CarbonHostData))
        content = messages[index]["content"]
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
        parts.insert(self.part_index, {"type": "input_audio", "input_audio": {"format": self.format, "data": self.data}})
        messages[index] = {**messages[index], "content": parts}
        return {**payload, "messages": messages}


def project_input_audio(messages, *, route, human_chat, audio_routes: AudioRoutes = ()):
    """Detach the latest human clip; strip audio from history and other roles."""
    latest = next((i for i in range(len(messages) - 1, -1, -1)
                   if messages[i]["role"] == "user"), None)
    last_role = next((m["role"] for m in reversed(messages) if m["role"] not in ("system", "developer")), None)
    audio = None
    for index, message in enumerate(messages):
        parts = message.get("content")
        # OpenAI also returns synthesized assistant speech in message.audio.
        generated = message.get("audio")
        if message["role"] == "assistant" and isinstance(generated, dict) and "data" in generated:
            del message["audio"]
            if not parts and isinstance(generated.get("transcript"), str):
                parts = message["content"] = generated["transcript"]
        if isinstance(parts, dict) and (parts.get("type") == "input_audio" or "input_audio" in parts):
            raise NativeAudioError("invalid_input_audio")
        if not isinstance(parts, list):
            continue
        kept = []
        for part_index, part in enumerate(parts):
            if isinstance(part, dict) and part.get("type") == "output_audio":
                transcript = part.get("transcript")
                if isinstance(transcript, str) and transcript:
                    kept.append({"type": "text", "text": transcript})
                continue
            if not isinstance(part, dict) or (part.get("type") != "input_audio" and "input_audio" not in part):
                kept.append(part)
                continue
            if index == latest and last_role in ("user", "tool", "function"):
                if not human_chat or not supports_native_audio(route, audio_routes):
                    raise NativeAudioError("input_audio_unsupported_route")
                if audio is not None:
                    raise NativeAudioError("multiple_input_audio_parts")
                audio = NativeAudio.parse(part, part_index)
        if kept == parts:
            continue
        if audio is not None and index == latest and not any(
                isinstance(p, dict) and p.get("type") == "text"
                and isinstance(p.get("text"), str) and p["text"].strip() for p in kept):
            raise NativeAudioError("input_audio_text_required")
        if len(kept) == 1 and isinstance(kept[0], dict) and set(kept[0]) == {"type", "text"}:
            text = kept[0]["text"]
            if isinstance(text, str):
                message["content"] = text
                continue
        message["content"] = kept or ""
    return audio
