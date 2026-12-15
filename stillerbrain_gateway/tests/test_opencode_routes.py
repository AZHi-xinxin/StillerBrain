"""Explicit route capabilities and content-free upstream sessions, using synthetic HTTP."""
import copy
import json
import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from stillerbrain_gateway.routes import GatewayRoute, routes_from_env, validate_route
from stillerbrain_gateway.server import GatewayApplication, GatewayConfig
from stillerbrain_gateway.short_term import Source
from stillerbrain_gateway.tests.test_gateway import FakeControl, config


GO = GatewayRoute('go/alias', 'https://opencode.ai/inference/go/openai/v1',
                  'synthetic-deepseek', 'synthetic-go-key',
                  native_self_thought='on', opencode_go_session=True)
REF = 'STBRAIN_UPSTREAM_ROUTE_GO_API_KEY'


def session(*, window='window-a', frontend='client-a', owner='owner-a', model='model-a'):
    return SimpleNamespace(context_bundle={'binding': {'owner_id': owner, 'model_id': model}},
                           short_term_source=Source(frontend, window) if window else None,
                           control_session_id='a' * 32, execution_profile='default')


class OpenCodeRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'ok')))
        self.app = GatewayApplication(replace(config(), extra_routes=(GO,)), control=FakeControl(), upstream=self.client)

    def tearDown(self):
        self.app.close_short_term()
        self.client.close()

    def record(self, **changes):
        return {'public_model': GO.public_model, 'upstream_base_url': GO.upstream_base_url,
                'upstream_model': GO.upstream_model, 'api_key_env': REF, **changes}

    def load(self, **changes):
        return routes_from_env({REF: GO.api_key, 'STBRAIN_GATEWAY_ROUTES_JSON': json.dumps([self.record(**changes)])})[0]

    def test_explicit_json_capabilities_and_legacy_defaults(self):
        self.assertEqual(GO, self.load(native_self_thought='on', opencode_go_session=True))
        old = self.load()
        self.assertEqual('auto', old.native_self_thought)
        self.assertFalse(old.opencode_go_session)
        for policy in ('auto', 'on', 'off'):
            with self.subTest(policy=policy):
                route = self.load(native_self_thought=policy, opencode_go_session=False,
                                  upstream_base_url='http://127.0.0.1:18999/v1')
                self.assertEqual(policy, route.native_self_thought)

    def test_capability_types_and_unknown_values_are_rejected(self):
        for value in (None, True, [], {}, 'enabled', 'ON', ''):
            with self.subTest(native=value), self.assertRaises(ValueError):
                self.load(native_self_thought=value)
        for value in (None, 0, 1, 'true', 'false', [], {}):
            with self.subTest(go=value), self.assertRaises(ValueError):
                self.load(opencode_go_session=value)
        with self.assertRaises(ValueError):
            validate_route(replace(GO, api_mode='responses'))
        with self.assertRaises(ValueError):
            replace(config(), native_self_thought='unknown')
        with self.assertRaises(ValueError):
            replace(config(), opencode_go_session=1)

    def test_default_environment_route_applies_both_fields(self):
        base = config()
        env = {'STBRAIN_GATEWAY_TOKEN': base.gateway_token, 'STBRAIN_CONTROL_URL': base.control_url,
               'STBRAIN_HOST_TOKEN': base.host_token, 'STBRAIN_UPSTREAM_BASE_URL': GO.upstream_base_url,
               'STBRAIN_UPSTREAM_API_KEY': GO.api_key, 'STBRAIN_GATEWAY_MODEL': GO.public_model,
               'STBRAIN_UPSTREAM_MODEL': GO.upstream_model,
               'STBRAIN_HUMAN_TOKEN': 'synthetic-human-token-' + 'h' * 32}
        with patch.dict('os.environ', env, clear=True):
            old = GatewayConfig.from_env()
            self.assertEqual('auto', old.native_self_thought)
            self.assertFalse(old.opencode_go_session)
        env.update(STBRAIN_GATEWAY_NATIVE_SELF_THOUGHT='on', STBRAIN_GATEWAY_OPENCODE_GO_SESSION='1')
        with patch.dict('os.environ', env, clear=True):
            configured = GatewayConfig.from_env()
        app = GatewayApplication(configured, control=FakeControl(), upstream=self.client)
        try:
            self.assertEqual(GO, app.default_route)
        finally:
            app.close_short_term()
        for value in ('true', 'yes', '2', ''):
            with patch.dict('os.environ', {**env, 'STBRAIN_GATEWAY_OPENCODE_GO_SESSION': value}, clear=True):
                with self.assertRaises(ValueError):
                    GatewayConfig.from_env()

    def test_stable_session_uses_scope_and_window_not_turn_content(self):
        first = session()
        header = self.app.upstream_headers(GO, session=first)['x-opencode-session']
        self.assertRegex(header, r'^ses_[0-9a-f]{32}$')
        for secret in ('window-a', 'owner-a', 'model-a', self.app.config.host_token):
            self.assertNotIn(secret, header)
        second = copy.deepcopy(first)
        second.control_session_id = 'b' * 32
        second.message = {'content': 'a different synthetic turn'}
        second.context_bundle['binding']['wake_id'] = 'new-wake'
        self.assertEqual(header, self.app.upstream_headers(GO, session=second)['x-opencode-session'])
        for changed in (session(window='window-b'), session(frontend='client-b'),
                        session(owner='owner-b'), session(model='model-b')):
            self.assertNotEqual(header, self.app.upstream_headers(GO, session=changed)['x-opencode-session'])
        for changed in (replace(GO, public_model='other-alias'), replace(GO, upstream_model='other-model'),
                        replace(GO, upstream_base_url='http://localhost:18998/v1')):
            self.assertNotEqual(header, self.app.upstream_headers(changed, session=first)['x-opencode-session'])

    def test_missing_window_is_stable_within_turn_and_separate_for_next_turn(self):
        first = session(window='')
        header = self.app.upstream_headers(GO, session=first)['x-opencode-session']
        self.assertEqual(header, self.app.upstream_headers(GO, session=first)['x-opencode-session'])
        second = copy.deepcopy(first)
        second.control_session_id = 'b' * 32
        self.assertNotEqual(header, self.app.upstream_headers(GO, session=second)['x-opencode-session'])

    def test_source_without_confirmed_identity_is_scoped_to_each_turn(self):
        for bundle in (None, {}, {'binding': None}, {'binding': {'owner_id': 'owner-a'}},
                       {'binding': {'owner_id': '', 'model_id': 'model-a'}}):
            with self.subTest(bundle=bundle):
                first = session()
                first.context_bundle = bundle
                header = self.app.upstream_headers(GO, session=first)['x-opencode-session']
                self.assertEqual(header, self.app.upstream_headers(GO, session=first)['x-opencode-session'])
                second = copy.deepcopy(first)
                second.control_session_id = 'b' * 32
                self.assertNotEqual(header, self.app.upstream_headers(GO, session=second)['x-opencode-session'])

    def test_closed_switch_and_stateless_request_have_distinct_behavior(self):
        self.assertNotIn('x-opencode-session', self.app.upstream_headers(replace(GO, opencode_go_session=False), session=session()))
        first = self.app.upstream_headers(GO)['x-opencode-session']
        self.assertRegex(first, r'^ses_[0-9a-f]{32}$')
        self.assertNotEqual(first, self.app.upstream_headers(GO)['x-opencode-session'])
        self.assertEqual('StillerBrain-Gateway', self.app.upstream_headers(GO)['User-Agent'])

    def test_auxiliary_alias_generates_request_session_without_control_wake(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'choices': [{'index': 0, 'message':
                {'role': 'assistant', 'content': 'synthetic title'}, 'finish_reason': 'stop'}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        control = FakeControl()
        app = GatewayApplication(replace(config(), extra_routes=(GO,)), control=control, upstream=client)
        try:
            for _ in range(2):
                app.auxiliary_completion({'model': GO.auxiliary_model,
                                          'messages': [{'role': 'user', 'content': 'synthetic title request'}]})
            self.assertEqual([], control.calls)
            self.assertIsNone(app._current_session)
            first, second = [request.headers['x-opencode-session'] for request in requests]
            self.assertRegex(first, r'^ses_[0-9a-f]{32}$')
            self.assertNotEqual(first, second)
        finally:
            app.close_short_term()
            client.close()

    def test_direct_transport_sends_scope_and_preserves_payload(self):
        requests = []
        client = httpx.Client(transport=httpx.MockTransport(lambda request:
            requests.append(request) or httpx.Response(200, content=b'ok')))
        app = GatewayApplication(config(), control=FakeControl(), upstream=client)
        raw = json.dumps({'messages': [{'role': 'assistant', 'content': 'fixture',
                                      'reasoning_content': 'synthetic reasoning'}], 'tools': [],
                          'thinking': {'type': 'enabled'}}).encode()
        try:
            for route in (GO, replace(GO, upstream_base_url='http://127.0.0.1:18999/v1')):
                with app.upstream_stream(route, content=raw, session=session()) as response:
                    self.assertEqual(b'ok', response.read())
                self.assertEqual(raw, requests[-1].content)
                self.assertEqual('StillerBrain-Gateway', requests[-1].headers['User-Agent'])
                self.assertRegex(requests[-1].headers['x-opencode-session'], r'^ses_[0-9a-f]{32}$')
        finally:
            app.close_short_term()
            client.close()

    def test_operator_proxy_uses_same_transport_headers(self):
        route = replace(GO, proxy_url='http://127.0.0.1:18991')
        seen = []
        real_client = httpx.Client
        expected = self.app.upstream_headers(route, session=session())
        with patch('stillerbrain_gateway.server.httpx.Client', side_effect=lambda **kwargs:
                   real_client(transport=httpx.MockTransport(lambda req:
                       seen.append(req) or httpx.Response(200, content=b'ok')))):
            with self.app.upstream_stream(route, content=b'{}', session=session()) as response:
                response.read()
        self.assertEqual(expected['x-opencode-session'], seen[0].headers['x-opencode-session'])
        self.assertEqual(expected['User-Agent'], seen[0].headers['User-Agent'])

    def test_managed_transport_receives_generated_headers(self):
        captured = []
        @contextmanager
        def managed(route, **kwargs):
            captured.append(kwargs)
            yield httpx.Response(200, content=b'ok')
        with patch('stillerbrain_gateway.server.managed_stream', side_effect=managed):
            with self.app.upstream_stream(replace(GO, managed=True), content=b'{}', session=session()) as response:
                self.assertEqual(b'ok', response.read())
        self.assertEqual(self.app.upstream_headers(GO, session=session()), captured[0]['request_headers'])


if __name__ == '__main__':
    unittest.main()
