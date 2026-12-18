"""GPT and ZenMux prefix boundaries for supported transports."""
from __future__ import annotations

from .routes import GatewayRoute
from .tool_image_layout import TOOL_IMAGE_CARRIER_NAME


_OPUS_MODELS = {
    "zenmux-claude-opus-4-6": "anthropic/claude-opus-4.6",
    "zenmux-claude-opus-5-5": "anthropic/claude-opus-5.5",
}


def _zenmux_gpt(route: GatewayRoute) -> bool:
    return (not route.managed and route.api_mode == "chat_completions"
            and route.completion_url == "https://zenmux.ai/api/v1/chat/completions"
            and (route.upstream_model == "openai/gpt-6.3-astra"
                 or (route.public_model, route.upstream_model) == ("zenmux-gpt-5-6-sol", "openai/gpt-5.6-sol")))


def is_gpt_cache_route(route: GatewayRoute) -> bool:
    return not route.opencode_go_session and (_zenmux_gpt(route) or (
        not route.managed and route.api_mode == "responses" and route.upstream_model == "gpt-6.3-astra"
        and route.completion_url == "https://api.openai.com/v1/responses"))


def mark_zenmux_history(payload, route: GatewayRoute):
    """Mark up to three earlier user turns, keeping the implicit slot for this turn."""
    if not _zenmux_gpt(route) or has_client_cache_policy(payload):
        return payload
    return _mark_history(payload, "prompt_cache_breakpoint", {"mode": "explicit"})


def is_zenmux_opus(route: GatewayRoute) -> bool:
    return (not route.managed and _OPUS_MODELS.get(route.public_model) == route.upstream_model
            and route.api_mode == "chat_completions"
            and route.completion_url == "https://zenmux.ai/api/v1/chat/completions")


def reconcile_opus_usage(payload, route: GatewayRoute):
    """Include split read/write counts only when they cannot fit inside prompt_tokens."""
    usage = payload.get("usage")
    if not isinstance(usage, dict) or not is_zenmux_opus(route):
        return
    details = usage.get("prompt_tokens_details")
    if not isinstance(details, dict):
        return
    prompt, output, total = (usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
    read, write = details.get("cached_tokens"), details.get("cacheCreationInputTokens")
    if (all(type(n) is int and n >= 0 for n in (prompt, output, total, read, write))
            and total == prompt + output and max(read, write) > prompt):
        payload["usage"] = dict(usage, prompt_tokens=prompt + read + write, total_tokens=total + read + write)


def has_client_cache_policy(payload, *, include_cache_control=True) -> bool:
    def marked(obj):
        return isinstance(obj, dict) and any(
            (include_cache_control and key == "cache_control") or key.startswith("prompt_cache_") for key in obj)

    if marked(payload):
        return True
    for group in ("tools", "functions"):
        for tool in payload.get(group) or ():
            if marked(tool) or (isinstance(tool, dict) and marked(tool.get("function"))):
                return True
    for message in payload["messages"]:
        content = message.get("content")
        if marked(message) or (isinstance(content, list) and any(map(marked, content))):
            return True
    return False


def mark_opus_history(payload):
    if has_client_cache_policy(payload):
        return payload
    return _mark_history(payload, "cache_control", {"type": "ephemeral", "ttl": "1h"})


def _mark_history(payload, key, marker):
    messages = payload["messages"]
    # Orbis refreshes the status frame ahead of the latest user message.
    # Boundaries on older turns overlap as the next question enters history.
    users = [i for i, message in enumerate(messages)
             if message.get("role") == "user"
             and message.get("name") not in (TOOL_IMAGE_CARRIER_NAME, "orbis_host_data_v1")]
    updated = None
    for i in users[-4:-1]:
        content = messages[i].get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list) or not content:
            continue
        last = content[-1]
        if (not isinstance(last, dict) or last.get("type") != "text"
                or not isinstance(last.get("text"), str) or not last["text"].strip()):
            continue
        if updated is None:
            updated = list(messages)
        marked = {**last, key: marker.copy()}
        updated[i] = dict(messages[i], content=[*content[:-1], marked])
    return payload if updated is None else dict(payload, messages=updated)
