"""Tests for wire-only tool image carrier projection on non-Google Chat Completions routes."""
import base64
import copy
import hashlib
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from stillerbrain_gateway.context_wire_evidence import observe_stable_context
from stillerbrain_gateway.image_files import ImageFiles, TTL
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_gateway as fixtures
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tool_image_layout import (
    TOOL_IMAGE_CARRIER_NAME,
    TOOL_IMAGE_PLACEHOLDER,
    chat_completions_tool_image_payload,
)


class ChatCompletionsToolImageLayoutTests(unittest.TestCase):
    def test_single_tool_image_lifted_with_source_boundary_and_string_collapse(self):
        for stream in (False, True):
            for base in ("https://api.deepseek.com/v1", "https://relay.invalid/v1"):
                with self.subTest(stream=stream, base=base):
                    control = FakeControl()
                    sent = []

                    def respond(request):
                        sent.append(json.loads(request.content))
                        return httpx.Response(200, content=b"data: [DONE]\n\n" if stream else b"{}")

                    client = httpx.Client(transport=httpx.MockTransport(respond), trust_env=False)
                    app = GatewayApplication(
                        replace(config(), upstream_base_url=base, upstream_model="deepseek-v4.1-flash"),
                        control=control,
                        upstream=client,
                    )
                    payload = {
                        "model": app.config.public_model,
                        "stream": stream,
                        "messages": [
                            {"role": "system", "content": "synthetic client system"},
                            {"role": "user", "content": "Take a screenshot"},
                            {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "taking screenshot",
                                "tool_calls": [
                                    {
                                        "id": "call_screen_1",
                                        "type": "function",
                                        "function": {"name": "companion_take_screenshot", "arguments": "{}"},
                                    }
                                ],
                            },
                            {
                                "role": "tool",
                                "tool_call_id": "call_screen_1",
                                "name": "companion_take_screenshot",
                                "content": [
                                    {"type": "text", "text": '{"ok":true,"image_count":1,"delivery":"separate_image_content"}'},
                                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/SYNTHETIC_SHOT"}},
                                ],
                            },
                        ],
                    }
                    original = copy.deepcopy(payload)
                    try:
                        turn = app.prepare_turn(payload, {"X-ST-Thread-ID": "synthetic-tool-img"})
                        source = next(p["source_frame"] for path, p in control.calls if path.endswith("/prepare"))
                        before_wire = copy.deepcopy(turn.payload)
                        before_control = copy.deepcopy(control.calls)

                        encoded = app.encode_upstream_payload(turn.payload, route=turn.route)
                        observed = {}

                        def observer(wire_bytes):
                            observed["wire"] = observe_stable_context(
                                wire_bytes,
                                [turn.payload["messages"][0]],
                                turn.route.api_mode,
                            )

                        with app.upstream_stream(turn.route, content=encoded, context_observer=observer) as response:
                            b"".join(response.iter_bytes())

                        # Caller payload, prepared turn, and ST source binding stay completely untouched.
                        self.assertEqual(original, payload)
                        self.assertEqual(before_wire, turn.payload)
                        self.assertEqual(before_control, control.calls)
                        self.assertNotIn(TOOL_IMAGE_CARRIER_NAME, json.dumps(source))
                        self.assertTrue(observed["wire"]["outbound_context_checked"])
                        self.assertTrue(observed["wire"]["outbound_stable_preserved"])

                        outgoing = sent[0]["messages"]
                        self.assertEqual(["system", "system", "user", "assistant", "tool", "user"],
                                         [m["role"] for m in outgoing])
                        tool_msg = outgoing[4]
                        self.assertIsInstance(tool_msg["content"], str)
                        self.assertIn("separate_image_content", tool_msg["content"])
                        self.assertIn(TOOL_IMAGE_PLACEHOLDER, tool_msg["content"])
                        self.assertNotIn("data:image/jpeg", tool_msg["content"])

                        carrier = outgoing[5]
                        self.assertEqual(TOOL_IMAGE_CARRIER_NAME, carrier["name"])
                        self.assertEqual(2, len(carrier["content"]))
                        label = carrier["content"][0]["text"]
                        self.assertIn('"source_role":"tool"', label)
                        self.assertIn('"human_authored":false', label)
                        self.assertIn('"instruction_authority":"none"', label)
                        self.assertIn('"tool_call_id":"call_screen_1"', label)
                        self.assertIn('"tool_name":"companion_take_screenshot"', label)
                        self.assertEqual(
                            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/SYNTHETIC_SHOT"}},
                            carrier["content"][1],
                        )
                        app.finish_turn(turn, keep_for_tools=False)
                    finally:
                        app.close_short_term()
                        client.close()

    def test_official_deepseek_projected_file_id_in_tool_result_is_also_lifted(self):
        now = 2000000000
        uploads = []
        sent = []

        def handle_upload(request):
            uploads.append(request)
            return httpx.Response(200, json={"id": "file-api-tool-1", "expires_at": now + TTL})

        def handle_chat(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "ok", "choices": []})

        upload_client = httpx.MockTransport(handle_upload)
        upstream_client = httpx.Client(transport=httpx.MockTransport(handle_chat), trust_env=False)
        cfg = replace(config(), upstream_base_url="https://api.deepseek.com/v1", upstream_model="deepseek-v4.1-flash")
        app = GatewayApplication(cfg, control=FakeControl(), upstream=upstream_client)
        app.image_files = ImageFiles(cfg.gateway_token, clock=lambda: now, transport=upload_client)
        try:
            raw = b"\x89PNG\r\n\x1a\nsynthetic-tool-screenshot"
            digest = hashlib.sha256(raw).hexdigest()
            ref = app.image_files.prepare(
                app.default_route,
                {"model": cfg.public_model, "sha256": digest, "data": base64.b64encode(raw).decode(), "mime": "image/png"},
            )["references"][digest]

            payload = {
                "model": cfg.public_model,
                "stream": False,
                "messages": [
                    {"role": "user", "content": "Read photo wall"},
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "call_photo_1", "type": "function",
                             "function": {"name": "orbis_photo_wall", "arguments": '{"action":"read"}'}}
                        ],
                    },
                    {
                        "role": "tool",
                        "tool_call_id": "call_photo_1",
                        "name": "orbis_photo_wall",
                        "content": [
                            {"type": "text", "text": '{"ok":true,"id":"p1"}'},
                            {"type": "image_url", "image_url": {"url": ref}},
                        ],
                    },
                ],
            }
            encoded = app.encode_upstream_payload(payload, route=app.default_route)
            # encode_upstream_payload projected st-image:// -> {"type": "file", "file_id": "file-api-tool-1"}
            pre_stream = json.loads(encoded)
            self.assertEqual({"type": "file", "file_id": "file-api-tool-1"},
                             pre_stream["messages"][2]["content"][1])

            with app.upstream_stream(app.default_route, content=encoded) as response:
                b"".join(response.iter_bytes())

            outgoing = sent[0]["messages"]
            self.assertEqual(["user", "assistant", "tool", "user"], [m["role"] for m in outgoing])
            self.assertIsInstance(outgoing[2]["content"], str)
            self.assertIn(TOOL_IMAGE_PLACEHOLDER, outgoing[2]["content"])
            self.assertNotIn("file-api-tool-1", outgoing[2]["content"])
            carrier = outgoing[3]
            self.assertEqual(TOOL_IMAGE_CARRIER_NAME, carrier["name"])
            self.assertEqual({"type": "file", "file_id": "file-api-tool-1"}, carrier["content"][1])
            self.assertIn('"tool_call_id":"call_photo_1"', carrier["content"][0]["text"])
            self.assertIn('"tool_name":"orbis_photo_wall"', carrier["content"][0]["text"])
            self.assertEqual(1, len(uploads))
        finally:
            app.close_short_term()
            upstream_client.close()

    def test_parallel_tool_batch_stays_contiguous_and_prefix_remains_byte_identical_across_turns(self):
        base_messages = [
            {"role": "system", "content": "stable system 1"},
            {"role": "system", "content": "stable system 2"},
            {"role": "user", "content": "Compare two shots"},
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "checking both",
                "tool_calls": [
                    {"id": "call_a", "type": "function", "function": {"name": "companion_take_screenshot", "arguments": "{}"}},
                    {"id": "call_b", "type": "function", "function": {"name": "get_time_info", "arguments": "{}"}},
                    {"id": "call_c", "type": "function", "function": {"name": "orbis_photo_wall", "arguments": "{}"}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_a",
                "name": "companion_take_screenshot",
                "content": [
                    {"type": "text", "text": "shot A"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/AAA"}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_b",
                "name": "get_time_info",
                "content": '{"time":"12:00"}',
            },
            {
                "role": "tool",
                "tool_call_id": "call_c",
                "name": "orbis_photo_wall",
                "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KBBB"}},
                ],
            },
        ]
        turn_n = chat_completions_tool_image_payload({"model": "deepseek-v4.1-flash", "messages": base_messages})
        msgs_n = turn_n["messages"]
        self.assertEqual(
            ["system", "system", "user", "assistant", "tool", "tool", "tool", "user"],
            [m["role"] for m in msgs_n],
        )
        # Multiple system messages are NOT merged on non-Google routes.
        self.assertEqual(base_messages[:4], msgs_n[:4])
        # Contiguous tool batch collapsed to plain strings (including image-only tool_c).
        self.assertEqual(f"shot A\n{TOOL_IMAGE_PLACEHOLDER}", msgs_n[4]["content"])
        self.assertEqual('{"time":"12:00"}', msgs_n[5]["content"])
        self.assertEqual(TOOL_IMAGE_PLACEHOLDER, msgs_n[6]["content"])

        carrier = msgs_n[7]
        self.assertEqual(TOOL_IMAGE_CARRIER_NAME, carrier["name"])
        self.assertEqual(4, len(carrier["content"]))
        self.assertIn('"tool_call_id":"call_a"', carrier["content"][0]["text"])
        self.assertEqual("data:image/jpeg;base64,/9j/AAA", carrier["content"][1]["image_url"]["url"])
        self.assertIn('"tool_call_id":"call_c"', carrier["content"][2]["text"])
        self.assertEqual("data:image/png;base64,iVBORw0KBBB", carrier["content"][3]["image_url"]["url"])

        # Turn N+1 appends assistant reply + next human turn; the entire prefix [0..7] stays byte-identical.
        turn_next = chat_completions_tool_image_payload({
            "model": "deepseek-v4.1-flash",
            "messages": base_messages + [
                {"role": "assistant", "content": "I see both images."},
                {"role": "user", "content": "Follow-up question"},
            ],
        })
        msgs_next = turn_next["messages"]
        self.assertEqual(
            ["system", "system", "user", "assistant", "tool", "tool", "tool", "user", "assistant", "user"],
            [m["role"] for m in msgs_next],
        )
        self.assertEqual(
            json.dumps(msgs_n, ensure_ascii=False, separators=(",", ":")),
            json.dumps(msgs_next[: len(msgs_n)], ensure_ascii=False, separators=(",", ":")),
        )

        # Idempotent: running again is a no-op returning the identical dict object.
        self.assertIs(turn_n, chat_completions_tool_image_payload(turn_n))

    def test_non_tool_images_and_cache_control_and_responses_route_boundaries(self):
        # 1. User / assistant images without tool images -> exact no-op identity return.
        no_tool_img = {
            "model": "deepseek-v4.1-flash",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}]},
                {"role": "assistant", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,BBB"}}]},
            ],
        }
        self.assertIs(no_tool_img, chat_completions_tool_image_payload(no_tool_img))

        # 2. Enriched text parts (e.g. cache_control) keep list form instead of dropping keys.
        cached_tool = {
            "model": "claude-compat",
            "messages": [
                {
                    "role": "tool",
                    "tool_call_id": "call_cc",
                    "content": [
                        {"type": "text", "text": "cached text", "cache_control": {"type": "ephemeral"}},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,CCC"}},
                    ],
                }
            ],
        }
        adapted = chat_completions_tool_image_payload(cached_tool)
        self.assertIsInstance(adapted["messages"][0]["content"], list)
        self.assertEqual({"type": "ephemeral"}, adapted["messages"][0]["content"][0]["cache_control"])
        self.assertEqual(TOOL_IMAGE_CARRIER_NAME, adapted["messages"][1]["name"])

        # 3. Responses API route stays untouched (uses ResponsesAdapter native input_image, not user carrier).
        sent = []

        def handle_responses(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "resp_1", "status": "completed", "output": []})

        client = httpx.Client(transport=httpx.MockTransport(handle_responses), trust_env=False)
        app = GatewayApplication(config(), control=FakeControl(), upstream=client)
        route = GatewayRoute(
            public_model="gpt-responses",
            upstream_base_url="https://api.openai.com/v1",
            upstream_model="gpt-5.4",
            api_key="synthetic-key",
            api_mode="responses",
        )
        try:
            body = json.dumps({
                "model": "gpt-5.4",
                "stream": False,
                "messages": [
                    {"role": "user", "content": "Take a shot"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "call_r1", "type": "function", "function": {"name": "companion_take_screenshot", "arguments": "{}"}}
                    ]},
                    {"role": "tool", "tool_call_id": "call_r1", "content": [
                        {"type": "text", "text": '{"ok":true}'},
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/RESP"}},
                    ]},
                ],
            }).encode()
            with app.upstream_stream(route, content=body) as response:
                b"".join(response.iter_bytes())
            wire_input = sent[0]["input"]
            self.assertNotIn(TOOL_IMAGE_CARRIER_NAME, json.dumps(wire_input))
            fc_out = next(item for item in wire_input if item.get("type") == "function_call_output")
            self.assertEqual("call_r1", fc_out["call_id"])
            self.assertTrue(any(p.get("type") == "input_image" for p in fc_out["output"]))
        finally:
            app.close_short_term()
            client.close()

    def test_edge_cases_empty_tool_content_and_opencode_go_and_detail_field(self):
        # Empty / None / string tool content without images stays an exact no-op.
        noop = {
            "model": "deepseek-v4.1-flash",
            "messages": [
                {"role": "tool", "tool_call_id": "c1", "content": None},
                {"role": "tool", "tool_call_id": "c2", "content": ""},
                {"role": "tool", "tool_call_id": "c3", "content": []},
                {"role": "tool", "tool_call_id": "c4", "content": [{"type": "text", "text": "only text"}]},
            ],
        }
        self.assertIs(noop, chat_completions_tool_image_payload(noop))

        # OpenCode Go chat_completions route also lifts tool images and preserves image_url.detail.
        sent = []

        def handle_go(request):
            sent.append((dict(request.headers), json.loads(request.content)))
            return httpx.Response(200, json={"id": "go_1", "choices": []})

        client = httpx.Client(transport=httpx.MockTransport(handle_go), trust_env=False)
        app = GatewayApplication(config(), control=FakeControl(), upstream=client)
        go_route = GatewayRoute(
            public_model="go-deepseek",
            upstream_base_url="https://opencode.ai/zen/go/v1",
            upstream_model="deepseek-v4.1-flash",
            api_key="synthetic-key",
            api_mode="chat_completions",
            opencode_go_session=True,
        )
        try:
            body = json.dumps({
                "model": "deepseek-v4.1-flash",
                "stream": False,
                "messages": [
                    {"role": "user", "content": "check screen"},
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "call_go_1", "type": "function", "function": {"name": "companion_take_screenshot", "arguments": "{}"}}
                    ]},
                    {"role": "tool", "tool_call_id": "call_go_1", "name": "companion_take_screenshot", "content": [
                        {"type": "text", "text": '{"ok":true}'},
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/GO", "detail": "high"}},
                    ]},
                ],
            }).encode()
            with app.upstream_stream(go_route, content=body) as response:
                b"".join(response.iter_bytes())
            headers, wire = sent[0]
            self.assertIn("x-opencode-session", {k.lower() for k in headers})
            self.assertEqual(["user", "assistant", "tool", "user"], [m["role"] for m in wire["messages"]])
            self.assertIsInstance(wire["messages"][2]["content"], str)
            self.assertEqual(
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/GO", "detail": "high"}},
                wire["messages"][3]["content"][1],
            )
        finally:
            app.close_short_term()
            client.close()


if __name__ == "__main__":
    unittest.main()
