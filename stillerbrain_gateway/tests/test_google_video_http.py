"""Exercise Google video via the loopback Chat listener and synthetic upstreams."""
import base64
import json
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from stillerbrain_gateway import server
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.tests import test_video_http as fixture


BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
FLASH = GatewayRoute("flash-st", BASE, "gemini-3.8-flash", "fixture-flash-key")
ARGON = GatewayRoute("argon-st", BASE, "gemini-4-argon", "fixture-argon-key",
                     proxy_url="http://127.0.0.1:48003")
CARBON = GatewayRoute("carbon-st", BASE, "gemini-4-carbon", "fixture-carbon-key")
UNLISTED = replace(FLASH, public_model="flash-other")
ROUTES = (FLASH, ARGON, CARBON)
ENV = "STBRAIN_GEMINI_VIDEO_ROUTES_JSON"
TEXT = "blue then yellow"
SIGNATURE = "b3BhcXVlLWNhbGwtc2lnbmF0dXJl"
LOOKUP = {"type": "function", "function": {"name": "lookup", "parameters": {
    "type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}}}


def generated(*parts):
    return httpx.Response(200, json={
        "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": parts}}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 5, "thoughtsTokenCount": 3,
                          "cachedContentTokenCount": 12, "totalTokenCount": 108, "promptTokensDetails": [
                              {"modality": "TEXT", "tokenCount": 30}, {"modality": "VIDEO", "tokenCount": 60},
                              {"modality": "AUDIO", "tokenCount": 10}]},
    })


def chat_answer():
    return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop",
        "message": {"role": "assistant", "content": "lookup complete"}}]})


def events(reply):
    return [json.loads(line[5:]) for line in reply.text.splitlines()
            if line.startswith("data:") and line[5:].strip() != "[DONE]"]


@unittest.skipUnless(fixture.available(), "requires optional PyAV/Pillow")
class GoogleVideoHTTPTests(unittest.TestCase):
    send = fixture.VideoHTTPTests.send

    @classmethod
    def setUpClass(cls):
        cls.media = base64.b64encode(fixture.make_clip()).decode("ascii")

    def setUp(self):
        # Use the same local listener, client and mock control as the Astra tests.
        fixture.VideoHTTPTests.setUp(self)
        self.enterContext(patch.dict(os.environ, {ENV: json.dumps({r.public_model: r.upstream_model for r in ROUTES})}))
        cfg = replace(self.app.config, extra_routes=(*ROUTES, UNLISTED, fixture.OTHER))
        self.app = server.GatewayApplication(cfg, control=self.control, upstream=self.app.upstream)
        self.addCleanup(self.app.close_short_term)
        self.server.application = self.app
        self.proxies = []
        original = httpx.Client

        def proxy_client(**options):
            self.proxies.append(options)
            return original(transport=httpx.MockTransport(self.respond), trust_env=False)

        self.enterContext(patch.object(server.httpx, "Client", side_effect=proxy_client))

    def respond(self, request):
        self.sent.append(request)
        if not self.responses:
            return httpx.Response(500)
        return self.responses.pop(0)

    def assert_no_media(self, text):
        for marker in (self.media[:120], "inlineData", "st_video", "data:video/", "input_video"):
            self.assertNotIn(marker, text)

    def assert_native_request(self, route, request):
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://generativelanguage.googleapis.com/v1beta/models/"
                         + route.upstream_model + ":generateContent")
        self.assertEqual(request.headers["x-goog-api-key"], route.api_key)
        self.assertNotIn("authorization", request.headers)
        self.assertEqual(request.headers["accept"], "application/json")
        body = json.loads(request.content)
        self.assertNotIn("messages", body)
        self.assertNotIn("st_video", str(body))
        self.assertEqual(request.content.count(self.media.encode()), 1)
        human = body["contents"][-1]
        self.assertEqual(human["role"], "user")
        self.assertIn({"text": fixture.CAPTION}, human["parts"])
        inline, = [part["inlineData"] for part in human["parts"] if "inlineData" in part]
        self.assertEqual(inline["mimeType"], "video/mp4")
        self.assertTrue(inline["data"] == self.media)
        self.assert_no_media(str(body["contents"][:-1]))

    def test_exact_models_with_live_route_check_and_no_history_upload(self):
        rows = self.client.get("/v1/models").json()["data"]
        advertised = {r["id"]: r["st_video"]["mode"] for r in rows if "st_video" in r}
        self.assertEqual(advertised, {r.public_model: "google_inline_video" for r in ROUTES})
        os.environ[ENV] = json.dumps({FLASH.public_model: FLASH.upstream_model})
        for route in (UNLISTED, ARGON, fixture.OTHER, replace(FLASH, public_model=FLASH.auxiliary_model)):
            reply = self.send(route)
            self.assertEqual(reply.status_code, 400)
            self.assertEqual(reply.json()["error"]["code"], "input_video_unsupported_route")
        reply = self.send(FLASH, messages=[fixture.user(self.media), {"role": "user", "content": "next"}])
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(reply.json()["error"]["code"], "input_video_not_current")
        self.assertEqual((self.sent, self.control.calls, self.proxies), ([], [], []))

    def test_generate_content_for_each_alias_json_sse_usage_and_proxy(self):
        for route in ROUTES:
            for stream in (False, True):
                with self.subTest(route=route.public_model, stream=stream):
                    self.sent.clear()
                    self.proxies.clear()
                    self.responses.append(generated({"text": TEXT}))
                    history = [{"role": "user", "content": "old caption"},
                               {"role": "assistant", "content": "old answer"}]
                    reply = self.send(route, stream=stream, messages=[*history, fixture.user(self.media)])
                    self.assertEqual(reply.status_code, 200, reply.text)
                    if stream:
                        self.assertIn("text/event-stream", reply.headers["content-type"])
                        self.assertIn("data: [DONE]", reply.text)
                        chunks = events(reply)
                        self.assertEqual("".join(c["delta"].get("content", "") for e in chunks
                                                 for c in e["choices"]), TEXT)
                        usage, = [e["usage"] for e in chunks if e.get("usage")]
                    else:
                        self.assertEqual(reply.json()["choices"][0]["message"]["content"], TEXT)
                        usage = reply.json()["usage"]
                    self.assertEqual((usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]),
                                     (100, 8, 108))
                    self.assertEqual(usage["completion_tokens_details"]["reasoning_tokens"], 3)
                    self.assertEqual(usage["prompt_tokens_details"],
                                     {"video_tokens": 60, "audio_tokens": 10, "cached_tokens": 12})
                    req, = self.sent
                    self.assert_native_request(route, req)
                    self.assertEqual([p["proxy"] for p in self.proxies], [route.proxy_url] if route.proxy_url else [])
                    for options in self.proxies:
                        self.assertFalse(options["trust_env"] or options["follow_redirects"])
                    self.assertIn(fixture.CAPTION, repr(self.control.calls))
                    self.assert_no_media(repr(self.control.calls))
                    self.assert_no_media(reply.text)

    def test_signed_parallel_calls_continue_on_google_chat_without_media(self):
        self._signed_calls(stream=False)

    def test_streamed_calls_keep_signature_and_drop_resubmitted_video(self):
        self._signed_calls(stream=True)

    def _signed_calls(self, stream):
        self.responses.extend([generated(
            {"functionCall": {"name": "lookup", "args": {"color": "blue"}}, "thoughtSignature": SIGNATURE},
            {"functionCall": {"name": "lookup", "args": {"color": "yellow"}}}),
            chat_answer(), chat_answer()])
        first = self.send(ARGON, tools=[LOOKUP], stream=stream)
        self.assertEqual(first.status_code, 200, first.text)
        self.assert_native_request(ARGON, self.sent[0])
        self.assert_no_media(first.text)
        if stream:
            choices = [c for chunk in events(first) for c in chunk["choices"]]
            self.assertEqual(choices[-1]["finish_reason"], "tool_calls")
            batch = [tool for c in choices for tool in c["delta"].get("tool_calls", [])]
            self.assertEqual([t.pop("index") for t in batch], [0, 1])
            assistant = {"role": "assistant", "content": "", "tool_calls": batch}
        else:
            choice = first.json()["choices"][0]
            self.assertEqual(choice["finish_reason"], "tool_calls")
            assistant = choice["message"]
        calls = assistant["tool_calls"]
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        self.assertEqual([json.loads(c["function"]["arguments"])["color"] for c in calls], ["blue", "yellow"])
        self.assertEqual(calls[0]["extra_content"]["google"]["thought_signature"], SIGNATURE)
        self.assertNotIn("extra_content", calls[1])
        results = [{"role": "tool", "tool_call_id": c["id"], "content": value}
                   for c, value in zip(calls, ("blue result", "yellow result"))]
        human = {"role": "user", "content": fixture.CAPTION}
        followup_human = fixture.user(self.media) if stream else human
        final = self.send(ARGON, messages=[followup_human, assistant, *results], tools=[LOOKUP])
        self.assertEqual(final.status_code, 200, final.text)
        self.assertIn("lookup complete", final.text)
        self.assertEqual(len(self.sent), 2)
        req = self.sent[-1]
        self.assertEqual(str(req.url), BASE + "/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer " + ARGON.api_key)
        self.assertNotIn("x-goog-api-key", req.headers)
        self.assertEqual([p["proxy"] for p in self.proxies], [ARGON.proxy_url] * 2)
        body = json.loads(req.content)
        self.assertEqual(body["model"], ARGON.upstream_model)
        followup = body["messages"]
        replay, = [m["tool_calls"] for m in followup if m.get("tool_calls")]
        self.assertEqual(replay, calls)
        self.assertEqual([m for m in followup if m["role"] == "tool"], results)
        self.assert_no_media(str(body))
        self.assertIsNone(self.app._continuation_retry.prepared.native_video)
        next_turn = self.send(ARGON, messages=[human, assistant, *results, final.json()["choices"][0]["message"],
                                               {"role": "user", "content": "new topic"}])
        self.assertEqual(next_turn.status_code, 200, next_turn.text)
        self.assertEqual(str(self.sent[-1].url), BASE + "/chat/completions")
        self.assert_no_media(self.sent[-1].content.decode())
        self.assert_no_media(repr(self.control.calls))

    def test_4xx_never_echoes_the_upstream_body_or_retries(self):
        for status, stream in ((400, False), (429, True)):
            self.responses.append(httpx.Response(status, json={"error": {"message": "unsafe-echo " + self.media}}))
            before = len(self.sent)
            reply = self.send(CARBON, stream=stream)
            self.assertEqual(reply.status_code, status, reply.text)
            self.assertEqual(reply.json()["error"]["code"], "video_upstream_error")
            self.assertNotIn("unsafe-echo", reply.text)
            self.assert_no_media(reply.text)
            self.assert_no_media(repr(self.control.calls))
            self.assertEqual(len(self.sent), before + 1)
