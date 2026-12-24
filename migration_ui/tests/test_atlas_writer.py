"""Atlas projections and a socketless round trip to an activated, synthetic ST."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from migration_ui.atlas_writer import project
from migration_ui.clients import STClient
from migration_ui.core import MigrationError, canonical, receipt


def sample(category="learning_memory"):
    record = dict(category=category, content="  我用 DemoService 整理了夏夜的观星笔记。\r\n", date="2025-08-20",
                  title="我记得在海边守候流星的夏夜。", summary="我把第一次看见的流星画在了笔记扉页。",
                  keywords=["流星", "夏夜", "日记", "海边", "观星"])
    if category == "tool_guidance":
        record["tool_name"] = "DemoService"
    return record


class ProjectionTests(unittest.TestCase):
    def test_only_four_modules_no_extra_instructions(self):
        for fields in ({"category": "auto"}, {"category": "self_model"}, {"category": "self"},
                       {"category": "work_memory"}, {"category": "stbrain_manage"}, {"category": []},
                       {"module": "self_model"}, {"tool_name": "DemoService"}, {"due_at": "01:00"},
                       {"rewrite_receipt": "ignored"}, {"reason": "change source"}):
            with self.subTest(fields=fields), self.assertRaises(MigrationError):
                project(sample() | fields, "synthetic")

    def test_at_least_five_distinct_keywords(self):
        for words in ("abcde", [], ["a", "a", "b", "c", "d"], ["a", "Ａ", "b", "c", "d"],
                      ["a", "b", "c", "d", " "], ["a", "b", "c", "d", "\u200b"],
                      ["a", "b", "c", "d", 10], ["a"] * 20):
            with self.subTest(words=words), self.assertRaises(MigrationError):
                project(sample() | {"keywords": words}, "test")
        _, args = project(sample() | {"keywords": [" 流星", "海边", "夏夜", "笔记", "第一次", "流 星"]}, "test")
        self.assertEqual(args["keywords"], ["流星", "海边", "夏夜", "笔记", "第一次"])

    def test_body_and_metadata_are_distinct(self):
        record = sample()
        for category in ("emotional_memory", "learning_memory", "planning_memory"):
            tool, args = project(record | {"category": category}, "synthetic")
            self.assertEqual((tool, args["module"]), ("remember_memory", category))
            self.assertEqual(args["content"], record["content"])
            self.assertEqual(args["source_basis"], "reported")
            self.assertIn("synthetic", args["reason"])
            self.assertNotIn("due_at", args)
        for fields in ({"title": ""}, {"summary": None}, {"content": "\n"}, {"date": 1}):
            with self.assertRaises(MigrationError):
                project(record | fields, "test")

    def test_tool_name_and_identity_come_from_source(self):
        record = sample("tool_guidance")
        record["content"] = record["content"].strip() + "长" * 2100
        tool, args = project(record, "source-A")
        self.assertEqual(tool, "remember_tool_guidance")
        self.assertEqual(args["call_notes"], record["content"])
        self.assertEqual(args["source_ref"], "source-A")
        self.assertEqual(args["operation_key"], project(record, "source-A")[1]["operation_key"])
        self.assertNotEqual(args["operation_key"], project(record, "source-B")[1]["operation_key"])
        with self.assertRaises(MigrationError):
            project(record | {"tool_name": "Different"}, "test")

    def test_authenticated_mcp_storage_caption_and_revision(self):
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATHEXT", "SYSTEMDRIVE"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        with tempfile.TemporaryDirectory(prefix="st-atlas-writer-") as scratch:
            env.update(STBRAIN_ACCESS_PROFILE="simple-memory-v1", STBRAIN_OWNER_ID="synthetic-owner",
                       STBRAIN_MODEL_ID="synthetic-model", STBRAIN_MCP_TOKEN="synthetic-key-" + "x" * 32,
                       STBRAIN_WAKE_SECRET="synthetic-wake-" + "z" * 32,
                       STBRAIN_DB_PATH=str(Path(scratch) / "main.db"),
                       STBRAIN_LEARNING_IDEA_DB_PATH=str(Path(scratch) / "ideas.db"),
                       STBRAIN_HALLUCINATION_VAULT_DB_PATH=str(Path(scratch) / "vault.db"),
                       STBRAIN_REQUIRE_EXECUTION_BINDING="1", STBRAIN_EXECUTION_EPOCH="atlas-import-test",
                       HOME=scratch, USERPROFILE=scratch, PYTHONIOENCODING="utf-8")
            result = subprocess.run(
                [sys.executable, "-B", "-m", "migration_ui.tests.test_atlas_writer", "--probe"],
                cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True,
                text=True, encoding="utf-8", timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("verified four modules", result.stdout)


def probe():
    from starlette.testclient import TestClient
    from mcp_server import server
    from runtime.atlas_line import read_line
    from runtime.atlas_metadata import AtlasScope, _opaque
    from tests.test_onboarding import ModuleOneOnboardingTests

    database = Path(os.environ["STBRAIN_DB_PATH"])
    scope = AtlasScope(database, server.OWNER_ID, server.MODEL_ID, b"x" * 32)
    test = unittest.TestCase()

    def rows(sql):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(sql).fetchall()

    class Adapter:
        def __init__(self, daily=False):
            self.daily = daily

        def request(self, url, *, headers, payload, **kwargs):
            headers = dict(headers, Accept="application/json, text/event-stream")
            headers["Content-Type"] = "application/json"
            if self.daily:
                headers["X-STBrain-Tool-Profile"] = "daily"
            response = app.post(url, headers=headers, content=canonical(payload).encode())
            response.raise_for_status()
            return response.content

    with TestClient(server.mcp.streamable_http_app(), base_url="http://127.0.0.1:8794") as app:
        config = dict(url="http://127.0.0.1:8794/mcp", key=server.MCP_TOKEN, namespace="test")
        target = STClient(config, Adapter())
        target.preflight()
        daily = STClient(config, Adapter(daily=True))
        daily.preflight()
        names = {tool["name"] for tool in daily.rpc("tools/list")["tools"]}
        test.assertTrue({"stbrain_manage", "remember_memory", "remember_tool_guidance"} <= names)
        test.assertNotIn("stbrain_manage", {tool["name"] for tool in target.rpc("tools/list")["tools"]})
        tool, args = project(sample(), "test")
        test.assertEqual(receipt(tool, target.write(tool, args)), ("REJECTED", {"code": "module_one_required"}))
        fixture = ModuleOneOnboardingTests()
        fixture.database, fixture.store = database, server.onboarding
        fixture.owner, fixture.model = server.OWNER_ID, server.MODEL_ID
        fixture.bootstrap_live()
        core = rows("SELECT * FROM self_model_revisions")
        wakes = rows("SELECT * FROM brain_wake_sessions")
        for module, kind, field, query in (
            ("emotional_memory", "emotion", "original_text", ""),
            ("learning_memory", "learning", "current_understanding", "SELECT current_json FROM learning_items"),
            ("planning_memory", "planning", "original_text", "SELECT content_json FROM planning_versions"),
            ("tool_guidance", "tool-card", "call_notes", "SELECT content_json FROM tool_card_versions"),
        ):
            entry = sample(module)
            tool, args = project(entry, "source-" + kind)
            daily.validate(tool, args)
            state, saved = receipt(tool, target.write(tool, args))
            test.assertEqual(state, "STORED", saved)
            identity = saved["ref"].split("://")[1].split("@")[0]
            test.assertEqual(read_line(scope, _opaque(scope, kind, identity)), entry["title"])
            if query:
                data = json.loads(rows(query)[0][0])
            else:
                body, summary, keywords = rows("SELECT original_text,summary,keywords_json FROM emotion_memories")[0]
                data = dict(original_text=body, summary=summary, keywords=json.loads(keywords))
            if kind == "tool-card":
                test.assertEqual(data[field], "【原文】\n" + entry["content"] + "\n【原文结束】")
                test.assertEqual(receipt(tool, target.write(tool, args))[0], "REJECTED")
            else:
                test.assertEqual(data[field], entry["content"])
            test.assertEqual(data["keywords"], entry["keywords"])
            description = data["purpose" if kind == "tool-card" else "summary"]
            test.assertIn(entry["summary"], description)
            test.assertIn(entry["date"], description)
            # Simulate the original AI editing the migrated entry via the public tool.
            result = target.rpc("tools/call", {"name": "revise_memory", "arguments": {
                "target_ref": saved["ref"], "changes": {field: "我在原窗口重新整理了这段记忆。"},
                "reason": "合成修订测试"}})["structuredContent"]
            test.assertEqual((result["decision"], result.get("version")), ("revised", 2))
        test.assertEqual(rows("SELECT * FROM self_model_revisions"), core)
        test.assertEqual(rows("SELECT * FROM brain_wake_sessions"), wakes)
    print("verified four modules")


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        probe()
    else:
        unittest.main()
