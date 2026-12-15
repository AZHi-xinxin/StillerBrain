"""Full client HTTP -> ST -> simulated native Claude Messages, including tool replay."""
import copy
import json
import threading
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer

import httpx

from stillerbrain_gateway.opus_bridge import MESSAGES_URL, OpusTurnState, project_opus
from stillerbrain_gateway.server import GatewayApplication, _GatewayHandler
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.tests.test_opus_request import call, result, msg, payload, tool
from stillerbrain_gateway.tests.test_opus_response import START, END, SIGNATURE, block, final, frames, wire
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl
from stillerbrain_gateway.tests.test_zenmux_cache import OPUS, HEADERS

ROUTE = OPUS[1]
SUMMARY = {"type": "thinking", "thinking": "公开摘要", "signature": SIGNATURE}


def use(ident):
    return {"type": "tool_use", "id": ident, "name": "lookup", "input": {"n": 1}}


class OpusBridgeTests(unittest.TestCase):
    def test_scoped_transport_and_unsupported_options(self):
        req = payload()
        self.assertIsNotNone(project_opus(ROUTE, req, OpusTurnState(), None))
        for route in (OPUS[0], replace(ROUTE, public_model="other"),
                      replace(ROUTE, managed=True), replace(ROUTE, api_mode="responses"),
                      replace(ROUTE, upstream_base_url="https://zenmux.ai.example.invalid/api/v1"),
                      replace(ROUTE, upstream_model="anthropic/claude-opus-4.6")):
            self.assertIsNone(project_opus(route, dict(req, model=route.upstream_model), OpusTurnState(), None))
        for override in ({"tool_choice": "required"}, {"response_format": {"type": "json_object"}},
                         {"reasoning_effort": "none"}, {"provider": {"order": ["a"]}}):
            state = OpusTurnState()
            self.assertIsNone(project_opus(ROUTE, dict(req, **override), state, None))
            self.assertIsNone(project_opus(ROUTE, req, state, None))
        self.assertIsNone(project_opus(ROUTE, req, OpusTurnState(), 9))

    def test_chat_cache_markers_stay_on_chat_transport(self):
        marker = {"prompt_cache_breakpoint": {"mode": "explicit"}}
        for req in (payload(msg("user", [{"type": "text", "text": "start", **marker}])),
                    payload(tools=[{"type": "function", "function": {"name": "lookup", **marker}}])):
            original = copy.deepcopy(req)
            state = OpusTurnState()
            self.assertIsNone(project_opus(ROUTE, req, state, None))
            self.assertTrue(state.original_transport)
            self.assertEqual(req, original)
        native = payload(msg("user", [{"type": "text", "text": "start",
                                      "cache_control": {"type": "ephemeral", "ttl": "1h"}}]))
        _, data = project_opus(ROUTE, native, OpusTurnState(), None)
        self.assertEqual("1h", json.loads(data)["messages"][0]["content"][0]["cache_control"]["ttl"])

    def test_separate_turns_and_merged_steps(self):
        state = OpusTurnState()
        state.remember([SUMMARY, use("x"), use("y")])
        state.remember([dict(SUMMARY, signature="second"), use("z")])
        self.assertNotIn(SIGNATURE, repr(state))
        calls = [call(k) for k in ("x", "y", "z")]
        p = payload(msg("user", "start"), msg("assistant", None, tool_calls=calls),
                    result("x"), result("y"), result("z"))
        original = copy.deepcopy(p)
        _, data = project_opus(ROUTE, p, state, None)
        m = json.loads(data)["messages"]
        self.assertEqual(["user", "assistant", "user", "assistant", "user"], [x["role"] for x in m])
        self.assertEqual(SUMMARY, m[1]["content"][0])
        self.assertEqual("second", m[3]["content"][0]["signature"])
        self.assertEqual(p, original)
        self.assertNotIn(SIGNATURE.encode(), project_opus(ROUTE, p, OpusTurnState(), None)[1])
        broken = copy.deepcopy(p)
        del broken["messages"][1]["tool_calls"][0]["id"]
        self.assertIsNone(project_opus(ROUTE, broken, copy.deepcopy(state), None))
        calls[0]["function"]["arguments"] = '{"n":2}'
        self.assertIsNone(project_opus(ROUTE, p, state, None))

    def start(self, handler):
        upstream = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
        self.addCleanup(upstream.close)
        app = GatewayApplication(replace(config(), extra_routes=tuple(OPUS), context_layout="tail-context-v2"),
                                 control=DataControl(), upstream=upstream)
        self.addCleanup(app.close_short_term)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        server.application = app
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        client = httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}",
                              headers={**HEADERS, "Authorization": "Bearer " + config().gateway_token},
                              trust_env=False, timeout=6)
        self.addCleanup(client.close)
        return client

    def test_gateway_stream_signed_tool_and_cache_usage(self):
        sent = []

        def provider(req):
            sent.append(req)
            if len(sent) == 1:
                blocks = [*block(0, SUMMARY), *block(1, use("read1"))]
                stop = final("tool_use")
            else:
                blocks = block(0, {"type": "text", "text": "done"})
                stop = final("end_turn")
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=wire([START, *blocks, stop, END]))

        client = self.start(provider)
        messages = [msg("system", "Stable."), msg("user", "old"), msg("assistant", "ok"),
                    msg("system", "today", name="orbis_host_data_v1"), msg("user", "query")]
        body = dict(model=ROUTE.public_model, stream=True, messages=messages, tools=[tool()])
        for step in (1, 2):
            res = client.post("/v1/chat/completions", json=body)
            self.assertEqual((res.status_code, len(sent)), (200, step))
            self.assertEqual(str(sent[-1].url), MESSAGES_URL)
            self.assertEqual(sent[-1].headers["x-api-key"], ROUTE.api_key)
            self.assertNotIn("authorization", sent[-1].headers)
            self.assertNotIn(SIGNATURE, res.text)
            self.assertIn("[DONE]", res.text)
            rows = frames(res.content)
            self.assertFalse(any("error" in d for d in rows))
            self.assertTrue(all(d["model"] == ROUTE.public_model for d in rows))
            choices = [c for row in rows for c in row["choices"]]
            self.assertEqual("tool_calls" if step == 1 else "stop", choices[-1]["finish_reason"])
            usage = next(row["usage"] for row in rows if row.get("usage"))
            self.assertEqual(407, usage["prompt_tokens"])
            self.assertEqual(300, usage["prompt_tokens_details"]["cached_tokens"])
            wire_in = json.loads(sent[-1].content)
            self.assertEqual("summarized", wire_in["thinking"]["display"])
            self.assertIn("ST_HOST_DATA_V3", str(wire_in["messages"]))
            self.assertEqual("1h", wire_in["messages"][0]["content"][-1]["cache_control"]["ttl"])
            if step == 1:
                self.assertEqual("公开摘要", "".join(c["delta"].get("reasoning_content", "") for c in choices))
                calls = [a for c in choices for a in c["delta"].get("tool_calls", [])]
                self.assertEqual(1, len(calls))
                calls[0].pop("index", None)
                messages.extend([msg("assistant", None, tool_calls=calls), result("read1")])
            else:
                self.assertEqual("done", "".join(c["delta"].get("content", "") for c in choices))
                self.assertEqual(SUMMARY, wire_in["messages"][-2]["content"][0])
                self.assertEqual("tool_result", wire_in["messages"][-1]["content"][0]["type"])

    def test_nonstream_and_original_46_and_auxiliary(self):
        seen = []
        def provider(request):
            seen.append(str(request.url))
            if str(request.url) == MESSAGES_URL:
                return httpx.Response(200, json={"id": "demo", "stop_reason": "end_turn",
                    "content": [SUMMARY, {"type": "text", "text": "ok"}]})
            return httpx.Response(200, json={"id": "demo", "model": json.loads(request.content)["model"],
                "choices": [{"index": 0, "message": msg("assistant", "ok"), "finish_reason": "stop"}]})
        client = self.start(provider)
        for model in (ROUTE.public_model, OPUS[0].public_model, ROUTE.auxiliary_model):
            res = client.post("/v1/chat/completions", json={"model": model, "messages": [msg("user", "q")]})
            self.assertEqual(200, res.status_code)
            message = res.json()["choices"][0]["message"]
            self.assertEqual("ok", message["content"])
            self.assertNotIn(SIGNATURE, res.text)
            self.assertEqual("公开摘要" if model == ROUTE.public_model else None, message.get("reasoning_content"))
        self.assertEqual([MESSAGES_URL, ROUTE.completion_url, ROUTE.completion_url], seen)

    def test_upstream_failure_is_not_retried(self):
        seen = []
        def provider(req):
            seen.append(str(req.url))
            return httpx.Response(429, json={"error": {"message": SIGNATURE}})
        res = self.start(provider).post("/v1/chat/completions", json={
            "model": ROUTE.public_model, "messages": [msg("user", "test")], "stream": True})
        self.assertEqual([MESSAGES_URL], seen)
        self.assertNotIn(SIGNATURE, res.text)
        self.assertEqual(res.status_code, 429)
