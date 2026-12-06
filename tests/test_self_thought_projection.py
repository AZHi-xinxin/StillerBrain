"""Optional author-entry projection: synthetic JSON and temporary databases only."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from runtime.self_content import project_thought_entries, stable_view
from runtime.facet_recall import DEFAULT_POLICY, facet_body, facet_summary, recall_facets, select_facets
from runtime.recall_projection import estimate_dynamic, project_dynamic
from runtime.onboarding import ModuleOneOnboardingStore, CONTEXT_LAYOUT_CONTRACT, _canonical, _sha256
from mcp_server.service import SelfModelAccessService
from tests import test_onboarding as fixtures


def pair(thought='THOUGHT', definition='DEFINITION', **extra):
    return {'$st_entry': 'thought_definition/v1', 'thought': thought, 'definition': definition, **extra}


class EntryProjectionTests(unittest.TestCase):
    def test_each_pair_stays_local_and_definition_occurs_once_in_canonical_wire(self):
        source = [pair('T1', 'D1'), 'ordinary', pair('T2', 'D2')]
        before = deepcopy(source)
        projected = project_thought_entries(source, enabled=True)
        self.assertEqual([[{'自我定义的思考': 'T1'}, {'对应定义': 'D1'}], 'ordinary',
                          [{'自我定义的思考': 'T2'}, {'对应定义': 'D2'}]], projected)
        wire = _canonical(projected)
        self.assertLess(wire.index('T1'), wire.index('D1'))
        self.assertLess(wire.index('D1'), wire.index('ordinary'))
        self.assertLess(wire.index('ordinary'), wire.index('T2'))
        self.assertLess(wire.index('T2'), wire.index('D2'))
        self.assertEqual(1, wire.count('D1'))
        self.assertEqual(before, source)

    def test_off_only_removes_recognized_thought_and_keeps_nested_extra_values(self):
        source = pair({'not_limited': [False, 0, 'T']}, {'nested': [None, 'D']},
                      title='author title', extra={'a': pair('inner T', 'inner D')})
        before = deepcopy(source)
        self.assertEqual([{'定义': {'nested': [None, 'D']}},
                          {'title': 'author title', 'extra': {'a': [{'定义': 'inner D'}]}}],
                         project_thought_entries(source, enabled=False))
        self.assertEqual(before, source)

    def test_empty_missing_and_arbitrary_json_thought_are_optional(self):
        for empty in (None, '', ' \n\t ', [], {}):
            with self.subTest(empty=empty):
                self.assertEqual([{'定义': None}], project_thought_entries(pair(empty, None), enabled=True))
        without = pair(); del without['thought']
        self.assertEqual([{'定义': 'DEFINITION'}], project_thought_entries(without, enabled=True))
        for content in (False, 0, ['x', {'y': 1}], {'free': 'value'}):
            with self.subTest(content=content):
                self.assertEqual([{'自我定义的思考': content}, {'对应定义': 'DEFINITION'}],
                                 project_thought_entries(pair(content), enabled=True))

    def test_unknown_incomplete_and_ordinary_json_remain_unchanged(self):
        values = [None, False, 12, '思考：ordinary string 定义：not parsed',
                  {'thought': 'normal author field', 'definition': 'normal author field'},
                  {'$st_entry': 'thought_definition/v2', 'thought': 'unknown', 'definition': 'D'},
                  {'$st_entry': 'thought_definition/v1', 'thought': 'incomplete'},
                  ['plain', {'name': 'ordinary', 'list': []}]]
        for source in values:
            for enabled in (False, True):
                with self.subTest(source=source, enabled=enabled):
                    self.assertEqual(source, project_thought_entries(source, enabled=enabled))

    def test_top_level_pair_is_recognized_before_framework_parts(self):
        source = pair('TOP THOUGHT', 'TOP DEFINITION', authored_extra='extra')
        projected = stable_view(source, thought_enabled=True)
        self.assertEqual([{'自我定义的思考': 'TOP THOUGHT'}, {'对应定义': 'TOP DEFINITION'}, {'authored_extra': 'extra'}],
                         projected['active_identity_capsule'])
        self.assertNotIn('$st_entry', projected)
        self.assertEqual([{'定义': 'TOP DEFINITION'}, {'authored_extra': 'extra'}],
                         stable_view(source, thought_enabled=False)['active_identity_capsule'])

    def test_old_author_content_has_identical_stable_bytes_when_enabled_or_disabled(self):
        for content in (fixtures.model_content(), 'plain', ['one', {'a': 2}], None):
            expected = _canonical(stable_view(content, {'selected': 'text'}))
            for enabled in (False, True):
                self.assertEqual(expected, _canonical(stable_view(content, {'selected': 'text'}, thought_enabled=enabled)))

    def test_root_framework_keys_do_not_become_pair_extras_but_nested_names_survive(self):
        metadata = {'schema_version': 'SYNTHETIC SCHEMA', 'anchor_references': ['SYNTHETIC REF'],
                    'facet_recall': {'budget_tokens': 9}, 'facets': {'unselected': 'FULL UNSELECTED'}}
        source = {**pair('ROOT T', 'ROOT D', extra='AUTHOR EXTRA'), **metadata}
        before = deepcopy(source)
        for enabled in (False, True):
            result = stable_view(source, {'selected': 'SELECTED ONLY'}, thought_enabled=enabled)
            capsule = ([{'自我定义的思考': 'ROOT T'}, {'对应定义': 'ROOT D'}, {'extra': 'AUTHOR EXTRA'}]
                       if enabled else [{'定义': 'ROOT D'}, {'extra': 'AUTHOR EXTRA'}])
            self.assertEqual(capsule, result['active_identity_capsule'])
            self.assertEqual({'selected': 'SELECTED ONLY'}, result['facets'])
            self.assertNotIn('FULL UNSELECTED', _canonical(result))
            self.assertNotIn('SYNTHETIC REF', _canonical(result))
            nested = stable_view({'active_identity_capsule': source}, thought_enabled=enabled)
            self.assertEqual({'extra': 'AUTHOR EXTRA', **metadata}, nested['active_identity_capsule'][-1])
        self.assertEqual(before, source)


class FacetProjectionTests(unittest.TestCase):
    def test_explicit_facet_projects_before_stringification_and_keeps_legacy_metadata_rules(self):
        source = pair('FULL T', 'FULL D', summary=pair('SUMMARY T', 'SUMMARY D'),
                      keywords=['topic'], custom={'body': 'extra'})
        on = json.loads(facet_body(source, thought_enabled=True))
        self.assertEqual([{'自我定义的思考': 'FULL T'}, {'对应定义': 'FULL D'}, {'custom': {'body': 'extra'}}], on)
        self.assertNotIn('FULL T', facet_body(source, thought_enabled=False))
        self.assertEqual([{'定义': 'SUMMARY D'}], json.loads(facet_summary(source, thought_enabled=False)))
        # Manual/exact callers did not request a projection.
        self.assertIn('$st_entry', facet_body(source))
        self.assertIn('FULL T', facet_body(source))

    def test_auto_full_summary_separator_and_compact_variants_use_the_same_mode(self):
        facets = {'full': pair('FULL T', 'FULL D', keywords=['trigger'], summary='full summary'),
                  'quiet': {'text': 'quiet body', 'summary': pair('SUMMARY T', 'SUMMARY D')},
                  'old': 'legacy no-summary body'}
        policy = {**DEFAULT_POLICY, 'semantic_enabled': False, 'summary_separator': pair('SEP T', 'SEP D')}
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                value = select_facets(facets, 'trigger', policy=policy, estimate=estimate_dynamic,
                                      thought_enabled=enabled)
                self.assertEqual({'full', 'old'}, set(value['facets']))
                self.assertEqual({'quiet'}, set(value['summaries']))
                for include_sources in (False, True):
                    wire = _canonical(project_dynamic({'self_facets': value}, include_sources=include_sources))
                    for thought in ('FULL T', 'SUMMARY T', 'SEP T'):
                        self.assertEqual(enabled, thought in wire)
                    for definition in ('FULL D', 'SUMMARY D', 'SEP D', 'legacy no-summary body'):
                        self.assertIn(definition, wire)

    def test_linked_facets_keep_order_and_hidden_thought_references_do_not_expand(self):
        facets = {'first': pair('[[facet:only_thought]]', 'definition [[facet:linked]]', summary='first'),
                  'linked': {'text': pair('LINK T', 'LINK D'), 'summary': 'linked'},
                  'only_thought': {'text': 'private-linked-body', 'summary': 'public-summary'}}
        off = select_facets(facets, 'first', policy={**DEFAULT_POLICY, 'semantic_enabled': False},
                            estimate=estimate_dynamic, thought_enabled=False)
        self.assertEqual({'first', 'linked'}, set(off['facets']))
        self.assertEqual('public-summary', off['summaries']['only_thought'])
        self.assertNotIn('LINK T', _canonical(off))

    def test_semantic_document_and_final_payload_are_projected_without_external_worker(self):
        from runtime.semantic_retrieval import Result
        source = {'facet': {'text': pair('DOC T', 'DOC D'), 'summary': pair('SUM T', 'SUM D')}}
        with patch('runtime.facet_recall.dense.search', return_value=Result('ready', {'facet': 1.0})) as search:
            result = recall_facets(source, 'synthetic question', policy=DEFAULT_POLICY, database='/tmp/unused-synthetic',
                                   owner_id='o', model_id='m', estimate=estimate_dynamic, thought_enabled=False)
        self.assertNotIn('DOC T', str(search.call_args.kwargs['documents']))
        self.assertNotIn('SUM T', str(search.call_args.kwargs['documents']))
        self.assertIn('DOC D', _canonical(result))
        self.assertFalse(search.call_args.kwargs['explicit_wait'])


class SnapshotProjectionTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ModuleOneOnboardingTests(methodName='runTest')
        self.f.setUp(); self.addCleanup(self.f.tearDown)
        self.content = fixtures.model_content('thought-synthetic')
        self.content.update(boot_anchor=pair('BOOT T', 'BOOT D'),
                            active_identity_capsule=[pair('CAP T', 'CAP D'), 'ordinary'],
                            custom=pair('EXTRA T', 'EXTRA D'),
                            facets={'selected': pair('FACET T', 'FACET D', keywords=['trigger'], summary='short'),
                                    'quiet': {'text': 'quiet', 'summary': pair('SUMMARY T', 'SUMMARY D')}},
                            facet_recall={**DEFAULT_POLICY, 'semantic_enabled': False})
        original = self.f.candidate_payload
        def authored(*args, **kwargs):
            value = original(*args, **kwargs); value['content'] = deepcopy(self.content); return value
        self.f.candidate_payload = authored
        self.f.bootstrap_live()
        self.scope = dict(owner_id=self.f.owner, model_id=self.f.model)
        self.seq = 100

    def mode(self, enabled):
        control = self.f.store.injection_control_store
        state = control.status(**self.scope)['scopes']['self_thought']
        self.seq += 1
        return control.commit_revision(**self.scope, scope='self_thought', operation='set',
            target_mode='enabled' if enabled else 'hard_off', wake_id=f'synthetic-mode-{self.seq}', wake_seq=self.seq,
            expected_row_version=state['row_version'], expected_active_revision=state['active_revision_id'])

    def prepare(self, event, *, split=False, explicit=False):
        wake = self.f.store.issue_wake(**self.scope, host_id='host:thought', thread_id='thread:thought',
            source_kind='human_message', source_event_id=event)
        args = dict(**self.scope, wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
                    source_digest=event, host_contract_digest='synthetic-contract', source_frame={'query_text': 'trigger'})
        if split:
            messages = [{'role': 'user', 'content': 'synthetic question'}]
            args['context_layout'] = {'contract': CONTEXT_LAYOUT_CONTRACT, 'insertion_rule': 'before-current-human',
                'human_message_index': 0, 'initial_message_count': 1, 'initial_messages_digest': _sha256(messages)}
        if explicit:
            args['facet_names'] = ['selected']
        result = self.f.store.build_pre_generation_context(**args)
        self.assertEqual('context_prepared', result['decision'])
        return args, result

    def exact(self):
        return self.f.store.read_active_self_model(**self.scope)['active']

    def test_default_off_keeps_definitions_and_original_exact_read_hash(self):
        original = self.exact()
        self.assertEqual(self.content, original['content'])
        _, result = self.prepare('default-off')
        for value in ('BOOT T', 'CAP T', 'EXTRA T', 'FACET T', 'SUMMARY T'):
            self.assertNotIn(value, result['message']['content'])
        for value in ('BOOT D', 'CAP D', 'EXTRA D', 'FACET D', 'SUMMARY D', 'ordinary'):
            self.assertIn(value, result['message']['content'])
        self.assertEqual(original, self.exact())
        service = SelfModelAccessService(self.f.store.self_store, **self.scope, onboarding=self.f.store)
        self.assertEqual(self.content, service.query_self_model(view='edit_basis')['result']['active']['content'])

    def test_same_wake_is_frozen_across_both_toggle_directions_and_restart(self):
        original = self.exact()
        args, off = self.prepare('off-freeze', split=True)
        self.mode(True)
        self.assertEqual(off['context_hash'], self.f.store.build_pre_generation_context(**args)['context_hash'])
        on_args, on = self.prepare('on-new', split=True)
        self.assertIn('CAP T', on['message']['content'])
        self.mode(False)
        restarted = ModuleOneOnboardingStore(self.f.database, capability_secret=self.f.store.capability_secret,
                                            wake_ttl_seconds=300, edit_challenge_ttl_seconds=300)
        again = restarted.build_pre_generation_context(**on_args)
        self.assertEqual('context_reused', again['decision'])
        self.assertEqual(on['context_bundle'], again['context_bundle'])
        self.assertEqual(on['context_hash'], again['context_hash'])
        _, next_off = self.prepare('off-again')
        self.assertNotIn('CAP T', next_off['message']['content'])
        self.assertEqual(original, self.exact())

    def test_explicit_and_automatic_facets_in_legacy_and_split_frames(self):
        self.mode(True)
        for split in (False, True):
            for explicit in (False, True):
                with self.subTest(split=split, explicit=explicit):
                    _, result = self.prepare(f'matrix-{split}-{explicit}', split=split, explicit=explicit)
                    wire = result['message']['content']
                    for marker in ('BOOT T', 'BOOT D', 'CAP T', 'CAP D', 'EXTRA T', 'EXTRA D', 'FACET T', 'FACET D'):
                        self.assertIn(marker, wire)
                    self.assertEqual(not explicit, 'SUMMARY T' in wire)
                    if split:
                        bundle = result['context_bundle']
                        merged = json.loads(bundle['stable_message']['content'])
                        if bundle['dynamic_message']:
                            merged.update(json.loads(bundle['dynamic_message']['content']))
                        self.assertEqual(json.loads(wire), merged)
                    self.assertNotIn('$st_entry', wire)

    def test_pinned_rebuild_and_both_dynamic_compact_views_keep_projected_pairs(self):
        self.mode(True)
        args, result = self.prepare('pin-source', split=True)
        with self.f.store._connect() as connection:
            snapshot = connection.execute('SELECT stable_json,dynamic_json FROM brain_context_snapshots WHERE wake_id=?',
                                          (args['wake_id'],)).fetchone()
        stable, dynamic = json.loads(snapshot[0]), json.loads(snapshot[1])
        for compact in (False, 1, 2):
            with patch('runtime.onboarding.pinned_context_text', return_value='SYNTHETIC PIN'), \
                 patch('runtime.onboarding.people_dynamic_text', return_value='SYNTHETIC PERSON'):
                message = self.f.store._context_message(stable=stable, dynamic=dynamic, compact=compact)
                bundle = self.f.store._context_bundle(stable=stable, dynamic=dynamic, message=message,
                    layout=args['context_layout'], wake={**self.scope, 'host_id': 'host:thought',
                        'thread_id': 'thread:thought', 'wake_id': args['wake_id']},
                    source_digest=args['source_digest'], host_contract_digest=args['host_contract_digest'], compact=compact)
            self.assertIn('CAP T', message['content'])
            self.assertIn('SYNTHETIC PIN', bundle['stable_message']['content'])
            self.assertIn('CAP T', bundle['stable_message']['content'])
            self.assertIn('FACET T', bundle['dynamic_message']['content'])
            self.assertIn('SYNTHETIC PERSON', bundle['dynamic_message']['content'])
            self.assertNotIn('$st_entry', str(bundle))

    def test_real_author_lifecycle_accepts_top_level_pair_empty_thought_and_no_pair(self):
        for source in (pair('TOP T', 'TOP D'), pair('', {'free': [None, False, 0]}), 'ordinary free string'):
            with self.subTest(source=source):
                f = fixtures.ModuleOneOnboardingTests(methodName='runTest')
                f.setUp(); self.addCleanup(f.tearDown)
                original = f.candidate_payload
                def authored(*args, **kwargs):
                    value = original(*args, **kwargs); value['content'] = deepcopy(source); return value
                f.candidate_payload = authored
                f.bootstrap_live()
                scope = dict(owner_id=f.owner, model_id=f.model)
                f.store.injection_control_store.commit_revision(**scope, scope='self_thought', operation='set',
                    target_mode='enabled', wake_id='synthetic-top-mode', wake_seq=100,
                    expected_row_version=0, expected_active_revision=None)
                wake = f.store.issue_wake(**scope, host_id='host:synthetic', thread_id='thread:synthetic',
                    source_kind='human_message', source_event_id='top-pair')
                prepared = f.store.build_pre_generation_context(**scope,
                    wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
                    source_digest='top-pair', host_contract_digest='synthetic-contract')
                self.assertEqual('context_prepared', prepared['decision'])
                self.assertEqual(project_thought_entries(source, enabled=True),
                                 json.loads(prepared['message']['content'])['active_identity_capsule'])
                self.assertEqual(source, f.store.read_active_self_model(**scope)['active']['content'])

    def test_root_pair_framework_facets_are_selected_once_and_never_in_capsule(self):
        source = pair('ROOT THOUGHT', 'ROOT DEFINITION', custom='ROOT EXTRA')
        source.update(schema_version='synthetic-only', anchor_references=['ROOT REFERENCE'],
            facet_recall={**DEFAULT_POLICY, 'semantic_enabled': False},
            facets={'selected': pair('SELECTED THOUGHT', 'SELECTED DEFINITION', keywords=['trigger'], summary='short'),
                    'quiet': {'text': 'UNSELECTED FULL BODY', 'summary': 'UNSELECTED SUMMARY'}})
        f = fixtures.ModuleOneOnboardingTests(methodName='runTest')
        f.setUp(); self.addCleanup(f.tearDown)
        original = f.candidate_payload
        def authored(*args, **kwargs):
            value = original(*args, **kwargs); value['content'] = deepcopy(source); return value
        f.candidate_payload = authored
        f.bootstrap_live()
        scope = dict(owner_id=f.owner, model_id=f.model)
        control = f.store.injection_control_store
        for enabled in (False, True):
            state = control.status(**scope)['scopes']['self_thought']
            control.commit_revision(**scope, scope='self_thought', operation='set',
                target_mode='enabled' if enabled else 'hard_off', wake_id=f'root-mode-{enabled}', wake_seq=100 + enabled,
                expected_row_version=state['row_version'], expected_active_revision=state['active_revision_id'])
            for explicit in (False, True):
                wake = f.store.issue_wake(**scope, host_id='host:synthetic', thread_id='thread:synthetic',
                    source_kind='human_message', source_event_id=f'root-facets-{enabled}-{explicit}')
                arguments = dict(**scope, wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
                    source_digest=f'root-facets-{enabled}-{explicit}', host_contract_digest='synthetic-contract',
                    source_frame={'query_text': 'trigger'})
                if explicit:
                    arguments['facet_names'] = ['selected']
                result = f.store.build_pre_generation_context(**arguments)
                self.assertEqual('context_prepared', result['decision'])
                wire = result['message']['content']; frame = json.loads(wire)
                self.assertEqual(1, wire.count('ROOT DEFINITION'))
                self.assertEqual(1, wire.count('SELECTED DEFINITION'))
                self.assertNotIn('UNSELECTED FULL BODY', wire)
                self.assertNotIn('ROOT REFERENCE', wire)
                self.assertEqual(not explicit, 'UNSELECTED SUMMARY' in wire)
                self.assertEqual(enabled, 'ROOT THOUGHT' in wire)
                self.assertEqual(enabled, 'SELECTED THOUGHT' in wire)
                capsule = _canonical(frame['active_identity_capsule'])
                self.assertNotIn('SELECTED', capsule)
                self.assertNotIn('facet', capsule)
                self.assertIn('ROOT EXTRA', capsule)
                self.assertEqual(source, f.store.read_active_self_model(**scope)['active']['content'])


if __name__ == '__main__':
    unittest.main()
