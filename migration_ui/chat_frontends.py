"""Project chat exports onto visible turns only, keeping conversation boundaries."""
from __future__ import annotations

from datetime import datetime, timezone
import re

from .core import MigrationError, strict_json


def _check(condition, code="invalid_chat"):
    if not condition:
        raise MigrationError(code)


def _objects(values):
    _check(isinstance(values, list) and all(isinstance(v, dict) for v in values))
    return values


def _identified(values, key="id"):
    seen = set()
    for row in _objects(values):
        if key in row:
            ident = row[key]
            _check(isinstance(ident, str) and ident.strip() and ident not in seen)
            seen.add(ident)
    return values


def _text(value):
    _check(isinstance(value, str))
    return value


def is_visible(row):
    if not isinstance(row, dict):
        return False
    metadata = row.get("metadata")
    return (not row.get("hidden") and not row.get("deleted")
            and row.get("channel") in (None, "final", "commentary")
            and row.get("recipient") in (None, "all")
            and not (isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation")))


_MEDIA = re.compile(r"!\[[^\[\]\r\n]*\](?:\([^()\r\n]*\)|\[[^\[\]\r\n]*\])?"
                    r"|\[(?:image|file|audio|video):[^\[\]\r\n]*\]|<(?:img|source)\b[^<>]*>", re.I)
_ENVELOPE = re.compile(r"<(/?)(think|thinking|reasoning|analysis|tool(?:_[\w-]+)?|status|"
                       r"attachments?|image|audio|video|iframe)(?=[\s/>])[^<>]*>", re.I)


def _literal_tag(tag):
    """An unmatched tag in prose may be the subject of a question or an inline code sample."""
    before = tag.string[max(0, tag.start() - 32):tag.start()]
    after = tag.string[tag.end():tag.end() + 32]
    if before[-1:] + after[:1] in ("``", '""', "''", "“”", "‘’", "「」"):
        return True
    return bool(re.match(r"[ \t]*(?:标签|标记|tag\b|marker\b)", after, re.I)
                or before.strip() and re.match(r"[ \t]*(?:是什么|怎么)", after)
                or re.search(r"(?:标签|标记|什么是|如何使用|请解释|\btag|\bmarker|\bwhat is)[ \t]*$",
                             before, re.I) and re.match(r"[ \t]*(?:[?？。.，,]|$)", after))


def _plain(text, *, operit=False):
    """Older exports mix runtime tags into the displayed text. Drop whole nested regions."""
    stack, visible, pos = [], [], 0
    for tag in _ENVELOPE.finditer(text):
        name = tag[2].lower()
        # Operit v2 wraps a tool's raw output in a uniquely named result. It can
        # contain arbitrary source snippets, including incomplete <tool> tags.
        if stack and stack[-1][2] and stack[-1][2] != name:
            continue
        if tag.start() > pos:
            visible.append(text[pos:tag.start()])
        pos = tag.end()
        if tag[1]:
            if stack and stack[-1][0][2].lower() == name:
                _, start, _ = stack.pop()
                del visible[start:]
            else:
                _check(_literal_tag(tag))
                visible.append(tag[0])
        elif not tag[0].endswith("/>"):
            _check(len(stack) < 256)
            opaque = name if operit and name.startswith("tool_result_") else None
            stack.append((tag, len(visible), opaque))
            visible.append(tag[0])
    _check(all(not opaque and _literal_tag(tag) for tag, _, opaque in stack))
    visible.append(text[pos:])
    return "".join(visible)


def visible_text(text):
    """Keep visible prose in unstructured messages, excluding runtime and media payloads."""
    return _MEDIA.sub("", _plain(_text(text)))


def _append(turns, role, body, stamp):
    body = _MEDIA.sub("", body)
    if body.strip():
        _check(stamp is None or type(stamp) in (str, int, float))
        turns.append({"role": role, "content": body, "timestamp": stamp})


def _blocks(parts, field="text", types=("text",), separator=""):
    return separator.join(_text(part.get(field)) for part in _objects(parts)
                          if part.get("type") in types and is_visible(part))


def _operit_body(row):
    sections = row.get("sections")
    if sections is None:
        return _plain(_text(row.get("content")), operit=True)
    # A text section is literal. Never serialize unknown sections, tool raw data or thinking.
    body = _blocks(sections, "content")
    if row.get("content") is not None and all(part.get("type") == "text" for part in sections):
        _check(row["content"] == body)
    return body


def _operit(chat):
    turns = []
    for row in _objects(chat.get("messages")):
        base = row.get("baseMessage", row)
        _check(isinstance(base, dict))
        sender = base.get("sender")
        if sender in ("summary", "system", "tool", "developer", "function") or not is_visible(base):
            continue
        _check(sender in ("user", "ai", "assistant"))
        variants = _objects(row.get("variants", []))
        _check(len(variants) <= 100 and (sender != "user" or not variants), "invalid_chat_branch")
        selected = base.get("selectedVariantIndex", row.get("selectedVariantIndex", 0))
        if "selectedVariantIndex" in row:
            _check(type(row["selectedVariantIndex"]) is int and row["selectedVariantIndex"] == selected,
                   "invalid_chat_branch")
        choices = {0: base}
        for item in variants:
            idx = item.get("variantIndex")
            _check(type(idx) is int and idx > 0 and idx not in choices, "invalid_chat_branch")
            choices[idx] = item
        _check(type(selected) is int and selected in choices, "invalid_chat_branch")
        chosen = choices[selected]
        if is_visible(row) and is_visible(chosen):
            _append(turns, "user" if sender == "user" else "assistant",
                    _operit_body(chosen), base.get("timestamp", chosen.get("timestamp")))
    return turns


_MD_WINDOW = re.compile(r"^<!-- chat-info:[^\n]*-->[ \t]*$", re.M)
_MD_TURN = re.compile(r"^<!-- msg: (?:role=)?(user|ai|assistant)(?=[, ])([^\n]*)-->\n"
                      r"## (👤 User|🤖 Assistant)\n\n(?:\*Model: [^\n]*\*\n\n)?", re.M)
_TXT_WINDOW = re.compile(r"^={60}$", re.M)
_TXT_TURN = re.compile(r"^\[(👤|🤖) [^\]\n]+\]\n(?:[^\n]+\n)?\n", re.M)


def operit_text(raw):
    """Operit MarkdownExporter adds per-turn timestamps. TextExporter has only chat dates."""
    markdown = "<!-- chat-info:" in raw and "<!-- msg:" in raw
    if not markdown and ("=" * 60 not in raw or "-" * 60 not in raw):
        return None
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    windows = (_MD_WINDOW if markdown else _TXT_WINDOW).split(text)
    header = _MD_TURN if markdown else _TXT_TURN
    sessions = []
    for i, window in enumerate(windows[1:], 1):
        marks = list(header.finditer(window))
        if markdown:
            _check(len(marks) == window.count("\n<!-- msg: "))
        if not marks:
            continue
        turns = []
        for j, mark in enumerate(marks):
            end = marks[j + 1].start() if j + 1 < len(marks) else len(window)
            body = window[mark.end():end].rstrip("\n")
            stamp = None
            if markdown:
                user = mark[1] == "user"
                _check(user == mark[3].startswith("👤"))
                time = re.search(r",\s*timestamp=(\d{1,15})\s*$", mark[2])
                if time:
                    stamp = int(time[1])
                if j + 1 == len(marks) and i + 1 < len(windows):
                    body = body.removesuffix("\n---").rstrip("\n")
            else:
                user = mark[1] == "👤"
                body = body.removesuffix("\n" + "-" * 60).rstrip("\n")
            _append(turns, "user" if user else "assistant", _plain(body, operit=True), stamp)
        sessions.append(turns)
    if markdown:
        _check(sessions)
    return sessions or None


def _leaf_time(row):
    value = row.get("created_at") or row.get("updated_at")
    if type(value) in (int, float):
        return value / 1000 if value >= 10**11 else value
    try:
        dt = datetime.fromisoformat(str(value))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return float("-inf")


def _claude_path(chat):
    rows = _identified(chat.get("chat_messages"), "uuid")
    pointers = [chat[k] for k in ("current_leaf_message_uuid", "current_leaf_uuid",
                "current_message_uuid", "current_node") if chat.get(k) is not None]
    current = pointers[0] if pointers else None
    _check(all(isinstance(p, str) and p == current for p in pointers), "invalid_chat_branch")
    if current is None and all(row.get("parent_message_uuid") is None for row in rows):
        return rows
    nodes, parents = {}, {}
    for row in rows:
        key, parent = row.get("uuid"), row.get("parent_message_uuid")
        _check(isinstance(key, str), "invalid_chat_branch")
        _check(parent is None or isinstance(parent, str) and parent.strip(), "invalid_chat_branch")
        nodes[key], parents[key] = row, parent
    # Parents can follow their children in the export. A missing parent marks a cut root.
    visited = set()
    for node in nodes:
        seen = set()
        while node in nodes and node not in visited:
            _check(node not in seen, "invalid_chat_branch")
            seen.add(node)
            node = parents[node]
        visited.update(seen)
    if current is None:
        with_children = set(parents.values())
        # Claude exports can omit the current marker. Prefer the most recent leaf, then file order.
        leaves = [key for key in nodes if key not in with_children]
        current = max(reversed(leaves), key=lambda key: _leaf_time(nodes[key]))
    _check(isinstance(current, str) and current in nodes, "invalid_chat_branch")
    path = []
    while current in nodes:
        path.append(nodes[current])
        current = parents[current]
    return path[::-1]


def _conversation(chat, kind):
    """Claude and Chatbox store typed parts. Chatbox messages already hold the selected fork."""
    turns = []
    rows = _claude_path(chat) if kind == "claude" else _identified(chat.get("messages"))
    for row in rows:
        sender = row.get("sender" if kind == "claude" else "role")
        if sender in ("system", "tool", "developer", "function", "summary") or not is_visible(row):
            continue
        _check(sender in ("human", "user", "assistant"))
        if kind == "claude":
            parts, fallback = row.get("content"), row.get("text")
        elif kind == "chatbox":
            parts, fallback = row.get("contentParts"), row.get("content")
        else:
            parts, fallback = None, row.get("content")
        if parts is not None and parts != []:
            body = _blocks(parts)
        elif fallback is None and (parts == [] or row.get("attachments") or row.get("files")):
            continue
        else:
            body = _plain(_text(fallback))
        _append(turns, "assistant" if sender == "assistant" else "user",
                body, row.get("timestamp", row.get("created_at")))
    return turns


def _polaris(root):
    chats = _identified(root.get("conversations"))
    deleted = root.get("deletedConversationIds", [])
    _check(isinstance(deleted, list) and all(isinstance(i, str) for i in deleted))
    deleted = set(deleted)
    sessions = []
    for chat in chats:
        _check(isinstance(chat.get("kind"), str))
        if chat["kind"] == "direct" and is_visible(chat):
            if chat.get("id") not in deleted:
                sessions.append(_conversation(chat, "polaris"))
    return sessions


_CODEX_CONTEXT = ("# AGENTS.md instructions for ", "<environment_context>", "<user_instructions>",
                  "<permissions instructions>", "<turn_aborted>", "<subagent_notification>",
                  "<collaboration_mode>", "<app-context>")


def _codex(rows):
    # response_item and event_msg are parallel streams. Fall back independently by role.
    turns, events, roles = [], set(), set()
    for i, row in enumerate(_objects(rows)):
        kind, item = row.get("type"), row.get("payload")
        _check(isinstance(item, dict) and (i == 0 or kind != "session_meta"))
        if not is_visible(item) or not is_visible(row):
            continue
        if kind == "response_item" and item.get("type") == "message":
            role = item.get("role")
            if role not in ("user", "assistant"):
                continue
            parts = _objects(item.get("content"))
            if role == "user":
                parts = [p for p in parts if not (isinstance(p.get("text"), str) and
                                                   p["text"].lstrip().startswith(_CODEX_CONTEXT))]
            body = _blocks(parts, types=("input_text", "output_text"), separator="\n\n")
        elif kind == "event_msg" and item.get("type") in ("user_message", "agent_message"):
            role = "user" if item["type"] == "user_message" else "assistant"
            body = _text(item.get("message"))
        else:
            continue
        if role == "user" and (not body.strip() or body.lstrip().startswith(_CODEX_CONTEXT)):
            continue
        index = len(turns)
        _append(turns, role, body, row.get("timestamp"))
        if kind == "response_item":
            roles.add(role)
        elif index < len(turns):
            events.add(index)
    return [row for i, row in enumerate(turns) if i not in events or row["role"] not in roles]


def _from_zip(files, path):
    data = files.get(path)
    _check(isinstance(data, bytes))
    try:
        value = strict_json(data.decode("utf-8-sig"))
    except (UnicodeError, MigrationError):
        raise MigrationError("invalid_chat") from None
    _check(isinstance(value, dict))
    return value


def polaris_zip(files):
    manifest = _from_zip(files, "manifest.json")
    _check(manifest.get("format") == "polaris-export" and type(manifest.get("version")) is int
           and manifest["version"] == 1 and isinstance(manifest.get("stores"), dict)
           and manifest["stores"].get("chat") == "stores/chat.json")
    return _polaris(_from_zip(files, "stores/chat.json"))


def chatbox_zip(files):
    manifest = _from_zip(files, "manifest.json")
    _check(manifest.get("format") == "chatbox-backup" and type(manifest.get("formatVersion")) is int
           and manifest["formatVersion"] == 2)
    seen, identities, sessions = set(), set(), []
    for entry in _identified(manifest.get("sessions")):
        path = _text(entry.get("path"))
        _check(re.fullmatch(r"session\.json|sessions/[^/\\]+(?:/session)?\.json", path)
               and ".." not in path.split("/") and "." not in path.split("/") and path not in seen)
        seen.add(path)
        session = _from_zip(files, path)
        if "id" in session and "id" in entry:
            _check(session["id"] == entry["id"])
        if "id" in session or "id" in entry:
            identity = _text(session.get("id", entry.get("id")))
            _check(identity.strip() and identity not in identities)
            identities.add(identity)
        if is_visible(entry) and is_visible(session):
            sessions.append(_conversation(session, "chatbox"))
    return sessions


def named_frontend(root):
    """Recognize structured exports once for both preview and import."""
    if isinstance(root, dict):
        if root.get("archiveType") == "operit_chat_archive":
            version = root.get("formatVersion", 1)
            _check(type(version) is int and version > 0)
            chats = _identified(root.get("chats"))
            _check(chats)
            return "Operit", [_operit(chat) for chat in chats if is_visible(chat)]
        if "conversations" in root and isinstance(root["conversations"], list):
            conversations = root["conversations"]
            if any(isinstance(c, dict) and c.get("kind") in ("direct", "group", "group_room")
                   for c in conversations):
                return "Polaris", _polaris(root)
            root = conversations
        elif "chat-sessions" in root:
            return "Chatbox", [_conversation(chat, "chatbox") for chat in _identified(root["chat-sessions"])
                               if is_visible(chat)]
        elif "sessions" in root:
            root = root["sessions"]
        else:
            root = [root]
    if not isinstance(root, list) or not root or not isinstance(root[0], dict):
        return None
    if root[0].get("type") == "session_meta" and "payload" in root[0]:
        return "Codex", [_codex(root)]
    if "chat_messages" in root[0]:
        return "Claude", [_conversation(chat, "claude") for chat in _identified(root, "uuid") if is_visible(chat)]
    if any(isinstance(row, dict) and "contentParts" in row and "role" in row for row in root):
        return "Chatbox", [_conversation({"messages": root}, "chatbox")]
    if any(isinstance(c, dict) and ("messageForksHash" in c or isinstance(c.get("messages"), list)
                                   and any(isinstance(m, dict) and "contentParts" in m for m in c["messages"]))
           for c in root):
        return "Chatbox", [_conversation(chat, "chatbox") for chat in _identified(root) if is_visible(chat)]
    return None


def frontend_sessions(root):
    matched = named_frontend(root)
    return matched[1] if matched is not None else None
