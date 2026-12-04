"""Framework receipt projection keeps author JSON and real transition guards."""
from copy import deepcopy
import json
import unittest

from mcp_server.service import _model_visible_receipt
from mcp_server.tests import test_self_patch_confirm_workflow as fixtures
from runtime.self_thought_history import project_self_thought_segments, history_messages

CONFIRM = "是否确认更改？更改后此版本自我定义将每轮注入上下文"
AUTHOR = {"wake_id": "作者自定字段", "wake_seq": 7, "wake_boundary_required": False,
          "next_real_wake_required": True, "why_locked": "作者原文", "submitted_wake_id": "作者原文",
          "continuation": {"candidate_wait": {"原文": True}}}


class ReceiptProjectionTests(unittest.TestCase):
    def test_only_explicit_host_paths_are_projected_without_mutating_original(self):
        value = {"wake_boundary_required": False, "next_real_wake_required": False,
                 "why_locked": "模块一必须按当前阶段继续；旧工具名、checkpoint_id、刷新和重试都不能跳步。",
                 "allowed_actions": ["confirm_candidate"], "next_action": CONFIRM,
                 "state": {"stage": "candidate_review", "row_version": 2, "submitted_wake_id": "internal"},
                 "current_status": {"wake_boundary_required": False},
                 "continuation": {"wake_boundary_required": False,
                     "why_locked": "模块一按线性安全流程推进；客户端缓存、刷新和自由文本都不能跳步。",
                     "candidate_wait": {"crossed_real_wake": False},
                     "candidate": {"submitted_wake_id": "internal", "content": deepcopy(AUTHOR)},
                     "candidate_review_acceptance": {"review_wake_id": "internal", "review_wake_seq": 1, "content_hash": "hash"}},
                 "active": {"content": deepcopy(AUTHOR)}, "diff": [{"before": deepcopy(AUTHOR)}]}
        original = deepcopy(value)
        result = _model_visible_receipt(value)
        self.assertNotIn("wake_boundary_required", result)
        self.assertNotIn("next_real_wake_required", result)
        self.assertNotIn("why_locked", result)
        self.assertNotIn("submitted_wake_id", result["state"])
        self.assertNotIn("candidate_wait", result["continuation"])
        self.assertEqual({"content_hash": "hash"}, result["continuation"]["candidate_review_acceptance"])
        self.assertEqual(AUTHOR, result["active"]["content"])
        self.assertEqual(AUTHOR, result["continuation"]["candidate"]["content"])
        self.assertEqual(original["diff"], result["diff"])
        self.assertEqual(["confirm_candidate"], result["allowed_actions"])
        self.assertEqual(CONFIRM, result["next_action"])
        self.assertEqual(original, value)
        self.assertEqual({"why_locked": {"作者": "自由JSON"}}, _model_visible_receipt({"why_locked": {"作者": "自由JSON"}}))

    def test_next_calls_removes_only_exact_framework_note_and_preserves_author_json(self):
        note = "仅在你独立选择此动作后调用；fill_required 由你撰写，不需另查操作名。"
        call = {"tool": "stbrain_manage", "canonical_action": "submit_self_model_candidate",
                "arguments": {"action": "confirm_candidate", "arguments": {"candidate_id": "synthetic"}},
                "fill_required": ["ai_confirmation"], "instruction": note}
        authored = {"next_calls": [deepcopy(call)], "instruction": note}
        original = {"next_calls": [deepcopy(call), {"instruction": "实际具体错误说明"},
                                   {"instruction": note + "额外原文"}],
                    "confirmation_prompt": CONFIRM, "content": deepcopy(authored),
                    "continuation": {"candidate": {"content": deepcopy(authored)}},
                    "diff": [{"after": deepcopy(authored)}]}
        before = deepcopy(original)
        result = _model_visible_receipt(original)
        self.assertEqual({k: v for k, v in call.items() if k != "instruction"}, result["next_calls"][0])
        self.assertEqual(original["next_calls"][1:], result["next_calls"][1:])
        for key in ("content", "continuation", "diff", "confirmation_prompt"):
            self.assertEqual(original[key], result[key])
        self.assertEqual(before, original)
        self.assertEqual(result, _model_visible_receipt(result))

    def test_specific_error_and_recovery_next_action_are_not_suppressed(self):
        value = {"decision": "independent_wake_required", "reason_codes": ["independent_wake_required"],
                 "why_locked": "请求没有通过模块一的服务端门禁。", "wake_boundary_required": True,
                 "next_action": "在新的真实唤醒中复核恢复候选；恢复后可在同轮确认更改。",
                 "allowed_actions": ["recover_candidate"]}
        result = _model_visible_receipt(value)
        self.assertNotIn("wake_boundary_required", result)
        for key in ("decision", "reason_codes", "why_locked", "next_action", "allowed_actions"):
            self.assertEqual(value[key], result[key])

    def test_native_sample_labels_are_paths_only_without_added_explanation(self):
        source = {"条目": {"$st_entry": "thought_definition/v1", "thought": "假设思考内容占位", "definition": "假设正文输出内容占位"}}
        messages = history_messages({"segments": project_self_thought_segments(source)})
        self.assertEqual([{"role": "system", "content": "/条目"},
                          {"role": "assistant", "reasoning_content": "假设思考内容占位", "content": "假设正文输出内容占位"}], messages)
        root = history_messages({"segments": project_self_thought_segments(source["条目"])})
        self.assertEqual([messages[1]], root)


class PublicReceiptTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.PatchConfirmFacadeTests(methodName="runTest")
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_real_compact_submit_query_and_full_manual_hide_only_host_metadata(self):
        service = self.f.f.service
        result = self.f.call("submit", {"content": {"正文": "假设正文输出内容占位", "作者字段": AUTHOR}})
        self.assertEqual("pending", result["decision"])
        self.assertEqual(CONFIRM, result["confirmation_prompt"])
        self.assertIn("confirm_candidate", result["allowed_actions"])
        self.assertGreater(len(result["next_calls"]), 0)
        self.assertTrue(all("instruction" not in call for call in result["next_calls"]))
        confirm = next(call for call in result["next_calls"] if call["arguments"]["action"] == "confirm_candidate")
        self.assertEqual(["ai_confirmation"], confirm["fill_required"])
        self.assertNotIn("ai_confirmation", confirm["arguments"]["arguments"])
        self.assertNotIn("wake_boundary_required", result)
        self.assertNotIn("next_real_wake_required", result)
        raw_before = service._onboarding_status()
        self.assertFalse(raw_before["wake_boundary_required"])
        self.assertIn("submitted_wake_id", raw_before["state"])
        for visible in (service.module_one_status(), service.query_self_model(view="status")["result"], service.prepare()):
            self.assertNotIn("wake_boundary_required", visible)
            self.assertNotIn("submitted_wake_id", visible["state"])
        for view in ("manual", "full"):
            opened = service.open_brain(view=view, module="self_revision")
            self.assertNotIn("wake_boundary_required", opened["current_status"])
            self.assertNotIn("wake_boundary_required", opened["continuation"])
            self.assertNotIn("why_locked", opened["continuation"])
        self.assertEqual(raw_before, service._onboarding_status())

    def test_exact_active_and_edit_basis_preserve_author_keys_including_old_private_names(self):
        content = {"active_identity_capsule": deepcopy(AUTHOR), "other": deepcopy(AUTHOR)}
        self.f.activate_initial(content)
        service = self.f.f.service
        result = service.query_self_model(view="edit_basis")["result"]
        self.assertEqual(content, result["active"]["content"])
        active = service.query_self_model(view="active")["result"]
        for key, value in AUTHOR.items():
            self.assertEqual(value, active["active_identity_capsule"][key])
        self.assertEqual(content, json.loads(service.store.active_revision(service.model_id)["content_json"]))

    def test_draft_only_recovery_still_rejects_same_wake_with_specific_guidance(self):
        service = self.f.f.service
        opened = service.open_brain()
        binding = service.onboarding.current_open_write_context(owner_id=service.owner_id, model_id=service.model_id,
            write_context_ref=opened["write_context_ref"], required_scope="self_revision")
        # A host state signal creates this existing exceptional state; it is not
        # accepted as an arbitrary public submit argument.
        result = service.continue_module_one(action="submit_candidate", wake_id=binding["wake_id"],
            wake_capability=binding["wake_capability"], expected_row_version=opened["row_version"],
            payload={"content": "假设正文输出内容占位", "automatic_state_signal": "frozen",
                     "diff": [{"op": "replace", "path": "/"}], "reason": "合成恢复夹具",
                     "evidence_refs": ["synthetic://fixture"], "expected_active_revision": None})
        self.assertEqual("draft_only", result["decision"], result)
        self.assertNotIn("wake_boundary_required", result)
        self.assertIn("新的真实唤醒", result["next_action"])
        failed = self.f.call("recover", {})
        self.assertIn("independent_wake_required", failed["reason_codes"])
        self.assertFalse(failed["state_changed"])
        self.assertIn("新的真实唤醒", failed["next_action"])
        self.assertIn("recover_candidate", failed["allowed_actions"])
