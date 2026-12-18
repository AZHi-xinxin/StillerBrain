"""Native speech transport across real gateway prepare/encode paths with a mock provider."""
import base64
import copy
import io
import json
import unittest
import wave
from dataclasses import replace

import httpx

from stillerbrain_gateway.native_audio import MAX_AUDIO_BYTES, NativeAudio, NativeAudioError
from stillerbrain_gateway.server import GatewayApplication, GatewayError
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl

GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai"
TEXT = "[语音条转写] 试听"
HEADERS = {"X-ST-Thread-ID": "native-audio-test"}


def wav(seed=0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        output.writeframes(bytes([seed]) * 480)
    return buf.getvalue()


def block(raw, fmt="wav"):
    return {"type": "input_audio", "input_audio": {"data": base64.b64encode(raw).decode(), "format": fmt}}


def user(clip):
    return {"role": "user", "content": [{"type": "text", "text": TEXT}, clip]}


class NativeAudioTests(unittest.TestCase):
    def app(self, model="gemini-4-argon", base=GOOGLE, control=None, **settings):
        sent = []

        def provider(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, content=b"{}")

        client = httpx.Client(transport=httpx.MockTransport(provider), trust_env=False)
        self.addCleanup(client.close)
        app = GatewayApplication(replace(config(), upstream_base_url=base, upstream_model=model, **settings),
                                 control=control or FakeControl(), upstream=client)
        self.addCleanup(app.close_short_term)
        return app, sent

    def send(self, app, turn):
        encoded = app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session,
                                              native_audio=turn.native_audio)
        with app.upstream_stream(turn.route, content=encoded) as response:
            response.read()

    def test_sends_one_current_human_clip_on_the_wire_keeps_control_and_payload_text_only(self):
        for model in ("gemini-4-argon", "gemini-4-carbon", "gemini-3.8-flash"):
            with self.subTest(model=model):
                app, wire = self.app(model)
                old = block(wav(2))
                current = block(wav(1))
                human = user(current)
                picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
                human["content"].insert(1, picture)
                messages = [
                    user(old), {"role": "assistant", "content": [{"type": "text", "text": "明白"}, old]},
                    {"role": "assistant", "content": None, "audio": {"id": "synthetic-provider-reference"}},
                    {"role": "assistant", "content": None, "audio": {"id": "test-audio", "data": old["input_audio"]["data"],
                                                                     "transcript": "上一句"}},
                    {"role": "assistant", "content": [{"type": "output_audio", "data": old["input_audio"]["data"],
                                                      "transcript": "再上一句"}]}, human,
                ]
                input_body = {"messages": messages, "tools": [{"type": "function", "function":
                    {"name": "clock", "parameters": {"type": "object"}}}],
                    "extra_body": {"google": {"thinking_config": {"include_thoughts": True}}}}
                original = copy.deepcopy(input_body)
                turn = app.prepare_turn(input_body, HEADERS)
                self.send(app, turn)
                self.assertEqual(original, input_body)
                source = next(p["source_frame"] for path, p in app.control.calls if path.endswith("/prepare"))
                self.assertEqual(source["query_text"], TEXT)
                self.assertEqual(wire[-1]["messages"][-1], human)
                self.assertIn({"role": "assistant", "content": None, "audio": {"id": "synthetic-provider-reference"}},
                              wire[-1]["messages"])
                self.assertEqual(wire[-1]["tools"], original["tools"])
                self.assertTrue(wire[-1]["extra_body"]["google"]["thinking_config"]["include_thoughts"])
                self.assertEqual(json.dumps(wire[-1]).count('"input_audio":'), 1)
                self.assertNotIn(old["input_audio"]["data"], json.dumps(wire))
                self.assertNotIn(current["input_audio"]["data"], repr(app.control.calls))
                self.assertNotIn(current["input_audio"]["data"], repr(turn))
                self.assertNotIn("input_audio", json.dumps(turn.payload))

    def test_negotiated_google_layout_preserves_the_audio_prefix_after_tool_execution(self):
        for model in ("gemini-4-argon", "gemini-4-carbon"):
            with self.subTest(model=model):
                app, wire = self.app(model, control=DataControl(), context_layout="tail-context-v2")
                clip = block(wav(4))
                messages = [{"role": "system", "name": "orbis_host_data_v1", "content": "synthetic client data"}, user(clip)]
                first = app.prepare_turn({"messages": messages}, HEADERS)
                self.send(app, first)
                first_user = wire[-1]["messages"][-1]["content"]
                self.assertEqual(first_user[:2], messages[-1]["content"])
                self.assertTrue(any("ST_HOST_DATA_V3" in p.get("text", "") for p in first_user[2:]))
                app.finish_turn(first, keep_for_tools=True, tool_call_ids=["call-a"])
                messages += [{"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call-a", "type": "function", "function": {"name": "clock", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "call-a", "content": "noon"}]
                self.send(app, app.prepare_turn({"messages": messages}, HEADERS))
                self.assertEqual(wire[0]["messages"], wire[1]["messages"][:-2])
                self.assertNotIn(clip["input_audio"]["data"], repr(app.control.calls))

    def test_new_text_turn_sends_only_the_transcript_for_the_previous_recording(self):
        app, wire = self.app()
        clip = block(wav())
        first = app.prepare_turn({"messages": [user(clip)]}, HEADERS)
        app.finish_turn(first, keep_for_tools=False)
        next_turn = app.prepare_turn({"messages": [user(clip), {"role": "assistant", "content": "收到"},
                                                  {"role": "user", "content": "明天呢"}]}, HEADERS)
        self.send(app, next_turn)
        self.assertIsNone(next_turn.native_audio)
        self.assertNotIn("input_audio", json.dumps(wire))
        self.assertIn({"role": "user", "content": TEXT}, wire[-1]["messages"])

    def test_active_tool_continuation_supports_original_clip_and_transcript_only(self):
        for mode in ("text", "array", "resend"):
            resend = mode == "resend"
            with self.subTest(mode=mode):
                app, wire = self.app()
                clip = block(wav())
                first = app.prepare_turn({"messages": [user(clip)]}, HEADERS)
                self.send(app, first)
                app.finish_turn(first, keep_for_tools=True, tool_call_ids=["call-a"])
                call = {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "call-a", "type": "function", "function": {"name": "clock", "arguments": "{}"},
                    "extra_content": {"google": {"thought_signature": "synthetic-signature"}}}]}
                tool = {"role": "tool", "tool_call_id": "call-a", "content": [
                    {"type": "text", "text": "done"}, block(wav(2))]}
                with self.assertRaisesRegex(GatewayError, "input_audio_continuation_mismatch"):
                    app.prepare_turn({"messages": [user(block(wav(3))), call, tool]}, HEADERS)
                last_user = user(clip) if resend else {"role": "user", "content": TEXT}
                input_user = {"role": "user", "content": [{"type": "text", "text": TEXT}]} if mode == "array" else last_user
                resumed = app.prepare_turn({"messages": [input_user, call, tool]}, HEADERS)
                self.assertIs(resumed.session, first.session)
                self.send(app, resumed)
                self.assertEqual(wire[-1]["messages"][-2], call)
                self.assertEqual(wire[-1]["messages"][-1]["content"], "done")
                self.assertEqual(wire[-1]["messages"][-3], last_user)
                self.assertEqual(json.dumps(wire[-1]).count('"input_audio":'), int(resend))

    def test_non_audio_routes_fast_model_and_non_human_origins_never_send_audio(self):
        for model, base, mode in (("gemini-4-argon", "https://relay.invalid/v1", "chat_completions"),
                                  ("unknown-model", GOOGLE, "chat_completions"),
                                  ("gemini-4-argon", GOOGLE, "responses")):
            with self.subTest(model=model, base=base, mode=mode):
                app, wire = self.app(model, base)
                app.routes = {app.default_route.public_model: replace(app.default_route, api_mode=mode)}
                with self.assertRaisesRegex(GatewayError, "input_audio_unsupported_route"):
                    app.prepare_turn({"messages": [user(block(wav()))]}, HEADERS)
                self.assertFalse(wire)
                self.assertFalse(app.control.calls)
        app, wire = self.app()
        with self.assertRaisesRegex(GatewayError, "input_audio_unsupported_route"):
            app.auxiliary_completion({"model": app.auxiliary_model, "messages": [user(block(wav()))]})
        headers = {**HEADERS, "X-ST-Source-Kind": "consultation-peer", "X-Request-ID": "synthetic-peer"}
        with self.assertRaisesRegex(GatewayError, "input_audio_unsupported_route"):
            app.prepare_turn({"messages": [user(block(wav()))]}, headers)
        self.assertFalse(wire)
        self.assertFalse(app.control.calls)

    def test_rejects_invalid_and_oversized_audio_before_wake(self):
        app, wire = self.app()
        for clip in (block(b"wrong"), block(wav(), "ogg"), block(b"ID3", "mp3"),
                     {"type": "input_audio", "input_audio": {"format": "wav", "data": "data:audio/wav;base64,AAAA"}},
                     {"type": "input_audio", "input_audio": {"format": "wav", "data": "%%%"}},
                     {"type": "input_audio", "input_audio": {"format": "wav", "data": "🦔"}}):
            with self.assertRaisesRegex(GatewayError, "invalid_input_audio"):
                app.prepare_turn({"messages": [user(clip)]}, HEADERS)
        with self.assertRaisesRegex(GatewayError, "input_audio_text_required"):
            app.prepare_turn({"messages": [{"role": "user", "content": [block(wav())]}]}, HEADERS)
        with self.assertRaisesRegex(GatewayError, "multiple_input_audio_parts"):
            app.prepare_turn({"messages": [{"role": "user", "content": user(block(wav()))["content"] + [block(wav())]}]}, HEADERS)
        self.assertFalse(wire)
        self.assertFalse(app.control.calls)
        clip = block(b"ID3" + bytes(MAX_AUDIO_BYTES - 3), "mp3")
        self.assertEqual(NativeAudio.parse(clip, 1).format, "mp3")
        with self.assertRaises(NativeAudioError) as error:
            NativeAudio.parse(block(b"ID3" + bytes(MAX_AUDIO_BYTES - 2), "mp3"), 1)
        self.assertEqual(error.exception.status, 413)
