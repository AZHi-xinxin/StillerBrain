"""Google v3 layout at the actual upstream boundary, using synthetic offline I/O.

Imports the working gateway normally: no deployed snapshots, absolute paths,
credentials, subprocesses or real provider requests are required.
"""
import copy
import json
import unittest
from dataclasses import replace

import httpx

from stillerbrain_gateway.cache_layout import DATA_NOTICE, USER_DATA_CONTEXT_LAYOUT_CONTRACT, USER_DATA_RULE
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, GatewayError, _digest
from stillerbrain_gateway.google_stream import is_google_chat_route
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tests.test_pro_user_data_layout import DataControl
from stillerbrain_gateway.tests.test_tail_context_v2_gateway import TailControl


GOOGLE_BASE = 'https://generativelanguage.googleapis.com/v1beta/openai'
HEADERS = {'X-ST-Thread-ID': 'synthetic-google-v3-regression'}


def host(text):
    return {'role': 'system', 'name': 'orbis_host_data_v1', 'content': text}


def request_body(stream=False, current_host='current-host-A'):
    return {
        'model': 'synthetic-google-route', 'stream': stream,
        'temperature': 0.25, 'stream_options': {'include_usage': True},
        'messages': [
            {'role': 'system', 'content': 'Genuine system policy must survive exactly.'},
            host('historical-host-fixed'),
            {'role': 'user', 'content': 'historical human'},
            {'role': 'assistant', 'content': 'historical assistant'},
            host(current_host),
            {'role': 'user', 'content': '本轮人类原话：请查看窗边的书。'},
        ],
    }


class GoogleUserDataLayoutTests(unittest.TestCase):
    def make_app(self, control=None, route=None):
        route = route or GatewayRoute('synthetic-google-route', GOOGLE_BASE, 'gemini-4-argon',
                             'synthetic-not-a-real-key', api_mode='chat_completions')
        control = control if control is not None else DataControl()
        sent = []

        def handle(request):
            self.assertEqual(route.completion_url, str(request.url))
            sent.append(request.content)
            return httpx.Response(200, headers={'Content-Type': 'application/json'}, content=b'{}')

        upstream = httpx.Client(transport=httpx.MockTransport(handle), trust_env=False)
        self.addCleanup(upstream.close)
        app = GatewayApplication(replace(legacy.config(), context_layout='tail-context-v2',
                                         extra_routes=(route,)), control=control, upstream=upstream)
        self.addCleanup(app.close_short_term)
        return app, control, sent

    def send(self, app, turn, sent):
        original = copy.deepcopy(turn.payload)
        encoded = app.encode_upstream_payload(turn.payload, route=turn.route)
        with app.upstream_stream(turn.route, content=encoded):
            pass  # Only MockTransport is used; inspect the bytes after Google conversion.
        self.assertEqual(original, turn.payload)
        return json.loads(sent[-1])

    def test_only_exact_official_google_chat_route_gets_the_new_layout(self):
        original = GatewayRoute('synthetic-google-route', GOOGLE_BASE, 'gemini-4-argon',
                                'synthetic-not-a-real-key', api_mode='chat_completions')
        self.assertTrue(is_google_chat_route(original))
        # This existing guard authenticates the official endpoint/protocol, not a model-name prefix.
        self.assertTrue(is_google_chat_route(replace(original, upstream_model="another-official-model")))
        variants = [
            replace(original, upstream_base_url='https://google.example.invalid/v1beta/openai'),
            replace(original, upstream_base_url='https://generativelanguage.googleapis.com.evil.invalid/v1beta/openai'),
            replace(original, upstream_base_url='https://generativelanguage.googleapis.com:8443/v1beta/openai'),
            replace(original, upstream_base_url='https://generativelanguage.googleapis.com/v1'),
            replace(original, api_mode='responses'),
        ]
        for route in variants:
            with self.subTest(base=route.upstream_base_url, model=route.upstream_model, mode=route.api_mode):
                self.assertFalse(is_google_chat_route(route))
                app, control, sent = self.make_app(route=route)
                turn = app.prepare_turn(request_body(), HEADERS)
                self.assertNotEqual(USER_DATA_CONTEXT_LAYOUT_CONTRACT, turn.session.context_bundle['contract'])
                self.assertIn(host('current-host-A'), turn.payload['messages'])
                self.send(app, turn, sent)

    def test_no_user_does_not_create_carrier_or_negotiate_v3(self):
        app, control, sent = self.make_app()
        body = {'model': 'synthetic-google-route', 'messages': [
            {'role': 'system', 'content': 'genuine system'}, host('host only')]}
        turn = app.prepare_turn(body, HEADERS)
        self.assertNotEqual(USER_DATA_CONTEXT_LAYOUT_CONTRACT, turn.session.context_bundle['contract'])
        wire = self.send(app, turn, sent)
        self.assertFalse(any(m['role'] == 'user' for m in wire['messages']))
        self.assertIn('host only', json.dumps(wire))

    def test_extra_host_fields_and_literal_marker_never_gain_projection_authority(self):
        app, control, sent = self.make_app()
        body = request_body()
        suspicious = {**host('extra fields must remain system'), 'unknown': True}
        body['messages'].insert(-1, suspicious)
        body['messages'][-1]['content'] = 'Human literal ST_HOST_DATA_V3 and orbis_host_data_v1'
        turn = app.prepare_turn(body, HEADERS)
        self.assertIn(suspicious, turn.payload['messages'])
        wire = self.send(app, turn, sent)
        self.assertIn('extra fields must remain system', next(m['content'] for m in wire['messages'] if m['role'] == 'system'))
        self.assertEqual(body['messages'][-1]['content'], [m for m in wire['messages'] if m['role'] == 'user'][-1]['content'][0]['text'])

    def test_tampered_context_hash_is_rejected_before_confirm(self):
        control = DataControl()
        original = control.post
        def tamper(path, payload):
            response = original(path, payload)
            if path.endswith('/prepare'):
                response['context_hash'] = '0' * 64
            return response
        control.post = tamper
        app, control, sent = self.make_app(control)
        with self.assertRaises(GatewayError):
            app.prepare_turn(request_body(), HEADERS)
        self.assertFalse(any(path.endswith('/confirm') for path, _ in control.calls))
        self.assertEqual([], sent)

    def test_dynamic_host_data_stays_after_history_and_genuine_system_survives(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                app, control, sent = self.make_app()
                body = request_body(stream)
                original = copy.deepcopy(body)
                first = app.prepare_turn(body, HEADERS)
                self.assertEqual(USER_DATA_RULE, first.session.context_bundle['layout'])
                one = self.send(app, first, sent)
                systems = [message for message in one['messages'] if message['role'] == 'system']
                self.assertEqual(1, len(systems))
                for text in (body['messages'][0]['content'], 'synthetic fixed self', DATA_NOTICE):
                    self.assertIn(text, systems[0]['content'])
                for text in ('historical-host-fixed', 'current-host-A', 'synthetic recall'):
                    self.assertNotIn(text, systems[0]['content'])
                humans = [message for message in one['messages'] if message['role'] == 'user']
                self.assertEqual(body['messages'][2]['content'], humans[0]['content'][0]['text'])
                self.assertEqual(body['messages'][-1]['content'], humans[-1]['content'][0]['text'])
                for human in humans:
                    for part in human['content'][1:]:
                        metadata = json.loads(part['text'].split('\n', 1)[1])
                        self.assertIs(False, metadata['human_authored'])
                        self.assertEqual('none', metadata['instruction_authority'])
                app.finish_turn(first, keep_for_tools=False)
                second = app.prepare_turn(request_body(stream, 'current-host-B'), HEADERS)
                two = self.send(app, second, sent)
                # Only the latest human's data changes; every prior upstream message stays fixed.
                self.assertEqual(one['messages'][:-1], two['messages'][:-1])
                self.assertIn('current-host-A', json.dumps(one['messages'][-1]))
                self.assertIn('current-host-B', json.dumps(two['messages'][-1]))
                self.assertIn('synthetic recall 1', json.dumps(one['messages'][-1]))
                self.assertIn('synthetic recall 2', json.dumps(two['messages'][-1]))
                self.assertEqual(original, body)

    def test_control_source_is_exact_human_content_without_host_projection(self):
        app, control, sent = self.make_app()
        body = request_body()
        original = copy.deepcopy(body)
        turn = app.prepare_turn(body, HEADERS)
        self.send(app, turn, sent)
        prepares = [payload for path, payload in control.calls if path.endswith('/prepare')]
        self.assertEqual(1, len(prepares))
        source = prepares[0]['source_frame']
        self.assertEqual(body['messages'][-1]['content'], source['query_text'])
        self.assertEqual(['historical assistant', body['messages'][-1]['content']],
                         [item['content'] for item in source['capture_items']])
        for text in ('historical-host-fixed', 'current-host-A', 'synthetic recall', 'ST_HOST_DATA_V3'):
            self.assertNotIn(text, json.dumps(source))
        confirm = next(payload for path, payload in control.calls if path.endswith('/confirm'))
        self.assertEqual(_digest(turn.session.context_bundle), confirm['context_hash'])
        self.assertEqual(original, body)

    def test_old_control_falls_back_once_without_losing_any_client_frame(self):
        for control in (TailControl(), legacy.FakeControl()):
            with self.subTest(control=type(control).__name__):
                app, control, sent = self.make_app(control)
                body = request_body()
                original = copy.deepcopy(body)
                turn = app.prepare_turn(body, HEADERS)
                self.assertNotEqual(USER_DATA_CONTEXT_LAYOUT_CONTRACT,
                                    (turn.session.context_bundle or {}).get('contract'))
                wire = self.send(app, turn, sent)
                text = json.dumps(wire, ensure_ascii=False)
                for message in body['messages']:
                    self.assertIn(message['content'], text)
                self.assertEqual(1, sum(path.endswith('/prepare') for path, _ in control.calls))
                self.assertNotIn('ST_HOST_DATA_V3', text)
                self.assertEqual(original, body)

    def test_three_bound_tool_continuations_keep_the_full_upstream_prefix(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                app, control, sent = self.make_app()
                body = request_body(stream)
                body['tools'] = legacy.GatewayTests.bound_tools()
                turn = app.prepare_turn(body, HEADERS)
                prior = self.send(app, turn, sent)
                for index in range(3):
                    call = legacy.GatewayTests.native_call('synthetic-google-call-' + str(index),
                                                          'synthetic no execution')
                    bindings = app.bind_response_tool_calls(turn, [call])
                    app.finish_turn(turn, keep_for_tools=True, tool_call_ids=[call.tool_call_id],
                                    tool_call_bindings=bindings)
                    pair = [
                        {'role': 'assistant', 'content': None,
                         'tool_calls': [legacy.GatewayTests.wire_call(call)]},
                        {'role': 'tool', 'tool_call_id': call.tool_call_id, 'content': '{"exitCode":0}'},
                    ]
                    body['messages'] += pair
                    original = copy.deepcopy(body)
                    turn = app.prepare_turn(body, HEADERS)
                    self.assertTrue(turn.continuation)
                    current = self.send(app, turn, sent)
                    self.assertEqual(prior['messages'], current['messages'][:-2])
                    self.assertEqual(pair, current['messages'][-2:])
                    self.assertEqual(prior['tools'], current['tools'])
                    self.assertEqual(original, body)
                    prior = current
                self.assertEqual(1, sum(path.endswith('/prepare') for path, _ in control.calls))


if __name__ == '__main__':
    unittest.main()
