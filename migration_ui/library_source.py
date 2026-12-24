"""Read ordinary memory text from exports or an OmbreBrain Dashboard.

The Dashboard protocol and ZIP layout follow OmbreBrain 3.6.14, web/buckets.py,
web/auth.py and ombrebrain/storage/backup_archive.py. Only a record's own
content, original ID and date leave this adapter.
"""
from __future__ import annotations

import base64
from collections import Counter
from contextlib import contextmanager
from io import BytesIO, StringIO
import re
import stat
import time
from urllib.parse import quote
import zipfile
import zlib

from .clients import fetch_source
from .core import MAX_RECORDS, MAX_SOURCE, MigrationError, digest, endpoint, no_secrets, strict_json

_OB_TYPES = {"dynamic", "permanent", "archived", "feel", "plan", "letter"}
_SELF = {"i", "self", "self_model", "self_definition", "self_definition_layer", "module_1",
         "module1", "模块一", "自我定义", "自我定义层", "1"}


class LibraryRecords(list):
    """A list compatible with file imports, with visible exclusion counts."""
    def __init__(self):
        super().__init__()
        self.skipped = Counter()
        self._seen = set()
        self._size = 0

    def add(self, record, index, field="content", *, ob=False):
        if isinstance(record, str):
            record = {"content": record}
            field = "content"
        if not isinstance(record, dict):
            raise MigrationError("json_record_limit_or_shape")
        reason = _exclusion(record)
        if reason:
            self.skipped[reason] += 1
            return
        meta = record.get("metadata") or {}
        bucket_type = meta.get("type", "dynamic")
        if ob and (not isinstance(bucket_type, str) or bucket_type not in _OB_TYPES):
            self.skipped["unsupported"] += 1
            return
        text = record.get(field)
        if not isinstance(text, str):
            raise MigrationError("record_text_missing")
        if not text.strip():
            self.skipped["blank"] += 1
            return
        rid = _scalar(record.get("id", meta.get("id", index)), 256)
        date = next((_scalar(row[k], 96) for row in (record, meta)
                     for k in ("date", "created", "created_at", "timestamp") if row.get(k)), "")
        self._size += len(text.encode("utf-8"))
        if "\0" in text:
            raise MigrationError("binary_source_rejected")
        if self._size > MAX_SOURCE:
            raise MigrationError("source_size_limit")
        if rid in self._seen:
            raise MigrationError("duplicate_record_id")
        self._seen.add(rid)
        self.append({"id": rid, "content": text, "date": date})


def _scalar(value, limit):
    if type(value) not in (int, float, str) or not str(value).strip() or len(str(value)) > limit:
        raise MigrationError("invalid_record_metadata")
    text = str(value)
    if not text.isprintable():
        raise MigrationError("invalid_record_metadata")
    return text


def _exclusion(row):
    # The export envelope, Dashboard index and individual records can all
    # carry protection flags. Follow only explicit metadata, never the body.
    while row is not None:
        if not isinstance(row, dict):
            raise MigrationError("invalid_record_metadata")
        reason = _flags(row)
        if reason:
            return reason
        row = row.get("metadata")
    return None


def _flags(row):
    for field in ("module", "type", "category", "source_tool", "module_id", "layer"):
        value = row.get(field)
        if isinstance(value, (str, int)) and str(value).strip().casefold().replace("-", "_") in _SELF:
            return "self"
    tags = row.get("tags")
    if row.get("i_stage") or (isinstance(tags, (str, list)) and "__i_candidate__" in tags):
        return "self"
    if any(row.get(key) for key in ("deleted_at", "deleted", "dont_surface", "hidden")):
        return "hidden"
    if row.get("locked") or row.get("letter_locked") or row.get("lock_type") not in (None, "", "none"):
        return "locked"
    return None


def _decode(raw):
    if not raw or len(raw) > MAX_SOURCE:
        raise MigrationError("source_size_limit")
    text = raw.decode("utf-8-sig")
    if "\0" in text:
        raise MigrationError("binary_source_rejected")
    return text


def _load_export(raw, fmt, field):
    if fmt == "zip":
        return _read_zip(raw)
    text = _decode(raw)
    if fmt in ("md", "markdown", "txt", "text"):
        return [_markdown(text, required=False) if fmt in ("md", "markdown") else text]
    if fmt in ("jsonl", "ndjson"):
        rows = []
        for line in StringIO(text):
            if line.strip():
                if len(rows) >= MAX_RECORDS:
                    raise MigrationError("json_record_limit_or_shape")
                rows.append(strict_json(line))
        return rows
    if fmt != "json":
        raise MigrationError("unsupported_source_format")
    root = strict_json(text)
    if isinstance(root, dict):
        keys = [k for k in ("memories", "records", "buckets", "items", "results") if k in root]
        if not keys and field in root:
            return [root]
        if len(keys) != 1 or not isinstance(root[keys[0]], list):
            raise MigrationError("json_records_mapping_required")
        if _exclusion(root):
            raise MigrationError("source_has_no_text")
        rows = root[keys[0]]
        if (any(root.get(k) for k in ("next", "has_more", "next_cursor", "next_page"))
                or root.get("total", len(rows)) != len(rows)):
            raise MigrationError("incomplete_source_page")
        return rows
    return root


_HEADER_FIELDS = {"id", "created", "date", "type", "module", "category", "source_tool",
                  "module_id", "layer", "lock_type", "locked", "letter_locked", "i_stage",
                  "deleted", "deleted_at", "dont_surface", "hidden"}


def _markdown(text, *, required=True):
    # Read only the flat scalar fields emitted by python-frontmatter. Never
    # deserialize arbitrary YAML objects, aliases or nested private metadata.
    opening = r"---[ \t]*\r?\n"
    if not required:
        if not re.match(opening, text):
            return text
        lines = StringIO(text)
        next(lines)
        first = next((line.lstrip() for line in lines
                      if line.strip() and not line.lstrip().startswith("#")), "")
        if not re.match(r"""(?:[\w-]+|"[^"]+"|'[^']+')\s*:|\{""", first):
            return text  # A Markdown horizontal rule, not frontmatter.
    header = re.match(opening + r"(.*?)^---[ \t]*(?:\r?\n(?:\r?\n)?|\Z)", text, re.M | re.S)
    if not header:
        raise MigrationError("invalid_bucket_header")
    meta = {}
    for line in header[1].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t", "- ")):
            key, sep, _ = line.lstrip().removeprefix("- ").partition(":")
            if sep and key.strip(" \t'\"") in _HEADER_FIELDS | {"metadata"}:
                raise MigrationError("invalid_bucket_header")
            continue
        key, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[A-Za-z0-9_-]+", key) or key in meta:
            raise MigrationError("invalid_bucket_header")
        if key == "metadata" and value.strip() not in ("null", "~", "{}"):
            raise MigrationError("invalid_bucket_header")
        if key not in _HEADER_FIELDS:
            continue
        value = value.strip()
        if value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        elif value.startswith('"'):
            value = strict_json(value)
        elif not value or value.startswith(("*", "&", "!", "[", "{", "|", ">")) or " #" in value:
            raise MigrationError("invalid_bucket_header")
        elif value in ("false", "null", "~"):
            value = None
        meta[key] = value
    if "__i_candidate__" in header[1]:
        meta["i_stage"] = "candidate"
    return {"metadata": meta, "content": text[header.end():]}


def _read_zip(raw):
    if not raw or len(raw) > MAX_SOURCE:
        raise MigrationError("source_size_limit")
    # Only the manifest and Markdown are inflated. SQLite, media and quoted
    # source evidence remain opaque. No member is extracted to the filesystem.
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            sizes = {}
            for item in archive.infolist():
                name = item.filename
                if (len(sizes) >= 10000 or name in sizes or name != item.orig_filename
                        or "\\" in name or ":" in name or set(name.split("/")) & {"", ".", ".."}
                        or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1
                        or item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)):
                    raise MigrationError("invalid_ombre_zip")
                sizes[name] = item.file_size
            name = "backup_manifest.json"
            if name not in sizes or sizes.pop(name) > MAX_SOURCE:
                raise MigrationError("invalid_ombre_manifest")
            manifest = strict_json(_decode(archive.read(name)))
            if (not isinstance(manifest, dict) or manifest.get("kind") != "ombre-brain-backup"
                    or manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), list)
                    or manifest.get("file_count") != len(sizes) or manifest.get("total_bytes") != sum(sizes.values())):
                raise MigrationError("invalid_ombre_manifest")
            if _exclusion(manifest):
                raise MigrationError("source_has_no_text")
            rows = []
            budget = MAX_SOURCE
            for entry in manifest["files"]:
                path = entry.get("path") if isinstance(entry, dict) else None
                if not isinstance(path, str) or path not in sizes or sizes.pop(path) != entry.get("size"):
                    raise MigrationError("invalid_ombre_manifest")
                if not path.startswith("buckets/") or not path.endswith(".md"):
                    continue
                budget -= entry["size"]
                if budget < 0 or len(rows) >= MAX_RECORDS:
                    raise MigrationError("source_size_limit")
                data = archive.read(path)
                if digest(data) != entry.get("sha256"):
                    raise MigrationError("invalid_ombre_manifest")
                row = _markdown(_decode(data))
                if "id" not in row["metadata"] or "type" not in row["metadata"]:
                    raise MigrationError("invalid_bucket_header")
                if _exclusion(entry):
                    rows.append(entry)  # Count the exclusion without exposing the body.
                    continue
                rows.append(row)
            if sizes:
                raise MigrationError("invalid_ombre_manifest")
            return rows
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError) as exc:
        raise MigrationError("invalid_ombre_zip") from exc


@contextmanager
def _session(transport, base, key, password_login):
    if not isinstance(key, str) or not 1 <= len(key) <= 1024:
        raise MigrationError("invalid_credential")
    if not password_login:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{8,256}", key):
            raise MigrationError("invalid_credential")
        yield key
        return
    response_headers = {}
    session = None
    try:
        try:
            body = transport.request(base + "/auth/login", payload={"password": key},
                                     response_headers=response_headers)
        finally:
            # Even an interrupted response body can leave a session on the server.
            cookie = response_headers.get("Set-Cookie") or response_headers.get("set-cookie") or ""
            session = re.search(r"(?:^|,\s*)ombre_session=([a-zA-Z0-9_-]{8,256})(?:;|$)", cookie)
        if not session or strict_json(_decode(body)) != {"ok": True}:
            raise MigrationError("ombre_login_failed")
        yield session[1]
    finally:
        if session:
            try:
                headers = {"Cookie": "ombre_session=" + session[1]}
                body = transport.request(base + "/auth/logout", headers=headers, payload={})
                if strict_json(_decode(body)) != {"ok": True}:
                    raise MigrationError("ombre_logout_failed")
            except MigrationError as exc:
                raise MigrationError("ombre_logout_failed") from exc


def _read_dashboard(config, transport, records):
    if config.get("read_consent") is not True:
        raise MigrationError("source_read_consent_required")
    base = endpoint(config.get("url", "")).rstrip("/")
    if not base.startswith("https://"):
        raise MigrationError("https_required")
    base = base.removesuffix("/dashboard")
    password_login = config["kind"] == "ombre_password"
    key = config.get("key", "")
    deadline = time.monotonic() + 300

    def read(path):
        if time.monotonic() > deadline:
            raise MigrationError("response_deadline")
        raw = transport.request(base + path, method="GET", headers=headers, limit=MAX_SOURCE)
        return strict_json(_decode(raw))

    with _session(transport, base, key, password_login) as session:
        headers = {"Cookie": "ombre_session=" + session}
        # This endpoint returns one complete list, NOT a page or the full text.
        index = read("/api/buckets?sort=created_asc")
        if not isinstance(index, list) or len(index) > MAX_RECORDS:
            raise MigrationError("json_record_limit_or_shape")
        seen = set()
        for n, entry in enumerate(index):
            if not isinstance(entry, dict):
                raise MigrationError("invalid_ombre_index")
            rid = _scalar(entry.get("id"), 256)
            if "/" in rid or "\\" in rid or rid in {".", ".."} or rid in seen:
                raise MigrationError("invalid_ombre_index")
            seen.add(rid)
            reason = _exclusion(entry)
            if reason:
                records.skipped[reason] += 1
                continue
            detail = read("/api/bucket/" + quote(rid, safe=""))
            if (not isinstance(detail, dict) or detail.get("id") != rid
                    or not isinstance(detail.get("metadata"), dict)):
                raise MigrationError("invalid_ombre_detail")
            records.add(detail, n, ob=True)
        no_secrets(records, (session, key))


def read_library(config, transport) -> LibraryRecords:
    """Return source IDs, dates and original bodies, plus .skipped counts."""
    if not isinstance(config, dict):
        raise MigrationError("unsupported_source_type")
    try:
        result = LibraryRecords()
        kind = config.get("kind")
        if kind in ("ombre", "ombre_password"):
            _read_dashboard(config, transport, result)
        elif kind in ("file", "url"):
            if kind == "file":
                encoded = config.get("base64")
                if not isinstance(encoded, str) or len(encoded) > MAX_SOURCE * 4 // 3 + 8:
                    raise MigrationError("source_size_limit")
                try:
                    raw = base64.b64decode(encoded, validate=True)
                except ValueError as exc:
                    raise MigrationError("source_invalid_upload") from exc
            else:
                if not endpoint(config.get("url", ""), source=True).startswith("https://"):
                    raise MigrationError("https_required")
                raw = fetch_source(config, transport)
            field = config.get("text_field") or "content"
            if not isinstance(field, str) or not re.fullmatch(r"[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]{0,63}", field):
                raise MigrationError("invalid_text_field_mapping")
            fmt = config.get("format")
            rows = _load_export(raw, fmt, field)
            if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_RECORDS:
                raise MigrationError("json_record_limit_or_shape")
            for i, row in enumerate(rows):
                result.add(row, i, field if fmt in ("json", "jsonl", "ndjson") else "content", ob=fmt == "zip")
            no_secrets(result, (config.get("key"),))
        else:
            raise MigrationError("unsupported_source_type")
        if not result:
            raise MigrationError("source_has_no_text")
        return result
    except UnicodeError as exc:
        raise MigrationError("source_must_be_utf8") from exc
