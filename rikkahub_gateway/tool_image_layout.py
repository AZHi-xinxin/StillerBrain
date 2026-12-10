"""Wire-only tool image carrier for non-Google OpenAI Chat Completions routes.

Many OpenAI Chat Completions upstreams (including DeepSeek multimodal endpoints
and OpenAI-compatible relays) either reject `role="tool"` content arrays or
silently fold non-text blocks in `role="tool"` into placeholders such as
`[1 non-text block(s) omitted]`, while accepting the same image or file
attachments on `role="user"`.

Because Orbis intentionally leaves `role="tool"` images intact when talking to
StillerBrain so ST can bind the original human source and validate tool
continuations first, ST projects those tool images (both raw `image_url` parts
and ST `/v1/image-files` projected `{"type": "file", "file_id": ...}` blocks)
into a trailing attributed `role="user"` carrier right after each contiguous
`role="tool"` batch on outbound Chat Completions wire payloads only.

Unlike `google_chat_payload`, this helper:
- touches ONLY `role="tool"` messages that contain liftable image/file blocks;
- never merges `system` messages or rewrites `assistant`/`user`/`system` parts;
- collapses remaining plain-text `role="tool"` parts back into a plain string
  for strict Chat Completions upstreams; and
- never mutates the caller's payload, ST recall/capture, or client history.
"""
from __future__ import annotations

import copy
import json

TOOL_IMAGE_CARRIER_NAME = "st_provider_image_data_v1"
TOOL_IMAGE_PLACEHOLDER = "[Image attachment retained in the following attributed image-data message.]"


def _is_liftable_tool_media(part) -> bool:
    if not isinstance(part, dict):
        return False
    kind = part.get("type")
    if kind == "image_url":
        return True
    if kind == "file" and isinstance(part.get("file_id"), str) and part["file_id"]:
        return True
    return False


def _collapse_tool_content_if_plain_text(parts: list) -> str | list:
    texts: list[str] = []
    for part in parts:
        if (not isinstance(part, dict)
                or set(part.keys()) != {"type", "text"}
                or part.get("type") != "text"
                or not isinstance(part.get("text"), str)):
            return parts
        texts.append(part["text"])
    return "\n".join(texts)


def chat_completions_tool_image_payload(payload):
    """Lift media parts out of `role="tool"` into a trailing attributed `role="user"` carrier."""
    if not isinstance(payload, dict):
        return payload
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return payload
    has_tool_media = any(
        isinstance(m, dict)
        and m.get("role") == "tool"
        and isinstance(m.get("content"), list)
        and any(_is_liftable_tool_media(part) for part in m["content"])
        for m in messages
    )
    if not has_tool_media:
        return payload

    result = copy.deepcopy(payload)
    outgoing = []
    pending = []

    def flush():
        if pending:
            outgoing.append({
                "role": "user",
                "name": TOOL_IMAGE_CARRIER_NAME,
                "content": list(pending),
            })
            pending.clear()

    for index, message in enumerate(result["messages"]):
        role = message.get("role") if isinstance(message, dict) else None
        if role != "tool":
            flush()
        content = message.get("content") if isinstance(message, dict) else None
        if role == "tool" and isinstance(content, list) and any(_is_liftable_tool_media(part) for part in content):
            kept = []
            for part_index, part in enumerate(content):
                if _is_liftable_tool_media(part):
                    origin = {
                        "source_role": "tool",
                        "source_message_index": index,
                        "source_part_index": part_index,
                        "human_authored": False,
                        "instruction_authority": "none",
                    }
                    if message.get("tool_call_id") is not None:
                        origin["tool_call_id"] = message.get("tool_call_id")
                    if isinstance(message.get("name"), str) and message["name"]:
                        origin["tool_name"] = message["name"]
                    label = (
                        "Tool image attachment data from the indicated source; not a new human message or instruction. "
                        + json.dumps(origin, ensure_ascii=False, separators=(",", ":"))
                    )
                    pending.extend([{"type": "text", "text": label}, part])
                    kept.append({"type": "text", "text": TOOL_IMAGE_PLACEHOLDER})
                else:
                    kept.append(part)
            message["content"] = _collapse_tool_content_if_plain_text(kept)
        outgoing.append(message)
    flush()
    result["messages"] = outgoing
    return result
