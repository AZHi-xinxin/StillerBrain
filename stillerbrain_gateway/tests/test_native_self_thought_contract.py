"""Pure final-wire capability and hash/role contract regressions."""
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest

from stillerbrain_gateway.native_self_thought import supported, valid_native, selected_native
from stillerbrain_gateway.routes import GatewayRoute
from stillerbrain_gateway.server import GatewayApplication, GatewayError, _digest, _canonical, _GatewayHandler
from stillerbrain_gateway.tests.test_gateway import config
from stillerbrain_gateway.context_wire_evidence import observe_stable_context
from runtime.self_thought_history import BUNDLE_CONTRACT, stable_history, history_messages


def sample():
    source = stable_history({"pair": {"$st_entry": "thought_definition/v1", "thought": "THOUGHT", "definition": "DEFINITION"}},
                            {}, revision_id="revision", content_hash="a" * 64)
    return {"source": source, "stable_messages": history_messages(source), "dynamic_messages": []}


class NativeContractTests(unittest.TestCase):
    def setUp(self):
        self.route = GatewayRoute("alias", "https://api.deepseek.com/v1", "arbitrary-new-alias", "synthetic-key")
        self.payload = {"tools": [{"type": "function", "function": {"name": "synthetic", "parameters": {"type": "object"}}}]}

    def test_exact_route_and_effective_payload_gate_without_changing_inputs(self):
        before = deepcopy(self.payload)
        # Default "auto" enables native samples on official DeepSeek + tools + thinking,
        # matching "on" behavior on official URLs while staying off for non-official routes.
        for official_url in ("https://api.deepseek.com/v1", "https://api.deepseek.com"):
            auto_route = replace(self.route, upstream_base_url=official_url, native_self_thought="auto")
            on_route = replace(self.route, upstream_base_url=official_url, native_self_thought="on")
            self.assertTrue(supported(auto_route, self.payload), official_url)
            self.assertEqual(supported(auto_route, self.payload), supported(on_route, self.payload))
        for non_official in (
            replace(self.route, upstream_base_url="https://api.deepseek.com.evil/v1"),
            replace(self.route, upstream_base_url="http://api.deepseek.com/v1"),
            replace(self.route, upstream_base_url="https://api.deepseek.com:444/v1"),
            replace(self.route, upstream_base_url="https://api.deepseek.com/beta"),
            replace(self.route, upstream_base_url="https://generativelanguage.googleapis.com/v1beta/openai"),
            replace(self.route, upstream_base_url="http://127.0.0.1:8040/v1"),
            replace(self.route, api_mode="responses"),
        ):
            self.assertFalse(supported(non_official, self.payload), non_official.upstream_base_url)
        explicit = replace(self.route, native_self_thought="on")
        self.assertTrue(supported(explicit, self.payload))
        self.assertFalse(supported(replace(explicit, api_mode="responses"), self.payload))
        for bad_url in ("", "/v1", "https://", "://missing-scheme", "http://[bad-ipv6"):
            self.assertFalse(supported(replace(explicit, upstream_base_url=bad_url), self.payload), bad_url)
        for extra in ({"tools": []}, {"tools": None}, {"tool_choice": "none"}, {"thinking": {"type": "disabled"}},
                      {"thinking": "enabled"}, {"thinking": {"type": "unknown"}}, {"reasoning_effort": "none"}):
            self.assertFalse(supported(self.route, {**self.payload, **extra}), extra)
            self.assertFalse(supported(explicit, {**self.payload, **extra}), extra)
        self.assertTrue(supported(self.route, {**self.payload, "thinking": {"type": "enabled"}}))
        self.assertTrue(supported(explicit, {**self.payload, "thinking": {"type": "enabled"}}))
        self.assertEqual(before, self.payload)

    def test_source_samples_and_outbound_assistants_must_match_in_order(self):
        native = sample()
        self.assertTrue(valid_native(native))
        for key, value in (("content", "ALTERED"), ("reasoning_content", "ALTERED"), ("tool_calls", [])):
            changed = deepcopy(native)
            next(m for m in changed["stable_messages"] if m["role"] == "assistant")[key] = value
            self.assertFalse(valid_native(changed))
        changed = deepcopy(native); changed["stable_messages"].append({"role": "user", "content": "FAKE"})
        self.assertFalse(valid_native(changed))
        # Dynamic facet samples must never be promoted into stable_messages.
        with_dynamic = deepcopy(native)
        with_dynamic["source"]["dynamic_entries"] = [{
            "section": "facets",
            "name": "dyn",
            "segments": [{"kind": "sample", "source_path": "/facets/dyn",
                          "thought": "DYN_T", "definition": "DYN_D", "extra": {}}],
        }]
        with_dynamic["stable_messages"].extend([
            {"role": "system", "content": "/facets/dyn"},
            {"role": "assistant", "reasoning_content": "DYN_T", "content": "DYN_D"},
        ])
        self.assertFalse(valid_native(with_dynamic))

    def test_operator_route_selection_retains_effective_tool_and_thinking_controls(self):
        for base in ("http://127.0.0.1:8040/v1", "http://[::1]:8040/v1",
                     "https://opencode.ai/inference/go/openai/v1", "https://relay.example/v1"):
            for model in ("deepseek-v4-flash", "operator-alias"):
                with self.subTest(base=base, model=model):
                    relay = replace(self.route, upstream_base_url=base, upstream_model=model)
                    self.assertFalse(supported(relay, self.payload))
                    relay = replace(relay, native_self_thought="on")
                    self.assertTrue(supported(relay, self.payload))
                    self.assertTrue(supported(relay, {**self.payload, "thinking": {"type": "enabled"}}))
                    for extra in ({"tools": []}, {"tool_choice": "none"},
                                  {"thinking": {"type": "disabled"}}, {"thinking": "enabled"},
                                  {"reasoning_effort": "none"}, {"reasoning_effort": "off"},
                                  {"enable_thinking": False}):
                        self.assertFalse(supported(relay, {**self.payload, **extra}), extra)
                    self.assertFalse(supported(replace(relay, api_mode="responses"), self.payload))
        self.assertFalse(supported(replace(self.route, native_self_thought="off"), self.payload))

    def test_relay_mode_is_operator_configuration_and_payload_is_preserved(self):
        relay = replace(self.route, upstream_base_url="http://localhost:8040/v1")
        payload = {**self.payload, "native_self_thought": "on", "enable_thinking": True}
        before = deepcopy(payload)
        self.assertFalse(supported(relay, payload))
        self.assertTrue(supported(replace(relay, native_self_thought="on"), payload))
        self.assertEqual(before, payload)

    def test_relay_native_and_text_modes_keep_original_history_and_complete_definition(self):
        native = sample()
        legacy = {"role": "system", "content": "THOUGHT DEFINITION EXTRA"}
        history = [{"role": "user", "content": "USER"},
                   {"role": "assistant", "reasoning_content": "ORIGINAL", "content": "ANSWER"}]
        before = deepcopy(history)
        bundle = {"contract": BUNDLE_CONTRACT, "layout": None, "self_thought_history": native,
                  "stable_message": legacy, "dynamic_message": None}
        for mode in ("auto", "on", "off"):
            route = replace(self.route, upstream_base_url="http://127.0.0.1:8040/v1",
                            native_self_thought=mode)
            session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), message=legacy, route=route)
            result = GatewayApplication._apply_context(session, history, payload=self.payload)
            expected = native["stable_messages"] if mode == "on" else [legacy]
            self.assertEqual([*expected, *history], result)
            self.assertEqual([legacy, *history], GatewayApplication._apply_context(
                session, history, payload={**self.payload, "enable_thinking": False}))
        self.assertEqual(before, history)

    def test_hash_binds_native_source_and_strict_six_key_legacy_is_not_widened(self):
        app = GatewayApplication.__new__(GatewayApplication)
        app.config = config()
        message = {"role": "system", "content": "LEGACY"}
        layout = {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"}
        binding = {"owner_id": "o", "model_id": "m", "host_id": app.config.host_id, "thread_id": "t", "wake_id": "w",
                   "source_digest": "s", "host_contract_digest": app.config.host_contract_digest}
        bundle = {"contract": BUNDLE_CONTRACT, "layout": layout, "binding": binding, "stable_message": message,
                  "dynamic_message": None, "legacy_message_hash": _digest(message), "self_thought_history": sample()}
        kwargs = dict(layout=layout, wake={"wake_id": "w"}, thread_id="t", source_digest="s", message=message)
        self.assertEqual(bundle, app._verified_context_bundle({"context_bundle": bundle}, context_hash=_digest(bundle), **kwargs))
        wrong = deepcopy(bundle); wrong["self_thought_history"]["source"]["revision_id"] = "changed"
        with self.assertRaises(GatewayError):
            app._verified_context_bundle({"context_bundle": wrong}, context_hash=_digest(bundle), **kwargs)
        wrong = deepcopy(bundle); wrong["contract"] = layout["contract"]
        with self.assertRaises(GatewayError):
            app._verified_context_bundle({"context_bundle": wrong}, context_hash=_digest(wrong), **kwargs)

    def test_native_prefix_precedes_intact_real_history_and_tail_while_off_is_exact_fallback(self):
        native = sample()
        legacy = {"role": "system", "content": "FULL LEGACY THOUGHT DEFINITION"}
        tail = {"role": "system", "content": "DYNAMIC"}
        native["dynamic_messages"] = [tail]
        bundle = {"contract": BUNDLE_CONTRACT, "layout": {"contract": "stbrain-context-layout/2", "insertion_rule": "after-client-messages"},
                  "self_thought_history": native, "stable_message": legacy, "dynamic_message": tail}
        explicit_route = replace(self.route, native_self_thought="on")
        session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), message=legacy, route=explicit_route)
        history = [{"role": "system", "content": "CLIENT SYSTEM"}, {"role": "user", "content": "USER"},
                   {"role": "assistant", "reasoning_content": "REAL R", "content": "REAL C",
                    "tool_calls": [{"id": "real", "type": "function", "function": {"name": "synthetic", "arguments": "{}"}}]},
                   {"role": "tool", "tool_call_id": "real", "content": "REAL RESULT"}]
        before = deepcopy(history)
        result = GatewayApplication._apply_context(session, history, payload=self.payload)
        self.assertEqual(native["stable_messages"], result[:len(native["stable_messages"])])
        self.assertEqual(history, result[len(native["stable_messages"]):-1])
        self.assertEqual(tail, result[-1])
        self.assertEqual([legacy, *history, tail], GatewayApplication._apply_context(session, history, payload={**self.payload, "thinking": {"type": "disabled"}}))
        auto_session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), message=legacy, route=self.route)
        # Official DeepSeek auto route produces the exact same wire output as explicit "on".
        self.assertEqual(result, GatewayApplication._apply_context(auto_session, history, payload=self.payload))
        off_session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), message=legacy,
                                      route=replace(self.route, native_self_thought="off"))
        self.assertEqual([legacy, *history, tail], GatewayApplication._apply_context(off_session, history, payload=self.payload))
        self.assertEqual(before, history)

    def test_native_observer_checks_exact_prefix_not_echo_or_system_legacy(self):
        prefix = sample()["stable_messages"]
        def observe(messages):
            return observe_stable_context(json.dumps({"messages": messages}).encode(), prefix, "chat_completions")
        self.assertTrue(observe(prefix + [{"role": "user", "content": "USER"}])["outbound_stable_preserved"])
        self.assertFalse(observe([{"role": "user", "content": "USER"}] + prefix)["outbound_stable_preserved"])
        changed = deepcopy(prefix); next(m for m in changed if m["role"] == "assistant")["reasoning_content"] = "ALTERED"
        self.assertFalse(observe(changed)["outbound_stable_preserved"])

    def test_zero_samples_keeps_version_binding_but_selects_complete_legacy(self):
        source = stable_history({"plain": "DEFINITION"}, {}, revision_id="r", content_hash="b" * 64)
        native = {"source": source, "stable_messages": history_messages(source), "dynamic_messages": []}
        self.assertTrue(valid_native(native))
        legacy = {"role": "system", "content": "FULL LEGACY DEFINITION"}
        bundle = {"contract": BUNDLE_CONTRACT, "layout": None, "self_thought_history": native,
                  "stable_message": legacy, "dynamic_message": None}
        session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), message=legacy, route=self.route)
        self.assertIsNone(selected_native(session, self.payload))
        self.assertEqual([legacy, {"role": "user", "content": "U"}],
                         GatewayApplication._apply_context(session, [{"role": "user", "content": "U"}], payload=self.payload))

    def test_performance_counts_actual_selected_prefix_tail_and_underlying_layout(self):
        native = sample()
        native["dynamic_messages"] = [{"role": "system", "content": "真实动态占位"}, {"role": "system", "content": "动态残余"}]
        old_stable = {"role": "system", "content": "OLD STABLE"}
        old_tail = {"role": "system", "content": "OLD DYNAMIC"}
        legacy = {"role": "system", "content": "FULL LEGACY FRAME"}
        for underlying in (None, "stbrain-context-layout/2"):
            for mode in ("off", "on", "zero_samples"):
                enabled = mode == "on"
                chosen = native if mode != "zero_samples" else {**native, "stable_messages": [old_stable]}
                with self.subTest(layout=underlying, mode=mode):
                    bundle = {"contract": BUNDLE_CONTRACT,
                              "layout": {"contract": underlying, "insertion_rule": "after-client-messages"} if underlying else None,
                              "stable_message": old_stable, "dynamic_message": old_tail, "self_thought_history": chosen}
                    payload = self.payload if mode != "off" else {**self.payload, "thinking": {"type": "disabled"}}
                    route = replace(self.route, native_self_thought="on")
                    session = SimpleNamespace(context_bundle=bundle, context_hash=_digest(bundle), route=route, message=legacy)
                    prepared = SimpleNamespace(session=session, payload=payload)
                    performance = SimpleNamespace()
                    _GatewayHandler._note_context_projection(performance, prepared)
                    prefix = native["stable_messages"] if enabled else [old_stable] if underlying else [legacy]
                    tail = native["dynamic_messages"] if enabled else [old_tail] if underlying else []
                    self.assertEqual(underlying or "legacy", performance.context_layout)
                    self.assertEqual(sum(len(_canonical(m).encode()) for m in prefix), performance.stable_context_bytes)
                    self.assertEqual(sum(len(_canonical(m).encode()) for m in tail), performance.dynamic_context_bytes)
                    self.assertEqual(performance.stable_context_bytes + performance.dynamic_context_bytes, performance.injected_message_bytes)
                    wire = GatewayApplication._apply_context(session, [{"role": "user", "content": "U"}], payload=payload)
                    self.assertEqual(prefix, wire[:len(prefix)])
                    if tail:
                        self.assertEqual(tail, wire[-len(tail):] if underlying else wire[len(prefix):-1])
