"""Synthetic imports, interrupted replay, content boundaries and network policy."""
import base64
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from migration_ui.atlas_import import AtlasImport
from migration_ui.chat_source import chat_batches
from migration_ui.core import MigrationError, canonical
from migration_ui.external import ExternalTransport, _public_addresses
from migration_ui.organizer import CHAT_PROMPT, LIBRARY_PROMPT, DEFAULT_PROMPT, Organizer


def file_source(data, fmt="json"):
    text = canonical(data) if fmt == "json" else data
    return dict(kind="file", format=fmt, read_consent=True,
                base64=base64.b64encode(text.encode()).decode())


def item(n, **fields):
    return dict(dict(through=n, title="我想起周末的海。", summary="我记得那天有海鸥。",
                     content="我记得那片海。", category="emotional_memory",
                     keywords=["日照", "大海", "海鸥", "周末", "海风"]), **fields)


def output(*items):
    return canonical({"choices": [{"message": {"content": canonical({"items": items})}}]}).encode()


class ChatSources(unittest.TestCase):
    def test_date_and_session_boundaries(self):
        source = file_source({"conversations": [
            {"messages": [{"role": "user", "date": "2026-12-23T15:40:00Z", "content": "A"},
                          {"role": "assistant", "date": "2026-12-23T16:10:00Z", "content": "B"},
                          {"role": "user", "content": "C"}]},
            {"messages": [{"role": "assistant", "content": "D"}]}]})
        self.assertEqual([b[0]["date"] for b in chat_batches(source, "day", "Asia/Shanghai")],
                         ["2026-12-23", "2026-12-24", "", ""])
        self.assertEqual([len(b) for b in chat_batches(source, "event", "UTC")], [3, 1])

    def test_only_visible_branch_text(self):
        def node(parent, role, **kw):
            return dict(parent=parent, message=dict(author={"role": role}, **kw))
        source = file_source(dict(current_node="e", mapping={
            "a": node(None, "system", content="system"),
            "b": node("a", "user", content={"parts": ["visible"]}),
            "c": node("b", "assistant", recipient="tool", content="call"),
            "d": node("c", "assistant", metadata={"is_visually_hidden_from_conversation": True}, content="hidden"),
            "e": node("d", "assistant", content=[{"type": "reasoning", "text": "thinking"},
                                                 {"type": "text", "text": "answer"}]),
            "f": node("b", "assistant", content="abandoned"),
        }))
        self.assertEqual([r["content"] for r in chat_batches(source, "event", "UTC")[0]], ["visible", "answer"])

    def test_text_dates_multiline_and_split(self):
        source = file_source("[2026/1/7] 用户：看海\n第二行\n[2026/1/8] 助手：早", "txt")
        a, b = chat_batches(source, "day", "UTC")
        self.assertEqual((a[0]["date"], b[0]["date"]), ("2026-01-07", "2026-01-08"))
        self.assertTrue(a[0]["content"].endswith("第二行"))
        self.assertEqual([len(b[0]["content"]) for b in chat_batches(
            file_source("浪" * 12001, "txt"), "event", "UTC")], [12000, 1])

    def test_invalid_inputs(self):
        for source in (file_source([{"role": "tool", "content": "tool"}]),
                       file_source({"mapping": {"a": {"parent": "a"}}, "current_node": "a"}),
                       file_source([{"role": "guess", "content": "unknown"}])):
            with self.assertRaises(MigrationError):
                chat_batches(source, "event", "UTC")


class PromptModes(unittest.TestCase):
    def system(self, mode, prompt=None):
        model = dict(model="synthetic", key="test-external-0123456789", url="https://model.example/v1")
        if prompt is not None:
            model["prompt"] = prompt
        transport = ExternalTransport(threading.Event())
        with patch.object(transport, "request", return_value=output(item(1))) as request:
            Organizer(model, transport, ()).organize([{"date": "", "content": "那天去看海。"}], mode)
        return request.call_args.kwargs["payload"]["messages"][0]["content"]

    def test_prompt_and_instructions_follow_selected_source(self):
        for mode in ("day", "event"):
            text = self.system(mode)
            self.assertTrue(text.startswith(CHAT_PROMPT))
            self.assertIn("按消息顺序", text)
            self.assertNotIn("搬迁", text)
        text = self.system("library")
        self.assertTrue(text.startswith(LIBRARY_PROMPT))
        self.assertIn("through 为 1", text)
        self.assertNotIn("按消息顺序", text)
        self.assertNotIn("按天整理", text)

    def test_old_default_follows_mode_and_custom_prompts_are_preserved(self):
        for mode, expected in (("day", CHAT_PROMPT), ("event", CHAT_PROMPT), ("library", LIBRARY_PROMPT)):
            self.assertTrue(self.system(mode, DEFAULT_PROMPT).startswith(expected + "\n"))
            custom = "保留这段记忆里的昵称。"
            text = self.system(mode, custom)
            self.assertTrue(text.startswith(custom + "\n"))
            self.assertNotIn(CHAT_PROMPT, text)
            self.assertNotIn(LIBRARY_PROMPT, text)


class JobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env = dict(STBRAIN_DB_PATH=str(Path(temp.name).resolve() / "test.db"),
                        STBRAIN_MCP_TOKEN="test-mcp-" + "b" * 32, STBRAIN_MCP_PORT="8794",
                        STBRAIN_ACCESS_PROFILE="simple-memory-v1")
        self.jobs = self.instance()
        self.addCleanup(self.close)
        target = patch("migration_ui.atlas_import.STClient")
        self.target = target.start().return_value
        self.addCleanup(target.stop)
        model = patch("migration_ui.atlas_import.ExternalTransport.request")
        self.model = model.start()
        self.addCleanup(model.stop)
        self.model.return_value = output(item(2))
        identity = "emmem_" + "0" * 32
        self.target.write.return_value = dict(decision="stored", state_changed=True, stored=True, count=1,
                                              version=1, id=identity, ref="emotion://" + identity + "@1")
        self.data = dict(mode="chat", source=file_source([dict(role="user", content="看海"),
                                                         dict(role="assistant", content="好呀")]),
                         timezone="UTC", consent=True, group_by="event",
                         model=dict(model="synthetic", key="test-external-0123456789", url="https://model.example/v1"))

    def instance(self):
        return AtlasImport(self.env, lambda: ("test-human-000000", "test-external-0123456789"),
                           authorities=("test-human-000000",))

    def close(self):
        if self.jobs.worker:
            self.jobs.worker.join(3)
        if self.jobs.ledger:
            self.jobs.ledger.close()

    def submit(self):
        self.jobs.start(dict(self.data, request_id=str(uuid4())))
        self.jobs.worker.join(3)
        self.assertFalse(self.jobs.worker.is_alive())
        return self.jobs.snapshot()

    def test_consent_and_distinct_credentials(self):
        for delta in [dict(consent=False), dict(source=dict(self.data["source"], read_consent=False)),
                      dict(model=dict(self.data["model"], key=self.env["STBRAIN_MCP_TOKEN"])),
                      dict(model=dict(self.data["model"], key="test-human-000000")),
                      dict(model=dict(self.data["model"], prompt="test-human-000000"))]:
            with self.assertRaises(MigrationError):
                self.jobs.start({**self.data, **delta, "request_id": str(uuid4())})
        self.model.assert_not_called()

    def test_no_partial_batch_for_bad_model_answers(self):
        for raw in [b'{}', output(item(1)), output(item(1), item(2, category="self_model")),
                    output(item(2, keywords=["A", "a", "空", "日照", "海"])),
                    output(item(2, tool_name="imaginary", category="tool_guidance")),
                    output(item(2, summary="test-human-000000"))]:
            self.model.return_value = raw
            self.assertEqual(self.submit()["failed"], 1)
        self.target.write.assert_not_called()

    def test_original_library_overrides_model_body(self):
        self.data.update(mode="library", source=file_source([{"content":" 原文\r\n"}]))
        self.model.return_value = output(item(1))
        self.assertEqual(self.submit()["stored"], 1)
        self.assertEqual(self.target.write.call_args.args[1]["content"], " 原文\r\n")

    def test_private_library_exports_stop_before_organizer_and_target(self):
        self.model.return_value = output(item(1))
        sources = [
            file_source({"metadata": marker, "records": [{"content": "protected"}]})
            for marker in ({"module_id": 1}, {"hidden": True}, {"locked": True},
                           {"deleted_at": "2026-12-01"}, {"tags": ["__i_candidate__"]}, [])
        ]
        sources += [file_source("---\n" + header + "\n---\nprotected", "md") for header in (
            "metadata:\n  module_id: 1", "  hidden: true", "title: example\n  locked: true",
            "metadata: {hidden: true}", "'module_id': 1", "  # note\n  type: self_definition",
            '# note\r\n"my title": test\r\nhidden: true',
        )]
        for index, source in enumerate(sources):
            with self.subTest(index=index):
                self.data.update(mode="library", source=source)
                report = self.submit()
                self.assertEqual((report["phase"], report["stored"]), ("failed", 0))
                self.model.assert_not_called()
                self.target.write.assert_not_called()

    def test_uncertain_write_stops_replay_after_restart(self):
        self.target.write.side_effect = TimeoutError()
        self.assertEqual(self.submit()["unknown"], 1)
        self.close()
        self.jobs = self.instance()
        self.assertEqual(self.submit()["unknown"], 1)
        self.model.assert_called_once()
        self.target.write.assert_called_once()

    def test_resume_after_cancel_between_events(self):
        def stop(tool, arguments):
            self.jobs.cancel(self.jobs.snapshot()["request_id"])
            return self.target.write.return_value
        self.target.write.side_effect = stop
        self.model.return_value = output(item(1), item(2))
        first = self.submit()
        self.assertEqual((first["stored"], first["phase"]), (1, "cancelled"))
        self.target.write.side_effect = None
        self.model.return_value = output(item(1))
        second = self.submit()
        self.assertEqual((second["stored"], second["skipped"]), (1, 1))
        records = json.loads(self.model.call_args.kwargs["payload"]["messages"][-1]["content"])["records"]
        self.assertEqual([r["text"] for r in records], ["好呀"])
        self.assertEqual(self.target.write.call_count, 2)


class ExternalTests(unittest.TestCase):
    def test_address_set_checked_before_connection(self):
        def answer(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        with patch("socket.getaddrinfo", return_value=[answer("1.1.1.1"), answer("127.0.0.1")]):
            with self.assertRaisesRegex(MigrationError, "public_https_required"):
                _public_addresses("mixed.example", 443)

    def test_redirects_never_followed(self):
        with patch("migration_ui.external._PublicTLS") as tls:
            response = tls.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            with self.assertRaisesRegex(MigrationError, "http_response_error"):
                ExternalTransport(threading.Event()).request("https://example.com/api")
            tls.return_value.request.assert_called_once()
