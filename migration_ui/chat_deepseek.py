"""DeepSeek exports. Follow Orbis' selected branch, keeping only spoken text."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import re

from .core import MigrationError, strict_json


def _require(ok):
    if not ok:
        raise MigrationError("invalid_chat")


def _conversations(root):
    if isinstance(root, dict):
        return root.get("conversations", [root])
    return root


def is_deepseek(root) -> bool:
    """ChatGPT also exports a mapping. Detect the message format, not its filename."""
    conversations = _conversations(root)
    if not isinstance(conversations, list):
        return False
    for chat in conversations:
        if not isinstance(chat, dict):
            continue
        mapping = chat.get("mapping")
        if isinstance(mapping, dict):
            for node in mapping.values():
                if (isinstance(node, dict) and isinstance(node.get("message"), dict)
                        and "fragments" in node["message"]):
                    return True
        messages = chat.get("messages")
        if isinstance(messages, list) and ("current_message_id" in chat or any(
            isinstance(row, dict) and "fragments" in row and "parent_id" in row for row in messages
        )):
            return True
    return False


def _id(value):
    _require(isinstance(value, str) and value and value.isprintable())
    return value


def _number_id(value):
    _require(type(value) is int and 0 <= value < 2**63)
    return str(value)


def _timestamp(value):
    """Unknown source dates stay unknown. The epoch is only a sort key."""
    try:
        if type(value) in (int, float):
            rank = value / 1000 if value >= 10**11 else value
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return "", 0
            rank = parsed.timestamp()
        else:
            return "", 0
        if 0 <= rank < 253402300800:
            return value, rank
    except (ValueError, OverflowError, OSError):
        pass
    return "", 0


def _visible(item):
    meta = item.get("metadata")
    return (not item.get("hidden") and not item.get("deleted")
            and item.get("channel") in (None, "final")
            and item.get("recipient") in (None, "all")
            and not (isinstance(meta, dict) and meta.get("is_visually_hidden_from_conversation")))


def _turn(message, v3):
    stamp, sort_key = _timestamp(message.get("inserted_at"))
    if not _visible(message):
        return None, sort_key
    fragments = message.get("fragments")
    _require(isinstance(fragments, list))
    role = message.get("role")
    if v3 or "role" in message:
        _require(role in ("USER", "ASSISTANT"))
    parts = []
    for fragment in fragments:
        _require(isinstance(fragment, dict) and isinstance(fragment.get("type"), str))
        kind = fragment["type"]
        if kind not in ("REQUEST", "RESPONSE", "TEMPLATE_RESPONSE") or not _visible(fragment):
            continue  # Omit reasoning, tools, files, UI hints and unknown metadata.
        speaker = "USER" if kind == "REQUEST" else "ASSISTANT"
        _require(role is None or role == speaker)
        role = speaker
        value = fragment.get("content")
        if value is not None:
            _require(isinstance(value, str))
            if value.strip():
                parts.append(value)
    if not parts:
        return None, sort_key
    return {"role": role.lower(), "content": "\n".join(parts), "timestamp": stamp}, sort_key


def _legacy(chat):
    mapping = chat.get("mapping")
    _require(isinstance(mapping, dict) and mapping)
    roots = 0
    for key, node in mapping.items():
        _require(isinstance(node, dict) and node.get("id") == _id(key))
        _require("parent" in node and "message" in node and isinstance(node.get("children"), list))
        parent, message = node["parent"], node["message"]
        if parent is None:
            roots += 1
            _require(message is None)
        else:
            _id(parent)
            _require(isinstance(message, dict))
        yield key, parent, message if _visible(node) else None
    _require(roots == 1)


def _v3(chat):
    messages = chat.get("messages")
    _require(isinstance(messages, list))
    for row in messages:
        _require(isinstance(row, dict) and "parent_id" in row)
        parent = row["parent_id"]
        yield _number_id(row.get("id")), None if parent is None else _number_id(parent), row


def _selected(chat):
    v3 = "messages" in chat
    _require(v3 != ("mapping" in chat))
    parents, turns, ranks = {}, {}, {}
    children = defaultdict(list)
    for key, parent, message in (_v3(chat) if v3 else _legacy(chat)):
        _require(key not in parents)
        parents[key] = parent
        children[parent].append(key)
        turns[key], ranks[key] = (None, 0) if message is None else _turn(message, v3)

    # Every node has a single parent. An iterative walk from all roots detects
    # missing parents and disconnected cycles, including on unselected branches.
    todo = children[None].copy()
    visited = 0
    while todo:
        key = todo.pop()
        visited += 1
        todo.extend(children[key])
        if not v3:
            declared = chat["mapping"][key]["children"]
            _require(len(declared) == len(children[key]) and
                     {_id(child) for child in declared} == set(children[key]))
    _require(visited == len(parents))

    current = chat.get("current_message_id" if v3 else "current_node")
    if current is not None:
        key = _number_id(current) if v3 else _id(current)
        _require(key in parents)
    elif parents:
        key = max((k for k in parents if not children[k]), key=lambda k: (ranks[k], k))
    else:
        return []
    path = []
    while key is not None:
        if turns[key] is not None:
            path.append(turns[key])
        key = parents[key]
    return path[::-1]


def deepseek_sessions(root):
    """Accept one session, a list of sessions or a conversations wrapper."""
    chats = _conversations(root)
    _require(isinstance(chats, list) and chats)
    seen, sessions = set(), []
    for chat in chats:
        _require(isinstance(chat, dict))
        identity = _id(chat.get("id"))
        _require(identity not in seen)
        seen.add(identity)
        if _visible(chat):
            sessions.append(_selected(chat))
    return sessions


def _integer(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        return int(value)
    _require(type(value) is int)
    return value


def deepseek_zip(files):
    """Input paths are prevalidated archive entries relative to one export root."""
    def read(path):
        data = files.get(path)
        _require(isinstance(data, bytes))
        try:
            return strict_json(data.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise MigrationError("source_must_be_utf8") from exc

    _require(isinstance(files, dict))
    index = "chat_session_index.json"
    paths = sorted(path for path in files if re.fullmatch(r"chat_sessions/[^/]+\.json", path))
    if not paths and index not in files:
        return deepseek_sessions(read("conversations.json"))
    _require("conversations.json" not in files)
    manifest = read("manifest.json")
    _require(isinstance(manifest, dict) and _integer(manifest.get("export_format_version")) >= 3)
    headers = read(index) if index in files else [
        {"id": path.removeprefix("chat_sessions/").removesuffix(".json")} for path in paths
    ]
    _require(isinstance(headers, list) and headers)
    sessions, seen = [], set()
    for header in headers:
        _require(isinstance(header, dict))
        identity = _id(header.get("id"))
        _require(re.fullmatch(r"[\w-]+", identity) and identity not in seen)
        seen.add(identity)
        chat = read(f"chat_sessions/{identity}.json")
        _require(isinstance(chat, dict) and chat.get("id") == identity and isinstance(chat.get("messages"), list))
        if index in files:
            _require(_integer(header.get("message_count")) == len(chat["messages"]))
        if _visible(header) and _visible(chat):
            sessions.append(_selected(chat))
    return sessions
