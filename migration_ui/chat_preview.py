"""One short-lived, human-selected set of chat turns per gateway."""
from __future__ import annotations

from datetime import timezone
import shutil
from tempfile import SpooledTemporaryFile, gettempdir
import threading
import time
from uuid import uuid4

from .chat_archive import DATA_LIMIT
from .chat_source import FORMATS, _day, detect_format, read_export
from .chat_sqlite import DB_LIMIT
from .core import MigrationError, no_secrets

MAX_UPLOAD = 256 * 1024**2  # Compatibility with clients using one upload limit.
MAX_ARCHIVE = 1024**3
TTL = 900
CAPABILITIES = dict(max_archive_bytes=MAX_ARCHIVE, max_db_bytes=DB_LIMIT,
                    max_bytes=MAX_UPLOAD, max_data_bytes=DATA_LIMIT, formats=FORMATS, ttl_seconds=TTL,
                    frontends=["DeepSeek", "Operit", "Kelivo", "RikkaHub", "ChatGPT",
                               "Claude", "Polaris", "Chatbox", "Codex", "Orbis"])


def _title(rows, index, protected):
    first = next((row for row in rows if row["role"] == "user"), rows[0])
    last = rows[-1]
    fallback = f"会话 {index + 1}"
    try:
        no_secrets([first, last], protected)
    except MigrationError:
        return fallback
    stamp = str(first["timestamp"])
    day = _day(stamp, timezone.utc)
    if day and (stamp.replace(".", "").isdecimal() or stamp.endswith("Z") or any(c in stamp[10:] for c in "+-")):
        day += " UTC"
    lead = " ".join(first["content"][:120].split())
    tail = " ".join(last["content"][-120:].split())
    snippet = lead[:16] + " … " + tail[-10:] if first is not last or len(lead) > 28 else lead
    return " · ".join(filter(None, (str(index + 1), day, snippet)))


class ChatPreviews:
    def __init__(self):
        self.reader = threading.Lock()
        self.lock = threading.Lock()
        self._clear()

    def _clear(self):
        if getattr(self, "timer", None):
            self.timer.cancel()
        self.timer = self.upload_id = self.sessions = None
        self.expires = 0

    def receive(self, stream, length, fmt, protected):
        if fmt not in FORMATS or length <= 0:
            raise MigrationError("invalid_request")
        if length > MAX_ARCHIVE:
            raise MigrationError("chat_size_limit")
        if not self.reader.acquire(blocking=False):
            raise MigrationError("preview_busy")
        try:
            deadline = time.monotonic() + 900
            head = stream.read(min(length, 16))
            if len(head) != min(length, 16):
                raise MigrationError("response_deadline")
            limits = {"zip": MAX_ARCHIVE, "db": DB_LIMIT}
            kind = detect_format(head)
            limit = limits.get(kind, DATA_LIMIT)
            if fmt != "auto":
                limit = min(limit, limits.get(fmt, DATA_LIMIT))
            if length > limit:
                raise MigrationError("chat_size_limit")
            reserve = DB_LIMIT if kind == "zip" else length if kind == "db" else 0
            if shutil.disk_usage(gettempdir()).free < length + reserve + 64 * 1024**2:
                raise MigrationError("preview_space_limit")
            with SpooledTemporaryFile(max_size=2 * 1024**2) as raw:
                raw.write(head)
                length -= len(head)
                while length:
                    block = stream.read(min(length, 128 * 1024))
                    if not block or time.monotonic() > deadline:
                        raise MigrationError("response_deadline")
                    raw.write(block)
                    length -= len(block)
                raw.seek(0)
                label, sessions = read_export(raw, fmt)
            summaries = [dict(index=i, title=_title(rows, i, protected), messages=len(rows))
                         for i, rows in enumerate(sessions)]
            uid = str(uuid4())
            with self.lock:
                self._clear()
                self.upload_id, self.sessions = uid, sessions
                self.expires = time.monotonic() + TTL
                self.timer = threading.Timer(TTL, self.discard, args=(uid,))
                self.timer.daemon = True
                self.timer.start()
            return dict(upload_id=uid, source_type=label, sessions=summaries)
        except OSError:
            raise MigrationError("preview_io_error") from None
        finally:
            self.reader.release()

    def discard(self, uid):
        if not isinstance(uid, str) or not uid:
            raise MigrationError("invalid_request")
        with self.lock:
            if uid == self.upload_id:
                self._clear()
        return {"ok": True}

    def take(self, source):
        with self.lock:
            if not self.upload_id or source.get("upload_id") != self.upload_id:
                raise MigrationError("preview_expired")
            if time.monotonic() >= self.expires:
                self._clear()
                raise MigrationError("preview_expired")
            chosen = source.get("selected")
            if (not isinstance(chosen, list) or not 0 < len(chosen) <= len(self.sessions)
                    or any(type(i) is not int or not 0 <= i < len(self.sessions) for i in chosen)
                    or len(set(chosen)) != len(chosen)):
                raise MigrationError("invalid_selection")
            sessions = [self.sessions[i] for i in sorted(chosen)]
            self._clear()
            return sessions
