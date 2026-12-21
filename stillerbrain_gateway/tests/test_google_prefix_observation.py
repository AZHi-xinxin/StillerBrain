"""Offline final-wire and anonymous usage checks through the real HTTP handler."""
import json
import threading
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from uuid import uuid4

import httpx

from stillerbrain_gateway.cache_layout import apply_carbon_layout
from stillerbrain_gateway.context_wire_evidence import observe_stable_context
from stillerbrain_gateway.google_prefix import GooglePrefixWindow, client_markers
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, _GatewayHandler, _PERFORMANCE_LOGGER
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.tests.test_google_user_data_layout import GOOGLE_BASE
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl

ROUTE = GatewayRoute("test-google", GOOGLE_BASE, "gemini-4-carbon", "synthetic")
RULE = {"role": "system", "content": "policy not logged"}
HUMAN = {"role": "user", "content": "question not logged"}
BODY = {"messages": [RULE, HUMAN], "tools": [{"name": "schema not logged"}]}


class PrefixTests(unittest.TestCase):
    def setUp(self):
        self.window = GooglePrefixWindow()

    def run_turn(self, body=BODY, thread="thread-secret", route=ROUTE, turn="turn-001", size=200):
        return self.window.compare(thread, route, turn, body, size)

    def test_metadata_only(self):
        self.assertEqual({"step_index": None, "wake_source": None}, client_markers({}))
        for bad in ("-1", "0.5", "10000", "６", "secret-text"):
            self.assertEqual(client_markers({"x-orbis-step-index": bad, "x-orbis-wake-source": bad}),
                             {"step_index": None, "wake_source": None})
        for source in ("human", "sentinel", "geofence", "body_drive", "event", "voice", "hidden_decision"):
            self.assertEqual(client_markers({"x-orbis-step-index": "0", "x-orbis-wake-source": source}),
                             {"step_index": 0, "wake_source": source})

    def test_references_isolated_and_expired(self):
        with patch("stillerbrain_gateway.google_prefix.time.monotonic", return_value=1):
            self.assertFalse(self.run_turn()["compared"])
            self.assertFalse(self.run_turn(thread="second")["compared"])
            self.assertFalse(self.run_turn(route=replace(ROUTE, upstream_model="another"))["compared"])
            self.assertFalse(self.run_turn(route=replace(ROUTE, public_model="other"))["compared"])
            self.assertTrue(self.run_turn()["compared"])
        with patch("stillerbrain_gateway.google_prefix.time.monotonic", return_value=1802):
            self.assertFalse(self.run_turn()["compared"])
        for n in range(17):
            self.run_turn(thread=str(n))
        self.assertFalse(self.run_turn()["compared"])

    def test_differences_preserve_the_boundary(self):
        self.run_turn()
        longer = dict(BODY, messages=[RULE, HUMAN, {"role": "assistant", "content": "ok"}])
        same = self.run_turn(longer)
        self.assertTrue(same["same_turn"])
        self.assertFalse(same["system_changed"] or same["tools_changed"])
        self.assertEqual((2, "append"), (same["common_messages"], same["first_difference"]))
        self.assertEqual(sum(len(json.dumps(x, separators=(",", ":")).encode()) for x in [RULE,HUMAN]),
                         same["common_message_bytes"])
        self.assertEqual((None, 0, 1), (same["previous_first_role"], same["previous_tail_messages"],
                                        same["tail_messages"]))
        shorter = self.run_turn(turn="turn-002")
        self.assertEqual(("assistant", 1, 0), (shorter["previous_first_role"],
                                               shorter["previous_tail_messages"], shorter["tail_messages"]))
        self.assertFalse(shorter["same_turn"])
        self.assertEqual("shorter", shorter["first_difference"])
        changed = self.run_turn(dict(BODY, messages=[RULE, dict(HUMAN, content="other")], tools=[]))
        self.assertTrue(changed["tools_changed"])
        self.assertEqual((1, "user"), (changed["common_messages"],changed["first_difference"]))
        system = self.run_turn(dict(BODY, messages=[dict(RULE, content="new"), HUMAN]), turn=None)
        self.assertTrue(system["system_changed"])
        self.assertIsNone(system["same_turn"])
        self.assertEqual((0, "system"), (system["common_messages"],system["first_difference"]))
        self.assertNotIn("not logged", json.dumps([changed, shorter, same, system]))

    def test_carbon_boundary_identifies_previous_host_data_without_text(self):
        def wire(messages, note):
            projected = apply_carbon_layout(messages, {"role": "system", "content": note})
            return json.loads(json.dumps(dict(BODY, messages=projected)))

        first = wire([HUMAN], "private-memory-a")
        current = wire([HUMAN, {"role": "assistant", "content": "answer"}, HUMAN], "private-memory-b")
        self.run_turn(first)
        changed = self.run_turn(current, turn="turn-002")
        self.assertEqual(("user", "assistant", "previous"),
                         (changed["previous_first_role"], changed["first_difference"], changed["host_data_boundary"]))
        self.assertEqual((1, 3), (changed["previous_tail_messages"], changed["tail_messages"]))
        self.assertFalse(changed["tools_changed"] or changed["system_changed"])
        added = self.run_turn(first)
        self.assertEqual(("assistant", "user", "current"),
                         (added["previous_first_role"], added["first_difference"], added["host_data_boundary"]))
        updated = self.run_turn(wire([HUMAN], "private-memory-c"))
        self.assertEqual("both", updated["host_data_boundary"])
        for marker in ("private-memory", "not logged", "thread-secret", "turn-00", "st_provider_host_data"):
            self.assertNotIn(marker, json.dumps([changed, added, updated]))

    def test_untrusted_labels_and_responses_roles(self):
        self.run_turn({"messages": [{"role": "custom-secret", "content": "private"}]})
        message = dict(HUMAN, name="st_provider_host_data_v1")
        changed = self.run_turn({"messages": [message]})
        self.assertEqual("other", changed["previous_first_role"])
        self.assertNotIn("host_data_boundary", changed)
        self.assertNotIn("custom-secret", json.dumps(changed))
        def observe(kind):
            return self.window.compare("thread", ROUTE, None, {"input": [{"type": kind}]}, 100,
                                       api_mode="responses")
        observe("function_call")
        event = observe("function_call_output")
        self.assertEqual(("assistant", "tool"), (event["previous_first_role"], event["first_difference"]))

    def test_large_or_invalid_wire_never_reports_false_equality(self):
        many = dict(messages=[HUMAN]*2050)
        self.run_turn(many)
        limited = self.run_turn(many)
        self.assertEqual((2048, True, "unknown"), (limited["common_messages"],limited["limited"],
                                                    limited["first_difference"]))
        self.assertNotIn("previous_tail_messages", limited)
        self.assertNotIn("previous_first_role", limited)
        at_limit = self.run_turn({"messages": [HUMAN]*2048})
        self.assertEqual(("shorter", "user", 2), (at_limit["first_difference"], at_limit["previous_first_role"],
                                                  at_limit["previous_tail_messages"]))
        self.assertTrue(self.run_turn(size=5_000_000)["skipped"])
        self.assertFalse(self.run_turn()["compared"])
        self.assertTrue(self.run_turn({"messages": None})["skipped"])

    def test_secondary_failure_does_not_erase_stable_evidence(self):
        content = json.dumps(BODY).encode()
        self.assertEqual(observe_stable_context(content, RULE, "chat_completions"),
                         observe_stable_context(content, RULE, "chat_completions", on_payload=lambda _: 1/0))


class HTTPUsageTests(unittest.TestCase):
    def setUp(self):
        self.wire = []
        self.events = []
        self.signal = threading.Event()
        self.cfg = replace(config(), extra_routes=(ROUTE,), context_layout="tail-context-v2")
        self.upstream = httpx.Client(transport=httpx.MockTransport(self.answer), trust_env=False)
        self.app = GatewayApplication(self.cfg, control=DataControl(), upstream=self.upstream)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0),_GatewayHandler)
        self.httpd.application = self.app
        self.worker = threading.Thread(target=self.httpd.serve_forever, args=(.02,), daemon=True)
        self.worker.start()
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.httpd.server_port}",trust_env=False)

    def tearDown(self):
        self.client.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.worker.join(2)
        self.app.close_short_term()
        self.upstream.close()

    def answer(self, request):
        self.wire.append((request.headers, request.content))
        payload = json.loads(request.content)
        usage = {"prompt_tokens": 18, "completion_tokens": 1}
        response = {"choices":[{"index":0, "message":{"role":"assistant","content":"answer"},
                                 "finish_reason":"stop"}], "usage":usage, "model":payload["model"]}
        if payload.get("stream"):
            usage["prompt_tokens_details"] = {"cached_tokens": 0}
            choice = response["choices"][0]
            choice["delta"] = choice.pop("message")
            sse = b"data: " + json.dumps(response).encode() + b"\n\ndata: [DONE]\n\n"
            return httpx.Response(200, content=sse, headers={"Content-Type":"text/event-stream"})
        return httpx.Response(200, json=response)

    def submit(self, *, model=ROUTE.public_model, stream=False, markers=None):
        self.signal.clear()
        def record(fmt, text):
            self.events.append(json.loads(text))
            self.signal.set()
        headers = {"Authorization":"Bearer "+self.cfg.gateway_token, "X-ST-Thread-ID":"thread-secret",
                   "X-ST-Request-ID": uuid4().hex, **(markers or {})}
        with patch.object(_PERFORMANCE_LOGGER, "info", side_effect=record):
            r = self.client.post("/v1/chat/completions", headers=headers,
                                 json={"model":model, "stream":stream, "messages":[RULE,HUMAN]})
            self.assertEqual(200, r.status_code)
            self.assertTrue(self.signal.wait(3))
        self.assertEqual(headers["X-ST-Request-ID"], r.headers.get("X-ST-Request-ID"))
        row = self.events[-1]
        self.assertNotIn(headers["X-ST-Request-ID"], json.dumps(row))
        return r, row

    def test_usage_id_exact_join_zero_vs_missing_and_no_hints_forwarded(self):
        turn = str(uuid4())
        hints = {"X-Orbis-Turn-ID":turn, "X-Orbis-Step-Index":"5", "X-Orbis-Wake-Source":"geofence"}
        first, a = self.submit(markers=hints)
        second, b = self.submit(stream=True, markers=hints)
        self.assertIn("[DONE]", second.text)
        self.assertNotEqual(a["request_id"], b["request_id"])
        for response, row in ((first,a), (second,b)):
            event = row["google_prefix"]
            self.assertRegex(row["request_id"], r"^[a-f0-9]{32}$")
            self.assertEqual(row["request_id"],response.headers["X-ST-Usage-ID"])
            self.assertEqual(row["request_id"],event["usage_id"])
            self.assertEqual("gemini-4-carbon",row["model"])
            self.assertEqual((5,"geofence",False), (event["step_index"],event["wake_source"],row["continuation"]))
            for marker in (turn, "thread-secret", "not logged", "X-Orbis-"):
                self.assertNotIn(marker, json.dumps(row))
        self.assertFalse(a["google_prefix"]["compared"])
        self.assertTrue(b["google_prefix"]["same_turn"])
        self.assertNotIn("prompt_cache_hit_tokens", a["usage_snapshot"])
        self.assertEqual(0, b["usage_snapshot"]["prompt_cache_hit_tokens"])
        for h, content in self.wire:
            self.assertFalse(any(k.startswith(("x-orbis-", "x-st-")) for k in h))
            for marker in (turn, "geofence", "X-Orbis-"):
                self.assertNotIn(marker.encode(), content)

    def test_old_client_malformed_and_other_route(self):
        self.app.control.frames = "stable-only"
        response, first = self.submit()
        self.assertIn("X-ST-Usage-ID", response.headers)
        self.assertIsNone(first["google_prefix"]["step_index"])
        _, second = self.submit(markers={"x-orbis-turn-id":"*", "x-orbis-step-index":"1e99",
                                        "x-orbis-wake-source":"bad-source"})
        self.assertIsNone(second["google_prefix"]["same_turn"])
        self.assertIsNone(second["google_prefix"]["wake_source"])
        self.assertNotIn("bad-source",json.dumps(second))
        self.assertEqual(self.wire[0][1], self.wire[1][1])
        response, other = self.submit(model=self.cfg.public_model)
        self.assertNotIn("X-ST-Usage-ID", response.headers)
        self.assertNotIn("google_prefix", other)
