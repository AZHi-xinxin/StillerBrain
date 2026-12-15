"""Reuse structural checks only. All requests and calls are synthetic."""
import copy
from dataclasses import replace
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from stillerbrain_gateway.server import GatewayApplication
from stillerbrain_gateway.tests import test_gateway as legacy
from stillerbrain_gateway.tool_execution import (
    ToolExecutionBoundaryError, TurnSchemaChecks, advertised_schemas, canonical_hash,
)


class TurnSchemaTests(unittest.TestCase):
    def test_batch_validates_catalog_once_but_every_call_individually(self):
        cfg = replace(legacy.config(), require_execution_binding=True, execution_epoch="test-schema")
        app = GatewayApplication(cfg, control=legacy.FakeControl(), upstream=object())
        self.addCleanup(app.close_short_term)
        body = legacy.GatewayTests.request([{"role": "user", "content": "query"}],
                                           tools=legacy.GatewayTests.bound_tools())
        calls = [legacy.GatewayTests.native_call(k, val) for k, val in (("a", "one"), ("b", 3), ("c", "two"))]
        before = copy.deepcopy(body)
        with patch.object(Draft202012Validator, "check_schema",
                          wraps=Draft202012Validator.check_schema) as validate:
            for expected in (1, 2):
                turn = app.prepare_turn(body, {"X-ST-Thread-ID": "orbis:test"})
                app.encode_upstream_payload(turn.payload, session=turn.session)
                decorated = app.decorate_execution_calls(turn, calls)
                bindings = app.bind_response_tool_calls(turn, decorated)
                self.assertEqual(["a", "c"], list(bindings))
                self.assertNotEqual(bindings["a"].arguments_hash, bindings["c"].arguments_hash)
                self.assertEqual(expected, validate.call_count)
                app.finish_turn(turn, keep_for_tools=False)
        self.assertEqual(body, before)

    def test_changed_schema_rechecked_and_removed_digests_evicted(self):
        checks = TurnSchemaChecks()
        p = {"tools": legacy.GatewayTests.bound_tools()}
        schema = p["tools"][0]["function"]["parameters"]
        with patch.object(Draft202012Validator, "check_schema",
                          wraps=Draft202012Validator.check_schema) as validate:
            for n in (1, 2):
                schema["properties"]["command"]["minLength"] = n
                self.assertIs(schema, advertised_schemas(p, checks=checks)["workspace_shell"])
                self.assertEqual(frozenset([canonical_hash(schema)]), checks.valid)
                self.assertEqual(n, validate.call_count)
                q = copy.deepcopy(p)
                duplicate = copy.deepcopy(q["tools"][0])
                duplicate["function"]["name"] = "other"
                q["tools"].append(duplicate)
                self.assertEqual(2, len(advertised_schemas(q, checks=checks)))
                self.assertEqual(n, validate.call_count)
            advertised_schemas({}, checks=checks)
            self.assertEqual(frozenset(), checks.valid)

    def test_changed_invalid_schema_and_duplicate_names_still_rejected(self):
        checks = TurnSchemaChecks()
        p = {"tools": legacy.GatewayTests.bound_tools()}
        advertised_schemas(p, checks=checks)
        old = checks.valid
        with self.assertRaisesRegex(ToolExecutionBoundaryError, "advertised_tool_catalog_incomplete"):
            advertised_schemas({"tools": p["tools"] * 2}, checks=checks)
        for schema, code in (({"type": "unknown"}, "schema_invalid"),
                             ({"$ref": "https://example.invalid/ref"}, "remote_ref_forbidden")):
            p["tools"][0]["function"]["parameters"] = schema
            with self.assertRaisesRegex(ToolExecutionBoundaryError, code):
                advertised_schemas(p, checks=checks)
            self.assertEqual(old, checks.valid)
