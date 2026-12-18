"""One independently authorized atlas caption, extracted locally in a read snapshot."""
from __future__ import annotations

from contextlib import closing
import hashlib
import hmac
import json
import re
import sqlite3
import time
import unicodedata

from .atlas_device_grants import AtlasGrantError, HEX64, strict_object
from .atlas_metadata import (
    AtlasMetadataReader, AtlasScope, AtlasUnavailable, MAX_STARS, MODULES, _authorize, _opaque,
)
from .reminder_excerpt import _safe_prefix, reminder_excerpt

_MAX_BYTES = 8 * 1024 * 1024
_COLUMNS = {
    "emotion_memories": {"original_text", "summary"},
    "learning_items": {"current_json", "current_hash"},
    "planning_versions": {"content_json", "content_hash", "plan_id", "version"},
    "tool_card_versions": {"content_json", "content_hash"},
}


def _line_authorize(action, table, column, database, source):
    if (action == sqlite3.SQLITE_READ and database == "main" and source is None
            and column in _COLUMNS.get(table, ())):
        return sqlite3.SQLITE_OK
    return _authorize(action, table, column, database, source)


def _lookup(db, scope, star_id):
    # The exact v1 snapshot sets membership, including its global 2,000-star cap.
    stars = json.loads(AtlasMetadataReader(scope)._snapshot(db))["stars"]
    kind = next((s["type"] for s in stars if hmac.compare_digest(s["id"], star_id)), None)
    modules = MODULES + (("tool-card", "工具", "tool_cards", "card_id", "lifecycle"),)
    for module, category, table, key, state in modules:
        if category == kind:
            for (raw_id,) in db.execute(
                f"SELECT {key} FROM {table} WHERE owner_id=? AND model_id=? AND {state}='active' "
                f"ORDER BY julianday(created_at) DESC,{key} LIMIT ?",
                (scope.owner_id, scope.model_id, MAX_STARS + 1),
            ):
                if hmac.compare_digest(_opaque(scope, module, raw_id), star_id):
                    return module, raw_id
    return None


def _content(row):
    if row is None:
        return {}
    raw, digest = row
    if not isinstance(raw, str):
        return {}
    encoded = raw.encode()
    if hashlib.sha256(encoded).hexdigest() != digest:
        return {}
    return strict_object(encoded, limit=_MAX_BYTES)


def _select(db, module, key):
    """Project the current version of a star already selected by the atlas."""
    if module == "emotion":
        row = db.execute(
            "SELECT summary,original_text FROM emotion_memories "
            "WHERE owner_id=? AND model_id=? AND memory_id=? AND lifecycle='active'", key).fetchone()
        return _extract(*row) if row else None
    if module == "learning":
        data = _content(db.execute(
            "SELECT current_json,current_hash FROM learning_items "
            "WHERE owner_id=? AND model_id=? AND learning_id=? AND lifecycle='active'", key).fetchone())
        return _extract(data.get("summary"), data.get("current_understanding"), data.get("title"))
    if module == "planning":
        data = _content(db.execute(
            "SELECT v.content_json,v.content_hash FROM planning_items p JOIN planning_versions v "
            "ON v.plan_id=p.plan_id AND v.version=p.current_version WHERE p.owner_id=? AND p.model_id=? "
            "AND p.plan_id=? AND p.recall_lifecycle='active'", key).fetchone())
        return _extract(data.get("summary"), data.get("original_text"), data.get("reminder"), data.get("title"))
    if module == "tool-card":
        data = _content(db.execute(
            "SELECT v.content_json,v.content_hash FROM tool_cards t JOIN tool_card_versions v "
            "ON v.card_id=t.card_id AND v.version=t.current_version WHERE t.owner_id=? AND t.model_id=? "
            "AND t.card_id=? AND t.lifecycle='active'", key).fetchone())
        return _extract(data.get("reminder"), data.get("purpose"), data.get("canonical_tool_name"))
    return None


_LIMIT = 58  # atlas-summary-result/1, including the ellipsis
_END = re.compile(r"""(?:[。！？!]+|\?(?=[\u3400-\u9fff])|[.?](?=[”’」』》】）)"']*(?:\s|$)))[”’」』》】）)"']*|[\r\n\u2028\u2029]+""")
_CLAUSE = re.compile(r"[，；;]|,(?!\d)")
_ANGLES = str.maketrans("<>", "＜＞")


def _parts(text):
    start = 0
    for match in _END.finditer(text):
        part = text[start:match.end()].strip()
        if part:
            yield part
        start = match.end()
    rest = text[start:].strip()
    if rest:
        yield rest


def _single_line(text):
    # Both the standalone and hosted viewers use the same single-line wire format.
    value = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                    else c for c in text.translate(_ANGLES))
    return " ".join(value.split())


def _brief(text):
    """Prefer a complete sentence, then a self-contained clause, then a short excerpt."""
    best = ""
    for sentence in _parts(text):
        line = _single_line(sentence)
        if 0 < len(line) <= _LIMIT:
            return line
        for clause in _CLAUSE.split(line):
            clause = clause.strip()
            if len(best) < len(clause) <= _LIMIT:
                best = clause
    if best:
        return best
    return reminder_excerpt(_single_line(text), _LIMIT)


def _extract(summary, body, *fallbacks):
    authored = summary.strip() if isinstance(summary, str) else ""
    original = body.strip() if isinstance(body, str) else ""
    # Daily memories and plans default to the first 200 characters of their body.
    if authored and authored != original[:200]:
        line = _brief(authored)
        if line:
            return line
    for source in (original, *fallbacks):
        if isinstance(source, str):
            for part in _parts(source):
                line = _single_line(part)
                if line:
                    if len(line) <= _LIMIT and line.endswith(("…", "...")):
                        return line
                    return _safe_prefix(line, _LIMIT - 1) + "…"
    return None


def read_line(scope: AtlasScope, star_id: str) -> str | None:
    """Read one authorized visible star using one bounded, read-only WAL snapshot."""
    if not isinstance(star_id, str) or not HEX64.fullmatch(star_id):
        return None
    try:
        path = scope.database.resolve(strict=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True,
                                     timeout=1, isolation_level=None)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BYTES)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            deadline = time.monotonic() + 3
            db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
            db.set_authorizer(_authorize)
            target = _lookup(db, scope, star_id)
            if not target:
                return None
            module, identity = target
            db.set_authorizer(_line_authorize)
            return _select(db, module, (scope.owner_id, scope.model_id, identity))
    except (AtlasGrantError, KeyError, ValueError, TypeError,
            RecursionError, OverflowError):
        return None
    except (sqlite3.Error, OSError):
        raise AtlasUnavailable("atlas_unavailable") from None
