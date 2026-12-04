"""Module-one edits on synthetic SQLite state; no private data or model calls."""
from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

from runtime.onboarding import SERVER_DERIVED_CANDIDATE_MARKER
from tests import test_onboarding as fixtures


class SameWakeConfirmationTests(unittest.TestCase):
    setUp = fixtures.ModuleOneOnboardingTests.setUp
    tearDown = fixtures.ModuleOneOnboardingTests.tearDown
    count = fixtures.ModuleOneOnboardingTests.count
    wake = fixtures.ModuleOneOnboardingTests.wake
    advance = fixtures.ModuleOneOnboardingTests.advance
    open_brain = fixtures.ModuleOneOnboardingTests.open_brain
    candidate_payload = staticmethod(fixtures.ModuleOneOnboardingTests.candidate_payload)
    bootstrap_to_wait = fixtures.ModuleOneOnboardingTests.bootstrap_to_wait

    def initial(self):
        wake, candidate_id = self.bootstrap_to_wait()
        state = self.store.state(owner_id=self.owner, model_id=self.model)["state"]
        self.assertEqual("candidate_review", state["stage"])
        return wake, candidate_id

    def confirm(self, wake, candidate_id, value=True, **extra):
        return self.advance(wake, "confirm_candidate", {
            "candidate_id": candidate_id, "ai_confirmation": value, **extra,
        })

    def live(self):
        wake, candidate_id = self.initial()
        result = self.confirm(wake, candidate_id)
        self.assertEqual("activate", result["decision"])
        return wake, result["revision_id"]

    def full(self, wake, label):
        return self.advance(wake, "submit_candidate", {
            "content": fixtures.model_content(label), "reason": "synthetic edit",
            SERVER_DERIVED_CANDIDATE_MARKER: True,
        })

    def patch(self, wake, operations, **basis):
        return self.advance(wake, "patch_candidate", {"operations": operations, **basis})

    def candidate(self, candidate_id):
        result = next(row for row in self.store.self_store.list_candidates(self.model)
                      if row["candidate_id"] == candidate_id)
        return {key: value for key, value in result.items() if key not in {"state", "state_checkpoint_id"}}

    def test_submit_and_confirm_append_revision_in_one_real_wake(self):
        wake, candidate_id = self.initial()
        before = self.candidate(candidate_id)
        self.assertIsNone(self.store.self_store.active_revision(self.model))
        result = self.confirm(wake, candidate_id)
        self.assertEqual("activate", result["decision"])
        self.assertFalse(result["next_real_wake_required"])
        self.assertEqual(wake["wake_id"], result["activation_wake_id"])
        self.assertEqual(before["content_hash"], result["content_hash"])
        self.assertEqual(1, self.count("brain_wake_sessions"))
        self.assertEqual(before["content_json"], self.store.self_store.active_revision(self.model)["content_json"])
        self.assertEqual(before, self.candidate(candidate_id))

    def test_decline_keeps_draft_then_patch_and_confirm_same_wake(self):
        wake, original = self.live()
        submitted = self.full(wake, "v2")
        candidate_id = submitted["candidate_id"]
        before = self.candidate(candidate_id)
        denied = self.confirm(wake, candidate_id, False)
        self.assertEqual("edit_requested", denied["decision"])
        self.assertTrue(denied["candidate_preserved"])
        self.assertEqual("edit_body_draft", denied["state"]["stage"])
        self.assertEqual(original, self.store.self_store.active_revision(self.model)["revision_id"])
        self.assertEqual(before, self.candidate(candidate_id))
        edited = self.patch(wake, [{"op": "replace", "path": "/active_identity_capsule/expression_style",
                                    "value": "new synthetic style"}], basis_candidate_id=candidate_id)
        self.assertEqual("pending", edited["decision"])
        self.assertNotEqual(candidate_id, edited["candidate_id"])
        self.assertEqual("candidate_review", edited["state"]["stage"])
        with self.store._connect() as connection:
            event = connection.execute("SELECT stage_before FROM brain_onboarding_events WHERE event_id=?", (edited["event_id"],)).fetchone()
            self.assertEqual("edit_body_draft", event["stage_before"])
        activated = self.confirm(wake, edited["candidate_id"])
        self.assertEqual("activate", activated["decision"])
        self.assertEqual(1, self.count("brain_wake_sessions"))
        self.assertEqual(before, self.candidate(candidate_id))

    def test_full_submit_is_available_directly_from_live_and_returns_exact_prompt(self):
        wake, old_revision = self.live()
        result = self.full(wake, "v2")
        self.assertEqual("pending", result["decision"])
        self.assertEqual("是否确认更改？更改后此版本自我定义将每轮注入上下文", result["confirmation_prompt"])
        self.assertEqual(old_revision, result["base_revision_id"])
        self.assertIn("confirm_candidate", result["allowed_actions"])
        self.assertFalse(result["wake_boundary_required"])
        self.assertTrue(result["diff"])

    def test_begin_edit_displays_calm_without_a_mandatory_second_consent(self):
        wake, _ = self.live()
        result = self.advance(wake, "begin_edit")
        self.assertEqual("edit_ready", result["decision"])
        self.assertEqual("edit_body_draft", result["state"]["stage"])
        self.assertIn("calm_prompt", result)
        self.assertIn("submit_candidate", result["allowed_actions"])
        self.assertEqual("pending", self.full(wake, "v2")["decision"])

    def test_old_confirm_edit_call_remains_compatible_but_optional(self):
        wake, _ = self.live()
        begun = self.advance(wake, "begin_edit")
        response = self.advance(wake, "confirm_edit", {
            "challenge_id": begun["challenge_id"], "challenge_response": begun["challenge_response"],
        })
        self.assertEqual("confirmed", response["decision"])
        self.assertEqual("pending", self.full(wake, "v2")["decision"])

    def test_legacy_review_then_activate_no_longer_requires_another_wake(self):
        wake, candidate_id = self.initial()
        accepted = self.advance(wake, "accept_candidate_review", {"ai_confirmation": True})
        self.assertEqual("review_accepted", accepted["decision"])
        self.assertFalse(accepted["next_real_wake_required"])
        self.assertIn("activate_candidate", accepted["allowed_actions"])
        activated = self.advance(wake, "activate_candidate", {
            "candidate_id": candidate_id, "expected_active_revision": None, "ai_confirmation": True,
        })
        self.assertEqual("activate", activated["decision"])
        self.assertEqual(1, self.count("brain_wake_sessions"))

    def test_preexisting_candidate_wait_can_confirm_without_a_fake_wake(self):
        wake, candidate_id = self.initial()
        with self.store._connect() as connection:
            connection.execute("UPDATE brain_onboarding_state SET stage='candidate_wait' WHERE model_id=?", (self.model,))
        state = self.store.state(owner_id=self.owner, model_id=self.model)["state"]
        result = self.store.advance(owner_id=self.owner, model_id=self.model, action="confirm_candidate",
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], expected_row_version=state["row_version"],
            payload={"candidate_id": candidate_id, "ai_confirmation": True})
        self.assertEqual("activate", result["decision"])
        self.assertEqual(1, self.count("brain_wake_sessions"))

    def test_confirmation_checks_optional_hash_base_and_exact_boolean(self):
        wake, candidate_id = self.initial()
        self.open_brain()
        before = self.count("brain_onboarding_artifacts")
        for extra, expected in [({"content_hash": "0" * 64}, "candidate_content_conflict"),
                                ({"expected_active_revision": "foreign"}, "active_revision_conflict")]:
            with self.subTest(extra=extra):
                self.assertIn(expected, self.confirm(wake, candidate_id, **extra)["reason_codes"])
        for value in (1, "true", None):
            self.assertIn("confirmation_boolean_required", self.confirm(wake, candidate_id, value)["reason_codes"])
        self.assertIn("candidate_not_current", self.confirm(wake, "other")["reason_codes"])
        self.assertEqual(before, self.count("brain_onboarding_artifacts"))
        self.assertEqual(0, self.count("self_model_revisions"))

    def test_superseded_candidate_cannot_be_confirmed_or_patched(self):
        wake, old_id = self.initial()
        revised = self.advance(wake, "revise_candidate", self.candidate_payload("v2"))
        self.assertNotEqual(old_id, revised["candidate_id"])
        self.assertIn("candidate_not_current", self.confirm(wake, old_id)["reason_codes"])
        bad = self.patch(wake, [{"op": "add", "path": "/new", "value": True}], basis_candidate_id=old_id)
        self.assertIn("patch_basis_not_current", bad["reason_codes"])
        self.assertEqual("activate", self.confirm(wake, revised["candidate_id"])["decision"])

    def test_stale_row_version_never_writes_confirmation(self):
        wake, candidate_id = self.initial()
        state = self.store.state(owner_id=self.owner, model_id=self.model)["state"]
        result = self.store.advance(owner_id=self.owner, model_id=self.model, action="confirm_candidate",
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], expected_row_version=state["row_version"] - 1,
            payload={"candidate_id": candidate_id, "ai_confirmation": True})
        self.assertIn("state_version_conflict", result["reason_codes"])
        self.assertEqual(0, self.count("self_model_revisions"))

    def test_activation_base_conflict_does_not_record_acceptance(self):
        wake, revision = self.live()
        submitted = self.full(wake, "v2")
        before = self.count("brain_onboarding_artifacts")
        with self.store._connect() as connection:
            connection.execute("UPDATE self_models SET active_revision_id=NULL WHERE model_id=?", (self.model,))
        result = self.confirm(wake, submitted["candidate_id"])
        self.assertIn("active_revision_conflict", result["reason_codes"])
        self.assertEqual(before, self.count("brain_onboarding_artifacts"))
        self.assertEqual(1, self.count("self_model_revisions"))

    def test_activation_transaction_failure_rolls_back_confirmation_and_pointer(self):
        wake, candidate_id = self.initial()
        self.open_brain()
        before = self.count("brain_onboarding_artifacts")
        self.open_brain()
        with mock.patch.object(self.store, "_replace_state", return_value=None):
            with self.assertRaisesRegex(Exception, "CAS failed"):
                self.confirm(wake, candidate_id)
        self.assertEqual(before, self.count("brain_onboarding_artifacts"))
        self.assertEqual(0, self.count("self_model_revisions"))
        self.assertIsNone(self.store.self_store.active_revision(self.model))

    def test_patch_requires_exact_immutable_basis_and_failed_batch_is_atomic(self):
        wake, revision = self.live()
        before = self.store.self_store.active_revision(self.model)
        operations = [{"op": "add", "path": "/new", "value": 1}]
        for basis in ({}, {"basis_revision_id": revision, "basis_candidate_id": "other"}, {"basis_revision_id": "old"}):
            self.assertFalse(self.patch(wake, operations, **basis)["state_changed"])
        count = self.count("self_model_candidates")
        failed = self.patch(wake, operations + [{"op": "remove", "path": "/missing"}], basis_revision_id=revision)
        self.assertFalse(failed["state_changed"])
        self.assertEqual(count, self.count("self_model_candidates"))
        self.assertEqual(before, self.store.self_store.active_revision(self.model))

    def test_thought_patch_does_not_copy_whole_definition_into_diff_or_drop_siblings(self):
        wake, revision = self.live()
        original = self.store.self_store.active_revision(self.model)
        result = self.patch(wake, [{"op": "set_thought", "path": "/active_identity_capsule/expression_style", "value": "synthetic thought"}],
                            basis_revision_id=revision)
        self.assertEqual("pending", result["decision"])
        self.assertTrue(result["diff"][0]["definition_unchanged"])
        self.assertEqual("synthetic thought", result["diff"][0]["after"])
        content = json.loads(self.candidate(result["candidate_id"])["content_json"])
        prior = json.loads(original["content_json"])
        expected = copy.deepcopy(prior)
        expected["active_identity_capsule"]["expression_style"] = {
            "$st_entry": "thought_definition/v1", "thought": "synthetic thought",
            "definition": prior["active_identity_capsule"]["expression_style"],
        }
        self.assertEqual(expected, content)
        self.assertEqual(original, self.store.self_store.active_revision(self.model))

    def test_decline_then_cancel_withdraws_draft_without_changing_active(self):
        wake, original = self.live()
        submitted = self.full(wake, "v2")
        self.confirm(wake, submitted["candidate_id"], False)
        result = self.advance(wake, "cancel_edit")
        self.assertEqual("live", result["state"]["stage"])
        self.assertIsNone(result["state"]["current_candidate_id"])
        self.assertEqual(original, self.store.self_store.active_revision(self.model)["revision_id"])
        with self.store._connect() as connection:
            self.assertEqual("withdrawn", self.store.self_store._candidate_state(connection, submitted["candidate_id"])[0])

    def test_json_boolean_to_number_is_not_a_noop(self):
        wake, revision = self.live()
        first = self.patch(wake, [{"op": "add", "path": "/typed", "value": True}], basis_revision_id=revision)
        second = self.patch(wake, [{"op": "replace", "path": "/typed", "value": 1}], basis_candidate_id=first["candidate_id"])
        self.assertEqual("pending", second["decision"])
        stored = json.loads(self.candidate(second["candidate_id"])["content_json"])
        self.assertIs(type(stored["typed"]), int)
        third = self.patch(wake, [{"op": "replace", "path": "/typed", "value": 1.0}], basis_candidate_id=second["candidate_id"])
        self.assertEqual("pending", third["decision"])
        self.assertIs(type(json.loads(self.candidate(third["candidate_id"])["content_json"])["typed"]), float)

    def test_declined_unchanged_candidate_can_be_reconfirmed_without_a_fake_edit(self):
        wake, candidate_id = self.initial()
        denied = self.confirm(wake, candidate_id, False)
        self.assertIn("confirm_candidate", denied["allowed_actions"])
        self.assertEqual(1, self.count("self_model_candidates"))
        activated = self.confirm(wake, candidate_id, True)
        self.assertEqual("activate", activated["decision"])
        self.assertEqual(1, self.count("self_model_candidates"))
        self.assertEqual(1, self.count("brain_wake_sessions"))


if __name__ == "__main__":
    unittest.main()
