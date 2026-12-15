"""No-network gateway reference insertion and actual abnormal-wait timer tests."""
from __future__ import annotations

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import threading
import time
import unittest
from unittest.mock import patch

from stillerbrain_gateway.server import (
    GatewayApplication, GatewayError, _buffered_sse_tool_calls, _execution_sse_events, _parse_sse_event,
)
from stillerbrain_gateway.tool_execution import NativeToolCall
from stillerbrain_gateway.tests.test_gateway import FakeControl, config
from stillerbrain_gateway.tests import test_gateway as fixtures
from stillerbrain_gateway.tests import test_gateway_interleaved_wire as wire_fixtures


def st_tool(name="stbrain_open"):
    return {"type": "function", "function": {"name": name, "parameters": {
        "type": "object", "properties": {
            "view": {"type": "string"},
            "execution_ref": {"type": "string", "pattern": "^stexec_[A-Za-z0-9_-]{43}$",
                "x-stbrain-execution-tool": "stbrain_open", "x-stbrain-execution-contract": "st-execution/1"},
        }, "additionalProperties": False,
    }}}


class ExecutionControl(FakeControl):
    def __init__(self):
        super().__init__()
        self.running = 0
        self.revoked = False
        self.closed = threading.Event()

    def post(self, path, payload):
        if path.startswith("/v1/host/tool-executions/"):
            self.calls.append((path, copy.deepcopy(payload)))
            if path.endswith("/issue"):
                return {"batch_revision": payload["revision"], "executions": [
                    {"call_id": call["call_id"], "execution_ref": "stexec_" + "r" * 41 + f"{index:02d}"}
                    for index, call in enumerate(payload["calls"])]}
            if path.endswith("/revoke"):
                self.revoked = True
            return {"batch_revision": payload["revision"], "batch_status": "closed" if self.revoked and not self.running else "active",
                    "counts": {"issued": 1, "running": self.running, "completed": 0, "failed": 0, "revoked": int(self.revoked), "orphaned": 0}}
        result = super().post(path, payload)
        if path == "/v1/host/context/close":
            self.closed.set()
        return result


class GatewayExecutionRecoveryTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.create_connection", "sqlite3.connect"):
            self.enterContext(patch(target, side_effect=AssertionError("external access forbidden")))
        self.control = ExecutionControl()
        self.app = GatewayApplication(replace(config(), require_execution_binding=True,
            execution_epoch="synthetic-epoch", abnormal_wait_seconds=0.04), control=self.control, upstream=object())
        self.headers = {"X-ST-Thread-ID": "synthetic-thread"}
        self.user = {"role": "user", "content": "synthetic user"}
        self.tools = fixtures.GatewayTests.bound_tools() + [st_tool()]
        self.payload = {"messages": [self.user], "tools": self.tools}
        self.prepared = self.app.prepare_turn(self.payload, self.headers)
        self.addCleanup(self.cleanup_timer)

    def cleanup_timer(self):
        self.app._cancel_recovery_timer(self.prepared.session)

    def batch(self):
        return [NativeToolCall("synthetic-shell", "workspace_shell", '{"command":"synthetic only"}'),
                NativeToolCall("synthetic-open", "stbrain_open", ' { "view" : "summary" }\n')]

    def arm(self):
        decorated = self.app.decorate_execution_calls(self.prepared, self.batch())
        bindings = self.app.bind_response_tool_calls(self.prepared, decorated)
        self.app.finish_turn(self.prepared, keep_for_tools=True,
            tool_call_ids=[call.tool_call_id for call in decorated], tool_call_bindings=bindings)
        self.app.mark_response_delivered(self.prepared)
        return decorated

    def partial(self, calls=None):
        calls = calls or self.batch()[:1]
        return {"tools": self.tools, "messages": [self.user,
            {"role": "assistant", "content": "keep this text", "reasoning_content": "keep reasoning",
             "tool_calls": [fixtures.GatewayTests.wire_call(call) for call in calls]},
            *[{"role": "tool", "tool_call_id": call.tool_call_id, "content": "synthetic result"} for call in calls]]}

    def test_only_reserved_field_inserted_business_characters_preserved(self):
        before = self.batch()
        after = self.app.decorate_execution_calls(self.prepared, before)
        self.assertIs(before[0], after[0])
        self.assertEqual(before[1].arguments_text, after[1].arguments_text.replace(
            ',"execution_ref":"stexec_' + "r" * 41 + '00"', ""))
        values = json.loads(after[1].arguments_text)
        self.assertEqual("summary", values["view"])
        self.assertEqual({"view", "execution_ref"}, set(values))

    def test_invalid_managed_json_returns_to_host_and_continues_same_wake(self):
        bad = NativeToolCall("synthetic-bad", "stbrain_open", '{"view":"unfinished')
        good = self.batch()[1]
        calls = self.app.decorate_execution_calls(self.prepared, [bad, good])
        self.assertIs(bad, calls[0])
        bindings = self.app.bind_response_tool_calls(self.prepared, calls)
        self.assertEqual({good.tool_call_id}, set(bindings))
        issues = [body for path, body in self.control.calls if path.endswith("/issue")]
        self.assertEqual([good.tool_call_id], [c["call_id"] for c in issues[0]["calls"]])
        self.app.finish_turn(self.prepared, keep_for_tools=True,
            tool_call_ids=[c.tool_call_id for c in calls], tool_call_bindings=bindings)
        self.app.mark_response_delivered(self.prepared)
        payload = self.partial(calls)
        payload["messages"][2]["content"] = '{"error":"Invalid tool arguments JSON"}'
        continued = self.app.prepare_turn(payload, self.headers)
        self.assertIs(self.prepared.session, continued.session)
        corrected = NativeToolCall("synthetic-corrected", "stbrain_open", '{"view":"summary"}')
        corrected_calls = self.app.decorate_execution_calls(continued, [corrected])
        corrected_bindings = self.app.bind_response_tool_calls(continued, corrected_calls)
        self.assertIn(corrected.tool_call_id, corrected_bindings)
        self.app.finish_turn(continued, keep_for_tools=False)

    def test_bad_managed_arguments_without_valid_peer_get_no_execution_lease(self):
        for raw in ['{"view":', '[]', '{"view":"a","view":"b"}', '{"view":NaN}']:
            with self.subTest(raw=raw):
                bad = NativeToolCall("synthetic-bad-only", "stbrain_open", raw)
                calls = self.app.decorate_execution_calls(self.prepared, [bad])
                self.assertEqual([bad], calls)
                self.assertEqual({}, self.app.bind_response_tool_calls(self.prepared, calls))
        self.assertFalse(any(path.endswith("/issue") for path, _ in self.control.calls))

    def test_nonempty_model_reference_rejected_before_issue(self):
        call = NativeToolCall("synthetic-open", "stbrain_open", '{"execution_ref":"not-host-issued"}')
        with self.assertRaisesRegex(GatewayError, "execution_reference_model_supplied"):
            self.app.decorate_execution_calls(self.prepared, [call])
        self.assertFalse(any(path.endswith("/issue") for path, _ in self.control.calls))

    def test_canonical_old_schema_is_not_silently_unbound(self):
        self.prepared.payload["tools"][-1]["function"]["parameters"]["properties"].pop("execution_ref")
        with self.assertRaisesRegex(GatewayError, "execution_binding_required"):
            self.app.decorate_execution_calls(self.prepared, self.batch())

    def test_fragmented_sse_inserts_ref_without_losing_text_reasoning_or_arguments(self):
        before = self.batch()
        after = self.app.decorate_execution_calls(self.prepared, before)
        fragments = [before[1].arguments_text[:2], before[1].arguments_text[2:-2], before[1].arguments_text[-2:]]
        payloads = [{"choices": [{"index": 0, "delta": {"content": "intro", "reasoning_content": "thought",
            "tool_calls": [{"index": 0, "id": before[0].tool_call_id, "type": "function", "function": {
                "name": before[0].tool_name, "arguments": before[0].arguments_text}},
                {"index": 1, "id": before[1].tool_call_id, "type": "function", "function": {
                    "name": before[1].tool_name, "arguments": fragments[0]}}]}, "finish_reason": None}]}]
        for fragment in fragments[1:]:
            payloads.append({"choices": [{"index": 0, "delta": {"reasoning_content": "more", "tool_calls": [
                {"index": 1, "function": {"arguments": fragment}}]}, "finish_reason": None}]})
        raw = [("data: " + json.dumps(payload) + "\n\n").encode() for payload in payloads] + [b"data: [DONE]\n\n"]
        rewritten = _execution_sse_events(raw, before, after)
        self.assertEqual(after, _buffered_sse_tool_calls(b"".join(rewritten)))
        self.assertEqual(len(raw), len(rewritten))
        for original, changed in zip(payloads, rewritten):
            result = _parse_sse_event(changed).payload
            self.assertEqual(original["choices"][0]["delta"].get("reasoning_content"), result["choices"][0]["delta"].get("reasoning_content"))
            self.assertEqual(original["choices"][0]["delta"].get("content"), result["choices"][0]["delta"].get("content"))

    def test_sse_usage_without_choices_is_preserved(self):
        before = self.batch()
        after = self.app.decorate_execution_calls(self.prepared, before)
        payload = {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": index, **fixtures.GatewayTests.wire_call(call)} for index, call in enumerate(before)]}}]}
        event = ("data: " + json.dumps(payload) + "\n\n").encode()
        usage = b'data: {"choices":null,"usage":{"completion_tokens":12}}\n\n'
        output = _execution_sse_events([event, usage, b"data: [DONE]\n\n"], before, after)
        self.assertEqual(usage, output[1])
        self.assertEqual(after, _buffered_sse_tool_calls(b"".join(output)))




    def test_undelivered_and_normal_generation_do_not_start_timer(self):
        calls = self.app.decorate_execution_calls(self.prepared, self.batch())
        self.app.bind_response_tool_calls(self.prepared, calls)
        self.assertIsNone(self.prepared.session.recovery_timer)
        self.assertFalse(self.control.closed.wait(timeout=0.08))



    def test_close_response_loss_retries_only_confirmed_exact_close(self):
        self.arm()
        original_post = self.control.post
        lost = False

        def lose_first_close(path, payload):
            nonlocal lost
            if lost and path.startswith("/v1/host/tool-executions/"):
                raise GatewayError(409, "execution_wake_not_current")
            result = original_post(path, payload)
            if path == "/v1/host/context/close" and not lost:
                lost = True
                raise GatewayError(502, "synthetic_response_lost")
            return result

        self.control.post = lose_first_close
        self.app.finish_turn(self.prepared, keep_for_tools=False)
        session = self.prepared.session
        self.assertTrue(session.execution_batch_closed)
        self.assertTrue(session.recovery_pending)
        self.assertIs(session, self.app._current_session)
        session.recovery_timer.cancel()
        session.abnormal_wait_started = time.monotonic() - 1
        self.app._recover_abnormal_wait(session, session.execution_revision)
        self.assertIsNone(self.app._current_session)
        self.assertEqual(1, sum(path.endswith("/revoke") for path, _ in self.control.calls))
        self.assertEqual(2, sum(path == "/v1/host/context/close" for path, _ in self.control.calls))

    def test_new_human_supersedes_expired_execution_without_claiming_it_finished(self):
        self.arm()
        session = self.prepared.session
        session.expires_at = datetime.now(timezone.utc) - timedelta(minutes=31)
        self.control.running = 1
        new = self.app.prepare_turn(self.payload, self.headers)
        self.assertIsNot(session, new.session)
        self.assertEqual(1, self.control.running)
        self.assertFalse(self.control.closed.is_set())
        self.assertFalse(session.execution_batch_closed)
        session.abnormal_wait_started = time.monotonic() - 1
        self.app._recover_abnormal_wait(session, session.execution_revision)
        self.assertIs(new.session, self.app._current_session)
        self.app.finish_turn(new, keep_for_tools=False)

    def test_stale_timer_revision_cannot_close_current_batch(self):
        self.arm()
        session = self.prepared.session
        session.abnormal_wait_started = time.monotonic() - 1
        before = len(self.control.calls)
        self.app._recover_abnormal_wait(session, session.execution_revision - 1)
        self.assertEqual(before, len(self.control.calls))
        self.assertIs(session, self.app._current_session)
        self.assertFalse(self.control.closed.is_set())

    def later_batch_partial(self):
        first_calls = self.arm()
        first = self.partial(first_calls)
        continued = self.app.prepare_turn(first, self.headers)
        second_calls = [NativeToolCall(call.tool_call_id + "-next", call.tool_name, call.arguments_text)
                        for call in self.batch()]
        decorated = self.app.decorate_execution_calls(continued, second_calls)
        bindings = self.app.bind_response_tool_calls(continued, decorated)
        self.app.finish_turn(continued, keep_for_tools=True,
            tool_call_ids=[call.tool_call_id for call in decorated], tool_call_bindings=bindings)
        self.app.mark_response_delivered(continued)
        return {"tools": self.tools, "messages": [*first["messages"],
            *self.partial(decorated[:1])["messages"][1:]]}






class GatewayExecutionHTTPWireTests(unittest.TestCase):
    """Actual localhost JSON/SSE, with synthetic upstream/control and no database."""
    post = wire_fixtures.InterleavedHTTPWireTests.post
    upstream = wire_fixtures.InterleavedHTTPWireTests.upstream
    interleaved = wire_fixtures.InterleavedHTTPWireTests.interleaved

    def setUp(self):
        wire_fixtures.InterleavedHTTPWireTests.setUp(self)
        self.control = ExecutionControl()
        self.app.control = self.control
        self.app.config = replace(self.app.config, require_execution_binding=True, execution_epoch="synthetic-wire-epoch")
        self.tools[-1] = st_tool()

    def tearDown(self):
        if self.app._current_session is not None:
            self.app._cancel_recovery_timer(self.app._current_session)
        wire_fixtures.InterleavedHTTPWireTests.tearDown(self)

    def roundtrip(self, first_stream, second_stream):
        original = copy.deepcopy(self.calls)
        status, raw = self.post([self.user], stream=first_stream)
        self.assertEqual(200, status)
        if first_stream:
            delivered = _buffered_sse_tool_calls(raw)
            self.calls = [fixtures.GatewayTests.wire_call(call) for call in delivered]
        else:
            self.calls = json.loads(raw)["choices"][0]["message"]["tool_calls"]
        self.assertEqual(original[0], self.calls[0])
        self.assertEqual(original[1]["id"], self.calls[1]["id"])
        args = json.loads(self.calls[1]["function"]["arguments"])
        self.assertEqual({"execution_ref"}, set(args))
        # The socket reader can receive the final bytes before the handler has
        # recorded delivery. Read under the same commit lock used by the next
        # request, rather than racing a correct in-progress terminal commit.
        with self.app._lock:
            self.assertIsNotNone(self.app._current_session.delivered_at_monotonic)
        submitted = self.interleaved()
        status, result = self.post(submitted, stream=second_stream)
        self.assertEqual(200, status)
        self.assertIn(b"synthetic complete", result)
        forwarded = self.upstream_payloads[-1]["messages"]
        projected = copy.deepcopy(submitted)
        for message in projected:
            for call in message.get("tool_calls", []):
                if call["function"]["name"] == "stbrain_open":
                    # Only the model-facing copy omits the host input; the
                    # submitted history still carries the bound client value.
                    call["function"]["arguments"] = "{}"
        for message in projected:
            self.assertIn(message, forwarded)
        self.assertIn("execution_ref", json.loads(submitted[3]["tool_calls"][0]["function"]["arguments"]))
        with self.app._lock:
            self.assertIsNone(self.app._current_session)

    def test_json_json(self):
        self.roundtrip(False, False)

    def test_json_sse(self):
        self.roundtrip(False, True)

    def test_sse_json(self):
        self.roundtrip(True, False)

    def test_sse_sse(self):
        self.roundtrip(True, True)

    def malformed_roundtrip(self, stream):
        raw_args = '{"view":"unfinished'
        self.calls[1]["function"]["arguments"] = raw_args
        status, raw = self.post([self.user], stream=stream)
        self.assertEqual(200, status)
        delivered = (_buffered_sse_tool_calls(raw) if stream else
            self.app.response_tool_calls(json.loads(raw)))
        self.assertEqual(raw_args, delivered[1].arguments_text)
        self.assertFalse(any(path.endswith("/issue") for path, _ in self.control.calls))
        self.calls = [fixtures.GatewayTests.wire_call(call) for call in delivered]
        submitted = self.interleaved()
        for message in submitted:
            if message.get("role") == "tool" and message.get("tool_call_id") == delivered[1].tool_call_id:
                message["content"] = '{"error":"Invalid tool arguments JSON"}'
        status, result = self.post(submitted, stream=stream)
        self.assertEqual(200, status)
        self.assertIn(b"synthetic complete", result)
        self.assertNotIn(b"gateway_request_failed", result)

    def test_json_bad_managed_arguments_delivered_and_host_error_continues(self):
        self.malformed_roundtrip(False)

    def test_sse_bad_managed_arguments_delivered_and_host_error_continues(self):
        self.malformed_roundtrip(True)

    def test_json_model_supplied_reference_never_reaches_client_as_tool(self):
        self.calls[1]["function"]["arguments"] = '{"execution_ref":"model-made"}'
        status, raw = self.post([self.user], stream=False)
        self.assertEqual(502, status)
        self.assertEqual("execution_reference_model_supplied", json.loads(raw)["error"]["code"])
        self.assertNotIn(b"model-made", raw)

    def test_sse_model_supplied_reference_never_reaches_client_as_tool(self):
        self.calls[1]["function"]["arguments"] = '{"execution_ref":"model-made"}'
        status, raw = self.post([self.user], stream=True)
        self.assertEqual(502, status)
        self.assertNotIn(b"model-made", raw)
        self.assertNotIn(b'"tool_calls"', raw)


if __name__ == "__main__":
    unittest.main()
