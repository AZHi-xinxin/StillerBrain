"""Value-free evidence about the final provider request, never provider receipt.

Only examine JSON carriers; no prompt instructions are interpreted. This module
does not change the request, retain its content, or perform I/O.
"""
from __future__ import annotations

import json
from typing import Mapping


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for part in value:
            if (not isinstance(part, dict) or part.get("type") not in {"text", "input_text"}
                    or not isinstance(part.get("text"), str)):
                raise ValueError("unsupported_system_content")
            parts.append(part["text"])
        return "\n".join(parts)
    raise ValueError("unsupported_system_content")


def observe_stable_context(content: bytes, expected_stable: Mapping | list | None, api_mode: str, *, on_payload=None) -> dict:
    expected_prefix = expected_stable if isinstance(expected_stable, list) else None
    expected = expected_stable.get("content") if isinstance(expected_stable, Mapping) else None
    expected = expected if isinstance(expected, str) and expected else None
    result = {"outbound_context_checked": False,
              "outbound_stable_expected": bool(expected_prefix) if expected_prefix is not None else expected is not None,
              "outbound_stable_preserved": None,
              "outbound_system_message_count": None,
              "outbound_wire_bytes": len(content) if isinstance(content, bytes) else 0}
    try:
        payload = json.loads(content)
        if not isinstance(payload, dict):
            return result
        if api_mode in ("chat_completions", "anthropic_messages"):
            messages = payload.get("messages")
        elif api_mode == "responses":
            messages = payload.get("input")
        else:
            return result
        if not isinstance(messages, list):
            return result
        if on_payload is not None:
            try:
                on_payload(payload)
            except Exception:
                pass  # A secondary observation must not suppress stable-context evidence.
        texts = []
        if api_mode == "anthropic_messages" and payload.get("system") is not None:
            system = payload["system"]
            if isinstance(system, list):
                texts.extend(_text([block]) for block in system)
            else:
                texts.append(_text(system))
        for message in messages:
            if not isinstance(message, dict):
                return result
            if message.get("role") in {"system", "developer"}:
                texts.append(_text(message.get("content")))
        if api_mode == "responses" and payload.get("instructions") is not None:
            texts.append(_text(payload["instructions"]))
        result.update(outbound_context_checked=True,
                      outbound_stable_preserved=(messages[:len(expected_prefix)] == expected_prefix
                          if expected_prefix and api_mode == "chat_completions" else
                          False if expected_prefix else any(expected in text for text in texts) if expected else None),
                      outbound_system_message_count=len(texts))
    except Exception:
        # Diagnostics must never reject a valid conversation or log exceptions
        # which could contain request text. An unsupported shape remains unknown.
        pass
    return result
