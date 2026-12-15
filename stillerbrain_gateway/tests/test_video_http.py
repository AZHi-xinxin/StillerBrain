"""Chat over a local HTTP listener with synthetic media and isolated model transports."""
import base64
import json
import os
import struct
import threading
import time
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import httpx

from stillerbrain_gateway.astra_video import VIDEO_ID
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, _GatewayHandler
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tests.test_video_reader import available, clip, image, make_clip, request


CHAT = "/v1/chat/completions"
OPENAI = GatewayRoute("openai-astra-63", "https://api.openai.com/v1", "gpt-6.3-astra",
                      "official-synthetic", api_mode="responses")
ZENMUX = GatewayRoute("zenmux-astra", "https://zenmux.ai/api/v1", "openai/gpt-6.3-astra",
                      "relay-synthetic")
OTHER = GatewayRoute("other", "https://zenmux.ai/api/v1", "anthropic/claude-opus-4.6", "other-synthetic")
ROUTES = {OPENAI.public_model: "openai", ZENMUX.public_model: "zenmux"}
ENV = "STBRAIN_ASTRA_VIDEO_ROUTES_JSON"
CAPTION = "What happens in the second half?"
ANSWER = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "blue then yellow"}]}
META = {"type": "video_metadata_call", "call_id": "meta1", "video_id": VIDEO_ID, "execution": "client"}
READ = {"type": "video_read_call", "call_id": "read1", "id": "vrc_1", "video_id": VIDEO_ID,
        "execution": "client", "status": "completed", **request(1, 2, size={"width": 96, "height": 64})}


def success(*output):
    return httpx.Response(200, json={"id": "resp_1", "status": "completed", "output": output,
        "usage": {"input_tokens": 11, "output_tokens": 3, "total_tokens": 14, "input_tokens_details": {"cached_tokens": 6}}})


def user(data):
    return {"role": "user", "content": [{"type": "text", "text": CAPTION},
        {"type": "st_video", "st_video": {"mime_type": "video/mp4", "data": data}}]}


@unittest.skipUnless(available(), "requires optional PyAV/Pillow")
class VideoHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media = base64.b64encode(make_clip()).decode()

    def setUp(self):
        env = patch.dict(os.environ, {ENV: json.dumps(ROUTES)})
        env.start()
        self.addCleanup(env.stop)
        self.sent, self.responses = [], []
        self.control = FakeControl()
        cfg = replace(config(), extra_routes=(OPENAI, ZENMUX, OTHER))
        upstream = httpx.Client(transport=httpx.MockTransport(self.respond), trust_env=False)
        self.addCleanup(upstream.close)
        self.app = GatewayApplication(cfg, control=self.control, upstream=upstream)
        self.addCleanup(self.app.close_short_term)
        self.server = server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        server.application = self.app
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        self.client = httpx.Client(trust_env=False, base_url=f"http://127.0.0.1:{server.server_port}",
            headers={"Authorization": "Bearer " + cfg.gateway_token, "X-ST-Thread-ID": "test-video"})
        self.addCleanup(self.client.close)

    def respond(self, req):
        self.sent.append((str(req.url), req.headers.get("authorization"), json.loads(req.content)))
        if not self.responses:
            return httpx.Response(500)
        return self.responses.pop(0)

    def send(self, route=OPENAI, **values):
        return self.client.post(CHAT, json={"model": route.public_model, "messages": [user(self.media)], **values})

    def test_advertise_exact_aliases_only_and_recheck_when_sending(self):
        rows = self.client.get("/v1/models").json()["data"]
        self.assertEqual({r["id"] for r in rows if "st_video" in r}, set(ROUTES))
        for r in rows:
            if "st_video" in r:
                self.assertEqual(r["st_video"]["contract"], "st-video/1")
        os.environ[ENV] = json.dumps({OPENAI.public_model: "openai"})
        self.assertEqual(self.send(ZENMUX).json()["error"]["code"], "input_video_unsupported_route")
        self.assertEqual(self.sent, [])

    def test_invalid_media_and_auxiliary_rejected_before_memory(self):
        for data, alias, opts, expected in [
                (base64.b64encode(b"not a file").decode(), OPENAI.public_model, {}, "invalid_input_video"),
                (self.media, OTHER.public_model, {}, "input_video_unsupported_route"),
                (self.media, OPENAI.auxiliary_model, {}, "input_video_unsupported_route"),
                (self.media, OPENAI.public_model, {"extra": {"st_video": {}}}, "invalid_input_video")]:
            with self.subTest(alias=alias, expected=expected):
                reply = self.send(messages=[user(data)], model=alias, **opts)
                self.assertEqual(reply.status_code, 400, reply.text)
                self.assertEqual(reply.json()["error"]["code"], expected)
        self.assertEqual((self.control.calls, self.sent), ([], []))

    def _dual(self, route, streaming):
        self.responses.extend([success(META), success(READ), success(ANSWER)])
        reply = self.send(route, stream=streaming)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertIn("blue then yellow", reply.text)
        if streaming:
            self.assertIn("data: [DONE]", reply.text)
            self.assertIn("text/event-stream", reply.headers["content-type"])
        else:
            usage = reply.json()["usage"]
            self.assertEqual(usage["total_tokens"], 42)
            self.assertEqual(usage["prompt_tokens_details"]["cached_tokens"], 18)
        self.assertEqual(len(self.sent), 3)
        for url, auth, body in self.sent:
            self.assertEqual(url, route.upstream_base_url + "/responses")
            self.assertEqual(auth, "Bearer " + route.api_key)
            self.assertEqual(body["model"], route.upstream_model)
            self.assertFalse(body["stream"] or body["store"])
            self.assertIn({"type": "video_read", "execution": "client"}, body["tools"])
            self.assertNotIn(self.media[:120], str(body))
        first, second, last = [entry[-1]["input"] for entry in self.sent]
        self.assertIn({"type": "input_video_reference", "video_id": VIDEO_ID, "execution": "client"},
                      first[-1]["content"])
        self.assertTrue(second[-1]["output"]["has_audio"])
        result = last[-1]["output"]
        self.assertEqual([x["timestamp_seconds"] for x in result["frames"]], [1, 1.5])
        blue, yellow = [image(item).getpixel((48, 32)) for item in result["frames"]]
        self.assertGreater(blue[2], 230)
        self.assertGreater(min(yellow[:2]), 230)
        with clip(result["audio"]) as wav:
            samples = struct.unpack("<16000h", wav.readframes(16000))
            self.assertAlmostEqual(sum(a < 0 <= b for a,b in zip(samples, samples[1:])), 880, delta=4)
        self.assertIn(CAPTION, repr(self.control.calls))
        for marker in (self.media[:120], "data:image/", "data:audio/", "st_video", "video_read_call"):
            self.assertNotIn(marker, repr(self.control.calls))
            self.assertNotIn(marker, reply.text)

    def test_official_json(self):
        self._dual(OPENAI, False)

    def test_official_sse(self):
        self._dual(OPENAI, True)

    def test_zenmux_json(self):
        self._dual(ZENMUX, False)

    def test_zenmux_sse(self):
        self._dual(ZENMUX, True)

    def test_tool_continuation_reuses_route_but_not_video_then_returns_to_chat(self):
        lookup = {"type": "function", "function": {"name": "lookup",
                  "parameters": {"type": "object", "properties": {}}}}
        call = {"type": "function_call", "call_id": "look1", "name": "lookup", "arguments": "{}"}
        self.responses.extend([success(READ), success(call), success(ANSWER)])
        first = self.send(ZENMUX, tools=[lookup])
        self.assertEqual(first.status_code, 200, first.text)
        followup = [first.json()["choices"][0]["message"], {"role": "tool", "tool_call_id": "look1", "content": "ok"}]
        changed = base64.b64encode(make_clip(sound=False)).decode()
        conflict = self.send(ZENMUX, tools=[lookup], messages=[user(changed), *followup])
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["error"]["code"], "input_video_continuation_mismatch")
        human = user(self.media)
        human["content"].pop()
        final = self.send(ZENMUX, tools=[lookup], messages=[human, *followup])
        self.assertEqual(final.status_code, 200, final.text)
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(self.sent[-1][0].endswith("/responses"))
        self.assertNotIn("video_read", str(self.sent[-1]))
        self.assertNotIn("input_video", str(self.sent[-1]))
        self.assertNotIn("data:", str(self.sent[-1]))
        self.assertIsNone(self.app._continuation_retry.prepared.native_video)
        self.responses.append(httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "ok"}}]}))
        next_turn = self.send(ZENMUX, messages=[{"role": "user", "content": "another topic"}])
        self.assertEqual(next_turn.status_code, 200, next_turn.text)
        self.assertTrue(self.sent[-1][0].endswith("/chat/completions"))
        self.assertNotIn(self.media[:120], repr(self.control.calls))

    def test_relay_function_mode_uses_only_the_selected_responses_route(self):
        os.environ[ENV] = json.dumps({**ROUTES, ZENMUX.public_model: "zenmux_tools"})
        rows = self.client.get("/v1/models").json()["data"]
        features = {row["id"]: row["st_video"] for row in rows if "st_video" in row}
        self.assertEqual(features[ZENMUX.public_model]["transport"], "st_function")
        self.assertNotIn("transport", features[OPENAI.public_model])
        call = {"type": "function_call", "id": "fc_probe", "call_id": "probe-1", "name": "st_read_video",
                "arguments": json.dumps({"start_seconds": 1, "end_seconds": 2, "fps": 2, "include_audio": True})}
        self.responses.extend([success(call), success(ANSWER)])
        reply = self.send(ZENMUX, stream=True)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertIn("blue then yellow", reply.text)
        self.assertEqual(len(self.sent), 2)
        for url, auth, body in self.sent:
            self.assertEqual(url, ZENMUX.upstream_base_url + "/responses")
            self.assertEqual(auth, "Bearer " + ZENMUX.api_key)
            self.assertNotIn("input_video_reference", repr(body))
            self.assertNotIn("video_read_call", repr(body))
            self.assertNotIn(self.media[:120], repr(body))
        content = self.sent[1][-1]["input"][-1]["content"]
        self.assertEqual(len([i for i in content if i["type"] == "input_image"]), 2)
        sound, = [i for i in content if i["type"] == "input_audio"]
        self.assertTrue(sound["audio_url"].startswith("data:audio/wav;base64,"))
        for marker in ("data:image/", "data:audio/", "st_read_video", self.media[:120]):
            self.assertNotIn(marker, str(self.control.calls))
            self.assertNotIn(marker, reply.text)

    def test_both_routes_use_their_configured_proxy_for_every_read(self):
        from stillerbrain_gateway import server
        original = httpx.Client
        calls = []

        def create(**options):
            calls.append(options)
            return original(transport=httpx.MockTransport(self.respond), trust_env=False)

        routes = (replace(OPENAI, proxy_url="http://127.0.0.1:48001"),
                  replace(ZENMUX, proxy_url="http://127.0.0.1:48002"))
        app = GatewayApplication(replace(config(), upstream_limits_only=True, extra_routes=routes),
                                 control=self.control, upstream=self.app.upstream)
        self.addCleanup(app.close_short_term)
        for route in routes:
            prepared = app.prepare_turn({"model": route.public_model, "stream": True,
                "messages": [user(self.media)]}, {"X-ST-Thread-ID": "proxy-test"})
            self.responses.extend([success(READ), success(ANSWER)])
            with patch.object(server.httpx, "Client", side_effect=create):
                with app.upstream_stream(prepared.wire_route, content=app.encode_upstream_payload(
                    prepared.payload, route=route), session=prepared.session,
                    native_video=prepared.native_video) as response:
                    self.assertIn("blue then yellow", response.text)
            app.finish_turn(prepared, keep_for_tools=False)
        self.assertEqual(calls, [dict(proxy=r.proxy_url, trust_env=False, follow_redirects=False) for r in routes])
        self.assertEqual([u for u, _, _ in self.sent], [r.upstream_base_url + "/responses" for r in routes for _ in range(2)])

    def test_slow_video_gets_keepalive_and_disables_host_tools_when_requested(self):
        cfg = replace(config(), extra_routes=(OPENAI,), stream_keepalive_seconds=.03)
        app = GatewayApplication(cfg, control=self.control, upstream=self.app.upstream)
        self.addCleanup(app.close_short_term)
        self.server.application = app
        self.responses.extend([success(READ), success(ANSWER)])
        original = app._run_video

        def wait(*args):
            time.sleep(.14)
            return original(*args)

        with patch.object(app, "_run_video", side_effect=wait):
            result = self.send(OPENAI, stream=True, tool_choice="none",
                tools=[{"type": "function", "function": {"name": "other_tool"}}])
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.text.startswith(":"), result.text[:60])
        self.assertIn("blue then yellow", result.text)
        for _, _, body in self.sent:
            self.assertEqual(body["tools"], [{"type": "video_read", "execution": "client"}])
            self.assertNotIn("tool_choice", body)

    def test_provider_errors_do_not_forward_details_retry_or_switch(self):
        self.responses.extend([httpx.Response(403, json={"error": {"message": self.media}}), success(ANSWER)])
        error = self.send(ZENMUX, stream=True)
        self.assertEqual(error.status_code, 403)
        self.assertNotIn(self.media[:100], error.text)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(error.json()["error"]["code"], "video_upstream_error")
        unread = self.send(OPENAI)
        self.assertEqual(unread.status_code, 502)
        self.assertEqual(unread.json()["error"]["code"], "video_frames_not_read")
        self.assertEqual(len(self.sent), 2)
