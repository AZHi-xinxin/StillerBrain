"""Synthetic gateway -> HTTP forward proxy -> upstream wire checks."""
from __future__ import annotations

import copy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
import json
from types import MappingProxyType
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx

from stillerbrain_gateway.tests import test_self_model_refresh_http as fixtures
from tests import test_onboarding as onboarding


class NativeRelayWireTests(unittest.TestCase):
    def environment(self):
        original = onboarding.model_content

        def authored(label="v1"):
            content = original(label)
            for index in (1, 2):
                content["active_identity_capsule"][f"relay_pair_{index}"] = {
                    "$st_entry": "thought_definition/v1",
                    "thought": f"RELAY_THOUGHT_{index}",
                    "definition": f"RELAY_DEFINITION_{index}",
                    "author_extra": f"RELAY_EXTRA_{index}",
                }
            return content

        with patch.object(onboarding, "model_content", authored):
            env = fixtures.Environment(self, "tail-context-v2", "vendor/模型 alias")
        self.addCleanup(env.close)
        state = env.f.store.injection_control_store.status(**env.identity)["scopes"]["self_thought"]
        result = env.f.store.injection_control_store.commit_revision(
            **env.identity, scope="self_thought", operation="set", target_mode="enabled",
            wake_id="synthetic-relay-enable", wake_seq=1,
            expected_row_version=state["row_version"],
            expected_active_revision=state["active_revision_id"],
        )
        self.assertEqual("committed", result["decision"])
        destination = env.gateway.default_route.completion_url
        env.relay_requests = []
        env.relay_errors = []

        class ForwardProxy(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                # The proxy only forwards to this test's already-owned server.
                if self.path != destination or urlsplit(self.path).hostname != "127.0.0.1":
                    env.relay_errors.append("unexpected destination")
                    self.send_error(502)
                    return
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                env.relay_requests.append((copy.deepcopy(body), dict(self.headers)))
                headers = {key: value for key, value in self.headers.items()
                           if key.lower() not in {"host", "content-length", "connection", "proxy-connection"}}
                with httpx.Client(trust_env=False, timeout=10) as client:
                    upstream = client.post(destination, content=raw, headers=headers)
                result = upstream.json()
                message = result["choices"][0]["message"]
                if message.get("tool_calls"):
                    message["reasoning_content"] = f"RELAY_MODEL_REASONING_{len(env.relay_requests)}"
                if body.get("stream"):
                    delta = {key: value for key, value in message.items() if key != "role"}
                    if delta.get("tool_calls"):
                        delta["tool_calls"] = [{"index": index, **call}
                                               for index, call in enumerate(delta["tool_calls"])]
                    raw_result = ("data: " + json.dumps({"id": result["id"], "choices": [
                        {"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}]})
                        + "\n\ndata: " + json.dumps({"id": result["id"], "choices": [
                            {"index": 0, "delta": {}, "finish_reason": result["choices"][0]["finish_reason"]}]})
                        + "\n\ndata: [DONE]\n\n").encode()
                    content_type = "text/event-stream"
                else:
                    raw_result = json.dumps(result).encode()
                    content_type = "application/json"
                self.send_response(upstream.status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw_result)))
                self.end_headers()
                self.wfile.write(raw_result)

        relay_url = env.start(ForwardProxy)
        route = replace(env.gateway.default_route, proxy_url=relay_url,
                        native_self_thought="on", opencode_go_session=True)
        self.routes(env, route)
        return env

    def routes(self, env, primary, *extra):
        env.gateway.default_route = primary
        env.gateway.routes = MappingProxyType({route.public_model: route for route in (primary, *extra)})
        env.gateway._immutable_routes = (primary, *extra)
        env.gateway._auxiliary_routes = MappingProxyType(
            {route.auxiliary_model: route for route in (primary, *extra)})

    def request(self, env, *, model=None, thread=None, **overrides):
        headers = {**env.headers, "X-OpenCode-Session": "synthetic-client-spoof"}
        if thread is not None:
            headers["X-ST-Thread-ID"] = thread
        response = env.client.post(env.gateway_url + "/v1/chat/completions", headers=headers,
            json={"model": model or env.gateway.default_route.public_model,
                  "messages": env.history, "tools": env.tools, **overrides})
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual([], env.relay_errors)
        message = response.json()["choices"][0]["message"]
        env.history.append(message)
        return message

    def prefix(self, wire):
        messages = wire["messages"]
        return messages[:next(i for i, message in enumerate(messages) if message["role"] == "user")]

    def assert_native(self, wire):
        prefix = self.prefix(wire)
        samples = [message for message in prefix if message["role"] == "assistant"]
        self.assertEqual([
            {"role": "assistant", "reasoning_content": f"RELAY_THOUGHT_{index}",
             "content": f"RELAY_DEFINITION_{index}"}
            for index in (1, 2)
        ], samples)
        text = json.dumps(prefix)
        for index in (1, 2):
            for field in ("THOUGHT", "DEFINITION", "EXTRA"):
                self.assertEqual(1, text.count(f"RELAY_{field}_{index}"))
        return prefix

    def assert_text(self, wire):
        prefix = self.prefix(wire)
        self.assertTrue(all(message["role"] == "system" for message in prefix))
        text = json.dumps(prefix)
        for index in (1, 2):
            for field in ("THOUGHT", "DEFINITION", "EXTRA"):
                self.assertEqual(1, text.count(f"RELAY_{field}_{index}"))
            self.assertLess(text.index(f"RELAY_THOUGHT_{index}"),
                            text.index(f"RELAY_DEFINITION_{index}"))
        return prefix

    def session_header(self, env):
        return {key.lower(): value for key, value in env.relay_requests[-1][1].items()}.get("x-opencode-session")

    def stream_request(self, env):
        response = env.client.post(env.gateway_url + "/v1/chat/completions", headers=env.headers,
            json={"model": env.gateway.default_route.public_model, "messages": env.history,
                  "tools": env.tools, "stream": True})
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual([], env.relay_errors)
        self.assertIn("data: [DONE]", response.text)
        message = {"role": "assistant", "content": None}
        text, reasoning, calls, finishes = [], [], {}, []
        for line in response.text.splitlines():
            if not line.startswith("data: {"):
                continue
            event = json.loads(line[6:])
            self.assertNotIn("error", event)
            for choice in event.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("content"):
                    text.append(delta["content"])
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                for part in delta.get("tool_calls", []):
                    call = calls.setdefault(part["index"], {"id": "", "type": "function",
                                                          "function": {"name": "", "arguments": ""}})
                    if part.get("id"):
                        call["id"] = part["id"]
                    for field in ("name", "arguments"):
                        call["function"][field] += part.get("function", {}).get(field) or ""
                if choice.get("finish_reason"):
                    finishes.append(choice["finish_reason"])
        if text:
            message["content"] = "".join(text)
        if reasoning:
            message["reasoning_content"] = "".join(reasoning)
        if calls:
            message["tool_calls"] = [calls[index] for index in sorted(calls)]
        self.assertEqual(["tool_calls" if calls else "stop"], finishes)
        env.history.append(message)
        return message

    def test_streaming_tool_round_trips_keep_native_history_ids_and_go_session(self):
        env = self.environment()
        env.history = [{"role": "user", "content": "SYNTHETIC_STREAM_OLD_USER"},
                       {"role": "assistant", "reasoning_content": "SYNTHETIC_STREAM_OLD_REASONING",
                        "content": "SYNTHETIC_STREAM_OLD_BODY"},
                       {"role": "user", "content": "SYNTHETIC_STREAM_CURRENT_USER"}]
        original = copy.deepcopy(env.history)
        first = self.stream_request(env)
        self.assertEqual("RELAY_MODEL_REASONING_1", first["reasoning_content"])
        env.execute(first)
        stable = self.assert_native(env.relay_requests[-1][0])
        session = self.session_header(env)
        self.assertTrue(session)
        env.next_tool = "save_person"
        second = self.stream_request(env)
        self.assertEqual("RELAY_MODEL_REASONING_2", second["reasoning_content"])
        self.assertEqual("saved", env.execute(second)["decision"])
        env.next_tool = None
        self.assertEqual("synthetic final body", self.stream_request(env)["content"])
        self.assertEqual(3, len(env.relay_requests))
        for wire, headers in env.relay_requests:
            self.assertTrue(wire["stream"])
            self.assertEqual(stable, self.assert_native(wire))
            offset = len(stable)
            self.assertEqual(original, wire["messages"][offset:offset + len(original)])
            self.assertEqual(session, {k.lower(): v for k, v in headers.items()}["x-opencode-session"])
        last = env.relay_requests[-1][0]["messages"]
        declarations = [message for message in last if message.get("tool_calls")]
        self.assertEqual(["RELAY_MODEL_REASONING_1", "RELAY_MODEL_REASONING_2"],
                         [message["reasoning_content"] for message in declarations])
        call_ids = [call["id"] for message in declarations for call in message["tool_calls"]]
        self.assertEqual(["synthetic-call-1", "synthetic-call-2"], call_ids)
        self.assertEqual(call_ids, [message["tool_call_id"] for message in last if message["role"] == "tool"])
        self.assertEqual(1, sum(path == "/v1/host/context/prepare" for path, _, _ in env.control.calls))

    def test_proxy_two_tool_round_trips_keep_native_order_history_and_model_alias(self):
        env = self.environment()
        env.history = [{"role": "user", "content": "OLD_SYNTHETIC_USER"},
                       {"role": "assistant", "reasoning_content": "OLD_SYNTHETIC_REASONING",
                        "content": "OLD_SYNTHETIC_BODY"},
                       {"role": "user", "content": "CURRENT_SYNTHETIC_USER"}]
        original = copy.deepcopy(env.history)
        env.execute(self.request(env))
        stable = self.assert_native(env.relay_requests[-1][0])
        session = self.session_header(env)
        self.assertTrue(session)
        self.assertNotEqual("synthetic-client-spoof", session)
        env.next_tool = "save_person"
        self.assertEqual("saved", env.execute(self.request(env))["decision"])
        env.next_tool = None
        self.assertEqual("synthetic final body", self.request(env)["content"])
        for body, headers in env.relay_requests:
            self.assertEqual("vendor/模型 alias", body["model"])
            self.assertEqual(stable, self.assert_native(body))
            offset = len(stable)
            self.assertEqual(original, body["messages"][offset:offset + len(original)])
            self.assertEqual(session, {k.lower(): v for k, v in headers.items()}["x-opencode-session"])
        last = env.relay_requests[-1][0]["messages"]
        self.assertEqual(["RELAY_MODEL_REASONING_1", "RELAY_MODEL_REASONING_2"],
                         [m["reasoning_content"] for m in last
                          if m.get("reasoning_content", "").startswith("RELAY_MODEL_REASONING_")])
        self.assertEqual(["synthetic-call-1", "synthetic-call-2"],
                         [m["tool_call_id"] for m in last if m["role"] == "tool"])
        self.assertEqual(1, sum(path == "/v1/host/context/prepare" for path, _, _ in env.control.calls))

    def test_route_modes_and_explicit_disabled_thinking_keep_complete_text(self):
        env = self.environment()
        env.next_tool = None
        base = env.gateway.default_route
        baseline = None
        cases = [("auto", {}), ("off", {}), ("on", {"thinking": {"type": "disabled"}}),
                 ("on", {"enable_thinking": False}),
                 ("on", {"reasoning_effort": "none"}), ("on", {"tools": []}),
                 ("on", {"tool_choice": "none"})]
        for index, (mode, overrides) in enumerate(cases):
            with self.subTest(mode=mode, overrides=overrides):
                self.routes(env, replace(base, native_self_thought=mode))
                env.history = [{"role": "user", "content": "SYNTHETIC_OLD_USER"},
                               {"role": "assistant", "content": "SYNTHETIC_OLD_BODY",
                                "reasoning_content": "SYNTHETIC_OLD_REASONING"},
                               {"role": "user", "content": "SYNTHETIC_TEXT_FALLBACK"}]
                original = copy.deepcopy(env.history)
                self.request(env, thread=f"synthetic-fallback-{index}", **overrides)
                wire = env.relay_requests[-1][0]
                prefix = self.assert_text(wire)
                self.assertEqual(original, wire["messages"][len(prefix):len(prefix) + len(original)])
                if baseline is None:
                    baseline = prefix
                self.assertEqual(baseline, prefix)

    def test_go_session_is_stable_per_thread_and_separate_per_route(self):
        env = self.environment()
        env.next_tool = None
        primary = env.gateway.default_route
        alternate = replace(primary, public_model="另一别名/relay", upstream_model="vendor/other alias",
                            native_self_thought="off")
        self.routes(env, primary, alternate)
        observed = []
        for index, (thread, model) in enumerate([
            ("thread-A", primary.public_model), ("thread-A", primary.public_model),
            ("thread-B", primary.public_model), ("thread-A", alternate.public_model),
            ("thread-A", primary.public_model),
        ]):
            env.history = [{"role": "user", "content": f"SYNTHETIC_SESSION_{index}"}]
            self.request(env, thread=thread, model=model)
            observed.append(self.session_header(env))
            (self.assert_text if model == alternate.public_model else self.assert_native)(env.relay_requests[-1][0])
        self.assertTrue(all(observed))
        self.assertEqual(observed[0], observed[1])
        self.assertEqual(observed[0], observed[4])
        self.assertEqual(3, len(set(observed)))

    def test_native_and_go_header_switches_are_independent(self):
        env = self.environment()
        env.next_tool = None
        self.routes(env, replace(env.gateway.default_route, opencode_go_session=False))
        self.request(env)
        self.assert_native(env.relay_requests[-1][0])
        self.assertIsNone(self.session_header(env))

    def test_managed_continuation_keeps_frozen_route_then_next_turn_uses_new_config(self):
        env = self.environment()
        before = replace(env.gateway.default_route, managed=True)
        self.routes(env, before)
        env.execute(self.request(env))
        stable = self.assert_native(env.relay_requests[-1][0])
        session = self.session_header(env)
        after = replace(before, native_self_thought="off", opencode_go_session=False,
                        upstream_model="vendor/changed-model")
        self.routes(env, after)
        env.next_tool = None
        self.request(env)
        self.assertEqual(stable, self.assert_native(env.relay_requests[-1][0]))
        self.assertEqual(session, self.session_header(env))
        self.assertEqual(before.upstream_model, env.relay_requests[-1][0]["model"])
        env.history = [{"role": "user", "content": "SYNTHETIC_NEXT_WAKE"}]
        self.request(env)
        self.assert_text(env.relay_requests[-1][0])
        self.assertIsNone(self.session_header(env))
        self.assertEqual(after.upstream_model, env.relay_requests[-1][0]["model"])

    def test_streaming_final_body_keeps_native_prefix_at_proxy(self):
        env = self.environment()
        env.next_tool = None
        response = env.client.post(env.gateway_url + "/v1/chat/completions", headers=env.headers,
            json={"model": env.gateway.default_route.public_model, "messages": env.history,
                  "tools": env.tools, "stream": True})
        self.assertEqual(200, response.status_code, response.text)
        self.assert_native(env.relay_requests[-1][0])
        events = [json.loads(line[6:]) for line in response.text.splitlines()
                  if line.startswith("data: {")]
        self.assertEqual("synthetic final body", "".join(
            choice.get("delta", {}).get("content") or ""
            for event in events for choice in event.get("choices", [])))
        self.assertIn("data: [DONE]", response.text)
        self.assertTrue(self.session_header(env))

    def test_auxiliary_go_requests_have_separate_headers_without_memory_or_control_wakes(self):
        env = self.environment()
        env.next_tool = None
        original_wakes = env.f.count("brain_wake_sessions")
        messages = [{"role": "user", "content": "SYNTHETIC_AUXILIARY_TASK"}]
        sessions = []
        for _ in range(2):
            response = env.client.post(env.gateway_url + "/v1/chat/completions", headers=env.headers,
                json={"model": env.gateway.default_route.auxiliary_model, "messages": messages})
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual("synthetic final body", response.json()["choices"][0]["message"]["content"])
            wire, headers = env.relay_requests[-1]
            self.assertEqual(messages, wire["messages"])
            self.assertNotIn("RELAY_THOUGHT", json.dumps(wire))
            self.assertNotIn("RELAY_DEFINITION", json.dumps(wire))
            self.assertEqual("vendor/模型 alias", wire["model"])
            self.assertEqual("StillerBrain-Gateway", {k.lower(): v for k, v in headers.items()}["user-agent"])
            sessions.append(self.session_header(env))
        self.assertTrue(all(sessions))
        self.assertNotEqual(sessions[0], sessions[1])
        self.assertEqual([], env.control.calls)
        self.assertEqual(original_wakes, env.f.count("brain_wake_sessions"))
        self.assertIsNone(env.gateway._current_session)
        self.assertEqual([], env.relay_errors)


if __name__ == "__main__":
    unittest.main()
