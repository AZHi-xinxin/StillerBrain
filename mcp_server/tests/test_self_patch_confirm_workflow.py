"""Synthetic author flow through the real compact dispatcher and public facade."""
import asyncio
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP
from mcp_server.compact_tool_dispatch import install_compact_tool_dispatch
from mcp_server.public_contract import PUBLIC_ACTIVATE_INPUT_SCHEMA, PUBLIC_SUBMIT_INPUT_SCHEMA
from mcp_server.tests import test_public_tools_v5 as fixtures


class PatchConfirmFacadeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('offline only')))
        self.f = fixtures.PublicFacadeV9Tests(methodName='runTest')
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.wake('synthetic-single-turn')
        self.f.advance_to_body()
        self.mcp = FastMCP('synthetic-patch-confirm')
        for name, schema in (
            ('submit_self_model_candidate', PUBLIC_SUBMIT_INPUT_SCHEMA),
            ('activate_self_model_candidate', PUBLIC_ACTIVATE_INPUT_SCHEMA),
        ):
            self.mcp.add_tool(getattr(self.f.service, name), name=name)
            self.mcp._tool_manager.get_tool(name).parameters = deepcopy(schema)
        install_compact_tool_dispatch(self.mcp)

    def call(self, action, arguments):
        return asyncio.run(self.mcp._tool_manager.call_tool(
            'stbrain_manage', {'action': action, 'arguments': arguments}))

    def candidate_content(self, result):
        return json.loads(self.f.candidate(result['candidate_id'])['content_json'])

    def activate_initial(self, content):
        submitted = self.call('submit', {'content': content})
        self.assertEqual('pending', submitted['decision'])
        result = self.call('confirm_candidate', {
            'candidate_id': submitted['candidate_id'], 'ai_confirmation': True})
        self.assertEqual('activate', result['decision'], result)
        return result

    def test_single_turn_submit_and_explicit_confirmation(self):
        content = {'正文': ['合成原文', {'保留': 3}]}
        submitted = self.call('submit', {'content': content})
        self.assertEqual('candidate_review', submitted['state']['stage'])
        self.assertNotIn('next_real_wake_required', submitted)
        self.assertEqual('是否确认更改？更改后此版本自我定义将每轮注入上下文', submitted['confirmation_prompt'])
        self.assertIsNone(self.f.service.store.active_revision(self.f.service.model_id))
        option = next(x for x in submitted['next_calls']
                      if x['arguments']['action'] == 'confirm_candidate')
        self.assertEqual(['ai_confirmation'], option['fill_required'])
        args = deepcopy(option['arguments'])
        args['arguments']['ai_confirmation'] = True
        result = self.call(**args)
        self.assertEqual('activate', result['decision'], result)
        self.assertEqual(content, json.loads(self.f.service.store.active_revision(self.f.service.model_id)['content_json']))

    def test_decline_retains_draft_then_patch_and_confirm_same_turn(self):
        content = {'正文': ['第一条', '第二条'], '未修改': '长原文' * 1000}
        first = self.call('submit', {'content': content})
        declined = self.call('confirm_candidate', {'candidate_id': first['candidate_id'], 'ai_confirmation': False})
        self.assertEqual('body_draft', declined['state']['stage'], declined)
        self.assertEqual(first['candidate_id'], declined['state']['current_candidate_id'])
        self.assertIsNone(self.f.service.store.active_revision(self.f.service.model_id))
        change = self.call('patch', {'basis_candidate_id': first['candidate_id'], 'operations': [
            {'op': 'insert', 'path': '/正文', 'index': 1, 'value': '中间新增'},
            {'op': 'text_replace', 'path': '/正文/2', 'old': '第二', 'new': '末尾'},
        ]})
        self.assertEqual('pending', change['decision'], change)
        self.assertEqual({'正文': ['第一条', '中间新增', '末尾条'], '未修改': content['未修改']}, self.candidate_content(change))
        self.assertNotIn(content['未修改'], json.dumps(change, ensure_ascii=False))
        result = self.call('confirm_candidate', {'candidate_id': change['candidate_id'], 'ai_confirmation': True})
        self.assertEqual('activate', result['decision'], result)

    def test_patch_live_preserves_definition_and_unmentioned_values(self):
        content = {'条目': ['完整定义'], '未提到': {'a': [1, False, None]}}
        active = self.activate_initial(content)
        result = self.call('patch', {'basis_revision_id': active['revision_id'], 'operations': [
            {'op': 'set_thought', 'path': '/条目/0', 'value': '假设正文输出内容占位'}]})
        self.assertEqual('pending', result['decision'], result)
        value = self.candidate_content(result)
        self.assertEqual(content['未提到'], value['未提到'])
        self.assertEqual('完整定义', value['条目'][0]['definition'])
        self.assertEqual('假设正文输出内容占位', value['条目'][0]['thought'])
        self.assertEqual(content, json.loads(self.f.service.store.active_revision(self.f.service.model_id)['content_json']))

    def test_invalid_or_stale_patch_has_no_partial_write(self):
        active = self.activate_initial({'rows': ['keep']})
        before = self.f.service.module_one_status()['state']
        samples = [
            {'operations': [{'op': 'remove', 'path': '/rows/0'}]},
            {'basis_revision_id': active['revision_id'], 'basis_candidate_id': 'not-current',
             'operations': [{'op': 'remove', 'path': '/rows/0'}]},
            {'basis_revision_id': 'stale-revision', 'operations': [{'op': 'remove', 'path': '/rows/0'}]},
            {'basis_revision_id': active['revision_id'], 'operations': [
                {'op': 'replace', 'path': '/rows/0', 'value': 'should-not-save'},
                {'op': 'remove', 'path': '/rows/4'}]},
        ]
        for args in samples:
            with self.subTest(fields=list(args)):
                result = self.call('patch', args)
                self.assertFalse(result['state_changed'], result)
                self.assertEqual(before, self.f.service.module_one_status()['state'])
                self.assertEqual({'rows': ['keep']}, json.loads(self.f.service.store.active_revision(self.f.service.model_id)['content_json']))

    def test_missing_or_non_boolean_confirmation_never_activates(self):
        first = self.call('submit', {'content': ['合成']})
        before = self.f.service.module_one_status()['state']
        for extra in ({}, {'ai_confirmation': 'true'}, {'ai_confirmation': 1}):
            result = self.call('confirm_candidate', {'candidate_id': first['candidate_id'], **extra})
            self.assertEqual('reject', result['decision'])
            self.assertEqual(before, self.f.service.module_one_status()['state'])
        self.assertIsNone(self.f.service.store.active_revision(self.f.service.model_id))

    def test_patch_discovery_preserves_basis_rule_in_flat_and_legacy_forms(self):
        detail = asyncio.run(self.mcp._tool_manager.call_tool('stbrain_tools', {'action': 'patch'}))
        args = {'basis_revision_id': 'rev-synthetic', 'operations': [{'op': 'remove', 'path': '/x'}]}
        for body in (args, {'payload': args}):
            self.assertEqual([], list(Draft202012Validator(detail['arguments_schema']).iter_errors(body)))
        bad = {'basis_candidate_id': 'candidate-other', **args}
        for body in (bad, {'payload': bad}):
            self.assertTrue(list(Draft202012Validator(detail['arguments_schema']).iter_errors(body)))


if __name__ == '__main__':
    unittest.main()
