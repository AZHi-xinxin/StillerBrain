"""Synthetic exports using each application's actual conversation envelopes."""
from io import BytesIO
import json
import unittest
from zipfile import ZipFile

from migration_ui.chat_frontends import (
    chatbox_zip, frontend_sessions, is_visible, named_frontend, operit_text, polaris_zip, visible_text,
)
from migration_ui.chat_preview import ChatPreviews
from migration_ui.core import MigrationError


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode()


def operit(*messages, version=3):
    return {"chats": [{"id": "a", "messages": list(messages)}], "formatVersion": version,
            "archiveType": "operit_chat_archive", "settings": {"systemPrompt": "private"}}


def msg(sender, **fields):
    return {"baseMessage": {"sender": sender, "timestamp": 1734998400000, **fields}}


class ChatFrontendsTest(unittest.TestCase):
    def test_unstructured_visible_text_and_literal_tag_discussion(self):
        text = ("甲<think>private<tool name='test'>x</tool></think>乙[image:private]"
                "<attachment src='private'/>丙![photo](private)")
        self.assertEqual(visible_text(text), "甲乙丙")
        for sample in ("什么是 <think> 标签？", "怎么写 `</tool>`？", "the <status> tag", "什么是 <think>？",
                       "举例“<think>”和<think>private</think>正文"):
            self.assertEqual(visible_text(sample), sample.replace("<think>private</think>", ""))
        for broken in ("<think>private", "private</tool>", "甲<tool><status>private</tool>"):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                visible_text(broken)
        for row in (None, {"metadata": {"is_visually_hidden_from_conversation": True}},
                    {"recipient": "tool"}, {"channel": "analysis"}, {"hidden": True}, {"deleted": True}):
            self.assertFalse(is_visible(row))
        self.assertTrue(is_visible({"recipient": "all", "channel": "final"}))

    def test_preview_and_selection_distinguish_similar_conversations(self):
        def packed(files):
            out = BytesIO()
            with ZipFile(out, "w") as archive:
                for path, data in files.items():
                    archive.writestr(path, encode(data))
            return out.getvalue()

        names = ("早安", "晚安")
        chats, claude, direct, entries, box = [], [], [], [], {}
        for name in names:
            chosen = msg("ai", content="private", selectedVariantIndex=7)
            chosen["variants"] = [{"variantIndex": 7, "content": name}]
            chats.append({"id": name, "messages": [msg("user", content="你好"), chosen]})
            claude.append({"uuid": name, "chat_messages": [
                {"uuid": "same-root", "sender": "human", "text": "你好"},
                {"uuid": "sibling", "parent_message_uuid": "same-root", "sender": "assistant",
                 "text": "private", "created_at": "2026-12-01T12:00:00Z"},
                {"uuid": "current", "parent_message_uuid": "same-root", "sender": "assistant",
                 "text": name, "created_at": "2026-12-02T12:00:00Z"}]})
            messages = [{"role": "user", "content": "你好"}, {"role": "assistant", "content": name}]
            direct.append({"kind": "direct", "id": name, "messages": messages})
            path = f"sessions/{name}/session.json"
            entries.append({"id": name, "path": path})
            box[path] = {"id": name, "messages": messages, "messageForksHash": {"unused": "private"}}
        box["manifest.json"] = {"format": "chatbox-backup", "formatVersion": 2, "sessions": entries}
        polar = {"manifest.json": {"format": "polaris-export", "version": 1, "stores": {"chat": "stores/chat.json"}},
                 "stores/chat.json": {"conversations": direct}}
        for label, raw in (("Claude", encode(claude)), ("Operit", encode(dict(operit(), chats=chats))),
                           ("Polaris", packed(polar)), ("Chatbox", packed(box))):
            with self.subTest(label=label):
                preview = ChatPreviews()
                result = preview.receive(BytesIO(raw), len(raw), "auto", ())
                self.addCleanup(preview.discard, result["upload_id"])
                self.assertEqual(result["source_type"], label)
                self.assertEqual([(s["index"], s["messages"]) for s in result["sessions"]], [(0, 2), (1, 2)])
                for name, summary in zip(names, result["sessions"]):
                    self.assertIn(name, summary["title"])
                    self.assertNotIn("private", summary["title"])
                selected = preview.take({"upload_id": result["upload_id"], "selected": [1]})
                self.assertEqual([[m["content"] for m in s] for s in selected], [["你好", "晚安"]])

    def test_conflicting_paths_or_duplicate_archive_id_rejected(self):
        selected = msg("ai", content="a", selectedVariantIndex=0)
        selected.update(selectedVariantIndex=1, variants=[{"variantIndex": 1, "content": "b"}])
        chat = {"current_leaf_uuid": "a", "current_node": "b", "chat_messages": [
            {"uuid": "a", "sender": "human", "text": "甲"},
            {"uuid": "b", "sender": "assistant", "text": "乙", "parent_message_uuid": "a"}]}
        cross_chat = [{"chat_messages": [{"uuid": "other", "sender": "human", "text": "甲"}]},
                      {"chat_messages": chat["chat_messages"], "current_leaf_uuid": "other"}]
        for source in (operit(selected), chat, cross_chat, {"chat_messages": [
                {"uuid": "a", "sender": "human", "text": "甲", "parent_message_uuid": []}]}):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat_branch$"):
                frontend_sessions(source)
        for files in ({"sessions/a.json": encode({"id": "a", "messages": []}),
                       "sessions/b.json": encode({"id": "a", "messages": []})},
                      {"sessions/a.json": encode({"id": "b", "messages": []})}):
            entries = [{"path": name} for name in files]
            if len(entries) == 1:
                entries[0]["id"] = "a"
            files["manifest.json"] = encode({"format": "chatbox-backup", "formatVersion": 2, "sessions": entries})
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                chatbox_zip(files)

    def test_preview_and_import_use_the_same_sessions(self):
        for label, root in [("Operit", operit(msg("user", content="a"))),
                            ("Claude", [{"chat_messages": [{"sender": "human", "text": "b"}]}]),
                            ("Polaris", {"conversations": [{"kind": "direct", "messages": []}]}),
                            ("Chatbox", [{"role": "user", "contentParts": [{"type": "text", "text": "c"}]}]),
                            ("Codex", [{"type": "session_meta", "payload": {"id": "d"}}])]:
            self.assertEqual(named_frontend(root), (label, frontend_sessions(root)))

    def test_operit_markdown_keeps_windows_timestamps_and_only_bodies(self):
        raw = """# Export
<!-- chat-info: id=one, title=private, created=2026-01-02 10:15:00 -->
---
title: private
---
<!-- msg: user, timestamp=1734998400000 -->
## 👤 User

早

<!-- msg: ai, model=test, timestamp=1734998401000 -->
## 🤖 Assistant

*Model: test*

<think>private</think>早安

---

<!-- chat-info: id=two -->
<!-- msg: user, timestamp=1734998405000 -->
## 👤 User

第二窗
"""
        self.assertEqual(operit_text(raw.replace("\n", "\r\n")), [
            [dict(role="user", content="早", timestamp=1734998400000),
             dict(role="assistant", content="早安", timestamp=1734998401000)],
            [dict(role="user", content="第二窗", timestamp=1734998405000)]])
        self.assertIsNone(operit_text("## 👤 User\n\n普通文本"))
        with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
            operit_text(raw.replace("msg: ai,", "msg: summary,"))

    def test_operit_text_localized_labels_missing_per_message_times(self):
        bar, rule = "=" * 60, "-" * 60
        raw = (f"{bar}\nprivate\n{bar}\n\nprivate\n{rule}\n\n[👤 用户]\n\n问题\n{rule}\n\n"
               f"[🤖 助手]\n模型：private\n\n答复\n第二行\n\n{rule}\n\n{bar}\nfooter")
        self.assertEqual(operit_text(raw), [[dict(role="user", content="问题", timestamp=None),
                                              dict(role="assistant", content="答复\n第二行", timestamp=None)]])

    def test_operit_selected_by_index_not_offset_with_sections(self):
        selected = msg("ai", content="old", selectedVariantIndex=7)
        selected["variants"] = [{"variantIndex": 2, "content": "alternative"},
                                {"variantIndex": 7, "sections": [
                                    {"type": "thinking", "content": "private"},
                                    {"type": "text", "content": "你"},
                                    {"type": "tool_call", "raw": "private"},
                                    {"type": "tool_result", "content": "private"},
                                    {"type": "status", "content": "private"},
                                    {"type": "future", "content": "private"},
                                    {"type": "text", "content": "好呀！"}]}]
        root = operit(msg("user", content="早"), msg("summary"), selected)
        root["chats"].append({"id": "b", "messages": [msg("ai", content="另一段")]})
        self.assertEqual(frontend_sessions(root), [
            [dict(role="user", content="早", timestamp=1734998400000),
             dict(role="assistant", content="你好呀！", timestamp=1734998400000)],
            [dict(role="assistant", content="另一段", timestamp=1734998400000)]])

    def test_operit_plain_and_typed_cross_versions(self):
        for version in (1, 2, 3, 99):
            with self.subTest(version=version):
                old = ('<think>private</think>一<tool name="x">private</tool>二'
                       '<tool_result><status>private</status>private</tool_result>三'
                       '<attachment id="private"/><image>private</image>![x](private)'
                       '<think>private</think>四')
                root = operit(msg("ai", content=old), msg("user", content="真的？"),
                              msg("ai", sections=[{"type": "text", "content": "真的"}]), version=version)
                got = frontend_sessions(root)[0]
                self.assertEqual([m["content"] for m in got], ["一二三四", "真的？", "真的"])

    def test_operit_bad_selection_is_not_replaced_by_base(self):
        for index, variants in ((8, [1]), (2, [2, 2]), (True, [1]), (-1, [-1]), (0, [0])):
            row = msg("ai", selectedVariantIndex=index, content="base")
            row["variants"] = [dict(variantIndex=v, content="other") for v in variants]
            with self.assertRaisesRegex(MigrationError, "^invalid_chat_branch$"):
                frontend_sessions(operit(row))

    def test_operit_v2_tool_result_is_opaque_until_its_own_end_tag(self):
        output = ("开头<tool_demo>private</tool_demo>"
                  "<tool_result_demo type='text'>private <tool> <tool> </tool_result_other> "
                  "<think>private</tool_result_demo>中间"
                  "<tool_result_2>private <tool_result_2>inner</tool_result_2> private</tool_result_2>末尾")
        result = frontend_sessions(operit(msg("ai", content=output), version=2))
        self.assertEqual([row["content"] for row in result[0]], ["开头中间末尾"])
        for tail in ("", "</tool_result_other>"):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                frontend_sessions(operit(msg("ai", content="<tool_result_demo>private <tool>" + tail), version=2))

    def test_operit_internal_only_and_malformed(self):
        self.assertFalse(any(frontend_sessions(operit(msg("summary"), msg("ai", content="<think>x</think>")))))
        for row in (msg("ai"), msg("ai", sections=[None]), msg("user", content="<tool>private"),
                    msg("ai", sections=[{"type": "text", "content": "one"}], content="other")):
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                frontend_sessions(operit(row))

    def test_claude_explicit_current_branch_and_only_visible_blocks(self):
        chat = {"current_leaf_message_uuid": "a", "chat_messages": [
            {"uuid": "b", "parent_message_uuid": "u", "sender": "assistant", "text": "alternative"},
            {"uuid": "a", "parent_message_uuid": "u", "sender": "assistant", "text": "duplicate",
             "created_at": "2026-12-23T01:02:03Z", "content": [{"type": "thinking", "thinking": "private"},
                {"type": "text", "text": "看到了"}, {"type": "tool_use", "text": "private"}]},
            {"uuid": "u", "parent_message_uuid": "root", "sender": "human", "text": "这张呢",
             "attachments": [{"extracted_content": "private"}]}]}
        self.assertEqual(frontend_sessions([chat]), [[
            dict(role="user", content="这张呢", timestamp=None),
            dict(role="assistant", content="看到了", timestamp="2026-12-23T01:02:03Z")]])

    def test_claude_no_pointer_uses_latest_leaf_or_flat_legacy_order(self):
        chat = {"chat_messages": [
            {"uuid": "u", "sender": "human", "text": "问"},
            {"uuid": "b", "sender": "assistant", "text": "新", "parent_message_uuid": "u",
             "created_at": "2026-12-22T10:00:00Z"},
            {"uuid": "a", "sender": "assistant", "text": "旧", "parent_message_uuid": "u",
             "created_at": "2026-12-22T11:00:00+08:00"}]}
        legacy = {"chat_messages": [{"sender": "human", "text": "甲"}, {"sender": "assistant", "text": "乙"}]}
        result = frontend_sessions({"conversations": [chat, legacy]})
        self.assertEqual([[m["content"] for m in rows] for rows in result], [["问", "新"], ["甲", "乙"]])

    def test_claude_cycle_or_unknown_pointer_rejected(self):
        chat = {"chat_messages": [{"uuid": "a", "parent_message_uuid": "a", "sender": "human", "text": "x"}]}
        with self.assertRaisesRegex(MigrationError, "^invalid_chat_branch$"):
            frontend_sessions(chat)
        chat["chat_messages"][0]["parent_message_uuid"] = None
        chat["current_node"] = "missing"
        with self.assertRaisesRegex(MigrationError, "^invalid_chat_branch$"):
            frontend_sessions(chat)

    def test_polaris_direct_conversations_skip_deleted_group_and_system(self):
        direct = {"id": "a", "kind": "direct", "messages": [
            {"role": "system", "content": "private"},
            {"role": "user", "timestamp": 1700000000000, "content": "看看[image:private]"},
            {"role": "assistant", "content": "好的", "thinkingText": "private",
             "attachments": [{"url": "private"}]}]}
        root = {"conversations": [direct, {"id": "b", "kind": "group"}, dict(direct, id="c")],
                "deletedConversationIds": ["c"]}
        files = {"manifest.json": encode({"format": "polaris-export", "version": 1,
                 "stores": {"chat": "stores/chat.json", "runtime": "stores/runtime.json"}}),
                 "stores/chat.json": encode(root), "stores/runtime.json": b"not-json"}
        got = polaris_zip(files)
        self.assertEqual(got, frontend_sessions(root))
        self.assertEqual(got, [[dict(role="user", content="看看", timestamp=1700000000000),
                                dict(role="assistant", content="好的", timestamp=None)]])

    def test_chatbox_reads_manifest_order_without_forks_settings_or_resources(self):
        session = {"id": "a", "settings": {"system": "private"}, "messages": [
            {"role": "system", "content": "private"},
            {"role": "user", "timestamp": 123, "contentParts": [{"type": "image", "text": "private"},
                {"type": "text", "text": "问题"}]},
            {"role": "assistant", "content": "private", "contentParts": [
                {"type": "reasoning", "text": "private"}, {"type": "text", "text": "当前回答"}]}],
            "messageForksHash": {"x": {"lists": [{"messages": [{"role": "assistant", "content": "old"}]}]}}}
        self.assertEqual(frontend_sessions(session), [[dict(role="user", content="问题", timestamp=123),
                                                       dict(role="assistant", content="当前回答", timestamp=None)]])
        for path in ("session.json", "sessions/a.json", "sessions/a/session.json"):
            files = {"manifest.json": encode({"format": "chatbox-backup", "formatVersion": 2,
                     "sessions": [{"id": "a", "path": path}]}), path: encode(session),
                     "settings.json": b"not-json", "sessions/b/session.json": b"not-json"}
            self.assertEqual(chatbox_zip(files), frontend_sessions(session))

    def test_manifest_refuses_unrelated_paths_and_repeated_sessions(self):
        for paths in (["settings.json"], ["sessions/../session.json"], ["session.json"] * 2):
            files = {"manifest.json": encode({"format": "chatbox-backup", "formatVersion": 2,
                     "sessions": [{"path": p} for p in paths]})}
            files.update({p: encode({"messages": []}) for p in paths})
            with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
                chatbox_zip(files)
        with self.assertRaisesRegex(MigrationError, "^invalid_chat$"):
            polaris_zip({"manifest.json": encode({"format": "polaris-export", "version": 1,
                         "stores": {"chat": "stores/runtime.json"}})})

    def test_codex_context_omitted_even_when_mixed_with_user_text(self):
        records = [{"type": "session_meta", "payload": {"id": "chat"}},
                   {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                       {"type": "input_text", "text": "# AGENTS.md instructions for private"},
                       {"type": "input_text", "text": "怎么导入？"},
                       {"type": "input_text", "text": "<environment_context>private</environment_context>"}]}},
                   {"type": "event_msg", "hidden": True,
                    "payload": {"type": "agent_message", "message": "private"}}]
        self.assertEqual(frontend_sessions(records), [[dict(role="user", content="怎么导入？", timestamp=None)]])

    def test_codex_jsonl_responses_and_per_role_event_fallback(self):
        def item(kind, **payload):
            return {"type": kind, "payload": payload, "timestamp": "2026-12-01"}
        records = [item("session_meta", instructions="private"), item("event_msg", type="user_message", message="问"),
                   item("event_msg", type="agent_message", message="duplicate"),
                   item("response_item", type="function_call", arguments="private"),
                   item("response_item", type="message", role="assistant", channel="analysis", content=[]),
                   item("response_item", type="message", role="assistant", recipient="tool", content=[]),
                   item("response_item", type="message", role="assistant", channel="final", content=[
                       {"type": "output_text", "text": "答"}, {"type": "input_image", "url": "private"}])]
        self.assertEqual(frontend_sessions(records), [[dict(role="user", content="问", timestamp="2026-12-01"),
                                                        dict(role="assistant", content="答", timestamp="2026-12-01")]])

    def test_other_exports_are_left_to_the_caller(self):
        for root in ({"mapping": {}, "current_node": "a"}, [{"messages": [{"role": "user", "content": "x"}]}],
                     {"conversations": [{"messages": []}]}, [{"role": "assistant", "content": "x"}]):
            self.assertIsNone(frontend_sessions(root))
