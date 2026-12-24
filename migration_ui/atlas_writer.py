"""Closed projection from an Atlas import entry to ST ordinary memory tools."""
from __future__ import annotations

import unicodedata

from .core import MigrationError, digest, no_secrets, safe_text


_DAILY = frozenset({"emotional_memory", "learning_memory", "planning_memory"})
_FIELDS = frozenset({"category", "content", "title", "summary", "keywords", "date", "tool_name"})


def _keywords(words) -> list[str]:
    if not isinstance(words, list) or not 5 <= len(words) <= 16:
        raise MigrationError("classification_invalid_keywords")
    unique = {}
    for word in words:
        word = safe_text(word, 128).strip()
        folded = unicodedata.normalize("NFKC", word).casefold()
        key = "".join(c for c in folded if not c.isspace() and unicodedata.category(c)[0] != "C")
        if key:
            unique.setdefault(key, word)
    if len(unique) < 5:
        raise MigrationError("classification_invalid_keywords")
    return list(unique.values())


def project(entry: dict, provenance: str) -> tuple[str, dict]:
    """Build fixed MCP arguments. The caller supplies the original library text."""
    if not isinstance(entry, dict) or set(entry) - _FIELDS:
        raise MigrationError("classification_unknown_fields")
    category = entry.get("category")
    if not isinstance(category, str) or category not in _DAILY and category != "tool_guidance":
        raise MigrationError("classification_invalid_category")
    no_secrets([entry, provenance])
    content = safe_text(entry.get("content"), 1_000_000)
    title = safe_text(entry.get("title"), 100).strip()
    summary = safe_text(entry.get("summary"), 1000).strip()
    date = safe_text(entry.get("date", ""), 96, optional=True).strip()
    source = safe_text(provenance, 1500).strip()
    keywords = _keywords(entry.get("keywords"))
    if date:
        summary += f"\n原记录时间：{date}"
    reason = f"外部模型整理迁入。{source}"
    if category in _DAILY:
        if entry.get("tool_name"):
            raise MigrationError("classification_wrong_module_fields")
        # Atlas uses the first sentence of summary in all three modules.
        # Emotional memories have no separate title column.
        return "remember_memory", {
            "module": category, "content": content, "title": title,
            "summary": title + "\n" + summary, "keywords": keywords,
            "source_basis": "reported", "reason": reason,
        }

    name = safe_text(entry.get("tool_name"), 128).strip()
    if name not in content:
        raise MigrationError("tool_name_not_in_source")
    # ST trims tool notes. Preserve significant leading/trailing whitespace
    # inside delimiters for these records only, including the final newline.
    if content != content.strip():
        content = safe_text("【原文】\n" + content + "\n【原文结束】", 1_000_000)
    return "remember_tool_guidance", {
        "tool_name": name, "operation_key": "migration-" + digest(source),
        "reminder": title, "purpose": summary, "call_notes": content,
        "keywords": keywords, "source_type": "external_document",
        "source_ref": source, "confidence": 0, "reason": reason,
    }
