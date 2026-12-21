"""Compare consecutive outgoing provider payloads, independently of billing.

Only bounded counters and fixed labels leave this module. In-memory references
are scoped to a route and thread and contain binary fingerprints, never a body.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

PROVIDER_MODELS = frozenset({
    "deepseek-v4-flash-vision-exp", "deepseek-v4-flash", "deepseek-v4-pro",
    "gpt-6-astra", "gpt-6.3-astra", "gpt-5.6-sol", "openai/gpt-6.3-astra", "openai/gpt-5.6-sol",
    "anthropic/claude-opus-4.6", "anthropic/claude-opus-5.5", "claude-opus-5-5",
})
_SOURCES = frozenset(("human", "sentinel", "geofence", "body_drive", "event", "voice", "hidden_decision"))
_ROLES = frozenset(("system", "developer", "user", "assistant", "tool", "function"))
_MAX_MESSAGES = 2048
_MAX_WIRE = 4 * 1024 * 1024
_MAX_ROUTES = 16
_MAX_AGE = 1800


def client_markers(headers):
    """Optional diagnostic hints from a normalized HTTP header view."""
    source = headers.get("x-orbis-wake-source", "")
    step = headers.get("x-orbis-step-index", "")
    return {
        "wake_source": source if source in _SOURCES else None,
        "step_index": int(step) if re.fullmatch(r"[0-9]{1,4}", step) else None,
    }


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _digest(data):
    return hashlib.blake2b(data, digest_size=16).digest()


def _kind(item, api_mode):
    """Fixed wire labels only. A marker describes shape, not provenance."""
    role = item.get("role")
    if api_mode == "responses" and role is None:
        kind = item.get("type")
        if kind == "function_call":
            return "assistant"
        if kind == "function_call_output":
            return "tool"
    if role == "user" and item.get("name") == "st_provider_host_data_v1":
        parts = item.get("content")
        if isinstance(parts, list) and parts and all(
            isinstance(part, dict) and part.get("type") == "text"
            and isinstance(part.get("text"), str) and part["text"].startswith("ST_HOST_DATA_V3\n")
            for part in parts
        ):
            return "host_data"
    return role if isinstance(role, str) and role in _ROLES else "other"


@dataclass(frozen=True, repr=False)
class _Anchor:
    at: float
    turn: bytes | None
    system: bytes
    tools: bytes
    messages: tuple[bytes, ...]
    kinds: tuple[str, ...]
    total: int


class GooglePrefixWindow:
    def __init__(self):
        self._lock = threading.Lock()
        self._anchors = OrderedDict()

    def compare(self, thread_id, route, turn_id, payload, wire_bytes, *, api_mode="chat_completions"):
        """Count equal whole messages on the actual outbound chat wire.

        Partial matches within a message are deliberately excluded. Byte
        counts exclude the enclosing array, commas between messages and tools.
        """
        key = _digest(_encoded([thread_id, route.public_model, route.upstream_model, route.upstream_base_url,
                                api_mode, payload.get("model")]))
        messages = payload.get("input" if api_mode == "responses" else "messages")
        if wire_bytes > _MAX_WIRE or not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            with self._lock:
                self._anchors.pop(key, None)
            return {"compared": False, "skipped": True}
        turn = (_digest(turn_id.encode()) if turn_id and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", turn_id)
                else None)
        rules = [m for m in messages if m.get("role") in ("system", "developer")]
        system = _digest(_encoded([payload.get("system"), payload.get("instructions"), rules]))
        tools = _digest(_encoded({k: payload[k] for k in ("tools", "tool_choice", "functions", "function_call",
                                                         "parallel_tool_calls") if k in payload}))
        hashes, sizes = [], []
        for message in messages[:_MAX_MESSAGES]:
            data = _encoded(message)
            hashes.append(_digest(data))
            sizes.append(len(data))
        # One extra role covers append/shorten exactly at the digest limit.
        kinds = tuple(_kind(m, api_mode) for m in messages[:_MAX_MESSAGES + 1])
        with self._lock:
            now = time.monotonic()
            while self._anchors and now - next(iter(self._anchors.values())).at > _MAX_AGE:
                self._anchors.popitem(last=False)
            prior = self._anchors.pop(key, None)
            self._anchors[key] = _Anchor(now, turn, system, tools, tuple(hashes), kinds, len(messages))
            if len(self._anchors) > _MAX_ROUTES:
                self._anchors.popitem(last=False)
        result = {"compared": prior is not None, "skipped": False, "messages": len(messages)}
        if prior is None:
            return result
        same = 0
        for before, after in zip(prior.messages, hashes):
            if before != after:
                break
            same += 1
        limited = same == _MAX_MESSAGES and same < min(prior.total, len(messages))
        if limited:
            change = "unknown"
        else:
            old = prior.kinds[same] if same < prior.total else None
            new = kinds[same] if same < len(messages) else None
            result.update(previous_tail_messages=prior.total - same, tail_messages=len(messages) - same,
                          previous_first_role="user" if old == "host_data" else old)
            if old == "host_data" or new == "host_data":
                result["host_data_boundary"] = "both" if old == new else (
                    "previous" if old == "host_data" else "current")
            if old is None:
                change = "equal" if new is None else "append"
            elif new is None:
                change = "shorter"
            else:
                change = "user" if new == "host_data" else new
        result.update(
            previous_messages=prior.total, common_messages=same, common_message_bytes=sum(sizes[:same]),
            limited=limited, first_difference=change, system_changed=prior.system != system,
            tools_changed=prior.tools != tools, gap_ms=round((now - prior.at) * 1000),
            same_turn=(turn == prior.turn if turn and prior.turn else None),
        )
        return result
