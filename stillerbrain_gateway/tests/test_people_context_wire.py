"""Real synthetic SQLite -> Control -> gateway -> encoded provider payload.

No upstream model or private memory is used. Same-bundle reprojection is the
compact boundary; it does not pretend to start a new wake or read fresh cards.
"""
from dataclasses import replace
import json
import unittest

from mcp_server.control_server import ControlApplication
from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests.test_gateway import config, GatewayTests
from stillerbrain_gateway.tests.test_gateway_control_integration import DirectControlClient
from runtime.ordinary_access import authenticated_ordinary_operation
from tests import test_onboarding as fixtures


class PeopleContextWireTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ModuleOneOnboardingTests(methodName="runTest")
        self.f.setUp(); self.addCleanup(self.f.tearDown)
        self.f.bootstrap_live()
        self.identity = dict(owner_id=self.f.owner, model_id=self.f.model)

    def save(self, values, **kwargs):
        with authenticated_ordinary_operation(**self.identity, scope="people_memory"):
            return self.f.store.people_store.save(**self.identity, patch=values, onboarding=self.f.store, **kwargs)

    def app(self, model="synthetic-model"):
        token = "synthetic-people-control-token-more-than-32"
        control = ControlApplication(self.f.store, **self.identity, host_token=token,
            human_token="synthetic-people-human-token-more-than-32", human_actor_id="synthetic-human")
        app = GatewayApplication(replace(config(), context_layout="tail-context-v2", upstream_model=model),
            control=DirectControlClient(control, token))
        self.addCleanup(app.upstream.close)
        return app

    def test_pinned_is_in_encoded_system_and_match_in_encoded_tail_with_real_confirmation(self):
        self.save({"name": "Iris", "understanding": "IRIS ORIGINAL DETAIL", "summary": "IRIS PINNED AUTHOR TEXT", "pinned": True})
        self.save({"name": "Sage", "understanding": "UNMENTIONED SHOULD STAY QUIET"})
        app = self.app()
        turn = app.prepare_turn(GatewayTests.request([{"role": "user", "content": "Iris"}]), {"X-ST-Thread-ID": "synthetic-people"})
        wire = json.loads(app.encode_upstream_payload(turn.payload))
        self.assertIn("IRIS PINNED AUTHOR TEXT", wire["messages"][0]["content"])
        self.assertNotIn("IRIS ORIGINAL DETAIL", wire["messages"][0]["content"])
        self.assertIn("IRIS ORIGINAL DETAIL", wire["messages"][-1]["content"])
        self.assertNotIn("UNMENTIONED SHOULD STAY QUIET", json.dumps(wire))
        with self.f.store._connect() as connection:
            self.assertEqual("injected", connection.execute("SELECT status FROM brain_context_snapshots WHERE wake_id=?", (turn.session.wake_id,)).fetchone()[0])
        app.finish_turn(turn, keep_for_tools=False)

    def test_compacted_history_uses_bound_snapshot_then_next_wake_reads_edited_card(self):
        item = self.save({"name": "Iris", "understanding": "old body", "summary": "OLD PIN", "pinned": True})["item"]
        app = self.app()
        turn = app.prepare_turn(GatewayTests.request([{"role": "user", "content": "hello"}]), {"X-ST-Thread-ID": "synthetic-people"})
        original_bundle = json.dumps(turn.session.context_bundle, sort_keys=True)
        self.save({"summary": "NEW PIN"}, person_id=item["person_id"])
        compacted = [{"role": "user", "content": "synthetic compacted history"}, {"role": "assistant", "content": "synthetic tool continuation"}]
        projected = app._apply_context(turn.session, compacted)
        self.assertIn("OLD PIN", projected[0]["content"])
        self.assertNotIn("NEW PIN", json.dumps(projected))
        self.assertEqual(original_bundle, json.dumps(turn.session.context_bundle, sort_keys=True))
        app.finish_turn(turn, keep_for_tools=False)
        next_turn = app.prepare_turn(GatewayTests.request([{"role": "user", "content": "new human turn"}]), {"X-ST-Thread-ID": "synthetic-people"})
        self.assertIn("NEW PIN", json.dumps(json.loads(app.encode_upstream_payload(next_turn.payload))))
        app.finish_turn(next_turn, keep_for_tools=False)

    def test_v3_keeps_pins_system_and_details_host_data_not_human_source(self):
        self.save({"name": "Iris", "understanding": "V3 MATCHED DETAIL", "summary": "V3 PIN", "pinned": True})
        app = self.app("deepseek-v4-pro")
        turn = app.prepare_turn(GatewayTests.request([{"role": "user", "content": "Iris"}]), {"X-ST-Thread-ID": "synthetic-v3-people"})
        self.assertEqual("stbrain-context-layout/3", turn.session.context_bundle["contract"])
        wire = json.loads(app.encode_upstream_payload(turn.payload))
        self.assertIn("V3 PIN", wire["messages"][0]["content"])
        user = wire["messages"][-1]
        self.assertEqual("user", user["role"])
        self.assertEqual({"type": "text", "text": "Iris"}, user["content"][0])
        host = json.loads(user["content"][-1]["text"].split("\n", 1)[1])
        self.assertFalse(host["human_authored"])
        self.assertEqual("none", host["instruction_authority"])
        self.assertIn("V3 MATCHED DETAIL", host["content"])
        app.finish_turn(turn, keep_for_tools=False)
