"""Synthetic Messages streams exercise Opus without credentials or user data."""
import json
import unittest

import httpx

from stillerbrain_gateway.opus_bridge import OpusTurnState
from stillerbrain_gateway.opus_response import wrap_response
from stillerbrain_gateway.responses_adapter import encode, tool_name


MODEL = "anthropic/claude-opus-5.5"
TOOL = "demo.with.dots"
ALIAS = tool_name(TOOL)
SIGNATURE = "hidden-signature"
OPAQUE = "hidden-redacted-data"
INPUT_USAGE = {"input_tokens": 7, "output_tokens": 1, "cache_creation_input_tokens": 100,
               "cache_read_input_tokens": 300, "cache_creation": {
                   "ephemeral_1h_input_tokens": 90, "ephemeral_5m_input_tokens": 10}}
START = {"type": "message_start", "message": {"id": "msg_1", "role": "assistant",
                                              "content": [], "usage": INPUT_USAGE}}
END = {"type": "message_stop"}


def final(reason):
    return {"type": "message_delta", "delta": {"stop_reason": reason},
            "usage": {"input_tokens": 0, "output_tokens": 15}}


def block(i, first, *changes):
    return [
        {"type": "content_block_start", "index": i, "content_block": first},
        *({"type": "content_block_delta", "index": i, "delta": d} for d in changes),
        {"type": "content_block_stop", "index": i},
    ]


def wire(events):
    return b"".join(b"event: " + e["type"].encode() + b"\r\ndata: " + encode(e) + b"\r\n\r\n" for e in events)


def frames(data):
    return [json.loads(line[6:]) for line in data.splitlines() if line.startswith(b"data: {")]


class Fragments(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        yield from self.chunks


def thinking():
    return block(0, {"type": "thinking", "thinking": ""},
                 {"type": "thinking_delta", "thinking": "摘要"},
                 {"type": "signature_delta", "signature": SIGNATURE[:4]},
                 {"type": "signature_delta", "signature": SIGNATURE[4:]})


def call(i, ident, *fragments):
    return block(i, {"type": "tool_use", "id": ident, "name": ALIAS, "input": {}},
                 *({"type": "input_json_delta", "partial_json": s} for s in fragments))


class OpusResponseTests(unittest.TestCase):
    def setUp(self):
        self.state = OpusTurnState()

    def wrap(self, chunks, stream=True, status=200):
        response = httpx.Response(status, stream=Fragments(chunks))
        self.addCleanup(response.close)
        return wrap_response(response, streaming=stream, state=self.state,
                             names={ALIAS: TOOL}, model=MODEL)

    def read(self, *args, **kwargs):
        data = b"".join(self.wrap(*args, **kwargs).iter_bytes())
        for opaque in (SIGNATURE, OPAQUE):
            self.assertNotIn(opaque.encode(), data)
        return data

    def test_streaming_before_next_block(self):
        def chunks():
            yield wire([START, *thinking()])
            self.assertTrue(received)
            yield wire([*block(1, {"type": "text", "text": "正文"}), final("end_turn"), END])
            self.fail("Do not await EOF after message_stop")

        received = False
        it = self.wrap(chunks()).iter_bytes()
        self.assertEqual(frames(next(it))[0]["choices"][0]["delta"], {"role": "assistant"})
        self.assertEqual(frames(next(it))[0]["choices"][0]["delta"], {"reasoning_content": "摘要"})
        received = True
        rest = b"".join(it)
        self.assertEqual(frames(rest)[0]["choices"][0]["delta"], {"content": "正文"})
        self.assertTrue(rest.endswith(b"data: [DONE]\n\n"))
        self.assertEqual(self.state.batches, {})

    def test_byte_split_stream_nested_usage_and_initial_text(self):
        events = [START, {"type": "ping"}, *thinking(),
                  *block(1, {"type": "redacted_thinking", "data": OPAQUE}),
                  *block(2, {"type": "text", "text": "中"}, {"type": "text_delta", "text": "文"}),
                  final("stop_sequence"), END]
        data = b": comment\r\n\r\n" + wire(events)
        rows = frames(self.read(data[i:i+1] for i in range(len(data))))
        self.assertEqual([r["choices"][0]["delta"] for r in rows],
                         [{"role": "assistant"}, {"reasoning_content": "摘要"},
                          {"content": "中"}, {"content": "文"}, {}])
        self.assertEqual(rows[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(rows[-1]["usage"], {
            "prompt_tokens": 407, "completion_tokens": 15, "total_tokens": 422,
            "prompt_tokens_details": {"cached_tokens": 300, "cacheCreationInputTokens": 100,
                                      "ephemeral_1h_input_tokens": 90, "ephemeral_5m_input_tokens": 10}})

    def test_parallel_tool_stream_replays_exact_blocks(self):
        a = call(2, "one", '{"city":', '"上海"}')
        b = call(3, "two", "{}", "")
        events = [START, *thinking(), *block(1, {"type": "redacted_thinking", "data": OPAQUE}),
                  a[0], b[0], a[1], b[1], b[2], a[2], b[-1], a[-1], final("tool_use"), END]
        rows = frames(self.read([wire(events)]))
        self.assertEqual(rows[-1]["choices"][0]["finish_reason"], "tool_calls")
        calls = rows[-2]["choices"][0]["delta"]["tool_calls"]
        self.assertEqual([c["index"] for c in calls], [0, 1])
        self.assertEqual([c["function"]["name"] for c in calls], [TOOL] * 2)
        self.assertEqual(self.state.replay(calls), [
            {"type": "thinking", "thinking": "摘要", "signature": SIGNATURE},
            {"type": "redacted_thinking", "data": OPAQUE},
            {"type": "tool_use", "id": "one", "name": ALIAS, "input": {"city": "上海"}},
            {"type": "tool_use", "id": "two", "name": ALIAS, "input": {}}])

    def test_json_tool_and_summary(self):
        blocks = [{"type": "thinking", "thinking": "摘要", "signature": SIGNATURE},
                  {"type": "text", "text": "好"},
                  {"type": "redacted_thinking", "data": OPAQUE},
                  {"type": "tool_use", "id": "one", "name": ALIAS, "input": {"n": 4}}]
        raw = encode({"id": "msg", "content": blocks, "stop_reason": "tool_use", "usage": INPUT_USAGE})
        result = json.loads(self.read([raw[:20], raw[20:]], False))
        self.assertEqual(result["usage"]["total_tokens"], 408)
        choice = result["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        msg = choice["message"]
        self.assertEqual((msg["reasoning_content"], msg["content"]), ("摘要", "好"))
        self.assertEqual(self.state.replay(msg["tool_calls"]), blocks)

    def test_length_and_filter_do_not_expose_any_calls(self):
        for stop, finish in (("max_tokens", "length"), ("model_context_window_exceeded", "length"),
                             ("refusal", "content_filter"), ("content_filter", "content_filter")):
            data = self.read([wire([START, *block(0, {"type": "text", "text": "partial"}),
                                    *call(1, "one", '{"partial":'), final(stop), END])])
            self.assertIn(b"partial", data)
            self.assertNotIn(b"tool_calls", data)
            self.assertEqual(frames(data)[-1]["choices"][0]["finish_reason"], finish)
            raw = encode({"id": "m", "content": [], "stop_reason": stop})
            self.assertEqual(json.loads(self.read([raw], False))["choices"][0]["finish_reason"], finish)
        self.assertFalse(self.state.batches)

    def test_no_terminal_or_invalid_tools_fail_closed(self):
        for events in ([START], [START, final("end_turn")], [START, END],
                       [START, *call(0, "one", "{}"), final("tool_use")],
                       [START, *call(0, "one"), final("tool_use"), END, END],
                       [START, *call(0, "one", '{"hidden":'), final("tool_use"), END],
                       [START, *call(0, "one", "[]"), final("tool_use"), END],
                       [START, *call(0, "one"), *call(1, "one"), final("tool_use"), END],
                       [START, *call(0, "one"), final("end_turn"), END],
                       [START, final("tool_use"), END], [START, *thinking()[:-1], final("end_turn"), END],
                       [START, {"type": "error", "error": {"message": SIGNATURE}}]):
            emitted = []
            with self.assertRaises(httpx.RemoteProtocolError) as caught:
                emitted.extend(self.wrap([wire(events)]).iter_bytes())
            self.assertNotIn(SIGNATURE, str(caught.exception))
            self.assertNotIn(b"[DONE]", b"".join(emitted))
            self.assertNotIn(b"tool_calls", b"".join(emitted))
            self.assertFalse(self.state.batches)

    def test_omitted_summary_supports_optional_done_trailer(self):
        events = [START, *block(0, {"type": "thinking", "thinking": "", "signature": SIGNATURE}),
                  *block(1, {"type": "text", "text": "ok"}), final("end_turn"), END]
        data = self.read([wire(events) + b"data: [DONE]\n\n"])
        self.assertNotIn(b"reasoning_content", data)
        self.assertEqual(data.count(b"[DONE]"), 1)
        self.assertEqual(frames(data)[1]["choices"][0]["delta"]["content"], "ok")

    def test_transport_errors_are_sanitized(self):
        for stream in (True, False):
            r = self.wrap([encode({"error": {"message": OPAQUE}})], stream, 429)
            self.assertEqual(r.status_code, 429)
            self.assertEqual(json.loads(b"".join(r.iter_bytes()))["error"]["code"], "upstream_error")
            with self.assertRaises(httpx.RemoteProtocolError):
                self.read([b"data: invalid\n\n"], stream)

    def test_close_fence_reaches_httpx(self):
        response = self.wrap([])
        closed = []
        original = response.close

        def hook():
            closed.append(True)
            original()

        response.close = hook
        response.upstream.close()
        self.assertTrue(response.is_closed)
        self.assertEqual(closed, [True])
