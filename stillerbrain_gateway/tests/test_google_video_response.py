import json
import unittest

import httpx

from stillerbrain_gateway.google_video_response import GoogleVideoError, convert_google_video_response
from stillerbrain_gateway.google_stream import google_chat_payload
from stillerbrain_gateway.server import (GatewayApplication, _buffered_sse_tool_calls,
                                     _canonical_client_sse_events)


PREFIX = "QUFCQUNK" * 12
MODEL = "public-gemini"
NAMES = {"lookup": "lookup", "mapped": "mcp__original__查找"}
ANSWER = {"text": "两只猫。", "thoughtSignature": "opaque-text"}
SUMMARY = {"thought": True, "text": "观察画面。"}
CALL = {"functionCall": {"id": "g-call", "name": "mapped", "args": {"q": "布偶猫"}},
        "thoughtSignature": "opaque-tool+/="}
NEXT = {"functionCall": {"name": "lookup"}}


def candidate(*parts, finish="STOP", **extra):
    return {"responseId": "r-video", "modelVersion": "hidden-model",
            "candidates": [{"finishReason": finish, "content": {"role": "model", "parts": list(parts)}}],
            **extra}


def convert(body, stream=False):
    source = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)
    return convert_google_video_response(source, model=MODEL, streaming=stream, names=NAMES,
                                         media_prefix=PREFIX)


class GoogleVideoResponseTests(unittest.TestCase):
    def rejected(self, body, code="video_protocol_invalid", status=502):
        for stream in (False, True):
            with self.subTest(stream=stream, code=code), self.assertRaises(GoogleVideoError) as caught:
                convert(body, stream)
            exc = caught.exception
            self.assertEqual((code, status, code), (exc.code, exc.status, str(exc)))
            self.assertNotIn(PREFIX, repr(exc))

    def test_text_and_summary_are_separate_and_only_chat_fields_survive(self):
        response = convert(candidate(SUMMARY, {"text": "一共"}, ANSWER, {"thought": True, "text": "完成。"}))
        self.assertEqual(response.content, b"".join(response.iter_bytes()))
        body = response.json()
        self.assertEqual(("r-video", MODEL, "chat.completion"), (body["id"], body["model"], body["object"]))
        self.assertNotIn("usage", body)
        self.assertNotIn("opaque-text", response.text)
        self.assertNotIn("hidden-model", response.text)
        self.assertEqual({"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "reasoning_content": "观察画面。完成。", "content": "一共两只猫。"}},
            body["choices"][0])

    def test_parallel_calls_are_receiptable_and_replay_with_signature(self):
        result = convert(candidate(CALL, NEXT)).json()["choices"][0]
        self.assertEqual("tool_calls", result["finish_reason"])
        message = result["message"]
        self.assertEqual("", message["content"])
        a, b = GatewayApplication._native_tool_calls(message["tool_calls"])
        self.assertEqual(("g-call", NAMES["mapped"], {"q": "布偶猫"}),
                         (a.tool_call_id, a.tool_name, json.loads(a.arguments_text)))
        self.assertTrue(b.tool_call_id.startswith("function-call-"))
        self.assertEqual("{}", b.arguments_text)
        request = {"messages": [message, *[{"role": "tool", "tool_call_id": c.tool_call_id, "content": "OK"}
                                           for c in (a, b)]]}
        first, second = google_chat_payload(request)["messages"][0]["tool_calls"]
        self.assertEqual({"google": {"thought_signature": CALL["thoughtSignature"]}}, first["extra_content"])
        self.assertNotIn("extra_content", second)

    def test_sse_matches_gateway_and_preserves_usage_and_signed_tool_indices(self):
        usage = {"promptTokenCount": 130, "cachedContentTokenCount": 10, "thoughtsTokenCount": 11,
                 "candidatesTokenCount": 6, "totalTokenCount": 147,
                 "promptTokensDetails": [{"modality": "VIDEO", "tokenCount": 90},
                                         {"modality": "AUDIO", "tokenCount": 20},
                                         {"modality": "TEXT", "tokenCount": 20}]}
        body = candidate(SUMMARY, ANSWER, CALL, dict(NEXT, thoughtSignature="sig2"), usageMetadata=usage)
        stream = convert(body, True)
        self.assertEqual("text/event-stream", stream.headers["content-type"])
        self.assertEqual(stream.read(), b"".join(stream.iter_bytes()))
        self.assertTrue(stream.content.endswith(b"data: [DONE]\n\n"))
        self.assertEqual([NAMES["mapped"], "lookup"],
                         [call.tool_name for call in _buffered_sse_tool_calls(stream.content)])
        events = [e.payload for e in _canonical_client_sse_events(stream.content) if not e.done]
        self.assertTrue(all(e["id"] == "r-video" and e["model"] == MODEL for e in events))
        deltas = [e["choices"][0]["delta"] for e in events]
        self.assertEqual([{"role": "assistant"}, {"reasoning_content": SUMMARY["text"]},
                          {"content": ANSWER["text"]}], deltas[:3])
        calls = deltas[3]["tool_calls"]
        self.assertEqual([0, 1], [c["index"] for c in calls])
        self.assertEqual([CALL["thoughtSignature"], "sig2"],
                         [c["extra_content"]["google"]["thought_signature"] for c in calls])
        self.assertEqual("tool_calls", events[-1]["choices"][0]["finish_reason"])
        self.assertEqual({"prompt_tokens": 130, "completion_tokens": 17, "total_tokens": 147,
                          "prompt_tokens_details": {"video_tokens": 90, "audio_tokens": 20, "cached_tokens": 10},
                          "completion_tokens_details": {"reasoning_tokens": 11}}, events[-1]["usage"])
        self.assertEqual(convert(body).json()["usage"], events[-1]["usage"])

    def test_no_invented_usage_or_failure_on_missing_modality_counts(self):
        partial = {"promptTokenCount": 14, "candidatesTokenCount": 2,
                   "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 3}]}
        self.assertEqual({"prompt_tokens": 14, "completion_tokens": 2, "total_tokens": 16},
                         convert(candidate(ANSWER, usageMetadata=partial)).json()["usage"])
        self.assertEqual({"total_tokens": 19},
                         convert(candidate(ANSWER, usageMetadata={"totalTokenCount": 19})).json()["usage"])
        for modality, n in (("TEXT", 14), ("VIDEO", 0)):
            meta = dict(partial, promptTokensDetails=[{"modality": modality, "tokenCount": n}])
            self.rejected(candidate(ANSWER, usageMetadata=meta), "google_video_not_read")
        self.rejected(candidate(ANSWER, usageMetadata={"candidatesTokenCount": True}))

    def test_unicode_line_separators_stay_inside_sse_text(self):
        answer = "猫\u2028犬\u2029鸟\u0085鱼"
        stream = convert(candidate({"text": answer}), True)
        events = _canonical_client_sse_events(stream.content)
        self.assertEqual(answer, events[1].payload["choices"][0]["delta"]["content"])

    def test_invalid_or_partial_calls_never_reach_client(self):
        self.rejected(candidate(NEXT, CALL), "google_video_signature_missing")
        self.rejected(candidate(dict(CALL, thoughtSignature=" ")), "google_video_signature_missing")
        self.rejected(candidate(CALL, CALL))
        self.rejected(candidate(ANSWER, CALL, finish="MAX_TOKENS"))
        self.assertEqual("length", convert(candidate(ANSWER, finish="MAX_TOKENS")).json()["choices"][0]["finish_reason"])
        for change in ({"args": "invalid"}, {"name": "unknown"}, {"willContinue": True}, {"id": " "}):
            self.rejected(candidate(dict(CALL, functionCall=dict(CALL["functionCall"], **change))))
        self.rejected(candidate(dict(CALL, text="also text")))
        self.rejected(candidate(ANSWER, finish="MALFORMED_FUNCTION_CALL"))

    def test_empty_blocked_and_invalid_responses(self):
        for body in (candidate(SUMMARY), candidate(), {"candidates": []}, candidate(ANSWER, finish="SAFETY"),
                     {"promptFeedback": {"blockReason": "SAFETY"}}, httpx.Response(204)):
            self.rejected(body, "google_video_no_output")
        for body in ({"candidates": [{}]}, [], {"candidates": candidate(ANSWER)["candidates"] * 2},
                     candidate({"text": 2}), candidate({"functionCall": []}),
                     httpx.Response(200, content=b'{"id":1,"id":2}'), httpx.Response(200, text="not-json")):
            self.rejected(body)

    def test_no_media_or_upstream_error_payload_is_ever_forwarded(self):
        for body in (candidate({"inlineData": {"data": "private"}}), candidate(ANSWER, extra={"inlineData": {}}),
                     candidate({"text": PREFIX[:37]}, {"text": PREFIX[37:]}),
                     candidate({"text": "data:video/mp4;base64,private"}),
                     candidate({"thought": True, "text": PREFIX}, ANSWER),
                     candidate(dict(CALL, thoughtSignature=PREFIX)),
                     candidate(dict(CALL, functionCall={"name": "lookup", "args": {"data": PREFIX}}))):
            self.rejected(body, "video_media_echo")
        for status in (302, 400, 429, 503):
            self.rejected(httpx.Response(status, text=PREFIX), "video_upstream_error", 502 if status == 302 else status)
