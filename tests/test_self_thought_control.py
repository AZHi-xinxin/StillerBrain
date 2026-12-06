"""Optional identity-thought settings; disposable stores, no authored private data."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from runtime.injection_control import (
    INJECTION_SCOPES, InjectionControlError, InjectionControlStore,
    SELF_THOUGHT_OPTIONAL_NOTICE, SELF_THOUGHT_ENABLED_NOTICE,
)


class SelfThoughtControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="synthetic-self-thought-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.db"
        self.store = InjectionControlStore(self.path)
        self.identity = {"owner_id": "synthetic-owner", "model_id": "synthetic-model"}

    def rows(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute(sql, args).fetchall()

    def commit(self, **overrides):
        fields = dict(self.identity, scope="self_thought", operation="set", target_mode="enabled",
                      wake_id="synthetic-wake", wake_seq=1, expected_row_version=0,
                      expected_active_revision=None)
        fields.update(overrides)
        return self.store.commit_revision(**fields)

    def test_default_adds_only_one_identity_scoped_row_without_rewriting_old_rows(self):
        self.store.ensure_state(**self.identity)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("DELETE FROM injection_control_state WHERE scope='self_thought'")
            connection.execute("UPDATE injection_control_state SET mode='paused',row_version=7 WHERE scope='learning_memory'")
            connection.commit()
        original = self.rows("SELECT * FROM injection_control_state ORDER BY scope")
        schema = self.rows("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
        self.store.ensure_state(**self.identity)
        self.assertEqual(original, self.rows("SELECT * FROM injection_control_state WHERE scope!='self_thought' ORDER BY scope"))
        self.assertEqual(schema, self.rows("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name"))
        self.assertEqual([("hard_off", None, 0)], self.rows(
            "SELECT mode,active_revision_id,row_version FROM injection_control_state WHERE scope='self_thought'"))
        self.store.ensure_state(**self.identity)
        self.assertEqual(len(INJECTION_SCOPES), len(self.rows("SELECT * FROM injection_control_state")))

    def test_existing_scope_defaults_unchanged_and_new_control_does_not_turn_off_identity(self):
        states = self.store.status(**self.identity)["scopes"]
        for scope in INJECTION_SCOPES:
            self.assertEqual("hard_off" if scope in {"self_thought", "hallucination_vault"} else "enabled",
                             states[scope]["mode"])
        enabled = self.commit()
        disabled = self.commit(target_mode="hard_off", expected_row_version=1,
                               expected_active_revision=enabled["revision_id"])
        self.assertEqual("enabled", self.store.effective_mode(**self.identity, scope="self_model"))
        self.assertEqual("hard_off", self.store.effective_mode(**self.identity, scope="self_thought"))
        self.assertEqual("next_real_wake", disabled["takes_effect"])
        self.assertTrue(disabled["storage_and_explicit_query_unchanged"])

    def test_clear_returns_to_off_rollback_is_scoped_and_old_candidates_remain(self):
        pending = self.store.propose_mode(**self.identity, scope="self_thought", target_mode="enabled",
            reason="Synthetic legacy candidate.", wake_id="synthetic-previous", wake_seq=1,
            expected_row_version=0, expected_active_revision=None)
        enabled = self.commit(expected_row_version=1)
        cleared = self.commit(operation="clear", target_mode=None, expected_row_version=2,
                              expected_active_revision=enabled["revision_id"])
        self.assertEqual("hard_off", cleared["mode"])
        rolled = self.commit(operation="rollback", target_mode=None, expected_row_version=3,
            expected_active_revision=cleared["revision_id"], target_revision_id=enabled["revision_id"])
        self.assertEqual("enabled", rolled["mode"])
        self.assertEqual([("pending",)], self.rows("SELECT status FROM injection_control_candidates WHERE candidate_id=?",
                                                  (pending["candidate_id"],)))
        with self.assertRaisesRegex(InjectionControlError, "rollback_target_not_found"):
            self.commit(model_id="synthetic-other", operation="rollback", target_mode=None,
                        target_revision_id=enabled["revision_id"])

    def test_explicit_stale_cas_and_non_ai_actor_do_not_change_setting(self):
        enabled = self.commit()
        before = self.rows("SELECT * FROM injection_control_revisions")
        for overrides, error in [({}, "injection_control_version_conflict"),
                                 ({"expected_row_version": 1}, "active_injection_revision_conflict"),
                                 ({"actor": "human"}, "ai_authorship_required")]:
            with self.subTest(error=error), self.assertRaisesRegex(InjectionControlError, error):
                self.commit(**overrides)
        self.assertEqual(before, self.rows("SELECT * FROM injection_control_revisions"))
        self.assertEqual("enabled", self.store.effective_mode(**self.identity, scope="self_thought"))
        self.assertEqual("hard_off", self.store.effective_mode(owner_id="synthetic-other", model_id=self.identity["model_id"], scope="self_thought"))

    def test_help_and_receipt_offer_optional_example_without_creating_authored_content(self):
        manual = self.store.manual(**self.identity)["self_thought"]
        self.assertEqual(SELF_THOUGHT_OPTIONAL_NOTICE, manual["notice"])
        self.assertEqual("next_real_wake", manual["takes_effect"])
        self.assertIn("修改开关模式", manual["takes_effect_meaning"])
        self.assertNotIn("optional_entry_example", manual)
        enabled = self.commit()
        guide = enabled["self_thought"]
        self.assertEqual(SELF_THOUGHT_ENABLED_NOTICE, guide["notice"])
        self.assertEqual("next_real_wake", guide["takes_effect"])
        self.assertIn("若本轮开始前 mode 已是 enabled", guide["takes_effect_meaning"])
        self.assertEqual({"$st_entry": "thought_definition/v1", "thought": "假设正文输出内容占位",
                          "definition": "假设正文输出内容占位"}, guide["optional_entry_example"])
        self.assertIn("不写thought", guide["entry_guide"])
        self.assertEqual([], self.rows("SELECT name FROM sqlite_master WHERE name='self_model_revisions'"))
        self.assertIn("self_thought 为 hard_off", self.store.manual(**self.identity)["direct_actions"]["clear"])

    def test_global_off_still_wins_without_erasing_enabled_choice(self):
        self.commit(scope="global", target_mode="hard_off")
        enabled = self.commit()
        self.assertEqual("enabled", enabled["mode"])
        self.assertIn("全局自动注入仍关闭", enabled["self_thought"]["global_status"])
        self.assertEqual("hard_off", self.store.effective_mode(**self.identity, scope="self_thought"))
        self.assertEqual("enabled", self.store.status(**self.identity)["scopes"]["self_thought"]["mode"])


if __name__ == "__main__":
    unittest.main()
