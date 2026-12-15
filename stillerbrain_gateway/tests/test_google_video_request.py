"""Wire-level tests without Google, keys, external files, or a decoder."""
import base64
import copy
import json
import unittest
from unittest.mock import patch

import httpx

from stillerbrain_gateway import google_video as wire
from stillerbrain_gateway.native_video import NativeVideo


VIDEO = NativeVideo(bytes(range(256)), "synthetic")
MEDIA = base64.b64encode(VIDEO.data).decode()
USER = {"role": "user", "content": "这段浅蓝色是什么？"}
IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}}
TOOL = {"type": "function", "function": {"name": "color.lookup", "description": "查颜色",
        "parameters": {"type": "object", "properties": {"color": {"type": "string"}}}}}


class Request(unittest.TestCase):
    def setUp(self):
        self.sent = []

    def respond(self, body):
        self.sent.append(body)
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP",
            "content": {"role": "model", "parts": [{"text": "天空"}]}}]})

    def send(self, **kwargs):
        data = {"model": "gemini-3.8-flash", "messages": [USER], **kwargs}
        before = copy.deepcopy(data)
        output = wire.run_google_video_turn(data, VIDEO, self.respond)
        self.assertEqual(before, data)
        self.assertEqual(output.json()["choices"][0]["message"]["content"], "天空")
        return json.loads(self.sent[-1])

    def test_system_history_image_and_tail_placed_once(self):
        body = self.send(messages=[
            {"role": "system", "name": "stable", "content": "长期设定"},
            {"role": "user", "content": "以前的事"},
            {"role": "assistant", "content": "记得"},
            {"role": "user", "content": [IMAGE, {"type": "text", "text": "这段浅蓝色是什么？"}]},
            {"role": "system", "content": [{"type": "text", "text": "这次的记忆"}, IMAGE]}])
        system = str(body["systemInstruction"])
        for expected in ("stable", "长期设定", "这次的记忆"):
            self.assertIn(expected, system)
        self.assertNotIn("inlineData", system)
        self.assertEqual(str(body).count(MEDIA), 1)
        turn = body["contents"][2]["parts"]
        self.assertEqual(turn, [{"inlineData": {"mimeType": "video/mp4", "data": MEDIA}, "mediaProcessing": "STATIC"},
                                {"inlineData": {"mimeType": "image/png", "data": "YWJj"}}, {"text": USER["content"]}])
        self.assertNotIn(MEDIA, str(body["contents"][-1]))
        self.assertNotIn("_video_target", str(body))

    def test_history_signed_parallel_batch_has_one_grouped_result(self):
        calls = [{"type": "function", "id": i, "function": {"name": "color.lookup", "arguments": '{"color":"蓝"}'}}
                 for i in ("a", "b")]
        calls[0]["extra_content"] = {"google": {"thought_signature": "YWJj"}}
        msgs = [{"role": "user", "content": "先查一下"},
                {"role": "assistant", "content": None, "tool_calls": calls},
                {"role": "tool", "tool_call_id": "a", "content": "淡蓝"},
                {"role": "tool", "tool_call_id": "b", "content": "靛青"},
                {"role": "assistant", "content": "找到了"}, USER]
        body = self.send(messages=msgs, tools=[TOOL], tool_choice={"type": "function",
                         "function": {"name": "color.lookup"}})
        self.assertEqual(body["toolConfig"]["functionCallingConfig"],
                         {"mode": "ANY", "allowedFunctionNames": ["color.lookup"]})
        self.assertEqual(body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"],
                         TOOL["function"]["parameters"])
        _, model, results, _, current = body["contents"]
        self.assertEqual(model["parts"][0]["thoughtSignature"], "YWJj")
        self.assertEqual(model["parts"][1]["functionCall"]["args"], {"color": "蓝"})
        self.assertNotIn("thoughtSignature", model["parts"][1])
        self.assertEqual(results["role"], "user")
        self.assertEqual([p["functionResponse"]["id"] for p in results["parts"]], ["a", "b"])
        self.assertEqual(results["parts"][1]["functionResponse"]["response"], {"result": "靛青"})
        self.assertEqual(current["parts"][0]["inlineData"]["data"], MEDIA)

    def test_generation_controls_and_explicit_summary(self):
        body = self.send(temperature=0, top_p=.6, max_completion_tokens=1024, stop="END",
                         response_format={"type": "json_schema", "json_schema": {"schema": {"type": "object"}}},
                         reasoning_effort="minimal", extra_body={"google": {"thinking_config": {"include_thoughts": False}}})
        self.assertEqual(body["generationConfig"], {"candidateCount": 1, "temperature": 0, "topP": .6,
            "maxOutputTokens": 1024, "stopSequences": ["END"], "responseMimeType": "application/json",
            "responseJsonSchema": {"type": "object"}, "thinkingConfig": {"thinkingLevel": "LOW", "includeThoughts": False}})
        for level in ("low", "medium", "high"):
            cfg = self.send(extra_body={"google": {"thinking_config": {"thinking_level": level}}})["generationConfig"]
            self.assertEqual(cfg["thinkingConfig"], {"includeThoughts": True, "thinkingLevel": level.upper()})

    def test_invalid_inputs_and_choices_stop_before_send(self):
        for data in ({"messages": []}, {"messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "https://example.org/image.png"}}]}]},
                    {"tools": [TOOL, TOOL]}, {"tool_choice": "required"},
                    {"tools": [TOOL], "tool_choice": {"type": "function", "function": {"name": "other"}}},
                    {"messages": [{"role": "tool", "tool_call_id": "unknown"}, USER]}, {"n": 2},
                    {"extra_body": {"google": {"contents": []}}},
                    {"reasoning_effort": "high", "extra_body": {"google": {"thinking_config": {"thinking_budget": 200}}}}):
            with self.subTest(case=list(data)), self.assertRaises(wire.GoogleVideoError) as exc:
                self.send(**data)
            self.assertEqual((exc.exception.status, exc.exception.code), (400, "google_video_request_invalid"))
        self.assertFalse(self.sent)

    def test_budget_includes_entire_encoded_body(self):
        self.send(tools=[TOOL])
        with patch.object(wire, "INLINE_REQUEST_BYTES", len(self.sent[0])):
            self.send(tools=[TOOL])
            with self.assertRaises(wire.GoogleVideoError) as exc:
                self.send(tools=[TOOL], messages=[dict(USER, content=USER["content"] + "多")])
            self.assertEqual((exc.exception.status, exc.exception.code), (413, "google_video_request_too_large"))
        self.assertEqual(len(self.sent), 2)
