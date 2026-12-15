"""Offline Responses video contract with synthetic media and a buffered upstream."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import unittest
from unittest.mock import patch

import httpx

from stillerbrain_gateway import astra_video as v
from stillerbrain_gateway.native_video import NativeVideo
from stillerbrain_gateway.responses_adapter import ResponsesAdapter, tool_name
from stillerbrain_gateway.video_reader import VideoReadError


RAW = b"private synthetic video" * 9
CLIP = NativeVideo(RAW, hashlib.sha256(RAW).hexdigest())
SOURCE = base64.b64encode(RAW).decode()
IMAGE = "data:image/jpeg;base64," + base64.b64encode(b"private frame" * 20).decode()
AUDIO = "data:audio/wav;base64," + base64.b64encode(b"private sound" * 20).decode()
PRIVATE = "/private/path/decoder-error"
ENCRYPTED = "encrypted-reasoning-synthetic"
LONG = "mcp__" + "x" * 78
HISTORY = [
    {"role": "user", "content": "history"}, {"role": "assistant", "content": "ok"},
    {"role": "user", "content": "describe this video"},
    {"role": "system", "content": "trailing context"},
]
META = {"type": "video_metadata_call", "execution": "client", "video_id": v.VIDEO_ID,
        "call_id": "call_meta", "id": "vmc_1"}
READ = {"type": "video_read_call", "execution": "client", "video_id": v.VIDEO_ID,
        "call_id": "call_frames", "id": "vrc_1", "status": "completed",
        "modalities": ["frames", "audio"], "start_seconds": 0, "end_seconds": 1,
        "frames": {"size": {"width": 96, "height": 64}, "fps": 2}, "compression": 0.05}
REASON = {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "summary"}],
          "encrypted_content": ENCRYPTED}
FUNCTION = {"type": "function_call", "id": "fc_a", "call_id": "call_a", "name": tool_name(LONG),
            "arguments": '{"a":"sample"}', "status": "completed"}


def message(text="answer"):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


def result(*items, **kwargs):
    return {"id": "resp_test", "status": "completed", "output": list(items),
            "usage": {"input_tokens": 11, "output_tokens": 9, "total_tokens": 20,
                      "input_tokens_details": {"cached_tokens": 4},
                      "output_tokens_details": {"reasoning_tokens": 7}}, **kwargs}


class Reader:
    def __init__(self):
        self.reads = []

    def metadata(self):
        return {"width": 192, "height": 128, "source_fps": 8, "duration_seconds": 2, "has_audio": True}

    def read(self, call):
        self.reads.append(call)
        out = {}
        if "frames" in call["modalities"]:
            out["frames"] = [{"image_url": IMAGE, "timestamp_seconds": t} for t in (0, 0.5)]
        if "audio" in call["modalities"]:
            out["audio"] = {"audio_url": AUDIO, "start_seconds": 0}
        return out


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.reader = Reader()
        self.sent = []

    def run_case(self, *responses, stream=False, reader=True, messages=None):
        payload = {"model": "openai/gpt-6.3-astra", "messages": HISTORY if messages is None else messages,
                   "tools": [{"type": "function", "function": {"name": LONG}}], "stream": stream}
        before = copy.deepcopy(payload)
        self.adapter = ResponsesAdapter(payload)
        self.sent = []
        replies = iter(responses)

        def send(raw):
            self.assertNotIn(SOURCE.encode(), raw)
            self.assertNotIn(PRIVATE.encode(), raw)
            self.sent.append(json.loads(raw))
            r = next(replies)
            return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)

        try:
            response = v.run_video_turn(self.adapter, CLIP, send, reader=self.reader if reader else None)
        finally:
            self.assertEqual(before, payload)
        self.assertEqual(response.read(), b"".join(response.iter_bytes()))
        for private in (SOURCE, IMAGE, AUDIO, PRIVATE, ENCRYPTED, "video_read_call", "video_metadata_call"):
            self.assertNotIn(private.encode(), response.content)
        return response

    def rejected(self, code, *replies, status=502, **kwargs):
        with self.assertRaises(v.VideoProtocolError) as out:
            self.run_case(*replies, **kwargs)
        self.assertEqual((code, status, code), (out.exception.code, out.exception.status, str(out.exception)))
        self.assertFalse(self.adapter.state.batches)

    def test_stateless_replay_and_usage(self):
        initial = result(REASON, META)
        subsequent = result(message("Checking"), READ)
        final = self.run_case(initial, subsequent, result(REASON, message()))
        self.assertEqual(3, len(self.sent))
        first, second, third = self.sent
        self.assertEqual(["function", "video_read"], [t["type"] for t in first["tools"]])
        self.assertEqual({"type": "video_read", "execution": "client"}, first["tools"][-1])
        self.assertEqual("history", first["input"][0]["content"])
        self.assertEqual([{"type": "input_video_reference", "execution": "client", "video_id": v.VIDEO_ID},
                          {"type": "input_text", "text": "describe this video"}], first["input"][2]["content"])
        self.assertEqual("trailing context", first["input"][3]["content"])
        for body in self.sent:
            self.assertFalse(body["stream"])
            self.assertFalse(body["store"])
            self.assertNotIn("previous_response_id", body)
            self.assertEqual(["reasoning.encrypted_content"], body["include"])
            self.assertEqual(first["tools"], body["tools"])
            self.assertEqual(first["model"], body["model"])
        self.assertEqual(first["input"] + initial["output"] + [
            {"type": "video_metadata_call_output", "execution": "client",
             "call_id": "call_meta", "output": self.reader.metadata()}], second["input"])
        self.assertEqual(second["input"] + subsequent["output"], third["input"][:-1])
        frame_result = third["input"][-1]
        self.assertEqual("call_frames", frame_result["call_id"])
        self.assertEqual("video_read_call_output", frame_result["type"])
        self.assertEqual(AUDIO, frame_result["output"]["audio"]["audio_url"])
        self.assertEqual(IMAGE, frame_result["output"]["frames"][0]["image_url"])
        self.assertEqual([READ], self.reader.reads)
        self.assertEqual("application/json", final.headers["content-type"])
        body = final.json()
        self.assertEqual("answer", body["choices"][0]["message"]["content"])
        self.assertEqual("summary", body["choices"][0]["message"]["reasoning_content"])
        self.assertEqual({"prompt_tokens": 33, "completion_tokens": 27, "total_tokens": 60,
                          "prompt_tokens_details": {"cached_tokens": 12},
                          "completion_tokens_details": {"reasoning_tokens": 21}}, body["usage"])

    def test_multi_call_order_and_chat_stream(self):
        second = dict(READ, call_id="call_more", id="vrc_2")
        response = self.run_case(result(META, READ, second), result(REASON, message("done")), stream=True)
        self.assertEqual("text/event-stream", response.headers["content-type"])
        self.assertTrue(all(not body["stream"] for body in self.sent))
        self.assertEqual(["call_meta", "call_frames", "call_more"],
                         [x["call_id"] for x in self.sent[-1]["input"][-3:]])
        lines = [x[6:] for x in response.text.splitlines() if x.startswith("data: ")]
        self.assertEqual("[DONE]", lines.pop())
        chunks = [json.loads(line) for line in lines]
        self.assertEqual("stop", chunks[-1]["choices"][0]["finish_reason"])
        self.assertEqual(40, chunks[-1]["usage"]["total_tokens"])
        self.assertEqual("done", "".join(c["choices"][0]["delta"].get("content", "") for c in chunks))

    def test_media_not_stored_with_host_tool_and_original_name_restored(self):
        for stream in (False, True):
            response = self.run_case(result(READ), result(REASON, FUNCTION), stream=stream)
            self.assertIn(LONG, response.text)
            self.assertIn("tool_calls", response.text)
            self.assertEqual(1, len(self.adapter.state.batches))
            self.assertEqual([REASON, FUNCTION], self.adapter.state.batches[0][1])

    def test_preserves_existing_image_and_tool_history_without_mutation(self):
        content = [{"type": "text", "text": "clip"}, {"type": "image_url", "image_url": {"url": "image"}}]
        messages = [{"role": "user", "content": content},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "old_call", "type": "function", "function": {"name": LONG, "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": "old_call", "content": "tool result"}]
        self.run_case(result(READ), result(message()), messages=messages)
        self.assertEqual(["input_video_reference", "input_text", "input_image"],
                         [x["type"] for x in self.sent[0]["input"][0]["content"]])
        self.assertEqual("function_call_output", self.sent[0]["input"][-1]["type"])
        self.rejected("video_protocol_invalid", result(dict(READ, call_id="old_call")), messages=messages)

    def test_answer_requires_frames(self):
        self.rejected("video_frames_not_read", result(message()))
        self.rejected("video_frames_not_read", result(META), result(message()))
        self.rejected("video_frames_not_read", result(dict(READ, modalities=["audio"])), result(message()))
        self.rejected("video_frames_not_read", result(FUNCTION))

    def test_bad_calls_checked_before_any_read(self):
        for change in ({"video_id": "other"}, {"file_id": "file"}, {"execution": "server"},
                       {"call_id": ""}, {"call_id": None}, {"status": "incomplete"}):
            self.rejected("video_protocol_invalid", result(dict(READ, **change)))
        self.rejected("video_mixed_tool_calls", result(READ, FUNCTION))
        self.rejected("video_protocol_invalid", result(READ, READ))
        self.assertEqual([], self.reader.reads)
        self.rejected("video_protocol_invalid", result(READ), result(READ))

    def test_invalid_responses(self):
        for malformed in (result(), result(REASON), result(message(), status="failed"), result(message(), error=PRIVATE),
                          result(None), result({"type": "video_read_call_output", "output": PRIVATE}),
                          result({"type": "message", "role": "user", "content": []}),
                          result({"type": "message", "content": [{"type": "output_text"}]}),
                          result(dict(FUNCTION, name="other")), result(message(), usage={"input_tokens": -2}),
                          httpx.Response(200, text=PRIVATE),
                          httpx.Response(200, content=b'{"status":"failed","status":"completed"}')):
            self.rejected("video_protocol_invalid", malformed)
        self.rejected("video_upstream_error", httpx.Response(429, text=PRIVATE), status=429)

    def test_retry_hints_and_fatal_reader_errors(self):
        reader = self.reader
        ready = Reader().read(READ)
        with patch.object(reader, "read", side_effect=[v.VideoReadError("video_read_too_large"), ready]):
            self.run_case(result(READ), result(dict(READ, call_id="later")), result(message()))
        hint = self.sent[1]["input"][-1]
        self.assertIsInstance(hint["output"], str)
        self.assertEqual(("call_frames", "completed"), (hint["call_id"], hint["status"]))
        with patch.object(reader, "read", side_effect=VideoReadError(PRIVATE)):
            self.rejected("video_decode_failed", result(READ), status=400)
        with patch.object(v, "VideoReader", side_effect=VideoReadError("invalid_input_video")):
            self.rejected("invalid_input_video", status=400, reader=False)
            self.assertFalse(self.sent)

    def test_limits(self):
        with patch.object(v, "MAX_READ_ROUNDS", 1):
            self.rejected("video_read_limit", result(META), result(READ))
        with patch.object(v, "MAX_VIDEO_CALLS", 1):
            self.rejected("video_read_limit", result(META, READ))
        with patch.object(v, "MAX_MEDIA_BYTES", len(IMAGE) * 3):
            self.rejected("video_payload_too_large", result(READ), result(dict(READ, call_id="later")), status=413)
        with patch.object(v, "MAX_WIRE_BYTES", 30):
            self.rejected("video_payload_too_large", status=413)
            self.assertFalse(self.sent)

    def test_echoes_never_reach_history(self):
        for text in (SOURCE[:96], IMAGE, AUDIO, IMAGE.split(",")[1][:96], AUDIO.split(",")[1][:96]):
            self.rejected("video_media_echo", result(READ), result(message(text)))
            self.rejected("video_media_echo", result(READ), result(dict(FUNCTION, arguments=json.dumps({"x": text}))))
        self.rejected("video_media_echo", result(READ), result(message("data:im"), message("age/png;base64,foo")))

    def test_echo_in_response_identity_and_split_summary(self):
        self.rejected("video_media_echo", result(READ), result(message(), id=SOURCE[:96]))
        split_summary = dict(REASON, summary=[{"type": "summary_text", "text": x}
                                              for x in ("data:au", "dio/wav;base64,abc")])
        self.rejected("video_media_echo", result(READ), result(split_summary, FUNCTION))

    def test_empty_or_non_image_result_does_not_count_as_frames(self):
        for value in ({"frames": []}, {"frames": [{"image_url": AUDIO}]}):
            with patch.object(self.reader, "read", return_value=value):
                self.rejected("video_protocol_invalid", result(READ), result(message()))

    def test_usage_total_missing(self):
        body = self.run_case(result(READ, usage={"input_tokens": 2, "output_tokens": 1}),
                             result(message(), usage=None)).json()
        self.assertEqual(3, body["usage"]["total_tokens"])
