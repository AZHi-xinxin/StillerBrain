"""HTTP migration smoke test. Only the external model is simulated."""
import base64
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4


class AtlasMigrationHttpTests(unittest.TestCase):
    def test_gateway_to_ordinary_mcp(self):
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATHEXT", "SYSTEMDRIVE"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        with tempfile.TemporaryDirectory(prefix="st-migration-http-") as scratch:
            env.update(HOME=scratch, USERPROFILE=scratch, PYTHONIOENCODING="utf-8")
            child = subprocess.run(
                [sys.executable, "-B", "-m", "migration_ui.tests.test_atlas_migration_e2e", "--probe"],
                cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True,
                text=True, encoding="utf-8", timeout=60)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertIn("verified gateway and MCP", child.stdout)


@contextmanager
def services():
    """Bind both servers to OS-assigned loopback ports, in a new installation."""
    import httpx
    import uvicorn
    from scripts.install_stiller import make_config
    from stillerbrain_gateway.server import GatewayApplication, GatewayConfig, _GatewayHandler

    with (tempfile.TemporaryDirectory(prefix="st-install-") as private, socket.socket() as sock,
          ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler) as gateway):
        sock.bind(("127.0.0.1", 0))
        port, gateway_port = sock.getsockname()[1], gateway.server_port
        os.environ.update(make_config(Path(private), "https://upstream.invalid/v1",
                                      "synthetic-upstream", "synthetic-upstream-key",
                                      (port, 8795, gateway_port)))
        from mcp_server import server
        config = GatewayConfig.from_env()
        gateway.application = GatewayApplication(config)
        mcp = uvicorn.Server(uvicorn.Config(server.mcp.streamable_http_app(), host="127.0.0.1",
                                            port=port, log_level="error", access_log=False, ws="none"))
        worker = threading.Thread(target=mcp.run, kwargs={"sockets": [sock]}, daemon=True)
        http = threading.Thread(target=gateway.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        http.start()
        try:
            deadline = time.monotonic() + 6
            while not mcp.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Test MCP failed to start")
                time.sleep(0.02)
            with httpx.Client(base_url=f"http://127.0.0.1:{gateway_port}/v1/st/migration/",
                              headers={"Authorization": "Bearer " + config.human_token},
                              trust_env=False, timeout=5) as client:
                yield client, config, server
        finally:
            gateway.shutdown()
            http.join(2)
            jobs = gateway.application.migration
            if jobs.worker:
                jobs.worker.join(4)
            if jobs.ledger and not (jobs.worker and jobs.worker.is_alive()):
                jobs.ledger.close()
            gateway.application.close_short_term()
            gateway.application.upstream.close()
            mcp.should_exit = True
            worker.join(4)


def probe(client, config, server):
    from migration_ui.atlas_import import describe
    from tests.test_onboarding import ModuleOneOnboardingTests

    test = unittest.TestCase()
    database = Path(os.environ["STBRAIN_DB_PATH"])
    fixture = ModuleOneOnboardingTests()
    fixture.database, fixture.store = database, server.onboarding
    fixture.owner, fixture.model = server.OWNER_ID, server.MODEL_ID
    fixture.bootstrap_live()

    def rows(sql):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(sql).fetchall()

    core = rows("SELECT * FROM self_model_revisions")
    wakes = rows("SELECT * FROM brain_wake_sessions")
    test.assertTrue(core)

    original = "  旧相册落下的照片\r\n我记得那年院子里飘着雪。\n"
    chat_body = "我和她约好周末去看海。想到海风，我已经开始期待了。"
    model_key = "synthetic-organiser-key"
    prompt = "请从我的视角写下当时心里的温度。"
    keywords = ["约定", "海风", "周末", "照片", "冬天"]
    calls = []

    def model(_transport, url, *, headers, payload, **kwargs):
        test.assertEqual(url, "https://model.example/v1/chat/completions")
        test.assertEqual(headers["Authorization"], "Bearer " + model_key)
        test.assertEqual(payload["model"], "synthetic-organiser")
        text = json.dumps(payload["messages"], ensure_ascii=False)
        test.assertIn(prompt, text)
        for secret in (config.human_token, server.MCP_TOKEN, config.gateway_token, model_key,
                       "photo-1", "SKIP-SELF-LAYER", "SKIP-WINDOW", "SKIP-THINK", "SKIP-CONFIG"):
            test.assertNotIn(secret, text)
        chat = "周末去看海" in text
        if not chat:
            test.assertIn("旧相册落下的照片", text)
        item = dict(through=2 if chat else 1, category="emotional_memory", keywords=keywords,
                    title="我盼着周末的海风。" if chat else "我记得冬天的院子。",
                    summary="我期待和她一起看海。" if chat else "我捡起旧照片，想起了落雪的日子。")
        if chat:
            item["content"] = chat_body
        calls.append(item)
        message = {"role": "assistant", "content": json.dumps({"items": [item]}, ensure_ascii=False)}
        return json.dumps({"choices": [{"message": message}]}).encode()

    def read(response):
        test.assertTrue(response.is_success, (response.status_code, response.text))
        for private in (model_key, config.human_token, server.MCP_TOKEN, "SKIP-SELF-LAYER",
                        "旧相册落下的照片", "周末去看海"):
            test.assertNotIn(private, response.text)
        return response.json()

    def migrate(mode, records, preview=False):
        data = base64.b64encode(json.dumps(records, ensure_ascii=False).encode()).decode()
        request = dict(request_id=str(uuid4()), mode=mode, timezone="Asia/Shanghai", consent=True,
                       group_by="day" if mode == "chat" else "event",
                       source=dict(kind="file", format="json", base64=data, read_consent=True),
                       model=dict(url="https://model.example/v1", key=model_key,
                                  model="synthetic-organiser", prompt=prompt))
        if preview:
            before = len(calls)
            headers = {"Content-Type": "application/octet-stream"}
            raw = json.dumps({"conversations": [
                {"messages": [dict(role="user", content="SKIP-WINDOW")]},
                {"messages": [*records, dict(role="tool", content="SKIP-THINK")]}],
                "settings": {"token": "SKIP-CONFIG"}}).encode()
            receipt = client.post("preview/auto", content=raw, headers=headers)
            test.assertEqual(receipt.status_code, 200)
            result = receipt.json()
            test.assertNotIn("SKIP-CONFIG", receipt.text)
            test.assertEqual([row["messages"] for row in result["sessions"]], [1, 2])
            test.assertEqual(len(calls), before)
            source = dict(kind="preview", upload_id=result["upload_id"], selected=[1], read_consent=True)
            for fields in ({"selected": [0, 0]}, {"selected": []}, {"selected": [True]}, {"selected": [2]},
                           {"read_consent": False}, {"sessions": records}):
                test.assertEqual(client.post("start", json=dict(request, source=source | fields)).status_code, 400)
            test.assertEqual(len(calls), before)
            request["source"] = source
        read(client.post("start", json=request))
        deadline = time.monotonic() + 10
        while True:
            status = read(client.get("status"))
            if status["phase"] not in ("reading", "running"):
                break
            test.assertLess(time.monotonic(), deadline, status)
            time.sleep(0.02)
        test.assertEqual(status["phase"], "done", status)
        test.assertEqual(status["request_id"], request["request_id"])
        test.assertEqual(read(client.post("start", json=request)), status)
        if preview:
            replay = request | {"request_id": str(uuid4())}
            test.assertEqual(client.post("start", json=replay).status_code, 400)
        test.assertEqual(status["failed"] + status["unknown"], 0, status)
        test.assertEqual(status["completed"], status["total"], status)
        return status["stored"], status["skipped"]

    test.assertIn(client.get("status", headers={"Authorization": "Bearer " + config.gateway_token})
                  .status_code, (401, 403))
    options = read(client.get("options"))
    test.assertIn("第一人称", options["default_prompt"])
    caps = options["chat_preview"]
    test.assertEqual(caps["max_bytes"], 256 * 1024**2)
    test.assertEqual(caps["max_archive_bytes"], 1024**3)
    test.assertEqual(caps["max_db_bytes"], 384 * 1024**2)
    test.assertEqual(caps["max_data_bytes"], 128 * 1024**2)
    test.assertIn("Kelivo", options["chat_preview"]["frontends"])
    test.assertIn("db", options["chat_preview"]["formats"])
    templates = options["default_prompts"]
    test.assertEqual(set(templates), {"chat", "library"})
    test.assertTrue(templates["chat"].startswith("根据聊天记录整理"))
    test.assertNotIn("搬迁", templates["chat"])
    test.assertIn("原文由程序逐字保存", templates["library"])
    test.assertNotIn("聊天记录", templates["library"])
    for template in templates.values():
        test.assertIn("绝不用user/用户", template)
        test.assertIn("至少五个", template)
    page = client.get("", headers={"Authorization": ""})
    test.assertEqual(page.status_code, 200)
    test.assertIn("模块一", page.text)
    test.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
    for resource in ("atlas.css", "atlas.js"):
        response = client.get(resource)
        test.assertEqual(response.status_code, 200)
        test.assertNotIn(config.human_token, response.text)
    for token in ("", server.MCP_TOKEN, config.gateway_token):
        for method, route in [("GET", "options"), ("GET", "status"), ("POST", "cancel"), ("POST", "start"),
                              ("POST", "preview/auto"), ("POST", "discard")]:
            test.assertEqual(client.request(method, route, headers={"Authorization": "Bearer " + token if token else ""}).status_code, 401)
    cross = {"Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site"}
    test.assertEqual(client.post("cancel", headers=cross, json={}).status_code, 400)
    binary = {"Content-Type": "application/octet-stream"}
    test.assertEqual(client.post("preview/txt", headers=cross | binary, content=b"test").status_code, 400)
    test.assertEqual(client.post("preview/txt", json={"text": "x"}).status_code, 400)
    with patch.multiple("migration_ui.chat_preview", DATA_LIMIT=32, DB_LIMIT=48, MAX_ARCHIVE=64):
        for fmt, prefix, size in (("auto", b"{}", 33), ("db", b"SQLite format 3\0", 49),
                                  ("zip", b"PK\x03\x04", 65), ("zip", b"{}", 33)):
            oversized = client.post("preview/" + fmt, content=prefix.ljust(size, b"X"), headers=binary)
            test.assertEqual(oversized.status_code, 413)
            test.assertEqual(oversized.json(), {"error": describe("chat_size_limit")})
    with patch("migration_ui.chat_preview.shutil.disk_usage") as usage:
        usage.return_value.free = 0
        full = client.post("preview/txt", content=b"test", headers=binary)
        test.assertEqual(full.status_code, 400)
        test.assertEqual(full.json(), {"error": describe("preview_space_limit")})
        test.assertIn("空间", full.json()["error"])
    uid = read(client.post("preview/txt", content=b"test", headers=binary))["upload_id"]
    test.assertEqual(read(client.post("discard", json={"upload_id": uid})), {"ok": True})
    proxied = {"Origin": "https://st.example", "Sec-Fetch-Site": "same-origin"}
    test.assertEqual(client.post("cancel", headers=proxied, json={"request_id": "absent"}).status_code, 409)
    test.assertEqual(client.post("start", json=[]).status_code, 400)
    test.assertEqual(client.post("start", headers={"Content-Type": "application/json"},
                                 content=b'{"consent":false,"consent":true}').status_code, 400)
    test.assertEqual(read(client.get("status"))["phase"], "idle")
    library = [{"id": "photo-1", "content": original},
               {"id": "self", "module": "self_model", "content": "SKIP-SELF-LAYER"}]
    chat = [{"role": "user", "content": "周末去看海，好吗？", "timestamp": "2026-12-15T17:00:00Z"},
            {"role": "assistant", "content": "我已经开始期待了。", "timestamp": "2026-12-15T17:01:00Z"}]
    with patch("migration_ui.atlas_import.ExternalTransport.request", model):
        for mode, records, excluded in (("library", library, 1), ("chat", chat, 0)):
            test.assertEqual(migrate(mode, records, preview=mode == "chat"), (1, excluded))
            test.assertEqual(migrate(mode, records), (0, 1 + excluded))
    test.assertEqual(len(calls), 2)
    memories = rows("SELECT original_text,summary,keywords_json FROM emotion_memories ORDER BY rowid")
    test.assertEqual([row[0] for row in memories], [original, chat_body])
    for (_, summary, tags), item in zip(memories, calls):
        test.assertIn(item["title"], summary)
        test.assertIn(item["summary"], summary)
        test.assertEqual(json.loads(tags), keywords)
    test.assertIn("2026-12-16", memories[1][1])
    ledger, = database.parent.glob("atlas-*/migration-ui/ledger.sqlite")
    with closing(sqlite3.connect(ledger)) as db:
        test.assertEqual(db.execute("SELECT count(*) FROM sources").fetchone()[0], 0)
        test.assertEqual(db.execute("SELECT state FROM items").fetchall(), [("STORED",)] * 2)
        receipt_dump = "\n".join(db.iterdump())
    for sensitive in (prompt, model_key, config.human_token, server.MCP_TOKEN, original, chat_body):
        test.assertNotIn(sensitive, receipt_dump)
    test.assertEqual(core, rows("SELECT * FROM self_model_revisions"))
    test.assertEqual(wakes, rows("SELECT * FROM brain_wake_sessions"))


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        with services() as args:
            # Keep even misrouted requests inside the pair of temporary listeners.
            ports = {int(os.environ["STBRAIN_" + name + "_PORT"]) for name in ("GATEWAY", "MCP")}

            def local_only(event, args):
                if event in ("socket.connect", "socket.getaddrinfo"):
                    host, port = args[1][:2] if event == "socket.connect" else args[:2]
                    if host != "127.0.0.1" or int(port) not in ports:
                        raise AssertionError("Unexpected network request during migration")

            sys.addaudithook(local_only)
            probe(*args)
        print("verified gateway and MCP")
    else:
        unittest.main()
