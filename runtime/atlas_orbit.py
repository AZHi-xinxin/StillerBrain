"""Read-only orbit projection bound to the same visible atlas and active self model."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3

from .atlas_line import _parts, _single_line
from .atlas_metadata import AtlasMetadataReader, AtlasUnavailable, MAX_STARS, _authorize, _json, _opaque
from .self_content import stable_view
from .self_revision import _sha256


SCHEMA = "orbis.st.atlas-orbit/1"
MAX_LINE = 4096
_COLUMNS = {
    "self_models": {"owner_id", "model_id", "active_revision_id"},
    "self_model_revisions": {"model_id", "revision_id", "content_json", "content_hash"},
    "injection_control_state": {"owner_id", "model_id", "scope", "mode"},
    "memory_consolidations": {"owner_id", "model_id", "target_module", "target_id", "created_at"},
    "memory_consolidation_sources": {"owner_id", "model_id", "target_module", "target_id", "source_module", "source_id"},
}


def _orbit_authorize(action, table, column, database, source):
    if source is None and ((action == sqlite3.SQLITE_READ and database == "main"
                            and column in _COLUMNS.get(table, ()))
                           or (action == sqlite3.SQLITE_FUNCTION and column == "count")):
        return sqlite3.SQLITE_OK
    return _authorize(action, table, column, database, source)


def first_sentence(text: str) -> str:
    # Normalize the first segment before applying word-boundary punctuation again.
    # A zero-width separator after an English full stop becomes a space.
    value = next(_parts(_single_line(next(_parts(text), ""))), "")
    return value if len(value) <= MAX_LINE else value[:MAX_LINE - 1].rstrip() + "…"


# Self revisions use canonical JSON. Restore the order of the onboarding fields
# and give an entry's definition precedence over its index terms.
_FIELDS = ("name_and_identity", "personality_foundation", "expression_style",
           "behavioral_principles", "core_identity_anchors", "self_revision_safety_prompt",
           "definition", "定义", "text", "正文", "content", "内容", "original_text")
_INDEX_FIELDS = {"keywords", "关键词", "aliases", "别名", "summary", "摘要", "title", "标题"}


def _paragraphs(value):
    if isinstance(value, str):
        yield from (line for line in value.splitlines() if line.strip())
    elif isinstance(value, list):
        for item in value:
            yield from _paragraphs(item)
    elif isinstance(value, dict):
        found = False
        ordered = [key for key in _FIELDS if key in value]
        ordered.extend(key for key in value if key not in _FIELDS and key not in _INDEX_FIELDS)
        for key in ordered:
            for part in _paragraphs(value[key]):
                found = True
                yield part
        if not found:
            for key in ("summary", "摘要", "title", "标题", "keywords", "关键词", "aliases", "别名"):
                if key in value:
                    yield from _paragraphs(value[key])


def _identity(db, scope):
    row = db.execute("""
        SELECT r.content_json,r.content_hash FROM self_models m
        JOIN self_model_revisions r
          ON m.active_revision_id=r.revision_id AND m.model_id=r.model_id
        WHERE m.owner_id=? AND m.model_id=?
    """, (scope.owner_id, scope.model_id)).fetchone()
    if row is None:
        return [], False
    content = json.loads(row[0])
    if _sha256(content) != row[1]:
        raise AtlasUnavailable()
    fields = stable_view(content, thought_enabled=False)
    parts = [fields.pop("active_identity_capsule"), fields.pop("boot_anchor"), fields]
    lines = []
    for paragraph in _paragraphs(parts):
        line = first_sentence(paragraph)
        if line:
            if len(lines) == 5:
                return lines, True
            lines.append(line)
    return lines, False


def _millis(raw):
    if raw is None:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            value = (dt - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)
            if 0 <= value < 253402271999999:
                return value
    except (ValueError, TypeError, OverflowError, AttributeError):
        pass
    return None


def _merges(db, scope, ids):
    rows = db.execute("""
        SELECT c.target_module,c.target_id,c.created_at,COUNT(DISTINCT s.source_id)
        FROM memory_consolidations c
        JOIN memory_consolidation_sources s
          ON s.owner_id=c.owner_id AND s.model_id=c.model_id
         AND s.target_module=c.target_module AND s.target_id=c.target_id
         AND s.source_module=c.target_module
        WHERE c.owner_id=? AND c.model_id=?
        GROUP BY c.target_module,c.target_id,c.created_at
        HAVING COUNT(DISTINCT s.source_id)>=2
        ORDER BY julianday(c.created_at) DESC,c.target_module,c.target_id
    """, (scope.owner_id, scope.model_id))
    for module, raw_id, when, count in rows:
        name = _opaque(scope, "planning" if module == "plan" else module, raw_id)
        if name in ids:
            yield {"id": name, "t": _millis(when), "count": count}


def _policy(db, scope):
    # Match onboarding._short_term_policy without the INSERT OR IGNORE in effective_mode.
    from .injection_control import InjectionControlStore
    modes = dict(db.execute("""
        SELECT scope,mode FROM injection_control_state WHERE owner_id=? AND model_id=?
          AND scope IN ('global','emotional_memory')
    """, (scope.owner_id, scope.model_id)))
    return all(modes.get(k, InjectionControlStore._default_mode(k)) == "enabled"
               for k in ("global", "emotional_memory"))


class AtlasOrbitReader(AtlasMetadataReader):
    def _snapshot(self, db):
        # One read transaction: active star membership, effective settings and active revision.
        tables = {name for name, kind in db.execute(
            "SELECT name,type FROM sqlite_master WHERE name IN (" + ",".join("?" for _ in _COLUMNS) + ")",
            tuple(_COLUMNS)) if kind == "table"}
        ids = set()
        if {"memory_consolidations", "memory_consolidation_sources"} <= tables:
            ids = {x["id"] for x in json.loads(super()._snapshot(db))["stars"]}
        db.set_authorizer(_orbit_authorize)
        merges = list(_merges(db, self.scope, ids)) if ids else []
        lines, more = [], False
        if {"self_models", "self_model_revisions"} <= tables:
            lines, more = _identity(db, self.scope)
        enabled = "injection_control_state" in tables and _policy(db, self.scope)
        return _json({"identity": lines, "identityMore": more, "merges": merges,
                      "subject": [self.scope.owner_id, self.scope.model_id] if enabled else None})


def validate_host(result):
    if set(result) != {"identity", "identityMore", "merges", "subject"}:
        raise AtlasUnavailable()
    subject = result["subject"]
    if subject is not None and (not isinstance(subject, list) or len(subject) != 2 or not all(
            isinstance(x, str) and 0 < len(x) <= 256 and x.strip() == x for x in subject)):
        raise AtlasUnavailable()
    identity, merges = result["identity"], result["merges"]
    if (type(result["identityMore"]) is not bool or not isinstance(identity, list)
            or len(identity) > 5 or not isinstance(merges, list) or len(merges) > MAX_STARS):
        raise AtlasUnavailable()
    for line in identity:
        if not isinstance(line, str) or not line or len(line) > MAX_LINE or first_sentence(line) != line:
            raise AtlasUnavailable()
    seen = set()
    for event in merges:
        if (not isinstance(event, dict) or set(event) != {"id", "t", "count"}
                or not isinstance(event["id"], str) or not re.fullmatch("[0-9a-f]{64}", event["id"])
                or event["id"] in seen or type(event["count"]) is not int or event["count"] < 2
                or event["t"] is not None and (type(event["t"]) is not int or not 0 <= event["t"] < 253402271999999)):
            raise AtlasUnavailable()
        seen.add(event["id"])
