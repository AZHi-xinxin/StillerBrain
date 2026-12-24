"""The automatic upload entry point, using only synthetic frontend exports."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
import stat
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from migration_ui.chat_source import read_export
from migration_ui.core import MigrationError
from migration_ui.tests import test_chat_deepseek as ds
from migration_ui.tests import test_chat_sqlite as sql
from migration_ui.tests.test_chat_frontends import encode, msg, operit


def packed(files, prefix="", compression=ZIP_DEFLATED):
    stream = BytesIO()
    with ZipFile(stream, "w", compression) as archive:
        if prefix:
            archive.writestr("__MACOSX/._backup", b"ignored")
            archive.writestr(prefix, b"")
        for path, data in files.items():
            archive.writestr(prefix + path if isinstance(path, str) else path, data)
    stream.seek(0)
    return stream


def gpt(index=1):
    def node(key, parent, role, body):
        return {"id": key, "parent": parent, "message": {
            "author": {"role": role}, "create_time": 1734998400,
            "content": {"content_type": "text", "parts": [body]}}}
    return {"id": f"chat-{index}", "current_node": "chosen", "mapping": {
        "u": node("u", None, "user", f"问题 {index}"),
        "chosen": node("chosen", "u", "assistant", f"回答 {index}"),
        "other": node("other", "u", "assistant", "private")}}


class ChatArchiveTests(unittest.TestCase):
    def read(self, stream, label, expected):
        actual, sessions = read_export(stream, "auto")
        self.assertEqual(actual, label)
        self.assertEqual([[row["content"] for row in rows] for rows in sessions], expected)
        self.assertTrue(all(set(row) == {"role", "content", "timestamp"} and
                            row["role"] in ("user", "assistant") for rows in sessions for row in rows))
        return sessions

    def test_chatgpt_selected_branches_and_numeric_part_order(self):
        parts = {f"conversations-{i}.json": encode([gpt(i)]) for i in reversed(range(1, 12))}
        parts["user.json"] = b"not chat data"
        rows = self.read(packed(parts, "导出/"), "ChatGPT",
                         [[f"问题 {i}", f"回答 {i}"] for i in range(1, 12)])
        self.assertEqual([r["role"] for r in rows[0]], ["user", "assistant"])
        self.assertEqual(rows[0][0]["timestamp"], 1734998400)

    def test_claude_visible_path_without_files(self):
        chat = {"current_leaf_message_uuid": "shown", "uuid": "a", "chat_messages": [
            {"uuid": "shown", "sender": "assistant", "parent_message_uuid": "q", "content": [
                {"type": "thinking", "thinking": "private"}, {"type": "text", "text": "回答"}]},
            {"uuid": "q", "sender": "human", "text": "问题", "files": [{"extracted_content": "private"}]},
            {"uuid": "old", "sender": "assistant", "parent_message_uuid": "q", "text": "private"}]}
        files = {"conversations.json": encode([chat]), "projects.json": b"invalid", "files/private.txt": b"private"}
        self.read(packed(files, compression=ZIP_STORED), "Claude", [["问题", "回答"]])

    def test_deepseek_legacy_and_v3_with_attachment_database(self):
        legacy = dict(ds.legacy(), current_node="a")
        self.read(packed({"conversations.json": encode([legacy])}), "DeepSeek", [[ds.QUESTION, "answer"]])
        files = ds.archive(ds.v3())
        files["chat_sessions/c_files/export.db"] = b"attachment"
        rows = self.read(packed(files, "backup/"), "DeepSeek", [["question", "selected"]])
        self.assertEqual(rows[0][1]["timestamp"], ds.DATE)

    def test_polaris_includes_direct_chat_only(self):
        chat = {"kind": "direct", "id": "shown", "messages": [{"role": "user", "content": "早安"}]}
        files = {"manifest.json": encode({"format": "polaris-export", "version": 1,
                 "stores": {"chat": "stores/chat.json", "runtime": "stores/runtime.json"}}),
                 "stores/chat.json": encode({"conversations": [chat, dict(chat, id="old"),
                    dict(chat, id="room", kind="group")], "deletedConversationIds": ["old"]}),
                 "stores/runtime.json": b"invalid"}
        self.read(packed(files), "Polaris", [["早安"]])

    def test_chatbox_manifest_order_and_only_listed_sessions(self):
        entries = [{"id": "b", "path": "sessions/b/session.json"}, {"id": "a", "path": "sessions/a.json"}]
        files = {"manifest.json": encode({"format": "chatbox-backup", "formatVersion": 2, "sessions": entries}),
                 "sessions/unlisted.json": b"invalid", "settings.json": b"invalid"}
        for item in entries:
            files[item["path"]] = encode({"id": item["id"], "messages": [
                {"role": "user", "contentParts": [{"type": "text", "text": item["id"]}]}]})
        self.read(packed(files, "backup/"), "Chatbox", [["b"], ["a"]])

    def test_single_named_frontend_json_and_jsonl_match_unzipped_data(self):
        codex = b"\n".join(map(encode, [
            {"type": "session_meta", "payload": {"id": "chat", "instructions": "private"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "你好"}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "你好呀"}]}}]))
        orbis = {"format": "orbis_chat", "version": 1, "conversations": [{"id": "a", "title": "标题",
                 "messages": [{"role": "user", "content": "你好"},
                              {"role": "assistant", "content": "你好呀", "reasoning": "private"}]}]}
        for label, path, data in (
            ("Codex", "rollout.jsonl", codex),
            ("Operit", "export.json", encode(operit(msg("user", content="你好"), msg("ai", content="你好呀")))),
            ("Orbis", "chat.json", encode(orbis)),
        ):
            with self.subTest(frontend=label):
                rows = self.read(packed({path: data}), label, [["你好", "你好呀"]])
                self.assertEqual((label, rows), read_export(BytesIO(data), "auto"))

    def test_sqlite_snapshots_match_archives(self):
        for label, build, expected in (
            ("RikkaHub", sql.rikka, [["另一个会话"], ["还记得吗？", "我记得\n那间小屋"]]),
            ("Kelivo", sql.kelivo, [["提问", "第一行\n第二行", "追问"]]),
        ):
            with self.subTest(frontend=label):
                data = sql.snapshot(build)
                rows = self.read(BytesIO(data), label, expected)
                if build is sql.rikka:
                    files = {"rikka_hub.db": data, "rikka_hub-shm": b"ignored", "upload/notes.sqlite": b"private"}
                else:
                    files = sql.archive(data, sql.manifest(data))
                files["settings.json"] = b"invalid"
                self.assertEqual((label, rows), read_export(packed(files, "backup/"), "auto"))

    def test_rikka_wal_is_part_of_auto_detection(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA wal_autocheckpoint=0")
                sql.rikka(db)
                db.commit()
                data, wal = path.read_bytes(), Path(str(path) + "-wal").read_bytes()
        for name in ("rikka_hub-wal", "rikka_hub.db-wal"):
            with self.subTest(name=name):
                self.read(packed({"rikka_hub.db": data, name: wal}), "RikkaHub",
                          [["另一个会话"], ["还记得吗？", "我记得\n那间小屋"]])

    def test_invalid_members_and_truncated_archive(self):
        chat = encode([gpt()])
        valid = packed({"conversations.json": chat}).getvalue()
        symlink = ZipInfo("link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        for member in (symlink, "../file", "/file", "folder\\file", "folder//file", "CONVERSATIONS.json"):
            with self.subTest(path=str(member)), self.assertRaises(MigrationError):
                read_export(packed({"conversations.json": chat, member: b"private"}), "auto")
        for stream in (packed({}), BytesIO(valid[:-12]), BytesIO(b"PK\x03\x04bad data")):
            with self.assertRaises(MigrationError):
                read_export(stream, "auto")

    def test_mixed_formats_missing_parts_and_wrong_sqlite_sidecars(self):
        chat = encode([gpt()])
        data = sql.snapshot(sql.kelivo)
        kelivo = sql.archive(data, sql.manifest(data))
        rikka = {"rikka_hub.db": sql.snapshot(sql.rikka)}
        for files in (
            {"conversations.json": chat, "conversations-1.json": chat},
            {"conversations-1.json": chat, "conversations-3.json": chat},
            {"conversations-1.json": chat, "conversations-2.json": encode([ds.legacy()])},
            {"conversations.json": chat, **ds.archive(ds.v3())},
            {"database/kelivo.db": data}, {**kelivo, "database/kelivo.db-wal": b"sidecar"},
            {**rikka, "other.sqlite": b"another"}, {**rikka, "rikka_hub-journal": b"rollback"},
            {**rikka, "rikka_hub-wal": b"", "rikka_hub.db-wal": b""},
            {**rikka, "conversations.json": chat}, {**rikka, **kelivo},
        ):
            with self.subTest(files=list(files)), self.assertRaises(MigrationError):
                read_export(packed(files), "auto")

    def test_zip64_directory_with_placeholder_sizes(self):
        raw = packed({"conversations.json": encode([gpt()])}).getvalue()
        pos = len(raw) - 22
        size, start = struct.unpack_from("<II", raw, pos + 12)
        record = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, 1, 1, size, start)
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, pos, 1)
        legacy = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 65535, 65535, 65535, 2**32-1, 2**32-1, 0)
        data = raw[:pos] + record + locator + legacy
        self.assertEqual(read_export(BytesIO(data), "auto"), read_export(BytesIO(raw), "auto"))
        for offset, value in ((24, 30001), (40, 2**32), (64, 0)):
            invalid = bytearray(data)
            struct.pack_into("<Q", invalid, pos + offset, value)
            with patch("migration_ui.chat_archive.ZipFile") as opened:
                with self.assertRaises(MigrationError):
                    read_export(BytesIO(invalid), "auto")
                opened.assert_not_called()

    def test_oversized_directory_is_rejected_before_opening_members(self):
        valid = packed({"conversations.json": encode([gpt()])}).getvalue()
        offset = valid.rindex(b"PK\x05\x06")
        for count, size in ((30001, 100), (1, 12 * 1024**2 + 1)):
            with self.subTest(count=count, size=size), patch("migration_ui.chat_archive.ZipFile") as opened:
                data = bytearray(valid)
                struct.pack_into("<HI", data, offset + 10, count, size)
                with self.assertRaises(MigrationError):
                    read_export(BytesIO(data), "auto")
                opened.assert_not_called()

    def test_unidentified_settings_are_not_chat_archives(self):
        message = {"role": "user", "content": "private"}
        for path, raw in (("settings.json", encode({"messages": [message]})),
                          ("config.json", encode(operit(msg("user", content="private")))),
                          ("config.jsonl", encode(message)), ("private.json", encode([message]))):
            with self.subTest(path=path), self.assertRaises(MigrationError):
                read_export(packed({path: raw}), "auto")

    def test_budget_applies_to_selected_members_in_total(self):
        first, second = encode([gpt(1)]), encode([gpt(2)])
        parts = {"conversations-1.json": first, "conversations-2.json": second}
        with patch("migration_ui.chat_archive.DATA_LIMIT", len(first) + len(second)):
            self.read(packed({**parts, "media/photo.jpg": b"unused" * 4096}), "ChatGPT",
                      [["问题 1", "回答 1"], ["问题 2", "回答 2"]])
        with patch("migration_ui.chat_archive.DATA_LIMIT", len(first) + len(second) - 1):
            with self.assertRaisesRegex(MigrationError, "^chat_size_limit$"):
                read_export(packed(parts), "auto")
