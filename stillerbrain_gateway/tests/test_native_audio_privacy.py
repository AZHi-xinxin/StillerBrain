"""Synthetic recordings at the public gateway boundary; all upstream traffic is mocked."""
import base64
import json
import threading
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer

import httpx

from stillerbrain_gateway.server import GatewayApplication, _GatewayHandler
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tests.test_gateway_empty_recovery import DONE, event


CLIP = base64.b64encode(b"ID3" + bytes(range(1, 130))).decode()
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai"


class NativeAudioPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.config = replace(config(), upstream_base_url=GOOGLE, upstream_model="gemini-4-argon")
        self.responses = []
        self.wires = []
        self.control = FakeControl()
        self.upstream = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.app = GatewayApplication(self.config, control=self.control, upstream=self.upstream)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        self.server.application = self.app
        worker = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)
        worker.start()
        self.client = httpx.Client(trust_env=False, base_url=f"http://127.0.0.1:{self.server.server_port}",
            headers={"Authorization": "Bearer " + self.config.gateway_token, "X-ST-Thread-ID": "synthetic-audio"})
        self.addCleanup(self.upstream.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.client.close)

    def respond(self, request):
        self.wires.append(json.loads(request.content))
        return self.responses.pop(0)

    def send(self, *, stream=False):
        return self.client.post("/v1/chat/completions", json={
            "model": self.config.public_model, "stream": stream,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "synthetic transcript"},
                {"type": "input_audio", "input_audio": {"format": "mp3", "data": CLIP}},
            ]}],
        })

    def test_tool_checkpoint_keeps_no_audio_and_replays_completed_text_once(self):
        human = {"role": "user", "content": [
            {"type": "text", "text": "synthetic transcript"},
            {"type": "input_audio", "input_audio": {"format": "mp3", "data": CLIP}},
        ]}
        query = {"model": self.config.public_model, "messages": [human], "tools": [{
            "type": "function", "function": {"name": "lookup",
                "parameters": {"type": "object", "properties": {}}}}]}
        call = {"id": "call-synthetic-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        assistant = {"role": "assistant", "content": None, "tool_calls": [call]}
        self.responses.append(httpx.Response(200, json={"choices": [
            {"index": 0, "message": assistant, "finish_reason": "tool_calls"}]}))
        start = self.client.post("/v1/chat/completions", json=query)
        self.assertEqual(200, start.status_code, start.text)
        query["messages"].extend([start.json()["choices"][0]["message"],
                                 {"role": "tool", "tool_call_id": call["id"], "content": "sunny"}])
        answer = {"role": "assistant", "content": "It is sunny."}
        self.responses.append(httpx.Response(200, json={"choices": [
            {"index": 0, "message": answer, "finish_reason": "stop"}]}))
        first = self.client.post("/v1/chat/completions", json=query)
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(2, len(self.wires))
        self.assertIn(CLIP, json.dumps(self.wires[1]))
        checkpoint = self.app._continuation_retry
        self.assertIsNotNone(checkpoint)
        self.assertIsNone(checkpoint.prepared.native_audio)
        self.assertNotIn(CLIP, json.dumps(checkpoint.prepared.payload))
        self.assertNotIn(CLIP, repr(checkpoint.response))
        self.assertNotIn(CLIP, json.dumps(self.control.calls))
        # The completed reply is recoverable without resending the recording.
        query["messages"][0] = {"role": "user", "content": "synthetic transcript"}
        retry = self.client.post("/v1/chat/completions", json=query)
        self.assertEqual(first.json(), retry.json())
        self.assertEqual(2, len(self.wires))
        self.assertIsNone(checkpoint.prepared.native_audio)
        self.app._clear_continuation_retry()

    def test_opaque_http_errors_preserve_status_without_echo_in_logs_or_memory(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.responses.append(httpx.Response(422, json={"error": {"detail": CLIP[12:76]}}))
                with self.assertLogs("stiller.rikkahub", level="INFO") as logs:
                    result = self.send(stream=stream)
                self.assertEqual(422, result.status_code)
                self.assertEqual("upstream_error", result.json()["error"]["code"])
                self.assertIn(CLIP, json.dumps(self.wires[-1]))
                for text in (result.text, json.dumps(self.control.calls), str(logs.output)):
                    self.assertNotIn(CLIP[12:76], text)

    def test_error_in_success_status_redacted_before_and_after_stream_prefix(self):
        failure = {"error": {"message": "echoed " + CLIP[-45:]}}
        self.responses.append(httpx.Response(200, json=failure))
        result = self.send()
        self.assertEqual((502, "upstream_error"), (result.status_code, result.json()["error"]["code"]))
        self.assertNotIn(CLIP[-45:], result.text)
        for prefix in (b"", event({"content": "safe prefix"})):
            with self.subTest(prefix=prefix):
                wire = prefix + b"data: " + json.dumps(failure).encode() + b"\n\n" + DONE
                self.responses.append(httpx.Response(200, content=wire, headers={"Content-Type": "text/event-stream"}))
                result = self.send(stream=True)
                self.assertIn("upstream_error", result.text)
                self.assertNotIn(CLIP[-45:], result.text)
                if prefix:
                    self.assertIn("safe prefix", result.text)

    def test_model_output_keeps_normal_speech_and_rejects_a_verbatim_echo(self):
        safe = "The speaker asked about tomorrow."
        for stream in (False, True):
            for reply in (safe, CLIP):
                with self.subTest(stream=stream, echo=(reply == CLIP)):
                    if stream:
                        body = event({"content": reply[:19]}) + event({"content": reply[19:]}, "stop") + DONE
                        response = httpx.Response(200, content=body, headers={"Content-Type": "text/event-stream"})
                    else:
                        response = httpx.Response(200, json={"choices": [
                            {"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}]})
                    self.responses.append(response)
                    result = self.send(stream=stream)
                    if reply == CLIP:
                        self.assertIn("upstream_protected_value", result.text)
                        self.assertNotIn(CLIP[:19], result.text)
                    else:
                        self.assertEqual(200, result.status_code)
                        self.assertIn(safe[19:], result.text)
        self.assertNotIn(CLIP, json.dumps(self.control.calls))


if __name__ == "__main__":
    unittest.main()
