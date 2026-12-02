"""AI-authored, owner-scoped recognition of people; no model or scheduler.

Names are lookup hints, never identities or permission claims. Current cards
are independent of self revision; immutable versions preserve earlier prose.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import unicodedata
from typing import Any, Mapping
from uuid import uuid4

from .credential_guard import contains_credential_or_secret
from .execution_binding import assert_bound_execution, expected_execution_wake
from .facet_selection import _fold, _occurs
from .ordinary_access import current_ordinary_access
from .self_content import text

PEOPLE_SCOPE = "people_memory"
PEOPLE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS people_memory_cards (
        owner_id TEXT NOT NULL, model_id TEXT NOT NULL, person_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1), content_json TEXT NOT NULL,
        deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,model_id,person_id))""",
    """CREATE TABLE IF NOT EXISTS people_memory_versions (
        owner_id TEXT NOT NULL, model_id TEXT NOT NULL, person_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1), content_json TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('create','update','delete')),
        wake_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,model_id,person_id,version))""",
    """CREATE INDEX IF NOT EXISTS people_memory_active
        ON people_memory_cards(owner_id,model_id,deleted,person_id)""",
    """CREATE TRIGGER IF NOT EXISTS people_memory_versions_no_update
        BEFORE UPDATE ON people_memory_versions
        BEGIN SELECT RAISE(ABORT,'people_memory_versions_append_only'); END""",
    """CREATE TRIGGER IF NOT EXISTS people_memory_versions_no_delete
        BEFORE DELETE ON people_memory_versions
        BEGIN SELECT RAISE(ABORT,'people_memory_versions_append_only'); END""",
)
PEOPLE_SCHEMA_OBJECTS = {
    "tables": ["people_memory_cards", "people_memory_versions"],
    "indices": ["people_memory_active", "sqlite_autoindex_people_memory_cards_1",
                "sqlite_autoindex_people_memory_versions_1"],
    "triggers": ["people_memory_versions_no_update", "people_memory_versions_no_delete"],
}
# These may be saved as authored aliases, but a generic reference alone does not
# identify a person. Even one candidate is shown for selection, never inferred.
GENERIC_REFERENCES = frozenset(_fold(x) for x in (
    "我", "你", "您", "他", "她", "它", "他们", "她们", "我们", "你们", "对方",
    "朋友", "老师", "同事", "家人", "恋人", "爱人", "TA", "he", "she", "they",
    "him", "her", "them", "you", "friend", "teacher", "partner"))


def _person_reference_occurs(query, term):
    """A one-Han name needs explicit boundaries, not Chinese word guessing.

    Inputs are already NFKC/casefolded. Longer names retain the existing
    lexical rules; generic references still produce candidates only. Explicit
    read/search selectors do not use this automatic-projection guard.
    """
    single_han = len(term) == 1 and unicodedata.name(term, "").startswith(
        ("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))
    if not single_han or term in GENERIC_REFERENCES:
        return _occurs(query, term)

    def boundary(index):
        if index < 0 or index >= len(query):
            return True
        char = query[index]
        category = unicodedata.category(char)
        # An underscore/connector, combining mark, hidden format character,
        # letter or number does not turn an embedded character into a name.
        return char.isspace() or (category.startswith("P") and category != "Pc")

    return any(char == term and boundary(index - 1) and boundary(index + 1)
               for index, char in enumerate(query))


class PeopleMemoryError(ValueError):
    """Content-free error code."""


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise PeopleMemoryError("people_invalid_json") from None


def estimate_tokens(value):
    value = value if isinstance(value, str) else canonical(value)
    ascii_count = sum(ord(c) < 128 for c in value)
    return max(1, (ascii_count + 3) // 4 + len(value) - ascii_count)


def initialize_people_schema(connection):
    """Only new empty objects, without executescript's implicit transaction commit."""
    assert_bound_execution(connection)
    for statement in PEOPLE_SCHEMA:
        connection.execute(statement)
    assert_bound_execution(connection)


def _identity(owner_id, model_id):
    if any(not isinstance(x, str) or not x.strip() for x in (owner_id, model_id)):
        raise PeopleMemoryError("people_identity_required")
    expected_execution_wake(owner_id=owner_id, model_id=model_id)
    return owner_id, model_id


def _page(offset, limit, maximum):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= maximum:
        raise PeopleMemoryError("people_invalid_page")


def _body(content):
    return text(content["understanding"])


def _full_view(base, field, content):
    # Keep the existing no-extra representation byte-for-byte. With extra,
    # authored JSON stays structured instead of becoming a JSON-inside-string.
    if content.get("extra") is not None:
        return {**base, field: content["understanding"], "extra": content["extra"]}
    return {**base, field: _body(content)}


def _metadata(row, content=None):
    content = content or json.loads(row["content_json"])
    summary = content.get("summary")
    full = ({"understanding": content["understanding"], "extra": content["extra"]}
            if content.get("extra") is not None else _body(content))
    fallback = not isinstance(summary, str) or not summary.strip()
    return {"person_id": row["person_id"], "person_ref": f'person://{row["person_id"]}@{row["version"]}',
            "version": row["version"], "name": content["name"], "aliases": content["aliases"],
            "summary": summary, "pinned": content["pinned"], "updated_at": row["updated_at"],
            "estimated_full_tokens": estimate_tokens(full),
            "estimated_pinned_tokens": estimate_tokens(full if fallback else summary) if content["pinned"] else 0,
            "pinned_uses_full_text": content["pinned"] and fallback}


class PeopleMemoryStore:
    def __init__(self, database):
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            initialize_people_schema(connection)

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        try:
            with connection:
                assert_bound_execution(connection)
                yield connection
                assert_bound_execution(connection)
        finally:
            connection.close()

    @staticmethod
    def _rows(connection, identity):
        return connection.execute("SELECT * FROM people_memory_cards WHERE owner_id=? AND model_id=? "
            "AND deleted=0 ORDER BY person_id", identity).fetchall()

    @staticmethod
    def _resolve(rows, person_id=None, selector=None):
        if person_id is not None:
            matches = [r for r in rows if r["person_id"] == person_id]
        elif isinstance(selector, str) and selector.strip():
            matches = [r for r in rows if r["person_id"] == selector]
            if not matches:
                folded = _fold(selector.strip())
                matches = [r for r in rows if any(_fold(s.strip()) == folded
                    for s in [json.loads(r["content_json"])["name"], *json.loads(r["content_json"])["aliases"]])]
                if folded in GENERIC_REFERENCES and matches:
                    return None, {"decision": "ambiguous", "candidates": [_metadata(r) for r in matches],
                                  "reason": "generic_reference_requires_person_id"}
        else:
            matches = []
        if len(matches) == 1:
            return matches[0], None
        return None, {"decision": "ambiguous" if matches else "not_found",
                      "candidates": [_metadata(r) for r in matches]}

    def search(self, *, owner_id, model_id, query="", pinned=None, offset=0, limit=20):
        identity = _identity(owner_id, model_id)
        _page(offset, limit, 100)
        if not isinstance(query, str) or (pinned is not None and type(pinned) is not bool):
            raise PeopleMemoryError("people_invalid_patch")
        with self._connect() as connection:
            connection.execute("BEGIN")
            items = [_metadata(r) for r in self._rows(connection, identity)]
        folded = _fold(query.strip())
        items = [item for item in items if (pinned is None or item["pinned"] == pinned) and
                 (not folded or any(folded in _fold(s) for s in [item["name"], *item["aliases"]]))]
        items.sort(key=lambda item: (not item["pinned"], _fold(item["name"]), item["person_id"]))
        page = items[offset:offset + limit]
        return {"decision": "listed", "items": page, "page": {"offset": offset, "limit": limit,
            "total": len(items), "has_more": offset + len(page) < len(items),
            "next_offset": offset + len(page) if offset + len(page) < len(items) else None},
            "cost_kind": "estimate_not_provider_usage"}

    def read(self, *, owner_id, model_id, person_id=None, selector=None, offset=0, limit=4000):
        identity = _identity(owner_id, model_id)
        _page(offset, limit, 100000)
        with self._connect() as connection:
            connection.execute("BEGIN")
            row, refusal = self._resolve(self._rows(connection, identity), person_id, selector)
            if refusal is not None:
                return refusal
            content = json.loads(row["content_json"])
            body = _body(content)
            piece = body[offset:offset + limit]
            item = {**_metadata(row, content), "understanding_text": piece,
                    "understanding_format": "text" if isinstance(content["understanding"], str) else "json"}
            total, consumed = len(body), len(piece)
            if content.get("extra") is not None:
                # One existing cursor walks body first, then extra. Keep both
                # fragments separate, including empty extra fragments on early pages.
                extra = canonical(content["extra"])
                fragment = extra[max(0, offset - len(body)):max(0, offset + limit - len(body))]
                item.update(extra_text=fragment, extra_format="json")
                total += len(extra)
                consumed += len(fragment)
            return {"decision": "read", "item": item,
                "page": {"offset": offset, "limit": limit, "total_characters": total,
                    "has_more": offset + consumed < total, "complete": offset == 0 and consumed == total,
                    "next_offset": offset + consumed if offset + consumed < total else None},
                "cost_kind": "estimate_not_provider_usage"}

    @staticmethod
    def _validate_patch(patch, previous=None):
        fields = {"name", "understanding", "aliases", "summary", "pinned", "extra"}
        if not isinstance(patch, Mapping) or set(patch) - fields:
            raise PeopleMemoryError("people_invalid_patch")
        content = {"aliases": [], "summary": None, "pinned": False, **(previous or {}), **dict(patch)}
        if not isinstance(content.get("name"), str) or not content["name"].strip():
            raise PeopleMemoryError("people_name_required")
        if content.get("understanding") is None or (isinstance(content["understanding"], str) and not content["understanding"].strip()):
            raise PeopleMemoryError("people_understanding_required")
        if not isinstance(content["aliases"], list) or any(not isinstance(x, str) or not x.strip() for x in content["aliases"]):
            raise PeopleMemoryError("people_invalid_aliases")
        if content["summary"] is not None and not isinstance(content["summary"], str):
            raise PeopleMemoryError("people_invalid_summary")
        if type(content["pinned"]) is not bool:
            raise PeopleMemoryError("people_invalid_pinned")
        canonical(content)
        return content

    @staticmethod
    def _authorize(connection, identity, write_context_ref, onboarding, value):
        access = current_ordinary_access(owner_id=identity[0], model_id=identity[1], scope=PEOPLE_SCOPE)
        if access is None:
            raise PeopleMemoryError("authenticated_authoring_context_required")
        if write_context_ref and write_context_ref != access["write_context_ref"]:
            raise PeopleMemoryError("write_context_binding_mismatch")
        expected_execution_wake(owner_id=identity[0], model_id=identity[1], explicit=access["wake_id"])
        assert_bound_execution(connection)
        if contains_credential_or_secret(value) or (onboarding is not None and onboarding._contains_protected_value(
                connection, owner_id=identity[0], model_id=identity[1], value=value)):
            raise PeopleMemoryError("credential_or_secret_detected")
        return access

    def save(self, *, owner_id, model_id, patch, person_id=None, selector=None, write_context_ref="", onboarding=None):
        identity = _identity(owner_id, model_id)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            access = self._authorize(connection, identity, write_context_ref, onboarding, patch)
            row = None
            if person_id is not None or selector is not None:
                row, refusal = self._resolve(self._rows(connection, identity), person_id, selector)
                if refusal is not None:
                    return refusal
            previous = json.loads(row["content_json"]) if row is not None else None
            content = self._validate_patch(patch, previous)
            self._authorize(connection, identity, write_context_ref, onboarding, content)
            if previous == content:
                return {"decision": "saved", "state_changed": False, "item": _metadata(row),
                        "cost_kind": "estimate_not_provider_usage"}
            person_id = row["person_id"] if row is not None else "person_" + uuid4().hex
            version = row["version"] + 1 if row is not None else 1
            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            encoded = canonical(content)
            connection.execute("INSERT INTO people_memory_versions VALUES (?,?,?,?,?,?,?,?)",
                (*identity, person_id, version, encoded, "update" if row is not None else "create", access["wake_id"], now))
            connection.execute("INSERT INTO people_memory_cards VALUES (?,?,?,?,?,0,?,?) "
                "ON CONFLICT(owner_id,model_id,person_id) DO UPDATE SET version=excluded.version,content_json=excluded.content_json,updated_at=excluded.updated_at",
                (*identity, person_id, version, encoded, row["created_at"] if row is not None else now, now))
            saved = connection.execute("SELECT * FROM people_memory_cards WHERE owner_id=? AND model_id=? AND person_id=?",
                (*identity, person_id)).fetchone()
            item = _metadata(saved, content)
            return {"decision": "saved", "state_changed": True, "item": item,
                "cost_kind": "estimate_not_provider_usage", "automatic_projection": "next_new_wake",
                "summary_note": "置顶未写概述，下轮使用全文；可自行补概述降低上下文成本。" if item["pinned_uses_full_text"] else None}

    def delete(self, *, owner_id, model_id, person_id=None, selector=None, write_context_ref="", onboarding=None):
        identity = _identity(owner_id, model_id)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            access = self._authorize(connection, identity, write_context_ref, onboarding, None)
            row, refusal = self._resolve(self._rows(connection, identity), person_id, selector)
            if refusal is not None:
                return refusal
            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            version = row["version"] + 1
            connection.execute("INSERT INTO people_memory_versions VALUES (?,?,?,?,?,?,?,?)",
                (*identity, row["person_id"], version, row["content_json"], "delete", access["wake_id"], now))
            connection.execute("UPDATE people_memory_cards SET deleted=1,version=?,updated_at=? WHERE owner_id=? AND model_id=? AND person_id=?",
                (version, now, *identity, row["person_id"]))
            return {"decision": "deleted", "state_changed": True, "person_id": row["person_id"],
                    "version": version, "historical_memories_changed": False, "automatic_projection": "next_new_wake"}

    def project(self, connection, *, owner_id, model_id, query=""):
        """Freeze deterministic content in the caller's existing prepare transaction.
        Receipt describes prepared projection, never claims confirmed delivery.
        """
        identity = _identity(owner_id, model_id)
        rows = self._rows(connection, identity)
        if not rows:
            return {}
        cards = {r["person_id"]: (r, json.loads(r["content_json"])) for r in rows}
        terms = {}
        for key, (_, card) in cards.items():
            for term in [card["name"], *card["aliases"]]:
                folded = _fold(term.strip())
                terms.setdefault(folded, set()).add(key)
        hits, ambiguous = set(), []
        folded_query = _fold(query if isinstance(query, str) else "")
        for term in sorted(terms):
            if not term or not _person_reference_occurs(folded_query, term):
                continue
            keys = sorted(terms[term])
            if len(keys) == 1 and term not in GENERIC_REFERENCES:
                hits.add(keys[0])
            else:
                ambiguous.append({"reference": term, "candidates": [
                    {"person_id": key, "name": cards[key][1]["name"], "aliases": cards[key][1]["aliases"]} for key in keys]})
        pinned, details, receipt = [], [], []
        groups = {kind: {"count": 0, "estimated_tokens": 0, "items": []}
                  for kind in ("pinned", "matched")}
        for key in sorted(cards):
            row, card = cards[key]
            base = {"person_id": key, "name": card["name"]}
            meta = _metadata(row, card)
            forms, cost = [], 0
            if card["pinned"]:
                view = (_full_view(base, "recognition", card) if meta["pinned_uses_full_text"]
                        else {**base, "recognition": card["summary"]})
                pinned.append(view)
                forms.append("pinned_full" if meta["pinned_uses_full_text"] else "pinned_summary")
                view_cost = estimate_tokens(view)
                cost += view_cost
                groups["pinned"]["items"].append({**base, "form": forms[-1], "estimated_tokens": view_cost})
            if key in hits and not (card["pinned"] and meta["pinned_uses_full_text"]):
                view = _full_view(base, "understanding", card)
                details.append(view)
                forms.append("matched_full")
                view_cost = estimate_tokens(view)
                cost += view_cost
                groups["matched"]["items"].append({**base, "form": "matched_full", "estimated_tokens": view_cost})
            if forms:
                receipt.append({"person_id": key, "version": row["version"], "forms": forms,
                                "estimated_tokens": cost, "complete_authored_form": True,
                                "body_included": "pinned_full" in forms or "matched_full" in forms})
        if not pinned and not details and not ambiguous:
            return {}
        for group in groups.values():
            group["count"] = len(group["items"])
            group["estimated_tokens"] = sum(item["estimated_tokens"] for item in group["items"])
        ambiguous_cost = estimate_tokens(ambiguous) if ambiguous else 0
        groups["ambiguous"] = {"reference_count": len(ambiguous), "estimated_tokens": ambiguous_cost}
        return {"presentation_version": 2, "pinned": pinned, "details": details, "ambiguous": ambiguous,
            "receipt": {"state": "prepared_projection_not_delivery", "items": receipt,
                "estimated_tokens": sum(x["estimated_tokens"] for x in receipt) + ambiguous_cost,
                "ambiguous_candidate_estimated_tokens": ambiguous_cost,
                "cost_kind": "estimate_not_provider_usage", "truncated_projection": False,
                "summary_only_count": sum(not x["body_included"] for x in receipt),
                "unmatched_unpinned_count": sum(not card["pinned"] and key not in hits for key, (_, card) in cards.items()),
                "groups": groups, "unique_people_count": len(receipt)}}


def pinned_context_text(dynamic):
    pinned = dynamic.get("people_memory", {}).get("pinned", [])
    return canonical({"我眼中的人（置顶）": pinned}) if pinned else ""


def people_dynamic_text(dynamic):
    people = dynamic.get("people_memory", {})
    # Old snapshots are hash-bound. Their absent version must retain the exact
    # old labels and omit the new model-visible receipt, including on restart.
    grouped = type(people.get("presentation_version")) is int and people["presentation_version"] == 2
    result = {}
    if people.get("details"):
        result["本轮匹配的人物（补充）" if grouped else "我眼中的人"] = people["details"]
    if people.get("ambiguous"):
        result["人物候选（须选明确ID，不猜指代）"] = people["ambiguous"]
    if grouped:
        receipt = people["receipt"]
        groups = receipt["groups"]
        # Explicit whitelist: no host delivery state, timestamps, capabilities,
        # authored prose or permission information is copied into this receipt.
        model_groups = {}
        for kind in ("pinned", "matched"):
            group = groups[kind]
            model_groups[kind] = {
                "count": group["count"], "estimated_tokens": group["estimated_tokens"],
                "items": [{key: item[key] for key in ("person_id", "name", "form", "estimated_tokens")}
                          for item in group["items"]],
            }
        model_groups["ambiguous"] = {key: groups["ambiguous"][key]
                                     for key in ("reference_count", "estimated_tokens")}
        result["人物分组回执"] = {
            "groups": model_groups, "unique_people_count": receipt["unique_people_count"],
            "estimated_tokens": receipt["estimated_tokens"],
            "estimate_note": "仅人物资料投影估算，不含分组回执和外层提示，非供应商用量",
            "group_note": "本轮匹配为补充，置顶分组保持",
        }
    return canonical(result) if result else ""


def people_receipt(dynamic):
    return dynamic.get("people_memory", {}).get("receipt")
