"""Registered direct/compact/signed tool paths with synthetic stores and no network."""
from __future__ import annotations
import asyncio
from contextlib import closing, ExitStack
import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class SelfThoughtControlTransportTests(unittest.TestCase):
    def run_probe(self, mode):
        allowed = {"SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE", "PATH", "PATHEXT", "TEMP", "TMP", "OS"}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        with tempfile.TemporaryDirectory(prefix="synthetic-self-thought-transport-") as directory:
            root = Path(directory).resolve()
            env.update({
                "STBRAIN_ACCESS_PROFILE": "simple-memory-v1",
                "STBRAIN_MCP_TOKEN": "synthetic-mcp-" + "m" * 40,
                "STBRAIN_WAKE_SECRET": "synthetic-wake-" + "w" * 40,
                "STBRAIN_OWNER_ID": "synthetic-thought-owner", "STBRAIN_MODEL_ID": "synthetic-thought-model",
                "STBRAIN_DB_PATH": str(root / "main.db"),
                "STBRAIN_LEARNING_IDEA_DB_PATH": str(root / "ideas.db"),
                "STBRAIN_HALLUCINATION_VAULT_DB_PATH": str(root / "vault.db"),
                "STBRAIN_REQUIRE_EXECUTION_BINDING": "1", "STBRAIN_EXECUTION_EPOCH": "synthetic-thought-epoch",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PYTHONIOENCODING": "utf-8",
                "HOME": str(root),
            })
            result = subprocess.run([sys.executable, "-B", "-m",
                "mcp_server.tests.test_self_thought_control_transport", "--probe", mode],
                cwd=Path(__file__).resolve().parents[2], env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=90)
        self.assertEqual(0, result.returncode, result.stderr)
        proof = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual("PASS", proof["decision"])
        self.assertEqual(0, proof["network_attempts"])
        self.assertFalse(proof["real_brain_used"])
        return proof

    def test_minimal_compact_on_off_rollback_preserves_identity(self):
        self.run_probe("direct")

    def test_signed_compact_call_keeps_original_arguments_hash(self):
        self.run_probe("gateway")

    def test_explicit_stale_and_null_versions_are_not_autofilled(self):
        self.run_probe("negative")

    def test_interleaved_update_is_not_overwritten_by_auto_cas(self):
        self.run_probe("concurrent")

    def test_discovery_schema_and_single_status_snapshot(self):
        self.run_probe("discovery")

    def test_other_injection_scopes_keep_explicit_active_revision_contract(self):
        self.run_probe("other_scopes")


async def probe(mode):
    root = Path(os.environ["STBRAIN_DB_PATH"]).resolve().parent
    databases = {root / name for name in ("main.db", "ideas.db", "vault.db")}
    real_connect = sqlite3.connect
    attempts = []

    def only_synthetic(path, *args, **kwargs):
        from tests.sqlite_fixture_guard import is_synthetic_sqlite_path
        assert is_synthetic_sqlite_path(path, databases, uri=kwargs.get("uri")), "outside_synthetic_database"
        return real_connect(path, *args, **kwargs)

    def deny(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("network_or_service_creation_forbidden")

    with ExitStack() as guards:
        for name in ("socket.create_connection", "socket.socket.connect", "socket.socket.connect_ex",
                     "socket.socket.sendto", "socket.socket.bind", "socket.getaddrinfo", "subprocess.Popen"):
            guards.enter_context(patch(name, side_effect=deny))
        guards.enter_context(patch("sqlite3.connect", side_effect=only_synthetic))
        from mcp_server import server
        from jsonschema import Draft202012Validator
        from runtime.execution_binding import ExecutionStore, canonical_hash
        from runtime.injection_control import SELF_THOUGHT_OPTIONAL_NOTICE, SELF_THOUGHT_ENABLED_NOTICE
        from stillerbrain_gateway.tool_execution import HostExecutionBoundary, NativeToolCall
        from tests.test_onboarding import ModuleOneOnboardingTests

        common = {"owner_id": server.OWNER_ID, "model_id": server.MODEL_ID}
        manager = server.mcp._tool_manager
        component = server.injection_control_service
        fixture = ModuleOneOnboardingTests()
        fixture.database, fixture.store = root / "main.db", server.onboarding
        fixture.owner, fixture.model = server.OWNER_ID, server.MODEL_ID
        fixture.bootstrap_live()

        def rows(sql, args=()):
            with closing(sqlite3.connect(root / "main.db")) as connection:
                return connection.execute(sql, args).fetchall()

        def revisions():
            return rows("SELECT revision_id,mode,parent_revision_id FROM injection_control_revisions WHERE scope='self_thought' ORDER BY revision_number")

        original_identity = rows("SELECT * FROM self_model_revisions ORDER BY revision_id")
        original_candidates = rows("SELECT * FROM self_model_candidates ORDER BY candidate_id")
        original_other_scopes = rows("SELECT * FROM injection_control_state WHERE scope!='self_thought' ORDER BY scope")

        async def direct(name, arguments):
            original = copy.deepcopy(arguments)
            # Each MCP request has a fresh decoded envelope. The existing
            # compact dispatcher may forward its reserved execution_ref into
            # the inner envelope, but must not alter any business argument.
            delivered = copy.deepcopy(arguments)
            blocks, structured = await server.mcp.call_tool(name, delivered)
            if name == "stbrain_manage" and "execution_ref" in original:
                if "execution_ref" in delivered.get("arguments", {}):
                    forwarded = delivered["arguments"].pop("execution_ref")
                    assert forwarded == original["execution_ref"], "execution_ref_changed"
            assert delivered == original, "business_arguments_changed"
            assert arguments == original, "caller_arguments_changed"
            assert json.loads(blocks[0].text) == structured, ("tool_views_differ", blocks, structured)
            return structured

        async def manage(arguments):
            return await direct("stbrain_manage", {"action": "manage_injection_control", "arguments": arguments})

        initial = {"action": "set", "scope": "self_thought", "target_mode": "enabled"}
        schema = manager.get_tool("manage_injection_control").parameters
        Draft202012Validator(schema).validate(initial)
        assert "self_thought" in schema["properties"]["scope"]["enum"]
        assert "expected_control_version" not in schema.get("required", [])
        assert "expected_active_revision" not in schema.get("required", [])
        assert component.status()["scopes"]["self_thought"]["mode"] == "hard_off"
        lifecycle = None

        if mode == "gateway":
            schemas = {name: copy.deepcopy(manager.get_tool(name).parameters)
                       for name in ("stbrain_manage", "stbrain_tools")}
            entries = [{"canonical_name": name, "schema_hash": canonical_hash(schema)} for name, schema in schemas.items()]
            catalog = {"contract": "advertised-tools/1", "catalog_complete": True,
                       "catalog_hash": canonical_hash(entries), "entries": entries}
            wake = server.onboarding.issue_wake(**common, host_id="synthetic-host", thread_id="synthetic-thread",
                source_kind="human_message", source_event_id="synthetic-signed-turn")
            prepared = server.onboarding.build_pre_generation_context(**common,
                wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
                source_digest="synthetic-source", host_contract_digest="synthetic-host", advertised_tools=catalog)
            server.onboarding.confirm_context_injected(**common, wake_id=wake["wake_id"],
                wake_capability=wake["wake_capability"], context_hash=prepared["context_hash"])
            boundary = HostExecutionBoundary(b"synthetic-thought-host-" + b"x" * 40)
            registry = ExecutionStore(root / "main.db", deployment_epoch=os.environ["STBRAIN_EXECUTION_EPOCH"],
                                      capability_secret=server.WAKE_SECRET)
            for count, target in enumerate(("enabled", "hard_off", "enabled"), 1):
                args = {"action": "manage_injection_control", "arguments": {**initial, "target_mode": target}}
                bound = boundary.bind_call(wake_id=wake["wake_id"], catalog=catalog, schemas=schemas,
                    call=NativeToolCall("synthetic-thought-call-" + str(count), "stbrain_manage", json.dumps(args)))
                issued = registry.issue_batch(**common, wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
                    batch_id="synthetic-batch-" + str(count), revision=1,
                    calls=[{"call_id": bound.tool_call_id, "advertised_name": "stbrain_manage",
                            "canonical_tool": "manage_injection_control", "schema_hash": bound.schema_hash,
                            "catalog_hash": bound.catalog_hash, "arguments_hash": canonical_hash(args["arguments"])}])
                raw = {**args, "execution_ref": issued["executions"][0]["execution_ref"]}
                result = await direct("stbrain_manage", raw)
                assert result["decision"] == "committed", result
                assert result["row_version"] == count
                assert bound.arguments_hash == canonical_hash(args)
                assert rows("SELECT arguments_hash FROM brain_execution_calls WHERE call_id=?", (bound.tool_call_id,)) == [(canonical_hash(args["arguments"]),)]
                before = revisions()
                replay = await direct("stbrain_manage", raw)
                assert replay["state_changed"] is False and revisions() == before
        elif mode == "direct":
            before_description = await direct("stbrain_tools", {"action": "manage_injection_control"})
            before_status = await direct("stbrain_manage", {"action": "query_injection_control", "arguments": {"view": "status"}})
            first = await manage(initial)
            assert first["decision"] == "committed" and first["self_thought"]["notice"] == SELF_THOUGHT_ENABLED_NOTICE
            enabled_manual = await direct("stbrain_manage", {"action": "query_injection_control", "arguments": {"view": "manual"}})
            off = await manage({**initial, "target_mode": "hard_off"})
            assert off["decision"] == "committed" and off["mode"] == "hard_off"
            rolled = await manage({"action": "rollback", "scope": "self_thought", "target_revision_id": first["revision_id"]})
            assert rolled["decision"] == "committed" and rolled["mode"] == "enabled"
            assert [first["row_version"], off["row_version"], rolled["row_version"]] == [1, 2, 3]
            lifecycle = {"synthetic_fixture_only": True, "before_description": before_description,
                         "before_status": before_status, "enable_arguments": initial,
                         "enable_response": first, "enabled_manual": enabled_manual,
                         "disable_response": off, "rollback_response": rolled}
        elif mode == "negative":
            first = await manage(initial)
            before = revisions()
            for stale in ({"expected_control_version": 0}, {"expected_active_revision": None},
                          {"expected_active_revision": "synthetic-stale-revision"}):
                rejected = await manage({**initial, **stale})
                assert rejected["state_changed"] is False and revisions() == before, rejected
            current = await manage({**initial, "expected_control_version": first["row_version"],
                                    "expected_active_revision": first["revision_id"]})
            assert current["decision"] == "committed"
        elif mode == "concurrent":
            await manage(initial)
            status = component.status
            entered = []
            def interleaved():
                old = status()
                if not entered:
                    entered.append(True)
                    state = old["scopes"]["self_thought"]
                    component.store.commit_revision(**common, scope="self_thought", operation="set", target_mode="hard_off",
                        wake_id="synthetic-interleaved", wake_seq=1, expected_row_version=state["row_version"],
                        expected_active_revision=state["active_revision_id"])
                return old
            with patch.object(component, "status", side_effect=interleaved):
                rejected = await manage(initial)
            assert rejected["state_changed"] is False and len(revisions()) == 2, rejected
            assert revisions()[-1][1] == "hard_off"
        elif mode == "discovery":
            descriptions = {tool.name: tool.description for tool in manager.list_tools()}
            assert SELF_THOUGHT_OPTIONAL_NOTICE in descriptions["stbrain_tools"]
            detail = await direct("stbrain_tools", {"action": "manage_injection_control"})
            assert SELF_THOUGHT_OPTIONAL_NOTICE in detail["description"]
            Draft202012Validator(detail["arguments_schema"]).validate(initial)
            with patch.object(component, "status", wraps=component.status) as status:
                saved = await manage(initial)
                assert saved["decision"] == "committed" and status.call_count == 1
            manual = await direct("stbrain_manage", {"action": "query_injection_control", "arguments": {"view": "manual"}})
            assert manual["result"]["self_thought"]["optional_entry_example"]["thought"] == "假设正文输出内容占位"
        elif mode == "other_scopes":
            other = {**initial, "scope": "learning_memory", "target_mode": "paused"}
            first = await manage(other)
            assert first["decision"] == "committed"
            before = rows("SELECT * FROM injection_control_revisions")
            stale = await manage(other)
            assert stale["state_changed"] is False and stale["reason_codes"] == ["active_injection_revision_conflict"]
            assert rows("SELECT * FROM injection_control_revisions") == before
            current = await manage({**other, "expected_active_revision": first["revision_id"]})
            assert current["decision"] == "committed"
        else:
            raise AssertionError("unknown_probe_mode")

        assert rows("SELECT * FROM self_model_revisions ORDER BY revision_id") == original_identity
        assert rows("SELECT * FROM self_model_candidates ORDER BY candidate_id") == original_candidates
        if mode != "other_scopes":
            assert rows("SELECT * FROM injection_control_state WHERE scope!='self_thought' ORDER BY scope") == original_other_scopes
        proof = {"decision": "PASS", "mode": mode, "network_attempts": len(attempts), "real_brain_used": False}
        if lifecycle is not None:
            proof["lifecycle"] = lifecycle
        return proof


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        print(json.dumps(asyncio.run(probe(sys.argv[2])), ensure_ascii=False))
    elif len(sys.argv) == 2 and sys.argv[1] == "--lifecycle":
        print(json.dumps(SelfThoughtControlTransportTests().run_probe("direct"), ensure_ascii=False))
    else:
        unittest.main()
