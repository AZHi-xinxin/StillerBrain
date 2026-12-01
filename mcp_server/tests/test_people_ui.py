"""Synthetic human UI boundary; no production configuration or model request."""
from contextlib import closing
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mcp_server.control_server import ControlApplication, _ControlHandler
from mcp_server.people_ui import static_asset
from runtime.people_memory import PeopleMemoryStore
from scripts.install_stiller import connection_text, human_control_url

HOST = "synthetic-host-token-longer-than-32-characters"
HUMAN = "synthetic-human-token-longer-than-32-characters"
OWNER, MODEL = "synthetic-owner", "synthetic-model"


class PeopleUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "people.sqlite"
        self.store = PeopleMemoryStore(self.database)
        self.onboarding = SimpleNamespace(people_store=self.store, ensure_state=Mock())
        self.app = ControlApplication(self.onboarding, owner_id=OWNER, model_id=MODEL,
            host_token=HOST, human_token=HUMAN, human_actor_id="synthetic-human")

    def seed(self, person_id="pinned-person", *, owner=OWNER, model=MODEL, pinned=True,
             understanding="  synthetic understanding\r\n原文  ", name="合成人物", summary="合成简短认识", extra=None):
        content = {"name": name, "aliases": ["合成别名"], "summary": summary,
                   "understanding": understanding, "pinned": pinned}
        if extra is not None:
            content["extra"] = extra
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("INSERT INTO people_memory_cards VALUES (?,?,?,?,?,0,?,?)",
                (owner, model, person_id, 1, json.dumps(content, ensure_ascii=False), "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"))
            db.commit()
        return content

    def post(self, name, body=None, token=HUMAN, method="POST"):
        return self.app.handle(method, "/v1/human/people/" + name,
            {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            json.dumps(body or {}, ensure_ascii=False).encode())

    def snapshot(self):
        with closing(sqlite3.connect(self.database)) as db:
            return "\n".join(db.iterdump())

    def test_only_human_token_reads_neither_host_nor_atlas_grants_are_promoted(self):
        self.seed()
        before = self.snapshot()
        for token in ("", HOST, "synthetic-gateway-token", "orb_atlas_" + "a" * 43):
            for action, body in (("list", {}), ("detail", {"person_id": "pinned-person"})):
                status, payload = self.post(action, body, token)
                self.assertEqual((401, {"error": "unauthorized"}), (status, payload))
        self.assertEqual(200, self.post("list")[0])
        self.assertEqual(before, self.snapshot())

    def test_server_scope_and_pinned_groups_are_separate_and_read_only(self):
        self.seed()
        self.seed("other-person", pinned=False)
        self.seed("foreign-owner", owner="foreign-owner", understanding="foreign synthetic marker")
        self.seed("foreign-model", model="foreign-model", understanding="foreign model marker")
        before = self.snapshot()
        for pinned, expected in ((True, "pinned-person"), (False, "other-person")):
            status, page = self.post("list", {"pinned": pinned})
            self.assertEqual(200, status)
            self.assertEqual([expected], [item["person_id"] for item in page["items"]])
            self.assertEqual(1, page["page"]["total"])
            self.assertEqual("estimate_not_provider_usage", page["cost_kind"])
        for person_id in ("foreign-owner", "foreign-model", "missing"):
            status, page = self.post("detail", {"person_id": person_id})
            self.assertEqual(200, status)
            self.assertEqual("not_found", page["decision"])
            self.assertNotIn("understanding_text", json.dumps(page))
        self.assertEqual(before, self.snapshot())

    def test_identity_override_and_mutation_arguments_are_rejected(self):
        self.seed()
        before = self.snapshot()
        for field in ("owner_id", "model_id", "database", "source", "permission", "understanding", "version"):
            self.assertEqual(400, self.post("list", {field: "synthetic"})[0])
            self.assertEqual(400, self.post("detail", {"person_id": "pinned-person", field: "synthetic"})[0])
        for action in ("save", "delete", "pin", "update"):
            self.assertNotEqual(200, self.post(action, {"person_id": "pinned-person", "pinned": False})[0])
        for method in ("GET", "PUT", "DELETE"):
            self.assertEqual(405, self.post("detail", {"person_id": "pinned-person"}, method=method)[0])
        self.assertEqual(before, self.snapshot())

    def test_empty_and_paged_lists_preserve_counts_and_all_distinct_cards(self):
        self.assertEqual(0, self.post("list")[1]["page"]["total"])
        for i in range(5):
            self.seed("person-" + str(i), pinned=i < 2, name="人物" + str(i))
        found, offset = [], 0
        while True:
            status, page = self.post("list", {"offset": offset, "limit": 2})
            self.assertEqual(200, status)
            self.assertEqual(5, page["page"]["total"])
            found.extend(item["person_id"] for item in page["items"])
            if not page["page"]["has_more"]:
                break
            offset = page["page"]["next_offset"]
        self.assertEqual(5, len(found))
        self.assertEqual(5, len(set(found)))
        self.assertEqual(5, self.post("list", {"query": "合成别名"})[1]["page"]["total"])

    def test_detail_pagination_keeps_text_json_and_version_without_writes(self):
        original = "  <script>synthetic()</script>\r\n" + "合成😀\n" * 2300 + " 尾部  "
        self.seed(understanding=original)
        before = self.snapshot()
        pieces, offset = [], 0
        while True:
            status, page = self.post("detail", {"person_id": "pinned-person", "offset": offset, "limit": 4000})
            self.assertEqual(200, status)
            self.assertEqual(1, page["item"]["version"])
            self.assertEqual(len(original), page["page"]["total_characters"])
            pieces.append(page["item"]["understanding_text"])
            if not page["page"]["has_more"]:
                break
            offset = page["page"]["next_offset"]
        self.assertEqual(original, "".join(pieces))
        self.assertEqual(before, self.snapshot())
        value = {"自由字段": ["认识", "不确定"], "ordinary": "password is synthetic"}
        self.seed("json-person", understanding=value)
        detail = self.post("detail", {"person_id": "json-person"})[1]
        self.assertEqual("json", detail["item"]["understanding_format"])
        self.assertEqual(value, json.loads(detail["item"]["understanding_text"]))

    def test_extra_pages_are_separate_and_preserve_raw_body_and_data(self):
        original = '  原文\r\n<script>synthetic()</script>\n' * 120
        extra = {"补充": "长附加😀\n" * 1600, "整数": 900719925474099312345, "嵌套": {"空": [], "否": False}}
        self.seed(understanding=original, extra=extra)
        before = self.snapshot()
        bodies, extras, offset = [], [], 0
        while True:
            status, page = self.post("detail", {"person_id": "pinned-person", "offset": offset, "limit": 137})
            self.assertEqual(200, status)
            self.assertEqual("text", page["item"]["understanding_format"])
            self.assertEqual("json", page["item"]["extra_format"])
            bodies.append(page["item"]["understanding_text"])
            extras.append(page["item"]["extra_text"])
            if not page["page"]["has_more"]:
                break
            self.assertGreater(page["page"]["next_offset"], offset)
            offset = page["page"]["next_offset"]
        self.assertEqual(original, "".join(bodies))
        self.assertEqual(extra, json.loads("".join(extras)))
        self.assertEqual(len("".join(bodies)) + len("".join(extras)), page["page"]["total_characters"])
        self.assertEqual(before, self.snapshot())
        for i, value in enumerate((False, 0, [], {})):
            self.seed("scalar-" + str(i), extra=value)
            result = self.post("detail", {"person_id": "scalar-" + str(i)})[1]
            self.assertEqual(value, json.loads(result["item"]["extra_text"]))

    def test_invalid_pages_and_unknown_action_cannot_become_writes(self):
        for body in ({"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 101}, {"query": []}, {"pinned": "true"}):
            self.assertEqual(400, self.post("list", body)[0])
        for body in ({}, {"person_id": ""}, {"person_id": "x", "offset": -1}, {"person_id": "x", "limit": 16001}):
            self.assertEqual(400, self.post("detail", body)[0])

    def test_fixed_assets_do_not_contain_data_credentials_or_allow_path_traversal(self):
        for path in ("/", "/people", "/people/", "/people/app.js", "/people/style.css"):
            asset = static_asset(path)
            self.assertIsNotNone(asset)
            for secret in (HUMAN, HOST, OWNER, MODEL):
                self.assertNotIn(secret.encode(), asset[1])
        for path in ("/people/../control_server.py", "/people/%2e%2e/control_server.py", "/people?token=x", "/people/app.js?token=x"):
            self.assertIsNone(static_asset(path))
        script = static_asset("/people/app.js")[1].decode()
        for forbidden in ("innerHTML", "localStorage", "sessionStorage", "document.cookie"):
            self.assertNotIn(forbidden, script)
        self.assertIn('redirect:"error"', script)
        self.assertIn('credentials:"omit"', script)
        self.assertIn('window.addEventListener("pagehide"', script)

    def test_real_http_home_links_to_anonymous_shell_and_api_remains_authenticated(self):
        self.seed()
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ControlHandler)
        server.application = self.app
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = "http://127.0.0.1:" + str(server.server_address[1])
            with urlopen(base + "/", timeout=5) as response:
                home = response.read().decode()
                self.assertIn('href="/people"', home)
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
                self.assertEqual("no-store", response.headers["Cache-Control"])
                self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
            with urlopen(base + "/people", timeout=5) as response:
                shell = response.read().decode()
                self.assertIn("我眼中的人", shell)
                self.assertNotIn("pinned-person", shell)
            request = Request(base + "/v1/human/people/list", data=b"{}", headers={"Content-Type": "application/json"})
            with self.assertRaises(HTTPError) as failure:
                urlopen(request, timeout=5)
            self.assertEqual(401, failure.exception.code)
            request.add_header("Authorization", "Bearer " + HUMAN)
            with urlopen(request, timeout=5) as response:
                self.assertEqual("pinned-person", json.load(response)["items"][0]["person_id"])
        finally:
            server.shutdown(); server.server_close(); thread.join(5)

    def test_installer_has_visible_entry_without_exposing_human_token(self):
        config = {"STBRAIN_CONTROL_PORT": "18795", "STBRAIN_GATEWAY_PORT": "18796", "STBRAIN_MCP_PORT": "18794",
                  "STBRAIN_GATEWAY_MODEL": "synthetic-model", "STBRAIN_GATEWAY_TOKEN": "synthetic-gateway",
                  "STBRAIN_MCP_TOKEN": "synthetic-mcp", "STBRAIN_HUMAN_TOKEN": HUMAN}
        self.assertEqual("http://127.0.0.1:18795/", human_control_url(config))
        material = connection_text(config)
        self.assertIn("人类控制主页 → 我眼中的人", material)
        self.assertIn("http://127.0.0.1:18795/", material)
        self.assertIn("STBRAIN_HUMAN_TOKEN", material)
        self.assertNotIn(HUMAN, material)


if __name__ == "__main__":
    unittest.main()
