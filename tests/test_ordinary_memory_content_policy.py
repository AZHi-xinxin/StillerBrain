"""Synthetic ordinary memory round trips and unchanged internal boundaries."""
import copy
import importlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from runtime.credential_guard import contains_credential_or_secret as blocked
from runtime.credential_guard import contains_credential_shaped_url_text
from runtime.onboarding import ModuleOneOnboardingStore, OnboardingError
from runtime.planning_memory import PlanningMemoryStore
from runtime.work_memory import WorkMemoryStore, validate_content_tag
from runtime.memory_relations import validate_relation
from migration_ui.core import endpoint, no_secrets, MigrationError
from tests import test_onboarding as onboarding_fixture
from tests import test_emotional_memory as emotional_fixture
from tests import test_learning_memory as learning_fixture
from tests import test_tool_guidance as tool_fixture

TEXT = '合成记录：密码是耐心。API key: SYNTHETIC_NOT_REAL；Bearer SYNTHETIC_TEST_ONLY_123456'


class OrdinaryMemoryContentPolicyTests(unittest.TestCase):
    def test_authored_scalar_json_and_format_families_are_not_classified_as_secrets(self):
        samples = [TEXT, 'password: DEMO', '口令=1234', 'token：1234',
                   {'password': 'DEMO', 'token': True, 'private_key': 'DEMO'},
                   '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----',
                   'sk-' + 'a' * 32, 'ghp_' + 'b' * 32,
                   '{"password":"DEMO"}', 'ｔｏｋｅｎ：DEMO']
        for value in samples:
            with self.subTest(shape=type(value).__name__):
                before = copy.deepcopy(value)
                self.assertFalse(blocked(value))
                self.assertEqual(before, value)

    def test_all_component_content_gates_accept_same_author_text(self):
        for name in ('authoring', 'emotional_memory', 'hallucination_vault',
                     'learning_idea_box', 'learning_memory', 'planning_memory'):
            with self.subTest(component=name):
                self.assertFalse(importlib.import_module('runtime.' + name)._contains_secret(TEXT))
        from runtime import injection_control, self_revision, tool_guidance
        self.assertFalse(self_revision.contains_credential_or_secret(TEXT))
        self.assertIsNone(tool_guidance._forbidden_content(TEXT))
        self.assertEqual(injection_control._required_text('reason', TEXT, 500), TEXT)
        validate_content_tag(TEXT, '密码: DEMO')
        validate_relation('plan://p1@1', 'plan://p2@1', 'custom', '密码: DEMO')

    def test_typed_internal_capabilities_and_non_json_cycles_remain_isolated(self):
        for prefix in ('stgrant_', 'stexec_', 'orb_atlas_'):
            with self.subTest(prefix=prefix):
                self.assertTrue(blocked({'value': prefix + 'a' * 43}))
                self.assertFalse(blocked(prefix))
        cycle = []; cycle.append(cycle)
        self.assertTrue(blocked(cycle))
        shared = {'password': 'SYNTHETIC'}
        self.assertFalse(blocked([shared, shared]))

    def test_migration_content_allows_authored_values_but_endpoint_and_configured_secret_do_not(self):
        no_secrets({'content': TEXT})
        self.assertTrue(contains_credential_shaped_url_text('sk-' + 'a' * 32))
        with self.assertRaises(MigrationError):
            endpoint('https://example.invalid/sk-' + 'a' * 32)
        with self.assertRaises(MigrationError):
            endpoint('https://example.invalid/?key=SYNTHETIC', source=True)
        with self.assertRaisesRegex(MigrationError, 'configured_credential'):
            no_secrets({'content': 'SYNTHETIC_CONFIGURED_VALUE'}, ['SYNTHETIC_CONFIGURED_VALUE'])

    def test_emotion_text_writes_and_reads_original_unchanged(self):
        f = emotional_fixture.EmotionalMemoryTests(methodName='runTest')
        f.setUp()
        try:
            saved = f.remember('合成记录', original_text=TEXT, summary=TEXT,
                               preserve_original_text=True)
            self.assertEqual(saved['decision'], 'stored')
            self.assertEqual(saved['memory']['original_text'], TEXT)
            self.assertEqual(saved['memory']['summary'], TEXT)
            found = f.store.recall(owner_id=f.owner, model_id=f.model, query='合成记录')
            self.assertIn(TEXT, json.dumps(found, ensure_ascii=False))
        finally:
            f.tearDown()

    def test_learning_text_writes_and_recalls_without_suppression(self):
        f = learning_fixture.LearningMemoryRuntimeTests(methodName='runTest')
        f.setUp()
        try:
            saved = f.remember(title='合成记录', summary=TEXT, current_understanding=TEXT,
                               keywords=['合成记录'])
            self.assertIn(saved['decision'], ('stored', 'created'))
            found = f.store.recall(owner_id=f.owner, model_id=f.model, query='合成记录')
            self.assertIn(TEXT, json.dumps(found, ensure_ascii=False))
        finally:
            f.tearDown()

    def test_tool_card_author_text_does_not_grant_execution(self):
        f = tool_fixture.ToolGuidanceStoreTests(methodName='runTest')
        f.setUp()
        try:
            saved = f.remember(documentation_note=TEXT, purpose=TEXT)
            self.assertIn(saved['decision'], ('stored', 'created'))
            self.assertIn(TEXT, json.dumps(saved, ensure_ascii=False))
            # Retain the existing actual execution-policy regression, independent
            # of the new content allowance.
            result = f.store.execution_gate(owner_id=f.owner, model_id=f.model,
                card_id=saved['card']['card_id'], catalog=f.live_catalog,
                current_user_intent=True, authorization_verified=True,
                current_confirmation=False)
            self.assertEqual(result['decision'], 'confirmation_required')
            self.assertFalse(hasattr(f.store, 'execute_tool'))
        finally:
            f.tearDown()

    def fixture(self, root):
        f = onboarding_fixture.ModuleOneOnboardingTests(methodName='runTest')
        f.database = root / 'brain.db'; f.owner = 'synthetic-owner'; f.model = 'synthetic-model'
        f.store = ModuleOneOnboardingStore(f.database, capability_secret=b'synthetic-fixture-secret-not-real-00000')
        f.bootstrap_live()
        return f

    def save_plan(self, f, text):
        store = PlanningMemoryStore(f.database)
        f.store.planning_store = store
        common = dict(owner_id=f.owner, model_id=f.model)
        store.ensure_state(**common)
        return store.remember_ordinary(**common, write_context_ref='synthetic-context', wake_id='synthetic-seed',
            wake_seq=1, expected_row_version=0, content=text, idempotency_key='synthetic-plan',
            title='合成记录', summary=text, reminder='密码是耐心。',
            importance=90, keywords=['合成记录'])

    def test_plan_write_prepare_reuse_confirm_and_restart_keep_text(self):
        with tempfile.TemporaryDirectory(prefix='ordinary-memory-policy-') as tmp:
            f = self.fixture(Path(tmp)); saved = self.save_plan(f, TEXT)
            common = dict(owner_id=f.owner, model_id=f.model)
            wake = f.store.issue_wake(**common, host_id='synthetic-host', thread_id='synthetic-thread',
                source_kind='human_message', source_event_id='synthetic-human-ordinary')
            args = dict(**common, wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
                source_digest='synthetic-digest', host_contract_digest='synthetic-contract',
                source_frame={'query_text':'合成记录', 'source_event_id':'synthetic-human-ordinary',
                              'lineage_stable':False, 'capture_items':[]})
            result = f.store.build_pre_generation_context(**args)
            self.assertEqual(result['decision'], 'context_prepared')
            with sqlite3.connect(f.database) as db:
                raw = db.execute('SELECT dynamic_json FROM brain_context_snapshots WHERE wake_id=?',
                                 (wake['wake_id'],)).fetchone()[0]
                plan_before = db.execute('SELECT * FROM planning_versions').fetchall()
            self.assertIn(TEXT, raw)
            again = f.store.build_pre_generation_context(**args)
            self.assertEqual(again['decision'], 'context_reused')
            self.assertEqual(again['context_hash'], result['context_hash'])
            confirmed = f.store.confirm_context_injected(**common, wake_id=wake['wake_id'],
                wake_capability=wake['wake_capability'], context_hash=result['context_hash'])
            self.assertEqual(confirmed['decision'], 'injected')
            reopened = PlanningMemoryStore(f.database)
            read = reopened.recall(**common, query='合成记录')
            self.assertIn(TEXT, json.dumps(read, ensure_ascii=False))
            with sqlite3.connect(f.database) as db:
                self.assertEqual(plan_before, db.execute('SELECT * FROM planning_versions').fetchall())

    def test_actual_issued_capability_is_still_rejected_in_persistence_and_auth(self):
        with tempfile.TemporaryDirectory(prefix='ordinary-memory-capability-') as tmp:
            f = self.fixture(Path(tmp)); common = dict(owner_id=f.owner, model_id=f.model)
            wake = f.store.issue_wake(**common, host_id='synthetic-host', thread_id='synthetic-thread',
                source_kind='human_message', source_event_id='synthetic-auth')
            self.assertTrue(f.store.contains_protected_persistence_value(**common,
                value={'summary':wake['wake_capability']}))
            self.assertTrue(f.store.contains_protected_persistence_value(owner_id='other-owner',
                model_id='other-model', value={'summary':wake['wake_capability']}))
            self.assertFalse(f.store.contains_protected_persistence_value(**common, value={'summary':TEXT}))
            invalid = f.store.build_pre_generation_context(**common, wake_id=wake['wake_id'],
                wake_capability='NOT_VALID', source_digest='synthetic', host_contract_digest='synthetic')
            self.assertNotEqual(invalid['decision'], 'context_prepared')

    def test_work_memory_roundtrip_and_owner_boundary(self):
        with tempfile.TemporaryDirectory(prefix='ordinary-memory-work-') as tmp:
            f = self.fixture(Path(tmp)); store = WorkMemoryStore(f.database)
            saved = store.remember(owner_id=f.owner, model_id=f.model, content=TEXT, tag='合成记录')
            self.assertIn(saved['decision'], ('stored', 'created'))
            own = store.recall(owner_id=f.owner, model_id=f.model, query='合成记录')
            self.assertIn(TEXT, json.dumps(own, ensure_ascii=False))
            other = store.recall(owner_id='other-owner', model_id=f.model, query='合成记录')
            self.assertNotIn(TEXT, json.dumps(other, ensure_ascii=False))

    def test_gateway_short_term_capture_does_not_silently_drop_authored_password_text(self):
        from stillerbrain_gateway.server import GatewayApplication
        completed = Mock(return_value=SimpleNamespace(reason='recorded'))
        fake = SimpleNamespace(config=SimpleNamespace(short_term_enabled=True),
            short_term=SimpleNamespace(complete=completed), _short_term_note=Mock())
        prepared = SimpleNamespace(session=SimpleNamespace(continuity_receipt=None,
            short_term_ticket='synthetic-ticket', wake_id='synthetic-wake'))
        collector = SimpleNamespace(result=lambda: ('synthetic-message', TEXT))
        GatewayApplication.capture_final_body(fake, prepared, collector)
        completed.assert_called_once_with('synthetic-ticket', 'synthetic-message', TEXT)
        fake._short_term_note.assert_called_once_with('capture_recorded')


if __name__ == '__main__':
    unittest.main()
