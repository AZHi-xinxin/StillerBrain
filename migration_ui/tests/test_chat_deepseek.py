"""Synthetic exports matching Orbis' DeepSeekImporterTest and DeepSeekV3ImportTest."""
import copy
import json
import unittest

from migration_ui.chat_deepseek import deepseek_sessions, deepseek_zip, is_deepseek
from migration_ui.core import MigrationError


DATE = "2025-01-02T03:04:05.123456+00:00"
QUESTION = "  exact\r\n正文🙂  "


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode()


def fragment(kind, text):
    return {"type": kind, "content": text}


def legacy():
    def node(key, parent, children, *parts):
        return {"id": key, "parent": parent, "children": children,
                "message": dict(fragments=list(parts), inserted_at=DATE) if parts else None}
    return {"id": "test-legacy", "title": None, "mapping": {
        "root": node("root", None, ["u"]),
        "u": node("u", "root", ["a", "b"], fragment("REQUEST", QUESTION)),
        "a": node("a", "u", [], fragment("THINK", "secret"), fragment("RESPONSE", "answer")),
        "b": node("b", "u", [], fragment("RESPONSE", "alternate")),
    }}


def message(key, parent, role, *parts):
    return {"id": key, "parent_id": parent, "role": role, "inserted_at": DATE, "fragments": list(parts)}


def v3(identity="c"):
    return {"id": identity, "title": "metadata", "current_message_id": 3, "messages": [
        message(3, 1, "ASSISTANT", fragment("THINK", "private"),
                fragment("TEMPLATE_RESPONSE", "selected"), fragment("TIP", "tip")),
        message(1, None, "USER", fragment("REQUEST", "question"), fragment("CONTENT_RISK", "risk"),
                {"type": "FILE", "files": [{"export_path": "chat_sessions/c_files/picture.png"}]}),
        message(2, 1, "ASSISTANT", fragment("RESPONSE", "alternate")),
        message(4, None, "USER", fragment("REQUEST", "other root")),
    ]}


def archive(chat):
    return {"manifest.json": encoded({"export_format_version": 3}),
            "chat_session_index.json": encoded([{"id": "c", "message_count": len(chat["messages"])}]),
            "chat_sessions/c.json": encoded(chat),
            "user.json": b"\xff", "chat_sessions/c_files/picture.png": b"not opened"}


class DeepSeekTests(unittest.TestCase):
    def test_detection_disjoint_from_other_exports(self):
        for chat in (legacy(), v3()):
            for root in (chat, [chat], {"conversations": [chat]}):
                self.assertTrue(is_deepseek(root))
        for other in ({"mapping": {"n": {"message": {"author": {"role": "user"}, "content": "q"}}}},
                      {"messages": [{"role": "assistant", "content": "answer"}]}, {"role": "user"},
                      {"messages": "bad"}, {"mapping": []}, {"conversations": None}, [], None):
            self.assertFalse(is_deepseek(other))

    def test_legacy_latest_or_selected_branch_and_exact_text(self):
        raw = legacy()
        self.assertEqual(deepseek_sessions([raw])[0][-1]["content"], "alternate")
        raw["current_node"] = "a"
        expected = [[{"role": "user", "content": QUESTION, "timestamp": DATE},
                     {"role": "assistant", "content": "answer", "timestamp": DATE}]]
        self.assertEqual(deepseek_sessions(raw), expected)
        self.assertEqual(deepseek_zip({"conversations.json": encoded([raw]), "user.json": b"\xff"}), expected)
        raw["current_node"] = "u"
        self.assertEqual(deepseek_sessions(raw), [expected[0][:1]])

    def test_newest_uses_absolute_time_and_missing_dates_stay_unknown(self):
        raw = legacy()
        raw["mapping"]["u"]["message"]["inserted_at"] = "invalid"
        raw["mapping"]["a"]["message"]["inserted_at"] = "2025-01-01T23:00:00-08:00"
        raw["mapping"]["b"]["message"]["inserted_at"] = "2025-01-02T09:00:00+08:00"
        turns = deepseek_sessions([raw])[0]
        self.assertEqual(turns[0]["timestamp"], "")
        self.assertEqual(turns[-1]["content"], "answer")

    def test_v3_unordered_and_multiple_roots_explicit_id_first(self):
        chat = v3()
        original = copy.deepcopy(chat)
        expected = [[{"role": "user", "content": "question", "timestamp": DATE},
                     {"role": "assistant", "content": "selected", "timestamp": DATE}]]
        self.assertEqual(deepseek_sessions(chat), expected)
        self.assertEqual(deepseek_zip(archive(chat)), expected)
        self.assertEqual(chat, original)

    def test_fragments_are_text_only(self):
        chat = v3()
        chat["messages"][0]["fragments"] = [
            fragment(name, "secret") for name in ("THINK", "SEARCH", "TOOL_SEARCH", "TOOL_OPEN", "TOOL_FIND",
                "TOOL_IMAGE_SEARCH", "READ_LINK", "PARTIAL_FILE_READ", "TIP", "CONTENT_RISK", "FUTURE_TYPE")]
        self.assertEqual(len(deepseek_sessions(chat)[0]), 1)
        chat["messages"][0]["fragments"].extend([fragment("RESPONSE", "a"), fragment("RESPONSE", "b")])
        self.assertEqual(deepseek_sessions(chat)[0][-1]["content"], "a\nb")

    def test_hidden_content_and_private_metadata_excluded(self):
        chat = v3()
        chat["messages"][0]["metadata"] = {"is_visually_hidden_from_conversation": True}
        chat["messages"][1]["fragments"].append(dict(fragment("REQUEST", "private"), hidden=True))
        self.assertEqual(deepseek_sessions(chat), [[{"role": "user", "content": "question", "timestamp": DATE}]])

    def test_zip_index_and_no_index_recovery(self):
        files = archive(v3())
        files["manifest.json"] = encoded({"export_format_version": 4})
        files["chat_sessions/a.json"] = encoded(v3("a"))
        self.assertEqual(len(deepseek_zip(files)), 1)
        files["chat_session_index.json"] = encoded([{"id": c, "message_count": 4} for c in ("c", "a")])
        a = v3("a")
        a["messages"][1]["fragments"][0]["content"] = "second"
        files["chat_sessions/a.json"] = encoded(a)
        self.assertEqual([turns[0]["content"] for turns in deepseek_zip(files)], ["question", "second"])
        del files["chat_session_index.json"]
        self.assertEqual([turns[0]["content"] for turns in deepseek_zip(files)], ["second", "question"])

    def test_legacy_invalid_graph_and_duplicate_session(self):
        for patch in ({"id": "not-a"}, {"parent": "missing"}, {"message": None}, {"children": ["u"]}):
            chat = legacy()
            chat["mapping"]["a"].update(patch)
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                deepseek_sessions(chat)
        for root in ([legacy(), legacy()], dict(legacy(), current_node="missing")):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                deepseek_sessions(root)

    def test_v3_cycle_duplicate_invalid_role_and_bad_fragments(self):
        for patch in ({"parent_id": 3}, {"id": 3}, {"role": "SYSTEM"}, {"role": "ASSISTANT"},
                      {"fragments": [None]}, {"fragments": [fragment("REQUEST", {"secret": True})]}):
            chat = v3()
            chat["messages"][1].update(patch)
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                deepseek_sessions(chat)
        chat = v3()
        chat["messages"][2]["parent_id"] = 2  # Disconnected cycle outside the selected branch.
        with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
            deepseek_sessions(chat)

    def test_bad_index_and_duplicate_keys_never_recovered_from_other_files(self):
        for change in ({"chat_session_index.json": encoded([{"id": "c", "message_count": 5}])},
                       {"chat_session_index.json": encoded([{"id": "c", "message_count": 4}] * 2)},
                       {"chat_sessions/c.json": encoded(v3("another"))},
                       {"chat_sessions/c.json": b"\xff"},
                       {"manifest.json": encoded({"export_format_version": 2})},
                       {"manifest.json": b'{"export_format_version":3,"export_format_version":3}'},
                       {"conversations.json": encoded([legacy()])}):
            with self.assertRaises(MigrationError):
                deepseek_zip({**archive(v3()), **change})

    def test_long_branch_is_iterative(self):
        chat = {"id": "long", "messages": [
            message(i, i-1 if i else None, "USER", fragment("REQUEST", str(i))) for i in range(2500)
        ]}
        turns = deepseek_sessions(chat)[0]
        self.assertEqual(len(turns), 2500)
        self.assertEqual(turns[-1]["content"], "2499")
