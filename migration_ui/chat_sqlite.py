"""Read the visible text of RikkaHub and Kelivo SQLite chat exports."""
from __future__ import annotations

from contextlib import closing, ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZIP_STORED

from .chat_frontends import is_visible
from .core import MigrationError, strict_json

_MIB = 1024 * 1024
DB_LIMIT = 384 * _MIB
_TEXT_LIMIT = 64 * _MIB
_MANIFEST_LIMIT = 2 * _MIB
_KELIVO = "database/kelivo.db"
_RIKKA = "rikka_hub.db"
_WALS = {"rikka_hub-wal", "rikka_hub.db-wal"}
_BAD = "invalid_chat_sqlite"
_MANIFEST = "invalid_kelivo_manifest"
_WAL = "invalid_chat_wal"
_LIMIT = "source_size_limit"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MEDIA = re.compile(r"\[(?:image|file|audio|video):[^\[\]\r\n]*\]"
                    r"|!\[[^\[\]\r\n]*\](?:\([^()\r\n]*(?:\([^()\r\n]*\)[^()\r\n]*)*\)|\[[^\[\]\r\n]*\])?"
                    r"|<(?:img|audio|video|source|iframe)\b[^<>]*>", re.I)


def _check(ok, code=_BAD):
    if not ok:
        raise MigrationError(code)


def _integer(value, maximum=2**63 - 1, minimum=0):
    return type(value) is int and minimum <= value <= maximum


def _identifier(value):
    return isinstance(value, str) and 1 <= len(value) <= 256 and value.strip() and value.isprintable()


def _json(text, code=_BAD):
    _check(isinstance(text, str), code)
    # Bound the number of objects created by parsing a single large node.
    _check(text.count("[") + text.count("{") + text.count(",") < 250000, _LIMIT)
    try:
        return strict_json(text)
    except MigrationError:
        raise MigrationError(code) from None


def _manifest(raw, size, digest):
    _check(0 < len(raw) <= _MANIFEST_LIMIT, _MANIFEST)
    try:
        doc = _json(raw.decode("utf-8-sig"), _MANIFEST)
        version = doc["formatVersion"]
        _check(doc["format"] == "kelivo-backup" and _integer(version, 3, 2)
               and _integer(doc["minimumReadableFormatVersion"], version, 1)
               and doc["payloadKind"] == "sqlite" and doc["includeChats"] is True, _MANIFEST)
        if version == 3:
            scope = doc["scope"]
            _check(isinstance(scope, dict) and scope.get("chats") is True
                   and all(type(flag) is bool for flag in scope.values()), _MANIFEST)
        db, checksum = doc["database"], doc["entries"][_KELIVO]
        count, messages = db["conversationCount"], db["messageCount"]
        _check(db["entry"] == _KELIVO and _integer(db["schemaVersion"], 3, 3)
               and _integer(db["minimumReadableSchemaVersion"], 3, 1)
               and _integer(count, 10000, 1) and _integer(messages, 1000000)
               and _integer(checksum["bytes"], size, size)
               and isinstance(checksum["sha256"], str)
               and checksum["sha256"].lower() == digest, _MANIFEST)
        return count, messages
    except (KeyError, TypeError, UnicodeError):
        raise MigrationError(_MANIFEST) from None


def _wal_frames(data, wal, length, page_size):
    """Bound the private checkpoint and verify SQLite sees the last commit."""
    header = wal.read(32)
    _check(len(header) == 32 and data[18:20] == b"\x02\x02", _WAL)
    magic, version, size = struct.unpack_from(">III", header)
    _check(magic in (0x377F0682, 0x377F0683) and version == 3007000 and size == page_size
           and (length - 32) % (size + 24) == 0, _WAL)
    last = 0
    for index in range(1, (length - 32) // (size + 24) + 1):
        frame = wal.read(24)
        _check(len(frame) == 24, _WAL)
        page, commit = struct.unpack_from(">II", frame)
        if frame[8:16] != header[16:24]:
            # WAL files can retain pages from the preceding checkpoint cycle.
            _check(last and struct.unpack_from(">I", frame, 8)[0] ==
                   (struct.unpack_from(">I", header, 16)[0] - 1) % 2**32, _WAL)
            break
        _check(0 < page <= DB_LIMIT // size and commit <= DB_LIMIT // size, _WAL)
        if commit:
            last = index
        wal.seek(size, 1)
    _check(last > 0, _WAL)
    return last


def _prepare(db, frames):
    deadline = time.monotonic() + 12
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 12 * _MIB)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 256 * 1024)
    db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 256)
    if hasattr(db, "setconfig"):
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW, False)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    if frames:
        # SQLite checks the WAL frame chain. A damaged tail must not silently
        # turn an older snapshot into a successful import.
        try:
            status = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        except sqlite3.Error:
            raise MigrationError(_WAL) from None
        _check(status == (0, frames, frames), _WAL)
    db.execute("PRAGMA query_only=ON")
    _check(db.execute("PRAGMA query_only").fetchone() == (1,)
           and db.execute("PRAGMA trusted_schema").fetchone() == (0,))


def _columns(db, table, texts, numbers):
    # All table names are constants at the call sites.
    row = db.execute("SELECT type,sql FROM sqlite_schema WHERE name=?", (table,)).fetchone()
    _check(row and row[0] == "table" and row[1].lstrip().upper().startswith("CREATE TABLE"))
    columns = {r[1]: (r[2].upper(), r[6]) for r in db.execute(f"PRAGMA table_xinfo('{table}')")}
    for kind, names in (("TEXT", texts), ("INTEGER", numbers)):
        _check(all(columns.get(name) == (kind, 0) for name in names.split()))
    return columns


def _turn(role, parts, when):
    content = _MEDIA.sub("", "\n".join(parts))
    if not content.strip():
        return None
    _check("\0" not in content)
    return {"role": role, "content": content, "timestamp": when}


def _rikka_turn(raw, selected):
    _check(isinstance(raw, str) and _integer(selected))
    _check(len(raw.encode()) <= 8 * _MIB, _LIMIT)
    versions = _json(raw)
    _check(isinstance(versions, list) and len(versions) <= 1024)
    if not versions and selected == 0:
        return None
    _check(selected < len(versions) and isinstance(versions[selected], dict))
    msg = versions[selected]
    role = msg["role"].lower()
    if not is_visible(msg) or role in ("tool", "system", "developer"):
        return None
    _check(role in ("user", "assistant") and isinstance(msg["parts"], list))
    parts = []
    for part in msg["parts"]:
        _check(isinstance(part, dict))
        if is_visible(part) and str(part.get("type", "")).lower() == "text":
            _check(isinstance(part["text"], str))
            parts.append(part["text"])
    when = msg.get("createdAt")
    if isinstance(when, str) and len(when) <= 64:
        try:
            datetime.fromisoformat(when)
        except ValueError:
            when = None
    elif not _integer(when):
        when = None
    return _turn(role, parts, when)


def _rikka(db):
    fields = _columns(db, "ConversationEntity", "id title", "create_at update_at")
    _columns(db, "message_node", "id conversation_id messages", "node_index select_index")
    if "nodes" in fields:
        _check(fields["nodes"] == ("TEXT", 0))
        _check(not db.execute("SELECT 1 FROM ConversationEntity NOT INDEXED "
                              "WHERE nodes IS NOT NULL AND trim(nodes) NOT IN ('','[]') LIMIT 1").fetchone())
    chats, ids = {}, set()
    for (cid,) in db.execute("SELECT id FROM ConversationEntity NOT INDEXED"):
        _check(_identifier(cid) and cid not in chats)
        _check(len(chats) < 10000, _LIMIT)
        chats[cid] = {}
    sql = "SELECT id,conversation_id,node_index,messages,select_index FROM message_node NOT INDEXED"
    remaining = _TEXT_LIMIT
    for mid, cid, order, raw, selected in db.execute(sql):
        _check(_identifier(mid) and mid not in ids and cid in chats and _integer(order)
               and order not in chats[cid])
        _check(len(ids) < 100000 and len(chats[cid]) < 50000, _LIMIT)
        ids.add(mid)
        turn = _rikka_turn(raw, selected)
        if turn:
            remaining -= len(turn["content"].encode())
            _check(remaining >= 0, _LIMIT)
        chats[cid][order] = turn
    for cid in sorted(chats):
        yield [turn for _, turn in sorted(chats[cid].items()) if turn]


def _kelivo(db, expected):
    _check(db.execute("PRAGMA user_version").fetchone() == (3,))
    _columns(db, "conversation_rows", "id title version_selections_json", "created_at updated_at")
    _columns(db, "message_rows", "id conversation_id role group_id reasoning_segments_json",
             "timestamp version message_order")
    _columns(db, "message_part_rows", "conversation_id revision_id kind payload", "ordinal")
    _columns(db, "message_asset_rows", "conversation_id revision_id asset_id kind", "")
    choices, groups, owners, counts = {}, {}, {}, {}
    selection_bytes = 0
    for cid, raw in db.execute("SELECT id,version_selections_json FROM conversation_rows NOT INDEXED"):
        _check(_identifier(cid) and cid not in choices and isinstance(raw, str))
        size = len(raw.encode())
        selection_bytes += size
        _check(len(choices) < 10000 and size <= 512 * 1024 and selection_bytes <= 8 * _MIB, _LIMIT)
        selected = _json(raw)
        _check(isinstance(selected, dict) and all(_identifier(k) and _integer(v, 2147483647)
                                                 for k, v in selected.items()))
        choices[cid], groups[cid], counts[cid] = selected, {}, 0
    sql = ("SELECT id,conversation_id,role,timestamp,group_id,version,message_order "
           "FROM message_rows NOT INDEXED")
    for mid, cid, role, stamp, group, version, order in db.execute(sql):
        _check(_identifier(mid) and mid not in owners and cid in groups and _integer(order)
               and role in ("user", "assistant", "tool", "system")
               and _integer(stamp, 253402300799999999) and _integer(version, 2147483647)
               and (group is None or _identifier(group)))
        _check(len(owners) < 100000 and counts[cid] < 50000, _LIMIT)
        counts[cid] += 1
        owners[mid] = cid
        versions = groups[cid].setdefault(group or mid, {})
        _check(version not in versions)
        versions[version] = (order, mid, role, stamp)
    if expected:
        _check(expected == (len(choices), len(owners)), _MANIFEST)
    sql = "SELECT conversation_id,revision_id FROM message_asset_rows NOT INDEXED"
    for i, (cid, mid) in enumerate(db.execute(sql)):
        _check(i < 100000, _LIMIT)
        _check(mid in owners and owners[mid] == cid)

    # A later revision still occupies the group's first position in the chat.
    selected, texts = {}, {}
    for cid, chat in groups.items():
        visible = {}
        for group, versions in chat.items():
            index = choices[cid].get(group)
            if index is None:
                _check(len(versions) == 1)
                index = next(iter(versions))
            order = min(t[0] for t in versions.values())
            _check(index in versions and order not in visible and len({t[2] for t in versions.values()}) == 1)
            _, mid, role, stamp = versions[index]
            visible[order] = (mid, role, stamp)
            if role in ("user", "assistant"):
                texts[mid] = []
        selected[cid] = visible
    del groups, choices
    ordinals, remaining = {}, _TEXT_LIMIT
    sql = ("SELECT conversation_id,revision_id,ordinal,kind,CASE WHEN kind COLLATE BINARY='text' "
           "THEN payload END FROM message_part_rows NOT INDEXED")
    for i, (cid, mid, ordinal, kind, payload) in enumerate(db.execute(sql)):
        _check(i < 300000, _LIMIT)
        _check(mid in owners and owners[mid] == cid and _integer(ordinal) and _identifier(kind))
        seen = ordinals.setdefault(mid, set())
        _check(ordinal not in seen and len(seen) < 256)
        seen.add(ordinal)
        if mid in texts and kind == "text":
            _check(isinstance(payload, str))
            remaining -= len(payload.encode()) + int(bool(texts[mid]))
            _check(remaining >= 0, _LIMIT)
            texts[mid].append((ordinal, payload))
    for cid in sorted(selected):
        turns = []
        for _, (mid, role, stamp) in sorted(selected[cid].items()):
            if mid in texts:
                when = (_EPOCH + timedelta(microseconds=stamp)).isoformat()
                turn = _turn(role, (text for _, text in sorted(texts.pop(mid))), when)
                if turn:
                    turns.append(turn)
        yield turns


def _read(kind, path, size, wal_size, expected):
    with path.open("rb") as db_file:
        header = db_file.read(100)
    _check(header.startswith(b"SQLite format 3\0") and len(header) == 100)
    page_size = int.from_bytes(header[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    _check(512 <= page_size <= 65536 and page_size & (page_size - 1) == 0 and size % page_size == 0)
    frames = 0
    if wal_size:
        with path.with_name("chat.db-wal").open("rb") as wal:
            frames = _wal_frames(header, wal, wal_size, page_size)
    uri = path.as_uri() + ("?mode=rw" if frames else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        _prepare(db, frames)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE "
                  "name IN ('ConversationEntity','message_node','conversation_rows','message_rows')")}
        if tables == {"ConversationEntity", "message_node"} and kind in ("rikka", "sqlite"):
            label, sessions = "RikkaHub", _rikka(db)
        elif tables == {"conversation_rows", "message_rows"} and kind in ("kelivo", "sqlite"):
            label, sessions = "Kelivo", _kelivo(db, expected)
        else:
            raise MigrationError(_BAD)
        result = [session for session in sessions if session]
        _check(result, "source_has_no_text")
        return label, result


def _copy(source, path, limit, expected=None, checksum=None):
    """Bound actual bytes as well as the ZIP directory's declared size."""
    size = 0
    with path.open("xb") as output:
        while chunk := source.read(min(256 * 1024, limit - size + 1)):
            size += len(chunk)
            _check(size <= limit, _LIMIT)
            if checksum is not None:
                checksum.update(chunk)
            output.write(chunk)
    _check(expected is None or size == expected)
    return size


def _staged(kind, database, wal=None, manifest=None, *, db_size=None, wal_size=None):
    # Fixed names inside a private directory. Only this copy may be checkpointed.
    try:
        with tempfile.TemporaryDirectory(prefix="st-chat-") as private:
            path = Path(private) / "chat.db"
            checksum = hashlib.sha256() if manifest is not None else None
            size = _copy(database, path, DB_LIMIT, db_size, checksum)
            expected = _manifest(manifest, size, checksum.hexdigest()) if manifest is not None else None
            extra = 0 if wal is None else _copy(wal, path.with_name("chat.db-wal"), DB_LIMIT - size, wal_size)
            return _read(kind, path, size, extra, expected)
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        raise MigrationError(_BAD) from None


def _members(kind, files):
    if kind == "rikka":
        sidecars = _WALS.intersection(files)
        _check(len(sidecars) <= 1, _WAL)
        _check(_RIKKA in files)
        return _RIKKA, next(iter(sidecars), None)
    _check(kind == "kelivo" and _KELIVO in files and "manifest.json" in files, _MANIFEST)
    return _KELIVO, None


def named_sqlite_archive(kind, archive, files):
    """Read just the selected database, WAL and manifest from a validated ZIP index."""
    db, wal = _members(kind, files)
    paths = [db] + ([wal] if wal else [])
    _check(sum(files[name].file_size for name in paths) <= DB_LIMIT, _LIMIT)
    if kind == "kelivo":
        paths.append("manifest.json")
        _check(0 < files["manifest.json"].file_size <= _MANIFEST_LIMIT, _MANIFEST)
    _check(all(files[name].compress_type in (ZIP_DEFLATED, ZIP_STORED) for name in paths),
           "invalid_chat_archive")
    with ExitStack() as stack:
        def member(name):
            return stack.enter_context(archive.open(files[name]))
        manifest = member("manifest.json").read(_MANIFEST_LIMIT + 1) if kind == "kelivo" else None
        return _staged(kind, member(db), member(wal) if wal else None, manifest,
                       db_size=files[db].file_size, wal_size=files[wal].file_size if wal else None)


def named_sqlite_stream(stream):
    """Identify a standalone SQLite snapshot by schema, leaving the caller's stream open."""
    return _staged("sqlite", stream)


def sqlite_sessions(kind, files):
    """Return one chronological list of visible turns per nonempty conversation."""
    return named_sqlite(kind, files)[1]


def named_sqlite(kind, files):
    """Compatibility entry point for callers with already materialized bytes."""
    _check(isinstance(files, dict) and files and all(isinstance(v, bytes) for v in files.values()))
    if kind == "sqlite":
        _check(len(files) == 1)
        return named_sqlite_stream(BytesIO(next(iter(files.values()))))
    db, wal = _members(kind, files)
    if kind == "rikka":
        _check(set(files) == {_RIKKA} | _WALS.intersection(files))
    else:
        _check(set(files) == {_KELIVO, "manifest.json"}, _MANIFEST)
    return _staged(kind, BytesIO(files[db]), BytesIO(files[wal]) if wal else None, files.get("manifest.json"))
