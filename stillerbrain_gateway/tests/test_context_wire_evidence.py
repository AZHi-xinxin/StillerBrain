"""Check final requests without adding prompts, calls, or private log values."""
import copy
from dataclasses import replace
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from unittest.mock import patch

import httpx

from stillerbrain_gateway.context_wire_evidence import observe_stable_context
from stillerbrain_gateway.server import GatewayApplication, _GatewayHandler, _RequestPerformance
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.tests.test_gateway_control_integration import DirectControlClient
from stillerbrain_gateway.tests.test_gateway import FakeControl
from stillerbrain_gateway.tests.test_responses_adapter import response as responses_reply
from mcp_server.control_server import ControlApplication
from runtime.ordinary_access import authenticated_ordinary_operation
from tests import test_onboarding as fixtures

PIN = "SYNTHETIC PRIVATE PIN: first line\nsecond line with 中文."


class ContextWireEvidenceTests(unittest.TestCase):
    def observe(self, messages, expected=PIN, mode="chat_completions", **extra):
        payload = {"messages" if mode == "chat_completions" else "input": messages, **extra}
        before = copy.deepcopy(payload)
        raw = json.dumps(payload, ensure_ascii=False).encode()
        result = observe_stable_context(raw, {"role": "system", "content": expected} if expected else None, mode)
        self.assertEqual(before, payload)
        self.assertEqual(len(raw), result["outbound_wire_bytes"])
        self.assertNotIn(PIN, json.dumps(result))
        self.assertEqual(5, len(result))
        return result

    def test_stable_preserved_in_system_or_developer_not_untrusted_echo(self):
        for role in ("system", "developer", "user", "assistant", "tool"):
            with self.subTest(role=role):
                result = self.observe([{"role": role, "content": PIN}])
                self.assertTrue(result["outbound_context_checked"])
                self.assertEqual(role in {"system", "developer"}, result["outbound_stable_preserved"])

    def test_missing_or_partial_or_changed_frame_is_not_preserved(self):
        for content in ("", PIN[:-1], PIN.replace("中文", "changed")):
            with self.subTest(content=content):
                self.assertFalse(self.observe([{"role": "system", "content": content}])["outbound_stable_preserved"])

    def test_provider_merged_text_and_text_parts(self):
        cases = ["[System block]\n" + PIN + "\n\nOther block",
                 [{"type": "text", "text": part} for part in PIN.split("\n")]]
        for content in cases:
            self.assertTrue(self.observe([{"role": "system", "content": content}])["outbound_stable_preserved"])

    def test_anthropic_observes_top_level_system_only_in_native_mode(self):
        top = [{"type": "text", "text": PIN}]
        user = [{"role": "user", "content": PIN}]
        observed = observe_stable_context(json.dumps({"system": top, "messages": user}).encode(),
                                          {"content": PIN}, "anthropic_messages")
        self.assertTrue(observed["outbound_stable_preserved"])
        self.assertEqual(1, observed["outbound_system_message_count"])
        self.assertNotIn(PIN, str(observed))
        self.assertFalse(self.observe(user, system=top)["outbound_stable_preserved"])

    def test_no_expected_is_unknown_not_success(self):
        result = self.observe([{"role": "system", "content": "anything"}], expected=None)
        self.assertTrue(result["outbound_context_checked"])
        self.assertFalse(result["outbound_stable_expected"])
        self.assertIsNone(result["outbound_stable_preserved"])

    def test_responses_carriers(self):
        result = self.observe([{"role": "developer", "content": [{"type": "input_text", "text": PIN}]}], mode="responses")
        self.assertTrue(result["outbound_stable_preserved"])
        self.assertTrue(self.observe([], mode="responses", instructions=PIN)["outbound_stable_preserved"])

    def test_malformed_or_unsupported_shape_remains_unknown(self):
        expected = {"role": "system", "content": PIN}
        for raw, mode in [(b"not json", "chat_completions"), (b"[]", "chat_completions"),
                          (b'{"messages":null}', "chat_completions"),
                          (b'{"messages":[{"role":"system","content":12}]}', "chat_completions"),
                          (b'{"messages":[]}', "unknown")]:
            with self.subTest(raw=raw, mode=mode):
                result = observe_stable_context(raw, expected, mode)
                self.assertFalse(result["outbound_context_checked"])
                self.assertIsNone(result["outbound_stable_preserved"])

    def test_responses_observed_after_actual_adapter(self):
        sent, observed = [], []
        def handle(request):
            sent.append(request.content)
            return httpx.Response(200, json=responses_reply())
        client = httpx.Client(transport=httpx.MockTransport(handle), trust_env=False)
        self.addCleanup(client.close)
        app = GatewayApplication(config(), control=FakeControl(), upstream=client)
        self.addCleanup(app.close_short_term)
        route = replace(app.default_route, api_mode="responses", upstream_base_url="https://api.openai.com/v1", upstream_model="gpt-6-astra")
        before = json.dumps({"model": route.upstream_model, "messages": [
            {"role": "system", "content": PIN}, {"role": "user", "content": "synthetic input"}]}).encode()
        with app.upstream_stream(route, content=before, context_observer=lambda raw:
                observed.append(observe_stable_context(raw, {"content": PIN}, route.api_mode))) as response:
            b"".join(response.iter_bytes())
        self.assertEqual(1, len(sent)); self.assertEqual(1, len(observed))
        self.assertNotIn("messages", json.loads(sent[0]))
        self.assertIn("input", json.loads(sent[0]))
        self.assertTrue(observed[0]["outbound_stable_preserved"])
        self.assertEqual(len(sent[0]), observed[0]["outbound_wire_bytes"])
        self.assertNotEqual(len(before), len(sent[0]))

    def test_diagnostic_exception_never_changes_or_repeats_request(self):
        sent = []
        def handle(request):
            sent.append(request.content)
            return httpx.Response(200, json={"ok": True})
        client = httpx.Client(transport=httpx.MockTransport(handle), trust_env=False)
        self.addCleanup(client.close)
        app = GatewayApplication(config(), control=FakeControl(), upstream=client)
        self.addCleanup(app.close_short_term)
        raw = b'{"messages":[],"synthetic":"unchanged"}'
        def broken(_):
            raise ValueError(PIN)
        with app.upstream_stream(app.default_route, content=raw, context_observer=broken) as response:
            self.assertEqual(200, response.status_code)
            response.read()
        self.assertEqual([raw], sent)


class ContextWireHTTPTests(unittest.TestCase):
    def exercise(self, google, stream):
        f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        f.setUp(); self.addCleanup(f.tearDown); f.bootstrap_live()
        identity = {"owner_id": f.owner, "model_id": f.model}
        with authenticated_ordinary_operation(**identity, scope="people_memory"):
            f.store.people_store.save(**identity, patch={"name": "Synthetic pin", "understanding": PIN, "pinned": True}, onboarding=f.store)
        token = "synthetic-control-token-over-thirty-two-characters"
        control = DirectControlClient(ControlApplication(f.store, **identity, host_token=token,
            human_token="synthetic-human-token-over-thirty-two-characters", human_actor_id="synthetic-human"), token)
        wires = []
        def upstream(request):
            wires.append(request.content)
            if stream:
                chunks = [{"choices": [{"index": 0, "delta": {"content": "synthetic answer"}, "finish_reason": None}]},
                          {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
                body = "".join("data: " + json.dumps(x) + "\n\n" for x in chunks) + "data: [DONE]\n\n"
                return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "synthetic answer"}, "finish_reason": "stop"}]})
        upstream_client = httpx.Client(transport=httpx.MockTransport(upstream), trust_env=False)
        self.addCleanup(upstream_client.close)
        cfg = replace(config(), context_layout="tail-context-v2",
            upstream_base_url="https://generativelanguage.googleapis.com/v1beta/openai" if google else "https://api.deepseek.com",
            upstream_model="gemini-4-argon" if google else "deepseek-v4-flash-vision-exp")
        app = GatewayApplication(cfg, control=control, upstream=upstream_client)
        self.addCleanup(app.close_short_term)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        server.application = app
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        def close():
            server.shutdown(); server.server_close(); worker.join(timeout=3)
        self.addCleanup(close)
        payload = {"model": cfg.public_model, "stream": stream, "messages": [
            {"role": "system", "content": "SYNTHETIC client instructions"},
            {"role": "user", "content": "SYNTHETIC latest human"}]}
        req = Request(f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg.gateway_token, "X-ST-Thread-ID": "synthetic-wire-evidence"})
        emitted = threading.Event()
        original_emit = _RequestPerformance.emit
        def emit_and_signal(performance):
            original_emit(performance)
            emitted.set()
        # Content-Length can finish before the request handler's final log.
        with patch.object(_RequestPerformance, "emit", emit_and_signal):
            with self.assertLogs("stiller.rikkahub.performance", level="INFO") as logs:
                with urlopen(req, timeout=10) as response:
                    self.assertEqual(200, response.status)
                    self.assertIn(b"synthetic answer", response.read())
                self.assertTrue(emitted.wait(timeout=3))
        self.assertEqual(1, len(wires))
        self.assertEqual(1, len(logs.records))
        record = json.loads(logs.records[0].getMessage())
        self.assertTrue(record["outbound_context_checked"])
        self.assertTrue(record["outbound_stable_expected"])
        self.assertTrue(record["outbound_stable_preserved"])
        self.assertEqual(len(wires[0]), record["outbound_wire_bytes"])
        wire = json.loads(wires[0])
        systems = [m for m in wire["messages"] if m["role"] in {"system", "developer"}]
        self.assertEqual(len(systems), record["outbound_system_message_count"])
        self.assertEqual(1 if google else 3, len(systems))
        self.assertIn(json.dumps(PIN, ensure_ascii=False)[1:-1], "\n".join(m["content"] for m in systems))
        for private in (PIN, "SYNTHETIC latest human", cfg.upstream_api_key, token):
            self.assertNotIn(private, logs.records[0].getMessage())

    def test_deepseek_json(self): self.exercise(False, False)
    def test_deepseek_sse(self): self.exercise(False, True)
    def test_google_json_after_system_merge(self): self.exercise(True, False)
    def test_google_sse_after_system_merge(self): self.exercise(True, True)
