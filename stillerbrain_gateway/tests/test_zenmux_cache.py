"""Cache boundaries live on the ZenMux wire, outside the saved ST turn."""
import copy
import json
import unittest
from dataclasses import replace

import httpx

from runtime.execution_profiles import ACTIVE_PROFILE, ARCHIVING_PROFILE
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, GatewayError
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tool_image_layout import TOOL_IMAGE_CARRIER_NAME
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl, TailControl
from stillerbrain_gateway.zenmux_cache import (is_zenmux_opus, mark_opus_history,
                                          mark_zenmux_history, reconcile_opus_usage)


ROUTE = GatewayRoute("test-astra", "https://zenmux.ai/api/v1/", "openai/gpt-6.3-astra", "test-key")
MARK = "prompt_cache_breakpoint"


def user(content, **extra):
    return {"role": "user", "content": content, **extra}


def marked(payload):
    return [i for i, msg in enumerate(payload["messages"])
            if isinstance(msg.get("content"), list)
            and any(MARK in part for part in msg["content"])]


class ZenMuxCacheTests(unittest.TestCase):
    def test_rolling_history_and_tool_continuation(self):
        history = []
        for i in range(5):
            history.extend([user("问题 " + str(i)), {"role": "assistant", "content": "回答"}])
        current = user("本轮")
        status = {"role": "system", "name": "orbis_host_data_v1", "content": "revision 1"}
        first = {"messages": history + [status, current]}
        reply = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "x", "arguments": "{}"}}]}
        result = {"role": "tool", "tool_call_id": "call_1", "content": "result"}
        continued = {"messages": [*first["messages"], reply, result]}
        later = {"messages": [*history, current, reply, result, dict(status, content="revision 2"), user("下一轮")]}
        original = copy.deepcopy([first, continued, later])
        a, b, c = [mark_zenmux_history(p, ROUTE) for p in (first, continued, later)]
        self.assertEqual([4, 6, 8], marked(a))
        self.assertEqual(a["messages"] + [reply, result], b["messages"])
        self.assertEqual([6, 8, 10], marked(c))
        self.assertEqual(a["messages"][6:9], c["messages"][6:9])
        self.assertEqual(a["messages"][-2:], [status, current])
        self.assertEqual([first, continued, later], original)
        self.assertIs(mark_zenmux_history(a, ROUTE), a)

    def test_only_text_endings_and_real_user_turns(self):
        image = {"type": "image_url", "image_url": {"url": "https://example.invalid/image.jpg"}}
        text = {"type": "text", "text": "  保留换行\n"}
        p = {"messages": [user([image, text]), user([text, image]), user(" "), user("now"),
                          user("synthetic", name=TOOL_IMAGE_CARRIER_NAME),
                          user("state", name="orbis_host_data_v1")]}
        out = mark_zenmux_history(p, ROUTE)
        self.assertEqual([0], marked(out))
        self.assertEqual([image, {**text, MARK: {"mode": "explicit"}}], out["messages"][0]["content"])
        self.assertEqual(p["messages"][1:], out["messages"][1:])
        self.assertNotIn(MARK, text)
        for messages in ([], [user("now")], [user([image]), user("now")]):
            p = {"messages": messages}
            self.assertIs(mark_zenmux_history(p, ROUTE), p)

    def test_explicit_client_policy_wins(self):
        for override in ({"prompt_cache_options": {}}, {"prompt_cache_options": {"mode": "explicit"}},
                         {"messages": [user("old"), user("now", **{MARK: {}})]},
                         {"messages": [{"role": "system", "content": [
                             {"type": "text", "text": "policy", MARK: {"mode": "explicit"}}]},
                                       user("old"), user("now")]}):
            p = {"messages": [user("old"), user("now")], **override}
            self.assertIs(mark_zenmux_history(p, ROUTE), p)

    def test_astra_preserves_client_cache_keys_and_tool_policies(self):
        for options in ({"prompt_cache_key": "session"}, {"cache_control": {"type": "ephemeral"}},
                        {"tools": [{"function": {"name": "x", MARK: {"mode": "explicit"}}}]},
                        {"messages": [user([{"type": "text", "text": "old",
                                             "cache_control": {"type": "ephemeral"}}]), user("now")]}):
            payload = {"messages": [user("old"), user("now")], **options}
            self.assertIs(mark_zenmux_history(payload, ROUTE), payload)

    def test_exact_route_only(self):
        p = {"messages": [user("old"), user("now")]}
        for route in (replace(ROUTE, api_mode="responses"), replace(ROUTE, managed=True),
                      replace(ROUTE, upstream_model="openai/gpt-6.3-astra-other"),
                      replace(ROUTE, upstream_base_url="https://zenmux.ai.example.invalid/api/v1"),
                      replace(ROUTE, upstream_base_url="https://api.openai.com/v1")):
            self.assertIs(mark_zenmux_history(p, route), p)

    def prepare(self, stream=False):
        sent = []
        def respond(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, content=b"data: [DONE]\n\n" if stream else b"{}")
        client = httpx.Client(transport=httpx.MockTransport(respond), trust_env=False)
        self.addCleanup(client.close)
        control = FakeControl()
        app = GatewayApplication(replace(config(), upstream_base_url=ROUTE.upstream_base_url,
                                         upstream_model=ROUTE.upstream_model), control=control, upstream=client)
        self.addCleanup(app.close_short_term)
        payload = {"model": app.config.public_model, "stream": stream,
                   "messages": [user("旧问题"), {"role": "assistant", "content": "旧回答"}, user("新问题")]}
        turn = app.prepare_turn(payload, {"X-ST-Thread-ID": "cache-test"})
        return app, turn, control, sent

    def test_wire_only_for_streaming_and_non_streaming(self):
        for stream in (True, False):
            app, turn, control, sent = self.prepare(stream)
            before = copy.deepcopy((turn.payload, control.calls))
            wire = app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session)
            with app.upstream_stream(turn.route, content=wire) as response:
                response.read()
            self.assertEqual(len(sent), 1)
            self.assertEqual(len(marked(sent[0])), 1)
            i, = marked(sent[0])
            self.assertEqual(sent[0]["messages"][i]["content"],
                             [{"type": "text", "text": "旧问题", MARK: {"mode": "explicit"}}])
            sent[0]["messages"][i]["content"] = "旧问题"
            self.assertEqual(sent[0], turn.payload)
            self.assertEqual(before, (turn.payload, control.calls))

    def test_auxiliary_and_other_origins(self):
        app, turn, _, _ = self.prepare()
        for opts in ({}, {"session": replace(turn.session, input_origin="scheduled_event")},
                     {"session": replace(turn.session, execution_profile=ACTIVE_PROFILE)},
                     {"session": replace(turn.session, execution_profile=ARCHIVING_PROFILE)}):
            self.assertNotIn(MARK.encode(), app.encode_upstream_payload(turn.payload, route=turn.route, **opts))

    def test_exact_body_limit_falls_back_and_still_rejects_oversize(self):
        app, turn, _, _ = self.prepare()
        turn.payload["messages"][-1]["content"] = "x" * 1200
        raw = app.encode_upstream_payload(turn.payload)
        self.assertGreater(len(app.encode_upstream_payload(turn.payload, session=turn.session)), len(raw))
        app.config = replace(app.config, max_request_body_bytes=len(raw))
        self.assertEqual(raw, app.encode_upstream_payload(turn.payload, session=turn.session))
        app.config = replace(app.config, max_request_body_bytes=len(raw)-1)
        with self.assertRaises(GatewayError) as err:
            app.encode_upstream_payload(turn.payload, session=turn.session)
        self.assertEqual(err.exception.status, 413)


OPUS = [replace(ROUTE, public_model="zenmux-claude-opus-" + v.replace(".", "-"),
                upstream_model="anthropic/claude-opus-" + v) for v in ("4.6", "5.5")]
SOL = replace(ROUTE, public_model="zenmux-gpt-5-6-sol", upstream_model="openai/gpt-5.6-sol")
HEADERS = {"X-ST-Thread-ID": "synthetic-cache"}


class ZenMuxRoutesTests(unittest.TestCase):
    def app(self, control=None):
        control = control or DataControl()
        app = GatewayApplication(replace(config(), context_layout="tail-context-v2",
                                         extra_routes=(*OPUS, SOL)), control=control, upstream=object())
        self.addCleanup(app.close_short_term)
        return app, control

    def body(self, route):
        return {"model": route.public_model, "messages": [
            {"role": "system", "content": "Stable policy."},
            {"role": "system", "name": "orbis_host_data_v1", "content": "old clock"},
            user("old question"), {"role": "assistant", "content": "answer"},
            {"role": "system", "name": "orbis_host_data_v1", "content": "new clock"},
            user("current question")]}

    def wire(self, app, turn):
        return json.loads(app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session))

    def test_only_exact_operator_alias_provider_pairs(self):
        for route in OPUS + [SOL]:
            for wrong in (replace(route, api_mode="responses"), replace(route, managed=True),
                          replace(route, public_model=route.public_model + "-other"),
                          replace(route, upstream_model=route.upstream_model + "-other"),
                          replace(route, upstream_base_url="https://zenmux.ai.example.invalid/api/v1")):
                self.assertFalse(is_zenmux_opus(wrong))
                p = self.body(route)
                self.assertIs(mark_zenmux_history(p, wrong), p)
        self.assertFalse(is_zenmux_opus(replace(OPUS[0], upstream_model=OPUS[1].upstream_model)))

    def test_sol_and_astra_share_markers_not_opus_layout(self):
        for route in [SOL, ROUTE]:
            p = self.body(route)
            self.assertEqual([2], marked(mark_zenmux_history(p, route)))
        app, _ = self.app()
        wire = self.wire(app, app.prepare_turn(self.body(SOL), HEADERS))
        self.assertNotIn("ST_HOST_DATA_V3", str(wire))
        self.assertEqual(1, len(marked(wire)))
        self.assertNotIn("cache_control", str(wire))

    def test_opus_stable_history_across_tool_and_human_turns(self):
        for route in OPUS:
            app, control = self.app()
            body = dict(self.body(route), tools=legacy.GatewayTests.bound_tools())
            original = copy.deepcopy(body)
            turn = app.prepare_turn(body, HEADERS)
            before = copy.deepcopy((turn.payload, turn.session.context_bundle, control.calls))
            wire = self.wire(app, turn)
            self.assertEqual(original, body)
            self.assertEqual(before, (turn.payload, turn.session.context_bundle, control.calls))
            self.assertIn(body["messages"][0], wire["messages"])
            self.assertEqual(wire["tools"], body["tools"])
            human = [m for m in wire["messages"] if m["role"] == "user"]
            self.assertEqual({"type": "ephemeral", "ttl": "1h"}, human[0]["content"][-1]["cache_control"])
            self.assertIn("old clock", str(human[0]))
            self.assertIn("new clock", str(human[1]))
            self.assertNotIn("cache_control", str(human[1]))
            self.assertEqual(1, str(wire).count("cache_control"))
            source = next(p["source_frame"] for path, p in control.calls if path.endswith("/prepare"))
            self.assertEqual(source["query_text"], "current question")
            self.assertNotIn("ST_HOST_DATA_V3", str(source))
            call = legacy.GatewayTests.native_call("test-call", "no execution")
            bindings = app.bind_response_tool_calls(turn, [call])
            app.finish_turn(turn, keep_for_tools=True, tool_call_ids=[call.tool_call_id], tool_call_bindings=bindings)
            pair = [{"role": "assistant", "content": None, "tool_calls": [legacy.GatewayTests.wire_call(call)]},
                    {"role": "tool", "tool_call_id": call.tool_call_id, "content": "result"}]
            follow = app.prepare_turn(dict(body, messages=body["messages"] + pair), HEADERS)
            self.assertTrue(follow.continuation)
            self.assertEqual(wire["messages"] + pair, self.wire(app, follow)["messages"])
            app.finish_turn(follow, keep_for_tools=False)
            later = body["messages"] + pair + [{"role": "assistant", "content": "done"}, user("next")]
            nxt = self.wire(app, app.prepare_turn(dict(body, messages=later), HEADERS))["messages"]
            end = wire["messages"].index(human[0]) + 1
            self.assertEqual(wire["messages"][:end], nxt[:end])

    def test_old_control_and_explicit_policy_keep_original_layout(self):
        for control, override in ((TailControl(), {}), (DataControl(), {"prompt_cache_options": {}})):
            app, _ = self.app(control)
            turn = app.prepare_turn({**self.body(OPUS[0]), **override}, HEADERS)
            wire = self.wire(app, turn)
            self.assertNotIn("ST_HOST_DATA_V3", str(wire))
            self.assertNotIn("cache_control", str(wire))
            self.assertEqual(1, sum(path.endswith("/prepare") for path, _ in control.calls))

    def test_existing_message_block_and_tool_policy_wins(self):
        policy = {"cache_control": {"type": "ephemeral", "ttl": "1h"}}
        for override in (policy, {"messages": [user("old"), user("now", **policy)]},
                         {"messages": [user("old"), user([dict(type="text", text="now", **policy)])]},
                         {"prompt_cache_options": {}}, {"tools": [policy]}, {"functions": [policy]},
                         {"tools": [{"function": policy}]}, {MARK: {}}):
            p = {**self.body(SOL), **override}
            self.assertIs(mark_opus_history(p), p)
            self.assertIs(mark_zenmux_history(p, SOL), p)

    def test_explicit_short_cache_keeps_caller_policy_for_both_opus_models(self):
        for route in OPUS:
            with self.subTest(model=route.public_model):
                policy = {"type": "ephemeral", "ttl": "5m"}
                payload = self.body(route)
                payload["messages"][2] = user([{"type": "text", "text": "old", "cache_control": policy.copy()}])
                self.assertIs(mark_opus_history(payload), payload)
                app, _ = self.app()
                wire = self.wire(app, app.prepare_turn(payload, HEADERS))
                self.assertEqual([policy], [part["cache_control"] for msg in wire["messages"]
                                            if isinstance(msg.get("content"), list) for part in msg["content"]
                                            if "cache_control" in part])

    def test_three_history_slots_skip_images_and_carriers(self):
        p = {"messages": [user(str(n)) for n in range(6)] + [user("tool", name=TOOL_IMAGE_CARRIER_NAME)]}
        wire = mark_opus_history(p)
        self.assertEqual([2, 3, 4], [i for i, m in enumerate(wire["messages"]) if "cache_control" in str(m)])
        for i in (2, 3, 4):
            self.assertEqual({"type": "ephemeral", "ttl": "1h"}, wire["messages"][i]["content"][-1]["cache_control"])
        self.assertNotIn("cache_control", str(p))
        image = user([{"type": "image_url", "image_url": {"url": "https://example.invalid/photo"}}])
        p = {"messages": [image, user("now")]}
        self.assertIs(mark_opus_history(p), p)

    def test_profile_origin_and_size_guard(self):
        app, _ = self.app()
        body = self.body(OPUS[0])
        body["messages"][2] = user("long " * 320)
        turn = app.prepare_turn(body, HEADERS)
        def encoded(session):
            return app.encode_upstream_payload(turn.payload, route=turn.route, session=session)
        raw = encoded(None)
        for change in ({"execution_profile": ACTIVE_PROFILE}, {"execution_profile": ARCHIVING_PROFILE},
                       {"input_origin": "consultation-wake"}):
            self.assertEqual(raw, encoded(replace(turn.session, **change)))
        self.assertGreater(len(encoded(turn.session)), len(raw))
        app.config = replace(app.config, max_request_body_bytes=len(raw))
        self.assertEqual(raw, encoded(turn.session))

    def test_only_unambiguous_opus_usage_is_reconciled_once(self):
        for read, write in ((6987, 82), (0, 6987)):
            u = {"prompt_tokens": 446, "completion_tokens": 4, "total_tokens": 450,
                 "prompt_tokens_details": {"cached_tokens": read, "cacheCreationInputTokens": write}}
            for route in OPUS:
                payload = {"usage": u}
                reconcile_opus_usage(payload, route)
                reconcile_opus_usage(payload, route)
                self.assertEqual(dict(u, prompt_tokens=446+read+write, total_tokens=450+read+write), payload["usage"])
                self.assertEqual(446, u["prompt_tokens"])
            for route, usage in ((SOL, u), (ROUTE, u), (OPUS[0], dict(u, total_tokens=8000)),
                                 (OPUS[0], dict(u, prompt_tokens_details={"cached_tokens": read})),
                                 (OPUS[0], dict(u, prompt_tokens=8000, total_tokens=8004))):
                p = {"usage": usage}
                reconcile_opus_usage(p, route)
                self.assertIs(p["usage"], usage)
