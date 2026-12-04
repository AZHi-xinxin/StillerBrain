"""Synthetic same-wake projection: authorization snapshots remain immutable."""
from __future__ import annotations

import hashlib
import json
import unittest

from runtime.onboarding import ModuleOneOnboardingStore, SERVER_DERIVED_CANDIDATE_MARKER
from tests import test_self_model_same_wake_confirmation as confirmation_fixtures
from tests.test_onboarding import model_content


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ProjectionRefreshTests(unittest.TestCase):
    setUp = confirmation_fixtures.SameWakeConfirmationTests.setUp
    tearDown = confirmation_fixtures.SameWakeConfirmationTests.tearDown
    count = confirmation_fixtures.SameWakeConfirmationTests.count
    wake = confirmation_fixtures.SameWakeConfirmationTests.wake
    advance = confirmation_fixtures.SameWakeConfirmationTests.advance
    open_brain = confirmation_fixtures.SameWakeConfirmationTests.open_brain
    candidate_payload = staticmethod(confirmation_fixtures.SameWakeConfirmationTests.candidate_payload)
    bootstrap_to_wait = confirmation_fixtures.SameWakeConfirmationTests.bootstrap_to_wait
    initial = confirmation_fixtures.SameWakeConfirmationTests.initial
    confirm = confirmation_fixtures.SameWakeConfirmationTests.confirm
    live = confirmation_fixtures.SameWakeConfirmationTests.live
    full = confirmation_fixtures.SameWakeConfirmationTests.full

    def snapshot(self, wake):
        with self.store._connect() as connection:
            return dict(connection.execute("SELECT * FROM brain_context_snapshots WHERE wake_id=?", (wake["wake_id"],)).fetchone())

    def projections(self, wake):
        with self.store._connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM brain_onboarding_artifacts WHERE created_wake_id=? AND kind='self_model_context_projection' ORDER BY artifact_seq",
                (wake["wake_id"],))]

    def refresh(self, wake, expected):
        return self.store.refresh_context_self_model(owner_id=self.owner, model_id=self.model,
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], expected_context_hash=expected)

    def edit(self, wake, label="v2"):
        submitted = self.full(wake, label)
        self.assertEqual("pending", submitted["decision"])
        activated = self.confirm(wake, submitted["candidate_id"])
        self.assertEqual("activate", activated["decision"])
        return activated

    def test_actual_activation_refreshes_material_but_keeps_authorization_and_write_ref(self):
        self.live()
        wake, prepared = self.wake("real-synthetic-next-turn")
        opened = self.open_brain()
        original = self.snapshot(wake)
        activated = self.edit(wake)
        result = self.refresh(wake, prepared["context_hash"])
        self.assertEqual("context_refreshed", result["decision"])
        self.assertFalse(result["requires_host_confirmation"])
        self.assertEqual(activated["revision_id"], result["revision_id"])
        self.assertEqual(prepared["context_hash"], result["authorization_context_hash"])
        self.assertEqual(digest(result.get("context_bundle", result["message"])), result["context_hash"])
        self.assertNotEqual(prepared["context_hash"], result["context_hash"])
        self.assertIn("v2", result["message"]["content"])
        self.assertEqual(original, self.snapshot(wake))
        with self.store._connect() as connection:
            row = connection.execute("SELECT context_hash FROM brain_wake_sessions WHERE wake_id=?", (wake["wake_id"],)).fetchone()
            self.assertEqual(prepared["context_hash"], row[0])
        binding = self.store.current_open_write_context(owner_id=self.owner, model_id=self.model,
            write_context_ref=opened["write_context_ref"], required_scope="self_revision")
        self.assertTrue(binding["write_context_available"])
        # Another already-authorized tool transition still uses the original
        # opened context after the model material has changed.
        self.assertEqual("edit_ready", self.advance(wake, "begin_edit")["decision"])

    def test_repeat_and_lost_reply_readback_do_not_duplicate_projection(self):
        self.live()
        wake, prepared = self.wake("synthetic-repeat")
        self.edit(wake)
        first = self.refresh(wake, prepared["context_hash"])
        rows = self.projections(wake)
        again = self.refresh(wake, prepared["context_hash"])
        current = self.refresh(wake, first["context_hash"])
        self.assertEqual(first, again)
        self.assertEqual("context_unchanged", current["decision"])
        self.assertEqual(rows, self.projections(wake))
        bad = self.refresh(wake, "0" * 64)
        self.assertEqual("reject", bad["decision"])
        self.assertEqual(rows, self.projections(wake))

    def test_submit_only_declined_or_other_wake_activation_does_not_refresh(self):
        self.live()
        wake, prepared = self.wake("synthetic-not-confirmed")
        self.assertEqual("context_unchanged", self.refresh(wake, prepared["context_hash"])["decision"])
        submitted = self.full(wake, "v2")
        self.assertEqual("context_unchanged", self.refresh(wake, prepared["context_hash"])["decision"])
        self.confirm(wake, submitted["candidate_id"], False)
        self.assertEqual("context_unchanged", self.refresh(wake, prepared["context_hash"])["decision"])
        self.assertEqual([], self.projections(wake))

    def test_two_activations_in_one_wake_accept_known_old_hash_and_keep_revision_chain(self):
        self.live()
        wake, prepared = self.wake("synthetic-twice")
        first_revision = self.edit(wake, "v2")["revision_id"]
        first = self.refresh(wake, prepared["context_hash"])
        second_revision = self.edit(wake, "v3")["revision_id"]
        second = self.refresh(wake, first["context_hash"])
        self.assertNotEqual(first_revision, second_revision)
        self.assertIn("v3", second["message"]["content"])
        self.assertEqual(2, len(self.projections(wake)))
        self.assertEqual(second, self.refresh(wake, prepared["context_hash"]))
        self.assertEqual(2, len(self.projections(wake)))

    def test_frozen_modes_survive_midwake_toggle_and_new_wake_uses_latest_mode(self):
        self.live()
        wake, prepared = self.wake("synthetic-thought-off")
        with self.store._connect() as connection:
            connection.execute("UPDATE injection_control_state SET mode='enabled' WHERE owner_id=? AND model_id=? AND scope='self_thought'", (self.owner, self.model))
        content = model_content("v2")
        content["active_identity_capsule"]["expression_style"] = {
            "$st_entry": "thought_definition/v1", "thought": "hidden synthetic thought", "definition": "visible definition",
        }
        submitted = self.advance(wake, "submit_candidate", {"content": content, SERVER_DERIVED_CANDIDATE_MARKER: True})
        self.confirm(wake, submitted["candidate_id"])
        result = self.refresh(wake, prepared["context_hash"])
        self.assertNotIn("hidden synthetic thought", result["message"]["content"])
        self.assertIn("visible definition", result["message"]["content"])
        next_wake, following = self.wake("synthetic-thought-next")
        self.assertIn("hidden synthetic thought", following["message"]["content"])
        self.assertEqual("context_unchanged", self.refresh(next_wake, following["context_hash"])["decision"])

    def test_global_off_basis_stays_off_after_samewake_control_change(self):
        self.live()
        with self.store._connect() as connection:
            connection.execute("UPDATE injection_control_state SET mode='hard_off' WHERE owner_id=? AND model_id=? AND scope='global'", (self.owner, self.model))
        # The ordinary fixture asserts enabled live keys, so construct this
        # deliberately suppressed wake through the real host protocol directly.
        wake = self.store.issue_wake(owner_id=self.owner, model_id=self.model, host_id="host:test", thread_id="thread:test",
                                    source_kind="human_message", source_event_id="synthetic-global-off")
        prepared = self.store.build_pre_generation_context(owner_id=self.owner, model_id=self.model,
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], source_digest="off-source", host_contract_digest="host-contract:v1")
        self.store.confirm_context_injected(owner_id=self.owner, model_id=self.model,
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], context_hash=prepared["context_hash"])
        with self.store._connect() as connection:
            connection.execute("UPDATE injection_control_state SET mode='enabled' WHERE owner_id=? AND model_id=? AND scope='global'", (self.owner, self.model))
        self.edit(wake)
        result = self.refresh(wake, prepared["context_hash"])
        self.assertEqual("context_unchanged", result["decision"])
        self.assertFalse(result["self_model_enabled"])
        self.assertNotIn("v2", result["message"]["content"])
        self.assertEqual(prepared["message"], result["message"])

    def test_refresh_is_durable_across_store_restart_without_editing_original_snapshot(self):
        self.live()
        wake, prepared = self.wake("synthetic-restart")
        self.edit(wake)
        first = self.refresh(wake, prepared["context_hash"])
        original = self.snapshot(wake)
        self.store = ModuleOneOnboardingStore(self.database,
            capability_secret=b"module-one-test-secret-32-bytes-minimum!!", wake_ttl_seconds=300, edit_challenge_ttl_seconds=300)
        self.assertEqual(first, self.refresh(wake, prepared["context_hash"]))
        self.assertEqual(original, self.snapshot(wake))
        self.assertEqual(1, len(self.projections(wake)))

    def test_stale_wake_capability_cannot_prepare_new_projection(self):
        self.live()
        wake, prepared = self.wake("synthetic-old-wake")
        self.edit(wake)
        self.wake("synthetic-replacement")
        result = self.refresh(wake, prepared["context_hash"])
        self.assertEqual("reject", result["decision"])
        self.assertEqual([], self.projections(wake))

    def test_automatic_facet_selection_updates_bodies_and_summaries_without_new_recall(self):
        wake, _ = self.live()
        content = model_content("facets-v1")
        content["facets"] = {
            "hit": {"text": "OLD FULL", "summary": "OLD HIT SUMMARY", "keywords": ["trigger"]},
            "quiet": {"text": "OLD QUIET FULL", "summary": "OLD QUIET SUMMARY"},
        }
        content["facet_recall"] = {"semantic_enabled": False}
        submitted = self.advance(wake, "submit_candidate", {"content": content, SERVER_DERIVED_CANDIDATE_MARKER: True})
        self.confirm(wake, submitted["candidate_id"])
        wake = self.store.issue_wake(owner_id=self.owner, model_id=self.model,
            host_id="host:test", thread_id="thread:test", source_kind="human_message", source_event_id="synthetic-facet-query")
        prepared = self.store.build_pre_generation_context(owner_id=self.owner, model_id=self.model,
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"],
            source_digest="synthetic-facets", host_contract_digest="host-contract:v1", source_frame={"query_text": "trigger"})
        self.store.confirm_context_injected(owner_id=self.owner, model_id=self.model,
            wake_id=wake["wake_id"], wake_capability=wake["wake_capability"], context_hash=prepared["context_hash"])
        original = self.snapshot(wake)
        self.assertIn("OLD FULL", prepared["message"]["content"])
        self.assertIn("OLD QUIET SUMMARY", prepared["message"]["content"])
        content["facets"]["hit"]["text"] = "NEW FULL"
        content["facets"]["quiet"]["summary"] = "NEW QUIET SUMMARY"
        content["facets"]["added"] = {"text": "ADDED FULL", "summary": "ADDED SUMMARY", "keywords": ["trigger"]}
        submitted = self.advance(wake, "submit_candidate", {"content": content, SERVER_DERIVED_CANDIDATE_MARKER: True})
        self.confirm(wake, submitted["candidate_id"])
        result = self.refresh(wake, prepared["context_hash"])
        self.assertIn("NEW FULL", result["message"]["content"])
        self.assertIn("NEW QUIET SUMMARY", result["message"]["content"])
        for absent in ("OLD FULL", "OLD QUIET SUMMARY", "NEW QUIET FULL", "ADDED FULL", "ADDED SUMMARY"):
            self.assertNotIn(absent, result["message"]["content"])
        self.assertEqual(original, self.snapshot(wake))


if __name__ == "__main__":
    unittest.main()
