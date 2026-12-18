"""Offline Google wire checks across successive human turns and v3 projections."""
import copy
import unittest
from dataclasses import replace

from stillerbrain_gateway.cache_layout import USER_DATA_RULE, append_host_data
from stillerbrain_gateway.google_stream import google_chat_payload
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tests import test_google_user_data_layout as google
from stillerbrain_gateway.tests import test_google_video_request as video
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl


POLICY = {"role": "system", "content": "Stable policy"}
RULE = {"role": "system", "name": "local_rule", "content": [{"type": "text", "text": "Stable rule"}]}
HUMAN = {"role": "user", "content": "First question"}
ANSWER = {"role": "assistant", "content": "First answer"}


class GooglePrefixTests(unittest.TestCase):
    def test_near_user_rule_moves_from_head_to_tail_with_plain_user(self):
        for stream in (True, False):
            with self.subTest(stream=stream):
                control = DataControl()
                control.frames = "stable-only"
                app, _, sent = google.GoogleUserDataLayoutTests.make_app(self, control)
                history = []
                prev = None
                for number in range(3):
                    user = {"role": "user", "content": f"Question {number}"}
                    body = {"model": "synthetic-google-route", "stream": stream,
                            "messages": [POLICY, *history, RULE, user]}
                    before = copy.deepcopy(body)
                    turn = app.prepare_turn(body, google.HEADERS)
                    self.assertEqual(USER_DATA_RULE, turn.session.context_bundle["layout"])
                    wire = google.GoogleUserDataLayoutTests.send(self, app, turn, sent)["messages"]
                    self.assertEqual(before, body)
                    self.assertEqual([*history, user], wire[1:])
                    if prev is not None:
                        self.assertEqual(prev, wire[:-2])
                    self.assertIn('"source_name": "local_rule"', wire[0]["content"])
                    self.assertIn("Stable rule", wire[0]["content"])
                    prev = wire
                    app.finish_turn(turn, keep_for_tools=False)
                    history.extend([user, {"role": "assistant", "content": f"Answer {number}"}])

    def test_changes_real_rules_but_keeps_signed_tool_history_in_place(self):
        call = legacy.GatewayTests.wire_call(legacy.GatewayTests.native_call("call-1", "synthetic"))
        call["extra_content"] = {"google": {"thought_signature": "opaque-test-signature"}}
        history = [HUMAN, {"role": "assistant", "content": None, "tool_calls": [call]},
                   {"role": "tool", "tool_call_id": "call-1", "content": "result"}, ANSWER]
        tools = legacy.GatewayTests.bound_tools()
        def wire(rule):
            body = {"tools": tools, "messages": [POLICY, *history, rule, video.USER]}
            before = copy.deepcopy(body)
            result = google_chat_payload(body)
            self.assertEqual(before, body)
            self.assertEqual(tools, result["tools"])
            self.assertEqual([*history, video.USER], result["messages"][1:])
            return result["messages"][0]["content"]
        original = wire(RULE)
        self.assertIn('"source_system_index": 1', original)
        self.assertNotEqual(original, wire(dict(RULE, content="New rule")))
        self.assertNotEqual(original, wire(dict(RULE, name="another_rule")))

    def test_image_attribution_keeps_absolute_message_and_part_indices(self):
        media = {"role": "system", "content": [{"type": "text", "text": "Caption"}, video.IMAGE]}
        messages = google_chat_payload({"messages": [POLICY, HUMAN, ANSWER, media, video.USER]})["messages"]
        self.assertIn('"source_system_index": 1', messages[0]["content"])
        carrier, = [m for m in messages if m.get("name") == "st_provider_image_data_v1"]
        label, image = carrier["content"]
        self.assertIn('"source_message_index":3', label["text"])
        self.assertIn('"source_part_index":1', label["text"])
        self.assertEqual(video.IMAGE, image)

    def test_video_instruction_stays_stable_with_new_history(self):
        fixture = video.Request()
        fixture.setUp()
        seen = [fixture.send(messages=[POLICY, *history, RULE, video.USER])
                for history in ([], [HUMAN, ANSWER])]
        self.assertEqual(seen[0]["systemInstruction"], seen[1]["systemInstruction"])
        self.assertIn("Stable rule", str(seen[1]["systemInstruction"]))
        self.assertEqual(seen[0]["contents"][-1], seen[1]["contents"][-1])


class EmptyHostFramesTests(unittest.TestCase):
    def test_empty_routing_frames_keep_text_and_lists_independent(self):
        rows = [dict(HUMAN, content=[video.IMAGE]), HUMAN]
        result = append_host_data(rows, [], preserve_plain_text=True)
        self.assertEqual(rows, result)
        self.assertIsNot(rows[0]["content"][0], result[0]["content"][0])
        self.assertEqual(rows[:1], append_host_data(rows[:1], [], preserve_plain_text=True))
        with self.assertRaisesRegex(ValueError, "invalid_human_carrier"):
            append_host_data([dict(HUMAN, content=None)], [], preserve_plain_text=True)
        attached = append_host_data([HUMAN], [("stbrain_routing", "new data")])
        self.assertEqual(HUMAN["content"], attached[0]["content"][0]["text"])
        self.assertIn("new data", attached[0]["content"][1]["text"])

    def test_other_v3_routes_keep_existing_carriers_and_accept_explicit_data(self):
        for model in ("deepseek-v4-pro", "claude-opus-5-5"):
            with self.subTest(model=model):
                cfg = replace(legacy.config(), context_layout="tail-context-v2", upstream_model=model)
                if model.startswith("claude"):
                    cfg = replace(cfg, upstream_base_url="https://claude.example.invalid/v1",
                                  claude_cache_routes=(cfg.public_model,))
                control = DataControl()
                control.frames = "stable-only"
                app = GatewayApplication(cfg, control=control)
                self.addCleanup(app.upstream.close)
                self.addCleanup(app.close_short_term)
                for messages in ([HUMAN], [HUMAN, ANSWER, google.host("stamp"), video.USER]):
                    turn = app.prepare_turn({"model": cfg.public_model, "messages": messages}, google.HEADERS)
                    self.assertEqual(USER_DATA_RULE, turn.session.context_bundle["layout"])
                    humans = [m for m in turn.payload["messages"] if m["role"] == "user"]
                    if len(messages) == 1:
                        self.assertEqual([{"type": "text", "text": HUMAN["content"]}], humans[0]["content"])
                    else:
                        self.assertEqual(HUMAN, humans[0])
                    if len(messages) > 1:
                        self.assertIn("stamp", humans[-1]["content"][1]["text"])
                    app.finish_turn(turn, keep_for_tools=False)
