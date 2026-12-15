"""Exercise operator-enabled relay audio at the loopback HTTP gateway."""
import json
from dataclasses import replace

import httpx

from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_native_audio_privacy as privacy
from stillerbrain_gateway.tests.test_gateway_empty_recovery import ANSWER
from stillerbrain_gateway.tests.test_native_audio import TEXT, block, user, wav


BASE = "https://relay.invalid/v1"
MODEL = "provider/speech-model"
PATH = "/v1/chat/completions"


class AudioRouteHttpTests(privacy.NativeAudioPrivacyTests):
    """Run the tool-checkpoint, echo and error-redaction suite on a relay too."""

    def setUp(self):
        super().setUp()
        # Keep the existing HTTP listener, fake Control and MockTransport.
        self.app.close_short_term()
        self.config = replace(
            self.config, upstream_base_url=BASE, upstream_model=MODEL,
            audio_routes=((self.config.public_model, BASE + "/", MODEL),),
            extra_routes=(GatewayRoute("text-only", BASE, MODEL, "synthetic-key"),),
        )
        self.server.application = self.app = GatewayApplication(
            self.config, control=self.control, upstream=self.upstream)
        self.addCleanup(self.app.close_short_term)

    def test_audio_catalog_reflects_current_permission_and_hides_destination(self):
        def read_catalog():
            res = self.client.get("/v1/models")
            self.assertEqual(200, res.status_code)
            for secret in (BASE, MODEL, "synthetic-key"):
                self.assertNotIn(secret, res.text)
            return {x["id"]: x["st_audio"] for x in res.json()["data"]}

        alias = self.config.public_model
        active = read_catalog()
        self.assertEqual({"enabled": True}, active[alias])
        self.assertEqual({"enabled": False}, active["text-only"])
        self.assertEqual({"enabled": False}, active[self.app.auxiliary_model])
        self.app.routes = {**self.app.routes, alias: replace(self.app.routes[alias], upstream_model="replacement")}
        self.assertEqual({"enabled": False}, read_catalog()[alias])
        self.assertEqual([], self.wires)
        self.assertEqual([], self.control.calls)

    def test_only_enabled_human_chat_reaches_upstream(self):
        for alias, headers in (
            ("text-only", {}),
            (self.app.auxiliary_model, {}),
            (self.config.public_model, {"X-ST-Source-Kind": "consultation-peer",
                                        "X-Request-ID": "test-peer"}),
        ):
            with self.subTest(alias=alias, headers=headers):
                result = self.client.post(PATH, headers=headers, json={
                    "model": alias, "messages": [user(block(wav()))]})
                self.assertEqual(400, result.status_code, result.text)
                self.assertEqual("input_audio_unsupported_route", result.json()["error"]["code"])
        self.assertEqual([], self.wires)
        self.assertEqual([], self.control.calls)

    def test_audio_route_hint_preserves_error_and_identifies_local_block(self):
        app = self.app
        app.routes = {**app.routes, "responses-only": replace(app.default_route,
            public_model="responses-only", api_mode="responses")}
        clip = block(wav())
        for stream in (True, False):
            for alias, headers, hint in (
                ("text-only", {}, "原生音频输入"),
                ("responses-only", {}, "Chat Completions"),
                (app.auxiliary_model, {}, "普通聊天"),
                (self.config.public_model, {"X-ST-Source-Kind": "consultation-peer",
                                            "X-Request-ID": "test-peer"}, "普通聊天"),
            ):
                with self.subTest(stream=stream, alias=alias):
                    with self.assertLogs("stiller.rikkahub.gateway", level="WARNING") as log:
                        result = self.client.post(PATH, headers=headers, json={
                            "model": alias, "stream": stream, "messages": [user(clip)]})
                    self.assertEqual(400, result.status_code)
                    error = result.json()["error"]
                    self.assertEqual("stiller_gateway_error", error["type"])
                    self.assertEqual("input_audio_unsupported_route", error["code"])
                    self.assertIn(hint, error["message"])
                    self.assertTrue(any(error["code"] in line for line in log.output))
                    for secret in (clip["input_audio"]["data"], BASE, MODEL, "synthetic-key", TEXT):
                        self.assertNotIn(secret, result.text + str(log.output))
        self.assertEqual([], self.wires)
        self.assertEqual([], self.control.calls)

    def test_upstream_rejection_is_distinct_from_local_audio_block(self):
        for stream in (True, False):
            self.responses.append(httpx.Response(400, json={"error": {"message": "private relay text"}}))
            result = self.client.post(PATH, json={"model": self.config.public_model,
                "stream": stream, "messages": [user(block(wav()))]})
            self.assertEqual(400, result.status_code)
            self.assertEqual("upstream_error", result.json()["error"]["code"])
            self.assertNotIn("private relay text", result.text)
            self.assertNotIn("原声直传", result.text)
        self.assertEqual(2, len(self.wires))

    def test_enabled_route_still_validates_input_before_opening_a_turn(self):
        clip = block(wav())
        for content, error in (
            ([clip], "input_audio_text_required"),
            (user(clip)["content"] + [clip], "multiple_input_audio_parts"),
            (user(block(b"broken"))["content"], "invalid_input_audio"),
        ):
            with self.subTest(error=error):
                result = self.client.post(PATH, json={"model": self.config.public_model,
                    "messages": [{"role": "user", "content": content}]})
                self.assertEqual(400, result.status_code, result.text)
                self.assertEqual(error, result.json()["error"]["code"])
        self.assertEqual([], self.wires)
        self.assertEqual([], self.control.calls)

    def test_current_audio_only_and_text_only_recall(self):
        previous, current = block(wav(1)), block(wav(2))
        messages = [user(previous), {"role": "assistant", "content": "prior"}, user(current)]
        messages[0]["content"][0]["text"] = "older transcript"
        self.responses.append(httpx.Response(200, content=ANSWER, headers={"Content-Type": "text/event-stream"}))
        result = self.client.post(PATH, json={"model": self.config.public_model, "stream": True,
                                              "messages": messages})
        self.assertEqual(200, result.status_code, result.text)
        self.assertIn("real answer", result.text)
        wire, = self.wires
        self.assertEqual(MODEL, wire["model"])
        self.assertEqual(messages[-1], wire["messages"][-1])
        self.assertNotIn(previous["input_audio"]["data"], json.dumps(wire))
        self.assertEqual(1, json.dumps(wire).count('"input_audio":'))
        frame, = [p["source_frame"] for path, p in self.control.calls if path.endswith("/prepare")]
        self.assertEqual(TEXT, frame["query_text"])
        for part in (previous, current):
            self.assertNotIn(part["input_audio"]["data"], repr(self.control.calls))

    def test_unlisted_route_keeps_text_after_audio_history(self):
        self.responses.append(httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "ok"}}]}))
        result = self.client.post(PATH, json={"model": "text-only", "messages": [
            user(block(wav())), {"role": "assistant", "content": "prior"},
            {"role": "user", "content": "continue"}]})
        self.assertEqual(200, result.status_code, result.text)
        wire, = self.wires
        self.assertNotIn("input_audio", json.dumps(wire))
        self.assertIn({"role": "user", "content": TEXT}, wire["messages"])
