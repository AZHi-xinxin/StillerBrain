"""Synthetic chat snapshots matching the Orbis importer fixtures."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from migration_ui.chat_sqlite import named_sqlite, named_sqlite_archive, named_sqlite_stream, sqlite_sessions
from migration_ui.core import MigrationError


def text(value):
    return {"type": "text", "text": value}


def msg(role, *parts):
    return {"role": role, "parts": parts, "createdAt": "2026-12-21T05:15:00+08:00",
            "metadata": {"token": "SECRET"}}


def rikka(db):
    db.executescript("""
        CREATE TABLE ConversationEntity(id TEXT, title TEXT, create_at INTEGER, update_at INTEGER,
                                        nodes TEXT, custom_system_prompt TEXT);
        CREATE TABLE message_node(id TEXT, conversation_id TEXT COLLATE NOCASE,
                                  node_index INTEGER, messages TEXT, select_index INTEGER);
        INSERT INTO ConversationEntity VALUES ('c','SECRET',0,0,'[]','SECRET');
        INSERT INTO ConversationEntity VALUES ('C','SECRET',0,0,'[]','SECRET');
    """)
    for mid, cid, order, choices, selected in [
        ("late", "c", 5, [msg("assistant", text("SECRET")), msg("ASSISTANT",
            {"type": "tool_call", "text": "SECRET"}, {"type": "image", "url": "SECRET"},
            {"type": "reasoning", "text": "SECRET"}, text("我记得"), text("那间小屋"))], 1),
        ("first", "c", 0, [msg("USER", text("还记得吗？"))], 0),
        ("tool", "c", 1, [msg("tool", text("SECRET"))], 0),
        ("system", "c", 2, [msg("system", text("SECRET"))], 0),
        ("empty", "c", 3, [], 0), ("other", "C", 1, [msg("user", text("另一个会话"))], 0),
    ]:
        db.execute("INSERT INTO message_node VALUES (?,?,?,?,?)", (mid, cid, order, json.dumps(choices), selected))


def kelivo(db):
    db.executescript("""
        PRAGMA user_version=3;
        CREATE TABLE conversation_rows(id TEXT,title TEXT,created_at INTEGER,updated_at INTEGER,
                                       version_selections_json TEXT);
        CREATE TABLE message_rows(id TEXT,conversation_id TEXT,role TEXT,timestamp INTEGER,
            group_id TEXT,version INTEGER,message_order INTEGER,reasoning_segments_json TEXT);
        CREATE TABLE message_part_rows(conversation_id TEXT,revision_id TEXT,ordinal INTEGER,kind TEXT,payload TEXT);
        CREATE TABLE message_asset_rows(conversation_id TEXT,revision_id TEXT,asset_id TEXT,kind TEXT);
        CREATE TABLE preference_rows(secret TEXT);
        INSERT INTO preference_rows VALUES ('SECRET');
        INSERT INTO conversation_rows VALUES ('c','SECRET',0,0,'{"g":1,"deleted":4}');
        INSERT INTO message_rows VALUES ('u','c','user',1000000,NULL,0,0,NULL);
        INSERT INTO message_rows VALUES ('a0','c','assistant',2000000,'g',0,1,NULL);
        INSERT INTO message_rows VALUES ('a1','c','assistant',4123456,'g',1,4,'SECRET');
        INSERT INTO message_rows VALUES ('later','c','user',3000000,NULL,0,2,NULL);
        INSERT INTO message_rows VALUES ('s','c','system',5000000,NULL,0,5,NULL);
        INSERT INTO message_rows VALUES ('t','c','tool',6000000,NULL,0,6,NULL);
        INSERT INTO message_part_rows VALUES ('c','s',0,'text','SECRET');
        INSERT INTO message_part_rows VALUES ('c','t',0,'text','SECRET');
        INSERT INTO message_part_rows VALUES ('c','u',0,'text','提问[image:SECRET]![img](SECRET(1).png)');
        INSERT INTO message_part_rows VALUES ('c','a0',0,'text','SECRET');
        INSERT INTO message_part_rows VALUES ('c','a1',1,'text','第二行');
        INSERT INTO message_part_rows VALUES ('c','a1',0,'text','第一行');
        INSERT INTO message_part_rows VALUES ('c','a1',2,'reasoning','SECRET');
        INSERT INTO message_part_rows VALUES ('c','a1',3,'tool_call','SECRET');
        INSERT INTO message_part_rows VALUES ('c','a1',4,'image','SECRET');
        INSERT INTO message_asset_rows VALUES ('c','a1','SECRET','image');
        INSERT INTO message_part_rows VALUES ('c','later',0,'text','追问');
        CREATE TRIGGER source_write AFTER UPDATE ON message_part_rows BEGIN DELETE FROM preference_rows; END;
    """)


def snapshot(build, mutation=""):
    with TemporaryDirectory() as private:
        path = Path(private) / "test.db"
        with closing(sqlite3.connect(path)) as db:
            build(db)
            db.executescript(mutation)
            db.commit()
        return path.read_bytes()


def manifest(data, version=3):
    return {"format": "kelivo-backup", "formatVersion": version, "minimumReadableFormatVersion": 2,
            "payloadKind": "sqlite", "includeChats": True, "scope": {"chats": True, "files": False},
            "database": {"entry": "database/kelivo.db", "schemaVersion": 3, "minimumReadableSchemaVersion": 2,
                         "conversationCount": 1, "messageCount": 6},
            "entries": {"database/kelivo.db": {"bytes": len(data), "sha256": sha256(data).hexdigest()}}}


def archive(data, doc):
    return {"database/kelivo.db": data, "manifest.json": json.dumps(doc).encode()}


def zipped(files):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as output:
        for name, data in files.items():
            output.writestr(name, data)
    return ZipFile(stream)


class SQLiteChatTests(unittest.TestCase):
    def test_standalone_stream_reads_in_chunks_and_remains_open(self):
        data = snapshot(rikka, "CREATE TABLE ignored(blob BLOB); INSERT INTO ignored VALUES(zeroblob(800000))")
        source = BytesIO(data)
        with patch.object(source, "read", wraps=source.read) as read:
            self.assertEqual(named_sqlite_stream(source), named_sqlite("sqlite", {"file.db": data}))
            self.assertGreater(read.call_count, 2)
            self.assertTrue(all(0 < call.args[0] <= 256 * 1024 for call in read.call_args_list))
        self.assertFalse(source.closed)
        self.assertEqual(source.tell(), len(data))

    def test_kelivo_incremental_hash_and_staging_cleanup(self):
        data = snapshot(kelivo, "INSERT INTO preference_rows VALUES(zeroblob(800000))")
        files = archive(data, manifest(data))
        expected = named_sqlite("sqlite", {"file.db": data})
        changed = files | {"database/kelivo.db": data[:-1] + bytes([data[-1] ^ 1])}
        with TemporaryDirectory() as temp, patch("migration_ui.chat_sqlite.tempfile.tempdir", temp):
            for valid, entries in ((True, files), (False, changed)):
                with self.subTest(valid=valid), zipped(entries) as source, patch.object(
                    source, "read", side_effect=AssertionError("whole ZIP member read")
                ):
                    if valid:
                        self.assertEqual(named_sqlite_archive("kelivo", source, source.NameToInfo), expected)
                    else:
                        with self.assertRaisesRegex(MigrationError, "^invalid_kelivo_manifest$"):
                            named_sqlite_archive("kelivo", source, source.NameToInfo)
                self.assertEqual(list(Path(temp).iterdir()), [])

    def test_stream_and_zip_budgets_include_wal_but_exclude_attachments(self):
        data = snapshot(rikka)
        files = {"rikka_hub.db": data, "upload/attachment": b"x" * len(data)}
        with patch("migration_ui.chat_sqlite.DB_LIMIT", len(data)):
            with zipped(files) as source:
                self.assertEqual(named_sqlite_archive("rikka", source, source.NameToInfo),
                                 named_sqlite_stream(BytesIO(data)))
            with zipped(files | {"rikka_hub.db-wal": b"x"}) as source, patch.object(source, "open") as opened:
                with self.assertRaisesRegex(MigrationError, "^source_size_limit$"):
                    named_sqlite_archive("rikka", source, source.NameToInfo)
                opened.assert_not_called()
            with self.assertRaisesRegex(MigrationError, "^source_size_limit$"):
                named_sqlite_stream(BytesIO(data + b"x"))

    def test_visible_text_has_an_independent_budget(self):
        for build in (rikka, kelivo):
            with self.subTest(build=build.__name__), patch("migration_ui.chat_sqlite._TEXT_LIMIT", 6):
                with self.assertRaisesRegex(MigrationError, "^source_size_limit$"):
                    named_sqlite_stream(BytesIO(snapshot(build)))

    def test_rikka_selection_and_roles(self):
        data = snapshot(rikka)
        sessions = sqlite_sessions("rikka", {"rikka_hub.db": data})
        self.assertEqual(("RikkaHub", sessions), named_sqlite("sqlite", {"renamed.db": data}))
        self.assertNotIn("SECRET", str(sessions))
        self.assertEqual([[row["content"] for row in c] for c in sessions],
                         [["另一个会话"], ["还记得吗？", "我记得\n那间小屋"]])
        self.assertEqual(sessions[1][1]["timestamp"], "2026-12-21T05:15:00+08:00")
        self.assertEqual([v["role"] for v in sessions[1]], ["user", "assistant"])

    def test_rikka_wal_committed_rows_and_damaged_tail(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "staged.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA wal_autocheckpoint=0")
                rikka(db)
                db.commit()
                # A new WAL can contain both table definitions and all rows.
                def current():
                    return {"rikka_hub.db": path.read_bytes(), "rikka_hub-wal": Path(str(path) + "-wal").read_bytes()}
                self.assertEqual(sqlite_sessions("rikka", current())[1][0]["content"], "还记得吗？")
                db.execute("PRAGMA wal_checkpoint(PASSIVE)")
                db.execute("DELETE FROM message_node WHERE id='first'")
                db.commit()
                self.assertEqual(sqlite_sessions("rikka", current())[1][0]["content"], "我记得\n那间小屋")
                db.execute("INSERT INTO message_node VALUES ('first','c',0,'[]',0)")
                db.commit()
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                for value in ("before", "after"):
                    db.execute("UPDATE message_node SET messages=? WHERE id='first'",
                               (json.dumps([msg("user", text(value))]),))
                    db.commit()
                data, wal = path.read_bytes(), Path(str(path) + "-wal").read_bytes()
        for name in ("rikka_hub.db-wal", "rikka_hub-wal"):
            files = {"rikka_hub.db": data, name: wal}
            self.assertEqual(sqlite_sessions("rikka", files)[1][0]["content"], "after")
        for sidecars in ({"rikka_hub.db-wal": wal, "rikka_hub-wal": wal},
                         {"rikka_hub.db-wal": wal[:-1]},
                         {"rikka_hub.db-wal": wal[:-1] + bytes([wal[-1] ^ 1])}):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat_wal$"):
                sqlite_sessions("rikka", {"rikka_hub.db": data, **sidecars})

    def test_kelivo_v2_and_v3_revision_origin_and_timestamp(self):
        data = snapshot(kelivo)
        expected = sqlite_sessions("sqlite", {"test.db": data})
        self.assertEqual(("Kelivo", expected), named_sqlite("sqlite", {"rikka_hub.db": data}))
        for version in (2, 3):
            doc = manifest(data, version)
            if version == 2:
                del doc["scope"]
            self.assertEqual(sqlite_sessions("kelivo", archive(data, doc)), expected)
        self.assertEqual([v["content"] for v in expected[0]], ["提问", "第一行\n第二行", "追问"])
        self.assertEqual(expected[0][1]["timestamp"], "1970-01-01T00:00:04.123456+00:00")
        self.assertNotIn("SECRET", str(expected))

    def test_kelivo_scope_checksum_and_counts(self):
        data = snapshot(kelivo)
        for patch_ in ({"formatVersion": 4}, {"includeChats": 1}, {"scope": {"chats": False}},
                       {"database": manifest(data)["database"] | {"messageCount": 7}},
                       {"entries": {"database/kelivo.db": {"bytes": len(data), "sha256": "0"*64}}}):
            with self.assertRaisesRegex(MigrationError, "^invalid_kelivo_manifest$"):
                sqlite_sessions("kelivo", archive(data, manifest(data) | patch_))

    def test_ambiguous_branches_and_foreign_projections(self):
        for build, change in (
            (rikka, "UPDATE message_node SET select_index=7"),
            (rikka, "UPDATE ConversationEntity SET nodes='[1]'"),
            (rikka, "UPDATE message_node SET node_index=0"),
            (rikka, "ALTER TABLE message_node RENAME TO old; CREATE VIEW message_node AS SELECT * FROM old"),
            (rikka, "ALTER TABLE message_node RENAME COLUMN messages TO x;"
                    "ALTER TABLE message_node ADD COLUMN messages TEXT GENERATED ALWAYS AS (x)"),
            (kelivo, "UPDATE conversation_rows SET version_selections_json='{}'"),
            (kelivo, "UPDATE message_rows SET version=0 WHERE id='a1'"),
            (kelivo, "UPDATE message_rows SET role='user' WHERE id='a1'"),
            (kelivo, "UPDATE message_part_rows SET ordinal=0"),
            (kelivo, "UPDATE message_asset_rows SET conversation_id='wrong'"),
            (kelivo, "PRAGMA user_version=4"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(MigrationError, "^invalid_chat_sqlite$"):
                sqlite_sessions("sqlite", {"input.db": snapshot(build, change)})

    def test_empty_size_and_file_conflicts(self):
        data = snapshot(rikka, "DELETE FROM message_node")
        with self.assertRaisesRegex(MigrationError, "^source_has_no_text$"):
            sqlite_sessions("sqlite", {"input.db": data})
        with patch("migration_ui.chat_sqlite.DB_LIMIT", 10), self.assertRaisesRegex(MigrationError, "^source_size_limit$"):
            sqlite_sessions("sqlite", {"input.db": data})
        with self.assertRaisesRegex(MigrationError, "^invalid_chat_sqlite$"):
            sqlite_sessions("sqlite", {"a.db": data, "b.db": data})
        with self.assertRaisesRegex(MigrationError, "^invalid_chat_sqlite$"):
            sqlite_sessions("sqlite", {"broken.db": b"SECRET"})
