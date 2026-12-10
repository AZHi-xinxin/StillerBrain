"""Tests for clear, actionable module-1 deny reasons (especially self_model_patch errors)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from runtime.onboarding import ModuleOneOnboardingStore


class SelfModelDenyClarityTests(unittest.TestCase):
    def _state(self, stage: str = "live") -> dict[str, str]:
        return {"stage": stage}

    def test_text_replace_requires_string_explains_thought_object_subpaths(self) -> None:
        res = ModuleOneOnboardingStore._deny(self._state(), "text_replace_requires_string")
        self.assertEqual(res["decision"], "text_replace_requires_string")
        self.assertEqual(res["reason_codes"], ["text_replace_requires_string"])
        self.assertIn("局部补丁失败", res["why_locked"])
        self.assertIn("/definition", res["why_locked"])
        self.assertIn("/thought", res["why_locked"])
        self.assertNotIn("服务端门禁", res["why_locked"])

    def test_patch_path_not_found_explains_outer_prefix(self) -> None:
        res = ModuleOneOnboardingStore._deny(self._state(), "patch_path_not_found")
        self.assertEqual(res["decision"], "patch_path_not_found")
        self.assertIn("局部补丁失败", res["why_locked"])
        self.assertIn("/active_identity_capsule", res["why_locked"])
        self.assertNotIn("服务端门禁", res["why_locked"])

    def test_common_patch_and_validation_errors_have_clear_messages(self) -> None:
        expected_codes = (
            "invalid_patch_path",
            "invalid_patch_path_escape",
            "invalid_array_index",
            "array_index_out_of_range",
            "patch_parent_not_container",
            "patch_operations_required",
            "invalid_patch_operation",
            "unknown_patch_operation",
            "invalid_patch_operation_fields",
            "patch_value_not_json",
            "patch_content_not_json",
            "patch_root_already_exists",
            "add_requires_object_parent",
            "patch_target_already_exists",
            "insert_requires_array",
            "insert_index_out_of_range",
            "cannot_remove_json_root",
            "invalid_text_replace_arguments",
            "text_replace_not_found",
            "text_replace_ambiguous",
            "thought_entry_required",
            "patch_basis_required",
            "patch_basis_not_current",
            "patch_basis_integrity_failure",
            "no_content_change",
            "state_version_conflict",
            "active_revision_conflict",
            "candidate_not_current",
            "candidate_content_conflict",
            "candidate_not_pending",
            "confirmation_boolean_required",
            "credential_or_secret_detected",
            "brain_open_required",
            "same_wake_activation_forbidden",
        )
        for code in expected_codes:
            res = ModuleOneOnboardingStore._deny(self._state(), code)
            self.assertEqual(res["decision"], code)
            self.assertNotEqual(
                res["why_locked"],
                "请求没有通过模块一的服务端门禁。",
                f"{code} should have a specific Chinese message",
            )

    def test_unknown_reason_and_review_boundary_keep_backward_compatible_messages(self) -> None:
        fallback = ModuleOneOnboardingStore._deny(self._state(), "custom_unknown_gate_code")
        self.assertEqual(fallback["why_locked"], "请求没有通过模块一的服务端门禁。")

        boundary = ModuleOneOnboardingStore._deny(
            self._state("candidate_review"),
            "review_activation_wake_boundary_required",
        )
        self.assertEqual(
            boundary["why_locked"],
            "审核已记录，但激活必须在更晚的真实外部唤醒中独立确认。",
        )
        self.assertTrue(boundary["wake_boundary_required"])
        self.assertTrue(boundary["next_real_wake_required"])

    def test_live_patch_error_appends_exact_path_for_both_real_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ModuleOneOnboardingStore(
                Path(tmp) / "test.sqlite3",
                capability_secret="test-capability-secret-0123456789abcdef",
            )
            owner_id = "owner-1"
            model_id = "model-1"
            content = {
                "boot_anchor": {"text": "anchor"},
                "active_identity_capsule": {
                    "identity_summary": "summary",
                    "personality": "calm",
                    "expression_style": "direct",
                    "self_revision_safety_prompt": "check",
                    "behavioral_principles": [
                        {
                            "$st_entry": "thought_definition/v1",
                            "definition": "old def",
                            "thought": "old thought",
                        }
                    ],
                    "identity_anchors": ["a1"],
                },
                "facets": {},
                "anchor_references": [],
                "facet_recall": {
                    "enabled": True,
                    "max_facets": 2,
                    "max_total_chars": 2000,
                },
            }
            # Seed a live active revision directly through self_store + onboarding state
            with store._connect() as conn:
                store._begin(conn)
                store.self_store._ensure_model(conn, model_id, owner_id)
                cand_id = "cand_seed_1"
                rev_id = "rev_seed_1"
                from runtime.onboarding import _canonical, _iso, _sha256

                canon = _canonical(content)
                chash = _sha256(content)
                now = _iso()
                conn.execute(
                    "INSERT INTO self_model_candidates "
                    "(candidate_id, model_id, base_revision_id, content_json, content_hash, "
                    " diff_json, reason, evidence_refs_json, checkpoint_id, origin, "
                    " automatic_state_signal, human_state_signal, ai_authored_reason, "
                    " length_metrics_json, initial_decision, initial_reason_codes_json, created_at) "
                    "VALUES (?, ?, NULL, ?, ?, '[]', 'seed', '[]', 'wake_0', 'ai_self', "
                    " 'grounded', 'grounded', 1, '{}', 'pending', '[]', ?)",
                    (cand_id, model_id, canon, chash, now),
                )
                conn.execute(
                    "INSERT INTO self_model_revisions "
                    "(revision_id, model_id, parent_revision_id, revision_number, content_json, "
                    " content_hash, candidate_id, author, activated_at, activation_checkpoint_id) "
                    "VALUES (?, ?, NULL, 1, ?, ?, ?, 'ai', ?, 'wake_0')",
                    (rev_id, model_id, canon, chash, cand_id, now),
                )
                conn.execute(
                    "UPDATE self_models SET active_revision_id = ? WHERE model_id = ?",
                    (rev_id, model_id),
                )
                state = {
                    "owner_id": owner_id,
                    "model_id": model_id,
                    "stage": "live",
                    "current_candidate_id": None,
                    "base_revision_id": rev_id,
                    "row_version": 1,
                }
                wake = {"wake_id": "wake_1", "wake_seq": 1}

                # Case 1: text_replace on thought_definition object -> text_replace_requires_string + path
                r1 = store._action_patch_candidate(
                    conn,
                    state=state,
                    wake=wake,
                    payload={
                        "basis_revision_id": rev_id,
                        "operations": [
                            {
                                "op": "text_replace",
                                "path": "/active_identity_capsule/behavioral_principles/0",
                                "old": "old def",
                                "new": "new def",
                            }
                        ],
                    },
                )
                self.assertEqual(r1["decision"], "text_replace_requires_string")
                self.assertEqual(r1["patch_error"]["code"], "text_replace_requires_string")
                self.assertEqual(r1["patch_error"]["path"], "/active_identity_capsule/behavioral_principles/0")
                self.assertIn("/definition", r1["why_locked"])
                self.assertIn("（路径：/active_identity_capsule/behavioral_principles/0）", r1["why_locked"])
                self.assertFalse(r1["state_changed"])

                # Case 2: missing /active_identity_capsule prefix -> patch_path_not_found + path
                r2 = store._action_patch_candidate(
                    conn,
                    state=state,
                    wake=wake,
                    payload={
                        "basis_revision_id": rev_id,
                        "operations": [
                            {
                                "op": "replace",
                                "path": "/behavioral_principles/0",
                                "value": "x",
                            }
                        ],
                    },
                )
                self.assertEqual(r2["decision"], "patch_path_not_found")
                self.assertEqual(r2["patch_error"]["code"], "patch_path_not_found")
                self.assertEqual(r2["patch_error"]["path"], "/behavioral_principles/0")
                self.assertIn("/active_identity_capsule", r2["why_locked"])
                self.assertIn("（路径：/behavioral_principles/0）", r2["why_locked"])
                self.assertFalse(r2["state_changed"])


if __name__ == "__main__":
    unittest.main()
