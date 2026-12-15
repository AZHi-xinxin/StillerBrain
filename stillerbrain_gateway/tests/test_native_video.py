"""Offline request projection tests. No decoder, model service, or media file required."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import sys
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from stillerbrain_gateway import native_video as video
from stillerbrain_gateway.routes import GatewayRoute

OPENAI = GatewayRoute("direct", "https://api.openai.com/v1", "gpt-6.3-astra", "synthetic")
ZENMUX = GatewayRoute("relay", "https://zenmux.ai/api/v1", "openai/gpt-6.3-astra", "synthetic")
ENV = "STBRAIN_ASTRA_VIDEO_ROUTES_JSON"
GEMINI_ENV = "STBRAIN_GEMINI_VIDEO_ROUTES_JSON"
FLASH = GatewayRoute("闪光", "https://generativelanguage.googleapis.com/v1beta/openai",
                     "gemini-3.8-flash", "synthetic")
ARGON = replace(FLASH, public_model="Argon", upstream_model="gemini-4-argon")
CARBON = replace(FLASH, public_model="Carbon", upstream_model="gemini-4-carbon")
GEMINI_CONFIG = '{"闪光":"gemini-3.8-flash","Argon":"gemini-4-argon","Carbon":"gemini-4-carbon"}'
RAW = b"\x00\x00\x00\x18ftypisom-synthetic-body"
B64 = base64.b64encode(RAW).decode("ascii")


def block(data=B64):
    return {"type": "st_video", "st_video": {"mime_type": "video/mp4", "data": data}}


def human(*parts):
    return {"role": "user", "content": [{"type": "text", "text": "看一下"}, *parts]}


def project(messages, route=OPENAI, human_chat=True):
    return video.project_input_video(messages, route=route, human_chat=human_chat)


class NativeVideoTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {ENV: '{"direct":"openai","relay":"zenmux"}'}))
        os.environ.pop(GEMINI_ENV, None)
        self.enterContext(patch.object(video, "_reader_available", return_value=True))

    def rejected(self, messages, code="invalid_input_video", status=400, **kwargs):
        original = copy.deepcopy(messages)
        with self.assertRaises(video.NativeVideoError) as exc:
            project(messages, **kwargs)
        self.assertEqual((code, status), (exc.exception.code, exc.exception.status))
        self.assertEqual(code, str(exc.exception))
        self.assertNotIn(B64, repr(exc.exception))
        self.assertEqual(original, messages)

    def test_exact_contract_and_independent_opt_in(self):
        expected = {"contract": "st-video/1", "mode": "responses_video_read", "mime_types": ["video/mp4"],
                    "max_bytes": 14680064, "max_duration_ms": 60000, "max_pixels": 2073600,
                    "max_per_turn": 1, "audio": True}
        for route in (OPENAI, ZENMUX):
            for mode in ("chat_completions", "responses"):
                self.assertEqual(expected, video.video_capability(replace(route, api_mode=mode)))
            self.assertEqual(expected, video.video_capability(replace(
                route, upstream_base_url=route.upstream_base_url + "/")))
        os.environ[ENV] = '{"relay":"zenmux"}'
        self.assertIsNone(video.video_capability(OPENAI))
        self.assertEqual(expected, video.video_capability(ZENMUX))

    def test_google_inline_video_is_an_independent_opt_in(self):
        astra = video.video_capability(OPENAI)
        self.assertIsNone(video.video_capability(FLASH))
        os.environ[GEMINI_ENV] = '{"闪光":"gemini-3.8-flash"}'
        self.assertEqual("google", video.video_transport(FLASH))
        self.assertIsNone(video.video_transport(ARGON))
        self.assertEqual(astra, video.video_capability(OPENAI))
        os.environ[GEMINI_ENV] = GEMINI_CONFIG
        os.environ.pop(ENV)
        self.assertIsNone(video.video_capability(OPENAI))
        self.assertIsNone(video.video_capability(ZENMUX))
        for route in (FLASH, ARGON, CARBON):
            self.assertEqual("google", video.video_transport(route))
            self.assertEqual({**astra, "mode": "google_inline_video"}, video.video_capability(route))
            messages = [human(block())]
            self.assertEqual(RAW, project(messages, route).data)
            self.assertEqual([{"role": "user", "content": "看一下"}], messages)
            self.rejected([human(block())], "input_video_unsupported_route", route=route, human_chat=False)
            self.rejected([human(block()), human()], "input_video_not_current", route=route)
            self.rejected([human(block(), {"type": "input_audio"})], "input_video_audio_conflict", route=route)
            with patch.object(video, "_reader_available", return_value=False):
                self.assertIsNone(video.video_capability(route))
                self.rejected([human(block())], "input_video_unsupported_route", route=route)
        os.environ[ENV] = '{'
        self.assertEqual("google", video.video_transport(ARGON))

    def test_carbon_and_argon_require_separate_exact_bindings(self):
        os.environ[GEMINI_ENV] = '{"Argon":"gemini-4-argon"}'
        self.assertIsNone(video.video_transport(CARBON))
        self.assertIsNone(video.video_transport(replace(CARBON, public_model="Argon")))
        os.environ[GEMINI_ENV] = '{"Carbon":"gemini-4-carbon"}'
        self.assertEqual("google", video.video_transport(CARBON))
        self.assertIsNone(video.video_transport(ARGON))
        self.assertIsNone(video.video_transport(replace(ARGON, public_model="Carbon")))
        self.assertIsNone(video.video_transport(replace(CARBON, upstream_model="gemini-4-carbon-preview")))

    def test_google_exact_alias_model_endpoint_protocol_and_ownership(self):
        os.environ[GEMINI_ENV] = GEMINI_CONFIG
        for port in ("", ":443"):
            for suffix in ("", "/"):
                url = f"https://generativelanguage.googleapis.com{port}/v1beta/openai{suffix}"
                self.assertEqual(video.video_transport(replace(ARGON, upstream_base_url=url)), "google")
        for changes in ({"public_model": "argon"}, {"public_model": ARGON.auxiliary_model},
                        {"public_model": FLASH.public_model}, {"upstream_model": FLASH.upstream_model},
                        {"upstream_model": "gemini-4-argon-preview"}, {"managed": True},
                        {"opencode_go_session": True}, {"api_mode": "responses"},
                        {"upstream_base_url": ARGON.upstream_base_url + "?alt=sse"},
                        {"upstream_base_url": "https://generativelanguage.googleapis.com:8443/v1beta/openai"},
                        {"upstream_base_url": ARGON.upstream_base_url + "/extra"},
                        {"upstream_base_url": "https://example.invalid/v1beta/openai"}):
            with self.subTest(changes=changes):
                route = replace(ARGON, **changes)
                self.assertIsNone(video.video_transport(route))
                self.rejected([human(block())], "input_video_unsupported_route", route=route)

    def test_invalid_gemini_configuration_does_not_affect_astra(self):
        os.environ[ENV] = '{"direct":"openai","relay":"zenmux_tools"}'
        for raw in ('', '[]', '{}', '{', '{"Argon":"gemini-4-argon","Argon":"gemini-4-argon"}',
                    '{"Argon":"gemini-4-argon","unknown":"gemini-4-argon-preview"}',
                    '{"Argon":"gemini-4-argon","other":false}', '{"Argon":"openai"}',
                    '{"Argon":"gemini-4-argon","x--auxiliary-no-memory":"gemini-3.8-flash"}',
                    GEMINI_CONFIG + " " * 65536):
            os.environ[GEMINI_ENV] = raw
            self.assertIsNone(video.video_capability(ARGON))
            self.assertEqual("openai", video.video_transport(OPENAI))
            self.assertEqual("zenmux_tools", video.video_transport(ZENMUX))
            self.assertEqual("st_function", video.video_capability(ZENMUX)["transport"])

    def test_alias_endpoint_model_and_ownership_must_all_match(self):
        for route in (OPENAI, ZENMUX):
            for kw in ({"managed": True}, {"public_model": "Direct"}, {"public_model": route.auxiliary_model},
                       {"public_model": "direct" if route is ZENMUX else "relay"},
                       {"api_mode": "unknown"}, {"upstream_model": "gpt-6.3a"},
                       {"upstream_base_url": route.upstream_base_url + "/extra"},
                       {"upstream_base_url": "https://example.invalid/v1"}):
                with self.subTest(alias=route.public_model, changes=kw):
                    other = replace(route, **kw)
                    self.assertIsNone(video.video_capability(other))
                    self.rejected([human(block())], "input_video_unsupported_route", route=other)

    def test_unconfigured_or_ambiguous_routes_fail_closed(self):
        os.environ.pop(ENV)
        self.assertIsNone(video.video_capability(OPENAI))
        for raw in ('', '[]', 'null', '{}', '{', '{"direct":"zenmux","direct":"openai"}',
                    '{"direct":"openai","other":[]}', '{"direct":"openai","other":"other"}',
                    '{"direct":"openai","relay--auxiliary-no-memory":"zenmux"}',
                    '{"direct":"openai"}' + " " * 65536):
            os.environ[ENV] = raw
            self.assertIsNone(video.video_capability(OPENAI))

    def test_reader_disabled_means_no_advertisement_or_projection(self):
        with patch.object(video, "_reader_available", return_value=False):
            self.assertIsNone(video.video_capability(ZENMUX))
            self.rejected([human(block())], "input_video_unsupported_route", route=ZENMUX)

    def test_latest_human_detached_no_bytes_or_digest_in_repr(self):
        for route in (OPENAI, ZENMUX):
            messages = [human(), {"role": "assistant", "content": "之前"}, human(block())]
            clip = project(messages, route)
            self.assertEqual(RAW, clip.data)
            self.assertEqual(hashlib.sha256(RAW).hexdigest(), clip.digest)
            self.assertEqual("NativeVideo()", repr(clip))
            self.assertEqual("看一下", messages[-1]["content"])
            self.assertNotIn(B64, json.dumps(messages))
            self.assertIsNone(project(messages, route))

    def test_tool_continuation_keeps_text_pictures_and_receipts_in_order(self):
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        info = {"type": "text", "text": "其他", "extra": 1}
        for last in ("tool", "function"):
            messages = [human(image, block(), info), {"role": "assistant", "content": None},
                        {"role": last, "content": "result"}, {"role": "developer", "content": "tail"}]
            expected = copy.deepcopy(messages)
            expected[0]["content"].pop(2)
            self.assertEqual(RAW, project(messages).data)
            self.assertEqual(expected, messages)

    def test_reject_old_assistant_system_tool_and_nonhuman_input(self):
        self.rejected([human(block()), human()], "input_video_not_current")
        self.rejected([human(block()), {"role": "assistant", "content": "past"}], "input_video_not_current")
        for role in ("assistant", "system", "developer", "tool", "function"):
            self.rejected([dict(human(block()), role=role), human()], "input_video_not_current")
        self.rejected([human(block())], "input_video_unsupported_route", human_chat=False)

    def test_one_video_text_required_and_no_audio_mix(self):
        self.rejected([human(block(), block())], "multiple_input_video_parts")
        for extra in ([], [{"type": "text", "text": "  "}], [{"type": "other", "text": "ignored"}]):
            self.rejected([{"role": "user", "content": [block(), *extra]}], "input_video_text_required")
        for audio in ({"type": "input_audio"}, {"input_audio": {}}, {"x": [{"input_audio": {}}]}):
            self.rejected([human(audio, block())], "input_video_audio_conflict")

    def test_strict_part_and_canonical_standard_base64(self):
        for invalid in (None, 123, [], "", "data:video/mp4;base64," + B64, "AA", "AB==", "AA-_",
                        "AAAA==", "AA==\n", "中文", "AA=+"):
            self.rejected([human(block(invalid))])
        for part in ({"type": "st_video"}, dict(block(), extra=1), dict(block(), type="text"),
                     dict(block(), st_video=None), dict(block(), st_video={"mime_type": "video/mp4"}),
                     dict(block(), st_video=dict(block()["st_video"], mime_type="video/mpeg")),
                     dict(block(), st_video=dict(block()["st_video"], url="unknown"))):
            self.rejected([human(part)])

    def test_length_guards_before_and_after_decode(self):
        # Five and six bytes have the same encoded length.
        with patch.object(video, "MAX_VIDEO_BYTES", 5):
            for raw in (b"a", b"aa", b"aaa", b"aaaa", b"aaaaa"):
                self.assertEqual(raw, project([human(block(base64.b64encode(raw).decode("ascii")))]).data)
            self.rejected([human(block("YWJjZGVm"))], "input_video_too_large", 413)
            with patch.object(base64, "b64decode", side_effect=AssertionError("decoded above wire limit")):
                self.rejected([human(block("YWJjZGVmZ2hp"))], "input_video_too_large", 413)

    def test_misplaced_video_in_messages_cannot_pass_through(self):
        for forged in (dict(human(), content=block()), dict(human(), st_video=block()),
                       dict(human(), metadata={"nested": [block()]}), human({"st_video": {}}),
                       human({"type": "text", "text": "ok", "extra": block()}),
                       human(block(), {"type": "image_url", "image_url": {"st_video": {}}})):
            self.rejected([forged])

    def test_reject_video_in_custom_envelope_and_allow_legitimate_messages(self):
        payload = {"messages": [human(block())], "model": "direct", "stream": True}
        video.reject_video_envelope(payload)
        for extra in ({"st_video": "fake"}, {"type": "st_video"}, {"extra_body": {"messages": [block()]}},
                      {"custom": [None, {"data": {"st_video": {}}}]}):
            with self.assertRaisesRegex(video.NativeVideoError, "^invalid_input_video$"):
                video.reject_video_envelope({**payload, **extra})

    def test_ordinary_requests_and_literal_text_are_untouched(self):
        messages = [human({"type": "input_audio", "input_audio": {"data": "fake"}}),
                    {"role": "assistant", "content": "st_video"},
                    {"role": "user", "content": '{"type":"st_video"}'}]
        original = copy.deepcopy(messages)
        with patch.object(video, "video_capability", side_effect=AssertionError("unexpected route lookup")):
            self.assertIsNone(project(messages, human_chat=False))
        self.assertEqual(original, messages)


class OptionalReaderTests(unittest.TestCase):
    def test_optional_reader_loaded_on_demand(self):
        with patch.dict(os.environ, {ENV: '{"direct":"openai"}'}):
            for result in (False, True):
                fake = SimpleNamespace(available=lambda: result)
                with patch.dict(sys.modules, {"stillerbrain_gateway.video_reader": fake}):
                    self.assertEqual(result, video.video_capability(OPENAI) is not None)
            with patch.dict(sys.modules, {"stillerbrain_gateway.video_reader": None}):
                self.assertIsNone(video.video_capability(OPENAI))
