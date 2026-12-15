"""Synthetic input contracts for the ZenMux Opus 5.5 wire adapter."""
import copy
import unittest

from stillerbrain_gateway.opus_bridge import OpusTurnState, UnsupportedRequest
from stillerbrain_gateway.opus_request import build_request
from stillerbrain_gateway.responses_adapter import tool_name
from stillerbrain_gateway.tool_image_layout import chat_completions_tool_image_payload
from stillerbrain_gateway.zenmux_cache import mark_opus_history


def msg(role, content, **fields):
    return dict(role=role, content=content, **fields)


def payload(*messages, **settings):
    return dict(model="anthropic/claude-opus-5.5", messages=list(messages) or [msg("user", "start")], **settings)


def call(ref, name="lookup"):
    return {"type": "function", "id": ref, "function": {"name": name, "arguments": '{"n":1}'}}


def tool(name="lookup"):
    return {"type": "function", "function": {"name": name, "description": "get a number",
            "parameters": {"type": "object", "properties": {"n": {"type": "integer"}}}}}


def result(ref, content="1"):
    return msg("tool", content, tool_call_id=ref)


class OpusRequestTests(unittest.TestCase):
    def test_default_and_overrides(self):
        a = build_request(payload(stream=True, stream_options={"include_usage": True},
                                  temperature=1, top_p=.8, top_k=30))
        self.assertEqual({"display": "summarized", "type": "adaptive"}, a["thinking"])
        self.assertEqual(64_000, a["max_tokens"])
        self.assertTrue(a["stream"])
        self.assertTrue(set(a).isdisjoint({"temperature", "top_p", "top_k", "stream_options", "output_config"}))
        p = payload(max_completion_tokens=1111, thinking={"type": "adaptive", "display": "omitted"},
                    reasoning_effort="low", stop="END")
        b = build_request(p)
        self.assertEqual(b["thinking"], p["thinking"])
        self.assertEqual(1111, b["max_tokens"])
        self.assertEqual(["END"], b["stop_sequences"])
        self.assertEqual({"effort": "low"}, b["output_config"])
        self.assertFalse(b["stream"])
        self.assertEqual(200, build_request(payload(max_tokens=200))["max_tokens"])

    def test_system_prefix_and_st_data_preserve_cache(self):
        host = {"name": "orbis_host_data_v1"}
        base = [msg("system", "identity"), msg("developer", "rules"),
                msg("system", "old time", **host), msg("user", "history"),
                msg("assistant", "reply", reasoning_content="omit me")]
        def wire(t):
            p = mark_opus_history(payload(*base, msg("system", t, **host), msg("user", "current")))
            snapshot = copy.deepcopy(p)
            a = build_request(p)
            self.assertEqual(p, snapshot)
            return a
        a, b = wire("first clock"), wire("second clock")
        self.assertEqual([x["text"] for x in a["system"]], ["identity", "rules"])
        self.assertEqual(a["system"], b["system"])
        self.assertEqual(a["messages"][:-1], b["messages"][:-1])
        old, answer, new = a["messages"]
        self.assertEqual({"type": "ephemeral", "ttl": "1h"}, old["content"][0]["cache_control"])
        self.assertIn("old time", old["content"][1]["text"])
        self.assertNotIn("omit me", str(answer))
        self.assertIn("first clock", new["content"][-1]["text"])
        self.assertNotIn("cache_control", str(new))

    def test_mid_systems_keep_authority_and_never_enter_prefix(self):
        src = payload(msg("system", "stable"), msg("user", "older"), msg("assistant", "answer"),
                      msg("system", "region A"), msg("user", "ask"), msg("system", "region B"),
                      msg("assistant", "second answer"), msg("user", "final"))
        a = build_request(src)
        self.assertEqual(a["system"], [{"type": "text", "text": "stable"}])
        self.assertEqual([m["role"] for m in a["messages"]],
                         ["user", "assistant", "user", "system", "assistant", "user"])
        self.assertEqual([b["text"] for b in a["messages"][3]["content"]], ["region A", "region B"])

    def test_native_signature_only_from_current_turn_and_ordered_tool_result_batch(self):
        name = "bridge:table.read"
        calls = [call("toolu_a", name), call("toolu_b")]
        blocks = [{"type": "thinking", "thinking": "", "signature": "test-current"},
                  {"type": "tool_use", "id": "toolu_a", "name": tool_name(name), "input": {"n": 1}},
                  {"type": "tool_use", "id": "toolu_b", "name": "lookup", "input": {"n": 1}}]
        state = OpusTurnState()
        state.remember(blocks)
        p = payload(msg("user", "two"), msg("assistant", "", reasoning_content="stale",
                    reasoning_details=[{"signature": "foreign"}], tool_calls=calls),
                    result("toolu_b"), result("toolu_a", ""), tools=[tool(name), tool()])
        original = copy.deepcopy(p)
        native = build_request(p, state)
        self.assertEqual(p, original)
        self.assertNotIn("foreign", str(native))
        self.assertNotIn("stale", str(native))
        self.assertEqual(native["messages"][1]["content"], blocks)
        self.assertEqual(native["tools"][0]["name"], tool_name(name))
        self.assertEqual(native["tools"][0]["input_schema"], p["tools"][0]["function"]["parameters"])
        self.assertEqual([b["tool_use_id"] for b in native["messages"][2]["content"]], ["toolu_b", "toolu_a"])
        self.assertNotIn("signature", str(build_request(p, OpusTurnState())))
        calls[0]["function"]["arguments"] = '{"n":2}'
        with self.assertRaises(UnsupportedRequest):
            build_request(p, state)

    def test_old_ids_interleaved_tools_and_empty_history(self):
        history = [msg("user", "begin"), msg("assistant", " ", reasoning_content="old")]
        for ref in ("call:1", "ok", "ok"):
            history += [msg("assistant", None, tool_calls=[call(ref)]), result(ref)]
        native = build_request(payload(*history))
        uses = [m["content"][0]["id"] for m in native["messages"][1::2]]
        replies = [m["content"][0]["tool_use_id"] for m in native["messages"][2::2]]
        self.assertEqual(uses, replies)
        self.assertEqual(3, len(set(uses)))
        self.assertEqual("ok", uses[1])
        self.assertNotIn(":", uses[0])

    def test_cached_images_and_lifted_tool_media(self):
        marker = {"type": "ephemeral", "ttl": "1h"}
        picture = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,YWJj"}}
        remote = {"type": "image_url", "image_url": {"url": "https://example.invalid/a.png"}}
        p = payload(msg("user", [dict(remote, cache_control=marker)]),
                    msg("assistant", "", tool_calls=[call("img")]), result("img", [picture]))
        native = build_request(chat_completions_tool_image_payload(p))
        img, _, response = native["messages"]
        self.assertEqual(img["content"][0]["cache_control"], marker)
        self.assertEqual(img["content"][0]["source"]["type"], "url")
        self.assertEqual([b["type"] for b in response["content"]], ["tool_result", "text", "image"])
        self.assertIn("human_authored", response["content"][1]["text"])
        self.assertEqual(response["content"][-1]["source"],
                         {"type": "base64", "media_type": "image/jpeg", "data": "YWJj"})

    def test_explicit_cache_and_parallel_options(self):
        policy = {"type": "ephemeral", "ttl": "5m"}
        p = payload(tools=[dict(tool(), cache_control=policy)], parallel_tool_calls=False,
                    cache_control=policy, tool_choice="auto")
        out = build_request(p)
        self.assertEqual(out["cache_control"], policy)
        self.assertEqual(out["tools"][0]["cache_control"], policy)
        self.assertEqual(out["tool_choice"], {"type": "auto", "disable_parallel_tool_use": True})
        p["tool_choice"] = "none"
        self.assertEqual(build_request(p)["tool_choice"], {"type": "none"})

    def test_unsupported_input_stays_on_original_transport(self):
        for body in [payload(result("missing")), payload(msg("user", "a"), msg("assistant", "partial")),
                     payload(msg("assistant", None, tool_calls=[call("id")])),
                     payload(provider={"order": ["specific"]}), payload(tool_choice="required"),
                     payload(thinking={"type": "disabled"}), payload(reasoning_effort="none"),
                     payload(msg("user", [{"type": "file", "file_id": "fake"}])),
                     payload(tools=[tool("m:c"), tool(tool_name("m:c"))]),
                     payload(stop="END", response_format={"type": "json_object"})]:
            with self.subTest(keys=list(body)), self.assertRaises(UnsupportedRequest):
                build_request(body)
