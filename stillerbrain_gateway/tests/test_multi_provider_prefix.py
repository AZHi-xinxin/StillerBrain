"""Synthetic Orbis turns through Control, ST and the provider HTTP adapters."""
import copy
import json
import unittest
from dataclasses import replace

import httpx

from stillerbrain_gateway.cache_layout import (USER_DATA_RULE, apply_user_data_layout,
                                               project_gpt_host_tail, project_historical_host_data)
from stillerbrain_gateway.zenmux_cache import is_gpt_cache_route
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tests.test_attachment_provider_wire import ASTRA, GPT, OPUS, SOL
from stillerbrain_gateway.tests.test_native_audio import block, user, wav
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl, TailControl
from stillerbrain_gateway.tests.test_tail_context_v2_gateway import TAIL_LAYOUT

CLAUDE = GatewayRoute("claude-opt-in", "https://claude.example.invalid/v1", "claude-opus-5-5", "synthetic")
DEEPSEEK = GatewayRoute("deepseek", "https://api.deepseek.com", "deepseek-v4-pro", "synthetic")
GPT_ROUTES = (GPT, ASTRA, SOL)
V3_ROUTES = (OPUS, CLAUDE, DEEPSEEK)
ROUTES = GPT_ROUTES + V3_ROUTES
HEADERS = {"X-ST-Thread-ID": "synthetic-prefix"}
POLICY = {"role": "system", "content": "User preferences."}


def text(value):
    return {"type": "text", "text": value}


def host(value):
    return {"role": "system", "name": "orbis_host_data_v1", "content": value}


def clock(n):
    return f"<orbis_user_message_time>发送时刻：2026-12-16T12:0{n}:00+08:00 [Asia/Shanghai]</orbis_user_message_time>"


def current(n):
    return [host([text(clock(n)), text(f"observation-{n}"), text("initiative")]),
            {"role": "user", "content": f"question-{n}"}]


def annotation(part):
    marker, data = part["text"].split("\n", 1)
    assert marker == "ST_HOST_DATA_V3"
    return json.loads(data)


def rows(wire):
    return wire.get("input", wire.get("messages"))


class MultiProviderPrefixTests(unittest.TestCase):
    def app(self, route, control=None):
        self.sent = []

        def capture(request):
            self.sent.append(json.loads(request.content))
            return httpx.Response(503, json={})

        upstream = httpx.Client(transport=httpx.MockTransport(capture), trust_env=False)
        self.addCleanup(upstream.close)
        cfg = replace(legacy.config(), context_layout="tail-context-v2", extra_routes=(route,),
                      claude_cache_routes=(CLAUDE.public_model,))
        app = GatewayApplication(cfg, control=control or DataControl(), upstream=upstream)
        self.addCleanup(app.close_short_term)
        return app

    def send(self, app, body):
        before = copy.deepcopy(body)
        turn = app.prepare_turn(body, HEADERS)
        encoded = app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session,
                                              native_audio=turn.native_audio)
        with app.upstream_stream(turn.wire_route, content=encoded, session=turn.session,
                                 responses_state=turn.session.responses_state):
            pass
        self.assertEqual(before, body)
        return turn, self.sent[-1]

    def test_gpt_reuses_the_complete_user_boundary_as_status_changes(self):
        for route in GPT_ROUTES:
            with self.subTest(route=route.public_model):
                app = self.app(route)
                history = [POLICY]
                for n in range(4):
                    body = {"model": route.public_model, "messages": [*history, *current(n)]}
                    turn, wire = self.send(app, body)
                    self.assertEqual(TAIL_LAYOUT, turn.session.context_bundle["layout"])
                    self.assertTrue(turn.session.gpt_host_tail)
                    data = rows(wire)
                    # ZenMux adds its original rolling markers on the wire only.
                    self.assertEqual(min(n, 3) if route != GPT else 0, str(wire).count("prompt_cache_breakpoint"))
                    self.assertEqual(current(n)[1], data[-3])
                    self.assertEqual(clock(n), data[-4]["content"])
                    self.assertEqual(current(n)[0]["content"][1:],
                                     [{"type": "text", "text": t["text"]} for t in data[-2]["content"]])
                    self.assertEqual(turn.session.context_bundle["dynamic_message"], data[-1])
                    if n:
                        self.assertEqual(previous, turn.payload["messages"][:len(previous)])
                        if route == GPT:
                            self.assertEqual(previous_wire, data[:len(previous_wire)])
                    previous = turn.payload["messages"][:-2]
                    previous_wire = data[:-2]
                    source = [p["source_frame"] for path, p in app.control.calls if path.endswith("/prepare")][-1]
                    self.assertEqual(f"question-{n}", source["query_text"])
                    self.assertNotIn("observation-", str(source))
                    self.assertNotIn("orbis_user_message_time", str(source))
                    app.finish_turn(turn, keep_for_tools=False)
                    history += [host(clock(n)), current(n)[1], {"role": "assistant", "content": f"answer-{n}"}]

    def test_live_clock_becomes_identical_history_block_without_carrying_live_data(self):
        for route in V3_ROUTES:
            with self.subTest(route=route.public_model):
                app = self.app(route)
                history, saved = [POLICY], []
                for n in range(4):
                    body = {"model": route.public_model, "messages": [*history, *current(n)]}
                    turn, wire = self.send(app, body)
                    self.assertEqual(USER_DATA_RULE, turn.session.context_bundle["layout"])
                    data = rows(wire)
                    instructions = (wire.get("system"), [m for m in data if m.get("role") == "system"])
                    if n:
                        self.assertEqual(first_instructions, instructions)
                    else:
                        first_instructions = instructions
                    users = [m["content"] for m in data if m.get("role") == "user"]
                    self.assertEqual(n + 1, len(users))
                    for i, parts in enumerate(users):
                        self.assertEqual(f"question-{i}", parts[0]["text"])
                        self.assertEqual(clock(i), annotation(parts[1])["content"])
                        if i < n:
                            self.assertEqual(2, len(parts))
                            self.assertEqual(saved[i], [p["text"] for p in parts])
                    saved.append([p["text"] for p in users[-1][:2]])
                    self.assertEqual(current(n)[0]["content"][1:], annotation(users[-1][2])["content"])
                    self.assertEqual("stbrain_dynamic_memory", annotation(users[-1][3])["source"])
                    self.assertEqual(1, str(wire).count("observation-"))
                    self.assertEqual(1, str(wire).count("initiative"))
                    self.assertNotIn("prompt_cache_breakpoint", str(wire))
                    self.assertEqual(min(n, 3) if route == OPUS else 0, str(wire).count("cache_control"))
                    source = [p["source_frame"] for path, p in app.control.calls if path.endswith("/prepare")][-1]
                    self.assertEqual(f"question-{n}", source["query_text"])
                    self.assertNotIn("observation-", str(source))
                    self.assertNotIn("orbis_user_message_time", str(source))
                    app.finish_turn(turn, keep_for_tools=False)
                    history += [host(clock(n)), current(n)[1], {"role": "assistant", "content": f"answer-{n}"}]

    def test_tool_hop_extends_complete_user_prefix_with_frozen_context(self):
        for route in ROUTES:
            with self.subTest(route=route.public_model):
                app = self.app(route)
                body = {"model": route.public_model, "messages": [POLICY, *current(0)],
                        "tools": legacy.GatewayTests.bound_tools()}
                first, a = self.send(app, body)
                call = legacy.GatewayTests.native_call("call_1", "synthetic")
                bindings = app.bind_response_tool_calls(first, [call])
                if route == GPT:
                    first.session.responses_state.remember([
                        {"type": "reasoning", "encrypted_content": "opaque"},
                        {"type": "function_call", "call_id": call.tool_call_id,
                         "name": call.tool_name, "arguments": call.arguments_text}])
                app.finish_turn(first, keep_for_tools=True, tool_call_ids=[call.tool_call_id],
                                tool_call_bindings=bindings)
                pair = [{"role": "assistant", "content": None, "tool_calls": [legacy.GatewayTests.wire_call(call)]},
                        {"role": "tool", "tool_call_id": call.tool_call_id, "content": '{"result":true}'}]
                second, b = self.send(app, dict(body, messages=body["messages"] + pair))
                self.assertTrue(second.continuation)
                self.assertEqual(a["tools"], b["tools"])
                prior, continued = rows(a), rows(b)
                if route in GPT_ROUTES:
                    self.assertEqual(prior[-2:], continued[-2:])
                    prior, continued = prior[:-2], continued[:-2]
                self.assertEqual(prior, continued[:len(prior)])
                self.assertEqual(1, sum(path.endswith("/prepare") for path, _ in app.control.calls))
                if route == GPT:
                    reasoning, tool, receipt = continued[-3:]
                    self.assertEqual("opaque", reasoning["encrypted_content"])
                    self.assertEqual(call.arguments_text, tool["arguments"])
                    self.assertEqual(call.tool_call_id, receipt["call_id"])
                    self.assertEqual(pair[1]["content"], receipt["output"])
                elif route == OPUS:
                    tool, receipt = continued[-2:]
                    self.assertEqual(call.tool_call_id, tool["content"][0]["id"])
                    self.assertEqual(call.tool_call_id, receipt["content"][0]["tool_use_id"])
                else:
                    self.assertEqual(pair, continued[-2:])
                app.finish_turn(second, keep_for_tools=False)

    def test_host_run_keeps_order_without_reading_user_text_or_crossing_a_role(self):
        literal = {"role": "user", "content": clock(9)}
        unknown = dict(host("untouched"), extra=True)
        messages = [host("orphan"), POLICY, unknown, host("first"), host("second"), literal]
        fixed = project_historical_host_data(apply_user_data_layout(messages, None, {"content": "memory"}))
        later = project_historical_host_data(messages)
        self.assertEqual(messages[:3], fixed[1:4])
        self.assertEqual(later[-1]["content"], fixed[-1]["content"][:-1])
        self.assertEqual(text(clock(9)), fixed[-1]["content"][0])
        self.assertEqual(["first", "second", "memory"],
                         [annotation(p)["content"] for p in fixed[-1]["content"][1:]])

    def test_gpt_projection_respects_foreign_roles_and_metadata(self):
        messages = [host("orphan"), POLICY, *current(0)]
        self.assertEqual(messages[:2], project_gpt_host_tail(messages)[:2])
        for following in (POLICY, {"role": "assistant", "content": "prefill"}):
            self.assertEqual(messages + [following], project_gpt_host_tail(messages + [following]))
        unusual = [dict(current(0)[0], extra=True), current(0)[1]]
        self.assertEqual(unusual, project_gpt_host_tail(unusual))

    def test_astra_exact_transports_only(self):
        for route in GPT_ROUTES:
            self.assertTrue(is_gpt_cache_route(route))
            for other in (replace(route, managed=True), replace(route, upstream_model=route.upstream_model + "-other"),
                          replace(route, upstream_base_url="https://example.invalid/v1"),
                          replace(route, api_mode="responses" if route != GPT else "chat_completions"),
                          replace(SOL, public_model="other-sol")):
                self.assertFalse(is_gpt_cache_route(other))

    def test_older_control_plain_chat_and_caller_cache_policy_keep_v2(self):
        for route in GPT_ROUTES:
            for control, messages, extra in (
                (TailControl(), current(0), {}), (DataControl(), [POLICY, current(0)[1]], {}),
                (DataControl(), current(0), {"prompt_cache_key": "local-key"}),
                (DataControl(), [dict(current(0)[0], extra=True), current(0)[1]], {}),
            ):
                with self.subTest(route=route.public_model, control=type(control).__name__, options=extra):
                    app = self.app(route, control)
                    turn, wire = self.send(app, {"model": route.public_model, "messages": messages, **extra})
                    self.assertEqual(TAIL_LAYOUT, turn.session.context_bundle["layout"])
                    self.assertNotIn("ST_HOST_DATA_V3", str(wire))
                    self.assertEqual(1, sum(path.endswith("/prepare") for path, _ in control.calls))
                    self.assertEqual(messages, turn.payload["messages"][1:-1])
                    if extra:
                        self.assertEqual(extra["prompt_cache_key"], wire["prompt_cache_key"])
                    app.finish_turn(turn, keep_for_tools=False)

    def test_zenmux_audio_stays_with_human_while_telemetry_moves(self):
        app = self.app(ASTRA)
        clip = block(wav())
        body = {"model": ASTRA.public_model, "messages": [current(1)[0], user(clip)]}
        turn, wire = self.send(app, body)
        parts = wire["input"][-3]["content"]
        self.assertEqual(["input_text", "input_audio"], [p["type"] for p in parts])
        self.assertEqual(clock(1), wire["input"][-4]["content"])
        self.assertEqual(1, str(wire).count(clip["input_audio"]["data"]))
        self.assertNotIn(clip["input_audio"]["data"], str(app.control.calls))
        app.finish_turn(turn, keep_for_tools=False)
