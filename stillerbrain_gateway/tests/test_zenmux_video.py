"""Offline ZenMux Responses transport tests. All source media is synthetic."""
import base64
import copy
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

import httpx

from stillerbrain_gateway import astra_video as v
from stillerbrain_gateway.native_video import NativeVideo
from stillerbrain_gateway.responses_adapter import ResponsesAdapter, encode
from stillerbrain_gateway.tests.test_astra_video import (
    CLIP, FUNCTION, HISTORY, IMAGE, LONG, READ, REASON, Reader, message, result,
)
from stillerbrain_gateway.tests.test_video_reader import clip, image, make_clip
from stillerbrain_gateway.video_reader import VideoReadError, VideoReader, available
from stillerbrain_gateway.zenmux_video import ZenMuxVideoBridge


def read(cid="call_one", name="st_read_video", **args):
    params = dict(start_seconds=0, end_seconds=1, fps=2, include_audio=True)
    params.update(args)
    return {"type": "function_call", "name": name, "status": "completed", "id": f"fc_{cid}",
            "call_id": cid, "arguments": json.dumps(params, indent=1)}


def payload():
    return {"model": "openai/gpt-6.3-astra", "messages": copy.deepcopy(HISTORY),
            "tools": [{"type": "function", "function": {"name": LONG}}]}


class ZenMuxVideoTests(unittest.TestCase):
    def run_turn(self, *replies, reader=None, video=CLIP, body=None):
        self.reader = reader or Reader()
        self.adapter = ResponsesAdapter(body or payload())
        original = copy.deepcopy(self.adapter.payload)
        self.sent = []
        pending = iter(replies)

        def send(wire):
            self.assertNotIn(base64.b64encode(video.data[:72]), wire)
            for kind in (b"video_read", b"input_video_reference", b"video_read_call",
                         b"video_read_call_output", b"video_metadata_call"):
                self.assertNotIn(b'"type":"' + kind + b'"', wire)
            self.sent.append(json.loads(wire))
            reply = next(pending)
            return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

        bridge = ZenMuxVideoBridge(send, self.reader.metadata())
        response = v.run_video_turn(self.adapter, video, bridge, reader=self.reader)
        self.assertEqual(original, self.adapter.payload)
        for content in (response.content, encode(self.adapter.state.batches)):
            for marker in (b"data:image/", b"data:audio/", base64.b64encode(video.data[:72])):
                self.assertNotIn(marker, content)
        return response

    @unittest.skipUnless(available(), "requires optional video decoder")
    def test_synthetic_video_with_sound(self):
        raw = make_clip(audio_rate=44100)
        source = NativeVideo(raw, hashlib.sha256(raw).hexdigest())
        call = read(start_seconds=.5, end_seconds=1.75)
        response = self.run_turn(result(REASON, call), result(message("seen")),
                                 video=source, reader=VideoReader(raw))
        self.assertEqual("seen", response.json()["choices"][0]["message"]["content"])
        self.assertEqual(40, response.json()["usage"]["total_tokens"])
        first, second = self.sent
        self.assertEqual({"type": "function", "name": "st_read_video"}, first["tool_choice"])
        self.assertNotIn("tool_choice", second)
        self.assertEqual(first["tools"], second["tools"])
        self.assertEqual("function", first["tools"][-1]["type"])
        self.assertEqual(["start_seconds", "end_seconds", "fps", "include_audio"],
                         first["tools"][-1]["parameters"]["required"])
        for wire in self.sent:
            self.assertEqual("openai/gpt-6.3-astra", wire["model"])
            self.assertFalse(wire["store"] or wire["stream"])
            self.assertEqual(["reasoning.encrypted_content"], wire["include"])
        summary, text = first["input"][2]["content"]
        self.assertIn("192×128", summary["text"])
        self.assertIn("audio present", summary["text"])
        self.assertEqual(HISTORY[2]["content"], text["text"])
        self.assertEqual(first["input"] + [REASON, call], second["input"][:-2])
        output, media = second["input"][-2:]
        self.assertEqual("function_call_output", output["type"])
        self.assertEqual(call["call_id"], output["call_id"])
        self.assertIsInstance(output["output"], str)
        self.assertNotIn("data:", output["output"])
        self.assertEqual("user", media["role"])
        parts = media["content"]
        self.assertIn("tool result", parts[0]["text"])
        self.assertEqual(["input_text"] + ["input_text", "input_image"] * 3 + ["input_text", "input_audio"],
                         [part["type"] for part in parts])
        for idx, (t, expected) in enumerate(((.5, (0, 1, 0)), (1.0, (0, 0, 1)), (1.5, (1, 1, 0)))):
            self.assertIn(f"{t}s", parts[1 + idx * 2]["text"])
            pic = image(parts[2 + idx * 2])
            self.assertEqual(tuple(int(c > 127) for c in pic.getpixel((96, 64))), expected)
        with clip(parts[-1]) as wav:
            self.assertEqual(20000, wav.getnframes())
            self.assertGreater(len(set(wav.readframes(20000))), 20)

    def test_repeated_reads_then_external_function(self):
        a, b = read(), read("call_two", include_audio=False)
        body = payload()
        body["tool_choice"] = {"type": "function", "function": {"name": LONG}}
        response = self.run_turn(result(a), result(REASON, b), result(FUNCTION), body=body)
        self.assertEqual(3, len(self.sent))
        first, second, third = self.sent
        self.assertEqual("st_read_video", first["tool_choice"]["name"])
        self.assertEqual(FUNCTION["name"], second["tool_choice"]["name"])
        self.assertEqual(second["input"] + [REASON, b], third["input"][:-2])
        self.assertEqual(["frames"], self.reader.reads[1]["modalities"])
        self.assertNotIn("input_audio", json.dumps(third["input"][-1]))
        message_out = response.json()["choices"][0]["message"]
        self.assertEqual(LONG, message_out["tool_calls"][0]["function"]["name"])
        self.assertNotIn("st_read_video", str(self.adapter.state.batches))

    def test_name_collision_with_history_and_current_catalog(self):
        body = payload()
        body["tools"].append({"type": "function", "function": {"name": "st_read_video"}})
        body["messages"][:0] = [
            {"role": "assistant", "tool_calls": [{"type": "function", "id": "old",
                "function": {"name": "st_read_video_1", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old", "content": "ordinary tool result"}]
        regular = dict(FUNCTION, name="st_read_video")
        response = self.run_turn(result(read(name="st_read_video_2")), result(regular), body=body)
        self.assertEqual("st_read_video_2", self.sent[0]["tool_choice"]["name"])
        self.assertEqual("st_read_video", response.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"])

    def test_silent_portrait_and_stream(self):
        reader = Reader()
        reader.metadata = lambda: dict(width=1080, height=1920, has_audio=False, duration_seconds=2, source_fps=30)
        response = self.run_turn(result(read()), result(message()), reader=reader, body=dict(payload(), stream=True))
        self.assertIn(b"[DONE]", response.content)
        self.assertEqual({"width": 432, "height": 768}, reader.reads[0]["frames"]["size"])
        self.assertEqual(["frames"], reader.reads[0]["modalities"])
        self.assertNotIn("input_audio", json.dumps(self.sent[1]))

    def test_read_limit_hint_is_a_text_result(self):
        reader = Reader()
        reader.read = Mock(side_effect=[VideoReadError("video_read_too_large"), Reader().read(READ)])
        self.run_turn(result(read()), result(read("shorter")), result(message()), reader=reader)
        last = self.sent[1]["input"][-1]
        self.assertEqual("function_call_output", last["type"])
        self.assertIn("shorter", last["output"])
        self.assertEqual(3, len(self.sent))

    def test_upstream_errors_do_not_retry_or_fall_back(self):
        for response, error in [(httpx.Response(403, text="private error"), "video_upstream_error"),
                                (httpx.Response(200, text="invalid"), "video_protocol_invalid"),
                                (result(message()), "video_frames_not_read"),
                                (result(READ), "video_protocol_invalid"),
                                (result(read(), FUNCTION), "video_mixed_tool_calls")]:
            with self.subTest(error=error), self.assertRaisesRegex(v.VideoProtocolError, f"^{error}$"):
                self.run_turn(response)
            self.assertEqual(1, len(self.sent))
            self.assertFalse(self.reader.reads)

    def test_invalid_or_ambiguous_function_parameters(self):
        for call in (read(start_seconds=-1), read(start_seconds=False), read(end_seconds=0),
                     read(include_audio=1), read(fps="2"), read(fps=0), read(path="/private"),
                     dict(read(), arguments="null"), dict(read(), arguments='{"fps":1,"fps":2}'),
                     dict(read(), status="incomplete"), dict(read(), execution="server")):
            with self.assertRaisesRegex(v.VideoProtocolError, "^video_protocol_invalid$"):
                self.run_turn(result(call))
            self.assertFalse(self.reader.reads)
            self.assertEqual(1, len(self.sent))

    def test_media_echo_rejected(self):
        with self.assertRaisesRegex(v.VideoProtocolError, "^video_media_echo$"):
            self.run_turn(result(read()), result(message(IMAGE)))
        self.assertEqual(2, len(self.sent))
        with self.assertRaisesRegex(v.VideoProtocolError, "^video_media_echo$"):
            self.run_turn(result(dict(read(), metadata={"echo": IMAGE})))
        self.assertFalse(self.reader.reads)

    def test_accept_client_reference_only(self):
        send = Mock()
        bridge = ZenMuxVideoBridge(send, Reader().metadata())
        for key in ("tool", "reference", "file", "duplicate", "state"):
            body = v._request(ResponsesAdapter(payload()))
            parts = body["input"][2]["content"]
            if key == "tool":
                body["tools"][-1]["execution"] = "server"
            elif key == "reference":
                parts[0]["execution"] = "server"
            elif key == "file":
                parts[0]["file_id"] = "file_1"
            elif key == "duplicate":
                parts.append(parts[0])
            else:
                body["previous_response_id"] = "other"
            with self.subTest(key=key), self.assertRaises(v.VideoProtocolError):
                bridge(encode(body))
        send.assert_not_called()

    def test_transformed_payload_budget(self):
        send = Mock()
        bridge = ZenMuxVideoBridge(send, Reader().metadata())
        raw = encode(v._request(ResponsesAdapter(payload())))
        with patch("stillerbrain_gateway.zenmux_video.MAX_WIRE_BYTES", len(raw)), self.assertRaisesRegex(
                v.VideoProtocolError, "^video_payload_too_large$"):
            bridge(raw)
        send.assert_not_called()
