"""Only a selected, unexpired set of visible turns reaches the organiser."""
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch

from migration_ui.chat_preview import ChatPreviews, MAX_UPLOAD
from migration_ui.chat_source import chat_batches, read_export, session_batches
from migration_ui.core import MigrationError
from .test_atlas_import import file_source


def chat(*words):
    return dict(messages=[dict(role="user" if i == 0 else "assistant", content=w, timestamp=1741111111)
                          for i, w in enumerate(words)])


def encoded(data):
    return json.dumps(data, ensure_ascii=False).encode()


class PreviewTests(TestCase):
    def setUp(self):
        self.stage = ChatPreviews()
        self.addCleanup(self.cleanup_stage)

    def cleanup_stage(self):
        if self.stage.upload_id:
            self.stage.discard(self.stage.upload_id)

    def preview(self, *rows):
        data = encoded({"format": "orbis_chat", "version": 1, "conversations": rows})
        return self.stage.receive(BytesIO(data), len(data), "auto", ("test-configured-secret",))

    def test_separate_sessions_and_consume(self):
        result = self.preview(chat("你好", "海边"), chat("你好", "花园"), chat("你好", "书房"))
        self.assertEqual(result["source_type"], "Orbis")
        self.assertEqual(len(set(row["title"] for row in result["sessions"])), 3)
        select = dict(upload_id=result["upload_id"], selected=[2, 0])
        windows = self.stage.take(select)
        for group in ("day", "event"):
            batches = session_batches(windows, group, "Asia/Shanghai")
            self.assertEqual([rows[-1]["content"] for rows in batches], ["海边", "书房"])
        with self.assertRaisesRegex(MigrationError, "preview_expired"):
            self.stage.take(select)
        self.assertIsNone(self.stage.sessions)

    def test_expiry_discard_and_replacement(self):
        a = self.preview(chat("a"))["upload_id"]
        b = self.preview(chat("b"))["upload_id"]
        self.stage.discard(a)
        with self.assertRaisesRegex(MigrationError, "preview_expired"):
            self.stage.take(dict(upload_id=a, selected=[0]))
        self.assertEqual(self.stage.upload_id, b)
        with patch("migration_ui.chat_preview.time.monotonic", return_value=self.stage.expires):
            with self.assertRaisesRegex(MigrationError, "preview_expired"):
                self.stage.take(dict(upload_id=b, selected=[0]))
        self.assertIsNone(self.stage.upload_id)
        c = self.preview(chat("c"))["upload_id"]
        self.assertEqual(self.stage.discard(c), self.stage.discard(c))
        self.assertIsNone(self.stage.sessions)

    def test_filtered_preview_and_credentials_before_splitting(self):
        secret = "test-configured-secret"
        c = chat("a" * 11995 + secret)
        receipt = self.preview(c, chat(secret))
        self.assertNotIn(secret, str(receipt))
        self.assertEqual(receipt["sessions"][1]["title"], "会话 2")
        with self.assertRaisesRegex(MigrationError, "configured_credential"):
            chat_batches(file_source(c), "event", "UTC", (secret,))

    def test_limits_and_partial_reads(self):
        for data, n in ((b"", 3), (b"a", MAX_UPLOAD + 1), (b"x", 0)):
            with self.assertRaises(MigrationError):
                self.stage.receive(BytesIO(data), n, "txt", ())
        with self.stage.reader, self.assertRaisesRegex(MigrationError, "preview_busy"):
            self.stage.receive(BytesIO(b"abc"), 3, "txt", ())
        with patch("migration_ui.chat_source.MAX_SESSIONS", 1), self.assertRaisesRegex(MigrationError, "chat_session_limit"):
            self.preview(chat("a"), chat("b"))

    @patch.multiple("migration_ui.chat_preview", DATA_LIMIT=32, DB_LIMIT=48, MAX_ARCHIVE=64)
    def test_upload_ceiling_follows_signature_and_selected_format(self):
        db, local, empty = b"SQLite format 3\0", b"PK\x03\x04", b"PK\x05\x06"
        limits = [("auto", b"{}\n", 32), ("auto", b"PK00", 32), ("auto", db, 48),
                  ("auto", local, 64), ("auto", empty, 64), ("zip", local, 64), ("db", db, 48),
                  ("zip", db, 48), ("db", local, 48), ("zip", b"{}", 32), ("db", b"{}", 32),
                  ("json", local, 32), ("jsonl", empty, 32), ("md", db, 32), ("txt", db, 32)]
        for fmt, signature, limit in limits:
            payload = signature.ljust(limit, b"X")
            with self.subTest(fmt=fmt, signature=signature), patch("migration_ui.chat_preview.read_export") as parse:
                # Only the upload gate is in scope here. A mismatched body may still fail decoding.
                def decode(raw, _fmt):
                    self.assertEqual(raw.read(), payload)
                    return "sample", [chat("ok")["messages"]]

                parse.side_effect = decode
                self.stage.receive(BytesIO(payload), limit, fmt, ())
                parse.assert_called_once()
                excessive = BytesIO(payload + b"X")
                with self.assertRaisesRegex(MigrationError, "^chat_size_limit$"):
                    self.stage.receive(excessive, limit + 1, fmt, ())
                self.assertLessEqual(excessive.tell(), 16)
                parse.assert_called_once()

    def test_low_space_preserves_existing_preview_and_releases_reader(self):
        previous = self.preview(chat("原有会话"))
        data = encoded(chat("新会话"))
        minimum = 64 * 1024**2 + len(data)
        with patch("migration_ui.chat_preview.shutil.disk_usage") as usage:
            usage.return_value.free = minimum - 1
            with self.assertRaisesRegex(MigrationError, "^preview_space_limit$"):
                self.stage.receive(BytesIO(data), len(data), "auto", ())
            self.assertEqual(self.stage.upload_id, previous["upload_id"])
            usage.return_value.free = minimum
            result = self.stage.receive(BytesIO(data), len(data), "auto", ())
        self.assertNotEqual(result["upload_id"], previous["upload_id"])
        self.assertIn("新会话", result["sessions"][0]["title"])

    def test_archive_and_database_reserve_working_space_beyond_input(self):
        with (patch("migration_ui.chat_preview.DB_LIMIT", 48),
              patch("migration_ui.chat_preview.shutil.disk_usage") as usage,
              patch("migration_ui.chat_preview.read_export", return_value=("sample", [chat("ok")["messages"]]))):
            for signature, extra in ((b"PK\x03\x04", 48), (b"SQLite format 3\0", 24)):
                data = signature.ljust(24, b"X")
                minimum = 64 * 1024**2 + len(data) + extra
                with self.subTest(signature=signature):
                    usage.return_value.free = minimum - 1
                    stream = BytesIO(data)
                    with self.assertRaisesRegex(MigrationError, "^preview_space_limit$"):
                        self.stage.receive(stream, len(data), "auto", ())
                    self.assertEqual(stream.tell(), 16)
                    usage.return_value.free = minimum
                    self.stage.receive(BytesIO(data), len(data), "auto", ())
            usage.side_effect = OSError("private path")
            with self.assertRaisesRegex(MigrationError, "^preview_io_error$"):
                self.stage.receive(BytesIO(b"abc"), 3, "txt", ())
        self.assertFalse(self.stage.reader.locked())

    def test_visible_parts_and_branches(self):
        root = [chat("private") | {"hidden": True}, chat("secret") | {"deleted": True},
                chat(dict(parts=["a", dict(text="b", hidden=True), dict(text="c", channel="analysis")]),
                     "<think>private</think>ok[image:secret]")]
        result = read_export(BytesIO(encoded(root)), "auto")[1]
        self.assertEqual(len(result), 1)
        self.assertEqual([r["content"] for r in result[0]], ["a", "ok"])
        mapping = {"a": {"message": chat("a")["messages"][0]}, "b": {"parent": "a"},
                   "c": {"parent": "a"}}
        with self.assertRaisesRegex(MigrationError, "invalid_chat_branch"):
            read_export(BytesIO(encoded({"mapping": mapping})), "json")

    def test_plain_speaker_roles_and_jsonl(self):
        data = "System: hidden\n## 用户：你好\nTool: hidden\n助手：行\n系统：hidden"
        turns = read_export(BytesIO(data.encode()), "md")[1][0]
        self.assertEqual([r["role"] for r in turns], ["user", "assistant"])
        self.assertNotIn("hidden", str(turns))
        rows = b"\n".join(map(encoded, chat("a\u2028b", "c")["messages"]))
        for fmt in ("auto", "jsonl"):
            self.assertEqual(read_export(BytesIO(rows), fmt)[1][0][0]["content"], "a\u2028b")
