"""Turn selected frontend chat exports into dated, bounded turns for the organiser."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from io import BytesIO, StringIO
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .chat_archive import DATA_LIMIT, check_json_budget, read_archive
from .chat_deepseek import deepseek_sessions, is_deepseek
from .chat_frontends import is_visible, named_frontend, operit_text, visible_text
from .chat_sqlite import named_sqlite_stream
from .core import MAX_SOURCE, MAX_CHUNKS, MigrationError, no_secrets, strict_json

_BATCH_CHARS = 12000
_DATE = re.compile(r"^[\s#>*\[【]*(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?=\s|T|\]|】|$)")
_SPEAKER = re.compile(r"^(?:#{1,6}\s*)?(?:\[?\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T][\d:]+)?\]?\s*)?"
                      r"(user|human|assistant|ai|用户|人类|助手|system|developer|tool|function|thinking|系统|开发者|工具|思考)\s*[：:]\s*", re.I)


def _day(value, zone):
    if value is None or value == "":
        return ""
    try:
        raw = str(value).strip()
        if re.fullmatch(r"-?\d{9,16}(?:\.\d+)?", raw):
            stamp = float(raw)
            divisor = 10**6 if abs(stamp) >= 10**14 else 1000 if abs(stamp) >= 10**11 else 1
            dt = datetime.fromtimestamp(stamp / divisor, timezone.utc)
        else:
            match = _DATE.match(raw)
            if match:
                year, month, day = re.split("[-/]", match[1])
                raw = f"{year}-{month.zfill(2)}-{day.zfill(2)}" + raw[match.end():]
            dt = datetime.fromisoformat(raw)
        return (dt.astimezone(zone) if dt.tzinfo else dt).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return ""


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if not is_visible(content) or content.get("content_type") not in (None, "text", "multimodal_text"):
            return ""
        content = content.get("parts", [])
    if not isinstance(content, list):
        return ""
    return "\n".join(part if isinstance(part, str) else part["text"] for part in content
                     if isinstance(part, str) or (isinstance(part, dict)
                     and is_visible(part) and part.get("type", "text") in ("text", "input_text", "output_text")
                     and isinstance(part.get("text"), str)))


def _branch(conv):
    # Only the visible branch of a ChatGPT conversations export.
    nodes, current = conv["mapping"], conv.get("current_node")
    if not isinstance(nodes, dict):
        raise MigrationError("invalid_chat")
    if current is None:
        leaves = set(nodes)
        for node in nodes.values():
            if not isinstance(node, dict) or (node.get("parent") is not None and not isinstance(node["parent"], str)):
                raise MigrationError("invalid_chat")
            leaves.discard(node.get("parent"))
        if len(leaves) != 1:
            raise MigrationError("invalid_chat_branch")
        current = leaves.pop()
    if not isinstance(current, str) or not current:
        raise MigrationError("invalid_chat_branch")
    messages, seen = [], set()
    while current is not None:
        if not isinstance(current, str) or current in seen:
            raise MigrationError("invalid_chat")
        seen.add(current)
        node = nodes.get(current)
        if not isinstance(node, dict):
            raise MigrationError("invalid_chat")
        if node.get("message") and is_visible(node):
            messages.append(node["message"])
        current = node.get("parent")
    return messages[::-1]


FORMATS = ("auto", "zip", "db", "json", "jsonl", "txt", "md")
MAX_SESSIONS = 1000


def _document(data, fmt):
    raw = data.decode("utf-8-sig")
    if "\0" in raw:
        raise MigrationError("invalid_chat")
    if fmt in ("txt", "md"):
        if raw.count("\n") > 500000:
            raise MigrationError("chat_size_limit")
        operit = operit_text(raw)
        if operit is not None:
            return "Operit", operit
        turns, day = [], ""
        for line in StringIO(raw, newline=None):
            line = line.rstrip("\n")
            if not line.strip():
                continue
            stamp = _DATE.match(line)
            if stamp:
                day = stamp[1]
            speaker = _SPEAKER.match(line.strip())
            if not speaker and not stamp and turns and turns[-1]["role"] != "text":
                turns[-1]["content"].append(line)
            else:
                if len(turns) >= 150000:
                    raise MigrationError("chat_size_limit")
                turns.append({"role": speaker[1] if speaker else "text",
                              "timestamp": day, "content": [line]})
        for turn in turns:
            turn["content"] = "\n".join(turn["content"])
        return fmt.upper(), [turns]
    if fmt != "jsonl":
        try:
            root = strict_json(raw)
        except MigrationError:
            if fmt != "auto" or "\n" not in raw:
                raise
            fmt = "jsonl"
    if fmt == "jsonl":
        root = []
        for line in StringIO(raw, newline=None):
            if line.strip():
                if len(root) >= 300000:
                    raise MigrationError("chat_size_limit")
                root.append(strict_json(line))
    if isinstance(root, dict) and not is_visible(root):
        raise MigrationError("source_has_no_text")
    if is_deepseek(root):
        return "DeepSeek", deepseek_sessions(root)
    found = named_frontend(root)
    if found is not None:
        return found
    label = "JSONL" if fmt == "jsonl" else "JSON"
    if isinstance(root, dict) and root.get("format") == "orbis_chat":
        if type(root.get("version")) is not int or root["version"] != 1:
            raise MigrationError("invalid_chat")
        label = "Orbis"
    if isinstance(root, dict):
        root = root.get("conversations", [root])
    if not isinstance(root, list) or not root:
        raise MigrationError("invalid_chat")
    if isinstance(root[0], dict) and ("messages" in root[0] or "mapping" in root[0]):
        if not all(isinstance(c, dict) for c in root):
            raise MigrationError("invalid_chat")
        if "mapping" in root[0]:
            if any("mapping" not in c for c in root):
                raise MigrationError("invalid_chat")
            return "ChatGPT", [_branch(c) for c in root if is_visible(c)]
        return label, [c.get("messages") for c in root if is_visible(c)]
    return label, [root]


def _clean(label, sessions):
    result, count = [], 0
    for session in sessions:
        if not isinstance(session, list):
            raise MigrationError("invalid_chat")
        clean = []
        for row in session:
            if not isinstance(row, dict):
                raise MigrationError("invalid_chat")
            if not is_visible(row):
                continue
            author = row.get("author")
            role = str(row.get("role") or (author.get("role") if isinstance(author, dict) else "")).lower()
            if role in ("system", "developer", "tool", "function", "thinking", "系统", "开发者", "工具", "思考"):
                continue
            if role in ("user", "human", "人类", "用户"):
                role = "user"
            elif role in ("ai", "assistant", "助手", "model"):
                role = "assistant"
            elif role != "text":
                raise MigrationError("invalid_chat")
            text = _text(row.get("content", row.get("text", row.get("parts"))))
            if label in ("ChatGPT", "JSON", "JSONL", "TXT", "MD", "Orbis", "DeepSeek"):
                text = visible_text(text)
            if not text.strip():
                continue
            stamp = next((row[k] for k in ("timestamp", "create_time", "createdAt", "time", "date")
                          if row.get(k) is not None), None)
            if stamp is not None and type(stamp) not in (str, int, float):
                raise MigrationError("invalid_chat")
            count += 1
            if count > 150000:
                raise MigrationError("chat_size_limit")
            text.encode("utf-8")
            clean.append({"role": role, "content": text, "timestamp": stamp})
        if clean:
            result.append(clean)
            if len(result) > MAX_SESSIONS:
                raise MigrationError("chat_session_limit")
    if not result:
        raise MigrationError("source_has_no_text")
    return result


def detect_format(head):
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head == b"SQLite format 3\0":
        return "db"
    return "auto"


def read_export(stream, fmt):
    if fmt not in FORMATS:
        raise MigrationError("unsupported_source_format")
    try:
        head = stream.read(16)
        stream.seek(0)
        if fmt == "auto":
            fmt = detect_format(head)
        if fmt == "zip":
            label, sessions = read_archive(stream, _document)
        elif fmt == "db":
            label, sessions = named_sqlite_stream(stream)
        else:
            data = stream.read(DATA_LIMIT + 1)
            if len(data) > DATA_LIMIT:
                raise MigrationError("chat_size_limit")
            if fmt not in ("txt", "md"):
                check_json_budget(data)
            label, sessions = _document(data, fmt)
        return label, _clean(label, sessions)
    except MigrationError as exc:
        if str(exc) == "source_size_limit":
            raise MigrationError("chat_size_limit") from None
        raise
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise MigrationError("invalid_chat") from None


def chat_batches(source, grouping, tz, protected=()):
    if source.get("kind") != "file":
        raise MigrationError("invalid_chat")
    try:
        raw = base64.b64decode(source.get("base64", ""), validate=True)
    except (ValueError, TypeError):
        raise MigrationError("invalid_chat") from None
    if not 0 < len(raw) <= MAX_SOURCE:
        raise MigrationError("source_size_limit")
    return session_batches(read_export(BytesIO(raw), source.get("format"))[1], grouping, tz, protected)


def session_batches(sessions, grouping, tz, protected=()):
    no_secrets(sessions, protected)
    try:
        zone = timezone.utc if tz in ("UTC", "Etc/UTC", "Z") else ZoneInfo(tz)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise MigrationError("invalid_timezone") from None
    batches = []
    for session in sessions:
        current, size = [], 0
        for row in session:
            role, text = row["role"], row["content"]
            day = _day(row["timestamp"], zone)
            for start in range(0, len(text), _BATCH_CHARS):
                part = text[start:start + _BATCH_CHARS]
                if current and ((grouping == "day" and current[0]["date"] != day)
                                or size + len(part) > _BATCH_CHARS or len(current) >= 120):
                    batches.append(current)
                    current, size = [], 0
                if len(batches) >= MAX_CHUNKS:
                    raise MigrationError("source_chunk_limit")
                current.append({"role": role, "date": day, "content": part})
                size += len(part)
        if current:
            batches.append(current)
    if not batches:
        raise MigrationError("source_has_no_text")
    if len(batches) > MAX_CHUNKS:
        raise MigrationError("source_chunk_limit")
    return batches
