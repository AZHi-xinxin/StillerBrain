"""Real control/prepare and provider adapters, with synthetic HTTP only."""
import json
import unittest

from stillerbrain_gateway.tests import test_people_groups_wire as fixtures


class PeopleShortAliasWireTests(unittest.TestCase):
    def test_new_wake_compound_and_explicit_mention_keep_stable_pin_in_all_adapters(self):
        for provider in ("deepseek-v2", "deepseek-v3", "google"):
            with self.subTest(provider=provider):
                f = fixtures.PeopleGroupsWireTests(methodName="runTest")
                f.setUp(); self.addCleanup(f.doCleanups)
                f.save(name="PinnedPerson", understanding="PIN BODY", summary="STABLE PIN", pinned=True)
                item = f.save(name="Synthetic Friend", aliases=["思"], understanding="EXPLICIT PERSON BODY")
                app = f.app(provider)
                blocked, blocked_wire = f.send(app, "我在思考这个思路，真不可思议。")
                matched, matched_wire = f.send(app, "今天提到「思」。")
                self.assertEqual(blocked.session.context_bundle["stable_message"], matched.session.context_bundle["stable_message"])
                self.assertNotIn("EXPLICIT PERSON BODY", json.dumps(blocked_wire))
                self.assertIn("EXPLICIT PERSON BODY", json.dumps(matched_wire))
                for turn, count in ((blocked, 0), (matched, 1)):
                    tail = json.loads(turn.session.context_bundle["dynamic_message"]["content"].split("\n")[-1])
                    groups = tail["人物分组回执"]["groups"]
                    self.assertEqual(1, groups["pinned"]["count"])
                    self.assertEqual(count, groups["matched"]["count"])
                    if count:
                        self.assertEqual(item["person_id"], groups["matched"]["items"][0]["person_id"])


if __name__ == "__main__":
    unittest.main()
