"""Operator registration, model binding, and outbound checks for relay speech."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from stillerbrain_gateway.native_audio import NativeAudio, supports_native_audio
from stillerbrain_gateway.routes import (AUXILIARY_SUFFIX, GatewayRoute, MAX_ROUTES_BYTES,
                                      audio_routes_from_env)
from stillerbrain_gateway.server import GatewayApplication, GatewayConfig, GatewayError
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tests.test_native_audio import block, wav

KEY = "STBRAIN_GATEWAY_AUDIO_ROUTES_JSON"
ROW = dict(public_model="试听 1", upstream_base_url="https://relay.example/v1", upstream_model="[A] demo")
ROUTE = GatewayRoute(**ROW, api_key="synthetic-upstream")
PINS = ((ROUTE.public_model, ROUTE.upstream_base_url, ROUTE.upstream_model),)


class AudioRouteConfigTests(unittest.TestCase):
    def test_default_no_relay_or_implicit_wildcards(self):
        self.assertEqual((), audio_routes_from_env({}))
        self.assertEqual((), audio_routes_from_env({KEY: "[]"}))
        self.assertFalse(supports_native_audio(ROUTE))
        self.assertFalse(supports_native_audio(ROUTE, (("*", ROUTE.upstream_base_url, "*"),)))

    def test_environment_and_other_routes(self):
        cfg = config()
        rows = [ROW, dict(ROW, public_model="second")]
        env = {KEY: json.dumps(rows, ensure_ascii=False),
               "STBRAIN_GATEWAY_TOKEN": cfg.gateway_token, "STBRAIN_CONTROL_URL": cfg.control_url,
               "STBRAIN_HOST_TOKEN": cfg.host_token, "STBRAIN_UPSTREAM_BASE_URL": ROUTE.upstream_base_url,
               "STBRAIN_UPSTREAM_API_KEY": ROUTE.api_key, "STBRAIN_GATEWAY_MODEL": ROUTE.public_model,
               "STBRAIN_UPSTREAM_MODEL": ROUTE.upstream_model,
               "STBRAIN_HUMAN_TOKEN": "synthetic-human-token-" + "h" * 32}
        with patch.dict("os.environ", env, clear=True):
            parsed = GatewayConfig.from_env()
        self.assertEqual(PINS + (("second", *PINS[0][1:]),), parsed.audio_routes)
        self.assertTrue(supports_native_audio(ROUTE, parsed.audio_routes))
        self.assertNotIn("audio_routes=", repr(parsed))

    def test_exact_match_including_managed_route_replacement(self):
        for managed in (False, True):
            base = replace(ROUTE, managed=managed)
            self.assertTrue(supports_native_audio(replace(base, upstream_base_url=base.upstream_base_url+"/"), PINS))
            for changes in (dict(public_model="alias"), dict(upstream_model="[A] demo-2"),
                            dict(upstream_base_url="https://relay.example/v2"),
                            dict(upstream_base_url="https://relay.example.invalid/v1"), dict(api_mode="responses")):
                with self.subTest(managed=managed, fields=changes):
                    self.assertFalse(supports_native_audio(replace(base, **changes), PINS))

    def test_invalid_configuration_is_rejected_as_a_unit(self):
        invalid = [None, "", "{", "{}", "null", "[1]", '[{"public_model":"other",'+json.dumps(ROW)[1:]+']',
                   " " * MAX_ROUTES_BYTES + "[]", json.dumps([ROW, ROW]), json.dumps([{}]),
                   json.dumps([dict(ROW, public_model=str(i)) for i in range(129)])]
        for changes in (dict(public_model=""), dict(public_model="a"+AUXILIARY_SUFFIX), dict(upstream_model=None),
                        dict(upstream_base_url="http://relay.example"), dict(upstream_base_url="https://a:b@relay.example"),
                        dict(upstream_base_url="https://relay.example/?key=test"), dict(api_key="secret-value")):
            invalid.append(json.dumps([dict(ROW, **changes)]))
        for index, raw in enumerate(invalid):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, "^invalid_audio_routes$"):
                audio_routes_from_env({KEY: raw})

    def test_constructor_validates_immutable_bindings(self):
        for routes in (list(PINS), (list(PINS[0]),), (("a", "bad", "m"),), (("a",),), PINS + PINS):
            with self.assertRaisesRegex(ValueError, "^invalid_audio_routes$"):
                replace(config(), audio_routes=routes)

    def test_second_check_at_serialization(self):
        app = GatewayApplication(replace(config(), audio_routes=PINS), control=FakeControl())
        self.addCleanup(app.close_short_term)
        audio = NativeAudio.parse(block(wav()), 1)
        data = {"model": ROUTE.upstream_model, "messages": [{"role":"user","content":"listen"}]}
        with self.assertRaises(GatewayError) as err:
            app.encode_upstream_payload(data, route=replace(ROUTE, upstream_model="changed"), native_audio=audio)
        self.assertEqual("input_audio_unsupported_route", err.exception.code)
