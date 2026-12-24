"""Select chat entries from frontend backups without unpacking the archive."""
from __future__ import annotations

import re
import stat
import struct
import unicodedata
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
import zlib

from .chat_deepseek import deepseek_zip
from .chat_frontends import chatbox_zip, polaris_zip
from .chat_sqlite import named_sqlite_archive
from .core import MigrationError, strict_json

DATA_LIMIT = 128 * 1024**2
_PART = re.compile(r"conversations(?:-(\d+))?\.json")


def _check(ok):
    if not ok:
        raise MigrationError("invalid_chat_archive")


def check_json_budget(data):
    # Bound object allocation before decoding very dense JSON in the gateway.
    if data.count(b"{") + data.count(b"[") > 650000 or data.count(b",") > 2000000:
        raise MigrationError("chat_size_limit")


def _contents(archive):
    names, files = set(), {}
    _check(0 < len(archive.filelist) <= 30000)
    for info in archive.filelist:
        name = info.filename.removesuffix("/")
        key = unicodedata.normalize("NFC", name).casefold()
        _check(name and len(name) <= 1024 and info.orig_filename == info.filename
               and "\\" not in name and ":" not in name and name.isprintable()
               and not {"", ".", ".."}.intersection(name.split("/"))
               and key not in names and not info.flag_bits & 1
               and not stat.S_ISLNK(info.external_attr >> 16))
        names.add(key)
        if not info.is_dir() and not name.startswith("__MACOSX/") and name.split("/")[-1] != ".DS_Store":
            files[name] = info
    _check(files)
    prefix = next(iter(files)).split("/")[0] + "/"
    if all(name.startswith(prefix) for name in files) and prefix not in ("database/", "chat_sessions/"):
        files = {name[len(prefix):]: info for name, info in files.items()}
    return files


def _select(archive, read_json):
    files = _contents(archive)
    loaded = {}
    remaining = DATA_LIMIT

    def fetch(paths):
        nonlocal remaining
        for path in sorted(paths):
            if path in loaded:
                continue
            _check(path in files)
            info = files[path]
            _check(info.compress_type in (ZIP_DEFLATED, ZIP_STORED))
            remaining -= info.file_size
            if remaining < 0:
                raise MigrationError("chat_size_limit")
            loaded[path] = archive.read(info)
            if path.endswith((".json", ".jsonl")):
                check_json_budget(loaded[path])
        return {name: loaded[name] for name in paths}

    manifest = {}
    if "manifest.json" in files:
        if files["manifest.json"].file_size > 8 * 1024**2:
            raise MigrationError("chat_size_limit")
        manifest = strict_json(fetch(["manifest.json"])["manifest.json"].decode("utf-8-sig"))
        _check(isinstance(manifest, dict))
    parts = [name for name in files if _PART.fullmatch(name)]
    deep = [n for n in files if re.fullmatch(r"chat_sessions/[^/]+\.json|chat_session_index\.json", n)]
    dbs = {n for n in files if ("/" not in n or n.startswith("database/"))
           and n.lower().endswith((".db", ".sqlite", ".sqlite3"))}
    marker = manifest.get("format")
    _check(sum(map(bool, (parts, deep, dbs, marker in ("chatbox-backup", "polaris-export")))) <= 1)
    if dbs:
        _check(len(dbs) == 1)
        name = next(iter(dbs))
        if name == "rikka_hub.db":
            _check(not {"rikka_hub.db-journal", "rikka_hub-journal"}.intersection(files))
            return named_sqlite_archive("rikka", archive, files)
        _check(name == "database/kelivo.db" and "manifest.json" in files)
        _check(not any(n.startswith((name + "-", "database/kelivo-")) for n in files))
        return named_sqlite_archive("kelivo", archive, files)
    if deep:
        return "DeepSeek", deepseek_zip(fetch(["manifest.json", *deep]))
    if marker == "chatbox-backup":
        paths = [n for n in files if re.fullmatch(r"session\.json|sessions/[^/]+(?:/session)?\.json", n)]
        return "Chatbox", chatbox_zip(fetch(["manifest.json", *paths]))
    if marker == "polaris-export":
        return "Polaris", polaris_zip(fetch(["manifest.json", "stores/chat.json"]))
    generic = not parts
    if parts:
        _check(len(parts) == 1 or "conversations.json" not in parts)
        parts.sort(key=lambda n: int(_PART.fullmatch(n)[1] or 0))
        if len(parts) > 1:
            ids = [int(_PART.fullmatch(n)[1]) for n in parts]
            _check(ids[0] in (0, 1) and ids == list(range(ids[0], ids[0] + len(ids))))
    else:
        # Plain zipped exports (e.g. Operit). Never scan arbitrary settings for chat text.
        parts = [n for n in files if "/" not in n and n.endswith((".json", ".jsonl")) and n != "manifest.json"]
        _check("manifest.json" not in files and len(parts) == 1 and not re.search(
            r"settings|config|preference|token|credentials|providers|secrets", parts[0], re.I))
    label, sessions = "", []
    for path, data in fetch(parts).items():
        kind, rows = read_json(data, path.rsplit(".", 1)[1])
        if generic and kind in ("JSON", "JSONL"):
            _check(re.fullmatch(r"(chat|chats|messages|conversation)([-_].*)?\.jsonl?", path, re.I))
        _check(not label or kind == label)
        label = kind
        sessions.extend(rows)
    return label, sessions


def read_archive(stream, read_json):
    try:
        # Bound the central directory before zipfile builds per-entry Python objects.
        end = stream.seek(0, 2)
        stream.seek(max(0, end - 65557 - 76))
        tail = stream.read()
        offset = tail.rfind(b"PK\x05\x06")
        _check(offset >= 0 and offset + 22 <= len(tail))
        count, size = struct.unpack_from("<HI", tail, offset + 10)
        # Kelivo uses ZIP64 even for small backups. Check the same directory
        # that ZipFile will use, including when the legacy fields are nonzero.
        if offset >= 20 and tail[offset-20:offset-16] == b"PK\x06\x07":
            disk, pos, disks = struct.unpack_from("<IQI", tail, offset - 16)
            _check(offset >= 76 and not disk and disks == 1 and pos == end - len(tail) + offset - 76)
            sig, length, _, _, disk, first, entries, count, size, start = struct.unpack_from(
                "<4sQHHIIQQQQ", tail, offset - 76)
            _check(sig == b"PK\x06\x06" and length == 44 and not disk and not first
                   and entries == count and start + size == pos)
        _check(0 < count <= 30000 and size <= 12 * 1024**2)
        with ZipFile(stream) as archive:
            return _select(archive, read_json)
    except (BadZipFile, zlib.error, UnicodeError, OSError, ValueError, RuntimeError, EOFError, NotImplementedError):
        raise MigrationError("invalid_chat_archive") from None
