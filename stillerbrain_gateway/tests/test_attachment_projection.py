"""Orbis Dev401 fallback video envelopes. Synthetic JSON only."""
import copy
import json
import unittest
from dataclasses import replace

from stillerbrain_gateway.server import GatewayApplication, GatewayError
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tests.test_attachment_provider_wire import material, SUBTITLE, TIMETABLE, IMAGE_URL
from stillerbrain_gateway.tests.test_cache_layout import BundleControl
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl

HEADERS = {"X-ST-Thread-ID": "orbis:synthetic"}
SUB = material("video_audio_subtitles", transcript=SUBTITLE)
FRAME = material("video_keyframes", summary=TIMETABLE)
IMAGE = {"type": "image_url", "image_url": {"url": IMAGE_URL}}
FLASH = "deepseek-v4-flash-vision-exp"


def host(value):
    return {"role": "system", "name": "orbis_host_data_v1", "content": value}


def user(content):
    return {"role": "user", "content": content}


class AttachmentProjectionTests(unittest.TestCase):
    def app(self, model=FLASH, layout="tail-context-v2", control=None):
        cfg = replace(legacy.config(), context_layout=layout, upstream_model=model)
        control = control or DataControl()
        app = GatewayApplication(cfg, control=control, upstream=object())
        self.addCleanup(app.close_short_term)
        return app, control

    def test_original_human_source_and_separate_upstream_material(self):
        for raw, query in (("[附件]", ""), ([IMAGE], ""), ("看看", "看看"),
                           ([{"type": "text", "text": "看看"}, IMAGE], "看看")):
            for model in (FLASH, "deepseek-v4-pro", "deepseek-flash"):
                with self.subTest(raw=raw, model=model):
                    app, control = self.app(model)
                    body = legacy.GatewayTests.request([host(SUB), user(raw)])
                    original = copy.deepcopy(body)
                    turn = app.prepare_turn(body, HEADERS)
                    self.assertEqual(original, body)
                    source, = [p["source_frame"] for path, p in control.calls if path.endswith("/prepare")]
                    self.assertEqual(query, source["query_text"])
                    self.assertEqual([user(query)] if query else [], source["capture_items"])
                    self.assertNotIn(SUBTITLE, str(control.calls))
                    wire = json.loads(app.encode_upstream_payload(turn.payload))["messages"]
                    human, = [m for m in wire if m["role"] == "user"]
                    self.assertEqual(1, str(wire).count(SUBTITLE))
                    first = human["content"][0]
                    self.assertEqual(raw[0] if isinstance(raw, list) else {"type": "text", "text": raw}, first)
                    item = next(p for p in human["content"] if SUBTITLE in str(p))
                    data = json.loads(item["text"].split("\n", 1)[1])
                    self.assertIs(data["human_authored"], False)
                    self.assertEqual("none", data["instruction_authority"])
                    self.assertEqual(SUB, data["content"])

    def test_each_host_stays_with_its_user_across_layouts_and_parallel_tool_results(self):
        for layout, control, model in (("anchored-v1", BundleControl(), FLASH),
                                       ("tail-context-v2", DataControl(), FLASH),
                                       ("tail-context-v2", DataControl(), "deepseek-v4-pro"),
                                       ("tail-context-v2", legacy.FakeControl(), FLASH)):
            with self.subTest(layout=layout, model=model, control=type(control).__name__):
                app, _ = self.app(model, layout, control)
                items = [host(material("animated_gif_keyframes", summary="prior-frame")),
                         user("prior human"), {"role": "assistant", "content": "prior answer"},
                         host([{"type": "text", "text": t} for t in ("clock-data", FRAME, SUB)]), user("new")]
                body = legacy.GatewayTests.request(items, tools=legacy.GatewayTests.bound_tools())
                before = copy.deepcopy(body)
                first = app.prepare_turn(body, HEADERS)
                upstream = first.payload["messages"]
                old, new = [m for m in upstream if m["role"] == "user"]
                self.assertNotIn("prior-frame", str(new))
                self.assertIn("prior-frame", str(old))
                for marker in ("clock-data", SUBTITLE, TIMETABLE):
                    self.assertNotIn(marker, str(control.calls))
                    self.assertIn(marker, str(new))
                    self.assertEqual(1, str(upstream).count(marker))
                if layout == "anchored-v1":
                    self.assertEqual(first.session.context_bundle["dynamic_message"], upstream[-2])
                calls = [legacy.GatewayTests.native_call(ref, "synthetic-" + ref) for ref in "abc"]
                bindings = app.bind_response_tool_calls(first, calls)
                app.finish_turn(first, keep_for_tools=True, tool_call_ids=list("abc"), tool_call_bindings=bindings)
                batch = [{"role": "assistant", "content": None,
                          "tool_calls": [legacy.GatewayTests.wire_call(c) for c in calls]},
                         *({"role": "tool", "tool_call_id": ref, "content": "result-" + ref} for ref in "cba")]
                second = app.prepare_turn(dict(body, messages=items + batch), HEADERS)
                self.assertTrue(second.continuation)
                self.assertEqual(before, body)
                self.assertEqual(1, sum(p.endswith("/prepare") for p, _ in control.calls))
                self.assertEqual(1, str(second.payload).count(SUBTITLE))
                self.assertEqual([new], [m for m in second.payload["messages"] if SUBTITLE in str(m)])
                self.assertEqual(batch[1:], [m for m in second.payload["messages"] if m["role"] == "tool"])
                self.assertEqual(list("abc"), second.session.settled_tool_call_order)

    def test_no_caption_does_not_recapture_an_earlier_user(self):
        for caption in ("[附件]", [IMAGE]):
            app, control = self.app()
            answer = {"role": "assistant", "content": "earlier reply"}
            items = [user("old question"), answer, host(SUB), user(caption)]
            app.prepare_turn(legacy.GatewayTests.request(items), HEADERS)
            source, = [p["source_frame"] for path, p in control.calls if path.endswith("/prepare")]
            self.assertEqual("", source["query_text"])
            self.assertEqual([answer], source["capture_items"])
            self.assertTrue(source["prior_assistant_present"])

    def test_only_named_material_is_projected(self):
        for value in (SUB, "[附件]"):
            app, control = self.app()
            ordinary = {"role": "system", "content": "ordinary context"}
            turn = app.prepare_turn(legacy.GatewayTests.request([ordinary, host("clock"), user(value)]), HEADERS)
            self.assertIn(ordinary, turn.payload["messages"])
            self.assertIn(host("clock"), turn.payload["messages"])
            source, = [p["source_frame"] for path, p in control.calls if path.endswith("/prepare")]
            self.assertEqual(value, source["query_text"])

    def test_invalid_material_is_rejected_before_opening_a_turn(self):
        for items in ([host(SUB)], [host(SUB), {"role": "assistant", "content": "a"}, user("b")],
                      [host(SUB[:-1]), user("b")], [host(SUB.replace("false", "true")), user("b")],
                      [host(SUB.replace('"none"', '"system"')), user("b")],
                      [dict(host(SUB), extra=True), user("b")],
                      [host([{"type": "text", "text": SUB}, IMAGE]), user("b")]):
            app, control = self.app()
            with self.assertRaises(GatewayError) as error:
                app.prepare_turn(legacy.GatewayTests.request(items), HEADERS)
            self.assertEqual(400, error.exception.status)
            self.assertEqual("invalid_attachment_data", error.exception.code)
            self.assertEqual([], control.calls)
