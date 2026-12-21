"""Compare Google Carbon wire messages using only synthetic data and MockTransport."""
import copy
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from stillerbrain_gateway.cache_layout import (
    CARBON_CONTEXT_LAYOUT_CONTRACT, CARBON_RULE, USER_DATA_RULE, apply_carbon_layout,
)
from stillerbrain_gateway.server import GatewayError, _digest
from stillerbrain_gateway.short_term_wire import handover_message
from stillerbrain_gateway.tests import test_cache_layout as authenticated
from stillerbrain_gateway.tests import test_google_user_data_layout as google
from stillerbrain_gateway.tests import test_native_audio as audio
from stillerbrain_gateway.tests.test_attachment_projection import FRAME, IMAGE, SUB, SUBTITLE
from stillerbrain_gateway.tests.test_google_user_data_layout import HEADERS, host, legacy, request_body

ROUTE = google.GatewayRoute("synthetic-google-route", google.GOOGLE_BASE, "gemini-4-carbon",
                           "synthetic-not-a-real-key", api_mode="chat_completions")
CLOCK = "<orbis_user_message_time>12:34</orbis_user_message_time>"
NAME = "st_provider_host_data_v1"


class CarbonControl(google.DataControl):
    def post(self, path, payload):
        result = super().post(path, payload)
        if path.endswith("/wakes"):
            result["context_layout_capabilities"].append(CARBON_CONTEXT_LAYOUT_CONTRACT)
        if path.endswith("/prepare") and payload.get("context_layout_offer") == CARBON_RULE:
            result["context_bundle"]["contract"] = CARBON_CONTEXT_LAYOUT_CONTRACT
            result["context_hash"] = _digest(result["context_bundle"])
            result["short_term_policy"] = {"contract": "st-short-term-policy/1", "enabled": True}
        return result


class CarbonLayoutTests(unittest.TestCase):
    make_app = google.GoogleUserDataLayoutTests.make_app

    def wire(self, app, turn, sent):
        before = copy.deepcopy(turn.payload)
        content = app.encode_upstream_payload(turn.payload, route=turn.route, session=turn.session,
                                              native_audio=turn.native_audio)
        with app.upstream_stream(turn.route, content=content):
            pass
        self.assertEqual(before, turn.payload)
        return json.loads(sent[-1])

    def test_late_notice_preserves_every_prior_step_and_complete_parallel_calls(self):
        for stream in (False, True):
            for notify_at in (None, 1, 3):
                with self.subTest(stream=stream, notify_at=notify_at):
                    app, control, sent = self.make_app(CarbonControl(), ROUTE)
                    body = request_body(stream)
                    body["tools"] = legacy.GatewayTests.bound_tools()
                    prior = None
                    for step, count in enumerate((0, 3, 2, 3, 1)):
                        if step:
                            calls = [legacy.GatewayTests.native_call(f"call-{step}-{i}", "synthetic")
                                     for i in range(count)]
                            bindings = app.bind_response_tool_calls(turn, calls)
                            app.finish_turn(turn, keep_for_tools=True, tool_call_ids=[c.tool_call_id for c in calls],
                                            tool_call_bindings=bindings)
                            if step == notify_at:
                                body["messages"].append(host("late-usage-notice"))
                            body["messages"].append({"role": "assistant", "content": None,
                                                     "tool_calls": [legacy.GatewayTests.wire_call(c) for c in calls]})
                            body["messages"].extend({"role": "tool", "tool_call_id": c.tool_call_id,
                                                     "content": '{"exitCode":0}'} for c in calls)
                        before = copy.deepcopy(body)
                        turn = app.prepare_turn(body, HEADERS)
                        self.assertEqual(CARBON_RULE, turn.session.context_bundle["layout"])
                        wire = self.wire(app, turn, sent)
                        self.assertEqual(before, body)
                        self.assertEqual(bool(step), turn.continuation)
                        if prior:
                            self.assertEqual(prior["messages"], wire["messages"][:len(prior["messages"])])
                            self.assertEqual(prior["tools"], wire["tools"])
                            batch = [m for m in wire["messages"][len(prior["messages"]):] if m.get("name") != NAME]
                            self.assertEqual(body["messages"][-count-1:], batch)
                            i = wire["messages"].index(batch[0])
                            self.assertEqual(batch, wire["messages"][i:i+len(batch)])
                        self.assertEqual(int(notify_at is not None and step >= notify_at),
                                         json.dumps(wire["messages"]).count("late-usage-notice"))
                        self.assertNotIn("late-usage-notice", str(control.calls))
                        prior = wire

    def test_persisted_clock_and_user_stay_identical_when_live_data_expires(self):
        for clock in (False, True):
            with self.subTest(clock=clock):
                app, control, sent = self.make_app(CarbonControl(), ROUTE)
                live = [{"type": "text", "text": "old-observation"}]
                if clock:
                    live.insert(0, {"type": "text", "text": CLOCK})
                body = request_body(current_host=live)
                human = body["messages"][-1]
                first = app.prepare_turn(body, HEADERS)
                old = self.wire(app, first, sent)["messages"]
                source = next(p["source_frame"] for path, p in control.calls if path.endswith("/prepare"))
                self.assertEqual(human["content"], source["query_text"])
                self.assertNotIn("old-observation", str(source["capture_items"]))
                self.assertEqual(NAME, old[-1]["name"])
                self.assertIn("old-observation", str(old[-1]))
                self.assertIn("synthetic recall", str(old[-1]))
                for part in old[-1]["content"]:
                    frame = json.loads(part["text"].split("\n", 1)[1])
                    self.assertIs(frame["human_authored"], False)
                    self.assertEqual("none", frame["instruction_authority"])
                app.finish_turn(first, keep_for_tools=False)
                body["messages"][-2:-1] = [host(CLOCK)] if clock else []
                body["messages"].extend([{"role": "assistant", "content": "reply"}, host("fresh-observation"),
                                         {"role": "user", "content": "next human"}])
                current = self.wire(app, app.prepare_turn(body, HEADERS), sent)["messages"]
                self.assertEqual(old[:-1], current[:len(old)-1])
                self.assertNotIn("old-observation", str(current))
                self.assertEqual(int(clock), str(current).count(CLOCK))
                self.assertEqual(1, str(current).count("synthetic recall"))
                self.assertEqual(1, str(current).count("fresh-observation"))

    def test_mixed_host_parts_keep_the_same_clock_and_attachments_across_turns(self):
        def parts(*texts):
            return [{"type": "text", "text": t} for t in texts]

        for old, saved in (
            (parts(CLOCK, "live", SUB), parts(CLOCK, SUB)),
            (parts(SUB, "live", CLOCK, FRAME), parts(CLOCK, SUB, FRAME)),
            (parts("live", SUB), SUB),
            (parts("live", CLOCK), CLOCK),
        ):
            with self.subTest(count=len(old), clock=CLOCK in str(old)):
                app, control, sent = self.make_app(CarbonControl(), ROUTE)
                body = request_body(current_host=old)
                body["messages"][-1]["content"] = [*parts("look"), IMAGE]
                before = copy.deepcopy(body)
                first = app.prepare_turn(body, HEADERS)
                a = self.wire(app, first, sent)["messages"]
                self.assertEqual(before, body)
                self.assertIn(IMAGE, a[-2]["content"])
                self.assertNotIn("live", str(a[-2]))
                self.assertIn("live", str(a[-1]))
                if SUB in [p["text"] for p in old]:
                    self.assertEqual(1, str(a).count(SUBTITLE))
                    self.assertNotIn(SUBTITLE, str(control.calls))
                app.finish_turn(first, keep_for_tools=False)
                body["messages"][-2] = host(saved)
                body["messages"] += [{"role": "assistant", "content": "ok"}, host("fresh"),
                                     {"role": "user", "content": "next"}]
                b = self.wire(app, app.prepare_turn(body, HEADERS), sent)["messages"]
                self.assertEqual(a[:-1], b[:len(a)-1])
                self.assertNotIn("live", str(b))
                self.assertEqual(1, str(b).count("fresh"))

    def test_clock_markers_in_human_and_tool_text_remain_literal(self):
        current = [{"role": "user", "content": CLOCK},
                   {"role": "assistant", "tool_calls": [{"id": "a"}]},
                   {"role": "tool", "tool_call_id": "a", "content": CLOCK}]
        self.assertEqual(current, apply_carbon_layout(current, None)[1:])

    def test_compatibility_and_explicit_client_policy(self):
        for route, control, explicit in (
                (ROUTE, google.DataControl(), False),
                (ROUTE, CarbonControl(), True),
                (replace(ROUTE, upstream_model="gemini-4-argon"), CarbonControl(), False)):
            app, control, sent = self.make_app(control, route)
            body = request_body()
            if explicit:
                body["prompt_cache_key"] = "my-policy"
            turn = app.prepare_turn(body, HEADERS)
            self.assertEqual(USER_DATA_RULE, turn.session.context_bundle["layout"])
            self.assertNotIn(NAME, str(self.wire(app, turn, sent)))
        for route, messages in (
                (replace(ROUTE, upstream_base_url="https://proxy.invalid/v1"), request_body()["messages"]),
                (ROUTE, [{"role": "system", "content": "only"}])):
            app, control, sent = self.make_app(CarbonControl(), route)
            turn = app.prepare_turn({**request_body(), "messages": messages}, HEADERS)
            self.assertNotEqual(CARBON_RULE, turn.session.context_bundle["layout"])
            self.assertNotIn(NAME, str(self.wire(app, turn, sent)))

    def test_wrong_layout_with_updated_hash_is_rejected_before_confirm(self):
        class Mismatched(CarbonControl):
            def post(self, path, payload):
                result = super().post(path, payload)
                if path.endswith("/prepare"):
                    result["context_bundle"]["layout"] = dict(USER_DATA_RULE)
                    result["context_hash"] = _digest(result["context_bundle"])
                return result
        app, control, sent = self.make_app(Mismatched(), ROUTE)
        with self.assertRaises(GatewayError):
            app.prepare_turn(request_body(), HEADERS)
        self.assertFalse(sent)
        self.assertFalse(any(path.endswith("/confirm") for path, _ in control.calls))

    def test_advertised_v4_requires_a_bound_bundle(self):
        class Omitted(CarbonControl):
            def post(self, path, payload):
                result = super().post(path, payload)
                if path.endswith("/prepare"):
                    del result["context_bundle"]
                    result["context_hash"] = _digest(result["message"])
                return result
        app, control, sent = self.make_app(Omitted(), ROUTE)
        with self.assertRaises(GatewayError):
            app.prepare_turn(request_body(), HEADERS)
        self.assertFalse(sent)
        self.assertFalse(any(path.endswith("/confirm") for path, _ in control.calls))

    def test_reminders_never_split_grouped_or_split_tool_batches_or_enter_system(self):
        def batch(*ids):
            return [{"role": "assistant", "tool_calls": [{"id": i} for i in ids]},
                    *({"role": "tool", "tool_call_id": i, "content": "ok"} for i in ids)]

        human = {"role": "user", "content": "before"}
        first = [human, *batch("a")]
        group = batch("b", "c")
        history = [*first, host("before-batch"), group[0], host("inside-call"),
                   group[1], host("inside-results"), group[2], *batch("d")]
        for tail in ([], [{"role": "assistant", "content": "done"}, {"role": "user", "content": "after"}]):
            out = apply_carbon_layout(history + tail, None)
            self.assertEqual(first, out[1:4])
            self.assertIn("before-batch", str(out[4]))
            self.assertEqual(group, out[5:8])
            self.assertIn("inside-call", str(out[8]))
            self.assertIn("inside-results", str(out[8]))
            self.assertEqual(batch("d"), out[9:11])
            self.assertEqual(1, sum(m["role"] == "system" for m in out))
        split = apply_carbon_layout([*first, host("before-batch"), *batch("b"), *batch("c")], None)
        self.assertEqual([*batch("b"), *batch("c")], split[-4:])

    def test_attachments_and_signed_tool_images_preserve_source_and_prefix(self):
        app, control, sent = self.make_app(CarbonControl(), ROUTE)
        body = request_body(current_host=SUB)
        body["tools"] = legacy.GatewayTests.bound_tools()
        body["messages"][-1]["content"] = [{"type": "text", "text": "look"}, IMAGE]
        first = app.prepare_turn(body, HEADERS)
        initial = self.wire(app, first, sent)["messages"]
        self.assertIn(SUBTITLE, str(initial[-2]))
        self.assertIn(IMAGE, initial[-2]["content"])
        self.assertNotIn(SUBTITLE, str(control.calls))
        call = legacy.GatewayTests.native_call("call-image", "synthetic")
        bindings = app.bind_response_tool_calls(first, [call])
        app.finish_turn(first, keep_for_tools=True, tool_call_ids=[call.tool_call_id], tool_call_bindings=bindings)
        declaration = legacy.GatewayTests.wire_call(call)
        declaration["extra_content"] = {"google": {"thought_signature": "opaque-signature"}}
        body["messages"].extend([host("new-notice"), {"role": "assistant", "tool_calls": [declaration]},
            {"role": "tool", "tool_call_id": call.tool_call_id, "content": [IMAGE]}])
        out = self.wire(app, app.prepare_turn(body, HEADERS), sent)["messages"]
        self.assertEqual(initial, out[:len(initial)])
        self.assertEqual([declaration], out[-3]["tool_calls"])
        self.assertEqual("tool", out[-2]["role"])
        self.assertEqual("st_provider_image_data_v1", out[-1]["name"])
        self.assertIn(IMAGE, out[-1]["content"])

    def test_audio_only_on_real_human_even_when_client_copies_carrier_name(self):
        app, control, sent = self.make_app(CarbonControl(), ROUTE)
        clip = audio.block(audio.wav())
        body = request_body()
        body["messages"][-1] = {**audio.user(clip), "name": NAME}
        turn = app.prepare_turn(body, HEADERS)
        wire = self.wire(app, turn, sent)
        self.assertEqual(body["messages"][-1], wire["messages"][-2])
        self.assertNotIn("input_audio", str(wire["messages"][-1]))
        self.assertNotIn(clip["input_audio"]["data"], str(control.calls))
        self.assertNotIn("input_audio", str(turn.payload))
        self.assertEqual(wire, self.wire(app, turn, sent))

    def test_compaction_and_routing_age(self):
        item = SimpleNamespace(age_seconds=59, text="handover sample")
        data = SimpleNamespace(messages=[item])
        routing = handover_message(data, 0, at_turn_start=True)
        self.assertEqual(routing, handover_message(data, 65, at_turn_start=True))
        self.assertNotEqual(handover_message(data), handover_message(data, 65))
        dynamic = {"role": "system", "content": "recalled"}
        result = apply_carbon_layout([{"role": "tool", "content": "ok"}], dynamic, [routing])
        self.assertEqual([dynamic, routing], result[-2:])
        self.assertFalse(any(m["role"] == "user" for m in result))
        human = {"role": "user", "content": "literal ST_HOST_DATA_V3"}
        result = apply_carbon_layout([human], dynamic, [routing])
        self.assertEqual(human, result[-2])
        self.assertIn("age_reference", str(result[-1]))
        self.assertEqual(1, str(result).count("handover sample"))
        self.assertEqual(human, apply_carbon_layout([human], None)[-1])


class CarbonRealControlTests(authenticated.CacheLayoutRealControlWireTests):
    """Exercise a real Control and gateway on loopback with a temporary SQLite store."""

    def setUp(self):
        cfg = replace(legacy.config(), upstream_base_url=google.GOOGLE_BASE,
                      upstream_model="gemini-4-carbon")
        with patch.object(authenticated, "config", return_value=cfg):
            super().setUp()
        self.app.config = replace(self.app.config, context_layout="tail-context-v2")

    def test_three_human_wakes_and_tool_continuation_use_real_authenticated_bundle(self):
        messages = [host([{"type": "text", "text": CLOCK}, {"type": "text", "text": "live only"}]),
                    {"role": "user", "content": "你还记得我们之前读的侍魔嘛？"}]
        first = self.post(messages)
        session = self.app._current_session
        bundle = session.context_bundle
        self.assertEqual(CARBON_RULE, bundle["layout"])
        self.assertEqual(session.context_hash, _digest(bundle))
        wire = self.upstream_payloads[0]["messages"]
        self.assertEqual(NAME, wire[-1]["name"])
        recall = json.loads(wire[-1]["content"][-1]["text"].split("\n", 1)[1])
        self.assertEqual(bundle["dynamic_message"]["content"], recall["content"])
        messages.extend([host("new usage reminder"), first["choices"][0]["message"],
                         {"role": "tool", "tool_call_id": self.call["id"], "content": '{"synthetic":true}'}])
        answer = self.post(messages)
        following = self.upstream_payloads[1]["messages"]
        self.assertEqual(wire, following[:len(wire)])
        self.assertIn("new usage reminder", str(following[len(wire)]))
        self.assertEqual(1, len(session.host_receipts))
        messages[0] = host(CLOCK)
        del messages[2]
        for step in (2, 3):
            messages.extend([answer["choices"][0]["message"], {"role": "user", "content": f"next {step}"}])
            answer = self.post(messages)
            latest = self.upstream_payloads[-1]["messages"]
            self.assertEqual(wire[:-1], latest[:len(wire)-1])
            self.assertNotIn("live only", str(latest))
            self.assertNotIn("new usage reminder", str(latest))
            self.assertIsNone(self.app._current_session)
