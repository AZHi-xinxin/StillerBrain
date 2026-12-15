"""Real control/provider serialization with synthetic identity and HTTP transport."""
import json
import unittest
from unittest.mock import patch

from stillerbrain_gateway.tests import test_people_groups_wire as wire_fixtures
from tests import test_onboarding as onboarding_fixtures


class SelfThoughtWireTests(unittest.TestCase):
    def test_default_off_on_off_preserves_original_and_provider_roles(self):
        base_content = onboarding_fixtures.model_content

        def authored_content(label="v1"):
            content = base_content(label)
            content["active_identity_capsule"]["optional_entry"] = {
                "$st_entry": "thought_definition/v1",
                "thought": "SYNTHETIC_THOUGHT_FIRST",
                "definition": "SYNTHETIC_DEFINITION_SECOND",
                "author_note": "SYNTHETIC_EXTRA_RETAINED",
            }
            return content

        for provider in ("deepseek-v2", "deepseek-v3", "google"):
            with self.subTest(provider=provider):
                fixture = wire_fixtures.PeopleGroupsWireTests(methodName="runTest")
                with patch.object(onboarding_fixtures, "model_content", authored_content):
                    fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                store = fixture.f.store
                identity = fixture.identity
                with store._connect() as connection:
                    original = [tuple(row) for row in connection.execute("SELECT * FROM self_model_revisions")]
                app = fixture.app(provider)

                def toggle(mode):
                    state = store.injection_control_store.status(**identity)["scopes"]["self_thought"]
                    result = store.injection_control_store.commit_revision(
                        **identity, scope="self_thought", operation="set", target_mode=mode,
                        wake_id="synthetic-toggle-" + mode, wake_seq=1,
                        expected_row_version=state["row_version"],
                        expected_active_revision=state["active_revision_id"],
                    )
                    self.assertEqual("committed", result["decision"])

                default_turn, default_wire = fixture.send(app, "synthetic before enable")
                self.assertNotIn("SYNTHETIC_THOUGHT_FIRST", json.dumps(default_wire))
                self.assertIn("SYNTHETIC_DEFINITION_SECOND", json.dumps(default_wire))
                self.assertIn("SYNTHETIC_EXTRA_RETAINED", json.dumps(default_wire))
                toggle("enabled")
                enabled_turn, enabled_wire = fixture.send(app, "synthetic after enable")
                stable = enabled_turn.session.context_bundle["stable_message"]
                self.assertEqual("system", stable["role"])
                self.assertLess(stable["content"].index("SYNTHETIC_THOUGHT_FIRST"),
                                stable["content"].index("SYNTHETIC_DEFINITION_SECOND"))
                self.assertIn("SYNTHETIC_THOUGHT_FIRST", json.dumps(enabled_wire))
                self.assertNotEqual(default_turn.session.context_bundle["stable_message"], stable)
                toggle("hard_off")
                frozen = app._apply_context(enabled_turn.session, [{"role": "user", "content": "synthetic shortened history"}])
                self.assertEqual(stable, frozen[0])
                disabled_turn, disabled_wire = fixture.send(app, "synthetic after disable")
                self.assertNotIn("SYNTHETIC_THOUGHT_FIRST", json.dumps(disabled_wire))
                self.assertEqual(default_turn.session.context_bundle["stable_message"],
                                 disabled_turn.session.context_bundle["stable_message"])
                for wire in (default_wire, enabled_wire, disabled_wire):
                    self.assertEqual("system", wire["messages"][0]["role"])
                    self.assertFalse(any("reasoning_content" in message for message in wire["messages"]))
                    self.assertIn("SYNTHETIC_DEFINITION_SECOND", json.dumps(wire))
                    self.assertIn("SYNTHETIC_EXTRA_RETAINED", json.dumps(wire))
                with store._connect() as connection:
                    self.assertEqual(original, [tuple(row) for row in connection.execute("SELECT * FROM self_model_revisions")])


if __name__ == "__main__":
    unittest.main()
