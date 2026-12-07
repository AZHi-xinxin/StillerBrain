"""Capability gate for authored native samples; existing model history is untouched."""
from urllib.parse import urlsplit

from runtime.self_thought_history import BUNDLE_CONTRACT, valid_history, history_messages
from .tool_execution import without_host_only_image_transport


def supported(route, payload):
    if route is None or route.api_mode != "chat_completions":
        return False
    # DeepSeek official API preserves and concatenates historical assistant
    # reasoning_content into context when requests carry tools (dropping it only
    # when tools are absent). Therefore "auto" enables native pre-user samples
    # on official api.deepseek.com + tools + thinking, while other routes and
    # non-tool requests fall back to lossless SYSTEM explicit pair projection.
    mode = route.native_self_thought
    if mode not in ("auto", "on"):
        return False
    try:
        url = urlsplit(route.upstream_base_url)
        if not url.scheme or not url.hostname:
            return False
        official = (url.scheme == "https" and url.hostname == "api.deepseek.com" and url.port in (None, 443)
                    and not url.username and not url.password and url.path.rstrip("/") in ("", "/v1"))
    except ValueError:
        return False
    if mode == "auto" and not official:
        return False
    payload = without_host_only_image_transport(payload)
    if not isinstance(payload.get("tools"), list) or not payload["tools"] or payload.get("tool_choice") == "none":
        return False
    thinking = payload.get("thinking")
    if thinking is not None and (not isinstance(thinking, dict) or thinking.get("type") != "enabled"):
        return False
    return (payload.get("reasoning_effort") not in ("none", "off")
            and payload.get("enable_thinking") is not False)


def layout_contract(bundle):
    if bundle["contract"] == BUNDLE_CONTRACT:
        return bundle["layout"]["contract"] if bundle["layout"] else None
    return bundle["contract"]


def valid_native(value):
    if (not isinstance(value, dict) or set(value) != {"source", "stable_messages", "dynamic_messages"}
            or not valid_history(value["source"])):
        return False
    for key in ("stable_messages", "dynamic_messages"):
        messages = value[key]
        if not isinstance(messages, list):
            return False
        for message in messages:
            if not isinstance(message, dict):
                return False
            if message.get("role") == "system":
                if set(message) != {"role", "content"} or not isinstance(message["content"], str):
                    return False
            elif key == "stable_messages" and message.get("role") == "assistant":
                if (set(message) != {"role", "content", "reasoning_content"}
                        or not isinstance(message["content"], str) or not isinstance(message["reasoning_content"], str)
                        or not message["reasoning_content"].strip()):
                    return False
            else:
                return False
    sources = [value["source"]["segments"], *[entry["segments"] for entry in value["source"].get("dynamic_entries", [])]]
    expected = [message for segments in sources for message in history_messages({"segments": segments}) if message["role"] == "assistant"]
    actual = [message for message in value["stable_messages"] if message["role"] == "assistant"]
    return actual == expected


def selected_native(session, payload):
    bundle = session.context_bundle
    return (bundle["self_thought_history"] if bundle and bundle["contract"] == BUNDLE_CONTRACT
            and any(m["role"] == "assistant" for m in bundle["self_thought_history"]["stable_messages"])
            and supported(session.route, payload) else None)
