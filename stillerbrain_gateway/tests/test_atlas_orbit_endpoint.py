"""Synthetic loopback Gateway + Control + SQLite, independent of upstream APIs."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

import httpx

from runtime.atlas_device_grants import AtlasDeviceGrants, AtlasGrantError
from runtime.atlas_orbit import AtlasOrbitReader, SCHEMA
from runtime.injection_control import InjectionControlStore
from runtime.memory_consolidation import ALIASES, SCHEMA as MERGES
from runtime.self_revision import SelfModelStore, _sha256
from stillerbrain_gateway.atlas import ORBIT, project_response
from stillerbrain_gateway.short_term import Scope, Source, ShortTermMemory
from stillerbrain_gateway.tests import test_atlas_line_endpoint as base
from stillerbrain_gateway.tests.test_gateway_atlas import TOKEN, VERIFIER, REVOKE_REQUEST, SNAPSHOT

OWNER, MODEL, STAMP = "synthetic-owner", "synthetic-model", "2026-09-01T00:00:00Z"
SCOPE = Scope(OWNER, MODEL)
EMPTY = {"identity": [], "identityMore": False, "merges": [], "transient": []}


class OrbitTests(unittest.TestCase):
    start_server = base.AtlasLineTests.start_server
    call = base.AtlasLineTests.call
    register = base.AtlasLineTests.register
    tearDown = base.AtlasLineTests.tearDown
    setUp = base.AtlasLineTests.setUp

    def request(self):
        return self.call(ORBIT, token=TOKEN, extra=((base.HEADER, self.proof),))

    def reply(self, text, scope=SCOPE, index=0):
        cache = self.app.short_term
        ticket = cache.begin(scope, Source("front", "first")).ticket
        self.assertTrue(cache.complete(ticket, str(index), text).stored)

    def identity(self, lines):
        SelfModelStore(self.database)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO self_models VALUES(?,?,NULL,?)", (MODEL, OWNER, STAMP))
            for i, data in enumerate([lines, "inactive version"]):
                db.execute("INSERT INTO self_model_revisions VALUES(?,?,NULL,?,?,?,?,?,?,?)",
                           (str(i), MODEL, i+1, json.dumps(data), _sha256(data), str(i), "ai", STAMP, str(i)))
            db.execute("UPDATE self_models SET active_revision_id='0'")

    def test_identity_field_order(self):
        self.identity({"active_identity_capsule": {
            "behavioral_principles": ["第三。", "第四。", "第五。", "第六。"],
            "name_and_identity": {"keywords": ["关键词"], "summary":"索引摘要", "text":"我叫星星。还有下一句。"},
            "personality_foundation": {"定义":"第二。", "title":"小标题"},
        }})
        status, _, result = self.request()
        self.assertEqual(200, status)
        self.assertEqual(["我叫星星。","第二。","第三。","第四。","第五。"], result["identity"])
        self.assertTrue(result["identityMore"])

    def test_identity_normalized_sentence_is_idempotent(self):
        self.identity(["Hello.\u200bWorld.", {"summary":"天亮了。", "keywords":["光"]}])
        status, _, result = self.request()
        self.assertEqual(200, status)
        self.assertEqual(["Hello.","天亮了。","光"],result["identity"])

    def test_identity_merges_empty_metadata_and_read_only(self):
        self.assertEqual((200, EMPTY), self.request()[::2])
        self.identity({"schema_version": "x", "active_identity_capsule": [
            {"$st_entry": "thought_definition/v1", "thought": "hidden", "definition": "初雪。后半段"},
            "霞光！继续。\n从前。", "我在。", "明天？还有。", "多余段落。"]})
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(MERGES)
            db.execute(ALIASES)
            for dest, owner, count, module in [("synthetic-plan", OWNER, 3, "plan"),
                    ("missing", OWNER, 2, "plan"), ("synthetic-plan", "foreign", 4, "plan"),
                    ("synthetic-learning", OWNER, 1, "learning")]:
                db.execute("INSERT INTO memory_consolidations VALUES(?,?,?,?,?,?,?)",
                           (owner, MODEL, module, dest, "private-source", STAMP, "private-parent"))
                for n in range(count):
                    db.execute("INSERT INTO memory_consolidation_sources VALUES(?,?,?,?,?,?,?)",
                               (owner, MODEL, module, dest+str(n), module, dest, STAMP))
            before = list(db.iterdump())
        graph = self.call(SNAPSHOT, token=TOKEN)[2]
        target = next(star["id"] for star in graph["stars"] if star["type"] == "规划")
        self.assertEqual(set(graph), {"schema", "generatedAt", "truncated", "stars", "edges"})
        status, headers, result = self.request()
        self.assertEqual(200, status)
        self.assertEqual("no-store", headers["Cache-Control"])
        self.assertEqual({"identity": ["初雪。", "霞光！", "从前。", "我在。", "明天？"],
                          "identityMore": True, "transient": [],
                          "merges": [{"id":target,"t":1788220800000,"count":3}]}, result)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(before, list(db.iterdump()))
            db.execute("UPDATE planning_items SET recall_lifecycle='quarantined'")
        self.assertEqual([], self.request()[2]["merges"])

    def test_no_consumption_handover_expiry_and_other_scopes(self):
        InjectionControlStore(self.database)
        now = [100.]
        self.app.short_term = ShortTermMemory(ttl_seconds=10, clock=lambda: now[0])
        cache = self.app.short_term
        self.reply("foreign", Scope("other", MODEL))
        self.reply("foreign", Scope(OWNER, "other"))
        for i in range(4):
            self.reply(f"昨夜第{i}句。后文。", index=i)
            now[0] += 1
        before = cache.stats()
        for _ in range(2):
            status, _, data = self.request()
            self.assertEqual(200, status)
            self.assertEqual([x["line"] for x in data["transient"]], ["昨夜第1句。","昨夜第2句。","昨夜第3句。"])
            for item in data["transient"]:
                self.assertEqual(set(item), {"line", "t", "expires"})
                self.assertEqual(10000, item["expires"] - item["t"])
        self.assertEqual(before, cache.stats())
        now[0] = 112.
        self.assertEqual(len(self.request()[2]["transient"]), 1)
        self.assertEqual(len(cache._states[SCOPE].messages), 3)
        handover = cache.begin(SCOPE, Source("front", "next")).handover
        self.assertEqual([entry.text for entry in handover.messages], ["昨夜第3句。后文。"])
        self.assertEqual(self.request()[2], EMPTY)

    def test_short_term_switch_either_off_and_old_db(self):
        self.reply("路灯。后文。")
        self.assertEqual(self.request()[2], EMPTY)
        InjectionControlStore(self.database)
        for name in ("global", "emotional_memory"):
            for mode in ("paused", "hard_off", "enabled"):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("INSERT OR REPLACE INTO injection_control_state VALUES(?,?,?,?,NULL,0,?,?)",
                               (OWNER, MODEL, name, mode, STAMP, STAMP))
                self.assertEqual(len(self.request()[2]["transient"]), int(mode=="enabled"))
        self.assertEqual(self.app.short_term.stats().message_count, 1)
        self.app.short_term.close()
        self.assertEqual(self.request()[2], EMPTY)

    def test_extremely_long_sentences_do_not_disturb_neighbors(self):
        InjectionControlStore(self.database)
        self.identity(["雾" * 5000 + "。", "如期。第三句。"])
        self.reply("月" * 5000 + "。")
        self.reply("很近！后来。", index=1)
        status, _, data = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(data["identity"], ["雾"*4095+"…", "如期。"])
        self.assertEqual([e["line"] for e in data["transient"]], ["月"*4095+"…", "很近！"])

    def test_gateway_proof_binding_and_host_payload(self):
        with patch.object(self.app.atlas, "request") as request:
            self.assertEqual(self.call(ORBIT, token=TOKEN)[0],401)
            self.assertEqual(self.call(ORBIT, token=TOKEN, extra=((base.HEADER, "a" * 64),))[0],401)
            self.assertEqual(self.call(ORBIT, token="orb_atlas_"+"B"*43, extra=((base.HEADER,self.proof),))[0],401)
            self.assertEqual(self.call(ORBIT+"?owner=x", token=TOKEN)[0],400)
            self.assertEqual(self.call(ORBIT, "POST", TOKEN)[0],405)
            request.assert_not_called()
        app = self.control_server.application
        with patch.object(app, "handle", wraps=app.handle) as handle:
            self.assertEqual(200, self.request()[0])
        method, path, headers, body = handle.call_args.args
        self.assertEqual(("POST", "/v1/host/atlas/orbit"), (method,path))
        self.assertEqual(json.loads(body), {"schema": SCHEMA, "verifier": VERIFIER})
        self.assertNotIn(base.HEADER, headers)
        self.assertEqual(400, app.handle(method, path, headers, json.dumps({**json.loads(body), "owner":"x"}).encode())[0])
        self.grants.enabled = False
        self.assertEqual(self.request()[0],403)

    def test_st_offline_and_malformed_host_responses(self):
        InjectionControlStore(self.database)
        self.reply("不可外发。")
        def offline(request):
            raise httpx.ConnectError("synthetic offline", request=request)
        with patch.object(self.app.atlas, "_transport", httpx.MockTransport(offline)):
            self.assertEqual((503, {"error":{"code":"atlas_unavailable"}}), self.request()[::2])
        self.assertEqual(200, self.call(SNAPSHOT, token=TOKEN)[0])
        valid = {"subject":[OWNER, MODEL], "identity":[], "identityMore":False, "merges":[]}
        for extra in ({"transient":[]}, {"subject":["x"]}, {"identity":["一。二。"]},
                      {"identity":["x"] * 6},{"merges":[{"id":"a"*64,"t":None,"count":1}]}):
            with self.assertRaises(AtlasGrantError):
                project_response(ORBIT,{**valid, **extra},{})

    def test_revoke_in_flight(self):
        other = AtlasDeviceGrants(self.database, OWNER, MODEL, enabled=True, id_key=b"k"*32)
        def revoke():
            other.revoke(VERIFIER, REVOKE_REQUEST)
            return b'{"identity":[],"identityMore":false,"merges":[],"subject":null}'
        with patch.object(AtlasOrbitReader, "read", side_effect=revoke):
            self.assertEqual(self.request()[0],401)

    def test_no_secrets(self):
        InjectionControlStore(self.database)
        for index, value in enumerate([self.config.gateway_token, self.config.host_token, TOKEN, self.proof,
                                       self.config.upstream_api_key, VERIFIER]):
            self.app.short_term.clear()
            self.reply(value, index=index)
            self.assertEqual((503, {"error":{"code":"atlas_unavailable"}}), self.request()[::2])


if __name__ == "__main__":
    unittest.main()
