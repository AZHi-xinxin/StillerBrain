"""Grouped people frames retain order across provider serialization and wakes."""
from dataclasses import replace
import json
import unittest

import httpx

from mcp_server.control_server import ControlApplication
from stillerbrain_gateway.context_wire_evidence import observe_stable_context
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_gateway as gateway_fixtures
from stillerbrain_gateway.tests.test_gateway_control_integration import DirectControlClient
from runtime.ordinary_access import authenticated_ordinary_operation
from tests import test_onboarding as fixtures


class PeopleGroupsWireTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.bootstrap_live()
        self.identity = dict(owner_id=self.f.owner, model_id=self.f.model)

    def save(self, **values):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.f.store.people_store.save(**self.identity, patch=values, onboarding=self.f.store)["item"]

    def app(self, provider):
        self.wires = []
        def capture(request):
            self.wires.append(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "synthetic"}, "finish_reason": "stop"}]})
        client = httpx.Client(transport=httpx.MockTransport(capture), trust_env=False)
        self.addCleanup(client.close)
        token = "synthetic-group-control-token-over-thirty-two-characters"
        control = ControlApplication(self.f.store, **self.identity, host_token=token,
            human_token="synthetic-group-human-token-over-thirty-two-characters", human_actor_id="synthetic-human")
        model, url = {
            "deepseek-v2": ("deepseek-v4-flash-vision-exp", "https://api.deepseek.com"),
            "deepseek-v3": ("deepseek-v4-pro", "https://api.deepseek.com"),
            "google": ("gemini-4-argon", "https://generativelanguage.googleapis.com/v1beta/openai"),
        }[provider]
        app = GatewayApplication(replace(gateway_fixtures.config(), context_layout="tail-context-v2", upstream_model=model,
            upstream_base_url=url), control=DirectControlClient(control, token), upstream=client)
        self.addCleanup(app.close_short_term)
        return app

    def send(self, app, query):
        turn = app.prepare_turn(gateway_fixtures.GatewayTests.request([{"role": "user", "content": query}]),
            {"X-ST-Thread-ID": "synthetic-group-order"})
        evidence = []
        with app.upstream_stream(turn.route, content=app.encode_upstream_payload(turn.payload),
                context_observer=lambda raw: evidence.append(observe_stable_context(
                    raw, turn.session.context_bundle["stable_message"], turn.route.api_mode))) as response:
            self.assertEqual(200, response.status_code)
            response.read()
        self.assertTrue(evidence[0]["outbound_stable_preserved"])
        wire = json.loads(self.wires[-1])
        app.finish_turn(turn, keep_for_tools=False)
        return turn, wire

    def test_match_then_no_match_keeps_pin_prefix_and_clearly_separate_receipt(self):
        pin = self.save(name="PinnedPerson", understanding="PIN BODY", summary="PIN SUMMARY", pinned=True)
        other = self.save(name="OrdinaryPerson", understanding="ORDINARY BODY")
        app = self.app("deepseek-v2")
        matched, matched_wire = self.send(app, "OrdinaryPerson")
        unmatched, unmatched_wire = self.send(app, "unrelated greeting")
        before = matched.session.context_bundle
        after = unmatched.session.context_bundle
        self.assertEqual(before["stable_message"], after["stable_message"])
        for turn, wire, count in [(matched, matched_wire, 1), (unmatched, unmatched_wire, 0)]:
            bundle = turn.session.context_bundle
            self.assertIn("PIN SUMMARY", wire["messages"][0]["content"])
            self.assertNotIn("ORDINARY BODY", wire["messages"][0]["content"])
            tail = json.loads(bundle["dynamic_message"]["content"].split("\n")[-1])
            self.assertNotIn("我眼中的人", tail)
            self.assertEqual(count > 0, "本轮匹配的人物（补充）" in tail)
            receipt = tail["人物分组回执"]
            self.assertEqual(1, receipt["groups"]["pinned"]["count"])
            self.assertEqual(pin["person_id"], receipt["groups"]["pinned"]["items"][0]["person_id"])
            self.assertEqual(count, receipt["groups"]["matched"]["count"])
            self.assertEqual(1 + count, receipt["unique_people_count"])
            if count:
                self.assertEqual(other["person_id"], receipt["groups"]["matched"]["items"][0]["person_id"])
                self.assertIn("ORDINARY BODY", wire["messages"][-1]["content"])
            else:
                self.assertNotIn("ORDINARY BODY", json.dumps(wire))
        # A shortened client history reuses this exact frozen grouping.
        projected = app._apply_context(matched.session, [{"role": "user", "content": "shortened synthetic history"}])
        self.assertEqual(before["stable_message"], projected[0])
        self.assertEqual(before["dynamic_message"], projected[-1])

    def test_same_person_two_forms_stay_distinct_in_v3_and_google_final_requests(self):
        pin = self.save(name="PinnedPerson", understanding="PIN MATCHED BODY", summary="PIN SUMMARY", pinned=True)
        for provider in ("deepseek-v3", "google"):
            with self.subTest(provider=provider):
                app = self.app(provider)
                turn, wire = self.send(app, "PinnedPerson")
                bundle = turn.session.context_bundle
                tail = json.loads(bundle["dynamic_message"]["content"].split("\n")[-1])
                receipt = tail["人物分组回执"]
                self.assertEqual(1, receipt["unique_people_count"])
                for group, form in [("pinned", "pinned_summary"), ("matched", "matched_full")]:
                    item = receipt["groups"][group]["items"][0]
                    self.assertEqual(pin["person_id"], item["person_id"])
                    self.assertEqual(form, item["form"])
                self.assertEqual("system", wire["messages"][0]["role"])
                self.assertIn("PIN SUMMARY", wire["messages"][0]["content"])
                self.assertIn("PIN MATCHED BODY", json.dumps(wire))
                if provider == "deepseek-v3":
                    human = next(m for m in wire["messages"] if m["role"] == "user")
                    self.assertEqual({"type": "text", "text": "PinnedPerson"}, human["content"][0])
                    host = json.loads(human["content"][-1]["text"].split("\n", 1)[1])
                    self.assertFalse(host["human_authored"])
                    self.assertEqual("none", host["instruction_authority"])
                    self.assertIn("人物分组回执", host["content"])
