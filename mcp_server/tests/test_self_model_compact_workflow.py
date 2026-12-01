"""Synthetic module-one calls reproduce argument retries without live data."""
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
from runtime.compact_tool_routes import CompactRouteError, resolve_compact_action
from runtime.execution_binding import canonical_hash


class CompactSelfWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('offline only')))
        self.f = fixtures.PublicFacadeV9Tests(methodName='runTest')
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.wake('synthetic-author')
        self.f.advance_to_body()
        self.mcp = FastMCP('synthetic-self-workflow')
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

    def detail(self, action):
        return asyncio.run(self.mcp._tool_manager.call_tool('stbrain_tools', {'action': action}))

    def test_observed_submit_spellings_and_flat_body_have_identical_canonical_hash(self):
        body = {'content': {'自写段落': ['自己选择', 1, None]}, 'reason': '合成理由'}
        variants = [
            ('submit_self_model_candidate', {'intent': 'submit_candidate', 'payload': body}),
            ('submit_candidate', {'intent': 'submit_candidate', 'payload': body}),
            ('submit', {'intent': 'submit', 'payload': body}),
            ('submit', body),
        ]
        expected = {'intent': 'submit', 'payload': body}
        for action, args in variants:
            with self.subTest(action=action, fields=list(args)):
                before = deepcopy(args)
                tool, normalized = resolve_compact_action({'action': action, 'arguments': args})
                self.assertEqual('submit_self_model_candidate', tool)
                self.assertEqual(canonical_hash(expected), canonical_hash(normalized))
                self.assertEqual(before, args)
                self.assertEqual([], list(Draft202012Validator(PUBLIC_SUBMIT_INPUT_SCHEMA).iter_errors(normalized)))
        result = self.call(*variants[0])
        self.assertEqual('pending', result['decision'])
        self.assertEqual(body['content'], json.loads(self.f.candidate(result['candidate_id'])['content_json']))

    def test_observed_activation_formats_normalize_to_same_exact_fields(self):
        body = {'candidate_id': 'candidate:synthetic', 'expected_active_revision': None, 'ai_confirmation': True}
        for args in (body, {'intent': 'activate_candidate', **body},
                     {'intent': 'activate_candidate', 'payload': body}, {'payload': body}):
            with self.subTest(fields=list(args)):
                _, normalized = resolve_compact_action({'action': 'activate_candidate', 'arguments': args})
                self.assertEqual(body, normalized)

    def test_flat_discovery_contracts_and_errors_are_action_specific(self):
        for action, args, required in (
            ('submit', {'content': ['自己写']}, ['content']),
            ('accept_review', {'ai_confirmation': True}, ['ai_confirmation']),
            ('confirm_edit', {'challenge_id': 'synthetic', 'ai_confirmation': True}, ['challenge_id', 'ai_confirmation']),
        ):
            with self.subTest(action=action):
                detail = self.detail(action)
                schema = detail['preferred_arguments_schema']
                self.assertEqual(required, schema['required'])
                self.assertEqual([], list(Draft202012Validator(schema).iter_errors(args)))
                self.assertNotIn('payload', schema['properties'])
                self.assertEqual([], list(Draft202012Validator(detail['arguments_schema']).iter_errors(args)))
                self.assertEqual([], list(Draft202012Validator(detail['arguments_schema']).iter_errors({'payload': args})))
                self.assertTrue(list(Draft202012Validator(detail['arguments_schema']).iter_errors({**args, 'payload': args})))
        denied = self.call('submit_self_model_candidate', {'intent': 'submit', 'payload': {'reason': 'PRIVATE_SENTINEL'}})
        self.assertEqual('compact_action_arguments_invalid', denied['reason_code'])
        self.assertEqual(['content'], denied['required_arguments'])
        self.assertIn('content', denied['argument_fields'])
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(denied))

    def test_empty_body_aliases_keep_optional_binding_metadata(self):
        for action in ('begin_edit', 'cancel_edit', 'acknowledge'):
            with self.subTest(action=action):
                args = {'write_context_ref': 'synthetic-ref', 'expected_row_version': 1}
                detail = self.detail(action)
                for schema in (detail['arguments_schema'], detail['preferred_arguments_schema']):
                    self.assertEqual([], list(Draft202012Validator(schema).iter_errors(args)))
                self.assertEqual([], list(Draft202012Validator(detail['arguments_schema']).iter_errors({**args, 'payload': {}})))

    def test_conflicting_forms_unknown_fields_and_missing_confirmation_do_not_write(self):
        before = self.f.service.module_one_status()['state']
        for action, args in (
            ('submit', {'intent': 'revise', 'content': 'no'}),
            ('submit', {'content': 'one', 'payload': {'content': 'two'}}),
            ('submit', {'content': 'no', 'unknown': 'no'}),
            ('submit', {'payload': {'content': 'no', 'wake_id': 'forged'}}),
            ('activate_candidate', {'payload': {}, 'candidate_id': 'synthetic'}),
            ('activate_candidate', {'intent': 'submit', 'payload': {}}),
            ('activate_candidate', {'payload': {'execution_ref': 'forged'}}),
            ('activate_candidate', {'payload': {'candidate_id': 'synthetic', 'expected_active_revision': None}}),
            ('activate_candidate', {'candidate_id': 'synthetic', 'expected_active_revision': None, 'ai_confirmation': 'true'}),
        ):
            with self.subTest(action=action, fields=list(args)):
                result = self.call(action, args)
                self.assertEqual('reject', result['decision'])
                self.assertFalse(result['state_changed'])
                self.assertEqual(before, self.f.service.module_one_status()['state'])
        self.assertEqual([], self.f.service.store.list_candidates(self.f.service.model_id))

    def test_real_wake_flow_waits_without_resubmitting_and_edit_templates_are_ready(self):
        content = {'自由正文': ['合成描述', {'原样': True}]}
        first = self.call('submit', {'content': content})
        self.assertEqual('pending', first['decision'])
        self.assertTrue(first['wake_boundary_required'])
        self.assertEqual([], first['next_calls'])
        same = self.call('accept_review', {'ai_confirmation': True})
        self.assertNotEqual('review_accepted', same['decision'])
        self.f.wake('synthetic-review')
        accepted = self.call('accept_review', {'ai_confirmation': True})
        self.assertEqual('review_accepted', accepted['decision'])
        self.assertTrue(accepted['wake_boundary_required'])
        self.assertNotIn('activate_candidate', accepted['allowed_actions'])
        self.assertNotIn('accept_candidate_review', accepted['allowed_actions'])
        self.assertFalse(any(c['arguments']['action'] == 'activate_candidate' for c in accepted['next_calls']))
        repeated = self.call('accept_review', {'ai_confirmation': True})
        self.assertIn('candidate_review_already_accepted', repeated['reason_codes'])
        self.assertTrue(repeated['wake_boundary_required'])
        self.assertNotIn('activate_candidate', repeated['allowed_actions'])
        activate = {'candidate_id': first['candidate_id'], 'expected_active_revision': None, 'ai_confirmation': True}
        same = self.call('activate_candidate', {'intent': 'activate_candidate', 'payload': activate})
        self.assertIn('review_activation_wake_boundary_required', same['reason_codes'])
        self.assertTrue(same['wake_boundary_required'])
        self.assertTrue(same['next_real_wake_required'])
        self.assertNotIn('activate_candidate', same['allowed_actions'])
        self.assertFalse(same['state_changed'])
        self.f.wake('synthetic-activate')
        ready = self.f.service.module_one_status()
        self.assertFalse(ready['wake_boundary_required'])
        self.assertIn('activate_candidate', ready['allowed_actions'])
        repeated = self.call('accept_review', {'ai_confirmation': True})
        self.assertIn('candidate_review_already_accepted', repeated['reason_codes'])
        self.assertFalse(repeated['wake_boundary_required'])
        self.assertIn('activate_candidate', repeated['allowed_actions'])
        opened = self.f.service.open_brain(view='manual', module='self_revision')
        template = next(c for c in opened['next_calls'] if c['arguments']['action'] == 'activate_candidate')
        self.assertEqual([], template['fill_required'])
        active = self.call(**template['arguments'])
        self.assertEqual('activate', active['decision'])
        self.assertEqual(content, json.loads(self.f.service.store.active_revision(self.f.service.model_id)['content_json']))
        edit = self.call('begin_edit', {})
        self.assertEqual('challenge_issued', edit['decision'])
        confirm = next(c for c in edit['next_calls'] if c['arguments']['action'] == 'confirm_edit')
        self.assertEqual([], confirm['fill_required'])
        confirmed = self.call(**confirm['arguments'])
        self.assertEqual('confirmed', confirmed['decision'])
        self.assertTrue(any(c['fill_required'] == ['content'] for c in confirmed['next_calls']))
        second = self.call('submit_candidate', {'content': {'新的合成正文': '自行撰写'}})
        self.assertEqual('pending', second['decision'])
        self.assertEqual(active['revision_id'], second['state']['base_revision_id'])
        self.assertEqual(content, json.loads(self.f.service.store.active_revision(self.f.service.model_id)['content_json']))


if __name__ == '__main__':
    unittest.main()
