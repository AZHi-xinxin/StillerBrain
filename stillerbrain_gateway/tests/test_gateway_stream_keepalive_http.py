"""Dual-HTTP-loopback regression tests for ST stream wait keepalive."""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx

from stillerbrain_gateway.server import GatewayApplication, GatewayConfig, _GatewayHandler
from stillerbrain_gateway.tests import test_gateway as fixtures
from stillerbrain_gateway.tests.test_gateway import FakeControl, config


def _sse_data(delta=None, finish=None) -> bytes:
    choice = {"index": 0, "delta": delta or {}}
    if finish is not None:
        choice["finish_reason"] = finish
    return b"data: " + json.dumps({"choices": [choice]}).encode("utf-8") + b"\n\n"


def _parse_http_status(raw: bytes) -> int:
    head = raw.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    return int(head.split()[1])


def _split_http_response(raw: bytes) -> tuple[bytes, bytes]:
    sep = raw.find(b"\r\n\r\n")
    assert sep != -1, f"missing HTTP header terminator in {raw[:200]!r}"
    return raw[:sep], raw[sep + 4 :]


def _decode_chunked_if_needed(headers: bytes, body: bytes) -> bytes:
    if b"transfer-encoding: chunked" not in headers.lower():
        return body
    out = bytearray()
    idx = 0
    while idx < len(body):
        line_end = body.find(b"\r\n", idx)
        if line_end == -1:
            break
        size = int(body[idx:line_end].split(b";", 1)[0], 16)
        idx = line_end + 2
        if size == 0:
            break
        out.extend(body[idx : idx + size])
        idx += size + 2
    return bytes(out)


class _LoopbackRig:
    def __init__(
        self,
        handler_cls,
        *,
        stream_keepalive_seconds=0.05,
        timeout_seconds=3.0,
        stream_read_timeout_seconds=420.0,
        upstream_limits_only=True,
    ):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.upstream.daemon_threads = True
        self.upstream_worker = threading.Thread(
            target=lambda: self.upstream.serve_forever(poll_interval=0.01),
            daemon=True,
        )
        self.upstream_worker.start()

        self.control = FakeControl()
        self.cfg = replace(
            config(),
            upstream_limits_only=upstream_limits_only,
            timeout_seconds=timeout_seconds,
            stream_read_timeout_seconds=stream_read_timeout_seconds,
            upstream_base_url=f"http://127.0.0.1:{self.upstream.server_port}/v1",
            stream_keepalive_seconds=stream_keepalive_seconds,
        )
        self.client = httpx.Client(trust_env=False)
        self.app = GatewayApplication(self.cfg, control=self.control, upstream=self.client)
        self.gateway = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
        self.gateway.daemon_threads = True
        self.gateway.application = self.app
        self.gateway_worker = threading.Thread(
            target=lambda: self.gateway.serve_forever(poll_interval=0.01),
            daemon=True,
        )
        self.gateway_worker.start()

    def post_raw(self, payload: dict, *, extra_headers=None, first_read_timeout=0.15, read_timeout=3.0):
        headers = {
            "Authorization": f"Bearer {self.cfg.gateway_token}",
            "Content-Type": "application/json",
            "Connection": "close",
        }
        if extra_headers:
            headers.update(extra_headers)
        body = json.dumps(payload).encode("utf-8")
        req = (
            b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            + "".join(f"{k}: {v}\r\n" for k, v in headers.items()).encode("ascii")
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
            + body
        )
        sock = socket.create_connection(("127.0.0.1", self.gateway.server_port), timeout=read_timeout)
        started = time.monotonic()
        first_byte_at = None
        first_read_timed_out = False
        chunks = []
        try:
            sock.sendall(req)
            sock.settimeout(first_read_timeout)
            try:
                first = sock.recv(65536)
                if first:
                    first_byte_at = time.monotonic()
                    chunks.append(first)
            except TimeoutError:
                first_read_timed_out = True
            sock.settimeout(read_timeout)
            while chunk := sock.recv(65536):
                if first_byte_at is None:
                    first_byte_at = time.monotonic()
                chunks.append(chunk)
            complete_at = time.monotonic()
        finally:
            sock.close()
        raw = b"".join(chunks)
        hdrs, raw_body = _split_http_response(raw)
        decoded_body = _decode_chunked_if_needed(hdrs, raw_body)
        return {
            "status": _parse_http_status(raw),
            "headers": hdrs,
            "body": decoded_body,
            "raw": raw,
            "first_read_timed_out": first_read_timed_out,
            "first_byte_ms": round((first_byte_at - started) * 1000.0, 2) if first_byte_at else None,
            "total_ms": round((complete_at - started) * 1000.0, 2),
        }

    def close(self):
        self.gateway.shutdown()
        self.gateway.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.gateway_worker.join(timeout=3)
        self.upstream_worker.join(timeout=3)
        self.client.close()
        self.app.close_short_term()


class StreamKeepaliveHttpTests(unittest.TestCase):
    def test_config_validation_and_env_parsing(self):
        with self.assertRaises(ValueError):
            replace(config(), stream_keepalive_seconds=-0.1)
        with self.assertRaises(ValueError):
            replace(config(), stream_keepalive_seconds=301.0)
        with self.assertRaises(ValueError):
            replace(config(), stream_keepalive_seconds=float("nan"))
        self.assertEqual(15.0, config().stream_keepalive_seconds)

        env = {
            "STBRAIN_GATEWAY_TOKEN": "g" * 32,
            "STBRAIN_CONTROL_URL": "http://127.0.0.1:9999",
            "STBRAIN_HOST_TOKEN": "h" * 32,
            "STBRAIN_UPSTREAM_BASE_URL": "https://api.example.com/v1",
            "STBRAIN_UPSTREAM_API_KEY": "u" * 32,
            "STBRAIN_GATEWAY_MODEL": "stiller-rikka",
            "STBRAIN_UPSTREAM_MODEL": "deepseek-chat",
            "STBRAIN_HUMAN_TOKEN": "m" * 32,
            "STBRAIN_GATEWAY_STREAM_KEEPALIVE_SECONDS": "12.5",
        }
        with patch.dict("os.environ", env, clear=False):
            parsed = GatewayConfig.from_env()
        self.assertEqual(12.5, parsed.stream_keepalive_seconds)

    def test_comment_only_wait_emits_local_keepalive_across_thread_headers_and_json_control(self):
        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            mode = "comment_wait"

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(200)
                self.send_header("Connection", "close")
                self.close_connection = True
                if not payload["stream"]:
                    body = json.dumps({
                        "choices": [{"message": {"role": "assistant", "content": "json-ok"}, "finish_reason": "stop"}]
                    }).encode("utf-8")
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                    return
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def send_chunk(raw: bytes):
                    self.wfile.write(f"{len(raw):X}\r\n".encode("ascii") + raw + b"\r\n")
                    self.wfile.flush()

                if self.mode == "comment_wait":
                    until = time.monotonic() + 0.42
                    while time.monotonic() < until:
                        send_chunk(b": synthetic-upstream-secret-keepalive\n\n")
                        time.sleep(0.04)
                send_chunk(_sse_data({"content": "hello-after-wait"}))
                send_chunk(_sse_data({}, "stop") + b"data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(Upstream, stream_keepalive_seconds=0.05)
        try:
            for extra in (
                {},
                {"X-ST-Thread-ID": "thread-only"},
                {"X-ST-Thread-ID": "thread-and-req", "X-ST-Request-ID": "a" * 32},
            ):
                # Streaming wait: keepalive must commit 200 + safe local comment before first read timeout (0.15s)
                res = rig.post_raw(
                    {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                    extra_headers=extra,
                    first_read_timeout=0.15,
                )
                self.assertEqual(200, res["status"], res)
                self.assertFalse(res["first_read_timed_out"], res)
                body = res["body"]
                self.assertIn(b": st-gateway keep-alive\n\n", body)
                self.assertNotIn(b"synthetic-upstream-secret-keepalive", body)
                keepalive_pos = body.find(b": st-gateway keep-alive\n\n")
                data_pos = body.find(b"hello-after-wait")
                done_pos = body.find(b"data: [DONE]")
                self.assertTrue(0 <= keepalive_pos < data_pos < done_pos, body)
                self.assertEqual(1, body.count(b"data: [DONE]"))
                self.assertIsNone(rig.app._current_session)

                # Non-streaming JSON parity on the same config
                json_res = rig.post_raw(
                    {"model": rig.cfg.public_model, "stream": False, "messages": [{"role": "user", "content": "hi"}]},
                    extra_headers=extra,
                )
                self.assertEqual(200, json_res["status"])
                self.assertEqual("json-ok", json.loads(json_res["body"])["choices"][0]["message"]["content"])
                self.assertIsNone(rig.app._current_session)

            # Fast normal SSE stream does not wait for keepalive interval and omits keepalive bytes
            Upstream.mode = "fast"
            fast_res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "fast"}]},
                first_read_timeout=0.15,
            )
            self.assertEqual(200, fast_res["status"])
            self.assertNotIn(b": st-gateway keep-alive", fast_res["body"])
            self.assertIn(b"hello-after-wait", fast_res["body"])
            self.assertEqual(1, fast_res["body"].count(b"data: [DONE]"))
            self.assertIsNone(rig.app._current_session)
        finally:
            rig.close()

    def test_early_upstream_4xx_and_5xx_are_preserved_without_premature_200(self):
        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            next_status = 429

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(0.08)
                body = json.dumps({"error": {"message": "upstream rate limited", "type": "rate_limit"}}).encode("utf-8")
                self.send_response(self.next_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(Upstream, stream_keepalive_seconds=0.03)
        try:
            for code in (429, 503):
                Upstream.next_status = code
                res = rig.post_raw(
                    {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "err"}]},
                    extra_headers={"X-ST-Thread-ID": "t-err"},
                    first_read_timeout=0.5,
                )
                self.assertEqual(code, res["status"], res)
                self.assertNotIn(b": st-gateway keep-alive", res["body"])
                self.assertEqual("upstream rate limited", json.loads(res["body"])["error"]["message"])
                self.assertIsNone(rig.app._current_session)
        finally:
            rig.close()

    def test_post_200_failures_and_full_buffer_protection_deliver_sse_error_and_release_locks(self):
        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            scenario = "comment_then_eof"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

                def send_chunk(raw: bytes):
                    self.wfile.write(f"{len(raw):X}\r\n".encode("ascii") + raw + b"\r\n")
                    self.wfile.flush()

                send_chunk(b": keepalive\n\n")
                time.sleep(0.18)
                if self.scenario == "comment_then_eof":
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return
                if self.scenario == "invalid_json_after_keepalive":
                    send_chunk(b"data: {not-valid-json}\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return
                if self.scenario == "full_buffer_ok":
                    send_chunk(_sse_data({"content": "buffered-safe-reply"}))
                    send_chunk(_sse_data({}, "stop") + b"data: [DONE]\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return
                if self.scenario == "full_buffer_leaks_secret":
                    send_chunk(_sse_data({"content": f"leak capability-{self.server.current_seq}"}))
                    send_chunk(_sse_data({}, "stop") + b"data: [DONE]\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(Upstream, stream_keepalive_seconds=0.05)
        try:
            for sc, expected_code in (
                ("comment_then_eof", b"upstream_invalid_stream"),
                ("invalid_json_after_keepalive", b"upstream_invalid_stream"),
            ):
                Upstream.scenario = sc
                res = rig.post_raw(
                    {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "fail"}]},
                    extra_headers={"X-ST-Thread-ID": "t-post-err"},
                    first_read_timeout=0.15,
                )
                self.assertEqual(200, res["status"])
                self.assertFalse(res["first_read_timed_out"])
                self.assertEqual(1, res["raw"].count(b"HTTP/1.1 "))
                self.assertIn(b": st-gateway keep-alive", res["body"])
                self.assertIn(expected_code, res["body"])
                self.assertIn(b"data: [DONE]", res["body"])
                self.assertIsNone(rig.app._current_session)

            # Protected-value full_buffer waits: keepalive fires early, clean answer arrives, leaked secret fails safely
            Upstream.scenario = "full_buffer_ok"
            next_cap = f"capability-{rig.control.seq + 1}"
            ok_res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": f"use {next_cap}"}]},
                extra_headers={"X-ST-Thread-ID": "t-protected"},
                first_read_timeout=0.15,
            )
            self.assertEqual(200, ok_res["status"])
            self.assertFalse(ok_res["first_read_timed_out"])
            self.assertIn(b": st-gateway keep-alive", ok_res["body"])
            self.assertIn(b"buffered-safe-reply", ok_res["body"])
            self.assertIsNone(rig.app._current_session)

            Upstream.scenario = "full_buffer_leaks_secret"
            leak_cap = f"capability-{rig.control.seq + 1}"
            rig.upstream.current_seq = rig.control.seq + 1
            leak_res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": f"use {leak_cap}"}]},
                extra_headers={"X-ST-Thread-ID": "t-protected"},
                first_read_timeout=0.15,
            )
            self.assertEqual(200, leak_res["status"])
            self.assertIn(b": st-gateway keep-alive", leak_res["body"])
            self.assertIn(b"upstream_protected_value", leak_res["body"])
            self.assertNotIn(leak_cap.encode("ascii"), leak_res["body"])
            self.assertIn(b"data: [DONE]", leak_res["body"])
            self.assertIsNone(rig.app._current_session)

            # Follow-up turn succeeds, proving session & gateway locks are completely released
            Upstream.scenario = "full_buffer_ok"
            follow = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "follow-up"}]},
                extra_headers={"X-ST-Thread-ID": "t-protected"},
                first_read_timeout=0.5,
            )
            self.assertEqual(200, follow["status"])
            self.assertIn(b"buffered-safe-reply", follow["body"])
            self.assertIsNone(rig.app._current_session)
        finally:
            rig.close()

    def test_client_cancel_during_keepalive_releases_upstream_and_session(self):
        upstream_started = threading.Event()
        release_upstream = threading.Event()
        upstream_aborted = threading.Event()

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            block_wait = True

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                upstream_started.set()
                if not self.block_wait:
                    payload = _sse_data({"content": "recovered"}, "stop") + b"data: [DONE]\n\n"
                    self.wfile.write(f"{len(payload):X}\r\n".encode("ascii") + payload + b"\r\n0\r\n\r\n")
                    self.wfile.flush()
                    return
                try:
                    for _ in range(40):
                        if release_upstream.wait(timeout=0.05):
                            break
                        self.wfile.write(f"{len(b': comment\n\n'):X}\r\n: comment\n\n\r\n".encode("ascii"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    upstream_aborted.set()

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(Upstream, stream_keepalive_seconds=0.04, timeout_seconds=5.0)
        try:
            sock = socket.create_connection(("127.0.0.1", rig.gateway.server_port), timeout=2)
            body = json.dumps({"model": rig.cfg.public_model, "stream": True,
                               "messages": [{"role": "user", "content": "cancel"}]}).encode("utf-8")
            req = (
                b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                + f"Authorization: Bearer {rig.cfg.gateway_token}\r\n"
                  f"Content-Type: application/json\r\n"
                  f"X-ST-Thread-ID: t-cancel\r\n"
                  f"X-ST-Request-ID: {'c' * 32}\r\n"
                  f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            sock.sendall(req)
            self.assertTrue(upstream_started.wait(2))
            received = bytearray()
            while b": st-gateway keep-alive" not in received:
                chunk = sock.recv(4096)
                self.assertTrue(chunk, received)
                received.extend(chunk)
            self.assertIn(b"HTTP/1.1 200 OK", received)
            self.assertIn(b": st-gateway keep-alive", received)
            sock.shutdown(socket.SHUT_RDWR)
            sock.close()

            deadline = time.monotonic() + 2.0
            while rig.app._current_session is not None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNone(rig.app._current_session)

            Upstream.block_wait = False
            next_res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "next"}]},
                extra_headers={"X-ST-Thread-ID": "t-cancel", "X-ST-Request-ID": "d" * 32},
                first_read_timeout=0.5,
            )
            self.assertEqual(200, next_res["status"])
            self.assertIn(b"recovered", next_res["body"])
            self.assertIsNone(rig.app._current_session)
        finally:
            release_upstream.set()
            rig.close()

    def test_keepalive_before_tool_call_and_done_with_delayed_http_eof(self):
        eof_released = threading.Event()
        eof_sent_before_return = threading.Event()
        call = fixtures.GatewayTests.native_call("call-keepalive-1", "synthetic")
        wire = fixtures.GatewayTests.wire_call(call)
        tool_body = _sse_data({"tool_calls": [{**wire, "index": 0}]}, "tool_calls") + b"data: [DONE]\n\n"

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                continuing = req["messages"][-1]["role"] == "tool"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

                def send_chunk(raw: bytes):
                    self.wfile.write(f"{len(raw):X}\r\n".encode("ascii") + raw + b"\r\n")
                    self.wfile.flush()

                if not continuing:
                    send_chunk(b": wait-before-tool\n\n")
                    time.sleep(0.20)
                    send_chunk(tool_body)
                    eof_released.wait(timeout=5)
                    eof_sent_before_return.set()
                else:
                    send_chunk(_sse_data({"content": "tool-continuation-ok"}, "stop") + b"data: [DONE]\n\n")
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(Upstream, stream_keepalive_seconds=0.05)
        try:
            tools = fixtures.GatewayTests.bound_tools()
            with patch.object(rig.app, "_schedule_tool_result_wait"):
                res1 = rig.post_raw(
                    fixtures.GatewayTests.request([{"role": "user", "content": "run tool"}], tools=tools, stream=True),
                    extra_headers={"X-ST-Thread-ID": "t-tool-eof"},
                    first_read_timeout=0.15,
                )
                self.assertEqual(200, res1["status"])
                self.assertFalse(res1["first_read_timed_out"])
                self.assertIn(b": st-gateway keep-alive", res1["body"])
                self.assertIn(b"call-keepalive-1", res1["body"])
                self.assertEqual(1, res1["body"].count(b"data: [DONE]"))
                self.assertFalse(eof_sent_before_return.is_set(), "DONE returned before delayed upstream HTTP EOF")

                res2 = rig.post_raw(
                    fixtures.GatewayTests.request(
                        [
                            {"role": "user", "content": "run tool"},
                            {"role": "assistant", "tool_calls": [wire]},
                            {"role": "tool", "tool_call_id": "call-keepalive-1", "content": '{"ok":true}'},
                        ],
                        tools=tools,
                        stream=True,
                    ),
                    extra_headers={"X-ST-Thread-ID": "t-tool-eof"},
                    first_read_timeout=0.5,
                )
                self.assertEqual(200, res2["status"])
                self.assertIn(b"tool-continuation-ok", res2["body"])
                self.assertIsNone(rig.app._current_session)
        finally:
            eof_released.set()
            rig.close()

    def test_stream_read_timeout_config_validation_and_env(self):
        base = config()
        self.assertEqual(420.0, base.stream_read_timeout_seconds)
        self.assertEqual(0.0, replace(base, stream_read_timeout_seconds=0).stream_read_timeout_seconds)
        self.assertEqual(3600.0, replace(base, stream_read_timeout_seconds=3600).stream_read_timeout_seconds)
        for bad in (-0.1, 3600.1, float("nan"), float("inf"), True, False):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    replace(base, stream_read_timeout_seconds=bad)
        env = {
            "STBRAIN_GATEWAY_TOKEN": "g" * 32,
            "STBRAIN_CONTROL_URL": "http://127.0.0.1:8765",
            "STBRAIN_HOST_TOKEN": "h" * 32,
            "STBRAIN_UPSTREAM_BASE_URL": "http://127.0.0.1:8799/v1",
            "STBRAIN_UPSTREAM_API_KEY": "u" * 32,
            "STBRAIN_GATEWAY_MODEL": "synthetic-public",
            "STBRAIN_UPSTREAM_MODEL": "synthetic-upstream",
            "STBRAIN_HUMAN_TOKEN": "m" * 32,
            "STBRAIN_GATEWAY_STREAM_READ_TIMEOUT_SECONDS": "900",
        }
        with patch.dict(os.environ, env, clear=True):
            parsed = GatewayConfig.from_env()
            self.assertEqual(900.0, parsed.stream_read_timeout_seconds)
            self.assertEqual(120.0, parsed.timeout_seconds)
        with patch.dict(os.environ, {**env, "STBRAIN_GATEWAY_STREAM_READ_TIMEOUT_SECONDS": "-5"}, clear=True):
            with self.assertRaises(ValueError):
                GatewayConfig.from_env()

    def test_buffered_tool_call_outlasts_short_base_timeout_under_stream_read_timeout(self):
        call = fixtures.GatewayTests.native_call("call-buffered-long-1", "synthetic")
        wire = fixtures.GatewayTests.wire_call(call)
        reasoning_chunk = _sse_data({"reasoning_content": "planning long tool call"})
        tool_body = _sse_data({"tool_calls": [{**wire, "index": 0}]}, "tool_calls") + b"data: [DONE]\n\n"

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

                def send_chunk(raw: bytes):
                    self.wfile.write(f"{len(raw):X}\r\n".encode("ascii") + raw + b"\r\n")
                    self.wfile.flush()

                send_chunk(reasoning_chunk)
                # Simulate Google buffering a large functionCall JSON longer than base timeout_seconds (0.15s)
                time.sleep(0.35)
                send_chunk(tool_body)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(
            Upstream,
            stream_keepalive_seconds=0.05,
            timeout_seconds=0.15,
            stream_read_timeout_seconds=2.0,
        )
        try:
            tools = fixtures.GatewayTests.bound_tools()
            with patch.object(rig.app, "_schedule_tool_result_wait"):
                res = rig.post_raw(
                    fixtures.GatewayTests.request([{"role": "user", "content": "write long story"}], tools=tools, stream=True),
                    extra_headers={"X-ST-Thread-ID": "t-buffered-tool"},
                    first_read_timeout=0.15,
                    read_timeout=3.0,
                )
            self.assertEqual(200, res["status"])
            self.assertIn(b"planning long tool call", res["body"])
            self.assertIn(b": st-gateway keep-alive", res["body"])
            self.assertIn(b"call-buffered-long-1", res["body"])
            self.assertNotIn(b"upstream_unavailable", res["body"])
            self.assertEqual(1, res["body"].count(b"data: [DONE]"))
        finally:
            rig.close()

    def test_stream_read_timeout_fires_when_silent_gap_exceeds_configured_limit(self):
        release = threading.Event()

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                chunk = _sse_data({"reasoning_content": "stalled"})
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
                release.wait(timeout=2.0)

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(
            Upstream,
            stream_keepalive_seconds=0.04,
            timeout_seconds=5.0,
            stream_read_timeout_seconds=0.18,
        )
        try:
            res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "stall"}]},
                extra_headers={"X-ST-Thread-ID": "t-stream-read-timeout"},
                first_read_timeout=0.15,
                read_timeout=2.0,
            )
            self.assertEqual(200, res["status"])
            self.assertIn(b"stalled", res["body"])
            self.assertIn(b"upstream_unavailable", res["body"])
            self.assertIsNone(rig.app._current_session)
        finally:
            release.set()
            rig.close()

    def test_pre_header_hang_still_fails_at_stage_one_base_timeout(self):
        release = threading.Event()

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                # Hang BEFORE sending HTTP response headers longer than timeout_seconds (0.18s)
                # while stream_read_timeout_seconds is much larger (2.0s).
                release.wait(timeout=2.0)

            def log_message(self, *_):
                pass

        rig = _LoopbackRig(
            Upstream,
            stream_keepalive_seconds=0.04,
            timeout_seconds=0.18,
            stream_read_timeout_seconds=2.0,
        )
        try:
            started = time.monotonic()
            res = rig.post_raw(
                {"model": rig.cfg.public_model, "stream": True, "messages": [{"role": "user", "content": "header-hang"}]},
                extra_headers={"X-ST-Thread-ID": "t-header-hang"},
                first_read_timeout=1.5,
                read_timeout=2.0,
            )
            elapsed = time.monotonic() - started
            self.assertEqual(502, res["status"])
            self.assertIn(b"upstream_unavailable", res["body"])
            self.assertLess(elapsed, 1.0, f"pre-header hang took {elapsed:.2f}s instead of stage-1 timeout_seconds")
            self.assertIsNone(rig.app._current_session)
        finally:
            release.set()
            rig.close()

    def test_stage_two_timeout_extension_works_through_google_stream_wrapper(self):
        from stillerbrain_gateway.google_stream import GoogleStreamResponse
        from stillerbrain_gateway.server import _SSEEventBuffer, _parse_sse_event, _set_stream_body_read_timeout

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                chunk1 = _sse_data({"reasoning_content": "part1"})
                self.wfile.write(f"{len(chunk1):X}\r\n".encode("ascii") + chunk1 + b"\r\n")
                self.wfile.flush()
                time.sleep(0.32)
                chunk2 = _sse_data({"content": "after-long-silence"}, "stop") + b"data: [DONE]\n\n"
                self.wfile.write(f"{len(chunk2):X}\r\n".encode("ascii") + chunk2 + b"\r\n0\r\n\r\n")
                self.wfile.flush()

            def log_message(self, *_):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        srv.daemon_threads = True
        worker = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.01), daemon=True)
        worker.start()
        try:
            with httpx.Client(trust_env=False) as client:
                with client.stream(
                    "POST",
                    f"http://127.0.0.1:{srv.server_port}/v1/chat/completions",
                    content=b"{}",
                    timeout=httpx.Timeout(connect=1.0, write=1.0, pool=1.0, read=0.12),
                ) as raw:
                    wrapped = GoogleStreamResponse(raw, _SSEEventBuffer(max_event_bytes=1024 * 1024), _parse_sse_event)
                    _set_stream_body_read_timeout(wrapped, 2.0)
                    collected = b"".join(wrapped.iter_bytes())
            self.assertIn(b"after-long-silence", collected)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
