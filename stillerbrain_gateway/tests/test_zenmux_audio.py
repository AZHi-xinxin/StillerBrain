"""Astra receives native sound only on the selected human turn."""
import json
import unittest
from dataclasses import replace

import httpx

from stillerbrain_gateway.native_audio import supports_native_audio
from stillerbrain_gateway.responses_adapter import ResponsesAdapter, ResponsesProtocolError
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, GatewayError
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.tests.test_native_audio import HEADERS, TEXT, block, user, wav
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl


ASTRA = GatewayRoute("zenmux-astra", "https://zenmux.ai/api/v1", "openai/gpt-6.3-astra", "synthetic")


class AstraVoiceTests(unittest.TestCase):
    def setUp(self):
        self.sent = []

        def provider(req):
            self.sent.append((str(req.url), json.loads(req.content)))
            return httpx.Response(200, json={"id": "test", "status": "completed", "output": []})

        client = httpx.Client(transport=httpx.MockTransport(provider), trust_env=False)
        self.addCleanup(client.close)
        self.app = GatewayApplication(replace(config(), extra_routes=(ASTRA,), context_layout="tail-context-v2"),
                                      control=DataControl(), upstream=client)
        self.addCleanup(self.app.close_short_term)

    def run_turn(self, messages):
        t = self.app.prepare_turn({"model": ASTRA.public_model, "messages": messages}, HEADERS)
        encoded = self.app.encode_upstream_payload(t.payload, route=t.route, session=t.session,
                                                   native_audio=t.native_audio)
        with self.app.upstream_stream(t.wire_route, content=encoded, responses_state=t.session.responses_state) as resp:
            self.assertEqual(resp.status_code, 200)
            list(resp.iter_bytes())
        self.assertEqual(t.route, ASTRA)
        return t, self.sent[-1][1]

    def test_exact_origin_model_protocol_and_alias(self):
        self.assertTrue(supports_native_audio(ASTRA))
        for attr in (dict(public_model="my-astra"), dict(upstream_model="openai/gpt-5.6-sol"),
                     dict(upstream_model="anthropic/claude-opus-5.5"), dict(api_mode="responses"),
                     dict(upstream_base_url="https://zenmux.ai.example/api/v1"), dict(managed=True)):
            self.assertFalse(supports_native_audio(replace(ASTRA, **attr)))

    def test_wav_post_and_next_turn_go_back_to_chat_with_transcript_only(self):
        old = block(wav(7))
        clip = block(wav(2))
        messages = [user(old), {"role": "assistant", "content": "ok"}, user(clip)]
        t, body = self.run_turn(messages)
        self.assertEqual(self.sent[-1][0], ASTRA.upstream_base_url + "/responses")
        self.assertFalse(body["store"])
        self.assertEqual(json.dumps(body).count(clip["input_audio"]["data"]), 1)
        self.assertIn("data:audio/wav;base64,", json.dumps(body))
        self.assertNotIn(old["input_audio"]["data"], json.dumps(body))
        self.assertNotIn(clip["input_audio"]["data"], repr(self.app.control.calls))
        self.assertNotIn("input_audio", json.dumps(t.payload))
        self.assertIn("prompt_cache_breakpoint", json.dumps(body))
        self.app.finish_turn(t, keep_for_tools=False)
        t, next_body = self.run_turn(messages + [{"role": "assistant", "content": "ok"},
                                              {"role": "user", "content": "again"}])
        self.assertEqual(self.sent[-1][0], ASTRA.completion_url)
        self.assertIn(TEXT, json.dumps(next_body, ensure_ascii=False))
        self.assertNotIn("input_audio", json.dumps(next_body))
        self.assertNotIn(clip["input_audio"]["data"], json.dumps(next_body))

    def test_mp3_continuation_has_same_audio_and_tool_output(self):
        clip = block(b"ID3" + bytes(72), "mp3")
        messages = [user(clip)]
        t, first = self.run_turn(messages)
        self.app.finish_turn(t, keep_for_tools=True, tool_call_ids=["call-a"])
        messages += [{"role": "assistant", "content": "", "tool_calls": [
            {"id": "call-a", "type": "function", "function": {"name": "clock", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call-a", "content": "noon"}]
        t, second = self.run_turn(messages)
        self.assertTrue(t.continuation)
        for body in (first, second):
            self.assertEqual(json.dumps(body).count("data:audio/mpeg;base64," + clip["input_audio"]["data"]), 1)
        self.assertIn({"type": "function_call_output", "call_id": "call-a", "output": "noon"}, second["input"])

    def test_preserves_mixed_input_order_and_caller_marker(self):
        clip = block(wav())
        msg = user(clip)
        msg["content"].insert(0, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}})
        old = {"role": "user", "content": [{"type": "text", "text": "old",
                                            "prompt_cache_breakpoint": {"mode": "explicit"}}]}
        _, body = self.run_turn([old, {"role": "assistant", "content": "hi"}, msg])
        current = [m for m in body["input"] if m.get("role") == "user"][-1]
        self.assertEqual([p["type"] for p in current["content"]][:3], ["input_image","input_text","input_audio"])
        self.assertEqual(json.dumps(body).count("prompt_cache_breakpoint"), 1)

    def test_auxiliary_and_unrelated_responses_reject_audio(self):
        msg = user(block(wav()))
        with self.assertRaisesRegex(GatewayError, "input_audio_unsupported_route"):
            self.app.auxiliary_completion({"model": ASTRA.auxiliary_model, "messages": [msg]})
        with self.assertRaises(ResponsesProtocolError):
            ResponsesAdapter({"model": "other", "messages": [msg]}).request()
        self.assertFalse(self.sent)
