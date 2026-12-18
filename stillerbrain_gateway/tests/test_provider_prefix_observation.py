"""Cross-protocol evidence is distinct from a provider's billed cache reads."""
from dataclasses import replace
import json
import unittest

from stillerbrain_gateway.google_prefix import GooglePrefixWindow
from stillerbrain_gateway.tests import test_google_prefix_observation as fixtures


class ProviderPrefixes(unittest.TestCase):
    def test_different_api_modes_and_outgoing_models(self):
        state = GooglePrefixWindow()
        def compare(mode, **data):
            return state.compare('fixture', fixtures.ROUTE, None, data, 2048, api_mode=mode)
        msgs = [fixtures.HUMAN]
        self.assertFalse(compare("chat_completions", messages=msgs)["compared"])
        first = dict(model="one", instructions="stable", input=msgs + [{"type":"function_call_output","output":"1"}])
        self.assertFalse(compare("responses", **first)["compared"])
        self.assertFalse(compare("responses", **dict(first,model="two"))["compared"])
        first.update(instructions="updated", input=msgs+[{"type":"function_call_output","output":"2"}])
        changed = compare("responses", **first)
        self.assertEqual((True, 1, "tool"), (changed["system_changed"], changed["common_messages"],
                                            changed["first_difference"]))
        self.assertFalse(compare("anthropic_messages", messages=msgs, system=["old"])["compared"])
        native = compare("anthropic_messages", messages=msgs, system=["new"], tools=[{"name":"a"}])
        self.assertTrue(native["tools_changed"] and native["system_changed"])
        self.assertEqual("equal", native["first_difference"])
        self.assertTrue(compare("responses", input='invalid')["skipped"])


class HTTPUsageTests(unittest.TestCase):
    setUp = fixtures.HTTPUsageTests.setUp
    tearDown = fixtures.HTTPUsageTests.tearDown
    answer = fixtures.HTTPUsageTests.answer
    submit = fixtures.HTTPUsageTests.submit

    def test_final_chat_request_headers_and_projected_event(self):
        route = replace(fixtures.ROUTE, upstream_base_url="https://api.deepseek.com",
                        public_model="fixture-provider", upstream_model="deepseek-v4-pro")
        self.app = fixtures.GatewayApplication(replace(self.cfg, extra_routes=(route,)),
                                               control=fixtures.DataControl(), upstream=self.upstream)
        self.httpd.application = self.app
        self.addCleanup(self.app.close_short_term)
        for stream in (False, True):
            r, row = self.submit(model=route.public_model, stream=stream,
                                 markers={"X-Orbis-Step-Index":"3","X-Orbis-Wake-Source":"human"})
            self.assertNotIn("google_prefix",row)
            event = row["provider_prefix"]
            self.assertEqual(event["protocol"],"chat_completions")
            self.assertEqual(r.headers['X-ST-Usage-ID'], event['usage_id'])
            self.assertEqual(stream,event["compared"])
            self.assertEqual((3, "human"),(event["step_index"], event["wake_source"]))
            for marker in ("thread-secret","not logged","fixture-provider"):
                self.assertNotIn(marker, json.dumps(row))
