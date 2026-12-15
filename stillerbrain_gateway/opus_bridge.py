"""ZenMux Opus 5.5 native Messages transport behind the Chat Completions gateway."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field

import httpx

from .responses_adapter import MAX_WIRE_BYTES, encode, tool_name
from .zenmux_cache import has_client_cache_policy, is_zenmux_opus

MESSAGES_URL = "https://zenmux.ai/api/anthropic/v1/messages"


class UnsupportedRequest(ValueError):
    """The original Chat Completions transport should handle this request."""


def _canonical(obj):
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":"))


@dataclass
class OpusTurnState:
    """Store signed tool batches only inside their active gateway turn."""

    batches: dict = field(default_factory=dict, repr=False)
    original_transport: bool = False
    using_messages: bool = False
    bytes_used: int = 0

    def remember(self, blocks):
        ids = tuple(b["id"] for b in blocks if b["type"] == "tool_use")
        if not ids or self.original_transport:
            return
        if len(set(ids)) != len(ids) or ids in self.batches:
            raise httpx.RemoteProtocolError("opus_duplicate_tool_batch")
        size = len(encode(blocks))
        if size + self.bytes_used > MAX_WIRE_BYTES:
            raise httpx.RemoteProtocolError("opus_turn_state_too_large")
        self.batches[ids] = copy.deepcopy(blocks)
        self.bytes_used += size

    def split_batches(self, messages):
        """Undo Orbis grouping of adjacent tool-only steps on this turn's copy."""
        if len(self.batches) < 2:
            return messages
        by_first = {ids[0]: ids for ids in self.batches}
        result = []
        i = 0
        while i < len(messages):
            msg = messages[i]
            i += 1
            calls = msg.get("tool_calls") or []
            ids = tuple(c["id"] for c in calls)
            if (not ids or ids[0] not in by_first or ids in self.batches
                    or msg.get("role") != "assistant"):
                result.append(msg)
                continue
            receipts = messages[i:i + len(calls)]
            indexed = {r["tool_call_id"]: r for r in receipts if r["role"] == "tool"}
            if set(indexed) != set(ids) or len(indexed) != len(calls):
                raise UnsupportedRequest("opus_incomplete_group")
            offset = 0
            while offset < len(ids):
                batch = by_first.get(ids[offset])
                if not batch or ids[offset:offset + len(batch)] != batch:
                    raise UnsupportedRequest("opus_partial_group")
                # _history validates the names/arguments before replaying exact blocks.
                result.append({"role": "assistant", "content": None,
                               "tool_calls": calls[offset:offset + len(batch)]})
                result.extend(indexed[ident] for ident in batch)
                offset += len(batch)
            i += len(calls)
        return result

    def replay(self, calls):
        """The normal host receipt validation precedes this wire-only projection."""
        try:
            ids = tuple(call["id"] for call in calls)
            blocks = self.batches.get(ids)
            if blocks is None:
                return None
            stored = [b for b in blocks if b["type"] == "tool_use"]
            for call, block in zip(calls, stored):
                fn = call["function"]
                if (tool_name(fn["name"]) != block["name"] or
                        _canonical(json.loads(fn["arguments"])) != _canonical(block["input"])):
                    raise UnsupportedRequest("opus_batch_mismatch")
            return copy.deepcopy(blocks)
        except (KeyError, TypeError, json.JSONDecodeError):
            raise UnsupportedRequest("opus_invalid_replay") from None


class OpusBridge:
    def __init__(self, payload, state):
        self.model = payload["model"]
        self.streaming = payload.get("stream") is True
        self.state = state
        self.names = {}
        for spec in payload.get("tools") or ():
            name = spec["function"]["name"]
            mapped = tool_name(name)
            if self.names.setdefault(mapped, name) != name:
                raise UnsupportedRequest("opus_tool_alias_collision")

    def wrap(self, response):
        from .opus_response import wrap_response

        return wrap_response(response, streaming=self.streaming, state=self.state,
                             names=self.names, model=self.model)


def project_opus(route, payload, state, max_bytes):
    """Select the wire protocol once, before any HTTP request or tool execution."""
    if (not is_zenmux_opus(route) or route.public_model != "zenmux-claude-opus-5-5"
            or payload.get("model") != route.upstream_model or state.original_transport):
        return None
    from .opus_request import build_request

    try:
        if has_client_cache_policy(payload, include_cache_control=False):
            raise UnsupportedRequest("chat_cache_policy")
        if len(state.batches) > 1:
            try:
                payload = dict(payload, messages=state.split_batches(payload["messages"]))
            except (KeyError, TypeError, AttributeError):
                raise UnsupportedRequest("opus_malformed_batch") from None
        native = encode(build_request(payload, state))
        bridge = OpusBridge(payload, state)
        if not max_bytes or len(native) <= max_bytes:
            state.using_messages = True
            return bridge, native
    except (UnsupportedRequest, UnicodeError, OverflowError):
        pass
    # Preserve explicit options that have no native equivalent. Never resend after a POST.
    state.using_messages = False
    state.original_transport = True
    return None
